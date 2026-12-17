#!/usr/bin/env python3
"""Target identification vs per-frame suitability gate (replaces keepvec / softban / evkeep / CV_Z_BAD_PROVEN).

Compiles the real gv.h + gv.c slices (gv_wide, gvfit, gvcache, depthfix) together with the real canvas_live.h
(canvas_build + canvas_harvest) and verifies:
 1. CUSA13323 replay (gvcache fails 0, wide '-uv' 1524c80000): 'good 25, no evidence 7, bad 20' keeps the target
    with zero drops, zero VN_LOST, and zero gvcache failure.
 2. Identified target + 200 consecutive bad frames (menu): target stays alive (V.ok == 1, V.lost == 0), menu frames
    synthesise via the fallback path (cv_sh_order), and when the menu closes vectors resume on the very next frame
    without rescan (tested both with and without gvcache).
 3. Identity revocation & long-term statistical incompatibility: incomplete/menu scans keep the target, whereas
    disappearance from complete game scans (or format/size change, or >= 360 checks with < 10% good) revokes it.
 4. Pre-identification fast reject preserved: unconfirmed candidates (< 30 good checks) and gvcache entries with
    fails > 0 still drop on the first 15-bad / 15-subpx / 45-zrun / 120-quiet run (no 8x evkeep delay).
 5. Beta 11 F2 (CUSA08519 pin 08c2610000 + surface-anchored es) & F3 (CUSA00207 depth 08eb1d0000 -> 08d05f0000):
    vectors never turn off in F2; rejected depth 08eb1d0000 is skipped by z_rej so 08d05f0000 is picked on scan 2,
    and once identified survives 1000 implausible menu frames without dropping.
"""
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8")
DESC = (SRC / "fg8_table.h").read_text(encoding="utf-8")
RT_PY = (ROOT / "tools" / "tests" / "test_canvas_runtime.py").read_text(encoding="utf-8")
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
OUT = ROOT / "build" / "tests" / "keepvec"


def macro(name: str) -> str:
    lines = MAIN_C.splitlines()
    i = next(i for i, line in enumerate(lines) if line.startswith("#define " + name + "("))
    out = [lines[i]]
    while out[-1].endswith("\\"):
        i += 1
        out.append(lines[i])
    return "\n".join(out) + "\n"


def between(start: str, end: str) -> str:
    s = GV.find(start)
    assert s >= 0, start
    e = GV.find(end, s)
    assert e > s, end
    return GV[s:e]


def fn(name: str) -> str:
    m = re.search(r"^(?:static\s+)?[^\n(]+\b" + name + r"\([^)]*\)\n\{", GV, re.M)
    assert m, f"{name} not in gv.c"
    pos = GV.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (GV[end] == "{") - (GV[end] == "}")
        end += 1
    return GV[m.start():end] + "\n"


HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
extern int printf(const char *, ...);
#ifdef _WIN32
extern int _snprintf(char *, size_t, const char *, ...);
extern int _vsnprintf(char *, size_t, const char *, va_list);
#define snprintf _snprintf
#else
extern int snprintf(char *, size_t, const char *, ...);
extern int vsnprintf(char *, size_t, const char *, va_list);
#define _vsnprintf vsnprintf
#endif
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int memcmp(const void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern char *strstr(const char *, const char *);
extern char *strcpy(char *, const char *);
extern size_t strlen(const char *);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)

#include "pm4scan.h"
#include "gvwide.h"
#include "gvfit.h"
#include "gv.h"
#include "canvas_plan.h"

#define GV_DIR "/data/bb_probe"
#define GV_PROF_DIR GV_DIR "/profiles"
#define PROT_GPU_READ 0x10
#define GPU_SZ 0x20000u
#define SLOT0 0x1000u
#define SLOT_SZ 0x1000u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)

static uint64_t sim_now = 10000000ull;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
static uint64_t sceKernelGetDirectMemorySize(void) { return 0x10000000ull; }
static void sceKernelUsleep(unsigned n) { sim_now += n; }

static char logbuf[1 << 18];
static size_t logn = 0;
static void lg(const char *fmt, ...)
{
    char line[1024];
    va_list a;
    va_start(a, fmt);
    int n = _vsnprintf(line, sizeof(line) - 1u, fmt, a);
    va_end(a);
    if (n < 0) n = 0;
    if ((size_t)n >= sizeof(line)) n = (int)sizeof(line) - 1;
    line[n] = 0;
    if (logn + (size_t)n + 1u < sizeof(logbuf)) {
        memcpy(logbuf + logn, line, (size_t)n);
        logn += (size_t)n;
        logbuf[logn] = 0;
    }
}
static int seen(const char *s) { return strstr(logbuf, s) != 0; }
static void log_clear(void) { logn = 0; logbuf[0] = 0; }

const char *pm4_fmt_name(uint32_t depth, uint32_t fmt) { (void)depth; (void)fmt; return "fmt"; }
const char *pm4_num_name(uint32_t num) { return num == 7u ? "FLOAT" : num == 1u ? "UNORM" : "num"; }
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *tile, uint32_t *pitch) { (void)r; (void)tile; (void)pitch; return 0; }

