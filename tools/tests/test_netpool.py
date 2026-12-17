#!/usr/bin/env python3
"""netpool (classic/source/netpool.h): host tests of the core with a fake kernel layer.

The netpool core (between "/* netpool core */" and "/* end netpool core */") is compiled for the host together with the
physhm core it builds on (clang -> LLVM bitcode -> lli, as test_physhm_probe.py); the creator, the BinLoader and the
physhm syscalls are fakes behind PhOps.

1. Allocator: alignment (power of two, at least 256 bytes), exact fit, exhaustion (-1, nothing taken), no overlap.
2. Plan for the real group sizes of canvas_plan.h: 32 / 24 MB hold the whole canvas pool, 16 MB all but the history,
   8 MB the history alone, 4 MB / 0 nothing; every group on the 64 KB grid, inside the pool, no overlap.
3. Fit decision (pool + free game memory) for a tight title (the frame-120 numbers of the CUSA13323 trace: 0x1d0000 free
   + the 8 MB display reserve) and a roomy one, for every pool size; the fallback (NP_FIT_NONE) when the game part does
   not fit.
4. Flag file: all / 1 / *, lists with any separators, a regional family, off for 0 / empty / other titles.
5. Service: off = no kernel call; the happy path (one send, the 0x03 view only for the check, 0x33 kept, attached after
   the maps, weights + code written once at the plan's offsets before READY, heartbeat, nothing freed while holding);
   pool absent (no creator: FAILED after 6 s, one send, nothing opened); late arrival (the frame-120 hold is bounded;
   a pool after the hold is held but reported unused); a live creator (its pool is opened, nothing sent); an older
   session's creator (told to leave, then one send); a stale cbeat; the charge verdict (a charge at open / map = the game
   pays -> released; a 32 MB drop 15 s later = information); every refusal releases what was taken; pool sizes 4 / 8 /
   16 MB.
6. cv_addr of canvas_live.h: without netpool groups the addresses of the build before (full, lite, pc-lite); with them
   the pool's.
7. Source guards: no GPU submit, no socket code of its own, no retry loop in netpool.h; main.c reaches the service only
   through np_start (first flip), NP_HOLD (frame-120 set-up) and the canvas decision; canvas_build_locked is untouched.
"""
import json
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
PH_H = (SRC / "physhm_probe.h").read_text(encoding="utf-8")
NP_H = (SRC / "netpool.h").read_text(encoding="utf-8")
PH_SHADER_H = (SRC / "physhm_shader.h").read_text(encoding="utf-8")
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8")
LIVE_H = (SRC / "canvas_live.h").read_text(encoding="utf-8")
PLAN_H = (SRC / "canvas_plan.h").read_text(encoding="utf-8")


def between(src, a, b):
    s = src.find(a)
    assert s >= 0, f"marker not found: {a}"
    e = src.find(b, s)
    assert e > s, f"marker not found: {b}"
    return src[s:e]


def define(name, src=PLAN_H):
    m = re.search(rf"^#define {name} (.+)$", src, re.M)
    assert m, name
    return f"#define {name} {m.group(1)}\n"


PH_CORE = between(PH_H, "/* physhm core */", "/* end physhm core */")
NP_CORE = between(NP_H, "/* netpool core */", "/* end netpool core */")
CV_DEFS = "".join(define(n) for n in (
    "CV_WEIGHT_OFFSET", "CV_HISTORY_OFFSET", "CV_CODE_OFFSET", "CV_DEPTH_A_OFFSET", "CV_POOL_BYTES", "CV_WEIGHT_BYTES",
    "CV_CODE_ALL_BYTES", "CV_CODE_HY_BYTES", "CV_PCL_SCRATCH_BYTES"))
CV_DEFS += "".join(define(n, LIVE_H) for n in ("CV_LITE_POOL_RING", "CV_LITE_POOL_HIST", "CV_LITE_FLEX_BYTES", "CV_PCL_DEPTH",
                                              "CV_PCL_CODE", "CV_PCL_HIST"))
CV_ADDR = between(LIVE_H, "static uint64_t cv_addr(uint32_t off)", "static uint8_t *cv_ptr")
CV_NP_STATE = between(LIVE_H, "#ifndef VCFG_NP_STATE_DEFINED", "/* The CPU reads a few bytes")

