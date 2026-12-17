// probe_guard.c - see probe_guard.h (PS4 build only; host harnesses use the inline fallback in the header).
#include "probe_guard.h"
#if VCFG_PROBE_GUARD
#include <stdint.h>
#include <stdio.h>

int32_t scePthreadGetthreadid(void);
int pthread_sigmask(int how, const void *set, void *oset);

#define PG_SLOTS 4   // threads guarded at the same time (IO thread today); a busy table runs the read unguarded
// tid: 0 free, -1 reserved (not armed), > 0 armed. mxcsr / fcw: the guarded thread's SSE and x87 control words, saved
// before the setjmp and restored on the recovery branch (the longjmp out of the signal handler skips sigreturn, so the
// kernel's clean handler FPU state would otherwise stay on that thread, e.g. the game's DAZ / FTZ or x87 precision)
typedef struct { volatile int tid; void *jb[5]; uint32_t mxcsr; uint16_t fcw; } pg_slot_t;
static pg_slot_t g_pg[PG_SLOTS];
static volatile uint32_t g_pg_hits;
static volatile uintptr_t g_pg_self_s, g_pg_self_e, g_pg_self_ds, g_pg_self_de;   // the plugin's own module (0, 0 = unknown: that check is skipped)
#define PG_MIN_ADDR 0x10000u                          // below: NULL page (a NULL-based deref), never the race
typedef struct { uintptr_t addr, rip; int tid; volatile int ready; } pg_rec_t;
static pg_rec_t g_pg_rec[VCFG_PROBE_NREC];            // the first recovered faults, written once in the handler
static volatile uint32_t g_pg_nrec;                   // records claimed (may exceed VCFG_PROBE_NREC)

static inline uint32_t pg_getcsr(void) { uint32_t v; __asm__ volatile("stmxcsr %0" : "=m"(v)); return v; }
static inline void pg_setcsr(uint32_t v) { __asm__ volatile("ldmxcsr %0" : : "m"(v)); }
static inline uint16_t pg_getcw(void) { uint16_t v; __asm__ volatile("fnstcw %0" : "=m"(v)); return v; }
static inline void pg_setcw(uint16_t v) { __asm__ volatile("fldcw %0" : : "m"(v)); }

static void pg_unblock(void)
{
    uint32_t set[4] = { (1u << (10 - 1)) | (1u << (11 - 1)), 0u, 0u, 0u };   // SIGBUS, SIGSEGV (FreeBSD sigset_t)
    pthread_sigmask(2 /*SIG_UNBLOCK*/, set, NULL);
}