static char g_title[16] = "CUSA13323", g_appver[8] = "02.19";
static char g_title_id[16] = "CUSA13323";
static uint32_t g_dw = 1920, g_dh = 1080, g_mcn = 0;
static int g_gv_neo = 0;
static int mem_ok(uintptr_t a, size_t n, int prot) { (void)a; (void)n; (void)prot; return 1; }
#define mem_ok_canvas mem_ok
static pm4_frame_t g_scan;

/* in-memory gvcache filesystem */
#define FS_N 4
static char fs_name[FS_N][96], fs_data[FS_N][600];
static int fs_used[FS_N], fs_reads = 0, fs_writes = 0, fs_unlinks = 0;
static int fs_find(const char *p) { for (int i = 0; i < FS_N; i++) if (fs_used[i] && !strcmp(fs_name[i], p)) return i; return -1; }
static void fs_put(const char *p, const char *t)
{
    int i = fs_find(p);
    for (int k = 0; i < 0 && k < FS_N; k++) if (!fs_used[k]) i = k;
    ASSERT(i >= 0 && strlen(t) < sizeof(fs_data[0]));
    fs_used[i] = 1; strcpy(fs_name[i], p); strcpy(fs_data[i], t);
}
static const char *fs_get(const char *p) { int i = fs_find(p); return i < 0 ? 0 : fs_data[i]; }
static void fs_reset(void) { memset(fs_used, 0, sizeof(fs_used)); fs_reads = fs_writes = fs_unlinks = 0; }
static int gvc_fs_read(const char *path, char *b, int cap)
{
    fs_reads++;
    int i = fs_find(path);
    if (i < 0) return -1;
    size_t n = strlen(fs_data[i]);
    if (n > (size_t)cap - 1u) n = (size_t)cap - 1u;
    memcpy(b, fs_data[i], n); b[n] = 0;
    return (int)n;
}
static int gvc_fs_write(const char *path, const char *text) { fs_writes++; fs_put(path, text); return 1; }
static void gvc_fs_unlink(const char *path) { fs_unlinks++; int i = fs_find(path); if (i >= 0) fs_used[i] = 0; }

#include "gvwide.c"
#define GV_FIT 1
#include "gvfit.c"
#include "vnotify.h"
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }

/* canvas_live.h host environment */
static uint32_t g_t_dfmt = 10u, g_hud_packed = 0x00007f1au, g_bw = 1920, g_bh = 1080, g_gpu_sz = GPU_SZ;
static int g_t_is_neo = 0, g_t6_bit_override = -1, g_is_neo = 0, g_mem_hibernating = 0, g_canvas_mode = 1, g_inject_on = 8;
static int g_ngame = 2, g_runtime_2buf = 0, g_mbase = 15, g_dm_no_flex = 0;
static size_t g_pre_size = 0xa00000u, g_pre_work_sz = CV_POOL_BYTES;
static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];
static uint8_t *g_gpu = gpu, *g_work = work;
static void *g_pre_work = work;
static uint32_t g_flip_ring_hist[8], g_flip_ring_cnt = 0;
static uint64_t g_buf[16];
static void *alloc_dm_range(long a, long b, size_t n, size_t align, int type, long *phys)
{
    (void)a; (void)b; (void)align; (void)type; *phys = 1;
    return n == sizeof(ctl) ? ctl : 0;
}
static void free_dm_block(void **p, long *a, size_t *b, const char *tag) { (void)tag; *p = 0; *a = 0; *b = 0; }
typedef struct { int dummy; } FILE;
static FILE *fopen(const char *path, const char *mode) { (void)path; (void)mode; return 0; }
static int fclose(FILE *f) { (void)f; return 0; }
static char *fgets(char *s, int n, FILE *f) { (void)s; (void)n; (void)f; return 0; }
static int fscanf(FILE *f, const char *fmt, ...) { (void)f; (void)fmt; return 0; }
static size_t fread(void *b, size_t s, size_t n, FILE *f) { (void)b; (void)s; (void)n; (void)f; return 0; }
#define SEEK_SET 0
#define SEEK_END 2
static int fseek(FILE *f, long o, int w) { (void)f; (void)o; (void)w; return 0; }
static long ftell(FILE *f) { (void)f; return 0; }
static int32_t insert_wait_flip_done(uint32_t *p, unsigned n, int32_t handle, uint32_t idx)
{
    if (n != 7u || handle != 1 || idx != 15u) return -1;
    p[0] = PKT3(0x10, 6, 0);
    for (unsigned i = 1; i < 7u; i++) p[i] = 0;
    return 0;
}
"""

TEST_MAIN = r"""
#include "canvas_live.h"
static size_t cv_pool_need(void) { return CV_POOL_BYTES; }

#define FCACHE "/data/bb_probe/gvcache-CUSA13323.txt"
static const uint64_t AV_MAIN = 0x1524c80000ull;   /* 1920x1080 16_16 FLOAT ('-uv') */
static const uint64_t AV_HALF = 0x1524a40000ull;   /* 960x540 16_16 FLOAT */
static const uint64_t AV_UNRM = 0x1526510000ull;   /* 1920x1080 16_16 UNORM */
static const uint64_t AZ_MAIN = 0x1504a08000ull;   /* 1920x1080 Z32F */

