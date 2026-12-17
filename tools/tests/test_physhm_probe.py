#!/usr/bin/env python3
"""physhm probe (stage A, classic/source/physhm_probe.h): host tests of the probe core with a fake kernel layer.

The core between "/* physhm core */" and "/* end physhm core */" is compiled for the host (clang -> LLVM bitcode -> lli,
as test_lowmem_valve.py) with PhOps pointing at fakes; raw syscalls 629/630 cannot run on a PC.

1. No flag file: init leaves the probe off, 20000 ticks make no kernel call and no log line.
2. Flag without this title (another CUSA, a longer id, a substring): off, no calls.
3. Flag with the title: nothing before frame PH_FRAME, one full run at it, never again; every taken object is released
   once (fstat checks the fd, unlink right after open, then munmap 0x33, munmap 0x03, close); 0x33 mapping is never
   touched by the CPU. A 629 answer that is not an empty non-file/dir object stops the probe without touching the fd.
4. Verdicts: creator pays once in flex (PS5-like) or in DM, mapper pays (at mmap or at first touch), not in the game
   budget at all, unclear (noise).
5. Failures: open refused (ENOSYS / EPERM), ftruncate refused, mmap 0x03 refused, pattern mismatch, mmap 0x33 refused,
   munmap refused: the probe frees what it took and stops; never a second run.
6. Source guards: no /dev/dmem, fork, budget syscalls, dmem aliasing, MAP_FIXED, no direct sceGnm call; raw syscalls
   only 20 / 629 / 630; the plugin calls the probe only through PH_CALL (io thread) and ph_install, never in the flip
   path; the only GPU submission is stage C's, through main.c vout_submit_dcb.
7. Stage C (flag token "stage=c"): the creator's ready file names a 4/8/16/24/32 MB pool; fstat in bytes or 16 KB
   pages; CPU check of the creator's pattern; then a mocked GPU executes the DCB the probe built (packets, shader in the
   own block, V#s of the 0x33 view and of the own block, EOP label) with the semantics of phc.ll: GPU read (checksum,
   threads, per-page words) and GPU write (new pattern) are verified on the CPU. Results C-GPU-RW-OK <MB>,
   C-GPU-READ-FAIL, C-GPU-WRITE-FAIL, C-GPU-TIMEOUT / C-GPU-SUBMIT-FAIL (everything kept: the GPU may still write),
   C-GPU-PROT-REFUSED, C-NO-OWN-MEM, C-NOT-SAME-OBJECT, C-GAME-PAYS, C-NO-CREATOR, C-BAD-READY, C-OPEN-REFUSED.
8. physhm_shader.h is what classic/gen_shaders.py makes of classic/physhm_shaders/phc.ll (when llc is configured).
9. Stage D (flag token "stage=d", "autostart"): the pool "/vcfg-phd" is held for the session (maps 0x03 and 0x33 stay,
   fd stays), attached (with the game pid) only after both maps, GPU check 1 at once and check 2 ~60 s later (persist
   of check 1's data, new CPU fill, GPU read/write), heartbeat physhm-d.alive every ~1 s, flex/DM sample every ~10 s.
   Mode keep -> D-KEEP-OK-NOT-GAME; mode early (the creator's ready file goes) -> D-EARLY-OK-NOT-GAME / -GAME-PAYS /
   -LOST / -CREATOR-STAYED; check 2 failures; check 1 failure releases everything; GPU stuck holds everything; late
   charge. Autostart: SHA-256 known vectors; the .bin is sent once when its .sig (size + sha256 prefix) matches and it is
   a stage D creator, never while a creator's cbeat counts, after 2 s of a stale cbeat; refusals send nothing; a ready
   file from an older session is spoiled before the send.
"""
import json
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
PH_H = (SRC / "physhm_probe.h").read_text(encoding="utf-8")
PH_SHADER_H = (SRC / "physhm_shader.h").read_text(encoding="utf-8")
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8")
HOOKS_H = (SRC / "debug_hooks.h").read_text(encoding="utf-8")


def between(src, a, b):
    s = src.find(a)
    assert s >= 0, f"marker not found: {a}"
    e = src.find(b, s)
    assert e > s, f"marker not found: {b}"
    return src[s:e]


CORE = between(PH_H, "/* physhm core */", "/* end physhm core */")

PRELUDE = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
extern int printf(const char *, ...);
extern int _vsnprintf(char *, size_t, const char *, va_list);
extern void *malloc(size_t);
extern void free(void *);
extern void exit(int);
#define vsnprintf _vsnprintf
extern void *memcpy(void *, const void *, size_t);
static int g_fail = 0;
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); g_fail = 1; } } while (0)
"""

FAKES = r"""
/* ---- fake kernel ---- */
#define MB 0x100000ll
typedef struct {
    const char *flag;          /* NULL: no flag file */
    int open_err, ok_from, trunc_rc, map03_rc, map33_rc, unmap33_rc, corrupt;
    int64_t trunc_charge, map_charge, touch_charge, dm_charge, noise;
    int ready_at;   /* stage B: frame at which the creator's ready file appears (0: never) */
    int creator_pattern;   /* stage B: the object holds the creator's pattern */
    int fd7_used;   /* fd 7 (the number 629 returns here) was already open before the sweep */
    int fstat_rc, fstat_mode, unlink_fail_first, unlink_fail_all, keep;   /* keep: close does not give the flex back */
    int64_t fstat_size;
    /* stage C */
    int64_t c_size;      /* ready file size (bytes); 0: stage B text */
    const char *c_ready; /* raw ready text instead (bad sizes) */
    int own_rc, gpu_mode; int64_t own_charge;   /* gpu_mode: 0 ok, 1 timeout, 2 submit error, 3 reads stale, 4 writes lost, 5 no safe moment */
    /* stage D */
    int d;               /* stage D world: D pattern, frame clock, D files */
    int early;           /* the ready file says mode early */
    int left_at;         /* the creator's ready file is gone from this frame (0: never) */
    int left_pay;        /* from left_at the game's flex is 32 MB lower */
    int left_lose;       /* at left_at the pool's contents are lost */
    int late_pay_at;     /* from this frame the game's flex is 32 MB lower (0: never) */
    int gpu2_mode;       /* gpu_mode for check 2 (0: as gpu_mode) */
    int peer;            /* physhm-d.cbeat: 0 none, 1 stale, 2 a live creator */
    int old_ready;       /* a stage D ready text from an older session lies there before ready_at */
    int no_bin, no_sig, bin_n, send_rc, no_binbuf;
    const char *sig;
    const char *send_why;   /* send_local's reason when send_rc != 0 (0: "connect (98) errno 61") */
} World;
static World W;
static int64_t flex_now, dm_now;
static int n_calls, n_open, n_unlink, n_fstat, n_trunc, n_map, n_unmap, n_close, n_log, n_flag;
static char seq[64]; static int nseq;
static void *bufs[2]; static int nbufs;
static void *va03, *va33;
static void *araw[8]; static int naraw;
static void *aalloc(size_t n) {   /* 16 KB aligned, freed at reset */
    char *r = (char *)malloc(n + 0x4000); araw[naraw++] = r;
    return (void *)(((uintptr_t)r + 0x3FFF) & ~(uintptr_t)0x3FFF);
}
static uint64_t sz_exp(void) { return W.c_size ? (uint64_t)W.c_size : 0x200000u; }
static int fd_open = 0, maps_alive = 0;
static char last_name[64];
static char lines[400][256]; static int nlines;

