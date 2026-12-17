#!/usr/bin/env python3
"""Real-C verification of the unified GPU budget governor (classic/source/canvas_live.h cv_gov_*).

Compiles the real C implementation of canvas_live.h (canvas_build + canvas_harvest + cv_gov_*) with clang and verifies:
  1. Native period inference from the flip stream: 30 fps (~33.37 ms) vs 60 fps (~16.68 ms) via p25.
  2. <= 1 s reaction (24 frames = 0.8 s at 30 fps, 0.4 s at 60 fps): the measurement of whose load it is starts;
     every step down {FULL -> LITE -> CHEAP -> OFF} after it is one window.
  3. Robustness: isolated 50 ms spikes (< 6/24 frames), > 100 ms asset stalls, cold frames, GPU reset!=0 copy-B
     frames, and CPU-bound frames with >= 5 ms WaitFlipDone GPU slack never trigger false step-downs.
  4. Exponential probe backoff (15 -> 30 -> 60 -> 120 -> 240 s) and cold-free gather <-> pcnet transitions.
  5. beta13: the measure is the share of late frames in the window (27 fps under vsync = 33/33/50 ms steps down, the
     median would not); a return to the vectors after a fallback / copy frame never changes the tier; on any tier a
     late window is answered by one window without FG (the game's own load -> the tier stays, then one tier up on
     trial; our cost -> one tier down, judged by its first window), repeated only after a doubling pause.
  6. Console FTRACE replay (standalone embedded F1/F2 slices + full beta9run/beta10run/beta11run logs when present):
     - F1 (CUSA00207, beta11): steps down at +0.83 s after pcnet turns on at 99.71 s (100.55 s vs 153.52 s in beta11).
     - F2 (CUSA08519, beta11): 0 false triggers at 30.0 flips/s (including 145.3..147.2 s where pcfps falsely fired).
  7. Console 2026-11-20 (13-17): no step down before it is measured that generation is the cause - the game late by
     itself stays on FULL; a real cost descends one measured tier at a time; no ping-pong when the load changes
     hands; the first measurement is not held back by the pause; an uncalibrated GPU-time estimate never steps.
  GOVFULL (2026-11-27) replaced the rule of 2, 5 and 7: the measure is the mean period over 96 frames (the game's
  real frame rate), a step needs a felt (>= 1/24 of the period) and significant (>= 2 standard errors) harm against a
  48-frame window without FG; console 2026-11-27 jitter (25% of periods over the old late line at 30.0 flips/s) never
  measures. The replaced asserts and their reasons are listed in E:/ngfg/port/scan/GOVFULL_REPORT.md.
"""
from __future__ import annotations
import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "gpu_governor"))).resolve()
SCAN_DIR = pathlib.Path("E:/ngfg/port/scan")

sys.path.insert(0, str(HERE))
import test_keepvec as KV  # noqa: E402

C_TEST = r"""
#ifdef _WIN32
void *__stdcall VirtualAlloc(void *, size_t, uint32_t, uint32_t);
static uint8_t *fixed_alloc(uint64_t want, size_t n)
{
    void *p = VirtualAlloc((void *)(uintptr_t)want, n, 0x3000u, 0x04u);
    if (!p) p = VirtualAlloc(0, n, 0x3000u, 0x04u);
    ASSERT(p != 0);
    return (uint8_t *)p;
}
#else
#include <stdlib.h>
static uint8_t *fixed_alloc(uint64_t want, size_t n) { (void)want; uint8_t *p = calloc(1, n); ASSERT(p); return p; }
#endif

static uint8_t *egoflex;
static size_t flex_avail = 64u << 20;
static int sceKernelAvailableFlexibleMemorySize(size_t *out) { *out = flex_avail; return 0; }
static void *alloc_flex_gpu(size_t bytes, size_t align) { (void)bytes; (void)align; return egoflex; }

#define XCAM8_RSRC1 0x1111u
#define XCAM8_RSRC2 0x2222u
#define EGOMO_PYR_RSRC1 0x3101u
#define EGOMO_PYR_RSRC2 0x3102u
#define EGOMO_BM_RSRC1  0x3201u
#define EGOMO_BM_RSRC2  0x3202u
#define EGOMO_SOLVE_RSRC1 0x3301u
#define EGOMO_SOLVE_NWORDS 6144   /* c236tier.h copies it into the tier's work (ZCAM) */
#define EGOMO_SOLVE_RSRC2 0x3302u
#define EGOMO_VEC_RSRC1 0x3401u
#define EGOMO_VEC_RSRC2 0x3402u
#define EGOMO_REF_RSRC1 0x3501u
#define EGOMO_REF_RSRC2 0x3502u
static const uint32_t egomo_pyr_code[4] = { 1 }, egomo_bm_code[4] = { 2 }, egomo_solve_code[EGOMO_SOLVE_NWORDS] = { 3 },
                      egomo_vec_code[4] = { 4 }, egomo_ref_code[4] = { 5 };
static uint32_t g_xcam_off = 0;
int gv_cam_mv_on(void) { return 0; }
int gv_cam_mv_capture(uint32_t s, float h[16]) { (void)s; (void)h; return 0; }
void gv_cam_mv_confirm(int c) { (void)c; }
uint32_t gv_cam_mv_static(void) { return 0; }
static int ego_on = 0;
int gv_egomo_on(void) { return ego_on; }
void gv_egomo_fx_fy(float *fx, float *fy) { *fx = 1.3f; *fy = 2.3f; }
void gv_egomo_submit_samples(const void *s, uint32_t q) { (void)s; (void)q; }
void gv_egomo_confirm(int c) { (void)c; }
void gv_egomo_cpu_stats(uint32_t *a, uint32_t *m, uint32_t *n) { *a = 400u; *m = 500u; *n = 8u; }

#define CV_CAMMV 1
#define CV_EGOMO 1
"""