static const char *CACHE_F0 =
    "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 0\n"
    "mv 1524c80000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14 score 100 src CB dec -1920:-1080:0:0 dn -uv\n"
    "z 1504a08000 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1152 tile 0 zrev 1\n";

static const char *CACHE_F1 =
    "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 1\n"
    "mv 1524c80000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14 score 100 src CB dec -1920:-1080:0:0 dn -uv\n"
    "z 1504a08000 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1152 tile 0 zrev 1\n";

static uint32_t seq = 1, *dcb = 0, tail[64];
static const uint64_t B_ADDR = 0x123400000ull, MID_ADDR = 0x125000000ull;

static void fill_plausible_depth(void)
{
    uint16_t *za = (uint16_t *)(g_work + CV_DEPTH_A_OFFSET);
    uint16_t *zb = (uint16_t *)(g_work + CV_DEPTH_B_OFFSET);
    uint16_t *zs = (uint16_t *)(g_work + cv_buffer[CV_C2_SH_ZBUF_INDEX].offset);
    for (uint32_t k = 0; k < 480u * 270u; k++) {
        uint16_t v = (uint16_t)(0x3000u + (k & 7u) * 0x0100u);
        za[k] = v; zb[k] = v; zs[k] = v;
    }
}

static void arm_z_direct(void)
{
    Z.gen++; Z.d.depth = 1; Z.d.fmt = 3; Z.d.num = 7; Z.d.pitch = 2048; Z.d.alloc_h = 1152; Z.d.tile = 0;
    Z.addr = AZ_MAIN; Z.w = 1920; Z.h = 1080; Z.zrev = 1; Z.seeded = 0; Z.ok = 1; Z.gen++; Z.found++;
}

static void io_tick(void)
{
    gvc_tick(sim_now);
    mvinv_tick();
    if (g_gvwide_fg && __atomic_load_n(&g_mvw_next_req, __ATOMIC_ACQUIRE)) mvfg_pick();
#ifdef ZREV_SURE
    zp_tick();
#endif
    gvc_tick(sim_now);
}

/* scan with CUSA13323 candidates: 1524c80000 (1920x1080 FLOAT), 1524a40000 (960x540 FLOAT), 1526510000 (UNORM) */
static void scan_cusa13323(int include_main)
{
    pm4_frame_t *f = &g_scan;
    memset(f, 0, sizeof(*f));
    int n = 0;
    if (include_main) {
        pm4_rt_t *r = &f->rt[n++];
        r->base = AV_MAIN; r->d.fmt = 5; r->d.num = 7; r->d.pitch = 1920; r->d.alloc_h = 1088; r->d.tile = 14;
        r->w = 1920; r->h = 1080; r->draws = 1; r->zdraws = 1; r->flags = PM4RT_SAMPLED; r->slot_mask = 1; r->samp_cs = 2;
    }
    {
        pm4_rt_t *r = &f->rt[n++];
        r->base = AV_HALF; r->d.fmt = 5; r->d.num = 7; r->d.pitch = 960; r->d.alloc_h = 544; r->d.tile = 14;
        r->w = 960; r->h = 540; r->draws = 1; r->zdraws = 1; r->flags = PM4RT_SAMPLED; r->slot_mask = 1; r->samp_cs = 6;
    }
    {
        pm4_rt_t *r = &f->rt[n++];
        r->base = AV_UNRM; r->d.fmt = 5; r->d.num = 1; r->d.pitch = 1920; r->d.alloc_h = 1088; r->d.tile = 14;
        r->w = 1920; r->h = 1080; r->draws = 1; r->zdraws = 1; r->flags = PM4RT_SAMPLED; r->slot_mask = 2; r->samp_ps = 1;
    }
    f->nrt = (uint32_t)n;
    f->draws = 1024u;
    g_gvc_game_n++;
    P.scans++;
    mv_collect(f);
    mvfg_pick();
}

/* kind: 1 = good (sv <= 0.75 s0), 0 = no evidence (still), -1 = bad (sv > 0.75 s0) */
static void run_frame(int kind, float reset)
{
    sim_now += 33333u;
    fill_plausible_depth();
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    ASSERT(n > 0u);
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    uint64_t base = 1000000ull * seq;
    for (unsigned i = 0; i <= CV_COUNT; i++) t[i] = base + 100u * i;
    t[CV_COUNT + 1u] = t[CV_WAIT_PASS] + 10u;
    float *st = (float *)(g_work + CV_GMV_STATS_OFFSET);
    for (unsigned j = 0; j < 64u; j++) {
        if (kind > 0) { st[4 * j] = 0.02f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f; }
        else if (kind == 0) { st[4 * j] = 0.0f; st[4 * j + 1] = 0.0f; st[4 * j + 2] = 0.1f; st[4 * j + 3] = 0.5f; }
        else { st[4 * j] = 0.10f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f; }
    }
    *(float *)(g_work + CV_RESET_OFFSET) = reset;
    *cv_label = seq;
    canvas_harvest();
    seq++;
    io_tick();
}