static void ev(char c) { if (nseq < 63) seq[nseq++] = c; seq[nseq] = 0; }
static uint32_t cur_frame;
static int left_now(void) { return W.left_at && cur_frame >= (uint32_t)W.left_at; }
static int f_read_flag(char *body, int n) {
    n_flag++;
    if (!W.flag) return -1;
    int i = 0; for (; W.flag[i] && i < n - 1; i++) body[i] = W.flag[i]; body[i] = 0; return i;
}
/* every 629 call: anonymous (SHM_ANON = (char *)1), leading '/', name length, args 2-4 */
typedef struct { int anon, slash, len; long flags, a3, a4; } Try;
static Try tries[32]; static int ntries; static int anon_open;
static long f_open(const char *name, long flags, long mode, long arg4, int *err) {
    n_calls++; n_open++; ev('O');
    Try *t = &tries[ntries < 32 ? ntries++ : 31];
    t->anon = name == (const char *)1; t->flags = flags; t->a3 = mode; t->a4 = arg4; t->slash = 0; t->len = 0;
    if (!t->anon) {
        int i = 0; for (; name[i] && i < 63; i++) last_name[i] = name[i]; last_name[i] = 0;
        t->slash = name[0] == '/'; t->len = i;
    }
    if (W.open_err && n_open <= W.ok_from) { *err = W.open_err; return -1; }
    anon_open = t->anon;
    *err = 0; fd_open = 1; return 7;
}
static long f_unlink(const char *name, int *err) {
    n_calls++; n_unlink++; ev('U');
    ASSERT(name != (const char *)1); ASSERT(!anon_open);   /* an anonymous object has no name to unlink */
    int same = 1; for (int i = 0; name[i] || last_name[i]; i++) if (name[i] != last_name[i]) { same = 0; break; }
    ASSERT(same);
    if (W.unlink_fail_all || (W.unlink_fail_first && n_unlink == 1)) { *err = 2; return -1; }
    *err = 0; return 0;
}
static int f_trunc(int fd, uint64_t size) {
    n_calls++; n_trunc++; ev('T');
    ASSERT(fd == 7); ASSERT(size == 0x200000u);
    if (W.trunc_rc) return W.trunc_rc;
    flex_now -= W.trunc_charge; dm_now -= W.dm_charge; return 0;
}
static int f_map(uint64_t len, int prot, int flags, int fd, void **va) {
    n_calls++; n_map++; ev(prot == 0x33 ? 'G' : 'M');
    ASSERT(len == sz_exp()); ASSERT(flags == 1); ASSERT(fd == 7); ASSERT(fd_open);
    ASSERT(prot == 0x03 || prot == 0x33);
    if (prot == 0x03 && W.map03_rc) return W.map03_rc;
    if (prot == 0x33 && W.map33_rc) return W.map33_rc;
    if (prot == 0x33) ASSERT(va03 != 0);   /* 0x03 first */
    if (W.c_size) {   /* stage C: both views show the same memory (the fake copies between them, see f_gpu_run) */
        void *b = aalloc((size_t)len); *va = b;
        if (prot == 0x03) {
            va03 = b; volatile uint32_t *d = (volatile uint32_t *)b;
            for (uint64_t i = 0; i < len / 4u; i++) d[i] = (uint32_t)(i * 2654435761u);
            volatile uint64_t *w = (volatile uint64_t *)b;
            uint64_t pat = W.d ? 0x5643464750484431ull : 0x5643464750484331ull;
            for (uint64_t i = 0; i < len / 0x4000u; i++) w[i * 2048] = W.creator_pattern ? (pat ^ i) : 0;
        } else {
            va33 = b; memcpy(b, va03, (size_t)len);
        }
        maps_alive++; flex_now -= W.map_charge; return 0;
    }
    void *b = malloc(0x200000u); bufs[nbufs++] = b; *va = b;
    if (prot == 0x03) {
        va03 = b; volatile uint64_t *w = (volatile uint64_t *)b;
        for (int i = 0; i < 128; i++) w[i * 2048] = W.creator_pattern ? (0x5643464750484231ull ^ (uint64_t)i) : 0;
    }
    else va33 = b;
    /* the 0x33 view gets a canary the probe must not touch */
    if (prot == 0x33) { volatile uint64_t *w = (volatile uint64_t *)b; for (int i = 0; i < 128; i++) w[i * 2048] = 0xCAFEull; }
    maps_alive++;
    flex_now -= W.map_charge;
    return 0;
}
static int f_unmap(void *va, uint64_t len) {
    n_calls++; n_unmap++; ev(va == va33 ? 'g' : 'm');
    ASSERT(len == sz_exp()); ASSERT(va == va03 || va == va33);
    if (va == va33 && !W.c_size) {
        volatile uint64_t *w = (volatile uint64_t *)va; int ok = 1;
        for (int i = 0; i < 128; i++) if (w[i * 2048] != 0xCAFEull) ok = 0;
        ASSERT(ok);   /* the probe never wrote through the GPU view */
    }
    if (va == va33 && W.unmap33_rc) return W.unmap33_rc;
    maps_alive--;
    if (va == va03) flex_now += W.map_charge + W.touch_charge; else flex_now += W.map_charge;
    return 0;
}
static int f_close(int fd) {
    n_calls++; n_close++; ev('C'); ASSERT(fd == 7); fd_open = 0;
    if (!W.keep) flex_now += W.trunc_charge; dm_now += W.dm_charge; return 0;
}
static int touched = 0;
static int lost_done;
static int64_t f_flex(void) {
    if (W.d) {
        if (W.left_lose && left_now() && !lost_done && va03) {
            lost_done = 1; volatile uint32_t *q = (volatile uint32_t *)va03;
            for (uint64_t i = 0; i < sz_exp() / 4u; i++) q[i] = 0;
        }
        int64_t v = flex_now - ((W.left_pay && left_now()) || (W.late_pay_at && cur_frame >= (uint32_t)W.late_pay_at) ? 32 * MB : 0);
        return v - W.noise;
    }
    /* first query after the pattern is written (word 0 no longer zero): charge the touch, corrupt if asked */
    if (va03 && !touched && ((volatile uint64_t *)va03)[0] != 0) {
        touched = 1; flex_now -= W.touch_charge;
        if (W.corrupt) ((volatile uint64_t *)va03)[2048 * 5] ^= 1u;
    }
    flex_now -= W.noise;
    return flex_now;
}
static int64_t f_dm(void) { return dm_now; }
static int f_vq(const void *va, PhVq *q) {
    q->start = (uint64_t)(uintptr_t)va; q->end = q->start + 0x200000u;
    q->prot = va == va33 ? 0x33 : 0x03; q->type = 3; q->flex = 0; q->direct = 0; q->committed = 1; return 0;
}
/* fd scan before the sweep: read-only, no kernel call counted, never after the first 629 */
static int n_fdq, fdq_after_open;
static int f_fd_used(int fd) {
    n_fdq++; if (n_open) fdq_after_open = 1;
    return fd < 3 || (fd == 7 && W.fd7_used);
}
static int f_fstat(int fd, int64_t *size, int *mode) {
    n_calls++; n_fstat++; ev('S'); ASSERT(fd == 7);
    *size = W.fstat_size; *mode = W.fstat_mode ? W.fstat_mode : 0;
    return W.fstat_rc;
}
static int f_pid(void) { return 4242; }
static void f_log(const char *line) {
    n_log++;
    if (nlines < 400) { int i = 0; for (; line[i] && i < 255; i++) lines[nlines][i] = line[i]; lines[nlines][i] = 0; nlines++; }
}
/* stage B handshake files */
static int n_ready_reads;
static char marks[8][64]; static int nmarks;
static int ends_with(const char *p, const char *t) {
    int a = 0, b = 0; while (p[a]) a++; while (t[b]) b++;
    if (b > a) return 0;
    for (int i = 0; i < b; i++) if (p[a - b + i] != t[i]) return 0;
    return 1;
}
static int spoiled; static int n_cbeat_reads, n_sig_reads;
static int put(char *buf, int n, const char *t) { int k = 0; for (; t[k] && k < n - 1; k++) buf[k] = t[k]; buf[k] = 0; return k; }
static uint64_t f_now_us(void);
static int f_read_text(const char *path, char *buf, int n) {
    if (W.d) {
        if (ends_with(path, "/physhm-d.cbeat")) {
            n_cbeat_reads++;
            if (W.peer == 1) return put(buf, n, "vcfg-phd-cbeat 1\npid 45\nbeat 5\n");
            if (W.peer == 2) {
                static char t[64]; uint64_t b = 100 + cur_frame / 30u; char d[24]; int k = 0, m = 0;
                const char *h = "vcfg-phd-cbeat 1\npid 45\nbeat "; while (*h) t[m++] = *h++;
                do { d[k++] = (char)('0' + b % 10u); b /= 10u; } while (b);
                while (k) t[m++] = d[--k]; t[m++] = '\n'; t[m] = 0; return put(buf, n, t);
            }
            return -1;
        }
        if (ends_with(path, "/physhm_creator.sig")) { n_sig_reads++; return (W.no_sig || !W.sig) ? -1 : put(buf, n, W.sig); }
        ASSERT(ends_with(path, "/physhm-d.ready"));
        n_ready_reads++;
        int real = W.ready_at && cur_frame >= (uint32_t)W.ready_at && !left_now();
        if (!real) {
            if (W.old_ready && !spoiled && !(W.ready_at && cur_frame >= (uint32_t)W.ready_at))
                return put(buf, n, "vcfg-phd 1\nname /vcfg-phd\nsize 33554432\npid 45\nmode keep\n");
            if (spoiled && !(W.ready_at && cur_frame >= (uint32_t)W.ready_at)) return put(buf, n, "stale\n");
            return -1;
        }
        static char ct[128]; int m = 0; const char *h = "vcfg-phd 1\nname /vcfg-phd\nsize "; while (*h) ct[m++] = *h++;
        char d[24]; int k = 0; uint64_t v = (uint64_t)W.c_size; do { d[k++] = (char)('0' + v % 10u); v /= 10u; } while (v);
        while (k) ct[m++] = d[--k];
        h = W.early ? "\npid 45\nmode early\n" : "\npid 45\nmode keep\n"; while (*h) ct[m++] = *h++; ct[m] = 0;
        return put(buf, n, ct);
    }
    n_ready_reads++;
    const char *want = (W.c_size || W.c_ready) ? "/data/bb_probe/physhm-c.ready" : "/data/bb_probe/physhm-b.ready";
    int i = 0; while (want[i] && path[i] == want[i]) i++;
    ASSERT(!want[i] && !path[i]);
    if (!W.ready_at || cur_frame < (uint32_t)W.ready_at) return -1;
    const char *t = "vcfg-phb 1\nname /vcfg-phb\nsize 2097152\npid 77\n";
    static char ct[96];
    if (W.c_ready) t = W.c_ready;
    else if (W.c_size) {
        char num[24]; int k = 0; uint64_t v = (uint64_t)W.c_size; do { num[k++] = (char)('0' + v % 10u); v /= 10u; } while (v);
        const char *h = "vcfg-phc 1\nname /vcfg-phc\nsize "; int n = 0;
        while (*h) ct[n++] = *h++;
        while (k) ct[n++] = num[--k];
        const char *tl = "\npid 77\n"; while (*tl) ct[n++] = *tl++; ct[n] = 0; t = ct;
    }
    int k = 0; for (; t[k] && k < n - 1; k++) buf[k] = t[k]; buf[k] = 0; return k;
}
static int n_alive; static char alive_txt[96], attached_txt[64]; static uint32_t attached_frame;
static int f_write_text(const char *path, const char *text) {
    if (W.d && ends_with(path, "/physhm-d.alive")) { n_alive++; put(alive_txt, 96, text); return 0; }
    if (W.d && ends_with(path, "/physhm-d.attached")) { put(attached_txt, 64, text); attached_frame = cur_frame; }
    if (W.d && ends_with(path, "/physhm-d.ready")) { ASSERT(text[0] == 's'); spoiled = 1; ev('s'); return 0; }
    if (nmarks < 8) { int i = 0; for (; path[i] && i < 63; i++) marks[nmarks][i] = path[i]; marks[nmarks][i] = 0; nmarks++; }
    ev('w'); return 0;
}
/* stage C: own block, cache flush, and a GPU that executes the probe's DCB with the semantics of phc.ll */
static void *own_va, *binbuf; static int n_binbuf, n_binbuf_free; static int n_own, n_own_free, n_gpu, n_flush_pool, flush_pool_before_gpu, flush_pool_after_gpu;
static int f_own_alloc(uint64_t len, void **va) {
    if (len == PH_D_BIN_BUF) { n_binbuf++; if (W.no_binbuf) return (int)0x8002000c; binbuf = aalloc((size_t)len); *va = binbuf; return 0; }
    n_calls++; n_own++; ev('A'); ASSERT(len == PH_C_OWN);
    if (W.own_rc) return W.own_rc;
    own_va = aalloc((size_t)len); *va = own_va; flex_now -= W.own_charge; return 0;
}
static int f_own_free(void *va, uint64_t len) {
    if (len == PH_D_BIN_BUF) { ASSERT(va == binbuf); n_binbuf_free++; return 0; }
    n_calls++; n_own_free++; ev('a'); ASSERT(va == own_va); ASSERT(len == PH_C_OWN); flex_now += W.own_charge; return 0;
}
static void f_flush(const volatile void *va, uint64_t len) {
    if (va == va03 && va03) { ASSERT(len == sz_exp()); n_flush_pool++; if (n_gpu) flush_pool_after_gpu++; else flush_pool_before_gpu++; }
}
/* review C2b: a clock and a g_flips that changes at the given times (us); nap moves the clock */
static uint64_t mo_t, mo_at[64], mo_b0[4], mo_b1[4]; static int mo_n, mo_nb, mo_busy_calls;
static void mo_reset(void) { mo_t = 0; mo_n = 0; mo_nb = 0; mo_busy_calls = 0; }
/* a fake g_in_submit_tid[] table: some thread is in a submit hook during [mo_b0, mo_b1) */
static int mo_busy(void) { mo_busy_calls++; for (int i = 0; i < mo_nb; i++) if (mo_t >= mo_b0[i] && mo_t < mo_b1[i]) return 1; return 0; }
static uint64_t mo_now(void) { mo_t += 3; return mo_t; }
static void mo_nap(uint32_t us) { mo_t += us; }
static uint32_t mo_flips(void) { uint32_t f = 500; for (int i = 0; i < mo_n; i++) if (mo_at[i] <= mo_t) f++; return f; }
static uint64_t clock_us; static int n_now;
static uint64_t f_now_us(void) {
    n_now++;
    if (W.d) return (uint64_t)cur_frame * 33333u + (uint64_t)n_now;   /* stage D: ~30 fps frame clock */
    clock_us += 1000u; return clock_us;
}
static uint64_t vs_base(const uint32_t *v) { return (uint64_t)v[0] | ((uint64_t)(v[1] & 0xFFFFu) << 32); }
static int f_gpu_run(uint32_t *dcb, uint32_t ndw, volatile uint32_t *label, uint32_t seq, uint32_t timeout_ms) {
    n_calls++; n_gpu++; ev('X');
    ASSERT(timeout_ms >= 1000u);
    ASSERT((uint8_t *)dcb == (uint8_t *)own_va + PH_C_O_DCB);
    ASSERT((uint8_t *)label == (uint8_t *)own_va + PH_C_O_LABEL);
    ASSERT(flush_pool_before_gpu >= 1);
    uint64_t pgm = 0, lbl = 0; uint32_t r1 = 0, r2 = 0, nt = 0, gx = 0, ud[8] = {0}, eop_data = 0;
    int have_ud = 0, disp_at = -1, eop_at = -1, wait_at = -1, k = 0;
    for (uint32_t i = 0; i < ndw; k++) {
        uint32_t h = dcb[i]; ASSERT((h >> 30) == 3u);
        uint32_t op = (h >> 8) & 0xFFu, nb = ((h >> 16) & 0x3FFFu) + 1u; const uint32_t *b = dcb + i + 1;
        ASSERT(i + 1u + nb <= ndw);
        if (op == 0x76) {
            ASSERT(disp_at < 0);
            if (b[0] == 0x20C) pgm = ((uint64_t)b[1] | ((uint64_t)b[2] << 32)) << 8;
            else if (b[0] == 0x212) { r1 = b[1]; r2 = b[2]; }
            else if (b[0] == 0x207) { nt = b[1] * b[2] * b[3]; }
            else if (b[0] == 0x240) { ASSERT(nb == 9); for (int j = 0; j < 8; j++) ud[j] = b[1 + j]; have_ud = 1; }
            else ASSERT(0);
        } else if (op == 0x15) { gx = b[0]; ASSERT(b[1] == 1 && b[2] == 1); disp_at = k; }
        else if (op == 0x47) { lbl = (uint64_t)b[1] | ((uint64_t)(b[2] & 0xFFFFu) << 32); eop_data = b[3]; eop_at = k; }
        else if (op == 0x3C) { ASSERT(((uint64_t)b[1] | ((uint64_t)b[2] << 32)) == lbl); ASSERT(b[3] == seq); wait_at = k; }
        else ASSERT(op == 0x58);
        i += 1u + nb;
    }
    ASSERT(disp_at >= 0 && eop_at > disp_at && wait_at > eop_at);
    ASSERT(pgm == (uint64_t)(uintptr_t)own_va + PH_C_O_CODE); ASSERT((pgm & 0xFFu) == 0);
    { const uint32_t *code = (const uint32_t *)(uintptr_t)pgm; int same = 1;
      for (int j = 0; j < PHC_NWORDS; j++) if (code[j] != phc_code[j]) same = 0; ASSERT(same); }
    ASSERT(r1 == PHC_RSRC1 && r2 == PHC_RSRC2); ASSERT(nt == 64); ASSERT(have_ud);
    ASSERT(lbl == (uint64_t)(uintptr_t)label); ASSERT(eop_data == seq);
    uint64_t size = sz_exp(); uint32_t pages = (uint32_t)(size / 0x4000u);
    ASSERT(gx == pages);
    ASSERT(vs_base(ud) == (uint64_t)(uintptr_t)va33); ASSERT(ud[2] == size); ASSERT(ud[3] == 0x00027FACu);
    ASSERT(vs_base(ud + 4) == (uint64_t)(uintptr_t)own_va + PH_C_O_OUT); ASSERT(ud[6] >= 64u + pages * 8u);
    ASSERT(ud[6] + PH_C_O_OUT <= PH_C_OWN);
    int mode = (n_gpu == 2 && W.gpu2_mode) ? W.gpu2_mode : W.gpu_mode;
    if (mode == 2) return (int)0x80020003;
    if (mode == 5) return 2;   /* review C2d: not submitted */
    if (mode == 1) return 1;
    memcpy(va33, va03, (size_t)size);   /* the same memory under both views: what the CPU wrote is what the GPU reads */
    uint32_t *pool = (uint32_t *)(uintptr_t)vs_base(ud), *out = (uint32_t *)(uintptr_t)vs_base(ud + 4);
    for (uint32_t g = 0; g < gx; g++)
        for (uint32_t t = 0; t < 64u; t++) {
            uint32_t sum = 0, first = 0;
            for (uint32_t kk = 0; kk < 64u; kk++) {
                uint32_t off = (g << 14) + t * 4u + kk * 256u;
                uint32_t v = mode == 3 ? 0u : pool[off / 4u];
                sum += v; if (!kk) first = v;
            }
            out[0] += sum; out[1] += 1u;
            if (t < 2u) out[16u + 2u * g + t] = first;
        }
    if (mode != 4)
        for (uint32_t d = 0; d < (uint32_t)(size / 4u); d++) pool[d] = 0x50484332u ^ d;
    memcpy(va03, va33, (size_t)size);   /* the same memory under both views */
    *label = seq;
    return 0;
}
/* stage D (D3): the creator .bin on the console and the local send */
static uint8_t g_bin[18000]; static int bin_tagged;
static void make_bin(int tagged) {
    for (int i = 0; i < 18000; i++) g_bin[i] = (uint8_t)((i * 37 + 11) & 0xFF);
    if (tagged) { const char *t = "/data/bb_probe/physhm-d.go"; for (int i = 0; i < 27; i++) g_bin[5000 + i] = (uint8_t)t[i]; }
    bin_tagged = tagged;
}
static int n_bin_reads, n_send; static uint32_t send_frame;
static int f_read_bin(const char *path, uint8_t *buf, int n) {
    n_bin_reads++; ASSERT(ends_with(path, "/data/bb_probe/physhm_creator.bin")); ASSERT(n > 18000);
    if (W.no_bin) return -1;
    int m = W.bin_n ? W.bin_n : 18000; if (m > n) m = n;
    for (int i = 0; i < m; i++) buf[i] = i < 18000 ? g_bin[i] : 0;
    return m;
}
static int f_send_local(uint16_t port, const uint8_t *buf, int n, char *why, int whyn) {
    n_send++; send_frame = cur_frame; ev('N');
    ASSERT(port == 9090); ASSERT(n == 18000); int same = 1; for (int i = 0; i < n; i++) if (buf[i] != g_bin[i]) same = 0; ASSERT(same);
    put(why, whyn, W.send_rc ? (W.send_why ? W.send_why : "connect (98) errno 61") : "sent");
    return W.send_rc;
}
static const PhOps OPS = { f_read_flag, f_open, f_unlink, f_trunc, f_map, f_unmap, f_close, f_flex, f_dm, f_vq, f_pid, f_log, f_fstat, f_fd_used,
                           f_read_text, f_write_text, f_own_alloc, f_own_free, f_flush, f_gpu_run, f_now_us, f_read_bin, f_send_local };
