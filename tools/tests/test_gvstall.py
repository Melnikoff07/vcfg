#!/usr/bin/env python3
"""GVSTALL host tests (compiles real classic/source/gv.c + pm4scan.c + gvwide.c + gvfit.c):
  B1. Silent-while-drawn sole candidate rescan (fixes the 120 s ZFG_REFRESH_US deadlock on CUSA00411 auto7):
      - mvw_invalid(why=4) sets V.want_scan = 1 when drawn && !mvw_other.
      - probe_tick() honors V.want_scan for unconfirmed targets (!V.id) -> schedules rescan in 2 s (not 120 s).
      - 3 silent reports backed by 3 complete scans hit SILENT x3 and set candidate aside in < 15 s (hyp kept).
      - Safety: when !drawn (menu/T#-only) -> V.want_scan stays 0, sil resets to 0, no ban.
      - Safety: when V.id == 1 (identified) -> V.want_scan does not wake probe_tick before ZFG_REFRESH_US (120 s).
  D1. Step-5 scan-only menu wait -> gameplay verdict (fixes 4.1 s / 15-scan premature stop on 14 beta14 sessions):
      - Splash/menu frames (< 16 draws) do NOT trigger 4x next-frame retry amplification in g_scan_only.
      - Backoff caps at GV_SCAN_ONLY_MAX_GAP (20 s); stays active past 60 s of menus (0 bytes DirectMemory/Flex).
      - Entering gameplay (>= 128 draws) at t = 65 s resets backoff and finishes 2 game scans cleanly.
  D2. Step-5 scan-only safety bounds on permanent menus:
      - 8 min wall cap (GV_SCAN_ONLY_MAX_US) stops scan-only cleanly with <= 30 total scans.
      - 1.0 s walk-CPU cap (GV_SCAN_ONLY_MAX_CPU) stops scan-only immediately if walk CPU reaches budget.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "gvstall"))).resolve()

# Reuse the proven host C harness preamble from test_searchmode.py
SM_SRC = (HERE / "test_searchmode.py").read_text(encoding="utf-8")


def extract_py_str(src: str, name: str) -> str:
    marker = f'{name} = r"""'
    i = src.index(marker) + len(marker)
    j = src.index('"""', i)
    return src[i:j]


COMMON_H = extract_py_str(SM_SRC, "COMMON_H")
SM_DRIVER = extract_py_str(SM_SRC, "DRIVER_C")
# Keep everything in SM_DRIVER up through #include "profile_pairs.c"
PREAMBLE = SM_DRIVER[: SM_DRIVER.index('#include "profile_pairs.c"') + len('#include "profile_pairs.c"')]