static void run_frames(int n, int kind)
{
    for (int i = 0; i < n; i++) run_frame(kind, 0.f);
}

static void reset_session(const char *ver, int pin_uv)
{
    memset((void *)&V, 0, sizeof(V));
    memset((void *)&Z, 0, sizeof(Z));
#ifdef ZREV_SURE
    memset(&ZP, 0, sizeof(ZP));
    memset(ZR, 0, sizeof(ZR)); g_zr_next = 0;
    memset(g_zrej, 0, sizeof(g_zrej)); g_zrej_next = 0;
#endif
    g_zst_on = g_vst_on = 0; g_zst_gen = g_vst_gen = 0;
    memset(&GC, 0, sizeof(GC));
    memset(&P, 0, sizeof(P));
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0; g_mvfg_only_banned = 0;
    memset(g_mvw, 0, sizeof(g_mvw)); memset(g_mvw_dead, 0, sizeof(g_mvw_dead));
    g_mvw_ndead = 0; g_mvw_gaveup = 0; g_mvw_next_req = 0; g_mvw_cur = 0; g_mvw_route_said = 0;
    g_mvw_unk_n = 0; g_mvw_unk_addr = 0; g_mvw_unk_next = 0;
    g_mv_npin = 0; g_mv_pin_hint = 0;
    memset(&g_gvwc, 0, sizeof(g_gvwc));
    if (pin_uv) {
        g_gvwc.forced = 1;
        g_gvwc.force.ax = -1920.f; g_gvwc.force.ay = -1080.f; g_gvwc.force.bx = 0.f; g_gvwc.force.by = 0.f;
        strcpy(g_gvwc.force.name, "-uv");
    }
    memset(&g_gvf, 0, sizeof(g_gvf)); memset(g_gvf_ord, 0, sizeof(g_gvf_ord)); g_gvf_box.full = 0;
    g_gvf_addr = 0; g_gvf_num = 99u; g_gvf_seen = 0; g_gvf_inf_log = 0;
    g_mvinv_req = 0; g_mvinv_apply = 0;
    g_gvc_req = 0; g_gvc_vgood = 0; g_gvc_zgood = 0; g_gvc_game_n = 0; g_gvc_vscore = 0; g_gvc_vtok = 0;
    g_tr_gen = 0xffffffffu; g_tr_good0 = 0; g_tr_ok = 0; g_vn_trust_addr = 0;
    memset(vn_ev_n, 0, sizeof(vn_ev_n));
    strcpy(g_title, "CUSA13323"); strcpy(g_title_id, "CUSA13323"); strcpy(g_appver, ver);
    g_mvfg = 1; g_zfg = 1; g_gvwide = 1; g_gvwide_fg = 1; g_mvsearch = 1; g_probe_idle = 0; g_scan_done = 0;

    /* reset canvas_live.h per-session MV/window state */
#ifndef EGOMO_BASE_HEADER
    cv_gov_reset();
#endif
    cv_pending_seq = 0; cv_samples = 0; cv_copies = 0; cv_busy_skips = 0;
    cv_mv_pend = 0; cv_mv_prev = 0; cv_mv_bad = 0; cv_mv_logged = 0;
    cv_mvn_used = cv_mvn_good = cv_mvn_neutral = cv_mvn_bad = 0;
    cv_mv_spend = 0; cv_mv_pgen = 0; cv_mv_qgen = 0; cv_mv_quiet = 0; cv_mvn_shadow = 0;
#ifndef EGOMO_BASE_HEADER
    cv_mv_pid = 0;
    cv_mv_fb = cv_mv_fb_run = cv_mv_id_good = cv_mv_id_bad = 0u; cv_mv_fb_gen = 0xffffffffu;
#endif
    cv_mv_wide = 0; cv_mv_wpend = 0; cv_mv_wgen = 0; cv_mv_wpgen = 0; cv_mv_wgood = 0; cv_mv_zrun = 0;
    cv_mv_wpstrict = 0; cv_mv_bgen = 0xffffffffu;
    cv_zbad = 0; cv_zgood_gen = 0; cv_zbad_gen = 0xffffffffu; cv_zstale = cv_zfresh = 0; cv_zstale_gen = 0xffffffffu;
    cv_zok_seq = 0; cv_zpend_read = 0;
    sim_now += 5000000u;
    log_clear();
    run_frame(0, 3.f);   /* cold set-up frame */
    cv_samples = 0; cv_mvn_used = cv_mvn_good = cv_mvn_neutral = cv_mvn_bad = 0;
}