#define SHA_GOOD "a93561c498be5865aaa350be81c9a0d8c3a3604dca43d26165f5d6aa0c5f8fe2"
#define SHA_BAD "3496a4b7b5548726942556a34ca089d14d0f4b78bb4f21fc3438e7ef046b7efc"
static int count_lines(const char *needle) {
    int c = 0;
    for (int k = 0; k < nlines; k++) { const char *h = lines[k]; for (int i = 0; h[i]; i++) { int j = 0; while (needle[j] && h[i + j] == needle[j]) j++; if (!needle[j]) { c++; break; } } }
    return c;
}

static int has_line(const char *needle) {
    for (int k = 0; k < nlines; k++) {
        const char *h = lines[k];
        for (int i = 0; h[i]; i++) {
            int j = 0; while (needle[j] && h[i + j] == needle[j]) j++;
            if (!needle[j]) return 1;
        }
    }
    return 0;
}

static void reset(World w) {
    W = w; flex_now = 200 * MB; dm_now = 40 * MB;
    ntries = 0; anon_open = 0; n_fdq = 0; fdq_after_open = 0; cur_frame = 0; n_ready_reads = 0; nmarks = 0;
    n_calls = n_open = n_unlink = n_fstat = n_trunc = n_map = n_unmap = n_close = n_log = n_flag = 0;
    nseq = 0; seq[0] = 0;
    for (int i = 0; i < nbufs; i++) free(bufs[i]);
    nbufs = 0; va03 = va33 = 0; fd_open = 0; maps_alive = 0; touched = 0; nlines = 0; last_name[0] = 0;
    for (int i = 0; i < naraw; i++) free(araw[i]);
    naraw = 0; own_va = 0; n_own = n_own_free = n_gpu = n_flush_pool = flush_pool_before_gpu = flush_pool_after_gpu = 0;
    lost_done = 0; spoiled = 0; n_cbeat_reads = n_sig_reads = 0; n_alive = 0; alive_txt[0] = attached_txt[0] = 0; attached_frame = 0;
    n_bin_reads = n_send = 0; send_frame = 0; n_now = 0; clock_us = 0; binbuf = 0; n_binbuf = n_binbuf_free = 0;
    ph_reset_state();
}
static int streq(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }

/* run init + ticks 0..last for title, return number of runs */
static void drive(const char *title, uint32_t last) {
    ph_init(&OPS, title);
    for (uint32_t f = 0; f <= last; f++) { cur_frame = f; ph_tick(&OPS, f); }
}
static int mark_is(int k, const char *tail) {
    if (k >= nmarks) return 0;
    const char *m = marks[k]; int n = 0, t = 0; while (m[n]) n++; while (tail[t]) t++;
    if (t > n) return 0;
    for (int i = 0; i < t; i++) if (m[n - t + i] != tail[i]) return 0;
    return 1;
}
"""

TESTS = r"""
int main(void) {
    World z = {0};
    /* 1. no flag file */
    reset(z);
    drive("CUSA05571", 20000);
    ASSERT(n_flag == 1); ASSERT(g_ph_on == 0); ASSERT(n_calls == 0); ASSERT(n_log == 0);
    ASSERT(g_ph_res.ran == 0);

    /* 2. flag without this title */
    const char *others[] = { "CUSA00411\n", "CUSA055711", "xCUSA05571", "CUSA05571_x", "", "cusa05571" };
    for (int i = 0; i < 6; i++) {
        World w = z; w.flag = others[i]; reset(w);
        drive("CUSA05571", 20000);
        ASSERT(g_ph_on == 0); ASSERT(n_calls == 0); ASSERT(n_log == 0);
    }

    /* 3. PS5-like: creator pays once at ftruncate, maps free */
    {
        World w = z; w.flag = "CUSA00411 CUSA05571\n"; w.trunc_charge = 2 * MB; reset(w);
        ph_init(&OPS, "CUSA05571");
        ASSERT(g_ph_on == 1); ASSERT(n_calls == 0);
        ASSERT(n_log == 1 && has_line("armed"));
        for (uint32_t f = 0; f < PH_FRAME; f++) ph_tick(&OPS, f);
        ASSERT(n_calls == 0);
        ph_tick(&OPS, PH_FRAME);
        ASSERT(g_ph_res.ran == 1);
        ASSERT(streq(seq, "OSUTMGgmC"));
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
        ASSERT(g_ph_res.mismatch == 0);
        ASSERT(g_ph_res.verdict == PH_V_CREATOR_ONCE);
        ASSERT(g_ph_res.gpu_rc == 0);
        ASSERT(has_line("RESULT OK-FOR-STAGE-B creator-paid"));
        ASSERT(has_line("VERDICT charge: CREATOR-PAYS-ONCE"));
        ASSERT(has_line("VERDICT gpu_prot: 0x33 ACCEPTED"));
        ASSERT(has_line("VERDICT freed: yes"));
        ASSERT(has_line("/vcfg-ph-4242-1"));
        int c = n_calls;
        for (uint32_t f = PH_FRAME; f < 40000; f++) ph_tick(&OPS, f);
        ASSERT(n_calls == c);   /* once */
        ASSERT(g_ph_res.ran == 1);
    }
    /* tick that jumps over PH_FRAME still runs once */
    {
        World w = z; w.flag = "CUSA05571"; reset(w);
        ph_init(&OPS, "CUSA05571");
        ph_tick(&OPS, 3); ph_tick(&OPS, PH_FRAME + 77); ph_tick(&OPS, PH_FRAME + 78);
        ASSERT(g_ph_res.ran == 1); ASSERT(n_open == 1);
        ASSERT(g_ph_res.verdict == PH_V_NOT_IN_GAME);
        ASSERT(has_line("VERDICT charge: NOT-IN-GAME-FLEX"));
        ASSERT(has_line("RESULT OK-FOR-STAGE-B nothing-visible"));
    }

    /* 4. mapper pays */
    {
        World w = z; w.flag = "CUSA05571"; w.map_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(g_ph_res.verdict == PH_V_MAPPER_PAYS);
        ASSERT(has_line("VERDICT charge: MAPPER-PAYS"));
        ASSERT(has_line("RESULT PATH-CLOSED"));
        ASSERT(streq(seq, "OSUTMGgmC"));
    }
    {   /* charged when touched (lazy) */
        World w = z; w.flag = "CUSA05571"; w.touch_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(g_ph_res.verdict == PH_V_MAPPER_PAYS);
        ASSERT(has_line("RESULT PATH-CLOSED"));
    }
    {   /* creator pays and mapper pays too */
        World w = z; w.flag = "CUSA05571"; w.trunc_charge = 2 * MB; w.map_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(g_ph_res.verdict == PH_V_MAPPER_PAYS);
    }
    {   /* creator pays once, from the game DM instead of flex */
        World w = z; w.flag = "CUSA05571"; w.dm_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(g_ph_res.verdict == PH_V_CREATOR_DM);
        ASSERT(has_line("VERDICT charge: CREATOR-PAYS-ONCE-DM"));
        ASSERT(has_line("RESULT OK-FOR-STAGE-B creator-paid"));
    }
    {   /* noise: flex keeps falling 300 KB per query */
        World w = z; w.flag = "CUSA05571"; w.noise = 0x4b000; reset(w);
        drive("CUSA05571", 400);
        ASSERT(g_ph_res.verdict == PH_V_UNCLEAR);
        ASSERT(has_line("RESULT UNCLEAR"));
        ASSERT(streq(seq, "OSUTMGgmC"));
    }

    /* 5. failures */
    {
        World w = z; w.flag = "CUSA05571"; w.open_err = 78; w.ok_from = 99; reset(w);   /* ENOSYS */
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OOOOOOOOOO")); ASSERT(g_ph_res.verdict == PH_V_NO_PHYSHM);
        ASSERT(has_line("errno table:"));
        /* the variants, in order (sources in physhm_probe.h) */
        static const Try want[10] = {
            { 0, 1, 0, 0x0a02, 0600, 0x0c },   /* PS5 10.01 exactly */
            { 0, 1, 0, 0x0a02, 0600, 3 },      /* PS5 game-side type 3 */
            { 0, 1, 0, 0x0a02, 0600, 0 },      /* PS5 system-side type 0 / 3-argument call */
            { 0, 1, 0, 0x0202, 0600, 0x0c },   /* no O_EXCL */
            { 0, 1, 0, 0x0202, 0600, 0 },
            { 1, 0, 0, 0x0002, 0600, 0x0c },   /* FreeBSD SHM_ANON */
            { 1, 0, 0, 0x0002, 0600, 0 },
            { 0, 0, 0, 0x0a02, 0600, 0x0c },   /* no leading '/' */
            { 0, 1, 1, 0x0a02, 0600, 0x0c },   /* short name */
            { 0, 1, 0, 0x0a02, 0x0c, 0600 },   /* type third, mode fourth: last (review) */
        };
        ASSERT(ntries == 10);
        for (int k = 0; k < 10 && k < ntries; k++) {
            ASSERT(tries[k].anon == want[k].anon); ASSERT(tries[k].flags == want[k].flags);
            ASSERT(tries[k].a3 == want[k].a3); ASSERT(tries[k].a4 == want[k].a4);
            if (!want[k].anon) ASSERT(tries[k].slash == want[k].slash);
            if (!want[k].anon) ASSERT(want[k].len ? tries[k].len <= 8 : tries[k].len >= 12);
        }
        ASSERT(tries[0].len > 0 && tries[1].len > 0);
        ASSERT(has_line("errno 78")); ASSERT(has_line("RESULT NO-PHYSHM"));
        ASSERT(g_ph_res.ran == 1);
    }
    {
        World w = z; w.flag = "CUSA05571"; w.open_err = 1; w.ok_from = 99; reset(w);    /* EPERM */
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OOOOOOOOOO")); ASSERT(has_line("RESULT NO-PHYSHM"));
    }
    {   /* the console answer of the first variant (EINVAL), the third works: the old path goes on */
        World w = z; w.flag = "CUSA05571"; w.open_err = 22; w.ok_from = 2; w.trunc_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OOOSUTMGgmC")); ASSERT(ntries == 3);
        ASSERT(has_line("variant 3/10 OPENED"));
        ASSERT(has_line("RESULT OK-FOR-STAGE-B creator-paid"));
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
    }
    {   /* anonymous object (variant 6): no unlink at all */
        World w = z; w.flag = "CUSA05571"; w.open_err = 22; w.ok_from = 5; w.trunc_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OOOOOOSTMGgmC")); ASSERT(n_unlink == 0);
        ASSERT(has_line("variant 6/10 OPENED"));
        ASSERT(has_line("SHM_ANON"));
        ASSERT(has_line("RESULT OK-FOR-STAGE-B creator-paid"));
    }
    {   /* opened but fstat says it is a file: stop, no further variants, fd untouched */
        World w = z; w.flag = "CUSA05571"; w.open_err = 22; w.ok_from = 1; w.fstat_mode = 0100644; w.fd7_used = 1; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OOS")); ASSERT(fd_open == 1); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.trunc_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTC")); ASSERT(fd_open == 0);
        ASSERT(has_line("RESULT STOPPED")); ASSERT(has_line("0x80020016"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.map03_rc = (int)0x8002000c; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMC")); ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
        ASSERT(has_line("RESULT STOPPED"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.corrupt = 1; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMmC")); ASSERT(g_ph_res.mismatch == 1); ASSERT(maps_alive == 0);
        ASSERT(has_line("RESULT STOPPED"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.trunc_charge = 2 * MB; w.map33_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMGmC")); ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
        ASSERT(g_ph_res.gpu_rc == (int)0x80020016);
        ASSERT(has_line("VERDICT gpu_prot: 0x33 REFUSED"));
        ASSERT(has_line("RESULT GPU-PROT-REFUSED"));
    }
    {   /* munmap of the 0x33 view refused: do not close the object under a live mapping, keep going */
        World w = z; w.flag = "CUSA05571"; w.unmap33_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMGgm")); ASSERT(fd_open == 1);
        ASSERT(has_line("RESULT STOPPED"));
        ASSERT(has_line("left mapped"));
        ASSERT(n_unlink == 1);   /* the name went right after open: nothing named is left behind */
    }
    /* review B1: the answer of 629 is checked with fstat before anything touches the fd */
    {
        World w = z; w.flag = "CUSA05571"; w.fstat_mode = 0100644; w.fd7_used = 1; reset(w);   /* a file already open */
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OS")); ASSERT(fd_open == 1);   /* no ftruncate, no close, no unlink */
        ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.fstat_mode = 0040755; reset(w);   /* a directory, even on a free number */
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OS")); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    /* review B4: FreeBSD fstat of shared memory says S_IFREG (uipc_shm.c:229): S_IFREG size 0 is ours when its number
       was free before the sweep */
    {
        World w = z; w.flag = "CUSA05571"; w.fstat_mode = 0100600; w.trunc_charge = 2 * MB; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMGgmC")); ASSERT(n_fdq > 0); ASSERT(fdq_after_open == 0);
        ASSERT(has_line("was free before"));
        ASSERT(has_line("RESULT OK-FOR-STAGE-B creator-paid"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.fstat_mode = 0100600; w.fd7_used = 1; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OS")); ASSERT(fd_open == 1); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    {   /* no flag: no fd scan either */
        reset(z); drive("CUSA05571", 20000); ASSERT(n_fdq == 0);
    }
    {
        World w = z; w.flag = "CUSA05571"; w.fstat_size = 4096; reset(w);       /* not empty */
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OS")); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.fstat_rc = (int)0x80020009; reset(w);   /* fstat refused */
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OS")); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    /* review B2: early unlink refused -> again at the end */
    {
        World w = z; w.flag = "CUSA05571"; w.trunc_charge = 2 * MB; w.unlink_fail_first = 1; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMGgmCU"));
        ASSERT(has_line("RESULT OK-FOR-STAGE-B creator-paid"));
    }
    /* review M1: a leak decides RESULT */
    {
        World w = z; w.flag = "CUSA05571"; w.trunc_charge = 2 * MB; w.unlink_fail_all = 1; reset(w);
        drive("CUSA05571", 400);
        ASSERT(streq(seq, "OSUTMGgmCU"));
        ASSERT(has_line("RESULT LEAK")); ASSERT(!has_line("RESULT OK-FOR-STAGE-B"));
    }
    {
        World w = z; w.flag = "CUSA05571"; w.trunc_charge = 2 * MB; w.keep = 1; reset(w);
        drive("CUSA05571", 400);
        ASSERT(has_line("VERDICT freed: no"));
        ASSERT(has_line("RESULT LEAK")); ASSERT(!has_line("RESULT OK-FOR-STAGE-B"));
    }

    /* ---- stage B: the object comes from another process (the creator), the game only opens it ---- */
    {   /* flag parsing: stage=b only as a whole token next to a listed title */
        World w = z; w.flag = "CUSA05571 stage=bx"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_on == 1); ASSERT(g_ph_stage_b == 0);
        w.flag = "stage=b"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_on == 0);
        w.flag = "CUSA05571 stage=b\n"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_on == 1); ASSERT(g_ph_stage_b == 1);
        ASSERT(has_line("stage B"));
    }
    {   /* success: creator ready before frame 150, nothing charged to the game */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 0x200000;
        w.fstat_mode = 0110600; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGgmCw")); ASSERT(n_trunc == 0);
        ASSERT(ntries == 1 && tries[0].flags == 0x2 && tries[0].a3 == 0 && tries[0].a4 == 3 && tries[0].slash == 1);
        ASSERT(mark_is(0, "/physhm-b.attached")); ASSERT(mark_is(1, "/physhm-b.done"));
        ASSERT(has_line("creator pattern: 128 words, 0 wrong"));
        ASSERT(has_line("RESULT B-OTHER-PROCESS-PAYS"));
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
        int c = n_calls; for (uint32_t f = 2000; f < 9000; f++) ph_tick(&OPS, f); ASSERT(n_calls == c);
    }
    {   /* the game pays when it maps or touches the creator's object */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 0x200000;
        w.map_charge = 2 * MB; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(has_line("RESULT B-GAME-PAYS"));
        World v = w; v.map_charge = 0; v.touch_charge = 2 * MB; reset(v);
        drive("CUSA05571", 2000);
        ASSERT(has_line("RESULT B-GAME-PAYS"));
    }
    /* review B5: the game does not pay, but mmap with the GPU prot 0x33 is refused -> the path is useless for canvas,
       so a separate RESULT B-GPU-PROT-REFUSED, never the success line B-OTHER-PROCESS-PAYS */
    {
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 0x200000;
        w.fstat_mode = 0110600; w.map33_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGmCw")); ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
        ASSERT(g_ph_res.gpu_rc == (int)0x80020016);
        ASSERT(has_line("VERDICT gpu_prot: 0x33 REFUSED"));
        ASSERT(has_line("RESULT B-GPU-PROT-REFUSED"));
        ASSERT(!has_line("RESULT B-OTHER-PROCESS-PAYS"));
    }
    {   /* B5: the game pays AND 0x33 is refused -> B-GAME-PAYS wins (path closed by budget), as stage A reports
           PATH-CLOSED over GPU-PROT-REFUSED */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 0x200000;
        w.map_charge = 2 * MB; w.map33_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(has_line("RESULT B-GAME-PAYS")); ASSERT(!has_line("RESULT B-OTHER-PROCESS-PAYS"));
    }
    {   /* waits for the creator: no kernel call before ready, checks the file about once a second */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 900; w.creator_pattern = 1; w.fstat_size = 0x200000; reset(w);
        ph_init(&OPS, "CUSA05571");
        for (uint32_t f = 0; f < 900; f++) { cur_frame = f; ph_tick(&OPS, f); }
        ASSERT(n_calls == 0); ASSERT(n_ready_reads > 10 && n_ready_reads < 40);
        for (uint32_t f = 900; f < 1000; f++) { cur_frame = f; ph_tick(&OPS, f); }
        ASSERT(has_line("RESULT B-OTHER-PROCESS-PAYS"));
    }
    {   /* no creator at all: give up once, nothing taken */
        World w = z; w.flag = "CUSA05571 stage=b"; reset(w);
        drive("CUSA05571", 12000);
        ASSERT(n_calls == 0); ASSERT(has_line("RESULT B-NO-CREATOR")); ASSERT(g_ph_res.ran == 1);
    }
    {   /* open by name refused: done marker so the creator cleans up early */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.open_err = 2; w.ok_from = 99; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "Ow")); ASSERT(mark_is(0, "/physhm-b.done")); ASSERT(has_line("RESULT B-OPEN-REFUSED"));
    }
    {   /* wrong size: not the creator's object -> fd untouched, done marker */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.fstat_size = 0; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSw")); ASSERT(fd_open == 1); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
    }
    {   /* console 09.11: fstat counts the 2 MB object in 16 KB pages -> 128 is the creator's object (mode 0666) */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 128;
        w.fstat_mode = 0110666; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGgmCw")); ASSERT(n_trunc == 0);
        ASSERT(has_line("size unit: 16K pages")); ASSERT(has_line("RESULT B-OTHER-PROCESS-PAYS"));
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
    }
    {   /* bytes still say so */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 0x200000; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(has_line("size unit: bytes")); ASSERT(has_line("RESULT B-OTHER-PROCESS-PAYS"));
    }
    {   /* 64 pages = 1 MB: neither unit matches -> not ours */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 1; w.fstat_size = 64; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSw")); ASSERT(fd_open == 1); ASSERT(has_line("RESULT NOT-PHYSHM-FD"));
        ASSERT(!has_line("size unit:"));
    }
    {   /* pattern differs: stop, release, done */
        World w = z; w.flag = "CUSA05571 stage=b"; w.ready_at = 1; w.creator_pattern = 0; w.fstat_size = 0x200000; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMmCw")); ASSERT(has_line("RESULT B-NOT-SAME-OBJECT")); ASSERT(maps_alive == 0);
    }

    /* ---- stage C: the creator's 4..32 MB pool, CPU check, one GPU read/write dispatch ---- */
    {   /* flag parsing: stage=c whole token; with stage=b too, stage C wins */
        World w = z; w.flag = "CUSA05571 stage=c"; reset(w); ph_init(&OPS, "CUSA05571");
        ASSERT(g_ph_on == 1 && g_ph_stage_c == 1 && g_ph_stage_b == 0); ASSERT(has_line("stage C"));
        w.flag = "CUSA05571 stage=cx"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_stage_c == 0 && g_ph_stage_b == 0);
        w.flag = "CUSA05571 stage=b stage=c"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_stage_c == 1 && g_ph_stage_b == 0);
        w.flag = "stage=c"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_on == 0);
    }
    World c0 = z; c0.flag = "CUSA05571 stage=c"; c0.ready_at = 1; c0.creator_pattern = 1; c0.c_size = 32 * MB;
    c0.fstat_size = 2048; c0.fstat_mode = 0110666; c0.own_charge = 0x8000;
    {   /* 32 MB, size in 16 KB pages: GPU reads and writes all of it, nothing charged to the game */
        reset(c0);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAXagmCw")); ASSERT(n_trunc == 0);
        ASSERT(ntries == 1 && tries[0].flags == 0x2 && tries[0].a3 == 0 && tries[0].a4 == 3);
        ASSERT(streq(last_name, "/vcfg-phc"));
        ASSERT(mark_is(0, "/physhm-c.attached")); ASSERT(mark_is(1, "/physhm-c.done"));
        ASSERT(has_line("size unit: 16K pages")); ASSERT(has_line("creator pattern: 2048 pages, 0 wrong"));
        ASSERT(has_line("-> OK")); ASSERT(has_line("GPU write: 0 of 8388608 dwords wrong"));
        ASSERT(has_line("RESULT C-GPU-RW-OK 32")); ASSERT(n_gpu == 1);
        ASSERT(has_line("CPU passes: clflush 1000 us, pattern 1000 us, sum of 32 MB 1000 us"));
        ASSERT(has_line("CPU passes: clflush 1000 us, read check + write check of 32 MB 1000 us"));
        ASSERT(flush_pool_before_gpu >= 1 && flush_pool_after_gpu >= 1);
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0); ASSERT(n_own == 1 && n_own_free == 1);
        int c = n_calls; for (uint32_t f = 2000; f < 20000; f++) { cur_frame = f; ph_tick(&OPS, f); } ASSERT(n_calls == c);
    }
    {   /* every ladder size the creator may keep, size in bytes */
        const int64_t mbs[4] = { 4, 8, 16, 24 };
        for (int i = 0; i < 4; i++) {
            World w = c0; w.c_size = mbs[i] * MB; w.fstat_size = mbs[i] * MB; reset(w);
            drive("CUSA05571", 2000);
            ASSERT(streq(seq, "OSUwMGAXagmCw")); ASSERT(has_line("size unit: bytes"));
            char want[32] = "RESULT C-GPU-RW-OK ";
            int n = 19; if (mbs[i] >= 10) want[n++] = (char)('0' + mbs[i] / 10); want[n++] = (char)('0' + mbs[i] % 10); want[n] = 0;
            ASSERT(has_line(want));
        }
    }
    {   /* fstat names another size (the 2 MB stage B object): not ours, fd untouched */
        World w = c0; w.fstat_size = 128; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSw")); ASSERT(fd_open == 1); ASSERT(has_line("RESULT NOT-PHYSHM-FD")); ASSERT(n_gpu == 0);
    }
    {   /* ready file with a size outside the ladder: nothing opened */
        const char *bad[4] = { "vcfg-phc 1\nname /vcfg-phc\nsize 2097152\n", "vcfg-phc 1\nname /vcfg-phc\nsize 12582912\n",
                               "vcfg-phc 1\nname /vcfg-phc\nsize 67108864\n", "vcfg-phc 1\nname /vcfg-phc\n" };
        for (int i = 0; i < 4; i++) {
            World w = c0; w.c_ready = bad[i]; reset(w);
            drive("CUSA05571", 2000);
            ASSERT(n_calls == 0); ASSERT(has_line("RESULT C-BAD-READY")); ASSERT(mark_is(0, "/physhm-c.done"));
        }
    }
    {   /* no creator: give up once after PH_C_WAIT, nothing taken; a stage B ready text is not a stage C one */
        World w = c0; w.ready_at = 0; reset(w);
        drive("CUSA05571", PH_FRAME + PH_C_WAIT + 100);
        ASSERT(n_calls == 0); ASSERT(has_line("RESULT C-NO-CREATOR")); ASSERT(g_ph_res.ran == 1);
    }
    {   /* open refused */
        World w = c0; w.open_err = 2; w.ok_from = 99; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "Ow")); ASSERT(mark_is(0, "/physhm-c.done")); ASSERT(has_line("RESULT C-OPEN-REFUSED"));
    }
    {   /* creator's pattern missing: no GPU work */
        World w = c0; w.creator_pattern = 0; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMmCw")); ASSERT(has_line("RESULT C-NOT-SAME-OBJECT")); ASSERT(n_gpu == 0); ASSERT(maps_alive == 0);
    }
    {   /* 0x33 refused */
        World w = c0; w.map33_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGmCw")); ASSERT(has_line("RESULT C-GPU-PROT-REFUSED")); ASSERT(n_gpu == 0);
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
    }
    {   /* own block refused */
        World w = c0; w.own_rc = (int)0x8002000c; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAgmCw")); ASSERT(has_line("RESULT C-NO-OWN-MEM")); ASSERT(n_gpu == 0);
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
    }
    {   /* the GPU read stale data: read fails, write is fine; everything released */
        World w = c0; w.gpu_mode = 3; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAXagmCw")); ASSERT(has_line("RESULT C-GPU-READ-FAIL")); ASSERT(!has_line("C-GPU-RW-OK"));
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0); ASSERT(n_own_free == 1);
    }
    {   /* the GPU writes never reached the pool */
        World w = c0; w.gpu_mode = 4; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAXagmCw")); ASSERT(has_line("GPU read: ")); ASSERT(has_line("RESULT C-GPU-WRITE-FAIL"));
        ASSERT(!has_line("C-GPU-RW-OK")); ASSERT(maps_alive == 0); ASSERT(fd_open == 0);
    }
    {   /* no label in time: keep the views, the fd and the own block (the GPU may still write there) */
        World w = c0; w.gpu_mode = 1; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAXw")); ASSERT(has_line("RESULT C-GPU-TIMEOUT"));
        ASSERT(maps_alive == 2); ASSERT(fd_open == 1); ASSERT(n_own_free == 0); ASSERT(mark_is(1, "/physhm-c.done"));
        int c = n_calls; for (uint32_t f = 2000; f < 9000; f++) ph_tick(&OPS, f); ASSERT(n_calls == c);
    }
    {   /* submit error: the same, an ambiguous failure may leave work in the ring */
        World w = c0; w.gpu_mode = 2; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAXw")); ASSERT(has_line("RESULT C-GPU-SUBMIT-FAIL")); ASSERT(maps_alive == 2);
        ASSERT(n_own_free == 0);
    }
    {   /* review C2d: no safe moment -> nothing submitted, so everything is released */
        World w = c0; w.gpu_mode = 5; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(streq(seq, "OSUwMGAXagmCw")); ASSERT(has_line("RESULT C-NO-SAFE-MOMENT")); ASSERT(has_line("NOT SUBMITTED"));
        ASSERT(maps_alive == 0); ASSERT(fd_open == 0); ASSERT(n_own_free == 1); ASSERT(mark_is(1, "/physhm-c.done"));
        ASSERT(!has_line("C-GPU-RW-OK")); ASSERT(!has_line("GPU read:"));
    }
    {   /* the game pays for the mappings: GPU worked, path closed */
        World w = c0; w.map_charge = 2 * MB; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(has_line("RESULT C-GAME-PAYS 32")); ASSERT(!has_line("C-GPU-RW-OK"));
    }
    {   /* noise: unclear */
        World w = c0; w.noise = 0x14000; reset(w);
        drive("CUSA05571", 2000);
        ASSERT(has_line("RESULT C-UNCLEAR 32"));
    }

    /* ---- review C2b: the submit moment ---- */
    {   /* a flip at 10 ms, the next at 43 ms: submit 4 ms after the first, no second change */
        mo_reset(); mo_at[0] = 10000; mo_at[1] = 43000; mo_n = 2;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.seen && m.quiet); ASSERT(m.f_from == 500 && m.f_flip == 501); ASSERT(m.again == 0);
        ASSERT(m.t_flip >= 10000 && m.t_flip < 10300); ASSERT(m.t_end >= 14000 && m.t_end < 14400);
        ASSERT(mo_flips() == 501);   /* the next flip is still ~29 ms away at the submit */
    }
    {   /* a second change 2 ms after the first (two flips close together): the quiet time starts again */
        mo_reset(); mo_at[0] = 10000; mo_at[1] = 12000; mo_at[2] = 45000; mo_n = 3;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.quiet); ASSERT(m.again == 1); ASSERT(m.f_flip == 502);
        ASSERT(m.t_flip >= 12000 && m.t_flip < 12300); ASSERT(m.t_end >= 16000 && m.t_end < 16400);
    }
    {   /* no flip at all: give up at 100 ms */
        mo_reset(); mo_n = 0;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(!m.seen && !m.quiet); ASSERT(m.t_end >= 100000 && m.t_end < 100400);
    }
    {   /* a change every 3 ms: never quiet, give up at 100 ms */
        mo_reset(); for (int i = 0; i < 40; i++) mo_at[i] = 1000 + 3000u * (uint64_t)i; mo_n = 40;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.seen && !m.quiet); ASSERT(m.again >= 30); ASSERT(m.t_end >= 100000 && m.t_end < 100400);
    }
    {   /* review C2c: a frame-generation frame - the hook sleeps 20 ms after g_flips++ (shq), submits, holds; the moment
           waits until no thread is in a submit hook */
        mo_reset(); mo_at[0] = 10000; mo_at[1] = 43000; mo_n = 2; mo_b0[0] = 9990; mo_b1[0] = 30000; mo_nb = 1;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.quiet); ASSERT(m.busy_seen > 100); ASSERT(!m.busy_last); ASSERT(m.f_flip == 501);
        ASSERT(m.t_end >= 30000 && m.t_end < 30400);
        ASSERT(mo_flips() == 501);
    }
    {   /* C2c: one hook stay covers the whole FG frame (inc/dec bracket flip_inner_ex: sleep, submit, half-frame hold,
           second submit): the moment comes only after it */
        mo_reset(); mo_at[0] = 10000; mo_n = 1; mo_b0[0] = 10000; mo_b1[0] = 27000; mo_nb = 1;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.quiet); ASSERT(m.t_end >= 27000 && m.t_end < 27400);
    }
    {   /* C2c: a thread stays in a hook: the limit, logged as such */
        mo_reset(); mo_at[0] = 10000; mo_n = 1; mo_b0[0] = 10000; mo_b1[0] = 5000000; mo_nb = 1;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        /* review C2d: the search goes on to 1 s, then no safe moment (the caller does not submit) */
        ASSERT(m.seen && !m.quiet && m.busy_last && m.no_safe); ASSERT(m.busy_seen > 5000);
        ASSERT(m.t_end >= 1000000 && m.t_end < 1000400);
    }
    {   /* C2c: the table is not asked before a flip and the quiet time (a thread in a hook before the flip is the
           game's previous frame) */
        mo_reset(); mo_at[0] = 10000; mo_n = 1; mo_b0[0] = 0; mo_b1[0] = 9000; mo_nb = 1;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.quiet); ASSERT(m.busy_seen == 0); ASSERT(mo_busy_calls == 1); ASSERT(m.t_end >= 14000 && m.t_end < 14400);
    }
    {   /* C2d: a thread in a hook from 10 to 300 ms: past the 100 ms limit the search goes on and finds the moment */
        mo_reset(); mo_at[0] = 10000; mo_n = 1; mo_b0[0] = 10000; mo_b1[0] = 300000; mo_nb = 1;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.quiet && !m.no_safe); ASSERT(m.t_end >= 300000 && m.t_end < 300400);
    }
    {   /* C2d: busy, then the next flips: a new window each time; the hook stays busy after every flip -> no_safe */
        mo_reset(); for (int i = 0; i < 40; i++) mo_at[i] = 10000 + 33000u * (uint64_t)i; mo_n = 40;
        for (int i = 0; i < 4; i++) { mo_b0[i] = 0; mo_b1[i] = 2000000; } mo_nb = 4;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.no_safe && !m.quiet); ASSERT(m.again >= 25); ASSERT(m.t_end >= 1000000 && m.t_end < 1000400);
    }
    {   /* C2d: flips every 3 ms with an empty table and no flip at all keep the 100 ms limit and are not no_safe */
        mo_reset(); for (int i = 0; i < 40; i++) mo_at[i] = 1000 + 3000u * (uint64_t)i; mo_n = 40;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(!m.quiet && !m.no_safe && m.t_end < 100400);
        mo_reset(); m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(!m.seen && !m.no_safe && m.t_end < 100400);
    }
    {   /* a flip in the last 4 ms of the limit: not quiet in time, the limit holds */
        mo_reset(); mo_at[0] = 98000; mo_n = 1;
        PhMoment m = ph_c_moment(mo_flips, mo_busy, mo_now, mo_nap);
        ASSERT(m.seen && !m.quiet); ASSERT(m.t_end >= 100000 && m.t_end < 100400);
    }


    /* ---- stage D ---- */
    {   /* SHA-256 known vectors (FIPS 180-4 examples): one block, two blocks of padding, 1000 x 'a' */
        uint8_t o[32]; static const uint8_t abc_want[4] = { 0xba, 0x78, 0x16, 0xbf };
        ph_sha256((const uint8_t *)"abc", 3, o);
        ASSERT(o[0] == abc_want[0] && o[1] == abc_want[1] && o[2] == abc_want[2] && o[3] == abc_want[3] && o[31] == 0xad);
        ph_sha256((const uint8_t *)"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", 56, o);
        ASSERT(o[0] == 0x24 && o[1] == 0x8d && o[2] == 0x6a && o[3] == 0x61 && o[31] == 0xc1);
        ph_sha256((const uint8_t *)"", 0, o);
        ASSERT(o[0] == 0xe3 && o[1] == 0xb0 && o[31] == 0x55);
    }
    {   /* flag parsing: stage=d wins over c and b; autostart only with stage=d */
        World w = z; w.flag = "CUSA05571 stage=c stage=d"; reset(w); ph_init(&OPS, "CUSA05571");
        ASSERT(g_ph_stage_d == 1 && g_ph_stage_c == 0 && g_ph_stage_b == 0 && g_ph_d.autostart == 0);
        w.flag = "CUSA05571 stage=d autostart"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_d.autostart == 1);
        ASSERT(has_line("autostart"));
        w.flag = "CUSA05571 stage=c autostart"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_stage_c == 1 && g_ph_d.autostart == 0);
        w.flag = "CUSA05571 stage=dx"; reset(w); ph_init(&OPS, "CUSA05571"); ASSERT(g_ph_stage_d == 0);
    }
    World d0 = z; d0.flag = "CUSA05571 stage=d"; d0.d = 1; d0.ready_at = 300; d0.creator_pattern = 1; d0.c_size = 32 * MB;
    d0.fstat_size = 2048; d0.fstat_mode = 0110666; d0.own_charge = 0x8000;
    {   /* D1 keep: held for the session, check 1 at once, check 2 ~60 s later, heartbeat and samples */
        reset(d0);
        drive("CUSA05571", 300 + 2400);   /* 80 s after the ready file */
        ASSERT(n_open == 1); ASSERT(streq(last_name, "/vcfg-phd")); ASSERT(n_trunc == 0);
        ASSERT(maps_alive == 2); ASSERT(fd_open == 1); ASSERT(n_close == 0); ASSERT(n_unmap == 0);   /* held */
        ASSERT(n_gpu == 2); ASSERT(n_own == 2 && n_own_free == 2);
        ASSERT(mark_is(0, "/physhm-d.attached")); ASSERT(nmarks == 1);   /* never done */
        ASSERT(streq(attached_txt, "attached\npid 4242\n")); ASSERT(attached_frame == 300);
        ASSERT(has_line("check 1: GPU read: ") && has_line("check 1 OK"));
        ASSERT(has_line("check 2: the pool still holds check 1's GPU pattern: 0 of 8388608 dwords wrong"));
        ASSERT(has_line("check 2: GPU read: ") && has_line("check 2: GPU write: 0 of 8388608"));
        ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32")); ASSERT(count_lines("RESULT ") == 1);
        ASSERT(n_alive >= 80 && n_alive <= 83); ASSERT(has_line("D SAMPLE +10 s")); ASSERT(count_lines("D SAMPLE") >= 7);
        ASSERT(alive_txt[0] == 'v' && has_line("creator there") && !has_line("creator left"));
        /* the pool now holds check 2's GPU pattern (the same memory under both views) */
        volatile uint32_t *q = (volatile uint32_t *)va03; ASSERT(q[12345] == (0x50484332u ^ 12345u));
    }
    {   /* check 2 comes no earlier than ~60 s after check 1 */
        reset(d0); drive("CUSA05571", 300 + 1790);
        ASSERT(n_gpu == 1); ASSERT(!has_line("RESULT"));
        for (uint32_t f = 2091; f < 2200; f++) { cur_frame = f; ph_tick(&OPS, f); }
        ASSERT(n_gpu == 2); ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32"));
    }
    {   /* D2 early: the creator leaves after attach; the object stays valid and the game does not pay */
        World w = d0; w.early = 1; w.left_at = 305; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("mode early")); ASSERT(has_line("creator left (ready file gone)"));
        ASSERT(has_line("RESULT D-EARLY-OK-NOT-GAME 32")); ASSERT(maps_alive == 2 && fd_open == 1);
        ASSERT(!has_line("WARNING"));
    }
    {   /* D2 early: the game pays once the creator is gone */
        World w = d0; w.early = 1; w.left_at = 305; w.left_pay = 1; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("RESULT D-EARLY-GAME-PAYS 32")); ASSERT(has_line("-32768 KB vs before open"));
    }
    {   /* D2 early: the object's memory is lost when the creator leaves */
        World w = d0; w.early = 1; w.left_at = 305; w.left_lose = 1; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("RESULT D-EARLY-LOST 32")); ASSERT(has_line("dwords wrong (first at dword 0) -> LOST"));
    }
    {   /* D2 early, but the creator never leaves: no early measurement */
        World w = d0; w.early = 1; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("RESULT D-EARLY-CREATOR-STAYED 32"));
    }
    {   /* keep, but the creator released while the game runs: a warning, the game's views stay valid */
        World w = d0; w.left_at = 900; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("WARNING: mode keep, but the creator released")); ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32"));
    }
    {   /* check 2 without a safe moment: nothing submitted, the data were kept */
        World w = d0; w.gpu2_mode = 5; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("RESULT D-KEEP-NO-SAFE-MOMENT 32")); ASSERT(n_own_free == 2); ASSERT(maps_alive == 2);
    }
    {   /* check 2: the GPU reads stale data -> LOST (read) */
        World w = d0; w.gpu2_mode = 3; reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(has_line("RESULT D-KEEP-LOST 32 (check 2 GPU-READ-FAIL)"));
    }
    {   /* check 2 stuck: everything kept */
        World w = d0; w.gpu2_mode = 1; reset(w);
        drive("CUSA05571", 300 + 2400);
        ASSERT(has_line("RESULT D-KEEP-GPU-STUCK 32")); ASSERT(n_own_free == 1); ASSERT(maps_alive == 2); ASSERT(n_gpu == 2);
    }
    {   /* a charge that comes after check 2 */
        World w = d0; w.late_pay_at = 2400; reset(w);
        drive("CUSA05571", 300 + 2600);
        /* verdict fix: long-session drift is information, never a GAME-PAYS result */
        ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32")); ASSERT(!has_line("D-LATE-GAME-PAYS"));
        ASSERT(!has_line("GAME-PAYS")); ASSERT(count_lines("INFO long-session drift") == 1);
    }
    {   /* verdict fix: the game's own 32 MB allocation while holding, BEFORE check 2 (the console's level load 10..20 s
           after the open): was D-KEEP-GAME-PAYS, is OK-NOT-GAME + one information line */
        World w = d0; w.late_pay_at = 700; reset(w);
        drive("CUSA05571", 300 + 2600);
        ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32")); ASSERT(!has_line("GAME-PAYS"));
        ASSERT(count_lines("INFO long-session drift") == 1);
        ASSERT(has_line("INFO long session: game flex -32768 KB"));
    }
    {   /* verdict fix: a charge at our own map (the short open window) is still the game paying */
        World w = d0; w.map_charge = 32 * MB; reset(w);
        drive("CUSA05571", 300 + 2600);
        ASSERT(has_line("RESULT D-KEEP-GAME-PAYS 32")); ASSERT(!has_line("OK-NOT-GAME"));
    }
    {   /* verdict fix, mode early: a drop long after the creator left is not its leaving */
        World w = d0; w.early = 1; w.left_at = 305; w.late_pay_at = 900; reset(w);
        drive("CUSA05571", 300 + 2600);
        ASSERT(has_line("RESULT D-EARLY-OK-NOT-GAME 32")); ASSERT(!has_line("GAME-PAYS"));
    }
    {   /* check 1 stuck: held for the session (heartbeat goes on), no check 2 */
        World w = d0; w.gpu_mode = 1; reset(w);
        drive("CUSA05571", 300 + 2400);
        ASSERT(has_line("RESULT D-GPU-STUCK at check 1")); ASSERT(n_gpu == 1); ASSERT(maps_alive == 2 && fd_open == 1);
        ASSERT(n_alive > 70); ASSERT(nmarks == 1);
    }
    {   /* check 1 read fail: everything released, done, no heartbeat */
        World w = d0; w.gpu_mode = 3; reset(w);
        drive("CUSA05571", 300 + 2400);
        ASSERT(has_line("RESULT D-GPU-READ-FAIL at check 1")); ASSERT(maps_alive == 0 && fd_open == 0);
        ASSERT(mark_is(1, "/physhm-d.done")); ASSERT(n_alive == 1); ASSERT(n_gpu == 1);   /* one beat before check 1 only */
    }
    {   /* check 1 no safe moment: released too (the GPU got nothing) */
        World w = d0; w.gpu_mode = 5; reset(w);
        drive("CUSA05571", 300 + 400);
        ASSERT(has_line("RESULT D-NO-SAFE-MOMENT at check 1")); ASSERT(maps_alive == 0 && fd_open == 0);
    }
    {   /* setup failures: attached is never written before both views */
        World w = d0; w.map33_rc = (int)0x80020016; reset(w);
        drive("CUSA05571", 400);
        ASSERT(has_line("RESULT D-GPU-PROT-REFUSED")); ASSERT(mark_is(0, "/physhm-d.done")); ASSERT(nmarks == 1);
        ASSERT(maps_alive == 0 && fd_open == 0); ASSERT(n_gpu == 0);
        w = d0; w.creator_pattern = 0; reset(w); drive("CUSA05571", 400);
        ASSERT(has_line("RESULT D-NOT-SAME-OBJECT")); ASSERT(maps_alive == 0 && fd_open == 0);
        w = d0; w.open_err = 2; w.ok_from = 99; reset(w); drive("CUSA05571", 400);
        ASSERT(has_line("RESULT D-OPEN-REFUSED")); ASSERT(mark_is(0, "/physhm-d.done"));
        w = d0; w.fstat_size = 128; reset(w); drive("CUSA05571", 400);
        ASSERT(has_line("RESULT NOT-PHYSHM-FD")); ASSERT(fd_open == 1); ASSERT(n_map == 0);
        w = d0; w.own_rc = (int)0x8002000c; reset(w); drive("CUSA05571", 400);
        ASSERT(has_line("RESULT D-NO-OWN-MEM at check 1")); ASSERT(maps_alive == 0 && fd_open == 0);
    }
    {   /* no creator: give up after PH_C_WAIT frames, nothing taken, no send without autostart */
        World w = d0; w.ready_at = 0; reset(w);
        drive("CUSA05571", PH_FRAME + PH_C_WAIT + 100);
        ASSERT(n_calls == 0); ASSERT(has_line("RESULT D-NO-CREATOR")); ASSERT(n_send == 0); ASSERT(n_bin_reads == 0);
    }
    /* ---- D3 autostart ---- */
    World a0 = d0; a0.flag = "CUSA05571 stage=d autostart"; a0.sig = "size 18000\nsha256 " SHA_GOOD "\n";
    {   /* no creator alive: the checked .bin is sent once, then the creator's pool is held as in D1 */
        make_bin(1); reset(a0);
        drive("CUSA05571", 300 + 2000);
        ASSERT(n_send == 1); ASSERT(send_frame == PH_FRAME); ASSERT(has_line("AUTOSTART SENT 18000 bytes to 127.0.0.1:9090"));
        ASSERT(has_line("matches 64 hex digits")); ASSERT(spoiled); ASSERT(seq[0] == 's' && seq[1] == 'N');
        ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32")); ASSERT(n_binbuf == 1 && n_binbuf_free == 1);
    }
    {   /* no buffer for the .bin: refused, nothing read or sent */
        World w = a0; w.no_binbuf = 1; make_bin(1); reset(w); drive("CUSA05571", 400);
        ASSERT(n_send == 0 && n_bin_reads == 0); ASSERT(has_line("AUTOSTART REFUSED: no buffer"));
    }
    {   /* a 16-digit prefix is enough; upper case too */
        World w = a0; static char sg[64]; const char *src = "size 18000\nsha256 " SHA_GOOD; int k = 0;
        for (; src[k] && k < 18 + 16; k++) sg[k] = (src[k] >= 'a' && src[k] <= 'f' && k >= 18) ? (char)(src[k] - 32) : src[k];
        sg[k] = 0; w.sig = sg; make_bin(1); reset(w);
        drive("CUSA05571", 400);
        ASSERT(n_send == 1); ASSERT(has_line("matches 16 hex digits"));
    }
    {   /* a creator is alive (its cbeat counts): never sent, its pool is used */
        World w = a0; w.peer = 2; make_bin(1); reset(w);
        drive("CUSA05571", 300 + 2000);
        ASSERT(n_send == 0); ASSERT(n_bin_reads == 0); ASSERT(has_line("a creator is alive")); ASSERT(!spoiled);
        ASSERT(has_line("RESULT D-KEEP-OK-NOT-GAME 32"));
    }
    {   /* a stale cbeat (a dead creator's): sent after watching it for 2 s */
        World w = a0; w.peer = 1; make_bin(1); reset(w);
        drive("CUSA05571", 400);
        ASSERT(n_send == 1); ASSERT(send_frame >= PH_FRAME + 59 && send_frame <= PH_FRAME + 62); ASSERT(has_line("is stale"));
    }
    {   /* refusals: nothing is sent */
        const char *sigs[5] = { "size 17999\nsha256 " SHA_GOOD "\n", "size 18000\nsha256 " SHA_BAD "\n",
                                "size 18000\nsha256 0123456789abcde\n", "size 18000\n", "sha256 " SHA_GOOD "\n" };
        const char *whys[5] = { "size differs", "sha256 differs", "no sha256 prefix", "no sha256 prefix", "size differs" };
        for (int i = 0; i < 5; i++) {
            World w = a0; w.sig = sigs[i]; make_bin(1); reset(w); drive("CUSA05571", 400);
            ASSERT(n_send == 0); ASSERT(has_line("AUTOSTART REFUSED")); ASSERT(has_line(whys[i]));
        }
        World w = a0; w.sig = "size 18000\nsha256 " SHA_BAD "\n"; make_bin(0); reset(w); drive("CUSA05571", 400);
        ASSERT(n_send == 0); ASSERT(has_line("not a stage D creator"));
        w = a0; w.no_sig = 1; make_bin(1); reset(w); drive("CUSA05571", 400);
        ASSERT(n_send == 0); ASSERT(has_line("no /data/bb_probe/physhm_creator.sig"));
        w = a0; w.no_bin = 1; reset(w); drive("CUSA05571", 400);
        ASSERT(n_send == 0); ASSERT(has_line("no /data/bb_probe/physhm_creator.bin"));
        w = a0; w.bin_n = PH_D_BIN_MAX + 1; make_bin(1); reset(w); drive("CUSA05571", 400);
        ASSERT(n_send == 0); ASSERT(has_line("size out of range"));
    }
    {   /* the send fails (the game cannot reach 9090): logged, never retried, the wait for a creator ends as usual */
        World w = a0; w.send_rc = -2; w.ready_at = 0; make_bin(1); reset(w);
        drive("CUSA05571", PH_FRAME + PH_C_WAIT + 100);
        ASSERT(n_send == 1); ASSERT(has_line("AUTOSTART SEND FAILED rc -2 at connect (98) errno 61"));
        ASSERT(has_line("RESULT D-NO-CREATOR")); ASSERT(n_open == 0);
        ASSERT(has_line("errno 61 = connection refused")); ASSERT(!has_line("no connection to 127.0.0.1"));
    }
    {   /* -2 without ECONNREFUSED (no answer in 2 s; SO_ERROR 60): a hint without the errno-61 claim */
        const char *whys[] = { "connect (98) poll 0 errno 0", "connect (98) SO_ERROR 60 errno 0", "connect (98) errno 610" };
        for (int k = 0; k < 3; k++) {
            World w = a0; w.send_rc = -2; w.send_why = whys[k]; w.ready_at = 0; make_bin(1); reset(w);
            drive("CUSA05571", PH_FRAME + PH_C_WAIT + 100);
            ASSERT(n_send == 1); ASSERT(has_line("no connection to 127.0.0.1:9090 (see the reason above)"));
            ASSERT(!has_line("errno 61 = connection refused"));
        }
        World w = a0; w.send_rc = -2; w.send_why = "connect (98) SO_ERROR 61 errno 0"; w.ready_at = 0; make_bin(1); reset(w);
        drive("CUSA05571", PH_FRAME + PH_C_WAIT + 100);
        ASSERT(has_line("errno 61 = connection refused"));
    }
    {   /* a ready file of an older session is spoiled before the send, so the plugin waits for the new creator */
        World w = a0; w.old_ready = 1; w.ready_at = 600; make_bin(1); reset(w);
        drive("CUSA05571", 599);
        ASSERT(n_open == 0); ASSERT(spoiled);
        drive("CUSA05571", 700);
        ASSERT(n_open == 1); ASSERT(attached_frame == 600);
        World v = d0; v.old_ready = 1; v.ready_at = 600; reset(v);   /* without autostart nothing spoils it: the old text is read */
        drive("CUSA05571", 200);
        ASSERT(n_open == 1);
    }
    if (g_fail) { printf("physhm probe tests: FAILED\n"); exit(1); }
    printf("physhm probe tests: all passed\n");
    return 0;
}
"""


def static_checks():
    code = re.sub(r"//[^\n]*", "", PH_H)
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    for bad in ("/dev/dmem", "fork", "SetGameDirectMemoryLimit", "EnableDmemAliasing", "ProtectDirectMemoryForPID",
                "sceGnm", "Submit", "MapDirectMemory", "AllocateDirectMemory", "budget", "MAP_FIXED"):
        assert bad not in code, f"physhm_probe.h must not use {bad}"
    # stage C: the only GPU submission goes through main.c vout_submit_dcb (the original sceGnmSubmitCommandBuffers),
    # once, inside ph_ps4_gpu_run; the core never submits by itself
    assert code.count("vout_submit_dcb(") == 2, "one declaration + one call"
    gpu = between(code, "static int ph_ps4_gpu_run(", "\n}\n")
    assert "vout_submit_dcb(dcb, ndw)" in gpu
    # review C2b: the submit moment comes from ph_c_moment (core, tested below) on g_flips, before the submit
    assert gpu.find("ph_c_moment(ph_ps4_flips, ph_ps4_in_hook, ph_ps4_now_us, ph_ps4_nap)") >= 0
    # review C2d: no_safe -> no vout_submit_dcb at all, gpu_run returns 2
    assert re.search(r"if \(!mo\.no_safe\) \{[^}]*vout_submit_dcb\(dcb, ndw\);", gpu)
    assert "if (mo.no_safe) return 2;" in gpu
    hook = between(code, "static int ph_ps4_in_hook(", "\n}\n")
    assert "__atomic_load_n(&g_in_submit_tid[i], __ATOMIC_ACQUIRE)" in hook and "VCFG_TLS_SLOTS" in hook
    # g_in_submit_tid / VCFG_TLS_SLOTS are declared in main.c before debug_hooks.h (and so physhm_probe.h) is included
    assert MAIN_C.find("static volatile int g_in_submit_tid[VCFG_TLS_SLOTS];") < MAIN_C.find('#include "debug_hooks.h"')
    assert gpu.find("ph_c_moment(") < gpu.find("vout_submit_dcb(dcb, ndw)")
    assert "__atomic_load_n(&g_flips, __ATOMIC_ACQUIRE)" in between(code, "static uint32_t ph_ps4_flips(", "\n")
    assert re.search(r"#define PH_C_FLIP_WAIT_US 100000u", CORE) and re.search(r"#define PH_C_QUIET_US 4000u", CORE)
    own = between(code, "static int ph_ps4_own_alloc(", "\n}\n")
    assert "__atomic_add_fetch(&g_own_alloc" in own and "__atomic_sub_fetch(&g_own_alloc" in own and "g_own_alloc++" not in own
    assert "vout_submit_dcb" not in CORE and "gpu_run(" in CORE
    assert CORE.count("o->gpu_run(") == 2, "one dispatch per stage C run, one per stage D check"
    assert between(CORE, "static int ph_d_gpu(", "\n}\n").count("o->gpu_run(") == 1
    # stage D: the session pool is never unmapped while holding (only ph_d_release, before the hold, frees it)
    hold = between(CORE, "static void ph_d_hold(", "\n}\n")
    assert "unmap" not in hold and "close_fd" not in hold and "own_free" not in hold
    # D3: one send, from ph_d_autostart only, after the checks; the send runs raw BSD socket syscalls only
    assert CORE.count("o->send_local(") == 1 and "o->send_local(" in between(CORE, "static void ph_d_autostart_in(", "\n}\n")
    send = between(code, "static int ph_ps4_send_local(", "\n}\n")
    n6 = set(int(n) for n in re.findall(r"ph_syscall6\(\s*(\d+)", code))
    assert n6 == {6, 92, 97, 98, 105, 118, 133, 134, 209}, n6
    assert set(int(n) for n in re.findall(r"ph_syscall6\(\s*(\d+)", send)) == n6, "socket syscalls only in the send"
    assert re.search(r"133, s, [^;]*0x20000\s*,\s*0, 0, &err\)", send) and "sa.addr[0] = 127; sa.addr[3] = 1;" in send
    assert "sceNet" not in code and "socket(" not in code.replace("ph_ps4_send_local", ""), "no libSceNet / libkernel socket import"
    assert "g_ph_stage_d ? PH_D_LINES : PH_LINES_MAX" in code
    assert "#include \"physhm_shader.h\"" in PH_H
    assert re.search(r"static int32_t vout_submit_dcb\(uint32_t \*mine, uint32_t n_dwords\)", MAIN_C)
    nums = set(int(n) for n in re.findall(r"ph_syscall\(\s*(\d+)", code))
    assert nums and nums <= {20, 629, 630}, f"raw syscalls {nums}"
    assert re.search(r"#define\s+PH_MAP_SHARED\s+0x1\b", PH_H), "MAP_SHARED only, no MAP_FIXED"
    assert re.search(r"#define\s+PH_SIZE\s+0x200000u?\b", PH_H), "2 MB"
    assert re.search(r"#define\s+PH_CALL\(x\)\s+do\s*\{\s*if\s*\(g_ph_on\)", PH_H), "PH_CALL gated by g_ph_on"
    # plugin hooks: include, install, io thread tick, fallback for the host replay harness
    assert '#include "physhm_probe.h"' in HOOKS_H
    inst = between(HOOKS_H, "static void debug_hooks_install(void)", "static void debug_hooks_remove(void)")
    assert "ph_install();" in inst
    assert re.search(r"#ifndef PH_CALL\s*\n#define PH_CALL\(x\) do \{ \} while \(0\)", HOOKS_H)
    io = between(MAIN_C, "static void *io_thread(void *arg)", "static void *mon_thread(void *arg)")
    assert "PH_CALL(ph_io_tick());" in io
    flip = between(MAIN_C, "static int32_t flip_inner_ex(", "\n}\n")
    assert "ph_" not in flip, "never in the flip path"
    refs = [l for l in MAIN_C.splitlines() if re.search(r"\bph_|g_ph_|PH_CALL", l)]
    assert refs == ["        PH_CALL(ph_io_tick());   // physhm probe (stage A): once, off unless /data/bb_probe/physhm_probe lists the title"], refs
    hrefs = [l.strip() for l in HOOKS_H.splitlines() if re.search(r"\bph_|g_ph_|PH_CALL|physhm", l)]
    assert len(hrefs) == 5, hrefs


def shader_check(cfg):
    """physhm_shader.h must be what gen_shaders.py makes of physhm_shaders/phc.ll (skipped without llc)."""
    llc = cfg.get("llc_gfx700") or cfg.get("llc")
    if not llc or not pathlib.Path(llc).exists():
        print("physhm shader check skipped (no llc)")
        return
    out = pathlib.Path(tempfile.mkdtemp(prefix="physhm_sh_")) / "physhm_shader.h"
    subprocess.run([cfg["python"], "-I", str(ROOT / "classic" / "gen_shaders.py"), llc, str(ROOT / "classic" / "physhm_shaders"),
                    str(out)], check=True, capture_output=True)
    assert out.read_text(encoding="utf-8") == PH_SHADER_H.replace("\r\n", "\n"), "physhm_shader.h is stale: regenerate it"
    print("physhm shader check: physhm_shader.h matches phc.ll")


def main():
    static_checks()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    out = pathlib.Path(tempfile.mkdtemp(prefix="physhm_test_"))
    src = out / "t.c"
    src.write_text(PRELUDE + PH_SHADER_H.replace("#pragma once", "") + CORE + FAKES + TESTS, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    bc = out / "t.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-Wall", "-Wextra", "-Werror",
                    "-Wno-format", "-fno-builtin", "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)
    shader_check(cfg)


if __name__ == "__main__":
    main()