C_BODY = r"""
static float gs_mv_m = 0.5f;   /* 0: every check of the game vectors says nothing (no trust is earned) */
static uint32_t run_one(uint32_t dt_us, uint32_t gpu_us, uint32_t slack_us, float reset)
{
    sim_now += dt_us;
    fill_plausible_depth();
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, dt_us, 1, 1, 15, tail);
    if (!n) { seq++; return 0u; }
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    /* Rate calibrated to 1000 ticks/ms -> 1 tick == 1 us! */
    uint64_t base = sim_now;
    for (unsigned i = 0; i <= cv_pend_count; i++) t[i] = base + (uint64_t)gpu_us * i / (cv_pend_count ? cv_pend_count : 1u);
    t[cv_pend_wait] = base + gpu_us / 2u;
    t[CV_COUNT + 1u] = t[cv_pend_wait] + slack_us;
    t[cv_pend_count] = base + gpu_us + slack_us;
    if (cv_ego_pend) {
        volatile uint64_t *es = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_EGO_STAMP);
        es[0] = base; es[1] = base + 10u;
    }
    float *st = (float *)(g_work + CV_GMV_STATS_OFFSET);
    for (unsigned j = 0; j < 64u; j++) {
        st[4 * j] = 0.02f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = gs_mv_m;
        st[512 + 4 * j + 1] = 0.10f;
    }
    *(float *)(g_work + CV_RESET_OFFSET) = reset;
    *cv_label = seq;
    canvas_harvest();
    seq++;
    return n;
}

/* A cost model per tier: the period of a frame with generation on FULL / LITE / CHEAP and without it (OFF), and how
   many frames of every 24 are 50 ms hitches there. run_cost() picks the period of the tier the frame is built on and
   counts what the governor did: frames without FG, measurements (and the shortest gap between two), tier changes,
   late frames, the first frame on LITE / CHEAP and whether LITE was reached before any measurement */
static uint32_t gc_dt[4], gc_hitch[4], gc_i;
static uint64_t gs_frames, gs_off, gs_meas, gs_changes, gs_late, gs_lite_at, gs_cheap_at, gs_meas_gap, gs_last_meas, gs_trig;
static uint32_t gs_seen, gs_lite_unmeasured;
static void gov_cost(uint32_t full, uint32_t lite, uint32_t cheap, uint32_t off)
{
    gc_dt[0] = full; gc_dt[1] = lite; gc_dt[2] = cheap; gc_dt[3] = off;
    gc_hitch[0] = gc_hitch[1] = gc_hitch[2] = gc_hitch[3] = 0u;
}
static void gs_clear(void)
{
    gs_frames = gs_off = gs_meas = gs_changes = gs_late = gs_lite_at = gs_cheap_at = gs_last_meas = gs_trig = 0ull;
    gs_meas_gap = ~0ull; gs_seen = 1u << cv_gov_tier; gs_lite_unmeasured = 0u;
}
static uint32_t run_cost(void)
{
    static const uint32_t gpu_by_tier[4] = { 5500u, 2800u, 1500u, 0u };
    uint32_t t = cv_gov_tier, m0 = cv_gov_meas, dt = (gc_i++ % 24u) < gc_hitch[t] ? 50050u : gc_dt[t];
    uint32_t n = run_one(dt, gpu_by_tier[t], 10u, 0.f);
    gs_frames++;
    if (t == CV_GOV_OFF) gs_off++;
    if (dt > 2u * CV_GOV_VB_US + (CV_GOV_VB_US >> 3)) gs_late++;
    if (!m0 && cv_gov_meas) {
        if (gs_meas && sim_now - gs_last_meas < gs_meas_gap) gs_meas_gap = sim_now - gs_last_meas;
        gs_meas++; gs_last_meas = sim_now;
    }
    if (cv_gov_tier != t && !gs_changes++) gs_trig = gs_frames;   /* the first reaction to the load */
    if (cv_gov_tier == CV_GOV_LITE && !gs_lite_at) { gs_lite_at = gs_frames; if (!gs_meas) gs_lite_unmeasured = 1u; }
    if (cv_gov_tier == CV_GOV_CHEAP && !gs_cheap_at) gs_cheap_at = gs_frames;
    gs_seen |= 1u << cv_gov_tier;
    return n;
}
static void run_cost_for(uint64_t us) { uint64_t t0 = sim_now; while (sim_now - t0 < us) run_cost(); }

/* GOVBUSY: one game frame with a choice: busy = our previous canvas frame is still on the GPU at this flip (a busy
   skip), else it finished (its stamps and label are written and harvested first). Counts tier changes */
static uint64_t gb_changes;
static float gb_reset;   /* GOVDEPTH2: the reset of a finished frame (3: a cold copy), 0 elsewhere */
static void gb_done(void)
{
    if (!cv_pending_seq) return;
    volatile uint64_t *ts = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    for (unsigned q = 0; q <= cv_pend_count; q++) ts[q] = sim_now - 30000u + 1000u * q / (cv_pend_count ? cv_pend_count : 1u);
    ts[cv_pend_wait] = sim_now - 29500u; ts[CV_COUNT + 1u] = ts[cv_pend_wait] + 100u; ts[cv_pend_count] = sim_now - 28800u;
    *(float *)(g_work + CV_RESET_OFFSET) = gb_reset;
    *cv_label = cv_pending_seq;
    canvas_harvest();
}
static uint32_t gb_frame(int busy, uint32_t dt)
{
    uint32_t t0 = cv_gov_tier;
    sim_now += dt;
    fill_plausible_depth();
    if (!busy) gb_done();
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, dt, 1, 1, 15, tail);
    seq++;
    if (cv_gov_tier != t0) gb_changes++;
    return n;
}

static void arm_std_mv(void)
{
    reset_session("01.32", 0);
    strcpy(g_title, "CUSA08519"); strcpy(g_title_id, "CUSA08519");
    arm_z_direct();
    g_scan.nrt = 1u; g_scan.draws = 1200u;
    memset(&g_scan.rt[0], 0, sizeof(g_scan.rt[0]));
    g_scan.rt[0].base = AV_MAIN; g_scan.rt[0].w = 1920u; g_scan.rt[0].h = 1080u;
    g_scan.rt[0].d.fmt = 5u; g_scan.rt[0].d.num = 7u; g_scan.rt[0].d.pitch = 1920u;
    g_scan.rt[0].d.alloc_h = 1088u; g_scan.rt[0].d.tile = 14u;
    g_scan.rt[0].draws = g_scan.rt[0].zdraws = 600u; g_scan.rt[0].flags = 0x501u;
    g_scan.rt[0].slot_mask = 1u; g_scan.rt[0].samp_ps = 2u;
    P.scans++;
    mv_collect(&g_scan);
    mvfg_pick();
    ASSERT(V.ok && !V.wide);
    for (int i = 0; i < 95; i++) run_one(33367u, 5300u, 8000u, 0.f);
    ASSERT(gv_mvfg_trusted(V.gen) && cv_rate >= 950u && cv_rate <= 1050u && cv_gov_tier == CV_GOV_FULL);
}

static void arm_ownflow(void)
{
    reset_session("01.00", 0);
    strcpy(g_title, "CUSA05571"); strcpy(g_title_id, "CUSA05571");
    arm_z_direct();
    V.ok = 0;   /* pure own-flow: no game motion vectors */
    for (int i = 0; i < 95; i++) run_one(33367u, 5500u, 6000u, 0.f);
    ASSERT(cv_rate >= 950u && cv_rate <= 1050u && cv_gov_tier == CV_GOV_FULL);
    ASSERT(cv_pend_order == NULL && cv_pend_count == CV_BASE_COUNT && cv_pend_wait == CV_WAIT_PASS);
}

static uint32_t count_pm4_dispatches(const uint32_t *p, uint32_t words)
{
    uint32_t disp = 0u, k = 0u;
    while (k < words) {
        uint32_t hdr = p[k];
        ASSERT((hdr >> 30) == 3u);
        uint32_t op = (hdr >> 8) & 0xFFu, cnt = ((hdr >> 16) & 0x3FFFu) + 1u;
        if (op == 0x15u) disp++;
        k += 1u + cnt;
    }
    ASSERT(k == words);
    return disp;
}

/* Embedded real FTRACE dh_us slices from beta11run:
   1) F1 CUSA00207 right at seq=2693 (99.71 s, pcnet vq on): first 30 frames (99.71..100.77 s) */
static const uint32_t f1_pcnet_open[] = {
    35682, 36235, 34574, 35800, 36405, 35293, 34552, 36110, 35420, 34910, 36512, 35108,
    34620, 35980, 36310, 35210, 34490, 35770, 36190, 35050, 34880, 35600, 36020, 35310,
    33780, 34197, 33557, 33610, 33890, 33420
};
/* 2) F2 CUSA08519 at 145.3..147.2 s (STAT gnm: 30.0 flips/s, right where beta11 pcfps falsely fired!) */
static const uint32_t f2_steady_30[] = {
    33129, 32458, 33512, 33193, 33371, 33387, 33275, 33490, 33243, 33392, 33536, 33315,
    33418, 33398, 33380, 33372, 33253, 33330, 33584, 33310, 33532, 33373, 33348, 33410,
    33303, 33517, 33224, 33360, 33400, 33355, 33006, 33395, 33689, 33468, 33283, 33366,
    33675, 32796, 33609, 33469, 33026, 33378, 33676, 33325, 33515, 33370, 33244, 33411
};

/* CUSA23264_T19_155.txt: copies per 90-frame PASSES window, beta14 tester log (240 windows) */
static const unsigned char tr_23264[] = {
    90, 86, 90, 90, 90, 90, 89, 88, 20, 0, 2, 2, 4, 5, 2, 0, 0, 0, 13, 0, 17, 90, 90, 90, 90, 90, 90, 90, 86, 90,
    90, 89, 90, 54, 76, 90, 90, 90, 59, 0, 0, 9, 37, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0,
    0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0, 12, 63, 82, 90, 90, 28, 0, 0, 0, 0, 0, 2, 45, 45, 45, 45, 46, 45, 45,
    45, 45, 45, 46, 46, 45, 45, 45, 45, 59, 62, 87, 85, 71, 45, 45, 45, 45, 46, 45, 45, 45, 45, 45, 45, 46, 45, 45, 45, 47,
    45, 45, 45, 45, 52, 48, 89, 89, 89, 90, 41, 0, 17, 46, 45, 45, 39, 87, 90, 90, 90, 90, 90, 38, 0, 1, 1, 0, 0, 2,
    0, 1, 0, 0, 0, 3, 3, 1, 0, 5, 1, 0, 2, 1, 0, 2, 3, 0, 1, 1, 3, 0, 5, 1, 0, 0, 0, 1, 0, 1,
    0, 0, 3, 2, 0, 0, 2, 0, 0, 2, 0, 0, 1, 1, 0, 1, 0, 0, 2, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1,
    0, 0, 2, 2, 0, 1, 0, 0, 1, 1, 0, 0, 0, 0, 1, 2, 10, 3, 2, 0, 1, 24, 78, 11, 65, 89, 86, 90, 90, 90,
};
/* CUSA16195_T8_93.txt: copies per 90-frame PASSES window, beta14 tester log (127 windows) */
static const unsigned char tr_16195[] = {
    6, 33, 28, 57, 90, 65, 0, 1, 83, 86, 68, 22, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    7, 1, 0, 38, 90, 48, 0, 5, 7, 7, 0, 0, 12, 0, 0, 42, 26, 0, 0, 55, 87, 78, 57, 80, 88, 86, 87, 87, 90, 89,
    88, 84, 62, 17, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 20, 31, 42, 79, 87, 88, 86, 87, 76, 38, 44, 35, 20, 47, 33,
    53, 38, 20, 61, 26, 38, 37, 44, 20, 33, 40, 22, 27, 50, 23, 24, 21, 44, 32, 49, 24, 65, 34, 15, 44, 38, 22, 36, 46, 29,
    9, 9, 34, 6, 33, 28, 57,
};
/* CUSA18534_T8_202.txt: copies per 90-frame PASSES window, beta14 tester log (204 windows) */
static const unsigned char tr_18534[] = {
    87, 0, 0, 0, 0, 87, 88, 90, 88, 88, 2, 2, 2, 1, 5, 3, 2, 4, 2, 0, 0, 0, 2, 8, 2, 0, 0, 0, 87, 9,
    1, 0, 0, 0, 0, 3, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 2, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 43, 44, 0, 0, 0, 0, 1, 0, 1, 1, 0, 1, 3, 0, 0,
    2, 43, 4, 7, 4, 1, 0, 6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 39, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    1, 7, 0, 0, 0, 40, 0, 0, 0, 2, 0, 1, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
};
/* CUSA03041_T34_274.txt: copies per 90-frame PASSES window, beta14 tester log (147 windows) */
static const unsigned char tr_03041[] = {
    90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90,
    90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90,
    90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90,
    90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90,
    90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 90, 81,
};

int main(int argc, char **argv)
{
    work = fixed_alloc(0x3000000000ull, CV_POOL_BYTES);
    gpu = fixed_alloc(0x3100000000ull, GPU_SZ);
    ctl = fixed_alloc(0x3200000000ull, 0x20000u);
    egoflex = fixed_alloc(0x3300000000ull, 0x180000u);
    g_gpu = gpu; g_work = work; g_pre_work = work;
    tail[0] = PKT3(0x10, 63, 0);

    /* Optional CLI replay mode: governor_bin --stdin [--novec] -> reads FTRACE rows from stdin */
    if (argc >= 2 && strcmp(argv[1], "--stdin") == 0) {
        extern int scanf(const char *, ...);
        int novec = argc >= 3 && strcmp(argv[2], "--novec") == 0;
        if (novec) arm_ownflow();
        else arm_std_mv();
        cv_gov_reset();
        cv_gov_route_id = novec ? 0u : 1u;
        unsigned t_ms = 0, dt = 0, gpu_u = 0, slk_u = 0, copy = 0;
        uint32_t prev_tier = cv_gov_tier, prev_bound = cv_gov_bound;
        while (scanf("%u %u %u %u %u", &t_ms, &dt, &gpu_u, &slk_u, &copy) == 5) {
            sim_now = (uint64_t)t_ms * 1000ull;
            if (!copy) cv_gov_sample(sim_now, dt, gpu_u, slk_u);
            if (cv_gov_tier != prev_tier || cv_gov_bound != prev_bound) {
                printf("EV %u tier=%u->%u bound=%u\n", t_ms, prev_tier, cv_gov_tier, cv_gov_bound);
                prev_tier = cv_gov_tier; prev_bound = cv_gov_bound;
            }
        }
        return 0;
    }

    /* GOVFULL (2026-11-27): the rule is the game's real frame rate (the mean period over 96 frames) with and without
       generation; a step needs a felt (>= 1/24 of the period) and significant (>= 2 standard errors) harm. Windows:
       suspicion after a long window (96 frames), the window without FG 48 frames, the tier's own fresh window up to
       96 frames (our cost from 48 frames on once significant). */
#define GOV_LONG_F (CV_GOV_LONG * CV_GOV_WIN)
#define GOV_OFF_F (CV_GOV_OFFW * CV_GOV_WIN)
#define GOV_SET_F 72u   /* PACEFIX: frames of the 2 s settle after FG comes back (30 fps, rounded up to blocks) */
    /* 1. Embedded F1 CUSA00207 pcnet opening (35.4 ms mean with FG, "plays like slow motion" at 26-29 flips/s): the
       suspicion within one long window (<= 3.5 s), measured; without FG 33.4 ms -> our cost -> LITE from the fresh
       window's first 48 frames */
    fs_reset();
    arm_std_mv();
    ASSERT(cv_pend_order == cv_pc_order && cv_gov_tier == CV_GOV_FULL);
    uint64_t t0 = sim_now;
    uint64_t down_us = 0, meas_us = 0;
    {
        unsigned nf = sizeof(f1_pcnet_open) / sizeof(f1_pcnet_open[0]);
        for (unsigned i = 0; cv_gov_tier != CV_GOV_LITE; i++) {
            ASSERT(i < GOV_LONG_F + GOV_OFF_F + GOV_SET_F + GOV_LONG_F);
            run_one(cv_gov_tier == CV_GOV_OFF ? 33367u : f1_pcnet_open[i % nf], 5500u, 5u, 0.f);
            if (cv_gov_meas && !meas_us) meas_us = sim_now - t0;
        }
    }
    down_us = sim_now - t0;
    ASSERT(meas_us > 0 && meas_us <= 3500000ull && down_us <= meas_us + 2u * GOV_OFF_F * 36000ull + 2000000ull + 24u * 36000ull);
    ASSERT(seen("our cost (one tier down") && cv_gov_trial == 2u);
    ASSERT(run_one(33367u, 2800u, 5u, 0.f) > 0u && cv_pend_order == cv_mv_order);

    /* 2. Embedded F2 CUSA08519 30.0 flips/s window + preceding CPU-slack / copy-B frames: NEVER fires */
    canvas_forget_pool();
    arm_std_mv();
    for (int i = 0; i < 120; i++) run_one(37400u, 5300u, 8500u, 0.f);   /* CPU-bound: >= 5 ms slack, no measurement */
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_pend_order == cv_pc_order && !cv_gov_meas_t);
    for (int i = 0; i < 60; i++) run_one(38500u, 2900u, 10000u, 1.f);    /* copy-B loading frames are not sampled */
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_pend_order == cv_pc_order);
    for (int r = 0; r < 4; r++)
        for (unsigned i = 0; i < sizeof(f2_steady_30) / sizeof(f2_steady_30[0]); i++) run_one(f2_steady_30[i], 5400u, 10u, 0.f);
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_pend_order == cv_pc_order && !cv_gov_meas_t);

    /* 3. the console 2026-11-27 case: submit jitter, 6 of 24 periods over period + 1/8 vblank (the old count: "late"),
       the mean on 33.37 ms (30.0 flips/s): no measurement, no step for 5 minutes */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(33367u, 33367u, 33367u, 33367u);
    gs_clear();
    {
        static const int32_t jit[8] = { 2600, -2600, 400, -400, 2700, -2700, 0, 0 };   /* 2 of 8 over 35.45 ms */
        uint64_t t1 = sim_now;
        for (uint32_t i = 0; sim_now - t1 < 300000000ull; i++) run_one((uint32_t)(33367 + jit[i % 8u]), 3000u, 10u, 0.f);
    }
    ASSERT(cv_gov_tier == CV_GOV_FULL && !cv_gov_meas_t && !seen("one window without FG"));
    printf("gov 3: 27.11 jitter (25%% of periods over the old late line, mean 33.37 ms): 300 s on FULL, 0 windows without FG\n");

    /* 4. 60 fps native title (16.68 ms): isolated 50 / 120 ms spikes do not step; FG really costs the game its period on
       FULL (20.5 ms), LITE (19.5) and CHEAP (19.2) against 16.68 without: one measurement, LITE and CHEAP each judged
       against it, then OFF (a 60 fps game may be switched off); 15 s on time on OFF -> probe 3 -> 2 */
    canvas_forget_pool();
    arm_std_mv();
    /* the rate is judged per block of 24 frames: the first whole block at the new rate (<= 47 frames, was 24) */
    for (int i = 0; i < 48; i++) run_one(16683u, 1800u, 2000u, 0.f);
    ASSERT(cv_gov_is60 == 1u && cv_gov_tier == CV_GOV_FULL);
    for (int i = 0; i < 4; i++) {
        run_one(50000u, 5200u, 10u, 0.f);
        run_one(120000u, 5200u, 10u, 0.f);
        for (int j = 0; j < 5; j++) run_one(16683u, 5200u, 1000u, 0.f);
    }
    ASSERT(cv_gov_tier == CV_GOV_FULL);
    gov_cost(20500u, 19500u, 19200u, 16683u);
    gs_clear();
    { int k = 0; while (cv_gov_tier != CV_GOV_OFF || cv_gov_meas) { ASSERT(++k <= 8 * GOV_LONG_F); run_cost(); } }
    ASSERT(cv_gov_tier == CV_GOV_OFF && cv_gov_bound == 2u && gs_meas == 1u && (gs_seen & 6u) == 6u);
    ASSERT(run_one(16683u, 1800u, 2000u, 0.f) == 0u);   /* OFF builds nothing */
    { int k = 0; while (cv_gov_tier == CV_GOV_OFF) { ASSERT(++k <= 70 * 17); run_one(16683u, 1800u, 2000u, 0.f); } }
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_probing == 1u && seen("probe tier 3 -> 2"));
    ASSERT(run_one(16683u, 1800u, 2000u, 0.f) > 0u);

    /* 5. gpu_busy_skips saturation: 4 consecutive busy skips step down immediately (the GPU still holds our frame) */
    canvas_forget_pool();
    arm_std_mv();
    fill_plausible_depth();
    ASSERT(canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33367u, 1, 1, 15, tail) > 0u);
    for (int k = 1; k <= 4; k++) {
        sim_now += 33367u;
        ASSERT(canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, (seq + k) % 4u, seq + k, 33367u, 1, 1, 15, tail) == 0u);
    }
    ASSERT(cv_gov_tier == CV_GOV_LITE);
    *cv_label = seq;
    seq += 5u;

    /* 5b. betafix2: strict alternation, every second game frame a busy skip (our frame still on the GPU: each canvas
       frame cold, the 2.36 tier re-entered every time, CUSA20499 / CUSA10249 logs 2026-11-27): one tier cheaper within
       8 pairs (before: never, every built frame reset the busy count) */
    canvas_forget_pool();
    arm_std_mv();
    for (int i = 0; i < 30; i++) run_one(33367u, 5000u, 1000u, 0.f);
    {
        uint32_t t0 = cv_gov_tier, built = 0u, skips = 0u;
        for (int k = 0; k < 40 && cv_gov_tier == t0; k++) {
            sim_now += 33367u;
            fill_plausible_depth();
            uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33367u, 1, 1, 15, tail);
            if (!n) { seq++; continue; }
            built++;
            uint32_t bseq = seq++;
            sim_now += 33367u;   /* the next game frame: ours is still on the GPU */
            ASSERT(canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33367u, 1, 1, 15, tail) == 0u);
            skips++;
            seq++;
            volatile uint64_t *ts = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
            for (unsigned q = 0; q <= cv_pend_count; q++) ts[q] = sim_now - 30000u + 5000u * q / (cv_pend_count ? cv_pend_count : 1u);
            ts[cv_pend_wait] = sim_now - 27500u; ts[CV_COUNT + 1u] = ts[cv_pend_wait] + 1000u; ts[cv_pend_count] = sim_now - 24000u;
            *cv_label = bseq;
            canvas_harvest();
        }
        ASSERT(cv_gov_tier != t0 && skips <= 8u);
        printf("5b alternating busy skips: tier %u -> %u after %u built / %u skipped frames\n", t0, cv_gov_tier, built, skips);
    }

    /* 6. beta12 D2: vsync 33.3 / 33.3 / 50 ms (27 fps) with FG, 33.4 without: the median stays 33.3 ms, the mean sees
       it -> measured -> our cost -> LITE. One 50 ms and one 100 ms hitch every 2 s (1.39 ms of mean, but noise): no step */
    canvas_forget_pool();
    arm_std_mv();
    {
        int i = 0;
        while (cv_gov_tier != CV_GOV_LITE) {
            ASSERT(++i <= GOV_LONG_F + GOV_OFF_F + GOV_SET_F + GOV_LONG_F);
            run_one(cv_gov_tier == CV_GOV_OFF ? 33367u : i % 3 == 2 ? 50050u : 33367u, 5600u, 10u, 0.f);
        }
    }
    canvas_forget_pool();
    arm_std_mv();
    for (int i = 0; i < 1200; i++) run_one(i % 60 == 20 ? 50050u : i % 60 == 40 ? 99000u : 33367u, 5600u, 10u, 0.f);
    ASSERT(cv_gov_tier == CV_GOV_FULL);

    /* 7. beta12 D1: a copy frame and the return to the vectors after it do not change the tier */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(42000u, 33367u, 33367u, 33367u);
    { int k = 0; while (cv_gov_tier != CV_GOV_LITE) { ASSERT(++k <= 3 * GOV_LONG_F); run_cost(); } }
    ASSERT(cv_gov_trial == 2u);
    run_one(33367u, 2000u, 10u, 1.f);
    for (int i = 0; i < 6; i++) run_one(33367u, 2000u, 10u, 0.f);
    ASSERT(cv_gov_tier == CV_GOV_LITE && cv_pend_order == cv_mv_order);

    /* 8. late on the cheapest tier (where gpu_busy left it), late without FG too: the game's own load, no step down;
       the tier above goes on probe at once (it costs nothing more while the game is late by itself, review S2), is kept,
       and 15 s later FULL - with no second window without FG. 8b: on time on CHEAP -> 15 s -> probe up, kept -> FULL */
    canvas_forget_pool();
    arm_std_mv();
    (void)cv_gov_down(CV_GOV_CHEAP, sim_now);
    log_clear();
    gov_cost(42000u, 42000u, 42000u, 41800u);
    gs_clear();
    { int k = 0; while (!cv_gov_bound) { ASSERT(++k <= 3 * GOV_LONG_F + GOV_SET_F); run_cost(); } }
    /* RELREVIEW2 S2: the probe waits the normal pause (15 s) after the verdict (was: at once) */
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_bound == 1u && gs_meas == 1u &&
           seen("the game's own load (probe one tier up after the pause)"));
    { int k = 0; while (!cv_gov_probing) { ASSERT(++k <= 20 * 30); run_cost(); } }
    ASSERT(cv_gov_tier == CV_GOV_LITE);
    { int k = 0; while (cv_gov_probing) { ASSERT(++k <= GOV_LONG_F); run_cost(); } }
    ASSERT(cv_gov_tier == CV_GOV_LITE && seen("kept"));
    { int k = 0; while (cv_gov_tier != CV_GOV_FULL) { ASSERT(++k <= 30 * 30); run_cost(); } }
    ASSERT(gs_meas == 1u);
    canvas_forget_pool();
    arm_std_mv();
    (void)cv_gov_down(CV_GOV_CHEAP, sim_now);
    log_clear();
    gov_cost(33367u, 33367u, 33367u, 33367u);
    { int k = 0; while (cv_gov_tier != CV_GOV_LITE) { ASSERT(++k <= 30 * 30); run_cost(); } }
    { int k = 0; while (cv_gov_probing) { ASSERT(++k <= GOV_LONG_F); run_cost(); } }
    ASSERT(cv_gov_tier == CV_GOV_LITE && seen("kept"));
    { int k = 0; while (cv_gov_tier != CV_GOV_FULL) { ASSERT(++k <= 30 * 30); run_cost(); } }

    /* 9. Console 2026-11-20 / beta13: the game itself late (42 ms with FG, 41.8 without) on FULL: measured at once
       (the first measurement waits for no pause), FULL kept, LITE / CHEAP never; while it stays late the measurement
       repeats after 60, then 120 s */
    canvas_forget_pool();
    arm_std_mv();
    ASSERT(!cv_gov_meas_t && !cv_gov_meas);
    gov_cost(42000u, 42000u, 42000u, 41800u);
    gs_clear();
    while (!cv_gov_meas) { ASSERT(gs_frames <= GOV_LONG_F && cv_gov_tier == CV_GOV_FULL); run_cost(); }
    run_cost_for(300000000ull);
    ASSERT(cv_gov_tier == CV_GOV_FULL && !(gs_seen & 6u) && gs_meas <= 3u && gs_meas_gap >= 60000000ull);
    printf("gov 9: the game late by itself on FULL: FULL kept; %llu windows without FG in 300 s (%llu frames, shortest "
           "gap %.0f s), LITE/CHEAP never\n", gs_meas, gs_off, (double)gs_meas_gap / 1e6);
    /* 9b. the game's own lateness in bursts (8 of 24 frames 50 ms) with and without FG: measured, the game's own */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(33367u, 33367u, 33367u, 33367u);
    gc_hitch[0] = gc_hitch[1] = gc_hitch[2] = gc_hitch[3] = 8u;
    gs_clear();
    run_cost_for(120000000ull);
    ASSERT(cv_gov_tier == CV_GOV_FULL && gs_meas >= 1u && gs_meas <= 2u && !(gs_seen & 6u));

    /* GOVTRIAL (console 2026-12-01 CUSA00207 owner_1201_00207b probe.log L1391..1878):
       L1391: 28.2 fps (35461 us) for 96 f -> L1402: OFF 48 f at 30.2 fps (33113 us) -> L1403..1498: fresh tier 0 at
       26.2 fps (38168 us) -> step to CHEAP -> L1498..1513: trial of tier 2 at 27.8 fps (35971 us, harm 2835 vs 2307:
       no faster than tier 0) -> L1513..1833: ~563 f recovery at 29.9 fps (33445 us) -> L1833..1878: 96 f at 29.5 fps
       (33898 us).
       (a) 1-step-to-CHEAP ladder (tier 1 -> 2, matching route 0's 2.36 ladder 0 -> 2): CHEAP is left right after the
           48-frame trial (total frames on tier 2 <= one trial window, never stuck for 20 s).
       (b) 3-tier ladder (0 -> 1 -> 2, like owner_1201_00207 L1706..1850) + anti-loop: reverts 2 -> 0 right after the
           trial, then stays late at 27.8 fps for 50 s with 0 re-trials (meas_backoff pause >= 60 s).
       (c) Counter-case 1 (fits, like owner_1201_00207 L844..1016): trial of tier 2 at 29.8 fps (33557 us, harm < felt)
           stays on tier 2.
       (d) Counter-case 2 (helped, still ours): FULL 45 / LITE 42 / CHEAP 39 / OFF 36 ms -> CHEAP is 3 ms faster than
           LITE, still 3 ms over OFF -> stays on tier 2 ("staying on the cheapest tier"). */
    {
        int gt_ok = 1;
        /* (a) 00207b L1391..1878 replay on 1-step-to-CHEAP ladder (1 -> 2) */
        canvas_forget_pool();
        arm_std_mv();   /* the vector route: after NOCHEAP only it has the 1 -> 2 step */
        (void)cv_gov_down(CV_GOV_LITE, sim_now);
        log_clear();
        uint32_t f_tier[4] = { 0u, 0u, 0u, 0u };
        uint32_t tier_after_trial = 99u;
        int saw_cheap = 0;
        /* L1391: 28.2 fps until OFF measurement starts */
        for (int k = 0; k < 200 && !cv_gov_meas; k++) {
            uint32_t t = cv_gov_tier; f_tier[t]++;
            run_one(35461u, 4403u, 10u, 0.f);
        }
        ASSERT(cv_gov_meas == 1u);
        /* L1402: 48 frames without FG at 30.2 fps */
        for (int k = 0; k < 100 && cv_gov_meas; k++) {
            uint32_t t = cv_gov_tier; f_tier[t]++;
            run_one(33113u, 0u, 10u, 0.f);
        }
        ASSERT(!cv_gov_meas && cv_gov_trial == 3u && cv_gov_tier == CV_GOV_LITE);
        /* L1403..1498: settle (2 s) + 48 fresh frames at 26.2 fps -> steps to CHEAP */
        for (int k = 0; k < 300 && cv_gov_tier != CV_GOV_CHEAP; k++) {
            uint32_t t = cv_gov_tier; f_tier[t]++;
            run_one(38168u, 4403u, 10u, 0.f);
        }
        ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_trial == 2u);
        saw_cheap = 1;
        /* L1498..1513: 48-frame trial on CHEAP at 27.8 fps */
        for (int k = 0; k < 200 && cv_gov_trial == 2u; k++) {
            uint32_t t = cv_gov_tier; f_tier[t]++;
            run_one(35971u, 3215u, 10u, 0.f);
        }
        tier_after_trial = cv_gov_tier;
        /* L1513..1833: 563 frames recovery at 29.9 fps, then L1833..1878: 96 frames at 29.5 fps */
        for (int k = 0; k < 563; k++) {
            uint32_t t = cv_gov_tier; f_tier[t]++;
            run_one(33445u, t == CV_GOV_CHEAP ? 2567u : 3425u, 10u, 0.f);
        }
        for (int k = 0; k < 96; k++) {
            uint32_t t = cv_gov_tier; f_tier[t]++;
            run_one(33898u, 3071u, 10u, 0.f);
        }
        printf("govtrial a (00207b L1391-1878): frames by tier [t0=%u t1=%u t2=%u off=%u], after-trial tier=%u, end tier=%u\n",
               f_tier[0], f_tier[1], f_tier[2], f_tier[3], tier_after_trial, cv_gov_tier);
        if (!(saw_cheap && tier_after_trial == CV_GOV_LITE && f_tier[CV_GOV_CHEAP] <= GOV_LONG_F &&
              f_tier[CV_GOV_CHEAP] == GOV_OFF_F && cv_gov_tier <= CV_GOV_LITE))
            gt_ok = 0;

        /* (b) 3-tier ladder (0 -> 1 -> 2) with 00207b numbers + 50 s continued lateness (no re-trial loop) */
        canvas_forget_pool();
        arm_std_mv();   /* the vector route: after NOCHEAP only it has the 1 -> 2 step */
        log_clear();
        uint32_t f3[4] = { 0u, 0u, 0u, 0u };
        for (int k = 0; k < 200 && !cv_gov_meas; k++) { f3[cv_gov_tier]++; run_one(35461u, 4403u, 10u, 0.f); }
        for (int k = 0; k < 100 && cv_gov_meas; k++) { f3[cv_gov_tier]++; run_one(33113u, 0u, 10u, 0.f); }
        for (int k = 0; k < 300 && cv_gov_trial == 3u; k++) { f3[cv_gov_tier]++; run_one(38168u, 4403u, 10u, 0.f); }
        for (int k = 0; k < 300 && cv_gov_trial == 2u; k++) { f3[cv_gov_tier]++; run_one(35971u, 2800u, 10u, 0.f); }
        uint32_t tier_after_b = cv_gov_tier, cheap_after_b = f3[CV_GOV_CHEAP];
        uint64_t t_hold = sim_now;
        while (sim_now - t_hold < 50000000ull) { f3[cv_gov_tier]++; run_one(35971u, 4403u, 10u, 0.f); }
        printf("govtrial b (3-tier + 50s hold): frames [t0=%u t1=%u t2=%u off=%u], after-trial=%u, cheap_trial=%u, end=%u\n",
               f3[0], f3[1], f3[2], f3[3], tier_after_b, cheap_after_b, cv_gov_tier);
        if (!(tier_after_b == CV_GOV_FULL && cheap_after_b == GOV_OFF_F && f3[CV_GOV_CHEAP] == cheap_after_b &&
              cv_gov_tier == CV_GOV_FULL))
            gt_ok = 0;

        /* (c) Counter-case 1 (00207 L844..1016): trial of CHEAP fits at 29.8 fps -> stays on tier 2 */
        canvas_forget_pool();
        arm_std_mv();   /* the vector route: after NOCHEAP only it has the 1 -> 2 step */
        (void)cv_gov_down(CV_GOV_LITE, sim_now);
        log_clear();
        for (int k = 0; k < 200 && !cv_gov_meas; k++) run_one(35461u, 4403u, 10u, 0.f);
        for (int k = 0; k < 100 && cv_gov_meas; k++) run_one(33113u, 0u, 10u, 0.f);
        for (int k = 0; k < 300 && cv_gov_tier != CV_GOV_CHEAP; k++) run_one(38168u, 4403u, 10u, 0.f);
        for (int k = 0; k < 200 && cv_gov_trial == 2u; k++) run_one(33557u, 2837u, 10u, 0.f);
        printf("govtrial c (counter-case fits 29.8 fps): tier=%u bound=%u\n", cv_gov_tier, cv_gov_bound);
        if (!(cv_gov_tier == CV_GOV_CHEAP && cv_gov_bound == 0u && seen("fits, tier 2"))) gt_ok = 0;

        /* (d) Counter-case 2 (helped vs origin, still ours vs OFF): 45 / 42 / 39 / 36 ms -> stays on tier 2 */
        canvas_forget_pool();
        arm_std_mv();
        log_clear();
        gov_cost(45000u, 42000u, 39000u, 36000u);
        gs_clear();
        { int k = 0; while (cv_gov_bound != 2u && k < 5 * GOV_LONG_F + GOV_SET_F) { k++; run_cost(); } }
        printf("govtrial d (counter-case 45/42/39/36 ms): tier=%u bound=%u meas=%llu\n", cv_gov_tier, cv_gov_bound, gs_meas);
        if (!(cv_gov_tier == CV_GOV_CHEAP && cv_gov_bound == 2u && gs_meas == 1u && seen("staying on the cheapest tier")))
            gt_ok = 0;

        ASSERT(gt_ok);
    }

    /* 10. review 4: the game late on its own (36 ms) and generation adds 9 ms (45 ms) on every tier: our cost by the
       mean. #83: the cheapest tier costs as much (9 ms > 4 x felt), so every tier costs: FG off for the session, one
       window without FG and no re-trial afterwards (was GOVTRIAL: back to tier 0, measured and tried again) */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(45000u, 45000u, 45000u, 36000u);
    gs_clear();
    { int k = 0; while (!seen("FG off for the session")) { ASSERT(++k <= 6 * GOV_LONG_F + GOV_SET_F); run_cost(); } }
    ASSERT(cv_gov_tier == CV_GOV_OFF && cv_gov_off_all && gs_meas == 2u && !seen("no faster than tier"));
    {
        uint64_t ch = gs_changes;
        log_clear();
        run_cost_for(600000000ull);
        ASSERT(cv_gov_tier == CV_GOV_OFF && gs_meas == 2u && gs_changes == ch && !seen("budget governor"));
    }

    /* 10b. #83 (CUSA16596 beta19 probe.log:1668-1769, route 0, 30 fps): 20 fps with FG on tier 0 and on tier 1,
       29.7 fps without: tier 1 is no faster than tier 0 and both cost 16 ms. Was: back on tier 0 as "the game's own
       load", then a window without FG and the same trial again every few minutes (18 C236 tier changes). Now: OFF for
       the session after the first trial; cv_gov_reset (canvas set up again) clears it */
    canvas_forget_pool();
    arm_ownflow();
    ASSERT(cv_gov_no_vec() && cv_gov_cheaper(CV_GOV_LITE) == CV_GOV_LITE);
    gov_cost(50000u, 50000u, 50000u, 33670u);
    gs_clear();
    log_clear();
    { int k = 0; while (!seen("FG off for the session")) { ASSERT(++k <= 6 * GOV_LONG_F + GOV_SET_F); run_cost(); } }
    ASSERT(cv_gov_tier == CV_GOV_OFF && cv_gov_off_all && gs_meas == 2u && gs_changes <= 5u);
    ASSERT(seen("trial of tier 1") && seen("of its own to confirm") && !seen("no faster than tier 0, back"));
    {
        uint64_t ch = gs_changes, off0 = gs_off, fr0 = gs_frames;
        log_clear();
        run_cost_for(900000000ull);
        printf("gov 83 (CUSA16596 route 0): changes=%llu meas=%llu off=%llu/%llu\n", gs_changes, gs_meas,
               gs_off - off0, gs_frames - fr0);
        ASSERT(cv_gov_tier == CV_GOV_OFF && gs_meas == 2u && gs_changes == ch && gs_off - off0 == gs_frames - fr0);
        ASSERT(!seen("probe tier") && !seen("one window without FG") && !seen("budget governor"));
    }
    cv_gov_reset();
    ASSERT(!cv_gov_off_all && cv_gov_tier == CV_GOV_FULL);

    /* 10c. review of #83 (finding 2): the verdict needs a window without FG of its own. The scene gets slower by
       itself between the measurement and the trial (29.7 -> 20 fps without FG): the confirming window sees it, back
       on tier 0 as before #83, FG stays on */
    canvas_forget_pool();
    arm_ownflow();
    gov_cost(50000u, 50000u, 50000u, 33670u);
    gs_clear();
    log_clear();
    { int k = 0; while (!cv_gov_dear) { ASSERT(++k <= 6 * GOV_LONG_F + GOV_SET_F); run_cost(); } }
    gov_cost(50000u, 50000u, 50000u, 50000u);
    { int k = 0; while (cv_gov_dear) { ASSERT(++k <= GOV_OFF_F + 24u); run_cost(); } }
    ASSERT(!cv_gov_off_all && cv_gov_tier == CV_GOV_FULL && cv_gov_bound == 1u);
    ASSERT(seen("not confirmed") && !seen("FG off for the session"));

    /* 10d. review of #83 (finding 2): a change of the game's own rate after the verdict ends it (the rate-change reset
       runs while FG is off for the session) */
    gov_cost(50000u, 50000u, 50000u, 33670u);
    cv_gov_reset();
    { int k = 0; while (!cv_gov_off_all) { ASSERT(++k <= 8 * GOV_LONG_F + 2u * GOV_SET_F); run_cost(); } }
    log_clear();
    gov_cost(16683u, 16683u, 16683u, 16683u);
    for (int i = 0; i < 2 * (int)CV_GOV_WIN; i++) run_cost();
    ASSERT(!cv_gov_off_all && cv_gov_is60 == 1u && seen("rate changed: FG is no longer off"));
    cv_gov_reset();

    /* 10e. review of #81 (finding 1): a gvcache target waits for trust in the shadow, so its frames are route 0
       and tier 1 is the cheapest. Every tier costs as in 10b, but FG never goes off for the session: with FG off no
       shadow check would run and the target could never be trusted (route 1). As before #83: back on tier 0 */
    canvas_forget_pool();
    arm_std_mv();
    V.seeded = 1; __atomic_add_fetch(&V.gen, 2u, __ATOMIC_ACQ_REL);
    gs_mv_m = 0.f;
    for (int i = 0; i < 4; i++) run_one(33367u, 5300u, 8000u, 0.f);
    ASSERT(V.ok && !gv_mvfg_trusted(V.gen) && cv_gov_vpend && cv_gov_route_id == 0u);
    cv_gov_reset();
    gov_cost(50000u, 50000u, 50000u, 33670u);
    gs_clear();
    log_clear();
    { int k = 0; while (!seen("no faster than tier 0, back")) { ASSERT(++k <= 6 * GOV_LONG_F + GOV_SET_F); run_cost(); } }
    ASSERT(V.ok && cv_gov_vpend && !cv_gov_off_all && !cv_gov_dear && cv_gov_tier == CV_GOV_FULL);
    ASSERT(!seen("of its own to confirm") && !seen("FG off for the session"));
    /* the motion source changes while off for the session: the verdict ends */
    cv_gov_off_all = 1u; cv_gov_tier = CV_GOV_OFF;
    cv_gov_route(cv_gov_route_id ^ 1u);
    ASSERT(!cv_gov_off_all);
    gs_mv_m = 0.5f;
    cv_gov_reset();

    /* 11. review: the game's own rate changes while the window without generation is collected (a 60 fps scene):
       the measurement is cancelled and the tier it started from works again */
    canvas_forget_pool();
    arm_std_mv();
    /* arm_std_mv's frames have 8 ms of slack (CPU-bound): the window must hold none of them first */
    { int k = 0; while (!cv_gov_meas) { ASSERT(++k <= 2 * GOV_LONG_F); run_one(36700u, 2100u, 10u, 0.f); } }
    for (int i = 0; i < 24; i++) run_one(16683u, 2100u, 10u, 0.f);
    ASSERT(!cv_gov_meas && cv_gov_tier == CV_GOV_FULL && cv_gov_is60 == 1u && cv_gov_bound == 0u);

    /* 12. review: one list of tiers for every step down. pc-lite has full and off only; a 30 fps title on the normal
       path is never switched off; a 60 fps game is */
    {
        int lite0 = g_cv_lite; uint32_t is60_0 = cv_gov_is60;
        g_cv_lite = 3; cv_gov_is60 = 0u;
        ASSERT(cv_gov_cheaper(CV_GOV_FULL) == CV_GOV_OFF && cv_gov_cheaper(CV_GOV_OFF) == CV_GOV_OFF);
        g_cv_lite = 0;
        ASSERT(cv_gov_cheaper(CV_GOV_FULL) == CV_GOV_LITE && cv_gov_cheaper(CV_GOV_LITE) == CV_GOV_CHEAP);
        ASSERT(cv_gov_cheaper(CV_GOV_CHEAP) == CV_GOV_CHEAP);
        cv_gov_is60 = 1u;
        ASSERT(cv_gov_cheaper(CV_GOV_CHEAP) == CV_GOV_OFF);
        g_cv_lite = lite0; cv_gov_is60 = is60_0;
    }

    /* 13. review (beta 15): a probe ends when the tier is stepped down from outside it (gpu_busy) or when the motion
       source of the frames changes (back on the tier below); a trial down on a source change stays on the cheaper tier */
    {
        cv_gov_tier = CV_GOV_LITE; cv_gov_probing = 1u; cv_gov_trial_from = CV_GOV_CHEAP;
        (void)cv_gov_down(CV_GOV_CHEAP, sim_now);
        ASSERT(!cv_gov_probing && cv_gov_tier == CV_GOV_CHEAP);
        cv_gov_tier = CV_GOV_LITE; cv_gov_probing = 1u; cv_gov_trial_from = CV_GOV_CHEAP;
        cv_gov_route(cv_gov_route_id);
        ASSERT(cv_gov_probing == 1u && cv_gov_tier == CV_GOV_LITE);
        cv_gov_route(cv_gov_route_id ^ 1u);
        /* NOCHEAP (owner decision 2026-12-01): route 0 cannot hold tier 2 (CHEAP); falls back to tier 1 (LITE) */
        ASSERT(!cv_gov_probing && cv_gov_tier == CV_GOV_LITE);
        cv_gov_route(cv_gov_route_id ^ 1u);
        cv_gov_tier = CV_GOV_LITE; cv_gov_trial = 2u; cv_gov_trial_from = CV_GOV_FULL;
        cv_gov_route(cv_gov_route_id ^ 1u);
        ASSERT(!cv_gov_trial && cv_gov_tier == CV_GOV_LITE);
        cv_gov_route(cv_gov_route_id ^ 1u);
    }

    /* 14. generation costs the game its period: 42 ms on FULL, 38 on LITE, 33.4 on CHEAP and without: one window
       without FG, LITE then CHEAP each judged against it, CHEAP kept; 14b. only FULL too dear: LITE kept, never CHEAP */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(42000u, 38000u, 33367u, 33367u);
    gs_clear();
    while (cv_gov_tier != CV_GOV_CHEAP) { ASSERT(gs_frames < GOV_LONG_F + GOV_OFF_F + GOV_SET_F + 3u * GOV_OFF_F); run_cost(); }
    printf("gov 14: our cost on FULL and LITE: first reaction at frame %llu, LITE %llu and CHEAP %llu frames after it "
           "(%llu frames without FG)\n", gs_trig, gs_lite_at - gs_trig, gs_cheap_at - gs_trig, gs_off);
    ASSERT(!gs_lite_unmeasured && gs_meas == 1u && gs_off == GOV_OFF_F);
    for (int i = 0; i < 300; i++) run_cost();
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && gs_meas == 1u && gs_changes == 4u);   /* FULL OFF FULL LITE CHEAP */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(42000u, 33367u, 33367u, 33367u);
    gs_clear();
    for (int i = 0; i < 600; i++) run_cost();
    ASSERT(cv_gov_tier == CV_GOV_LITE && gs_meas == 1u && !(gs_seen & 4u) && !gs_lite_unmeasured);

    /* 15. No ping-pong: for 10 minutes the load changes hands every 20 s - our cost on FULL only (LITE fits), the
       game's own load (42 ms on every tier and 41.8 without), calm. CHEAP never runs; two windows without FG are >= 30 s
       apart; bounded measurements and tier changes */
    canvas_forget_pool();
    arm_std_mv();
    gs_clear();
    for (int c = 0; c < 10; c++) {
        gov_cost(42000u, 33367u, 33367u, 33367u); run_cost_for(20000000ull);
        gov_cost(42000u, 42000u, 42000u, 41800u); run_cost_for(20000000ull);
        gov_cost(33367u, 33367u, 33367u, 33367u); run_cost_for(20000000ull);
    }
    printf("gov 15: 10 min, load changing hands every 20 s: %llu windows without FG (shortest gap %.1f s), %llu frames "
           "without FG, %llu tier changes\n", gs_meas, (double)gs_meas_gap / 1e6, gs_off, gs_changes);
    /* S2: FULL comes back while the game is late by itself, so every return of our cost is measured again: at most
       one window without FG per change of the load (30 changes; the old bound of 21) */
    ASSERT(!(gs_seen & 4u) && gs_meas_gap >= 30000000ull && gs_meas <= 21u && gs_changes <= 80u);

    /* 15b. review 5 / RR S2 (restored with the new rule's numbers): our cost moved FULL -> CHEAP (42 ms on FULL, 40 on
       LITE, on time on CHEAP and without FG); then the game is late on its own for 10 minutes (42 ms on every tier,
       41.8 without FG). CHEAP must not stay: the "game's own load" verdict probes the tiers above, they cost the player
       nothing more, back on FULL within the first two minutes; windows without FG stay rare */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(42000u, 40000u, 33367u, 33367u);
    gs_clear();
    { int k = 0; while (cv_gov_tier != CV_GOV_CHEAP) { ASSERT(++k <= 2000); run_cost(); } }
    run_cost_for(30000000ull);
    ASSERT(cv_gov_tier == CV_GOV_CHEAP);
    log_clear();
    gov_cost(42000u, 42000u, 42000u, 41800u);
    gs_clear();
    {
        uint64_t t1 = sim_now, full_at = 0ull;
        while (sim_now - t1 < 600000000ull) { run_cost(); if (!full_at && cv_gov_tier == CV_GOV_FULL) full_at = sim_now - t1; }
        printf("gov 15b: our cost -> CHEAP, then the game late by itself 600 s: FULL after %.1f s, tier %u at the end, %llu "
               "windows without FG\n", (double)full_at / 1e6, cv_gov_tier, gs_meas);
        ASSERT(full_at && full_at <= 120000000ull && cv_gov_tier == CV_GOV_FULL && gs_meas <= 6u);
        ASSERT(seen("the game's own load (probe one tier up after the pause)") && seen("probe tier 1 -> 0"));
    }
    /* 15c. RR2: the block counter must not freeze the long window in a long session (it saturated at 0xffff, ~14.5 h
       at 30 fps, and the ring then kept 3 stale blocks): 35.5 ms frames (2.1 ms over, felt only with all 4 blocks) are
       measured after the counter went past 0xffff */
    canvas_forget_pool();
    arm_std_mv();
    gov_cost(33367u, 33367u, 33367u, 33367u);
    for (int i = 0; i < 200; i++) run_cost();
    cv_gov_nblk += 0x10000u;   /* the same ring position, 14.5 h later */
    gov_cost(35500u, 35500u, 35500u, 33367u);
    gs_clear();
    for (int i = 0; i < 24; i++) run_cost();
    ASSERT(cv_gov_nblk > 0xffffu && !gs_meas);
    { int k = 0; while (!gs_meas) { ASSERT(++k <= 3 * GOV_LONG_F); run_cost(); } }

    /* 15d. PACEFIX (console 2026-11-27 CUSA08519, auto-20261127-171439 probe.log:1995-2080): the with-FG window before
       is 37.3 ms with the game waiting by itself (pacer hold 0), the window without FG 32.8 ms; FG comes back, the
       first ~2 s are a re-lock (45 ms), then the pacer holds the game 24 ms per frame and the period is 37.4 ms. The
       stretch is a pacing cost: logged, no step (was: "our cost", tier 0 -> 1 -> 2, 29.0 fps on every tier).
       15e. the same with a real GPU cost (the pacer holds nothing): the step comes as before.
       15f. the 2 s after FG comes back are not judged: a 45 ms re-lock there, then on time -> no step */
    /* 15h (e) GOVBUSY2: hold >= half the period, harm of the 29.0 fps size (34.5 ms with FG, 32.8 without: 1.7 ms)
       -> pacing cost, no step; 15i (f) the same hold, 4 x that harm (39.5 ms: 6.7 ms > 4 x felt = 5.56 ms) -> our cost,
       one tier down as before PACEFIX (RELREVIEW3 item 1) */
    for (int c = 0; c < 5; c++) {
        canvas_forget_pool();
        arm_std_mv();
        log_clear();
        static const uint32_t holds[5] = { 24000u, 0u, 0u, 24000u, 24000u };
        static const uint32_t afters[5] = { 37400u, 37400u, 33367u, 34480u, 39500u };
        uint32_t hold_after = holds[c], dt_after = afters[c], dt_before = c == 4 ? afters[c] : 37300u;   /* harm = min(before, fresh) - without */
        __atomic_store_n(&cv_gov_hold_now, 0u, __ATOMIC_RELAXED);
        { int k = 0; while (!cv_gov_meas) { ASSERT(++k <= 2 * GOV_LONG_F); run_one(dt_before, 6000u, 10u, 0.f); } }
        { int k = 0; while (cv_gov_meas) { ASSERT(++k <= GOV_OFF_F); run_one(32800u, 0u, 10u, 0.f); } }
        ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_trial == 3u);
        uint64_t t_back = sim_now;
        while (sim_now - t_back < 1900000ull) {
            __atomic_store_n(&cv_gov_hold_now, 0u, __ATOMIC_RELAXED);
            run_one(45000u, 6000u, 10u, 0.f);
        }
        { int k = 0; while (cv_gov_trial == 3u) {
            ASSERT(++k <= 2 * GOV_LONG_F);
            __atomic_store_n(&cv_gov_hold_now, hold_after, __ATOMIC_RELAXED);
            run_one(dt_after, 6000u, 10u, 0.f);
        } }
        __atomic_store_n(&cv_gov_hold_now, 0u, __ATOMIC_RELAXED);
        printf("gov 15%c: tier %u bound %u%s\n", 'd' + c, cv_gov_tier, cv_gov_bound,
               seen("pacing cost") ? " (pacing cost logged)" : "");
        if (c == 0) ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_bound == 1u && seen("pacing cost, not GPU"));
        if (c == 1) ASSERT(cv_gov_tier == CV_GOV_LITE && cv_gov_trial == 2u && !seen("pacing cost"));
        if (c == 2) ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_bound == 1u && seen("the game's own load (no step)"));
        if (c == 3) ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_bound == 1u && seen("pacing cost, not GPU"));
        if (c == 4) ASSERT(cv_gov_tier == CV_GOV_LITE && cv_gov_trial == 2u && !seen("pacing cost") &&
                           seen("our cost (one tier down"));
    }

    /* 15g. RELREVIEW2 S2 (relreview2/test_rr2_gov.py): a game late by itself at 40 ms with a borderline FG cost (FULL
       +1.5 ms, LITE +0.9, CHEAP +0.3; case 1: FULL +1.5, LITE free). The probe up right after a "game's own load"
       verdict made LITE -> FULL -> LITE every ~43 s (42 tier changes, 14 windows without FG in 600 s; 0ba25cf: 11 and
       5). Now the probe waits its pause and a kept probe that is measured as our cost later counts as failed:
       bounded as on 0ba25cf */
    {
        static const uint32_t cs[2][4] = { {41500u, 40900u, 40300u, 40000u}, {41500u, 40000u, 40000u, 40000u} };
        for (int c = 0; c < 2; c++) {
            canvas_forget_pool();
            arm_std_mv();
            gov_cost(cs[c][0], cs[c][1], cs[c][2], cs[c][3]);
            gs_clear();
            run_cost_for(600000000ull);
            printf("gov 15g case %d: 600 s: %llu tier changes, %llu windows without FG, final tier %u\n", c,
                   gs_changes, gs_meas, cv_gov_tier);
            ASSERT(gs_changes <= 12u && gs_meas <= 5u);
        }
    }

    /* GOVBUSY5 (RELREVIEW4 finding 1): (k) the CUSA00411 burst (console 2026-11-29 auto-20261129-163327 :1847-1856,
       earlier runs: 2 canvas windows with 33-59 skips of 90 built, then 0) on a healthy title: at most one step, never
       OFF. (l) the CUSA10249 steady alternation (45 skips per 90 built in every window): OFF, the probe fails at once,
       the 2nd OFF of the chain (the classic memo) - with times. (m) two such episodes 5 minutes apart with good
       generation between them: two chains of 1, no memo */
    {
        canvas_forget_pool();
        arm_std_mv();
        uint32_t off0 = cv_gov_busy_off_n, t0 = cv_gov_tier;
        for (int k = 0; k < 300; k++) gb_frame(0, 33367u);
        gb_changes = 0u;
        for (int k = 0; k < 2 * 135; k++) gb_frame(k & 1, 33367u);     /* 2 windows: 90 built + 45 skipped each */
        for (int k = 0; k < 900; k++) gb_frame(0, 33367u);
        printf("govbusy5 k: CUSA00411 burst: %llu tier changes, tier %u -> %u, busy OFFs %u\n", gb_changes, t0,
               cv_gov_tier, cv_gov_busy_off_n - off0);
        ASSERT(gb_changes <= 2u && cv_gov_busy_off_n == off0 && cv_gov_tier != CV_GOV_OFF);
        canvas_forget_pool();
        arm_std_mv();
        off0 = cv_gov_busy_off_n;
        uint64_t ts = sim_now, t_off1 = 0u, t_off2 = 0u;
        for (int k = 0; k < 20000 && cv_gov_busy_off_n - off0 < 2u; k++) {
            gb_frame(cv_gov_tier != CV_GOV_OFF && (k & 1), 33367u);
            if (!t_off1 && cv_gov_busy_off_n - off0 == 1u) t_off1 = sim_now - ts;
            if (!t_off2 && cv_gov_busy_off_n - off0 == 2u) t_off2 = sim_now - ts;
        }
        printf("govbusy5 l: CUSA10249 alternation: OFF 1 after %.1f s, OFF 2 (the memo count) after %.1f s\n",
               t_off1 / 1e6, t_off2 / 1e6);
        ASSERT(t_off1 && t_off1 <= 30000000ull && t_off2 && t_off2 <= 50000000ull);   /* vector route: 3 tiers */
        canvas_forget_pool();
        arm_std_mv();
        off0 = cv_gov_busy_off_n;
        uint32_t chain_max = 0u;
        for (int ep = 0; ep < 2; ep++) {
            uint32_t before = cv_gov_busy_off_n;
            for (int k = 0; k < 20000 && cv_gov_busy_off_n == before; k++) gb_frame(k & 1, 33367u);   /* to OFF */
            uint64_t t1 = sim_now;   /* then 5 minutes on time: the probe up holds */
            while (sim_now - t1 < 300000000ull) gb_frame(0, 33367u);
            if (cv_gov_busy_off_n - off0 > chain_max) chain_max = cv_gov_busy_off_n - off0;
            if (cv_gov_busy_off_n > chain_max + off0) chain_max = cv_gov_busy_off_n - off0;
            printf("govbusy5 m: episode %d: chain count %u, tier %u\n", ep, cv_gov_busy_off_n, cv_gov_tier);
        }
        ASSERT(cv_gov_busy_off_n <= 1u && cv_gov_tier != CV_GOV_OFF);
    }

    /* GOVDEPTH (stability 2026-12-10, console CUSA04865: the game keeps 2 frames in flight, gpu_busy_skips 89 of 90 with
       the canvas at 0.861 ms of 33.3 ms). With the gov_depth flag the alternation of (l) on a cheap canvas never steps
       down (no busy OFF: no classic memo / .nopool); a canvas over 25 % of the period steps down to OFF as before */
    {
        canvas_forget_pool();
        arm_std_mv();
        uint32_t off0 = cv_gov_busy_off_n;
        __atomic_store_n(&cv_gov_depth_on, 1, __ATOMIC_RELEASE);
        uint64_t ts = sim_now;
        for (int k = 0; k < 180 * 30; k++) { cv_lp_canvas_us = 861u; gb_frame(k & 1, 33367u); }
        printf("govdepth: cheap canvas, 180 s alternation: busy OFFs %u, tier %u, %.1f s\n", cv_gov_busy_off_n - off0,
               cv_gov_tier, (sim_now - ts) / 1e6);
        ASSERT(cv_gov_busy_off_n == off0 && cv_gov_tier != CV_GOV_OFF && seen("gov_depth: busy step-down suppressed"));
        ts = sim_now;
        for (int k = 0; k < 20000 && cv_gov_busy_off_n == off0; k++) { cv_lp_canvas_us = 12000u; gb_frame(k & 1, 33367u); }
        printf("govdepth: canvas 12 ms of 33.4 ms: OFF after %.1f s\n", (sim_now - ts) / 1e6);
        ASSERT(cv_gov_busy_off_n == off0 + 1u && sim_now - ts <= 30000000ull);
        /* cv_lp_canvas_us 0 = unknown (cleared on a tier change / forget_pool): without a last known cost the skip
           counts, as without the flag (GOVDEPTH2: with one, see below) */
        cv_lp_canvas_us = 0u; cv_gov_depth_last_us = 0u;
        ASSERT(cv_gov_depth_counts(33367u) == 1);
        cv_lp_canvas_us = 861u;
        ASSERT(cv_gov_depth_counts(33367u) == 0);
        canvas_forget_pool();
        ASSERT(cv_lp_canvas_us == 0u && cv_gov_depth_counts(33367u) == 1);
        __atomic_store_n(&cv_gov_depth_on, 0, __ATOMIC_RELEASE);
    }

    /* GOVDEPTH2 (console 2026-12-11 pro-final15 b1, CUSA04865 + gov_depth): the alternation makes every built frame a
       cold copy (reset 3), the GOVBUSY4 copy rule took tier 1 -> OFF and counted a busy OFF; the probe up cleared the
       cost, its unknown skips counted, OFF again = the 2nd busy OFF -> classic memo + .nopool.
       (p) unknown cost after a probe / tier change: the last known cost decides with the flag; without it, counted.
       (q) flag off: the cold-copy alternation still ends in busy OFFs (unchanged).
       (r) flag on: the copy rule switches FG off without a busy OFF ("copies OFF without memo"), and 4 minutes with
           probes up never reach the busy-off counter */
    {
        canvas_forget_pool();
        arm_std_mv();
        __atomic_store_n(&cv_gov_depth_on, 1, __ATOMIC_RELEASE);
        cv_lp_canvas_us = 0u; cv_gov_depth_last_us = 861u;
        ASSERT(cv_gov_depth_counts(33367u) == 0);   /* (p) the last known cost: not counted */
        cv_gov_depth_last_us = 12000u;
        ASSERT(cv_gov_depth_counts(33367u) == 1);   /* the last known cost is over a quarter: counted */
        __atomic_store_n(&cv_gov_depth_on, 0, __ATOMIC_RELEASE);
        cv_gov_depth_last_us = 861u;
        ASSERT(cv_gov_depth_counts(33367u) == 1);   /* flag off: every skip counts */
        canvas_forget_pool();
        ASSERT(cv_gov_depth_last_us == 0u);

        /* (q) flag off */
        arm_std_mv();
        gb_reset = 3.f;
        uint32_t off0 = cv_gov_busy_off_n;
        for (int k = 0; k < 240 * 30 && cv_gov_busy_off_n == off0; k++) gb_frame(cv_gov_tier != CV_GOV_OFF && (k & 1), 33367u);
        printf("govdepth2 q: flag off, cold-copy alternation: busy OFFs %u\n", cv_gov_busy_off_n - off0);
        ASSERT(cv_gov_busy_off_n > off0);

        /* (r) flag on */
        canvas_forget_pool();
        arm_std_mv();
        log_clear();
        __atomic_store_n(&cv_gov_depth_on, 1, __ATOMIC_RELEASE);
        off0 = cv_gov_busy_off_n;
        uint32_t offs = 0u, t_prev = cv_gov_tier;
        uint64_t ts = sim_now;
        while (sim_now - ts < 240000000ull) {
            gb_frame(cv_gov_tier != CV_GOV_OFF && (seq & 1u), 33367u);
            if (cv_gov_tier == CV_GOV_OFF && t_prev != CV_GOV_OFF) offs++;
            t_prev = cv_gov_tier;
        }
        printf("govdepth2 r: flag on, 240 s cold-copy alternation: FG offs %u, busy OFFs %u, last known cost %u us\n",
               offs, cv_gov_busy_off_n - off0, cv_gov_depth_last_us);
        ASSERT(offs >= 1u && seen("gov_depth: copies OFF without memo") && cv_gov_busy_off_n == off0);
        ASSERT(!seen("4 gpu_busy_skips: tier 1 -> 3") && !seen("4 gpu_busy_skips: tier 2 -> 3"));
        ASSERT(cv_gov_depth_off_n >= 1u);   /* the FG-off notice still comes (main.c), without the memo count */
        /* (s) the 20th copies window direct: no memo only when it had skips not counted and none counted; such an OFF
           clears cv_gov_gen_t like a busy OFF (a later failed probe must not start a new chain) */
        for (int c = 0; c < 3; c++) {
            canvas_forget_pool();
            arm_std_mv();
            cv_gov_tier = CV_GOV_LITE;
            uint32_t b0 = cv_gov_busy_off_n, d0 = cv_gov_depth_off_n;
            cv_gov_copies_run = CV_GOV_COPIES_RUN - 1u;
            cv_samples = CV_WINDOW; cv_copies = CV_WINDOW; cv_copies_static = cv_win_stall = 0u;
            cv_gov_depth_win = c == 2 ? 0u : 40u; cv_gov_depth_cwin = c == 1 ? 1u : 0u;
            cv_gov_gen_t = c == 0 ? 123ull : 0ull;   /* a busy OFF with gen_t set starts a new chain (resets the count) */
            cv_gov_copies_window();
            ASSERT(cv_gov_tier == CV_GOV_OFF && cv_gov_gen_t == 0ull);
            if (c == 0) ASSERT(cv_gov_depth_off_n == d0 + 1u && cv_gov_busy_off_n == b0);
            else ASSERT(cv_gov_depth_off_n == d0 && cv_gov_busy_off_n == b0 + 1u);
            cv_samples = cv_copies = 0u;
        }
        __atomic_store_n(&cv_gov_depth_on, 0, __ATOMIC_RELEASE);
        gb_reset = 0.f;
        canvas_forget_pool();
    }

    /* GOVBUSY7 (console 2026-11-30 CUSA00411 auto-20261130-022125 probe.log L1584..2037):
       PASSES windows between L1584 and L2037 have frames=90 and gpu_busy_skips={0, 0, 0, 0, 20, 1}:
         L1610: 90/0, L1655: 90/0, L1710: 90/0, L1772: 90/0, L1827: 90/20 (step 0->2 at L1807), L1997: 90/1 (OFF at L1845).
       (n) Replay of that exact per-window skip sequence on both the 3-tier ladder (FULL->LITE->CHEAP->OFF) and the
           2-step ladder to OFF (LITE->CHEAP->OFF, same 2-step shape as the 2.36 ladder FULL->CHEAP->OFF): at most one
           busy step down, never OFF.
       (o) CUSA10249 steady 45 skips per 90 built frames in every window (both 2-step and 3-tier ladders): still reaches
           OFF, probes up after 15 s, fails probe -> 2nd OFF (classic memo count). */
    {
        /* (o) CUSA10249 steady 45 skips per 90 built frames (45 alternating pairs + 45 clean per window when FG runs) */
        for (int ladder = 0; ladder < 2; ladder++) {
            canvas_forget_pool();
            arm_std_mv();
            while (cv_samples != 0u) gb_frame(0, 33367u);
            if (ladder == 1) (void)cv_gov_down(CV_GOV_LITE, sim_now);   /* 2-step ladder to OFF: LITE -> CHEAP -> OFF */
            uint32_t off0 = cv_gov_busy_off_n, probes = 0u, built_in_win = 0u;
            uint64_t ts = sim_now, t_off1 = 0ull, t_probe = 0ull, t_off2 = 0ull;
            for (int k = 0; k < 40000 && cv_gov_busy_off_n - off0 < 2u; k++) {
                uint32_t tp = cv_gov_tier;
                if (cv_gov_tier == CV_GOV_OFF) {
                    gb_frame(0, 33367u);
                } else {
                    gb_frame(0, 33367u);
                    if (built_in_win < 45u && cv_gov_tier != CV_GOV_OFF) gb_frame(1, 33367u);
                    built_in_win = (built_in_win + 1u) % 90u;
                }
                if (tp == CV_GOV_OFF && cv_gov_tier != CV_GOV_OFF) { probes++; if (!t_probe) t_probe = sim_now - ts; }
                if (!t_off1 && cv_gov_busy_off_n - off0 == 1u) t_off1 = sim_now - ts;
                if (!t_off2 && cv_gov_busy_off_n - off0 == 2u) t_off2 = sim_now - ts;
            }
            printf("govbusy7 o%d (%s, 45/90): OFF 1 %.1f s, probe %.1f s, OFF 2 (memo) %.1f s, probes %u\n", ladder,
                   ladder == 0 ? "3-tier" : "2-step-to-OFF", t_off1 / 1e6, t_probe / 1e6, t_off2 / 1e6, probes);
            ASSERT(t_off1 && probes >= 1u && t_off2 && cv_gov_busy_off_n - off0 == 2u);
        }
        static const unsigned c411_skips[6] = { 0u, 0u, 0u, 0u, 20u, 1u };   /* L1610, L1655, L1710, L1772, L1827, L1997 */
        int n_ok = 1;
        for (int ladder = 0; ladder < 2; ladder++) {
            canvas_forget_pool();
            arm_std_mv();
            while (cv_samples != 0u) gb_frame(0, 33367u);   /* align to PASSES window start */
            if (ladder == 1) (void)cv_gov_down(CV_GOV_LITE, sim_now);   /* 2-step ladder to OFF: LITE -> CHEAP -> OFF */
            uint32_t start_t = cv_gov_tier, off0 = cv_gov_busy_off_n, max_t = start_t, down_steps = 0u;
            for (unsigned w = 0u; w < 6u; w++) {
                unsigned m = c411_skips[w];
                if (m == 0u) {
                    for (unsigned b = 0u; b < 90u; b++) {
                        uint32_t tp = cv_gov_tier;
                        gb_frame(0, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                } else if (m == 20u) {
                    /* L1805..1827: 71 clean built frames, then 19 built frames interleaved with 20 busy skips (4
                       consecutive skips trigger step 1, then 8 guard pairs, 8 post-guard pairs, 2 clean = 90 built, 20 skips) */
                    for (unsigned b = 0u; b < 71u; b++) {
                        uint32_t tp = cv_gov_tier;
                        gb_frame(0, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                    gb_frame(0, 33367u);
                    for (unsigned s = 0u; s < 4u; s++) {
                        uint32_t tp = cv_gov_tier;
                        gb_frame(1, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                    for (unsigned b = 0u; b < 2u; b++) {
                        uint32_t tp = cv_gov_tier;
                        gb_frame(0, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                    for (unsigned p = 0u; p < 16u; p++) {
                        uint32_t tp = cv_gov_tier;
                        gb_frame(0, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                        tp = cv_gov_tier;
                        gb_frame(1, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                } else {
                    /* L1845/L1997: 1 busy skip right after L1827 PASSES, then 89 clean built frames */
                    uint32_t tp = cv_gov_tier;
                    gb_frame(0, 33367u);
                    if (cv_gov_tier > tp) down_steps++;
                    if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    for (unsigned s = 0u; s < m; s++) {
                        tp = cv_gov_tier;
                        gb_frame(1, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                    for (unsigned b = 1u; b < 90u; b++) {
                        tp = cv_gov_tier;
                        gb_frame(0, 33367u);
                        if (cv_gov_tier > tp) down_steps++;
                        if (cv_gov_tier > max_t) max_t = cv_gov_tier;
                    }
                }
            }
            for (unsigned b = 0u; b < 6u * 90u; b++) {   /* recovery: 18 s clean -> probes back up */
                uint32_t tp = cv_gov_tier;
                gb_frame(0, 33367u);
                if (cv_gov_tier > tp) down_steps++;
                if (cv_gov_tier > max_t) max_t = cv_gov_tier;
            }
            printf("govbusy7 n%d (%s): start %u -> max %u -> end %u, down_steps %u, busy OFFs %u\n", ladder,
                   ladder == 0 ? "3-tier" : "2-step-to-OFF", start_t, max_t, cv_gov_tier, down_steps,
                   cv_gov_busy_off_n - off0);
            if (!(down_steps <= 1u && cv_gov_busy_off_n == off0 && max_t <= start_t + 1u && max_t < CV_GOV_OFF)) n_ok = 0;
        }
        ASSERT(n_ok);
    }

    /* GOVBUSY (console 2026-11-27 CUSA10249, auto-20261127-222600): on the cheapest generating tier a strict busy-skip
       alternation (every second flip ours still on the GPU) made every built frame cold: real copies only, 36 flips/s.
       (a) 30 fps, CHEAP, strict alternation -> OFF within 24 frames, the FG-off notice counter once;
       (b) one skip per two built frames -> never;
       (c) OFF -> 15 s on time -> probe up; skips at once again -> OFF, the pause doubling: bounded tier changes / 600 s;
       (d) a 60 fps title and pc-lite: the same decision as before (their cheaper tier of CHEAP / FULL already is OFF) */
    {
        canvas_forget_pool();
        arm_std_mv();
        (void)cv_gov_down(CV_GOV_CHEAP, sim_now);
        log_clear();
        uint32_t off0 = cv_gov_busy_off_n;
        int k = 0;
        for (; k < 200 && cv_gov_tier != CV_GOV_OFF; k++) gb_frame(k & 1, 33367u);
        printf("govbusy a: CHEAP, strict alternation -> tier %u after %d frames, busy-off notices %u\n", cv_gov_tier, k,
               cv_gov_busy_off_n - off0);
        ASSERT(cv_gov_tier == CV_GOV_OFF && k <= 24 && cv_gov_busy_off_n == off0 + 1u && cv_gov_is60 == 0u &&
               seen("FG off, a probe up after the pause"));
        /* (c) OFF frames on time; each probe meets the alternation at once */
        gb_changes = 0u;
        uint32_t probes = 0u;
        uint64_t t1 = sim_now, last_probe = 0u, gap_prev = 0u;
        int growing = 1;
        for (int i = 0; sim_now - t1 < 600000000ull; i++) {
            uint32_t was = cv_gov_tier;
            gb_frame(cv_gov_tier != CV_GOV_OFF && (i & 1), 33367u);
            if (was == CV_GOV_OFF && cv_gov_tier != CV_GOV_OFF) {
                uint64_t gap = last_probe ? sim_now - last_probe : 0u;
                if (gap && gap_prev && gap + 2000000ull < gap_prev) growing = 0;
                if (gap) gap_prev = gap;
                last_probe = sim_now; probes++;
            }
        }
        printf("govbusy c: 600 s of alternation whenever FG runs: %u probes, %llu tier changes, tier %u, notices %u\n",
               probes, gb_changes, cv_gov_tier, cv_gov_busy_off_n - off0);
        ASSERT(probes >= 2u && probes <= 6u && gb_changes <= 12u && growing && cv_gov_busy_off_n - off0 >= probes && cv_gov_busy_off_n - off0 <= probes + 1u);
        /* (b) one skip per two built frames on CHEAP: the leaky count never reaches the step */
        canvas_forget_pool();
        arm_std_mv();
        (void)cv_gov_down(CV_GOV_CHEAP, sim_now);
        log_clear();
        off0 = cv_gov_busy_off_n;
        for (k = 0; k < 900; k++) gb_frame(k % 3 == 2, 33367u);
        printf("govbusy b: CHEAP, one skip per two built frames, 900 frames: tier %u\n", cv_gov_tier);
        ASSERT(cv_gov_tier != CV_GOV_OFF && cv_gov_busy_off_n == off0 && !seen("FG off, a probe"));   /* on time: probes up */
        /* (d) 60 fps: CHEAP -> OFF by the busy rule as before; pc-lite: FULL -> OFF as before */
        canvas_forget_pool();
        arm_std_mv();
        for (k = 0; k < 48; k++) run_one(16683u, 1800u, 2000u, 0.f);
        ASSERT(cv_gov_is60 == 1u);
        (void)cv_gov_down(CV_GOV_CHEAP, sim_now);
        for (k = 0; k < 200 && cv_gov_tier != CV_GOV_OFF; k++) gb_frame(k & 1, 16683u);
        ASSERT(cv_gov_tier == CV_GOV_OFF && cv_gov_cheaper(CV_GOV_CHEAP) == CV_GOV_OFF);
        {
            int lite0 = g_cv_lite;
            g_cv_lite = 3; cv_gov_is60 = 0u;
            ASSERT(cv_gov_cheaper(CV_GOV_FULL) == CV_GOV_OFF && cv_gov_dearer(CV_GOV_OFF) == CV_GOV_FULL);
            g_cv_lite = lite0;
        }
        printf("govbusy d: 60 fps CHEAP -> OFF after %d frames (as before); pc-lite FULL <-> OFF list unchanged\n", k);
    }

    /* GOVBUSY4: generation that yields only copies without busy skips (tester logs beta14). Windows are replayed from
       the PASSES lines (copies per 90 built frames, host-flag copies, the worst case). (g) CUSA03041 T34 (146 windows of
       copies): OFF after 20 windows, the FG-off counter +1; a probe up after the pause, copies again -> the 2nd OFF (the
       classic memo's count). (h) sessions that generate: CUSA23264 (runs up to 12), CUSA16195, CUSA18534 -> never.
       (i) a static scene (reset 1 copies) for 60 windows -> never. (j) a loading stall (85 ms frames, host copies) for
       40 windows -> never */
    {
        static const unsigned char *trs[4] = { tr_03041, tr_23264, tr_16195, tr_18534 };
        static const unsigned trn[4] = { sizeof(tr_03041), sizeof(tr_23264), sizeof(tr_16195), sizeof(tr_18534) };
        for (int c = 0; c < 4; c++) {
            canvas_forget_pool();
            arm_std_mv();
            log_clear();
            uint32_t off0 = cv_gov_busy_off_n, first_off = 0u;
            for (unsigned w = 0; w < trn[c]; w++)
                for (unsigned k = 0; k < 90u; k++) {
                    run_one(33367u, 3000u, 10u, k < trs[c][w] ? 3.f : 0.f);
                    if (!first_off && cv_gov_busy_off_n != off0) first_off = w + 1u;
                }
            printf("govbusy4 trace %d (%u windows): busy/copies OFFs %u, first after window %u, tier %u\n", c, trn[c],
                   cv_gov_busy_off_n - off0, first_off, cv_gov_tier);
            if (c == 0) ASSERT(first_off >= 20u && first_off <= 22u && seen("generation yields nothing"));
            else ASSERT(cv_gov_busy_off_n == off0 && !seen("generation yields nothing"));
        }
        /* (g2) copies-only on: after the first OFF the probe up comes (late or not), the copies again -> 2nd OFF */
        canvas_forget_pool();
        arm_std_mv();
        uint32_t off0 = cv_gov_busy_off_n;
        for (int i = 0; i < 40 * 90 && cv_gov_busy_off_n - off0 < 2u; i++) run_one(36000u, 3000u, 10u, 3.f);
        for (int i = 0; i < 200 * 90 && cv_gov_busy_off_n - off0 < 2u; i++) run_one(36000u, 3000u, 10u, 3.f);
        printf("govbusy4 copies-only at 27.8 fps: %u OFFs (the 2nd = the classic memo's count)\n", cv_gov_busy_off_n - off0);
        ASSERT(cv_gov_busy_off_n - off0 == 2u);
        /* (i) static scene: reset 1 for 60 windows; (j) loading stalls: 85 ms frames, host copies, 40 windows */
        canvas_forget_pool();
        arm_std_mv();
        off0 = cv_gov_busy_off_n;
        for (int i = 0; i < 60 * 90; i++) run_one(33367u, 3000u, 10u, 1.f);
        ASSERT(cv_gov_busy_off_n == off0);
        for (int i = 0; i < 40 * 90; i++) run_one(85000u, 3000u, 10u, 3.f);
        ASSERT(cv_gov_busy_off_n == off0);
        printf("govbusy4 static scene 60 windows, loading stalls 40 windows: no OFF\n");
    }

    /* 16. Before the timestamp calibration (cv_rate 0) the GPU time is an estimate: a late window is answered by a
       measurement, never by a step taken on the estimate */
    canvas_forget_pool();
    arm_std_mv();
    cv_rate = 0u; cv_samples = 0u;
    gov_cost(42000u, 42000u, 42000u, 41800u);
    gs_clear();
    /* the long window needs 96+ frames: the calibration (after 90 samples) is held off for the whole run */
    for (int i = 0; i < 300; i++) { cv_rate = 0u; cv_samples = 0u; run_cost(); }
    ASSERT(cv_rate == 0u && gs_meas == 1u && cv_gov_tier == CV_GOV_FULL && !(gs_seen & 6u));

    /* 9. Own-flow tier 0 / 1 / 2 dispatch orders, PM4 packet counts, shadow orders, and pc-lite isolation */
    canvas_forget_pool();
    arm_ownflow();
    ASSERT(CV_CHEAP_COUNT < CV_LITE_COUNT && CV_LITE_COUNT < CV_BASE_COUNT);
    ASSERT(cv_lite_order[CV_LITE_COUNT - 1u] == CV_RETAIN_PASS && cv_cheap_order[CV_CHEAP_COUNT - 1u] == CV_RETAIN_PASS);
    {
        uint32_t n0 = run_one(33367u, 5500u, 6000u, 0.f);
        ASSERT(n0 > 0u && cv_pend_order == NULL && cv_pend_count == CV_BASE_COUNT && count_pm4_dispatches(dcb, n0) == CV_BASE_COUNT);
        cv_gov_tier = CV_GOV_LITE;
        uint32_t n1 = run_one(33367u, 2800u, 6000u, 0.f);
        ASSERT(n1 > 0u && n1 < n0 && cv_pend_order == cv_lite_order && cv_pend_count == CV_LITE_COUNT &&
               cv_pend_wait == CV_LITE_WAIT && count_pm4_dispatches(dcb, n1) == CV_LITE_COUNT);
        cv_gov_tier = CV_GOV_CHEAP;
        uint32_t n2 = run_one(33367u, 1500u, 6000u, 0.f);
        ASSERT(n2 > 0u && n2 < n1 && cv_pend_order == cv_cheap_order && cv_pend_count == CV_CHEAP_COUNT &&
               cv_pend_wait == CV_CHEAP_WAIT && count_pm4_dispatches(dcb, n2) == CV_CHEAP_COUNT);
    }

    /* 10. Seamless warm own-flow tier transitions 0 -> 1 -> 2 -> 1 -> 0 and 2 -> 0: ZERO copy-B frames */
    canvas_forget_pool();
    arm_ownflow();
    {
        uint32_t copies_before = cv_copies;
        /* Warm tier 0 baseline */
        ASSERT(run_one(33367u, 5500u, 6000u, 0.f) > 0u);
        uint32_t *t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        ASSERT(t[60] == 0u && t[61] == 0u && t[62] == 0u);

        /* 0 -> 1 (FULL -> LITE): encode_0_3_float already valid from FULL -> t[60]=0, t[62]=0, oflags={1,0} */
        cv_gov_tier = CV_GOV_LITE;
        ASSERT(run_one(33367u, 2800u, 6000u, 0.f) > 0u);
        t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        uint32_t *of = t + CV_OTABLE / 4u;
        ASSERT(t[60] == 0u && t[61] == 0u && t[62] == 0u && of[0] == 1u && of[1] == 0u);

        /* 1 -> 2 (LITE -> CHEAP): pyr_prev valid from LITE -> t[60]=0, t[62]=0, oflags={2,1} */
        cv_gov_tier = CV_GOV_CHEAP;
        ASSERT(run_one(33367u, 1500u, 6000u, 0.f) > 0u);
        t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        of = t + CV_OTABLE / 4u;
        ASSERT(t[60] == 0u && t[61] == 0u && t[62] == 0u && of[0] == 2u && of[1] == 1u);

        /* 2 -> 1 (CHEAP -> LITE): CHEAP skipped RIFE -> t[62]=1 (enc_stale), ZERO copy-B (t[60]=0), oflags={1,1} */
        cv_gov_tier = CV_GOV_LITE;
        ASSERT(run_one(33367u, 2800u, 6000u, 0.f) > 0u);
        t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        of = t + CV_OTABLE / 4u;
        ASSERT(t[60] == 0u && t[61] == 0u && t[62] == 1u && of[0] == 1u && of[1] == 1u);

        /* 1 -> 0 (LITE -> FULL): LITE skipped zero_q -> t[62]=2 (zev_stale), ZERO copy-B (t[60]=0) */
        cv_gov_tier = CV_GOV_FULL;
        ASSERT(run_one(33367u, 5500u, 6000u, 0.f) > 0u);
        t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        ASSERT(t[60] == 0u && t[61] == 0u && t[62] == 2u);

        /* Direct 2 -> 0 (CHEAP -> FULL): both enc_stale and zev_stale -> t[62]=3, ZERO copy-B (t[60]=0) */
        cv_gov_tier = CV_GOV_CHEAP;
        ASSERT(run_one(33367u, 1500u, 6000u, 0.f) > 0u);
        cv_gov_tier = CV_GOV_FULL;
        ASSERT(run_one(33367u, 5500u, 6000u, 0.f) > 0u);
        t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        ASSERT(t[60] == 0u && t[61] == 0u && t[62] == 3u);
        ASSERT(cv_copies == copies_before);

        /* Skipped seq (history holds older frame): cold copy-B IS triggered as required */
        seq++;
        ASSERT(run_one(33367u, 5500u, 6000u, 1.f) > 0u);
        t = (uint32_t *)(cv_ctl + ((seq - 1u) % 4u) * CV_SLOT_BYTES);
        ASSERT(t[60] == 1u && t[61] == 1u);
    }

    /* 11. Closed-loop governor on a 36-37 ms own-flow stream at 5.5 ms GPU cost: steps down until cost fits target.
       Off (the window without FG, 1.5 ms row = on time) builds no frame: run_one returns 0 there */
    /* 11a. LITE (2.8 ms <= 3.0 ms) fits target -> measured, then 0 -> 1 and stabilizes at 33.37 ms, 0 copy-B frames */
    canvas_forget_pool();
    arm_ownflow();
    {
        uint32_t copies0 = cv_copies;
        for (int i = 0; i < 400; i++) {
            uint32_t cur_gpu = cv_gov_tier == CV_GOV_FULL ? 5500u : (cv_gov_tier == CV_GOV_LITE ? 2800u : 1500u);
            uint32_t cur_dt  = cur_gpu > 3000u ? (36200u + (uint32_t)(i % 3) * 350u) : 33367u;
            uint32_t cur_slk = cur_gpu > 3000u ? 10u : 3100u, off = cv_gov_tier == CV_GOV_OFF;
            ASSERT(run_one(cur_dt, cur_gpu, cur_slk, 0.f) > 0u || off);
        }
        ASSERT(cv_gov_tier == CV_GOV_LITE && cv_pend_order == cv_lite_order && cv_copies == copies0);
    }
    /* 11b. Tighter budget where LITE (2.8 ms) is still 36.1 ms and CHEAP (1.5 ms <= 1.8 ms) fits -> measured, 0 -> 1 -> 2 */
    canvas_forget_pool();
    arm_ownflow();
    {
        uint32_t copies0 = cv_copies;
        for (int i = 0; i < 400; i++) {
            uint32_t cur_gpu = cv_gov_tier == CV_GOV_FULL ? 5500u : (cv_gov_tier == CV_GOV_LITE ? 2800u : 1500u);
            uint32_t cur_dt  = cur_gpu > 1800u ? (36100u + (uint32_t)(i % 3) * 400u) : 33367u;
            uint32_t cur_slk = cur_gpu > 1800u ? 10u : 2200u, off = cv_gov_tier == CV_GOV_OFF;
            ASSERT(run_one(cur_dt, cur_gpu, cur_slk, 0.f) > 0u || off);
        }
        /* NOCHEAP (owner decision 2026-12-01): route 0 (no game vectors) caps at tier 1 (LITE), never tier 2 (CHEAP) */
        /* + GOVTRIAL: LITE is no faster than tier 0 here (36.1 ms on both), so the trial goes back to tier 0 */
        ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_bound == 1u && seen("no faster than tier 0") && cv_copies == copies0);
    }
    /* 11c. Shadow game-vector checking (CUSA13323 pre-confirmation): steps 0 -> 1 -> 2 on cv_sh_*_order while checking V */
    canvas_forget_pool();
    reset_session("02.19", 0);
    arm_z_direct();
    for (int i = 0; i < 92; i++) run_one(33367u, 5500u, 6000u, 0.f);
    cv_gov_clear_win();
    scan_cusa13323(1);
    ASSERT(V.ok && !gv_mvfg_trusted(V.gen));
    /* Shadow frames at 36.5 ms (5.8 ms FULL shadow) until the late window starts the measurement; on time without FG ->
       our cost -> cv_sh_lite_order (< cv_sh_count), V still unconfirmed (was: a blind step after 24 frames) */
    for (int i = 0; cv_gov_tier != CV_GOV_LITE; i++) {
        ASSERT(i < 400);
        if (cv_gov_tier == CV_GOV_OFF) { run_one(33367u, 1500u, 3500u, 0.f); continue; }
        /* Neutral check (r=0: still screen) keeps V unconfirmed in shadow while governor steps down */
        sim_now += 36500u;
        fill_plausible_depth();
        uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 36500u, 1, 1, 15, tail);
        ASSERT(n > 0u && cv_pend_order == cv_sh_order && cv_pend_count == cv_sh_count);
        volatile uint64_t *ts = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
        uint64_t b0 = sim_now;
        for (unsigned k = 0; k <= cv_pend_count; k++) ts[k] = b0 + 5800ull * k / cv_pend_count;
        ts[cv_pend_wait] = b0 + 2900ull; ts[CV_COUNT + 1u] = ts[cv_pend_wait] + 10ull; ts[cv_pend_count] = b0 + 5810ull;
        memset(g_work + CV_GMV_STATS_OFFSET, 0, CV_GMV_STATS_BYTES);
        *(float *)(g_work + CV_RESET_OFFSET) = 0.f;
        *cv_label = seq;
        canvas_harvest();
        seq++;
    }
    ASSERT(cv_gov_tier == CV_GOV_LITE && !gv_mvfg_trusted(V.gen));
    ASSERT(run_one(33367u, 2950u, 3500u, 0.f) > 0u);
    ASSERT(cv_pend_order == cv_sh_lite_order && cv_pend_count == cv_sh_lite_count && cv_sh_lite_count < cv_sh_count);
    cv_gov_tier = CV_GOV_CHEAP;
    ASSERT(run_one(33367u, 1650u, 3500u, 0.f) > 0u);
    ASSERT(cv_pend_order == cv_sh_cheap_order && cv_pend_count == cv_sh_cheap_count && cv_sh_cheap_count < cv_sh_lite_count);

    /* pc-lite (g_cv_lite == 3) stays completely isolated from own-flow tier orders */
    canvas_forget_pool();
    arm_std_mv();
    g_cv_lite = 3; g_pre_work_sz = CV_PCL_POOL_HY;
    canvas_forget_pool();
    for (int i = 0; i < 4; i++) ASSERT(run_one(33367u, 4500u, 6000u, 0.f) > 0u && cv_pend_order == cv_pc_order);
    g_cv_lite = 0; g_pre_work_sz = CV_POOL_BYTES;

    /* NOCHEAP (owner decision 2026-12-01): on a title without confirmed game vectors (route 0), the budget governor
       uses only tier 0 and tier 1 (ladder 0 -> 1 -> OFF); tier 2 (CHEAP) is never selected.
       (a) Replay of owner_1201_00207b L1391..1878 on route 0 -> never tier 2, at most tier 1, probes 1 -> 0.
       (b) GPU-busy burst on route 0 -> 0 -> 1, never 2, never OFF, probes back 1 -> 0.
       (c) Steady busy (CUSA10249 45/90 skips) on route 0 -> 0 -> 1 -> OFF -> probe 3 -> 1 -> 2nd OFF (memo), never 2.
       (d) Vector title (route 1) still reaches tier 2 unchanged; losing vectors falls back 2 -> 1 (0 warm CHEAP). */
    {
        /* (a) owner_1201_00207b L1391..1878 segment replay on route 0 */
        canvas_forget_pool();
        arm_ownflow();
        log_clear();
        uint32_t seen_t = 0u, max_gen = 0u, lite_n = 0u, cheap_n = 0u;
        /* pre-L1391 (28.2 fps, 35.25 ms) -> L1391 measurement; L1391..1402 OFF (30.2 fps, 33.11 ms) */
        for (int i = 0; i < 200 && !cv_gov_meas; i++) {
            run_one(35250u, 4400u, 10u, 0.f);
            seen_t |= 1u << cv_gov_tier;
        }
        ASSERT(cv_gov_meas == 1u);
        for (int i = 0; i < 100 && cv_gov_meas; i++) run_one(33113u, 0u, 10u, 0.f);
        ASSERT(!cv_gov_meas && cv_gov_tier == CV_GOV_FULL && cv_gov_trial == 3u);
        /* L1402..1498 settle (2 s) + fresh window (26.1 fps, 38.3 ms) -> step down; L1498..1513 trial (27.9 fps, 35.87 ms) */
        for (int i = 0; i < 260 && !cv_gov_bound; i++) {
            uint32_t dt = cv_gov_tier == CV_GOV_FULL ? 38300u : 35870u;
            uint32_t g = cv_gov_tier == CV_GOV_FULL ? 4500u : (cv_gov_tier == CV_GOV_LITE ? 2800u : 1500u);
            if (run_one(dt, g, 10u, 0.f) > 0u) {
                if (cv_pend_order == cv_lite_order) lite_n++;
                if (cv_pend_order == cv_cheap_order) cheap_n++;
            }
            seen_t |= 1u << cv_gov_tier;
            if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
        }
        /* L1513..1878 recovery (29.7 fps, 33.65 ms -> probe up after 15 s -> kept on tier 0) */
        for (int i = 0; i < 700; i++) {
            uint32_t g = cv_gov_tier == CV_GOV_FULL ? 3070u : (cv_gov_tier == CV_GOV_LITE ? 2800u : 1500u);
            if (run_one(33650u, g, 10u, 0.f) > 0u) {
                if (cv_pend_order == cv_lite_order) lite_n++;
                if (cv_pend_order == cv_cheap_order) cheap_n++;
            }
            seen_t |= 1u << cv_gov_tier;
            if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
        }
        printf("nocheap a (owner_1201_00207b route 0): seen_mask=0x%x max_gen=%u lite=%u cheap=%u end_tier=%u\n",
               seen_t, max_gen, lite_n, cheap_n, cv_gov_tier);
        ASSERT(!(seen_t & (1u << CV_GOV_CHEAP)) && max_gen == CV_GOV_LITE && lite_n > 0u && cheap_n == 0u);
        ASSERT(cv_gov_tier == CV_GOV_FULL && (seen("probe tier 1 -> 0") || seen("no faster than tier 0")));   /* + GOVTRIAL */

        /* (b) GPU-busy burst on route 0 -> 0 -> 1, never 2, never OFF, probes back 1 -> 0 */
        canvas_forget_pool();
        arm_ownflow();
        while (cv_samples != 0u) gb_frame(0, 33367u);
        log_clear();
        uint32_t off0 = cv_gov_busy_off_n;
        seen_t = 0u; max_gen = 0u;
        for (int k = 0; k < 2 * 135; k++) {
            gb_frame(k & 1, 33367u);
            seen_t |= 1u << cv_gov_tier;
            if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
        }
        for (int k = 0; k < 900; k++) {
            gb_frame(0, 33367u);
            seen_t |= 1u << cv_gov_tier;
            if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
        }
        printf("nocheap b (busy burst route 0): seen_mask=0x%x max_gen=%u end_tier=%u busy_offs=%u\n",
               seen_t, max_gen, cv_gov_tier, cv_gov_busy_off_n - off0);
        ASSERT(!(seen_t & (1u << CV_GOV_CHEAP)) && max_gen == CV_GOV_LITE && cv_gov_busy_off_n == off0 &&
               cv_gov_tier == CV_GOV_FULL && seen("4 gpu_busy_skips: tier 0 -> 1"));

        /* (c) Steady busy (CUSA10249 45/90 skips) on route 0 -> 0 -> 1 -> OFF -> probe 3 -> 1 -> 2nd OFF (memo) */
        canvas_forget_pool();
        arm_ownflow();
        while (cv_samples != 0u) gb_frame(0, 33367u);
        log_clear();
        off0 = cv_gov_busy_off_n;
        seen_t = 0u;
        uint32_t probes = 0u, probe_to = 99u, built_in_win = 0u;
        uint64_t ts = sim_now, t_off1 = 0ull, t_probe = 0ull, t_off2 = 0ull;
        for (int k = 0; k < 40000 && cv_gov_busy_off_n - off0 < 2u; k++) {
            uint32_t tp = cv_gov_tier;
            if (cv_gov_tier == CV_GOV_OFF) {
                gb_frame(0, 33367u);
            } else {
                gb_frame(0, 33367u);
                if (built_in_win < 45u && cv_gov_tier != CV_GOV_OFF) gb_frame(1, 33367u);
                built_in_win = (built_in_win + 1u) % 90u;
            }
            seen_t |= 1u << cv_gov_tier;
            if (tp == CV_GOV_OFF && cv_gov_tier != CV_GOV_OFF) {
                probes++;
                if (!t_probe) { t_probe = sim_now - ts; probe_to = cv_gov_tier; }
            }
            if (!t_off1 && cv_gov_busy_off_n - off0 == 1u) t_off1 = sim_now - ts;
            if (!t_off2 && cv_gov_busy_off_n - off0 == 2u) t_off2 = sim_now - ts;
        }
        printf("nocheap c (CUSA10249 45/90 route 0): OFF1 %.1f s, probe %.1f s (-> tier %u), OFF2 (memo) %.1f s, seen=0x%x\n",
               t_off1 / 1e6, t_probe / 1e6, probe_to, t_off2 / 1e6, seen_t);
        ASSERT(!(seen_t & (1u << CV_GOV_CHEAP)) && t_off1 && probes >= 1u && probe_to == CV_GOV_LITE && t_off2 &&
               cv_gov_busy_off_n - off0 == 2u);

        /* (d) Vector title (route 1) still reaches tier 2; losing vectors falls back 2 -> 1 (0 warm CHEAP); back -> 2 */
        canvas_forget_pool();
        arm_std_mv();
        gov_cost(42000u, 38000u, 33367u, 33367u);
        gs_clear();
        while (cv_gov_tier != CV_GOV_CHEAP) { ASSERT(gs_frames < 5u * GOV_LONG_F); run_cost(); }
        ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_route_id == 1u);
        V.ok = 0;   /* vectors lost mid-session while on tier 2 */
        cheap_n = 0u;
        for (int i = 0; i < 6; i++) {
            ASSERT(run_one(33367u, 2800u, 6000u, 0.f) > 0u);
            if (cv_pend_order == cv_cheap_order) cheap_n++;
        }
        printf("nocheap d (vector tier 2 -> vectors lost): tier=%u route=%u cheap_frames=%u\n",
               cv_gov_tier, cv_gov_route_id, cheap_n);
        ASSERT(cv_gov_route_id == 0u && cv_gov_tier == CV_GOV_LITE && cheap_n == 0u && cv_pend_order == cv_lite_order);
        V.ok = 1;   /* vectors confirmed again -> full 0/1/2 ladder restored */
        for (int i = 0; i < 6; i++) run_one(33367u, 5300u, 6000u, 0.f);
        ASSERT(cv_gov_route_id == 1u && cv_gov_cheaper(CV_GOV_LITE) == CV_GOV_CHEAP);
    }

    printf("C governor unit, own-flow tiers (FULL/LITE/CHEAP), warm transitions & F1/F2 checks passed (F1: measurement "
           "after %.2f s, LITE after %.2f s)\n", (double)meas_us / 1e6, (double)down_us / 1e6);
    return 0;
}
"""