PRELUDE = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
extern int printf(const char *, ...);
extern int _vsnprintf(char *, size_t, const char *, va_list);
extern void *malloc(size_t);
extern void free(void *);
#define vsnprintf _vsnprintf
extern void *memcpy(void *, const void *, size_t);
extern void *memset(void *, int, size_t);
extern int strcmp(const char *, const char *);
extern char *strstr(const char *, const char *);
static int g_fail = 0;
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); g_fail = 1; } } while (0)
"""

TESTS = r"""
#define MB 0x100000ull
/* ---- fake world: the creator, the BinLoader, physhm ---- */
typedef struct {
    int no_bin, send_fail;        /* autostart refused / the send fails */
    uint64_t ready_delay;         /* us from the send to the creator's ready file (0: the creator never answers) */
    uint64_t pool;                /* the creator's pool size */
    int peer;                     /* 0 none, 1 stale cbeat, 2 a live creator with a linked name (ready there), 3 a live
                                     creator of an older session (name gone; leaves when told) */
    int bad_pattern, map33_rc, open_errno, fstat_bad;
    int64_t map_charge;           /* the game's flex falls by this at the 0x33 map */
    uint64_t drift_at;            /* from this time the game's flex is 32 MB lower (its own loading) */
    const char *go;               /* physhm-d.go text, NULL: no file */
    const char *ready_text;       /* raw ready text instead */
    uint64_t va_low;              /* the 0x33 view starts this far past a 64 KB boundary (console: always 0x8000) */
    uint32_t vq_prot03, vq_prot33;   /* VirtualQuery prot of the 0x03 / 0x33 view, 0 = 0x03 / 0x33 */
} World;
static World W;
static uint64_t T;                /* fake process time, us */
static uint64_t t_sent; static int n_send, n_open, n_map03, n_map33, n_unmap, n_close, n_stage, n_log, n_calls, n_stats;
static int linked, creator_alive, done_written, attached_written, go_written, n_beat_writes, ready_spoiled;
static int64_t flex_now;
static void *va03, *va33; static int alive03, alive33, fd_open;
static char seq[64]; static int nseq;
static char lines[600][300]; static int nlines;
static uint8_t *stage_w, *stage_c;
static char go_text[16];
static uint32_t cbeat_n;
static void *raws[64]; static int nraw;
static void ev(char c) { if (nseq < 63) seq[nseq++] = c; seq[nseq] = 0; }
static void *aalloc(size_t n) { char *r = (char *)malloc(n + 0x20000); raws[nraw++] = r; return (void *)(((uintptr_t)r + 0xFFFF) & ~(uintptr_t)0xFFFF); }
static int has_line(const char *s) { for (int i = 0; i < nlines; i++) if (strstr(lines[i], s)) return 1; return 0; }
static int count_lines(const char *s) { int n = 0; for (int i = 0; i < nlines; i++) if (strstr(lines[i], s)) n++; return n; }
static int creator_ready(void) {
    if (W.peer == 2) return 1;
    if (W.peer == 3 && !n_send) return 1;                       /* the older session's ready file is still there */
    return n_send && !W.send_fail && W.ready_delay && T >= t_sent + W.ready_delay;
}
static void world_step(void) {   /* the creator's side */
    if (creator_ready() && !(W.peer == 3 && !n_send) && !fd_open && !linked && !attached_written) linked = 1;
    if (W.peer == 2 && !attached_written) linked = 1;
}
static int f_read_flag(char *b, int n) { (void)b; (void)n; return -1; }
static long f_open(const char *name, long flags, long mode, long a4, int *err) {
    n_calls++; n_open++; ev('O'); (void)mode;
    ASSERT(strcmp(name, "/vcfg-phd") == 0); ASSERT(flags == 2); ASSERT(a4 == 3);
    world_step();
    if (W.open_errno) { *err = W.open_errno; return -1; }
    if (!linked) { *err = 2; return -1; }
    *err = 0; fd_open = 1; return 7;
}
static long f_unlink(const char *name, int *err) { n_calls++; ev('U'); (void)name; linked = 0; *err = 0; return 0; }
static int f_trunc(int fd, uint64_t size) { (void)fd; (void)size; ASSERT(0); return -1; }   /* the plugin never sizes the pool */
static int f_map(uint64_t len, int prot, int flags, int fd, void **va) {
    n_calls++; ASSERT(len == W.pool); ASSERT(flags == 1); ASSERT(fd == 7); ASSERT(fd_open);
    if (prot == 0x03) {
        n_map03++; ev('M');
        va03 = aalloc((size_t)len); alive03 = 1; *va = va03;
        volatile uint64_t *w = (volatile uint64_t *)va03;
        for (uint64_t i = 0; i < len / 0x4000u; i++) w[i * 2048] = W.bad_pattern && i == 5 ? 0 : (0x5643464750484431ull ^ i);
        return 0;
    }
    ASSERT(prot == 0x33); ev('G');
    ASSERT(!alive03);   /* the CPU view is gone before the GPU view is mapped */
    if (W.map33_rc) return W.map33_rc;
    n_map33++; va33 = (char *)aalloc((size_t)len) + W.va_low; alive33 = 1; *va = va33;
    flex_now -= W.map_charge;
    return 0;
}
static int f_unmap(void *va, uint64_t len) {
    n_calls++; n_unmap++; ASSERT(len == W.pool);
    if (va == va03) { ev('m'); ASSERT(alive03); alive03 = 0; }
    else { ev('g'); ASSERT(va == va33 && alive33); alive33 = 0; flex_now += W.map_charge; }
    return 0;
}
static int f_close(int fd) { n_calls++; n_close++; ev('C'); ASSERT(fd == 7); fd_open = 0; return 0; }
static int64_t f_flex(void) { return flex_now - (W.drift_at && T >= W.drift_at ? 32 * (int64_t)MB : 0); }
static int64_t f_dm(void) { return 0x41d4000; }
static int f_vquery(const void *va, PhVq *q) {
    q->start = (uint64_t)(uintptr_t)va; q->end = q->start + W.pool; q->type = 3; q->committed = 1;
    if (va == va03 && alive03) { ASSERT(!alive33); q->prot = W.vq_prot03 ? W.vq_prot03 : 0x03; }
    else { ASSERT(va == va33 && alive33); q->prot = W.vq_prot33 ? W.vq_prot33 : 0x33; }
    return 0;
}
static int abs_grid(const NpPlan *p, uint64_t va, uint64_t size) {   /* every group 64 KB-aligned by address, inside the view */
    for (int g = 0; g < NP_NG; g++) {
        if (!(p->mask >> g & 1)) continue;
        if ((va + p->off[g]) & 0xFFFFu) return 0;
        if (p->off[g] < p->adj || p->off[g] + p->bytes[g] > size) return 0;
    }
    return p->used <= size;
}
static int f_pid(void) { return 9139; }
static void f_log(const char *l) { n_log++; if (nlines < 600) { int i = 0; for (; l[i] && i < 299; i++) lines[nlines][i] = l[i]; lines[nlines][i] = 0; nlines++; } }
static int f_fstat(int fd, int64_t *size, int *mode) { ASSERT(fd == 7); *size = W.fstat_bad ? 3 : (int64_t)(W.pool / 0x4000u); *mode = 0110666; return 0; }
static int f_fd_used(int fd) { (void)fd; return 0; }
static int ends(const char *p, const char *s) { int a = 0, b = 0; while (p[a]) a++; while (s[b]) b++; return a >= b && strcmp(p + a - b, s) == 0; }
static int put(char *buf, int n, const char *t) { int i = 0; for (; t[i] && i < n - 1; i++) buf[i] = t[i]; buf[i] = 0; return i; }
static char sig_text[200];
static int f_read_text(const char *path, char *buf, int n) {
    n_calls++; world_step();
    if (ends(path, "physhm-d.go")) { if (go_written) return put(buf, n, go_text); return W.go ? put(buf, n, W.go) : -1; }
    if (ends(path, "physhm-d.cbeat")) {
        char t[64];
        if (W.peer == 0 && !(n_send && creator_ready())) return -1;
        if (W.peer == 3 && done_written && !n_send) return -1;   /* the older creator left when told */
        if (W.peer == 1) return put(buf, n, "vcfg-phd-cbeat 1\npid 45\nbeat 7\n");
        ph_fmt(t, sizeof(t), "vcfg-phd-cbeat 1\npid 45\nbeat %u\n", ++cbeat_n);
        return put(buf, n, t);
    }
    if (ends(path, "physhm-d.ready")) {
        char t[120];
        if (!creator_ready()) return ready_spoiled ? put(buf, n, "stale\n") : -1;
        if (W.ready_text) return put(buf, n, W.ready_text);
        ph_fmt(t, sizeof(t), "vcfg-phd 1\nname /vcfg-phd\nsize %llu\npid 45\nmode keep\n", (unsigned long long)W.pool);
        return put(buf, n, t);
    }
    if (ends(path, "physhm_creator.sig")) return put(buf, n, sig_text);
    return -1;
}
static int f_write_text(const char *path, const char *text) {
    n_calls++;
    if (ends(path, "physhm-d.go")) { go_written++; put(go_text, sizeof(go_text), text); }
    else if (ends(path, "physhm-d.done")) done_written++;
    else if (ends(path, "physhm-d.attached")) { attached_written++; ASSERT(alive33 && !alive03 && fd_open); ev('A'); }
    else if (ends(path, "physhm-d.alive")) n_beat_writes++;
    else if (ends(path, "physhm-d.ready")) { ready_spoiled = 1; ASSERT(!n_send); }
    else ASSERT(0);
    return 0;
}
static int f_own_alloc(uint64_t len, void **va) { *va = malloc((size_t)len); return 0; }
static int f_own_free(void *va, uint64_t len) { (void)len; free(va); return 0; }
static void f_flush(const volatile void *va, uint64_t len) { (void)va; (void)len; }
static int f_gpu_run(uint32_t *dcb, uint32_t ndw, volatile uint32_t *label, uint32_t s, uint32_t ms) {
    (void)dcb; (void)ndw; (void)label; (void)s; (void)ms; ASSERT(0); return -1;   /* the service never submits */
}
static uint64_t f_now(void) { return T; }
static uint8_t bin[4096]; static int bin_n;
static int f_read_bin(const char *path, uint8_t *buf, int n) { (void)path; if (W.no_bin) return -1; ASSERT(n >= bin_n); memcpy(buf, bin, (size_t)bin_n); return bin_n; }
static int f_send(uint16_t port, const uint8_t *buf, int n, char *why, int whyn) {
    n_calls++; n_send++; ev('S'); ASSERT(port == 9090); ASSERT(n == bin_n); (void)buf; (void)whyn;
    t_sent = T; why[0] = 0;
    return W.send_fail ? -2 : 0;
}
static const PhOps OPS = { f_read_flag, f_open, f_unlink, f_trunc, f_map, f_unmap, f_close, f_flex, f_dm, f_vquery, f_pid, f_log,
                           f_fstat, f_fd_used, f_read_text, f_write_text, f_own_alloc, f_own_free, f_flush, f_gpu_run, f_now,
                           f_read_bin, f_send };