__attribute__((noinline)) int vcfg_probe_call(void (*fn)(void *), void *arg)
{
    int tid = (int)scePthreadGetthreadid();
    if (tid <= 0) { fn(arg); return 1; }
    for (int i = 0; i < PG_SLOTS; i++)
        if (__atomic_load_n(&g_pg[i].tid, __ATOMIC_ACQUIRE) == tid) { fn(arg); return 1; }   // nested: the outer guard
    pg_slot_t *volatile s = NULL;
    for (int i = 0; i < PG_SLOTS && !s; i++) {
        int z = 0;
        if (__atomic_compare_exchange_n(&g_pg[i].tid, &z, -1, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) s = &g_pg[i];
    }
    if (!s) { fn(arg); return 1; }
    s->mxcsr = pg_getcsr();
    s->fcw = pg_getcw();
    if (__builtin_setjmp(s->jb)) {   // back from vcfg_probe_recover: fn faulted on this thread
        pg_setcsr(s->mxcsr);         // the FPU control state of before the fault (before the slot is released)
        pg_setcw(s->fcw);
        __atomic_store_n(&s->tid, 0, __ATOMIC_RELEASE);
        __atomic_add_fetch(&g_pg_hits, 1u, __ATOMIC_RELAXED);
        pg_unblock();
        return 0;
    }
    __atomic_store_n(&s->tid, tid, __ATOMIC_RELEASE);   // armed
    fn(arg);
    __atomic_store_n(&s->tid, 0, __ATOMIC_RELEASE);     // disarmed
    return 1;
}

// async-signal-safe: one getter syscall, atomic loads / adds, plain stores to static records, and the jump. Returns
// (no recovery: the normal crash report follows) unless this thread is guarded and the fault looks like the race.
void vcfg_probe_recover(int sig, const void *info, const void *uctx)
{
    if (sig != 10 /*SIGBUS*/ && sig != 11 /*SIGSEGV*/) return;
    int tid = (int)scePthreadGetthreadid();
    if (tid <= 0) return;
    int slot = -1;
    for (int i = 0; i < PG_SLOTS && slot < 0; i++)
        if (__atomic_load_n(&g_pg[i].tid, __ATOMIC_ACQUIRE) == tid) slot = i;
    if (slot < 0) return;
    uintptr_t addr = info ? *(const uintptr_t *)((const uint8_t *)info + 0x18) : 0;   // si_addr (as crash_sig_handler)
    if (addr < PG_MIN_ADDR) return;                                                   // NULL page / no siginfo: a bug
    uintptr_t ss = __atomic_load_n(&g_pg_self_s, __ATOMIC_RELAXED), se = __atomic_load_n(&g_pg_self_e, __ATOMIC_RELAXED);
    if (se > ss && addr >= ss && addr < se) return;                                   // the plugin's own module: a bug
    uintptr_t ds = __atomic_load_n(&g_pg_self_ds, __ATOMIC_RELAXED), de = __atomic_load_n(&g_pg_self_de, __ATOMIC_RELAXED);
    if (de > ds && addr >= ds && addr < de) return;                                   // own data/bss: a bug as well
    uint32_t k = __atomic_fetch_add(&g_pg_nrec, 1u, __ATOMIC_RELAXED);
    if (k < VCFG_PROBE_NREC) {
        g_pg_rec[k].addr = addr;
        g_pg_rec[k].rip = uctx ? (uintptr_t)((const uint64_t *)uctx)[28] : 0;          // uc[28] = RIP
        g_pg_rec[k].tid = tid;
        __atomic_store_n(&g_pg_rec[k].ready, 1, __ATOMIC_RELEASE);
    }
    __builtin_longjmp(g_pg[slot].jb, 1);
}

void vcfg_probe_set_self(uintptr_t s, uintptr_t e, uintptr_t ds, uintptr_t de)
{
    __atomic_store_n(&g_pg_self_ds, ds, __ATOMIC_RELAXED);
    __atomic_store_n(&g_pg_self_de, de, __ATOMIC_RELAXED);
    __atomic_store_n(&g_pg_self_s, s, __ATOMIC_RELAXED);
    __atomic_store_n(&g_pg_self_e, e, __ATOMIC_RELAXED);
}

unsigned vcfg_probe_hits(void) { return __atomic_load_n(&g_pg_hits, __ATOMIC_RELAXED); }

size_t vcfg_probe_fault_fmt(char *out, size_t cap, unsigned *cursor)
{
    if (!out || !cap || !cursor) return 0;
    out[0] = 0;
    uint32_t n = __atomic_load_n(&g_pg_nrec, __ATOMIC_RELAXED);
    unsigned c = *cursor;
    if (c >= VCFG_PROBE_NREC || c >= n) return 0;
    int k = snprintf(out, cap, "probe guard: %u fault(s) recovered (first %u logged):", (unsigned)n, (unsigned)VCFG_PROBE_NREC);
    size_t o = k > 0 ? (size_t)k : 0;
    for (; c < VCFG_PROBE_NREC && c < n && o + 64u < cap; c++) {
        if (!__atomic_load_n(&g_pg_rec[c].ready, __ATOMIC_ACQUIRE)) break;   // still being written: next call
        k = snprintf(out + o, cap - o, " [addr 0x%lx rip 0x%lx tid %d]", (unsigned long)g_pg_rec[c].addr,
                     (unsigned long)g_pg_rec[c].rip, g_pg_rec[c].tid);
        if (k > 0) o += (size_t)k;
    }
    if (c == *cursor) { out[0] = 0; return 0; }
    *cursor = c;
    return o < cap ? o : cap - 1;
}

#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
// Dev self-test (see probe_guard.h). One guarded read of a PROT_NONE page on the game's submit thread, with the
// thread's MXCSR / x87 control word set to values the kernel's handler state does not have (DAZ / FTZ and the x87
// precision bits flipped), so a lost FPU state shows as a changed value. Original values restored afterwards.
int32_t sceKernelOpen(const char *path, int flags, int mode);
int32_t sceKernelClose(int fd);
int32_t sceKernelUnlink(const char *path);
int32_t sceKernelMmap(void *addr, size_t len, int prot, int flags, int fd, int64_t off, void **res);
int sigaction(int sig, const void *act, void *oact);
typedef struct { void *h; int flags; uint32_t mask[4]; uint8_t pad[32]; } pg_sa_t;   // FreeBSD struct sigaction + slack

static void *volatile g_pg_test_va;
static volatile int g_pgt_state;   // 0 off, 1 armed, 2 go (flip >= 300), 3 claimed by a submit, 4 done
static volatile uintptr_t g_pgt_expect;   // crash_sig_handler
static int g_pgt_rc, g_pgt_skip;
static uint32_t g_pgt_hits, g_pgt_mx0, g_pgt_mx1;
static uint16_t g_pgt_cw0, g_pgt_cw1;
static uintptr_t g_pgt_segv, g_pgt_bus;

static uintptr_t pg_sa_handler(int sig)
{
    pg_sa_t cur;
    memset(&cur, 0, sizeof(cur));
    return sigaction(sig, NULL, &cur) == 0 ? (uintptr_t)cur.h : (uintptr_t)-1;
}

void vcfg_probe_selftest_arm(const char *path, uintptr_t expect_handler)
{
    if (g_pgt_state) return;
    int fd = sceKernelOpen(path, 0 /*O_RDONLY*/, 0);
    if (fd < 0) return;
    sceKernelClose(fd);
    sceKernelUnlink(path);   // one-shot
    void *va = NULL;
    if (sceKernelMmap(NULL, 0x4000, 0 /*PROT_NONE*/, 0x1000 /*MAP_ANON*/ | 0x2 /*MAP_PRIVATE*/, -1, 0, &va) != 0 || !va) return;
    g_pg_test_va = va;   // kept mapped: the fault address stays a valid-but-protected page
    g_pgt_expect = expect_handler;
    __atomic_store_n(&g_pgt_state, 1, __ATOMIC_RELEASE);
}

void vcfg_probe_selftest_go(void)
{
    int one = 1;
    __atomic_compare_exchange_n(&g_pgt_state, &one, 2, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
}

void vcfg_probe_selftest_submit(void)
{
    if (__atomic_load_n(&g_pgt_state, __ATOMIC_ACQUIRE) != 2) return;
    int two = 2;
    if (!__atomic_compare_exchange_n(&g_pgt_state, &two, 3, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) return;
    g_pgt_segv = pg_sa_handler(11 /*SIGSEGV*/);
    g_pgt_bus = pg_sa_handler(10 /*SIGBUS*/);
    // the read faults for sure: without crash_sig_handler on both signals nothing would recover it (the game dies)
    if (!g_pgt_expect || g_pgt_segv != g_pgt_expect || g_pgt_bus != g_pgt_expect) {
        g_pgt_skip = 1;
    } else {
        uint32_t mx_orig = pg_getcsr(); uint16_t cw_orig = pg_getcw();
        g_pgt_mx0 = mx_orig ^ 0x8040u;           // FTZ (bit 15) and DAZ (bit 6) flipped
        g_pgt_cw0 = (uint16_t)(cw_orig ^ 0x0100u);   // x87 precision control bit 8 flipped
        pg_setcsr(g_pgt_mx0); pg_setcw(g_pgt_cw0);
        uint32_t v = 0;
        g_pgt_rc = vcfg_probe_copy(&v, g_pg_test_va, 4);
        g_pgt_mx1 = pg_getcsr(); g_pgt_cw1 = pg_getcw();
        pg_setcsr(mx_orig); pg_setcw(cw_orig);
        g_pgt_hits = vcfg_probe_hits();
        g_pgt_segv = pg_sa_handler(11);
    }
    __atomic_store_n(&g_pgt_state, 4, __ATOMIC_RELEASE);
}

size_t vcfg_probe_selftest_fmt(char *out, size_t cap)
{
    static int logged;
    if (!out || !cap || logged || __atomic_load_n(&g_pgt_state, __ATOMIC_ACQUIRE) != 4) return 0;
    logged = 1;
    uintptr_t ex = g_pgt_expect;
    char hs[40];
    if (g_pgt_segv == ex) snprintf(hs, sizeof(hs), "crash_sig_handler");
    else snprintf(hs, sizeof(hs), "other(0x%lx)", (unsigned long)g_pgt_segv);
    int k;
    if (g_pgt_skip)
        k = snprintf(out, cap, "PGTEST skipped: handlers not crash_sig_handler (segv 0x%lx bus 0x%lx expect 0x%lx) segv_handler=%s",
                     (unsigned long)g_pgt_segv, (unsigned long)g_pgt_bus, (unsigned long)ex, hs);
    else
        k = snprintf(out, cap, "PGTEST rc=%d hits=%u mxcsr %08x->%08x fcw %04x->%04x segv_handler=%s va=0x%lx%s",
                     g_pgt_rc, g_pgt_hits, g_pgt_mx0, g_pgt_mx1, (unsigned)g_pgt_cw0, (unsigned)g_pgt_cw1, hs,
                     (unsigned long)(uintptr_t)g_pg_test_va,
                     (g_pgt_rc == 0 && g_pgt_hits && g_pgt_mx0 == g_pgt_mx1 && g_pgt_cw0 == g_pgt_cw1 && g_pgt_segv == ex)
                         ? " PASS" : " FAIL");
    size_t o = k > 0 ? (size_t)k : 0;
    if (o + 2u < cap) {
        unsigned c = 0;
        out[o++] = ' ';
        size_t f = vcfg_probe_fault_fmt(out + o, cap - o, &c);
        if (f) o += f; else out[--o] = 0;
    }
    return o < cap ? o : cap - 1;
}
#endif
#endif
