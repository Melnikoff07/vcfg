#!/usr/bin/env python3
"""gvtrust: recent-check quality gate for game-vector trust and gvcache session re-confirmation.

Compiles the real gv.h + gv.c slices (gv_wide, gvfit, gvcache, depthfix, depth_fg/mv_fg) together with
the real canvas_live.h (canvas_build + canvas_harvest) via clang -> lli and verifies:
 1. 26 good / 28 bad (CUSA18723 session 1 '-uv') + 4 good: never trusted, never confirmed to gvcache,
    no-vector tier makes every middle frame, and drops at 30 bad (> 25% bad) advancing to the next decode.
 2. Clean decode (30 good / 0 bad, and 30 good / 4 bad): trusted on the exact 30th good check (as fast
    as before); early noise (12 bad) ages out of the 40-check window once 32 clean good checks arrive.
 3. Cached decode (gvcache fails 0):
    (#81) starts in the shadow, trusted on the 30th clean good check; a CUSA18723-like 26g/28b entry never
    makes a frame and drops at 30 bad (gvcache fails 1); 15 bad in a row keep a right entry in the shadow;
    a 'gvcache 1' file is not used.
"""
import importlib.util
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "build" / "tests" / "gvtrust"


def load_kv():
    spec = importlib.util.spec_from_file_location("test_keepvec", HERE / "test_keepvec.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


KV = load_kv()

# Reuse the real gv.c + canvas_live.h driver preamble from test_keepvec.py up to int main(void)
DRIVER_PRE = KV.TEST_MAIN[: KV.TEST_MAIN.index("int main(void)")]

TEST_BODY = r"""
/* Helper: build & harvest one frame with explicit stats (moving=1 -> e0=0.04 so gvw_moving=1, else still) */
static void run_frame_ex(int res, int moving, float reset)
{
    sim_now += 33333u;
    fill_plausible_depth();
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920u, 8u, seq % 4u, seq, 33333u, 1, 1, 15u, tail);
    ASSERT(n > 0u);
    volatile uint64_t *ts = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    uint64_t base = 1000000ull * seq;
    for (uint32_t i = 0; i <= CV_COUNT; i++) ts[i] = base + 100u * i;
    ts[CV_COUNT + 1u] = ts[CV_WAIT_PASS] + 10u;
    float *st = (float *)(g_work + CV_GMV_STATS_OFFSET);
    memset(st, 0, CV_GMV_STATS_BYTES);
    for (uint32_t j = 0; j < 64u; j++) {
        if (res > 0) {
            st[4u * j + 0u] = 0.02f; st[4u * j + 1u] = 0.10f; st[4u * j + 2u] = 4.0f; st[4u * j + 3u] = 0.5f;
            st[256u + 4u * j + 2u] = 0.01f * (float)(j & 7u); st[256u + 4u * j + 3u] = 0.01f;
        } else if (res < 0) {
            st[4u * j + 0u] = 0.12f; st[4u * j + 1u] = 0.10f; st[4u * j + 2u] = 4.0f; st[4u * j + 3u] = 0.5f;
            st[256u + 4u * j + 2u] = 0.02f * (float)(j & 7u); st[256u + 4u * j + 3u] = 0.02f;
        } else {
            /* no evidence (mag < 0.5 px); vary raw slightly so canvas_mv_raw_silent is 0 */
            st[4u * j + 0u] = moving ? 0.04f : 0.002f;
            st[4u * j + 1u] = moving ? 0.04f : 0.002f;
            st[4u * j + 2u] = 0.0f;
            st[4u * j + 3u] = 0.5f;
            st[256u + 4u * j + 2u] = 1e-4f * (float)(j & 3u);
            st[256u + 4u * j + 3u] = 0.0f;
        }
    }
    *(float *)(g_work + CV_RESET_OFFSET) = reset;
    *cv_label = seq;
    canvas_harvest();
    seq++;
    io_tick();
}

static void reset_gvtrust(const char *ver, int wide_hyp)
{
    g_gvc_vbad = 0;
    g_tr_hist = 0;
    g_tr_inf = 0;
    g_tr_gen = 0xffffffffu;
    g_tr_good0 = 0;
    g_tr_inf0 = 0;
    g_tr_ok = 0;
    cv_mv_sgood = 0;
    cv_mv_sbad = 0;
    reset_session(ver, wide_hyp);
}

int main(void)
{
    tail[0] = PKT3(0x10, 63, 0);

    /* =========================================================================
       1. CUSA18723 26 good / 28 bad (+ 4 good) case: NOT trusted, NOT cached,
          no-vector tier makes every frame, dropped at 30 bad (> 25% bad).
       ========================================================================= */
    fs_reset();
    reset_gvtrust("01.24", 0);
    strcpy(g_title, "CUSA18723"); strcpy(g_title_id, "CUSA18723");
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    ASSERT(V.ok && V.wide && V.hyp == 0 && !gv_mvfg_trusted(V.gen));

    /* 26 good + 28 bad + 36 no-evidence interleaved (never >= 15 bad in a row) */
    for (int i = 0; i < 13; i++) {
        run_frame_ex(1, 1, 0.f);
        run_frame_ex(1, 1, 0.f);
        run_frame_ex(-1, 1, 0.f);
        run_frame_ex(-1, 1, 0.f);
        if (i < 12) {
            run_frame_ex(0, 0, 0.f);
            run_frame_ex(0, 0, 0.f);
            run_frame_ex(0, 0, 0.f);
        }
    }
    /* +2 more bad -> 26 good, 28 bad, 36 none (exact CUSA18723 window counts) */
    run_frame_ex(-1, 1, 0.f);
    run_frame_ex(-1, 1, 0.f);
    ASSERT(V.ok && V.hyp == 0);
    ASSERT(!gv_mvfg_trusted(V.gen) && V.id == 0 && cv_mvn_used == 0u && !GC.vconf);

    /* +4 more good -> total 30 good, 28 bad: STILL NOT trusted and NOT cached! */
    for (int i = 0; i < 4; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(V.ok && V.hyp == 0);
    ASSERT(!gv_mvfg_trusted(V.gen) && V.id == 0 && cv_mvn_used == 0u && !GC.vconf);
    ASSERT(!fs_get("/data/bb_probe/gvcache-CUSA18723.txt"));

    /* +2 more bad -> 30 bad (>= 30 and 30*3 > 30): dropped in shadow, advances to decode 2 (hyp 1)! */
    run_frame_ex(-1, 1, 0.f);
    run_frame_ex(-1, 1, 0.f);
    ASSERT(V.ok && V.hyp == 1 && !gv_mvfg_trusted(V.gen) && cv_mvn_used == 0u);
    printf("1 CUSA18723 26g/28b (+4g -> 30g/28b): NOT trusted, NOT cached, 0 vector frames used; dropped at 30b -> hyp 1\n");

    /* =========================================================================
       2. Clean decode -> trusted on exact 30th good check (as fast as today);
          clean with minor noise (4 bad + 30 good = 11.8% <= 20%) -> trusted at 30th;
          early burst of 12 bad ages out of 40-check window after 32 clean good.
       ========================================================================= */
    fs_reset();
    reset_gvtrust("02.19", 1);
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    ASSERT(V.ok && !gv_mvfg_trusted(V.gen));
    for (int i = 0; i < 29; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(!gv_mvfg_trusted(V.gen) && cv_mvn_used == 0u);
    run_frame_ex(1, 1, 0.f);   /* 30th good check */
    ASSERT(gv_mvfg_trusted(V.gen) == 1 && V.id == 1 && GC.vconf == 1);
    run_frame_ex(1, 1, 0.f);
    ASSERT(cv_mvn_used >= 1u);

    /* 4 bad + 30 good (11.8% bad <= 20%): trusted on exact 30th good check */
    fs_reset();
    reset_gvtrust("02.19", 1);
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    for (int i = 0; i < 4; i++) run_frame_ex(-1, 1, 0.f);
    for (int i = 0; i < 29; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(!gv_mvfg_trusted(V.gen));
    run_frame_ex(1, 1, 0.f);
    ASSERT(gv_mvfg_trusted(V.gen) == 1 && V.id == 1);

    /* 10 bad + 1 good + 3 bad (13 bad total, < 15 in a row) then 29 good -> total 30 good, recent 40 = 30g/10b (25% -> not yet),
       +1 good -> 31g/9b (22.5% -> not yet), +1 good -> 32g/8b (20% -> trusted!) */
    fs_reset();
    reset_gvtrust("02.19", 1);
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    for (int i = 0; i < 10; i++) run_frame_ex(-1, 1, 0.f);
    run_frame_ex(1, 1, 0.f);
    for (int i = 0; i < 3; i++) run_frame_ex(-1, 1, 0.f);
    for (int i = 0; i < 29; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(!gv_mvfg_trusted(V.gen));   /* recent 40 = 30g/10b (25% bad > 20%) */
    run_frame_ex(1, 1, 0.f);
    ASSERT(!gv_mvfg_trusted(V.gen));   /* recent 40 = 31g/9b (22.5% bad > 20%) */
    run_frame_ex(1, 1, 0.f);
    ASSERT(gv_mvfg_trusted(V.gen) == 1 && V.id == 1);   /* recent 40 = 32g/8b (20% bad <= 20%) */
    printf("2 clean cases: 30g/0b and 30g/4b trusted on exact 30th good check; 13 early bads age out at 32g/8b\n");

    /* =========================================================================
       3. Cached decode (#81): a 'gvcache 2' entry starts in the shadow and is
          trusted under the same rule as a found target (30 good, <= 20% bad);
          the search is skipped and a bad streak does not drop it.
       ========================================================================= */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_gvtrust("02.19", 0);
    io_tick();
    arm_z_direct();
    ASSERT(V.ok && V.seeded == 1 && !gv_mvfg_trusted(V.gen));
    for (int i = 0; i < 29; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(!gv_mvfg_trusted(V.gen) && cv_mvn_used == 0u);
    run_frame_ex(1, 1, 0.f);
    ASSERT(gv_mvfg_trusted(V.gen) == 1 && V.id == 1 && V.seeded == 1);
    run_frame_ex(1, 1, 0.f);
    ASSERT(cv_mvn_used >= 1u);
    printf("3a cached 'gvcache 2' entry: shadow first, trusted on the 30th clean good check\n");

    /* CUSA18723 (#81): a seeded '-uv' entry with 26 good / 28 bad never makes a frame, drops at 30 bad, counted */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_gvtrust("02.19", 0);
    io_tick();
    arm_z_direct();
    g_gvc_game_n++;
    ASSERT(V.ok && V.seeded == 1 && !gv_mvfg_trusted(V.gen));
    for (int i = 0; i < 13; i++) {
        run_frame_ex(1, 1, 0.f);
        run_frame_ex(1, 1, 0.f);
        run_frame_ex(-1, 1, 0.f);
        run_frame_ex(-1, 1, 0.f);
        if (i < 12) for (int k = 0; k < 3; k++) run_frame_ex(0, 0, 0.f);
    }
    run_frame_ex(-1, 1, 0.f);
    run_frame_ex(-1, 1, 0.f);
    for (int i = 0; i < 4; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(V.ok && V.seeded == 1 && !gv_mvfg_trusted(V.gen) && cv_mvn_used == 0u);
    run_frame_ex(-1, 1, 0.f);
    run_frame_ex(-1, 1, 0.f);
    ASSERT(!(V.ok && V.seeded) && cv_mvn_used == 0u && GC.fails == 1u && strstr(fs_get(FCACHE), "fails 1\n") != 0);
    printf("3b CUSA18723 seeded '-uv' 30g/28b: never trusted, 0 vector frames, dropped at 30 bad, gvcache fails 1\n");

    /* CUSA13323: 15 bad in a row on a right cached entry keep it in the shadow; trusted once 8 of 40 recent are bad */
    fs_reset();
    fs_put(FCACHE, CACHE_F0);
    reset_gvtrust("02.19", 0);
    io_tick();
    arm_z_direct();
    g_gvc_game_n++;
    for (int i = 0; i < 15; i++) run_frame_ex(-1, 1, 0.f);
    ASSERT(V.ok && V.seeded == 1 && !gv_mvfg_trusted(V.gen) && GC.fails == 0u && cv_mvn_used == 0u);
    for (int i = 0; i < 31; i++) run_frame_ex(1, 1, 0.f);
    ASSERT(!gv_mvfg_trusted(V.gen));
    run_frame_ex(1, 1, 0.f);
    ASSERT(gv_mvfg_trusted(V.gen) == 1 && V.ok && V.seeded == 1);
    printf("3c cached entry + 15 bad in a row: kept in the shadow, trusted at 32g/8b\n");
    {
        static char old[4096];
        ASSERT(strlen(CACHE_F0) < sizeof(old) && !strncmp(CACHE_F0, "gvcache 2", 9));
        strcpy(old, CACHE_F0);
        old[8] = '1';
        fs_reset();
        fs_put(FCACHE, old);
        reset_gvtrust("02.19", 0);
        io_tick();
        ASSERT(!V.seeded && !GC.v.ok);
        printf("3d 'gvcache 1' file of an older build: not used\n");
    }

    printf("test_gvtrust: ALL 3 SUITES PASSED\n");
    return 0;
}
"""


def main() -> None:
    decls = KV.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = KV.between("#define PD_DIR", "static const char *pdz_name")
    wide = KV.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    gv_dfg = KV.between("// ---- depth_fg:", "void gv_scan_gate")
    gv_mfg = KV.between("int gv_mvfg_target(", "int gv_scan_only_on(")
    gvc_blk = KV.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    dfix = KV.between("// ---- depthfix:", "// ---- depthfix end")
    fg_tbl = KV.DESC[
        KV.DESC.index("static uint64_t g_scan_lin_lo") : KV.DESC.index("static inline void fill_pcopy8_table")
    ]
    funcs = (
        KV.fn("mk_t_target")
        + KV.fn("mv_score")
        + KV.fn("mv_collect")
        + wide
        + KV.fn("mvfg_pick")
        + KV.fn("mvw_target")
    )
    body = (
        KV.macro("PKT3")
        + KV.HARNESS
        + fg_tbl
        + KV.macro("PASS_BARRIER")
        + KV.macro("SET_PASS")
        + decls
        + pstruct
        + funcs
        + gv_dfg
        + gv_mfg
        + gvc_blk
        + dfix
        + DRIVER_PRE
        + TEST_BODY
    )
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "gvtrust.c", OUT / "gvtrust.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run(
        [
            str(KV.LLVM / "clang.exe"),
            "--target=x86_64-pc-windows-msvc",
            "-O0",
            "-fno-builtin",
            "-w",
            "-I",
            str(KV.SRC),
            "-emit-llvm",
            "-c",
            str(src),
            "-o",
            str(bc),
        ],
        check=True,
    )
    r = subprocess.run([str(KV.LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if not line.startswith("  lg:"):
            print(line)
    if r.returncode != 0:
        if r.stderr:
            print(r.stderr[-3000:], file=sys.stderr)
        raise SystemExit(f"test_gvtrust failed with exit {r.returncode}")


if __name__ == "__main__":
    main()