static void x_stage(uint8_t *w, uint8_t *c) {
    n_stage++; stage_w = w; stage_c = c; ev('W');
    ASSERT(alive33 && attached_written == 1);   /* after attach, before READY */
    ASSERT(__atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE) == NP_PENDING);
    if (w) memset(w, 0x5a, CV_WEIGHT_BYTES);
    if (c) memset(c, 0xc3, 1024);
}
static int x_stats(char *b, int n) { n_stats++; return put(b, n, "net GPU ms per frame: avg 9.000"); }
static const NpX XO = { x_stage, x_stats };
static const uint64_t GRP[NP_NG] = { CV_WEIGHT_OFFSET, CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET, CV_CODE_OFFSET - CV_HISTORY_OFFSET,
                                     CV_DEPTH_A_OFFSET - CV_CODE_OFFSET, CV_POOL_BYTES - CV_DEPTH_A_OFFSET };
static void reset(World w) {
    for (int i = 0; i < nraw; i++) free(raws[i]);
    nraw = 0;
    W = w; T = 1000000; t_sent = 0;
    n_send = n_open = n_map03 = n_map33 = n_unmap = n_close = n_stage = n_log = n_calls = n_stats = 0;
    linked = creator_alive = done_written = attached_written = go_written = n_beat_writes = ready_spoiled = 0;
    flex_now = 0x7100000; va03 = va33 = 0; alive03 = alive33 = fd_open = 0; nseq = 0; seq[0] = 0; nlines = 0;
    stage_w = stage_c = 0; cbeat_n = 100;
    ph_reset_state();
    np_reset_state();
    g_np.on = 1;
    for (int g = 0; g < NP_NG; g++) g_np.grp[g] = GRP[g];
    put(g_np.title, sizeof(g_np.title), "CUSA05571");
    __atomic_store_n(&g_np.st, NP_PENDING, __ATOMIC_RELEASE);
}
/* the service thread: a tick every 50 ms while pending, every 250 ms while holding */
static void run_until(uint64_t t_end) {
    while (T < t_end) {
        np_tick(&OPS, &XO, T);
        T += g_np.phase == NP_P_HOLD ? 250000u : 50000u;
    }
}
static int st(void) { return __atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE); }
static int same_fam(const char *a, const char *b) {   /* test family: CUSA05571 = CUSA05572 = CUSA00527 */
    const char *fa = (!strcmp(a, "CUSA05572") || !strcmp(a, "CUSA00527")) ? "CUSA05571" : a;
    const char *fb = (!strcmp(b, "CUSA05572") || !strcmp(b, "CUSA00527")) ? "CUSA05571" : b;
    return strcmp(fa, fb) == 0;
}
static int overlap(const NpPlan *p) {
    for (int a = 0; a < NP_NG; a++) for (int b = a + 1; b < NP_NG; b++)
        if ((p->mask >> a & 1) && (p->mask >> b & 1) && p->off[a] < p->off[b] + p->bytes[b] && p->off[b] < p->off[a] + p->bytes[a]) return 1;
    return 0;
}

/* ---- cv_addr of canvas_live.h ---- */
static uint8_t *g_work; static int g_cv_lite; static void *g_cv_flex;
CV_NP_STATE_HERE
CV_ADDR_HERE
/* the function of the build before netpool (work-integ2 ed8d07f), for the comparison */
static uint64_t old_addr(uint32_t off)
{
    uint64_t pool = (uint64_t)(uintptr_t)g_work;
    if (!g_cv_lite) return pool + off;
    if (g_cv_lite >= 3) {
        if (off >= CV_DEPTH_A_OFFSET) return pool + CV_PCL_DEPTH + (off - CV_DEPTH_A_OFFSET);
        if (off >= CV_CODE_OFFSET) return pool + CV_PCL_CODE + (off - CV_CODE_OFFSET);
        if (off >= CV_HISTORY_OFFSET) return pool + CV_PCL_HIST + (off - CV_HISTORY_OFFSET);
        return pool + off;
    }
    uint64_t flex = (uint64_t)(uintptr_t)g_cv_flex;
    if (off < CV_WEIGHT_OFFSET) return pool + off;
    if (off < CV_HISTORY_OFFSET) return flex + (off - CV_WEIGHT_OFFSET);
    if (off < CV_CODE_OFFSET) return pool + CV_LITE_POOL_RING + (off - CV_HISTORY_OFFSET);
    if (off < CV_DEPTH_A_OFFSET) return flex + (CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET) + (off - CV_CODE_OFFSET);
    return pool + CV_WEIGHT_OFFSET + (off - CV_DEPTH_A_OFFSET);
}