TEST_BODY = r"""

#define ASSERT(c) do { if (!(c)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); exit(1); } } while (0)

static void emit_p3(uint32_t *b, uint32_t *n, uint32_t op, uint32_t cnt) {
    b[(*n)++] = (3u << 30) | ((cnt - 1u) << 16) | (op << 8);
}
static void emit_ctx(uint32_t *b, uint32_t *n, uint32_t reg, const uint32_t *v, uint32_t k) {
    emit_p3(b, n, 0x69u, k + 1u);
    b[(*n)++] = reg;
    for (uint32_t i = 0; i < k; i++) b[(*n)++] = v[i];
}

/* Build a minimal valid DCB with `ndraws` draws into a 16_16 FLOAT 960x540 colour target + 1920x1080 Z32F depth */
static uint32_t build_dcb(uint32_t *b, uint32_t ndraws, uint64_t vel_va, uint64_t z_va) {
    uint32_t n = 0;
    /* Scissor: 960x540 for vel draws, or 1920x1080 for Z */
    uint32_t sc_full = (1920u) | (1080u << 16);
    emit_ctx(b, &n, 0x00Cu, &sc_full, 1); /* PA_SC_SCREEN_SCISSOR_BR */
    emit_ctx(b, &n, 0x082u, &sc_full, 1); /* PA_SC_WINDOW_SCISSOR_BR */
    uint32_t cbc = (1u << 4); /* CB_NORMAL */
    emit_ctx(b, &n, 0x202u, &cbc, 1);
    uint32_t cmask = 0xFu;
    emit_ctx(b, &n, 0x08Eu, &cmask, 1); /* CB_TARGET_MASK */
    emit_ctx(b, &n, 0x08Fu, &cmask, 1); /* CB_SHADER_MASK */

    /* CB0: 16_16 FLOAT 960x540 (pitch 1024, allocH 544, tile 14) */
    uint32_t cb0[8] = {0};
    cb0[0] = (uint32_t)(vel_va >> 8);
    cb0[1] = (1024u / 8u) - 1u;
    cb0[2] = ((1024u * 544u) / 64u) - 1u;
    cb0[4] = (5u << 2) | (7u << 8); /* fmt=5 (16_16), num=7 (FLOAT) */
    cb0[5] = 14u; /* tile 14 */
    emit_ctx(b, &n, 0x318u, cb0, 8);

    /* DB: Z32F 1920x1080 (pitch 2048, allocH 1080, tile 0) */
    uint32_t db_zinfo = 3u; /* Z32F */
    uint32_t db_base = (uint32_t)(z_va >> 8);
    uint32_t db_sz = (2048u / 8u - 1u) | (((2048u * 1080u) / 64u - 1u) << 11);
    uint32_t db_ctl = (1u << 1) | (6u << 4); /* Z_ENABLE, GEQUAL */
    emit_ctx(b, &n, 0x010u, &db_zinfo, 1);
    emit_ctx(b, &n, 0x012u, &db_base, 1);
    emit_ctx(b, &n, 0x016u, &db_sz, 1);
    emit_ctx(b, &n, 0x200u, &db_ctl, 1);

    for (uint32_t d = 0; d < ndraws; d++) {
        emit_p3(b, &n, 0x2Du, 2u); /* DRAW_INDEX_AUTO */
        b[n++] = 3u;
        b[n++] = 0u;
    }
    return n;
}

static void reset_env(void) {
    fs_clear();
    g_now = 10000000ull;
    g_clock_step_per_pkt = 0;
    g_live = 0; g_armed = 0; g_started = 0; g_probe = 0;
    g_scan_only = 0; g_scan_only_t0 = 0; g_scan_state = 0; g_scan_done = 0;
    g_mvfg = 0; g_gvwide = 0; g_gvwide_fg = 0; g_zfg = 0; g_mvsearch = 0; g_gvscan = 0;
    g_search_locked = 0; g_mv_done = 0; g_search_slow = 0; g_cam_only_scan = 0;
    g_camcb = 0; g_cammv = 0; g_egomo = 0; g_probe_diag = 0; g_probe_idle = 0; g_scan_blocked = 0;
    memset(&P, 0, sizeof(P));
    memset(&Z, 0, sizeof(Z));
    memset(&V, 0, sizeof(V));
    memset(&R, 0, sizeof(R));
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban));
    memset(g_mvw, 0, sizeof(g_mvw));
    g_mvw_ndead = 0; g_mvw_gaveup = 0; g_mvw_repick = 0; g_mvw_next_req = 0;
    g_gvc_game_n = 0; g_sum_cmax = 0; g_sum_said = 0; g_scan_walk_us = 0;
}

static void test_b1_silent_sole_rescan(void) {
    reset_env();
    g_zfg = 1; g_mvfg = 1; g_gvwide = 1; g_gvwide_fg = 1; g_mvsearch = 1; g_gvscan = 1;
    Z.ok = 1; Z.w = 1920u; Z.h = 1080u; Z.d.fmt = 3u; Z.addr = 0x8b24f0000ull;
    P.scans = 10u;
    P.t_scan = g_now;

    /* Sole eligible candidate 08bad88000 (960x540, wdraws=20, wscan=10) currently under trial */
    g_mvc_n = 1;
    g_mvc[0].base = 0x8bad88000ull;
    g_mvc[0].d.fmt = 5u; g_mvc[0].d.num = 7u; g_mvc[0].d.pitch = 1024u; g_mvc[0].d.alloc_h = 544u; g_mvc[0].d.tile = 14u;
    g_mvc[0].cap = g_mvc[0].d;
    g_mvc[0].w = 960u; g_mvc[0].h = 540u; g_mvc[0].score = 70;
    g_mvc[0].wdraws = 20u; g_mvc[0].fdraws = 1328u; g_mvc[0].wscan = 10u; g_mvc[0].fscan = 10u;

    V.ok = 1; V.wide = 1; V.addr = 0x8bad88000ull; V.w = 960u; V.h = 540u;
    V.d = g_mvc[0].d; V.hyp = 2; V.nhyp = 8; strcpy(V.dec.name, "px");
    V.id = 0; V.want_scan = 0;
    mvw_set_hyp(V.addr, 2);

    /* Without silent report: probe_tick at +5 s does NOT arm a scan (waits ZFG_REFRESH_US = 120 s) */
    g_now += 5000000ull;
    probe_tick();
    ASSERT(g_scan_state == 0);

    /* Report #1: silent while drawn (why == 4), sole candidate -> strike 1, V.want_scan = 1 */
    gv_mvfg_fail_why(4u);
    mvw_invalid();
    ASSERT(V.ok == 1 && V.lost == 0 && V.want_scan == 1);
    ASSERT(g_mvw[mvw_slot(V.addr)].sil == 1u);

    /* probe_tick at +2.1 s MUST arm a fresh scan (SEARCH rescan pause = 2 s, NOT 120 s!) */
    P.t_scan = g_now;
    g_now += 2100000ull;
    probe_tick();
    ASSERT(g_scan_state == 1);

    /* Simulate Scan #11 completing and seeing writes to 08bad88000 again */
    g_scan_state = 0;
    P.scans = 11u;
    g_mvc[0].wscan = 11u; g_mvc[0].fscan = 11u;
    V.want_scan = 0; /* cleared by mvfg_pick_wide on same target */

    /* Report #2: strike 2, V.want_scan = 1 -> probe_tick wakes in +2.1 s */
    gv_mvfg_fail_why(4u);
    mvw_invalid();
    ASSERT(V.ok == 1 && V.want_scan == 1 && g_mvw[mvw_slot(V.addr)].sil == 2u);
    P.t_scan = g_now;
    g_now += 2100000ull;
    probe_tick();
    ASSERT(g_scan_state == 1);

    /* Simulate Scan #12 seeing writes again */
    g_scan_state = 0;
    P.scans = 12u;
    g_mvc[0].wscan = 12u; g_mvc[0].fscan = 12u;
    V.want_scan = 0;

    /* Report #3: strike 3 -> SILENT x3 sets candidate aside (V.ok=0, banned 60s, hyp=2 kept!) */
    gv_mvfg_fail_why(4u);
    mvw_invalid();
    ASSERT(V.ok == 0 && V.lost == 1u);
    ASSERT(mvw_banned(0x8bad88000ull, g_now) == 1);
    ASSERT(mvw_hyp(0x8bad88000ull) == 2);
    ASSERT(!mvw_dead(0x8bad88000ull));

    /* Safety 1: when !drawn (menu / T#-only with wscan=0) -> V.want_scan stays 0, sil resets to 0 */
    reset_env();
    g_zfg = 1; g_mvfg = 1; g_gvwide = 1; g_gvwide_fg = 1; g_mvsearch = 1; g_gvscan = 1;
    Z.ok = 1; Z.w = 1920u; Z.h = 1080u; Z.d.fmt = 3u;
    P.scans = 10u; P.t_scan = g_now;
    g_mvc_n = 1;
    g_mvc[0].base = 0x8bad88000ull; g_mvc[0].wdraws = 0u; g_mvc[0].wscan = 0u; g_mvc[0].fdraws = 1328u;
    V.ok = 1; V.wide = 1; V.addr = 0x8bad88000ull; V.id = 0; V.want_scan = 0;
    gv_mvfg_fail_why(4u);
    mvw_invalid();
    ASSERT(V.ok == 1 && V.want_scan == 0 && g_mvw[mvw_slot(V.addr)].sil == 0u);
    g_now += 5000000ull;
    probe_tick();
    ASSERT(g_scan_state == 0);

    /* Safety 2: identified target (V.id == 1) never wakes probe_tick early even if V.want_scan were set */
    V.id = 1; V.want_scan = 1;
    g_now += 5000000ull;
    probe_tick();
    ASSERT(g_scan_state == 0);

    printf("B1 OK: silent sole candidate rescans in 2 s -> SILENT x3 in 3 scans (< 15 s); !drawn & V.id=1 guards intact\n");
}

static uint32_t g_alloc_calls = 0;
static void *forbid_alloc(size_t len, size_t align, int type) {
    (void)len; (void)align; (void)type; g_alloc_calls++; return NULL;
}

static void run_scan_frame(uint32_t *dcb, uint32_t ndw) {
    void *dcbs[1] = { dcb };
    uint32_t szs[1] = { ndw * 4u };
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    ASSERT(gv_rewrite(1, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1) == 0);
    gv_frame_end();
}

static void test_d1_scan_only_waits_for_gameplay(void) {
    reset_env();
    strcpy(g_cur_title, "CUSA16596");
    strcpy(g_cur_ver, "01.61");
    size_t arena_sz = 16u << 20;
    /* Map arena via host VQ stub so sceKernelVirtualQuery reports it readable */
    void *mapped = NULL;
    ASSERT(sceKernelMapFlexibleMemory(&mapped, arena_sz, 0x33, 0) == 0);
    uint8_t *base = (uint8_t *)mapped;
    uint32_t *menu_dcb = (uint32_t *)base;
    uint32_t *game_dcb = (uint32_t *)(base + (1u << 20));
    uint64_t vel_va = (uint64_t)(uintptr_t)(base + (2u << 20));
    uint64_t z_va   = (uint64_t)(uintptr_t)(base + (6u << 20));
    uint32_t menu_ndw = build_dcb(menu_dcb, 2u, vel_va, z_va);     /* 2-draw splash/menu */
    uint32_t game_ndw = build_dcb(game_dcb, 200u, vel_va, z_va);   /* 200-draw gameplay */

    g_alloc_calls = 0;
    g_gv_alloc = forbid_alloc;
    gv_scan_only_start();
    ASSERT(gv_scan_only_on() == 1 && g_gv_alloc == NULL && g_live == 1);

    /* Simulate 60 seconds of 2-draw menu frames (stepping 1 s per tick) */
    for (int sec = 0; sec < 60; sec++) {
        if (g_scan_state == 1) run_scan_frame(menu_dcb, menu_ndw);
        gv_io_tick();
        /* No 4x retry amplification on splash/menu frames! */
        ASSERT(P.retries == 0u);
        ASSERT(gv_scan_only_on() == 1);
        g_now += 1000000ull;
    }
    /* Over 60 s of menus: backoff 2,2,2,2,4,8,16,20 -> ~8-9 scans (NOT 15 scans in 4.1 s!) */
    ASSERT(P.scans >= 6u && P.scans <= 12u);
    ASSERT(g_gvc_game_n == 0u && gv_scan_only_on() == 1);

    /* Gameplay starts at t = 60 s: advance up to 25 s so next scan catches 200-draw gameplay */
    uint32_t got_first_t = 0;
    for (int sec = 0; sec < 30 && gv_scan_only_on(); sec++) {
        if (g_scan_state == 1) run_scan_frame(game_dcb, game_ndw);
        gv_io_tick();
        if (g_gvc_game_n == 1u && !got_first_t) got_first_t = (uint32_t)sec;
        g_now += 1000000ull;
    }
    ASSERT(g_gvc_game_n == GV_SCAN_ONLY_GAMES);
    ASSERT(gv_scan_only_on() == 0 && g_scan_only == 2 && g_scan_done == 1 && g_live == 0);
    ASSERT(g_alloc_calls == 0u);
    printf("D1 OK: scan-only survived 60 s menu (%u total scans, 0 retries), caught gameplay and finished 2 game scans cleanly\n", P.scans);

    /* D2a: Permanent menu stops at 8 min (480 s) with <= 30 total scans */
    reset_env();
    gv_scan_only_start();
    for (int sec = 0; sec <= 500 && gv_scan_only_on(); sec++) {
        if (g_scan_state == 1) run_scan_frame(menu_dcb, menu_ndw);
        gv_io_tick();
        g_now += 1000000ull;
    }
    ASSERT(gv_scan_only_on() == 0 && g_scan_only == 2 && g_scan_done == 1 && g_gvc_game_n == 0u);
    ASSERT(P.scans >= 20u && P.scans <= 32u);
    printf("D2a OK: permanent 8-min menu stopped cleanly at cap with %u total scans (<= 32)\n", P.scans);

    /* D2b: Walk-CPU cap (1.0 s) stops scan-only immediately */
    reset_env();
    gv_scan_only_start();
    run_scan_frame(menu_dcb, menu_ndw);
    __atomic_store_n(&g_scan_walk_us, GV_SCAN_ONLY_MAX_CPU, __ATOMIC_RELAXED);
    gv_io_tick();
    ASSERT(gv_scan_only_on() == 0 && g_scan_only == 2 && g_scan_done == 1);
    printf("D2b OK: 1.0 s walk-CPU cap stopped scan-only immediately\n");

    sceKernelMunmap(mapped, arena_sz);
}

int main(void) {
    test_b1_silent_sole_rescan();
    test_d1_scan_only_waits_for_gameplay();
    printf("test_gvstall: ALL TESTS PASSED\n");
    return 0;
}
"""