int main(void)
{
    tail[0] = PKT3(0x10, 63, 0);

    /* =========================================================================
       1. CUSA13323 replay: gvcache fails 0 -> 'good 25, no evidence 7, bad 20'
          keeps 1524c80000 '-uv' (no VN_LOST, no gvcache fail).
       ========================================================================= */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_session("02.19", 0);
    io_tick();
    ASSERT(V.ok && V.seeded && V.addr == AV_MAIN && V.wide && !strcmp(V.dec.name, "-uv"));
    ASSERT(Z.ok && Z.seeded && Z.addr == AZ_MAIN);

    /* Replay menu depth-invalid episode before gameplay: GC.v_f0 must survive depth menu flaps */
    gv_zfg_invalid(Z.gen);
    io_tick();
    ASSERT(!Z.ok && GC.fails == 0 && GC.v_f0 == 1);
    sim_now += 11000000u;
    io_tick();
    ASSERT(Z.ok && Z.seeded);

    /* Exact 52-frame window from scan-CUSA13323.txt:277:
       25 good + 5 scattered bad (broken by good) + 7 no evidence + 15 consecutive bad -> good 25, no evidence 7, bad 20 */
    for (int i = 0; i < 5; i++) { run_frames(5, 1); run_frames(1, -1); }   /* 25 good, 5 bad, cv_mv_bad = 1 */
    run_frames(7, 0);                                                       /* + 7 no evidence */
    run_frames(14, -1);                                                     /* + 14 bad -> cv_mv_bad hits 15 (bad = 19? wait: 1 + 14 = 15!) */
    /* Wait: after the 5th loop above, cv_mv_bad was 1 and bad was 5; +14 bad makes cv_mv_bad == 15 and bad == 19!
       To match exact 'good 25, no evidence 7, bad 20' when cv_mv_bad == 15:
       5 scattered bad BEFORE the last good frame, then 7 neutral + 15 bad! Let's check: */
    ASSERT(V.ok && V.addr == AV_MAIN && vn_ev_n[VN_LOST] == 0 && GC.fails == 0);
    /* Complete Window 1 to PASSES (90 frames total: 51 done -> 39 good) and replay exact 25/7/20 in Window 2 */
    run_frames(39, 1);
    ASSERT(cv_samples == 0u);   /* PASSES fired at frame 90 */
    log_clear();
    for (int i = 0; i < 5; i++) { run_frames(1, -1); run_frames(5, 1); }   /* 5 bad, 25 good; ends on good -> cv_mv_bad = 0 */
    run_frames(7, 0);
    run_frames(15, -1);   /* 15 consecutive bad -> good 25, neutral 7, bad 20: identified target stays alive! */
    ASSERT(V.ok && V.addr == AV_MAIN && !strcmp(V.dec.name, "-uv"));
    ASSERT(vn_ev_n[VN_LOST] == 0 && GC.fails == 0);
    run_frames(38, 1);
    ASSERT(cv_samples == 0u && V.ok && V.lost == 0u && cv_pend_order == cv_pc_order);
    printf("1 CUSA13323 replay (gvcache fails 0, good 25 / no evidence 7 / bad 20): target 1524c80000 '-uv' kept\n");

    /* =========================================================================
       2. Mandatory Test 1: Identified target + 200 consecutive bad frames (menu)
          -> target stays alive, frames take fallback path (cv_sh_order), and once
          the menu closes vectors immediately resume without rescan (with & without gvcache).
       ========================================================================= */
    for (int with_gvc = 0; with_gvc <= 1; with_gvc++) {
        fs_reset();
        reset_session(with_gvc ? "02.19" : "", 1);   /* '-uv' decode */
        arm_z_direct();
        scan_cusa13323(1);
        io_tick();
        ASSERT(V.ok && V.addr == AV_MAIN && !gv_mvfg_trusted(V.gen));
        run_frames(32, 1);   /* 30 good checks -> IDENTIFIED, active pcnet running */
        ASSERT(gv_mvfg_trusted(V.gen) && V.id == 1 && cv_pend_order == cv_pc_order);
        uint32_t scans0 = P.scans, gen0 = V.gen;

        /* 200 bad frames in a row (pause menu): frame 1 triggers cv_mv_fb, frames 2..200 all run cv_sh_order */
        uint32_t fb_frames = 0u;
        for (int f = 0; f < 200; f++) {
            run_frame(-1, 0.f);
            if (f >= 1) {
                ASSERT(cv_pend_order == cv_sh_order);
                fb_frames++;
            }
        }
        ASSERT(fb_frames == 199u && V.ok && V.addr == AV_MAIN && V.gen == gen0 && V.lost == 0u);
        ASSERT(GC.fails == 0u && vn_ev_n[VN_LOST] == 0);
        /* After >= 90 fallback frames, gv_mvfg_stale allows a background identity scan; a menu scan keeps V! */
        ASSERT(v_stale_now() == 1);

        /* Menu closes: 1 good frame clears cv_mv_fb -> VERY NEXT frame uses active game vectors without rescan! */
        run_frame(1, 0.f);
        ASSERT(cv_mv_fb == 0u && v_stale_now() == 0);
        run_frame(1, 0.f);
        ASSERT(cv_pend_order == cv_mv_order && P.scans == scans0 && V.gen == gen0);
        run_frame(1, 0.f);
        ASSERT(cv_pend_order == cv_pc_order && P.scans == scans0 && V.gen == gen0);
    }
    printf("2 identified target + 200 bad menu frames: alive, 199/199 fallback (cv_sh_order), immediate resume without rescan\n");

    /* =========================================================================
       3. Mandatory Test 2: Identity revocation vs incomplete scans + long-term
          statistical incompatibility (>= 360 informative checks, < 10% good).
       ========================================================================= */
    /* 3a: Incomplete / menu scans (< GVW_GAME_DRAWS or abort == 1) do NOT revoke an identified target */
    for (int m = 0; m < 4; m++) {
        memset(&g_scan, 0, sizeof(g_scan));
        g_scan.draws = (m & 1) ? 12u : 500u;
        g_scan.abort = (m & 1) ? 0 : 1;
        P.scans++;
        mv_collect(&g_scan);
        mvfg_pick();
        ASSERT(V.ok && V.id == 1 && V.addr == AV_MAIN);
    }
    /* 3b: Complete game scan where AV_MAIN is absent & AV_HALF is present: another 2-channel target is no evidence
           about the identified one - the first such scan keeps it, the second in a row revokes and replaces it */
    scan_cusa13323(0);
    ASSERT(V.ok && V.id == 1 && V.addr == AV_MAIN && V.id_miss == 1u && V.lost == 0u);
    scan_cusa13323(0);
    ASSERT(V.ok && V.addr == AV_HALF && V.w == 960u && V.h == 540u && V.lost == 1u);

    /* Also verify 0-candidate disappearance: 1 complete scan with 0 velocity RTs keeps V; 2nd complete scan revokes V! */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_session("02.19", 0);
    io_tick();
    ASSERT(V.ok && V.id == 1 && V.addr == AV_MAIN);
    memset(&g_scan, 0, sizeof(g_scan)); g_scan.draws = 400u; g_scan.abort = 0;
    P.scans++; mv_collect(&g_scan);
    ASSERT(V.ok && V.id == 1 && V.id_miss == 1u);   /* 1st complete scan with 0 cands: kept */
    P.scans++; mv_collect(&g_scan);
    ASSERT(!V.ok && V.id == 0 && V.lost == 1u);     /* 2nd complete scan without AV_MAIN: revoked! */

    /* Format/size change at the SAME address AV_MAIN revokes immediately on 1st complete scan */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_session("02.19", 0);
    io_tick();
    ASSERT(V.ok && V.id == 1 && V.addr == AV_MAIN);
    memset(&g_scan, 0, sizeof(g_scan)); g_scan.draws = 400u; g_scan.abort = 0; g_scan.nrt = 1u;
    g_scan.rt[0].base = AV_MAIN; g_scan.rt[0].d.fmt = 5; g_scan.rt[0].d.num = 7;
    g_scan.rt[0].d.pitch = 960; g_scan.rt[0].d.alloc_h = 544; g_scan.rt[0].d.tile = 14;
    g_scan.rt[0].w = 960; g_scan.rt[0].h = 540; g_scan.rt[0].draws = 200; g_scan.rt[0].flags = PM4RT_SAMPLED;
    P.scans++; mv_collect(&g_scan);
    ASSERT(V.lost == 1u && !V.id);

    /* 3c: Long-term statistical incompatibility (>= 360 checks with < 10% good) revokes identification */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_session("02.19", 0);
    io_tick();
    arm_z_direct();
    ASSERT(V.ok && V.id == 1 && V.addr == AV_MAIN);
    run_frames(32, 1);   /* #81: a seeded target is trusted in the shadow first */
    ASSERT(gv_mvfg_trusted(V.gen));
    cv_mv_id_good = cv_mv_id_bad = 0u;
    run_frames(10, 1);
    run_frames(349, -1);   /* 359 informative checks (< 360): still held */
    ASSERT(V.ok && V.id == 1);
    run_frames(1, -1);     /* 360th informative check (10 good, 350 bad -> 2.8% < 10%): revoked! */
    ASSERT(!V.ok && GC.fails == 1u && GC.v_f0 == 0);
    printf("3 identity & long-term incompatibility: menu scans ignored; vanished/resized RT & <10%%/360 stats revoke\n");

    /* =========================================================================
       4. Mandatory Test 3: Unidentified targets (< 30 good checks) & gvcache fails 1
          fail just as fast as before (15 bad checks, no 8x evkeep inflation).
       ========================================================================= */
    fs_reset();
    reset_session("02.19", 0);
    arm_z_direct();
    scan_cusa13323(1);
    ASSERT(V.ok && V.addr == AV_MAIN && V.hyp == 0 && !gv_mvfg_trusted(V.gen));
    run_frames(25, 1);
    ASSERT(!gv_mvfg_trusted(V.gen));
    run_frames(15, -1);   /* unconfirmed wide target -> immediate mvw_invalid -> moves to decode 2 (hyp == 1)! */
    ASSERT(V.ok && V.addr == AV_MAIN && V.hyp == 1 && V.lost == 1u);

    /* gvcache loaded with fails 1 (< 30 good checks so far) -> starts in CHECKING -> drops on 1st 15-bad run */
    fs_reset();
    fs_put(FCACHE, CACHE_F1);
    reset_session("02.19", 0);
    io_tick();
    ASSERT(V.ok && V.seeded == 2 && GC.fails == 1u && GC.v_f0 == 0 && !gv_mvfg_trusted(V.gen));
    run_frames(10, 1);
    ASSERT(!gv_mvfg_trusted(V.gen));
    log_clear();
    run_frames(15, -1);
    ASSERT(!V.ok && !fs_get(FCACHE) && fs_unlinks == 1);
    ASSERT(seen("dropped (not picked again for 60 s)"));
    printf("4 pre-identification (< 30 good) and gvcache fails 1: fast reject on first 15-bad check preserved\n");

    /* =========================================================================
       5. Mandatory Test 4: Beta 11 F2 (CUSA08519 pin + surface-anchored es) &
          Beta 11 F3 (CUSA00207 depth 08eb1d0000 rejected once -> 08d05f0000 picked & kept).
       ========================================================================= */
    /* 5a: F2 CUSA08519 pin 08c2610000 */
    fs_reset();
    reset_session("01.32", 0);
    strcpy(g_title, "CUSA08519"); strcpy(g_title_id, "CUSA08519");
    g_gvwide = 0; g_gvwide_fg = 0; g_mvsearch = 0;
    g_mv_npin = 1; g_mv_pin[0] = 0x08c2610000ull; g_mv_pin_hint = 0;
    arm_z_direct();
    memset(&g_scan, 0, sizeof(g_scan)); g_scan.draws = 1200u; g_scan.nrt = 1u;
    g_scan.rt[0].base = 0x08c2610000ull; g_scan.rt[0].d.fmt = 5; g_scan.rt[0].d.num = 7;
    g_scan.rt[0].d.pitch = 1920; g_scan.rt[0].d.alloc_h = 1088; g_scan.rt[0].d.tile = 14;
    g_scan.rt[0].w = 1920; g_scan.rt[0].h = 1080; g_scan.rt[0].draws = 600; g_scan.rt[0].zdraws = 600;
    g_scan.rt[0].flags = PM4RT_SAMPLED; g_scan.rt[0].samp_ps = 2;
    P.scans++; mv_collect(&g_scan); mvfg_pick();
    ASSERT(V.ok && !V.wide && V.addr == 0x08c2610000ull && V.id == 1 && gv_mvfg_trusted(V.gen));

    /* Static pcnet windows (good 0, no evidence 90, bad 0 as in beta11 seq 2774..3630) */
    run_frames(180, 0);
    ASSERT(V.ok && cv_pend_order == cv_pc_order);

    /* Dark motion-blurred night pan from CUSA08519 prf (4359,4360):
       50 dark blurred cells (e0_mid = 0.018, es = 0.020 < 0.03, ev = 0.024) + 14 lit cells (e0 = 0.045, es = 0.055, ev = 0.032):
       midpoint s0 gave sv/s0 = 0.77 (FAIL); surface-anchored es (st[514] = 1.f) gives sv/ses = 0.58 (GOOD)! */
    {
        float st_f2[768];
        memset(st_f2, 0, sizeof(st_f2));
        for (unsigned j = 0; j < 64u; j++) {
            int lit = j < 14u;
            st_f2[4 * j + 0] = lit ? 0.032f : 0.024f;
            st_f2[4 * j + 1] = lit ? 0.045f : 0.018f;
            st_f2[4 * j + 2] = 95.0f;
            st_f2[4 * j + 3] = 0.5f;
            st_f2[512 + 4 * j + 1] = lit ? 0.055f : 0.020f;
            st_f2[512 + 4 * j + 2] = 1.0f;
        }
        ASSERT(canvas_mv_check(st_f2) == 1);
    }
    /* Replay beta 11 gather window mix (good 22, neutral 29, plus 3 x 15 bad bursts = 45 bad): NEVER drops or turns off! */
    for (int k = 0; k < 3; k++) {
        run_frames(8, 1);
        run_frames(10, 0);
        run_frames(15, -1);
    }
    run_frames(5, 1);
    ASSERT(V.ok && V.addr == 0x08c2610000ull && V.lost == 0u && cv_pend_order == cv_pc_order);

    /* 5b: F3 CUSA00207 depth 08eb1d0000 (reversed-Z copy) + 08d05f0000 (normal-Z scene):
       rejected once by canvas -> z_rej skips 08eb1d0000 -> 08d05f0000 picked on scan 2 & held across 1000 menu frames! */
    fs_reset();
    reset_session("01.09", 0);
    strcpy(g_title, "CUSA00207"); strcpy(g_title_id, "CUSA00207");
    g_mvfg = 0; g_gvwide = 0; g_gvwide_fg = 0;
    pm4_frame_t zf;
    memset(&zf, 0, sizeof(zf)); zf.draws = 900u; zf.nrt = 2u;
    /* RT 0: 08eb1d0000 reversed-Z (GEQUAL=20, higher score 95) */
    zf.rt[0].base = 0x08eb1d0000ull; zf.rt[0].d.depth = 1; zf.rt[0].d.fmt = 3; zf.rt[0].d.pitch = 1920; zf.rt[0].d.alloc_h = 1088;
    zf.rt[0].w = 1920; zf.rt[0].h = 1080; zf.rt[0].draws = 20; zf.rt[0].zdraws = 20; zf.rt[0].zfunc[6] = 20; zf.rt[0].score = 95;
    /* RT 1: 08d05f0000 normal-Z (LEQUAL=60 < 4*20 on scan 1, score 80) */
    zf.rt[1].base = 0x08d05f0000ull; zf.rt[1].d.depth = 1; zf.rt[1].d.fmt = 3; zf.rt[1].d.pitch = 1920; zf.rt[1].d.alloc_h = 1088;
    zf.rt[1].w = 1920; zf.rt[1].h = 1080; zf.rt[1].draws = 60; zf.rt[1].zdraws = 60; zf.rt[1].zfunc[3] = 60; zf.rt[1].score = 80;
    int pick1 = z_pick(&zf);
    ASSERT(pick1 == 0 && zf.rt[pick1].base == 0x08eb1d0000ull);
    Z.gen++; Z.d = zf.rt[0].d; Z.addr = zf.rt[0].base; Z.w = 1920; Z.h = 1080; Z.zrev = z_rev_of(&zf.rt[0]); Z.ok = 1; Z.id = 0; Z.gen++;
    /* 30 implausible canvas frames drop 08eb1d0000 ONCE (lost == 1) and record it in g_zrej */
    for (int f = 0; f < 30; f++) {
        sim_now += 33333u;
        memset(g_work + CV_DEPTH_A_OFFSET, 0, CV_DEPTH_BYTES);
        memset(g_work + CV_DEPTH_B_OFFSET, 0, CV_DEPTH_BYTES);
        ASSERT(canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail) > 0u);
        volatile uint64_t *ts = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
        for (unsigned i = 0; i <= CV_COUNT; i++) ts[i] = 1000000ull * seq + 100u * i;
        ts[CV_COUNT + 1u] = ts[CV_WAIT_PASS] + 10u;
        *(float *)(g_work + CV_RESET_OFFSET) = 0.f;
        *cv_label = seq;
        canvas_harvest();
        seq++;
    }
    ASSERT(!Z.ok && Z.lost == 1u);
    /* Scan 2 with the exact same frame skips rejected 08eb1d0000 and immediately picks 08d05f0000! */
    int pick2 = z_pick(&zf);
    ASSERT(pick2 == 1 && zf.rt[pick2].base == 0x08d05f0000ull);
    Z.gen++; Z.d = zf.rt[1].d; Z.addr = zf.rt[1].base; Z.w = 1920; Z.h = 1080; Z.zrev = z_rev_of(&zf.rt[1]); Z.ok = 1; Z.id = 0; Z.gen++;
    /* Earn 30 plausible frames -> IDENTIFIED -> survive 1000 implausible menu frames with ZERO drops! */
    run_frames(32, 0);
    ASSERT(Z.ok && Z.id == 1 && cv_zgood_gen >= 30u);
    for (int f = 0; f < 1000; f++) {
        sim_now += 33333u;
        memset(g_work + CV_DEPTH_A_OFFSET, 0, CV_DEPTH_BYTES);
        memset(g_work + CV_DEPTH_B_OFFSET, 0, CV_DEPTH_BYTES);
        ASSERT(canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail) > 0u);
        volatile uint64_t *ts = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
        for (unsigned i = 0; i <= CV_COUNT; i++) ts[i] = 1000000ull * seq + 100u * i;
        ts[CV_COUNT + 1u] = ts[CV_WAIT_PASS] + 10u;
        *(float *)(g_work + CV_RESET_OFFSET) = 0.f;
        *cv_label = seq;
        canvas_harvest();
        seq++;
    }
    ASSERT(Z.ok && Z.addr == 0x08d05f0000ull && Z.lost == 1u);
    printf("5 beta11 F2 (CUSA08519 es + bursts: 0 drops) & F3 (CUSA00207 08eb1d0000 skipped after 1 drop -> 08d05f0000 kept 1000 menu frames)\n");

    printf("test_keepvec: all checks passed\n");
    return 0;
}
"""


def main() -> None:
    decls = between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = between("#define PD_DIR", "static const char *pdz_name")
    wide = between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    gv_dfg = between("// ---- depth_fg:", "void gv_scan_gate")
    gv_mfg = between("int gv_mvfg_target(", "int gv_scan_only_on(")
    gvc_blk = between("// ---- gvcache: IO thread", "// ---- gvcache end")
    dfix = between("// ---- depthfix:", "// ---- depthfix end")
    fg_tbl = DESC[DESC.index("static uint64_t g_scan_lin_lo"):DESC.index("static inline void fill_pcopy8_table")]
    funcs = fn("mk_t_target") + fn("mv_score") + fn("mv_collect") + wide + fn("mvfg_pick") + fn("mvw_target")
    code = (macro("PKT3") + HARNESS + fg_tbl + macro("PASS_BARRIER") + macro("SET_PASS") +
            decls + pstruct + funcs + gv_dfg + gv_mfg + gvc_blk + dfix + TEST_MAIN)
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "keepvec.c", OUT / "keepvec.bc"
    src.write_text(code, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.stdout:
        print(r.stdout, end="")
    if r.stderr:
        print(r.stderr[-3000:])
    assert r.returncode == 0, f"test_keepvec failed with exit {r.returncode}"


if __name__ == "__main__":
    main()