int main(void)
{
    static const World z = { 0 };
    World ok = z; ok.ready_delay = 300000; ok.pool = 32 * MB; ok.va_low = 0x8000;   /* the console's view address */
    {   /* the creator .bin and its .sig for the D3 check */
        static const char tag[] = "....physhm-d.go....";
        for (int i = 0; i < 2048; i++) bin[i] = (uint8_t)(i * 7);
        memcpy(bin + 100, tag, sizeof(tag)); bin_n = 2048;
        uint8_t dg[32]; ph_sha256(bin, (uint32_t)bin_n, dg);
        char hex[65]; for (int i = 0; i < 32; i++) { hex[2 * i] = "0123456789abcdef"[dg[i] >> 4]; hex[2 * i + 1] = "0123456789abcdef"[dg[i] & 15]; }
        hex[64] = 0;
        ph_fmt(sig_text, sizeof(sig_text), "size %d\nsha256 %s\n", bin_n, hex);
    }

    /* ---- 1. allocator ---- */
    {
        NpArena a; np_arena_init(&a, 0x100000);
        ASSERT(np_arena_alloc(&a, 0x1234, 0x100) == 0);
        ASSERT(np_arena_alloc(&a, 0x10, 0x100) == 0x1300);          /* next 256-byte boundary */
        ASSERT(np_arena_alloc(&a, 0x10, 0x10000) == 0x10000);       /* 64 KB grid */
        ASSERT(np_arena_alloc(&a, 1, 0x80) == -1);                   /* under the GPU's least alignment */
        ASSERT(np_arena_alloc(&a, 1, 0x300) == -1);                  /* not a power of two */
        ASSERT(np_arena_alloc(&a, 0, 0x100) == -1);
        uint64_t used = a.used;
        ASSERT(np_arena_alloc(&a, 0x100000, 0x100) == -1); ASSERT(a.used == used);   /* exhaustion takes nothing */
        ASSERT(np_arena_alloc(&a, 0xE0000, 0x10000) == 0x20000);    /* exact fit to the end */
        ASSERT(a.used == a.size);
        ASSERT(np_arena_alloc(&a, 1, 0x100) == -1);                  /* full */
        ASSERT(a.n == 4);
        np_arena_init(&a, 0x4000);
        ASSERT(np_arena_alloc(&a, 0x4001, 0x100) == -1); ASSERT(np_arena_alloc(&a, 0x4000, 0x4000) == 0);
        np_arena_init(&a, 0x30000);                                  /* alignment past the end */
        ASSERT(np_arena_alloc(&a, 0x21000, 0x100) == 0); ASSERT(np_arena_alloc(&a, 0x100, 0x40000) == -1);
        ASSERT(np_arena_alloc(&a, 0x100, 0x10000) == -1 || a.used <= a.size);
    }

    /* ---- 2. plan ---- */
    {
        NpPlan p;
        static const uint64_t sizes[6] = { 32, 24, 16, 8, 4, 0 };
        static const uint32_t want[6] = { 31u, 31u, 27u, 4u, 0u, 0u };   /* 27 = all but the history (bit 2), 4 = history */
        for (int k = 0; k < 6; k++) {
            np_plan(&p, sizes[k] * MB, GRP);
            ASSERT(p.mask == want[k]); ASSERT(!overlap(&p)); ASSERT(p.used <= sizes[k] * MB);
            for (int g = 0; g < NP_NG; g++) {
                if (!(p.mask >> g & 1)) { ASSERT(p.bytes[g] == 0); continue; }
                ASSERT((p.off[g] & 0xFFFFu) == 0); ASSERT(p.bytes[g] == GRP[g]); ASSERT(p.off[g] + p.bytes[g] <= sizes[k] * MB);
            }
        }
        np_plan(&p, 32 * MB, GRP); ASSERT(p.used == CV_POOL_BYTES);   /* the whole canvas pool, nothing more */
        ASSERT(GRP[0] + GRP[1] + GRP[2] + GRP[3] + GRP[4] == CV_POOL_BYTES);
        ASSERT(CV_WEIGHT_BYTES <= GRP[NP_G_WEIGHTS]);
        np_plan(&p, CV_POOL_BYTES - 1, GRP); ASSERT(p.mask != 31u);   /* one byte short: not the whole pool */
        static const uint64_t oddg[NP_NG] = { 0x123456, 0x54321, 0x234567, 0x1111, 0x2222 };   /* sizes off the grid */
        np_plan(&p, 8 * MB, oddg); ASSERT(p.mask == 31u); ASSERT(!overlap(&p));
        for (int g = 0; g < NP_NG; g++) ASSERT((p.off[g] & 0xFFFFu) == 0 && p.bytes[g] == oddg[g]);
        /* np_plan_at: the 64 KB grid by absolute address (review B1: console views 203fe8000, 203ff8000, 2027e8000) */
        static const uint64_t vas[5] = { 0x203fe8000ull, 0x203ff8000ull, 0x2027e8000ull, 0x200000000ull, 0x200000100ull };
        static const uint64_t adjs[5] = { 0x8000, 0x8000, 0x8000, 0, 0xFF00 };
        static const uint32_t want8k[6] = { 31u, 31u, 27u, 0u, 0u, 0u };   /* 8 MB - 32 KB: under the 8 MB history */
        for (int v = 0; v < 5; v++) {
            ASSERT(np_view_adj(vas[v]) == adjs[v]);
            for (int k = 0; k < 6; k++) {
                np_plan_at(&p, vas[v], sizes[k] * MB, GRP);
                ASSERT(p.mask == (adjs[v] ? want8k[k] : want[k])); ASSERT(!overlap(&p));
                ASSERT(abs_grid(&p, vas[v], sizes[k] * MB));
                if (p.mask) { ASSERT(p.adj == adjs[v]); if (p.mask == 31u) ASSERT(p.used == adjs[v] + CV_POOL_BYTES); }
                else ASSERT(p.used == 0 && p.adj == 0);
            }
        }
        np_plan_at(&p, 0x203fe8000ull, CV_POOL_BYTES + 0x8000, GRP); ASSERT(p.mask == 31u && abs_grid(&p, 0x203fe8000ull, CV_POOL_BYTES + 0x8000));
        np_plan_at(&p, 0x203fe8000ull, CV_POOL_BYTES + 0x7FFF, GRP); ASSERT(p.mask != 31u);   /* the skip is not free */
        np_plan_at(&p, 0x203fe8000ull, 0x8000, GRP); ASSERT(p.mask == 0);                     /* nothing past the skip */
        np_plan_at(&p, 0x203fe8000ull, 0x4000, GRP); ASSERT(p.mask == 0);                     /* view smaller than the skip */
        np_plan_at(&p, 0x203fe8000ull, 8 * MB, oddg); ASSERT(p.mask == 31u && abs_grid(&p, 0x203fe8000ull, 8 * MB));
    }

    /* ---- 3. fit: pool + free game memory ---- */
    {
        NpPlan p32, p16, p8, p0;
        np_plan(&p32, 32 * MB, GRP); np_plan(&p16, 16 * MB, GRP); np_plan(&p8, 8 * MB, GRP); np_plan(&p0, 0, GRP);
        NpFitIn tight; memset(&tight, 0, sizeof(tight));   /* CUSA13323 trace: 0x1d0000 free + the 8 MB display reserve */
        tight.scan = 0x800000; tight.dm_big = 0; tight.dm_64k = 0x1d0000; tight.flex = 0x600000; tight.own = 0x40000;
        tight.hist = GRP[NP_G_HISTORY]; tight.lite_ring = CV_LITE_POOL_RING; tight.lite_flex = CV_LITE_FLEX_BYTES;
        tight.flex_margin = 0x800000; tight.have_reserve = 1;
        ASSERT(np_fit(&p32, &tight) == NP_FIT_ALL);       /* the main proof: only scanout + control + base in the game */
        ASSERT(np_fit(&p16, &tight) == NP_FIT_NONE);      /* the 8 MB history does not fit the game's 1.8 MB */
        ASSERT(np_fit(&p8, &tight) == NP_FIT_NONE);
        ASSERT(np_fit(&p0, &tight) == NP_FIT_NONE);       /* no pool: as before (CANVAS LOWMEM there) */
        tight.dm_64k = 0x30000; ASSERT(np_fit(&p32, &tight) == NP_FIT_NONE);   /* not even the control + base blocks */
        NpFitIn nores = tight; nores.have_reserve = 0; nores.dm_64k = 0xA00000; nores.dm_big = 0xA00000;
        ASSERT(np_fit(&p32, &nores) == NP_FIT_NONE);      /* no reserve: scanout + 4 MB margin needed in one 2 MB-grid block */
        nores.dm_big = 0xC00000; ASSERT(np_fit(&p32, &nores) == NP_FIT_ALL);
        NpFitIn roomy = tight; roomy.have_reserve = 0; roomy.dm_big = roomy.dm_64k = 0x4000000; roomy.flex = 0x7100000;
        ASSERT(np_fit(&p32, &roomy) == NP_FIT_ALL); ASSERT(np_fit(&p16, &roomy) == NP_FIT_NOHIST);
        ASSERT(np_fit(&p8, &roomy) == NP_FIT_HIST); ASSERT(np_fit(&p0, &roomy) == NP_FIT_NONE);
        roomy.flex = CV_LITE_FLEX_BYTES + 0x800000 - 1; ASSERT(np_fit(&p8, &roomy) == NP_FIT_NONE);   /* FlexibleMemory short */
        roomy.flex = 0x7100000; roomy.dm_big = 0x800000 + CV_LITE_POOL_RING + 0x40000 - 1;
        ASSERT(np_fit(&p8, &roomy) == NP_FIT_NONE); ASSERT(np_fit(&p32, &roomy) == NP_FIT_ALL);
        NpPlan odd = p32; odd.mask = 3u; ASSERT(np_fit(&odd, &roomy) == NP_FIT_NONE);   /* a mask no form uses */
    }

    /* ---- 4. flag file ---- */
    {
        ASSERT(np_flag_on("all", "CUSA05571", same_fam)); ASSERT(np_flag_on("all\n", "CUSA99999", same_fam));
        ASSERT(np_flag_on("1", "CUSA05571", same_fam)); ASSERT(np_flag_on("*", "CUSA05571", same_fam));
        ASSERT(!np_flag_on("", "CUSA05571", same_fam)); ASSERT(!np_flag_on("\n \n", "CUSA05571", same_fam));
        ASSERT(!np_flag_on("0", "CUSA05571", same_fam)); ASSERT(!np_flag_on("0 all", "CUSA05571", same_fam));
        ASSERT(np_flag_on("CUSA13323, CUSA05571\r\n", "CUSA05571", same_fam));
        ASSERT(np_flag_on("CUSA13323\nCUSA05571", "CUSA13323", same_fam));
        ASSERT(!np_flag_on("CUSA13323 CUSA08519", "CUSA05571", same_fam));
        ASSERT(np_flag_on("CUSA05571", "CUSA00527", same_fam));    /* one id = its family */
        ASSERT(np_flag_on("CUSA05572;", "CUSA05571", same_fam));
        ASSERT(!np_flag_on("CUSA055711", "CUSA05571", same_fam)); ASSERT(!np_flag_on("xCUSA05571", "CUSA05571", same_fam));
        ASSERT(!np_flag_on("cusa05571", "CUSA05571", same_fam)); ASSERT(!np_flag_on("ALL", "CUSA05571", same_fam));
        ASSERT(np_flag_on("CUSA13323 0", "CUSA13323", same_fam));  /* 0 switches off only as the first token */
    }

    /* ---- 5. service ---- */
    {   /* off: nothing at all */
        reset(ok); g_np.on = 0; __atomic_store_n(&g_np.st, NP_OFF, __ATOMIC_RELEASE);
        run_until(20000000);
        ASSERT(n_calls == 0 && n_log == 0 && n_send == 0);
        uint64_t t0 = 0; int over = 0; ASSERT(!np_hold_now(T, &t0, &over));
        uint64_t va, sz; uint32_t sg; ASSERT(!np_ready_plan(&va, &sz, &sg));
    }
    {   /* the happy path */
        reset(ok);
        run_until(1200000);   /* 200 ms: sent, the creator has not answered yet */
        ASSERT(n_send == 1 && st() == NP_PENDING && n_open == 0); ASSERT(go_written == 1); ASSERT(ready_spoiled);
        run_until(1500000);
        ASSERT(st() == NP_READY); ASSERT(n_send == 1 && n_open == 1 && n_map03 == 1 && n_map33 == 1 && n_unmap == 1);
        ASSERT(strcmp(seq, "SOUMmGAW") == 0);   /* send, open, unlink, CPU view, unmapped, GPU view, attached, staged */
        ASSERT(alive33 && !alive03 && fd_open); ASSERT(n_stage == 1 && attached_written == 1 && done_written == 0);
        uint64_t va = 0, sz = 0; uint32_t sg = 0;
        const NpPlan *p = np_ready_plan(&va, &sz, &sg);
        ASSERT(p && p->mask == 31u && sz == 32 * MB && va == (uint64_t)(uintptr_t)va33);
        ASSERT(sg == ((1u << NP_G_WEIGHTS) | (1u << NP_G_CODE)));
        ASSERT(stage_w == (uint8_t *)va33 + p->off[NP_G_WEIGHTS] && stage_c == (uint8_t *)va33 + p->off[NP_G_CODE]);
        ASSERT(((uint64_t)(uintptr_t)va33 & 0xFFFFu) == 0x8000u);   /* the view as on the console */
        ASSERT(p->adj == 0x8000u && abs_grid(p, va, sz));               /* every group on the 64 KB grid by address */
        ASSERT(((uintptr_t)stage_w & 0xFFFFu) == 0 && ((uintptr_t)stage_c & 0xFFFFu) == 0);
        ASSERT(has_line("(32 KB of the view unused)")); ASSERT(!has_line("NP-GPU-VA-BAD"));
        ASSERT(has_line("VQ cpu (0x03 view)") && has_line("VQ gpu (0x33 view)"));
        ASSERT(has_line("NETPOOL READY title CUSA05571: pool 32 MB")); ASSERT(has_line("AUTOSTART SENT 2048 bytes"));
        ASSERT(has_line("CHARGE at open + map")); ASSERT(has_line("-> not the game")); ASSERT(has_line("written once on this thread"));
        ASSERT(has_line("group history (frame A 1080p)")); ASSERT(count_lines("-> POOL") == 5);
        uint64_t t0 = 0; int over = 0; ASSERT(!np_hold_now(T, &t0, &over));   /* nothing to wait for */
        int calls = n_unmap + n_close, beats = n_beat_writes;
        run_until(62000000);   /* a minute of holding */
        ASSERT(st() == NP_READY); ASSERT(n_unmap + n_close == calls); ASSERT(alive33 && fd_open);   /* nothing freed */
        ASSERT(n_beat_writes - beats >= 58 && n_beat_writes - beats <= 62);
        ASSERT(count_lines("SAMPLE +") == 6); ASSERT(count_lines("STATS net GPU ms per frame") == 6); ASSERT(n_stats == 6);
        ASSERT(n_send == 1 && n_open == 1 && n_stage == 1);
        ASSERT(count_lines("did not take the pool") == 0);
        __atomic_store_n(&g_np.decided, 1, __ATOMIC_RELEASE); __atomic_store_n(&g_np.claimed, 1, __ATOMIC_RELEASE);
        run_until(64000000); ASSERT(count_lines("did not take the pool") == 0);
    }
    {   /* an existing go flag is the owner's: not overwritten */
        World w = ok; w.go = "24\n"; reset(w); run_until(2000000);
        ASSERT(go_written == 0 && st() == NP_READY);
    }
    {   /* pool absent: no creator file -> refused, nothing sent; FAILED after the wait, nothing opened, no retry */
        World w = ok; w.no_bin = 1; reset(w);
        run_until(6900000); ASSERT(st() == NP_PENDING);
        run_until(7200000);
        ASSERT(st() == NP_FAILED); ASSERT(n_send == 0 && n_open == 0 && n_map03 == 0 && n_map33 == 0);
        ASSERT(has_line("AUTOSTART REFUSED")); ASSERT(has_line("NETPOOL RESULT NP-NO-CREATOR"));
        int c = n_calls, l = n_log; run_until(60000000); ASSERT(n_calls == c && n_log == l);   /* the end: nothing more */
        uint64_t va, sz; uint32_t sg; ASSERT(!np_ready_plan(&va, &sz, &sg));
        uint64_t t0 = 0; int over = 0; ASSERT(!np_hold_now(T, &t0, &over));
    }
    {   /* pool absent: the send fails (9090 closed) or the creator never answers */
        World w = ok; w.send_fail = 1; reset(w); run_until(8000000);
        ASSERT(st() == NP_FAILED && n_send == 1 && n_open == 0); ASSERT(has_line("AUTOSTART SEND FAILED"));
        w = ok; w.ready_delay = 0; reset(w); run_until(8000000);
        ASSERT(st() == NP_FAILED && n_send == 1 && n_open == 0);
    }
    {   /* late arrival inside the hold: the frame-120 set-up waits, then gets the pool */
        World w = ok; w.ready_delay = 3000000; reset(w);
        uint64_t t0 = 0; int over = 0;
        run_until(2000000); ASSERT(np_hold_now(T, &t0, &over)); ASSERT(t0 == T);
        run_until(3900000); ASSERT(np_hold_now(T, &t0, &over) && !over);
        run_until(4300000); ASSERT(st() == NP_READY); ASSERT(!np_hold_now(T, &t0, &over) && !over);
        uint64_t va, sz; uint32_t sg; ASSERT(np_ready_plan(&va, &sz, &sg));
    }
    {   /* late arrival after the hold: bounded wait, the decision goes on without the pool, the pool is held unused */
        World w = ok; w.ready_delay = 5500000; w.peer = 1; reset(w);   /* a stale cbeat costs 2 s first */
        uint64_t t0 = 0; int over = 0;
        run_until(1500000); ASSERT(np_hold_now(T, &t0, &over));
        run_until(7400000); ASSERT(np_hold_now(T, &t0, &over) && st() == NP_PENDING);
        run_until(7600000); ASSERT(!np_hold_now(T, &t0, &over)); ASSERT(over);   /* 6 s after the first ask */
        uint64_t va, sz; uint32_t sg; ASSERT(!np_ready_plan(&va, &sz, &sg));
        __atomic_store_n(&g_np.decided, 1, __ATOMIC_RELEASE);          /* safe_try_activate ran without the pool */
        run_until(9500000); ASSERT(st() == NP_READY); ASSERT(n_send == 1);
        ASSERT(!np_hold_now(T, &t0, &over));
        run_until(12000000); ASSERT(count_lines("did not take the pool") == 1); ASSERT(alive33);
        ASSERT(has_line("physhm-d.cbeat is stale"));
    }
    {   /* a creator is alive with its name linked (sent from the PC): its pool, no send */
        World w = ok; w.peer = 2; reset(w);
        run_until(2900000); ASSERT(n_send == 0 && n_open == 0);
        run_until(3300000); ASSERT(st() == NP_READY && n_send == 0 && n_open == 1); ASSERT(!ready_spoiled);
        ASSERT(has_line("a creator is alive"));
    }
    {   /* a live creator of an older game session: told to leave, then ours is sent once */
        World w = ok; w.peer = 3; reset(w);
        run_until(3200000); ASSERT(n_open == 1 && done_written == 1 && n_send == 0 && st() == NP_PENDING);
        ASSERT(has_line("older session's (open refused)"));
        run_until(5000000); ASSERT(st() == NP_READY && n_send == 1 && n_open == 2);
        ASSERT(has_line("the older creator left"));
    }
    {   /* charge at our own map: the game pays -> released, the creator told, FAILED */
        World w = ok; w.map_charge = 32 * (int64_t)MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED); ASSERT(has_line("THE GAME PAYS")); ASSERT(has_line("NETPOOL RESULT NP-GAME-PAYS"));
        ASSERT(!alive33 && !alive03 && !fd_open && done_written == 1 && attached_written == 0 && n_stage == 0);
        ASSERT(flex_now == 0x7100000);
    }
    {   /* verdict fix: the game's own 32 MB allocation 15 s into the session is information, never a verdict */
        World w = ok; w.drift_at = 16000000; reset(w); run_until(60000000);
        ASSERT(st() == NP_READY && alive33 && fd_open && done_written == 0);
        ASSERT(!has_line("PAYS")); ASSERT(has_line("(information only): flex_av 0x5100000 (-32768 KB vs before open)"));
        ASSERT(count_lines("NETPOOL RESULT") == 0);
    }
    {   /* a small charge at the map (under half the pool): kept, logged as unclear */
        World w = ok; w.map_charge = 2 * (int64_t)MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_READY); ASSERT(has_line("unclear (kept"));
    }
    {   /* refusals: each releases what was taken and ends the service */
        World w = ok; w.bad_pattern = 1; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-NOT-SAME-OBJECT") && !alive03 && !alive33 && !fd_open && done_written == 1 && n_map33 == 0);
        w = ok; w.map33_rc = 0x80020016; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-GPU-PROT-REFUSED") && !alive03 && !fd_open && done_written == 1);
        w = ok; w.open_errno = 13; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-OPEN-REFUSED") && n_map03 == 0 && n_open == 1);
        w = ok; w.fstat_bad = 1; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-NOT-PHYSHM-FD") && n_map03 == 0 && n_close == 0);   /* a foreign fd is not closed */
        w = ok; w.ready_text = "vcfg-phd 1\nsize 12345\n"; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-BAD-READY") && n_open == 0);
        for (int k = 0; k < 5; k++) { ASSERT(n_send <= 1); }
        /* P1: the 0x33 view without CPU read + write: nothing of ours touches it, all released */
        w = ok; w.vq_prot33 = 0x30; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-NO-CPU-ACCESS") && n_stage == 0 && !alive33 && !alive03 && !fd_open);
        ASSERT(done_written == 1 && attached_written == 0);
        w = ok; w.vq_prot33 = 0x32; reset(w); run_until(3000000);   /* write only for the CPU: refused too */
        ASSERT(st() == NP_FAILED && has_line("NP-NO-CPU-ACCESS") && n_stage == 0);
        /* the short 0x03 view without CPU read + write: refused before the pattern read, the 0x33 view never mapped */
        w = ok; w.vq_prot03 = 0x01; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-NO-CPU-ACCESS") && n_map33 == 0 && !alive03 && !fd_open && done_written == 1);
        ASSERT(!has_line("creator pattern through"));
    }
    {   /* pool sizes, view at ...8000 as on the console: 4 and 8 MB are given back (8 MB - 32 KB is under the history),
           16 MB = all but the history, 24 MB = all */
        World w = ok; w.pool = 4 * MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-POOL-TOO-SMALL") && !alive33 && !fd_open && done_written == 1 && n_stage == 0);
        w = ok; w.pool = 8 * MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_FAILED && has_line("NP-POOL-TOO-SMALL") && !alive33 && !fd_open && done_written == 1 && n_stage == 0);
        w = ok; w.pool = 16 * MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_READY && g_np.plan.mask == 27u && n_stage == 1 && stage_w && stage_c);
        ASSERT(abs_grid(&g_np.plan, (uint64_t)(uintptr_t)va33, 16 * MB));
        ASSERT(count_lines("-> game memory") == 1);
        w = ok; w.pool = 24 * MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_READY && g_np.plan.mask == 31u && abs_grid(&g_np.plan, (uint64_t)(uintptr_t)va33, 24 * MB));
        /* a 64 KB-aligned view: nothing skipped, 8 MB = the history (nothing for the CPU to write) */
        w = ok; w.va_low = 0; w.pool = 8 * MB; reset(w); run_until(3000000);
        ASSERT(st() == NP_READY && g_np.plan.mask == 4u && g_np.plan.adj == 0 && n_stage == 0 && g_np.staged == 0);
        ASSERT(has_line("(0 KB of the view unused)"));
        w = ok; w.va_low = 0; reset(w); run_until(3000000);
        ASSERT(st() == NP_READY && g_np.plan.mask == 31u && g_np.plan.adj == 0 && g_np.plan.off[NP_G_SCRATCH] == 0);
        w = ok; w.va_low = 0x1000; reset(w); run_until(3000000);   /* any other page offset: the same rule */
        ASSERT(st() == NP_READY && g_np.plan.adj == 0xF000 && abs_grid(&g_np.plan, (uint64_t)(uintptr_t)va33, 32 * MB));
    }

    /* ---- 6. cv_addr ---- */
    {
        static const uint32_t offs[] = { 0u, 4096u, CV_WEIGHT_OFFSET - 4u, CV_WEIGHT_OFFSET, CV_WEIGHT_OFFSET + 100u,
            CV_HISTORY_OFFSET, CV_HISTORY_OFFSET + 8000000u, CV_CODE_OFFSET, CV_CODE_OFFSET + 257280u, CV_DEPTH_A_OFFSET,
            CV_POOL_BYTES - 4u };
        const int no = (int)(sizeof(offs) / sizeof(offs[0]));
        g_work = (uint8_t *)(uintptr_t)0x200000000ull; g_cv_flex = (void *)(uintptr_t)0x300000000ull;
        for (g_cv_lite = 0; g_cv_lite <= 4; g_cv_lite++)   /* no netpool groups: exactly the old addresses */
            for (int i = 0; i < no; i++) ASSERT(cv_addr(offs[i]) == old_addr(offs[i]));
        NpPlan p; np_plan(&p, 32 * MB, GRP);
        const uint64_t pool = 0x500000000ull;
        g_cv_lite = 0; g_cv_np = p.mask;
        for (int g = 0; g < NP_NG; g++) g_cv_np_base[g] = pool + p.off[g];
        g_work = (uint8_t *)(uintptr_t)g_cv_np_base[0];
        for (int i = 0; i < no; i++) {   /* every address inside the pool, inside its own group */
            uint64_t a = cv_addr(offs[i]);
            int g = offs[i] < CV_WEIGHT_OFFSET ? 0 : offs[i] < CV_HISTORY_OFFSET ? 1 : offs[i] < CV_CODE_OFFSET ? 2 : offs[i] < CV_DEPTH_A_OFFSET ? 3 : 4;
            ASSERT(a >= pool + p.off[g] && a < pool + p.off[g] + p.bytes[g]); ASSERT(a - (pool + p.off[g]) == offs[i] - cv_np_start[g]);
        }
        ASSERT(cv_addr(4096u) == (uint64_t)(uintptr_t)g_work + 4096u);   /* scratch names: pool + CV_O(X) is the same address */
        {   /* the console's view at ...8000: canvas_np_choose sets base = va + off[g]; every group address on the 64 KB grid */
            NpPlan q; const uint64_t v8 = 0x203fe8000ull; np_plan_at(&q, v8, 32 * MB, GRP);
            for (int g = 0; g < NP_NG; g++) g_cv_np_base[g] = v8 + q.off[g];
            g_cv_np = q.mask;
            static const uint32_t starts[NP_NG] = { 0u, CV_WEIGHT_OFFSET, CV_HISTORY_OFFSET, CV_CODE_OFFSET, CV_DEPTH_A_OFFSET };
            for (int g = 0; g < NP_NG; g++) {
                ASSERT((cv_addr(starts[g]) & 0xFFFFu) == 0);
                ASSERT(cv_addr(starts[g]) >= v8 + 0x8000u && cv_addr(starts[g]) + q.bytes[g] <= v8 + 32 * MB);
            }
            for (int g = 0; g < NP_NG; g++) g_cv_np_base[g] = pool + p.off[g];
            g_cv_np = p.mask;
        }
        np_plan(&p, 16 * MB, GRP);   /* all but the history: the history block of its own */
        g_cv_np = p.mask; g_cv_hist = (void *)(uintptr_t)0x600000000ull;
        for (int g = 0; g < NP_NG; g++) g_cv_np_base[g] = pool + p.off[g];
        ASSERT(cv_addr(CV_HISTORY_OFFSET + 16u) == 0x600000000ull + 16u);
        ASSERT(cv_addr(CV_CODE_OFFSET) == pool + p.off[NP_G_CODE]); ASSERT(cv_addr(CV_WEIGHT_OFFSET) == pool + p.off[NP_G_WEIGHTS]);
        np_plan(&p, 8 * MB, GRP);    /* the history alone: the rest is the lite canvas */
        g_cv_np = p.mask; g_cv_hist = 0; g_cv_lite = 1; g_work = (uint8_t *)(uintptr_t)0x200000000ull;
        for (int g = 0; g < NP_NG; g++) g_cv_np_base[g] = pool + p.off[g];
        for (int i = 0; i < no; i++) {
            if (offs[i] >= CV_HISTORY_OFFSET && offs[i] < CV_CODE_OFFSET) ASSERT(cv_addr(offs[i]) == pool + (offs[i] - CV_HISTORY_OFFSET));
            else ASSERT(cv_addr(offs[i]) == old_addr(offs[i]));
        }
        g_cv_np = 0;
    }
    printf(g_fail ? "netpool tests: FAILED\n" : "netpool tests: all passed\n");
    return g_fail;
}
"""


def static_checks():
    core = NP_CORE
    ps4 = NP_H[NP_H.find("/* end netpool core */"):]
    for bad in ("gpu_run", "vout_submit", "sceGnm", "ph_syscall", "socket", "sceKernelMapDirectMemory", "/dev/dmem", "fork("):
        assert bad not in NP_H.split("#pragma once", 1)[1].replace("/* the service never submits */", ""), f"netpool.h must not use {bad}"
    assert core.count("ph_d_autostart(o)") == 1, "one send site (np_send)"
    assert "np_send(o, now)" in core and core.count("np_send(o, now);") == 3, "send: at start, after a stale cbeat, after an older creator left"
    assert not re.search(r"\b(for|while)\s*\([^)]*\)\s*\{[^}]*np_send", core), "no send in a loop"
    assert "o->ftrunc" not in core, "the plugin never sizes the pool"
    # hold: nothing frees the pool while holding
    hold = between(core, "static void np_hold(", "/* One step of the service")
    for bad in ("o->unmap", "o->close_fd", "np_end("):
        assert bad not in hold, f"np_hold must not call {bad}"
    # off: np_install returns before any state when the flag does not list the title
    inst = between(ps4, "static int np_install(", "static void *np_thread")
    assert inst.find("if (!np_flag_on(body, g_title_id, np_same_title)) return 0;") < inst.find("g_np.on = 1;")
    assert "scePthreadCreate" not in inst, "no thread in plugin_load"
    # main.c: how the plugin reaches the service
    assert MAIN_C.count("NP_CALL(np_start());") == 2, "np_start: the two first-flip sites"
    code = re.sub(r"//[^\n]*", "", MAIN_C)
    assert len(re.findall(r"\bNP_HOLD\(\)", code)) == 2, "NP_HOLD: the gnm and the VideoOut frame-120 set-up"
    assert MAIN_C.count("canvas_np_choose(") == 2, "one call (safe_try_activate) + the definition"
    act = between(MAIN_C, "static void safe_try_activate(uint32_t handle)", "static uint64_t g_pace_next")
    assert act.count("canvas_np_choose(") == 1
    # every netpool line of main.c below the include is inside #ifdef VCFG_NETPOOL (a build without netpool.h is the old one)
    depth, outside = 0, []
    stack = []
    for ln in MAIN_C[MAIN_C.find('#include "netpool.h"'):].splitlines()[1:]:
        t = ln.strip()
        if t.startswith("#if"):
            stack.append("VCFG_NETPOOL" in t and t.startswith("#ifdef"))
        elif t.startswith("#endif") and stack:
            stack.pop()
        elif re.search(r"\b(np_\w+\(|g_np\.|NP_HOLD\(|NP_CALL\(|canvas_np_\w+\()", ln) and not any(stack) and not t.startswith("//"):
            outside.append(ln)
    assert not outside, f"netpool code outside #ifdef VCFG_NETPOOL: {outside[:3]}"
    # the frame path: canvas_build_locked has no netpool call and no new CPU write into the pool
    build = between(LIVE_H, "static uint32_t canvas_build_locked(", "static uint32_t canvas_build(")
    assert not re.search(r"\bnp_|g_np\b|g_cv_np", build), "canvas_build_locked must not know the netpool (cv_addr does)"
    setup = between(LIVE_H, "static int canvas_setup(void)", "static void canvas_float_texture")
    assert "!(g_cv_np_staged & CV_NP_WEIGHTS)" in setup and "!(g_cv_np_staged & CV_NP_CODE)" in setup
    # physhm probe: the long-session samples give no RESULT
    assert "D-LATE-GAME-PAYS %u" not in PH_H and "RESULT D-LATE" not in PH_H
    verdict = between(PH_H, "static void ph_d_verdict(", "// Holding: heartbeat")
    assert "ph_d_cls(d->open_f" in verdict and "ph_d_cls(d->worst_f" not in verdict
    # review fixes: the plan by absolute address, VQ before the CPU touches a view, the work gate, one service thread
    opn = between(core, "static void np_open(", "/* Holding: heartbeat")
    assert "np_plan_at(&n->plan, (uint64_t)(uintptr_t)n->vg, size, n->grp);" in opn and "np_plan(&n->plan" not in opn
    assert "(g & (NP_ALIGN - 1u))" not in opn, "the view itself is never required on the 64 KB grid (console: ...8000)"
    assert opn.count("np_vq_cpu_ok(") == 2
    assert opn.find("np_vq_cpu_ok(o, va,") < opn.find("cache_flush(va, size)"), "VQ of the 0x03 view before its first read"
    assert opn.find("np_vq_cpu_ok(o, n->vg,") < opn.find("x->stage(w, c)"), "VQ of the 0x33 view before the fill"
    gate = MAIN_C[MAIN_C.rfind("\n", 0, MAIN_C.find('safe_refuse("NO WORK MEM")') - 500):MAIN_C.find('safe_refuse("NO WORK MEM")')]
    assert "!(g_cv_np & CV_NP_SCRATCH)" in gate, "NO WORK MEM gate: not for the pool's scratch"
    start = between(ps4, "static void np_start(void)", "// The frame-120 set-up")
    assert "__atomic_exchange_n(&started, 1" in start, "np_start: one thread even if both flip hooks race"
    print("netpool static checks: passed")


def main():
    static_checks()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    out = pathlib.Path(tempfile.mkdtemp(prefix="netpool_test_"))
    src = out / "t.c"
    tests = TESTS.replace("CV_NP_STATE_HERE", CV_NP_STATE).replace("CV_ADDR_HERE", CV_ADDR)
    src.write_text(PRELUDE + PH_SHADER_H.replace("#pragma once", "") + PH_CORE + CV_DEFS + NP_CORE + tests, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    bc = out / "t.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-Wall", "-Wextra", "-Werror",
                    "-Wno-format", "-Wno-unused-function", "-Wno-unused-variable", "-fno-builtin", "-emit-llvm", "-c", str(src),
                    "-o", str(bc)], check=True)
    subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)


if __name__ == "__main__":
    main()