def find_toolchain():
    cfg_p = ROOT / "config.json"
    if (sys.platform == "win32" or "--lli" in sys.argv) and cfg_p.exists():
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        llvm = pathlib.Path(cfg["llvm_bin"])
        return ("win_lli", str(llvm / "clang.exe"), str(llvm / "lli.exe"))
    for c in ("clang", "gcc", "cc"):
        p = shutil.which(c)
        if p:
            return ("native_cc", p, None)
    raise RuntimeError("no host C compiler found")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "Common.h").write_text(COMMON_H, encoding="utf-8")
    drv = OUT / "gvstall_drv.c"
    drv.write_text(PREAMBLE + "\n" + TEST_BODY, encoding="utf-8")
    mode, cc, lli = find_toolchain()
    if mode == "win_lli":
        bc = OUT / "gvstall_drv.bc"
        subprocess.run(
            [cc, "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w", "-DGV_FIT=1",
             "-I", str(OUT), "-I", str(SRC), "-I", str(ROOT / "overlay"),
             "-emit-llvm", "-c", str(drv), "-o", str(bc)],
            check=True,
        )
        r = subprocess.run([lli, "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    else:
        exe = OUT / "gvstall_drv"
        subprocess.run(
            [cc, "-O1", "-fno-builtin", "-w", "-DGV_FIT=1", "-I", str(OUT), "-I", str(SRC), "-I", str(ROOT / "overlay"),
             str(drv), "-o", str(exe)],
            check=True,
        )
        r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.stdout:
        print(r.stdout, end="")
    if r.returncode != 0:
        if r.stderr:
            print(r.stderr, file=sys.stderr, end="")
        sys.exit(r.returncode)


if __name__ == "__main__":
    main()