def build_bin() -> pathlib.Path:
    OUT.mkdir(parents=True, exist_ok=True)
    h = KV.HARNESS
    for a, b in (("static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];",
                  "static uint8_t *work, *gpu, *ctl;"),
                 ("static uint8_t *g_gpu = gpu, *g_work = work;", "static uint8_t *g_gpu, *g_work;"),
                 ("static void *g_pre_work = work;", "static void *g_pre_work;"),
                 ("return n == sizeof(ctl) ? ctl : 0;", "return n == 0x20000u ? ctl : 0;")):
        h = h.replace(a, b)
    tm = KV.TEST_MAIN[:KV.TEST_MAIN.index("int main(void)")].replace(
        "return CV_POOL_BYTES;", "return g_cv_lite == 3 ? CV_PCL_POOL_HY : CV_POOL_BYTES;"
    )
    decls = KV.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = KV.between("#define PD_DIR", "static const char *pdz_name")
    wide = KV.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    gv_dfg = KV.between("// ---- depth_fg:", "void gv_scan_gate")
    gv_mfg = KV.between("int gv_mvfg_target(", "int gv_scan_only_on(")
    gvc_blk = KV.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    dfix = KV.between("// ---- depthfix:", "// ---- depthfix end")
    fg_tbl = KV.DESC[KV.DESC.index("static uint64_t g_scan_lin_lo"):KV.DESC.index("static inline void fill_pcopy8_table")]
    funcs = KV.fn("mk_t_target") + KV.fn("mv_score") + KV.fn("mv_collect") + wide + KV.fn("mvfg_pick") + KV.fn("mvw_target")
    src = (KV.macro("PKT3") + h + fg_tbl + KV.macro("PASS_BARRIER") + KV.macro("SET_PASS") + decls + pstruct +
           funcs + gv_dfg + gv_mfg + gvc_blk + dfix + C_TEST + tm + C_BODY)
    c_path = OUT / "gov_test.c"
    bc_path = OUT / "gov_test.bc"
    c_path.write_text(src, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(c_path), "-o", str(bc_path)], check=True)
    return bc_path


