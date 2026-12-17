// probe_guard.h - fault-safe reads of game memory (crashfix 2026-12, CUSA37321 field + console crashes).
//
// A VirtualQuery check (gv.c mem_okc / prof_rd) and the read after it are not atomic: the game can decommit or
// re-protect a page between the two (heavy streaming), and the plugin's read then faults with SIGSEGV / SIGBUS and
// kills the game. vcfg_probe_call runs a read callback under a per-thread guard: if that thread faults inside the
// callback, the crash signal handler (debug_hooks.h crash_sig_handler -> vcfg_probe_recover) jumps back here, no
// crash report is written, and vcfg_probe_call returns 0 (the caller treats the data as gone). A fault outside an
// armed guard, or on any other thread, keeps the normal crash report. So does a guarded fault that does not look like
// that race: si_addr below 0x10000 (NULL page) or inside the plugin's own module, text or data/bss (a plugin bug, e.g. in a pm4 walker
// callback) is reported, not hidden. Plugin heap blocks come from the game's libc malloc (no own range): not
// distinguishable cheaply, so a plugin bug on its own heap is still recovered (logged: vcfg_probe_fault_fmt).
//
// Mechanism: clang's __builtin_setjmp / __builtin_longjmp (frame, stack pointer and resume address; the compiler
// spills every callee-saved register around the setjmp). No libc / libkernel setjmp: the OpenOrbis header declares
// the musl jmp_buf while libkernel exports the FreeBSD sigsetjmp, and the intrinsic needs neither. The signal mask
// needs no restore: crash_handlers_install uses SA_NODEFER and an empty sa_mask, so delivery blocks nothing; the
// recovery path still unblocks SIGBUS / SIGSEGV (pthread_sigmask) in case another handler chained in with a mask.
// Guards are slots matched by kernel thread id (scePthreadGetthreadid, as the crash handler already calls): no TLS.
//
// Host harnesses (no __OPENORBIS__, or PROF_HOST / VCFG_PROBE_HOST): the callback runs directly and always succeeds.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#if defined(__OPENORBIS__) && !defined(PROF_HOST) && !defined(VCFG_PROBE_HOST)
#define VCFG_PROBE_GUARD 1
int vcfg_probe_call(void (*fn)(void *), void *arg);   // 1 = fn ran to the end, 0 = it faulted (guard recovered)
// signal handler only: longjmps if this thread is guarded AND the fault looks like the vanished-game-page race
// (SIGSEGV / SIGBUS, si_addr >= 0x10000, si_addr outside the plugin's own module). info = siginfo, uctx = ucontext.
void vcfg_probe_recover(int sig, const void *info, const void *uctx);
void vcfg_probe_set_self(uintptr_t s, uintptr_t e, uintptr_t ds, uintptr_t de);   // own module: text s..e, data/bss ds..de (0, 0 = unknown); debug_hooks_install
unsigned vcfg_probe_hits(void);                        // faults recovered so far (diagnostics)
// Not signal context: formats the recovered-fault records (the first VCFG_PROBE_NREC ever) not yet returned through
// *cursor (the caller's own cursor, start 0). Returns the length written, 0 = nothing new.
size_t vcfg_probe_fault_fmt(char *out, size_t cap, unsigned *cursor);
#else
#define VCFG_PROBE_GUARD 0
static inline int vcfg_probe_call(void (*fn)(void *), void *arg) { fn(arg); return 1; }
static inline void vcfg_probe_recover(int sig, const void *info, const void *uctx) { (void)sig; (void)info; (void)uctx; }
static inline void vcfg_probe_set_self(uintptr_t s, uintptr_t e, uintptr_t ds, uintptr_t de) { (void)s; (void)e; (void)ds; (void)de; }
static inline unsigned vcfg_probe_hits(void) { return 0u; }
static inline size_t vcfg_probe_fault_fmt(char *out, size_t cap, unsigned *cursor) { (void)out; (void)cap; (void)cursor; return 0; }
#endif
// Dev self-test (VCFG_DEV_REMOTE builds, PS4 only; no-ops otherwise). arm: plugin start, IO thread: if path exists it
// is unlinked (one-shot) and one PROT_NONE anonymous page is mapped. go: IO thread once flip >= 300. submit: the game's
// submit thread (gv_rewrite), runs once after go: one guarded read of that page. fmt: IO thread, the PGTEST line once.
#if VCFG_PROBE_GUARD && defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
void vcfg_probe_selftest_arm(const char *path, uintptr_t expect_handler);
void vcfg_probe_selftest_go(void);
void vcfg_probe_selftest_submit(void);
size_t vcfg_probe_selftest_fmt(char *out, size_t cap);
#else
static inline void vcfg_probe_selftest_arm(const char *path, uintptr_t expect_handler) { (void)path; (void)expect_handler; }
static inline void vcfg_probe_selftest_go(void) {}
static inline void vcfg_probe_selftest_submit(void) {}
static inline size_t vcfg_probe_selftest_fmt(char *out, size_t cap) { (void)out; (void)cap; return 0; }
#endif
#define VCFG_PROBE_NREC 8   // recovered faults kept for the log (the first 8; the rest only counted)

typedef struct { void *d; const void *s; size_t n; } vcfg_probe_cp_t;
static void __attribute__((unused)) vcfg_probe_cp_fn(void *a)
{
    vcfg_probe_cp_t *c = (vcfg_probe_cp_t *)a;
    memcpy(c->d, c->s, c->n);
}
// memcpy of game memory under the guard: 1 = copied, 0 = the source faulted (dst partly written)
static inline int __attribute__((unused)) vcfg_probe_copy(void *d, const void *s, size_t n)
{
    vcfg_probe_cp_t c = { d, s, n };
    return vcfg_probe_call(vcfg_probe_cp_fn, &c);
}