def extract_pcnet_ftrace(log_path: pathlib.Path) -> tuple[float, list[tuple[int, int, int, int, int]]]:
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    t_wrap, last_u32, cur_t = 0, None, 0.0
    pc_t0 = None
    pending: list[tuple[int, int, int]] = []
    rows: list[tuple[int, int, int, int, int]] = []
    for ln in lines:
        if "pcnet vq on" in ln and cur_t > 5.0 and pc_t0 is None:
            pc_t0 = cur_t
            pending.clear()
        mp = re.search(r"PASSES ms:.*?canvas ([0-9.]+) fence ([0-9.]+).*?frames (\d+) real_copies (\d+)", ln)
        if mp and pc_t0 is not None:
            w_gpu = int(float(mp.group(1)) * 1000)
            w_slk = int(float(mp.group(2)) * 1000)
            w_n = max(1, int(mp.group(3)))
            w_rc = int(mp.group(4))
            # PASSES summarizes the preceding 90-frame window; first w_rc frames of a static/copy burst have reset != 0
            for k, (tms, dh, ng0) in enumerate(pending):
                is_copy = 1 if (ng0 or k < (len(pending) * w_rc) // w_n) else 0
                rows.append((tms, dh, w_gpu, w_slk, is_copy))
            pending.clear()
            continue
        m = re.match(r"^FTRACE\s+(\d+)\s+\|(.*)$", ln)
        if not m:
            continue
        u = int(m.group(1))
        if last_u32 is not None and u + (1 << 31) < last_u32:
            t_wrap += 1 << 32
        last_u32 = u
        t_acc = (t_wrap + u) / 1e6
        for idx, r in enumerate(m.group(2).strip().split(";")):
            p = r.strip().split(",")
            if len(p) != 6:
                continue
            dh, ng = int(p[0]), int(p[5])
            if idx > 0 and 0 < dh < 2_000_000:
                t_acc += dh / 1e6
            cur_t = t_acc
            if pc_t0 is not None:
                pending.append((int(cur_t * 1000), dh, 1 if ng == 0 else 0))
    for tms, dh, ng0 in pending:
        rows.append((tms, dh, 5500, 0, ng0))
    assert pc_t0 is not None and rows
    return pc_t0, rows


def run_lli(bc: pathlib.Path, args: list[str] | None = None, inp: str | None = None) -> str:
    cmd = [str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)] + (args or [])
    r = subprocess.run(cmd, input=inp, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout)
        print(r.stderr[-3000:])
        raise AssertionError(f"lli failed with {r.returncode}")
    return r.stdout


def main() -> None:
    bc = build_bin()
    out = run_lli(bc)
    print(out, end="")

    f1_log = SCAN_DIR / "beta11run/probe.prev.log"
    f2_log = SCAN_DIR / "beta11run/probe.log"
    if f1_log.exists() and f2_log.exists():
        # Replay full F1 (CUSA00207) from pcnet activation (99.71 s)
        t0_f1, rows_f1 = extract_pcnet_ftrace(f1_log)
        payload_f1 = "\n".join(f"{a} {b} {c} {d} {e}" for a, b, c, d, e in rows_f1) + "\n"
        ev_f1 = run_lli(bc, ["--stdin"], inp=payload_f1).splitlines()
        assert ev_f1, "expected step-down on F1 CUSA00207"
        first_ms = int(ev_f1[0].split()[1])
        dt_s = first_ms / 1000.0 - t0_f1
        # GOVFULL: the first reaction (the window without FG) comes with the first 96 sampled frames whose mean period
        # is over 33.37 ms by the felt margin (1/24): in beta11 the title ran 29.3-30 fps for 20 s after pcnet turned
        # on (the old count reacted at +0.83 s to submit jitter), then 27.8 fps. Was: <= 1.2 s after pcnet on
        smp = [(a, b) for a, b, c, d, e in rows_f1 if not e and 4000 <= b <= 100000]
        felt_ms = next(smp[i][0] for i in range(96, len(smp))
                       if sum(b for _, b in smp[i - 96:i]) / 96.0 >= 33366 + 33366 // 24)
        assert 0.0 < first_ms - felt_ms <= 3600, f"F1 reaction {first_ms - felt_ms} ms after the felt window ({ev_f1[0]})"
        print(f"F1 CUSA00207 FTRACE replay: pcnet on @{t0_f1:.2f}s -> first reaction {ev_f1[0].split(' ', 2)[2]} "
              f"@{first_ms/1000.0:.2f}s (+{dt_s:.2f}s, vs 153.52s in beta11)")

        # Replay full F2 (CUSA08519) from pcnet activation (117.61 s): 0 triggers at 30.0 flips/s (incl. 147.25s false pcfps)
        t0_f2, rows_f2 = extract_pcnet_ftrace(f2_log)
        payload_f2 = "\n".join(f"{a} {b} {c} {d} {e}" for a, b, c, d, e in rows_f2) + "\n"
        ev_f2 = run_lli(bc, ["--stdin"], inp=payload_f2).splitlines()
        # GOVFULL: no real step (to LITE / CHEAP) there; a window without FG (-> 3) only where the 96 sampled frames
        # before it really ran over 33.37 ms by the felt margin (the FTRACE mean is 36.8 ms at 146.6 s: the game at
        # ~27 fps, STAT 23-28.6 flips/s around it; was: no event at all)
        smp2 = [(a, b) for a, b, c, d, e in rows_f2 if not e and 4000 <= b <= 100000]
        for line in ev_f2:
            tms = int(line.split()[1]) / 1000.0
            ta, tb = (int(x) for x in re.search(r"tier=(\d)->(\d)", line).groups())
            if not (tb > ta and (117.6 <= tms <= 140.0 or 145.3 <= tms <= 147.5)): continue
            assert tb == 3, f"False step down during the F2 window: {line}"
            w = [b for a, b in smp2 if a <= int(line.split()[1])][-96:]
            assert sum(w) / 96.0 >= 33366 + 33366 // 24, f"Measurement without a felt window in F2: {line}"
        print(f"F2 CUSA08519 FTRACE replay: 0 steps to LITE/CHEAP across 117.6..140.0s & 145.3..147.5s")

    nc_log = SCAN_DIR / "owner_1201_00207b/probe.log"
    if nc_log.exists():
        # NOCHEAP (a): verbatim FTRACE replay of owner_1201_00207b L1353..1878 (incl. 48 OFF frames @ 30.2 fps at L1391..1402)
        nc_lines = nc_log.read_text(encoding="utf-8", errors="replace").splitlines()
        nc_rows: list[tuple[int, int, int, int, int]] = []
        t_ms = 100000
        for idx in range(1352, 1879):
            ln = nc_lines[idx]
            if idx == 1391:
                for _ in range(48):
                    t_ms += 33
                    nc_rows.append((t_ms, 33113, 0, 10, 0))
            m = re.match(r"^FTRACE\s+(\d+)\s+\|(.*)$", ln)
            if not m:
                continue
            for r in m.group(2).strip().split(";"):
                p = r.strip().split(",")
                if len(p) == 6:
                    dh = int(p[0])
                    if 4000 <= dh <= 100000:
                        t_ms += max(1, dh // 1000)
                        nc_rows.append((t_ms, dh, 4400, 10, 0))
        payload_nc = "\n".join(f"{a} {b} {c} {d} {e}" for a, b, c, d, e in nc_rows) + "\n"
        ev_nc = run_lli(bc, ["--stdin", "--novec"], inp=payload_nc).splitlines()
        tiers_hit = set()
        for line in ev_nc:
            ta, tb = (int(x) for x in re.search(r"tier=(\d)->(\d)", line).groups())
            tiers_hit.update((ta, tb))
        assert 2 not in tiers_hit, f"NOCHEAP violation in owner_1201_00207b replay: {ev_nc}"
        assert 1 in tiers_hit, f"Expected tier 1 in owner_1201_00207b replay: {ev_nc}"
        print(f"owner_1201_00207b L1391..1878 verbatim FTRACE replay (route 0): {len(ev_nc)} events, tiers={sorted(tiers_hit)} (never 2)")

    print("test_gpu_governor: all checks passed")


if __name__ == "__main__":
    main()
