#!/usr/bin/env python3
"""Canvas (ngfg) memory at frame 120: the CANVAS LOWMEM / CANVAS FORMAT refusals of safe_try_activate.

The canvas takes all of its DirectMemory late (late_alloc: nothing in plugin_load), at frame 120:
one 1080p scanout buffer (8 MB, 2 MB aligned) + the canvas pool (CV_POOL_BYTES) + control + base.
Runs the real allocator hooks (debug_hooks.h) and safe_try_activate (main.c) on the simulated kernel of
test_lowmem_valve.py, with g_canvas_mode = 1 and the real canvas constants.

1. CUSA05571 (canvas boot reserve): a game that sizes its arena from sceKernelAvailableDirectMemorySize over the whole
   pool is told about the whole canvas budget (CV_BOOT_RESERVE), not only the 8 MB of one display buffer; that reserve
   alone does not mark the memory tight, so frame 120 sets up the canvas from the memory the game left free.
2. Unchanged: other titles in canvas mode and CUSA05571 outside canvas mode keep the 8 MB reserve and g_mem_tight.
3. CUSA05571: a real shortage after the reserve (arena shave) still refuses with CANVAS LOWMEM.
4. Real boot traces (tools/tests/real_traces.json) in canvas mode: CUSA13323 and CUSA10249 on the base PS4 leave far
   less DirectMemory than the canvas needs; the CUSA11456 base PS4 trace (same family, same pool size) is not tight and
   keeps the canvas. CUSA10249 (2_10_10_10 scanout) is tight like the 8888 case: with canvas_10bit listing it the
   format passes and it refuses with CANVAS LOWMEM (no classic fallback, variant B); with no canvas_10bit file or
   '0' it stays refused (CANVAS FORMAT). A real CUSA10249 start is classic from plugin_load (cv_classic_title, see 6).
5. Memory tight at frame 120 in canvas mode still refuses with CANVAS LOWMEM (no generic classic fallback: review of
   6b3fe7b, variant B). CUSA13323 started classic (see 6) gets on its base PS4 trace what 2.36 had on the console
   (arena shave 0x800000, "activated at frame 120 (base=15, extra=1)", work memory garlic): one generated-frame buffer
   from the 8 MB late reserve, work + base in DirectMemory, no canvas pool.
6. CUSA13323 (exact title id): classic from plugin_load on (cv_classic_title), so the whole start is the
   2.36 one (virtual flip queue, GV, shave14 decision, profile M2-R2-P3-T0-F30). The 2.36 profile and the arena-shave
   rule of the family are locked here too. Other titles keep the canvas.
7. canvas_10bit (canvas_live.h): a 2_10_10_10 scanout (dfmt 9) is opt-in (file /data/bb_probe/canvas_10bit, no
   default title), only 0x88000000 at 1920x1080 on the base PS4 (not HDR10 PQ); dfmt 10 as before.
Prints the measured free memory.
"""
import importlib.util
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
_spec = importlib.util.spec_from_file_location("lowmem_valve_src", ROOT / "tools" / "tests" / "test_lowmem_valve.py")
lv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lv)
PLAN_H = (ROOT / "classic" / "source" / "canvas_plan.h").read_text(encoding="utf-8")
LIVE_H = (ROOT / "classic" / "source" / "canvas_live.h").read_text(encoding="utf-8")
TRACES = json.loads((ROOT / "tools" / "tests" / "real_traces.json").read_text(encoding="utf-8"))


def define(src: str, name: str) -> str:
    m = re.search(r"#define %s (\S+)" % name, src)
    assert m, name
    return m.group(1)


CV_POOL = define(PLAN_H, "CV_POOL_BYTES")
CV_CTL = define(LIVE_H, "CV_CTL_BYTES")
CV_LIMIT = re.search(r"#define CV_LIMIT (\(.*?\))", LIVE_H).group(1)
RESET_SHAVE = lv.extract_between(lv.TESTS_MAIN_C, "static void reset_shave_state(void)", "static void setup_early_buffers_top_first(void)")

PRE = f"""
static int g_canvas_mode = 1, g_is_neo;
static unsigned g_t_dfmt = 10;
static int canvas_release_blocked(void) {{ return 0; }}
static void canvas_forget_pool(void) {{}}
#define CV_POOL_BYTES {CV_POOL}
#define CV_CTL_BYTES {CV_CTL}
#define CV_LIMIT {CV_LIMIT}
"""


def replay_c(tkey: str, flex: str) -> str:
    tr = next(t for t in TRACES if t["trace_key"] == tkey)
    out = [f"static void replay_{tkey}(void)", "{",
           f"    canvas_boot_reset({tr['dm_size']}ULL, \"{tr['title_id']}\");",
           f"    g_sim_flex_avail = {flex}u;",
           "    long id_phys[64]; size_t id_len[64];",
           "    memset(id_phys, 0, sizeof(id_phys)); memset(id_len, 0, sizeof(id_len));",
           "    g_own_alloc++;",
           "    { long lp = 0; void *lv = NULL; "
           f"ASSERT(raw_sceKernelAllocateDirectMemory(0, {tr['pre_occupied_low']}LL, {tr['pre_occupied_low']}ULL, 0x4000u, 0, &lp) == 0); "
           f"ASSERT(raw_sceKernelMapDirectMemory(&lv, {tr['pre_occupied_low']}ULL, 0x33, 0, lp, 0x4000u) == 0); }}",
           "    g_own_alloc--;"]
    for ev in tr["events"]:
        if ev["op"] == "release_id":
            rid = ev["id"]
            out.append(f"    if (id_len[{rid}]) {{ sceKernelReleaseDirectMemory(id_phys[{rid}], id_len[{rid}]); id_len[{rid}] = 0; }}")
        elif ev["op"] == "reg_buffers":
            out.append(f"    g_ngame = {ev['start'] + ev['num']}; g_game_idx_hi = {ev['start'] + ev['num']};")
        elif ev["op"] == "alloc" and ev["orig_ret"] == "0x0":
            aid = ev["id"]
            out.append("    {")
            out.append("        long p = 0; void *va = NULL;")
            out.append(f"        ASSERT(sceKernelAllocateDirectMemory({ev['s']}LL, {ev['e']}LL, {ev['len']}ULL, {ev['align']}ULL, {ev['type']}, &p) == 0);")
            out.append(f"        ASSERT(sceKernelMapDirectMemory(&va, {ev['len']}ULL, 0x33, 0, p, {ev['align']}ULL) == 0 && va != NULL);")
            out.append(f"        id_phys[{aid}] = p; id_len[{aid}] = {ev['len']}ULL;")
            out.append("    }")
    out.append("}")
    return "\n".join(out)


TESTS_C = r"""
static int g_replay_classic;   // 1: the boot runs as a cv_classic_title start (g_canvas_mode 0 from plugin_load)
static void canvas_boot_reset(size_t dm, const char *tid)
{
    sim_reset(dm);
    reset_shave_state();
    for (int i = 0; i < 15; i++) { g_title_id[i] = tid[i]; if (!tid[i]) break; }
    g_title_id[15] = 0;
    g_canvas_mode = !g_replay_classic;
    g_cv_boot_reserve_n = 0; g_cv_reserve_off = 0;
    g_cfg.audio_fix = strcmp(tid, "CUSA10249") == 0 ? 1 : 0;
    g_cfg.shave_mode = (strcmp(tid, "CUSA13323") == 0 || strcmp(tid, "CUSA11456") == 0) ? 2 : 0;   // cfg_apply_title_defaults (CUSA11456 family)
    g_t_dfmt = 10; g_is_neo = 0;
    g_cv_10bit = 0; g_cv_scanout_fmt = 0x80000000u;
    g_safe_done = 0; g_safe_active = 0; g_last_safe_refuse[0] = 0;
    g_pbuf = NULL; g_pcopy_avail = 0;
    g_bw = 1920; g_bh = 1080; g_pitch = 1920;
    g_fmt_supported = 1; g_ngame = 2; g_game_idx_hi = 2;
    memset(g_buf, 0, sizeof(g_buf));
    g_buf[0] = 0x100000000ULL;
    g_buf[1] = 0x100800000ULL;
    g_vo_slots = 1u; g_vo_log_n = 0; g_vo_fail_count = 0; g_vo_fail2_left = 0; g_vo_force_n3 = -1;
    g_vo_unreg_fail_slot = -1; g_og2 = 0;
}

// Canvas need at frame 120: one 2 MB-aligned 1080p scanout + pool + control + base.
static size_t canvas_need(void) { return 0x800000u + CV_POOL_BYTES + CV_CTL_BYTES + GPU_SZ_BASE; }

// The game sizes one arena from AvailableDirectMemorySize over the whole pool and takes all of it.
static size_t game_takes_available(void)
{
    off_t st = 0; size_t av = 0;
    ASSERT(sceKernelAvailableDirectMemorySize(0, (off_t)sceKernelGetDirectMemorySize(), 0x200000u, &st, &av) == 0);
    long p = 0; void *va = NULL;
    ASSERT(av > 0 && sceKernelAllocateDirectMemory(0, (long)sceKernelGetDirectMemorySize(), av, 0x200000u, 3, &p) == 0);
    ASSERT(sceKernelMapDirectMemory(&va, av, 0x33, 0, p, 0x200000u) == 0 && va != NULL);
    return av;
}

static int refused(const char *why) { return strcmp(g_last_safe_refuse, why) == 0; }

// Memory tight at frame 120 in canvas mode: refused, the canvas stays selected, nothing of ours is active.
static int lowmem_refused(void)
{
    return refused("CANVAS LOWMEM") && g_canvas_mode == 1 && g_safe_active == 0;
}

static void test_reserve_05571(void)
{
    // 1. CUSA05571 in canvas mode: the game is told about the whole canvas budget and leaves it free.
    canvas_boot_reset(0x40000000u, "CUSA05571");
    size_t av = game_takes_available();
    printf("CUSA05571 canvas: game sized its arena 0x%zx, free 0x%zx (2 MB blocks 0x%zx), canvas needs 0x%zx, tight %d\n",
           av, dm_avail(0x10000u), dm_avail(0x200000u), canvas_need(), g_mem_tight);
    ASSERT(g_mem_tight == 0);
    ASSERT(av == 0x40000000u - CV_BOOT_RESERVE);
    ASSERT(dm_avail(0x200000u) >= canvas_need());
    // a second query sees the 32 MB left: below reserve + 16 MB nothing is cut (as the 8 MB branch below 16 MB)
    off_t st = 0; size_t av2 = 1;
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &st, &av2) == 0 && av2 == CV_BOOT_RESERVE);
    ASSERT(g_mem_tight == 0);
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0);
    ASSERT(g_safe_active == 1 && g_mbuf_state == 1 && g_nbuf - g_mbase == 1);
    ASSERT(g_pre_work != NULL && g_pre_work_sz == CV_POOL_BYTES && g_pre_gpu != NULL);
    printf("CUSA05571 canvas: activated, free after the canvas 0x%zx (control 0x%x still to come)\n",
           dm_avail(0x10000u), CV_CTL_BYTES);
    ASSERT(dm_avail(0x10000u) >= CV_CTL_BYTES);

    // 3. a real shortage after the reserve (the game asks for more than is left -> arena shave) still refuses
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    long p = 0;
    g_flips = 60;   // a streaming allocation in game, before frame 120
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x2400000u, 0x200000u, 3, &p) == 0);
    printf("CUSA05571 canvas: game took 0x2400000 more with 0x%zx free -> shaves %d, tight %d\n",
           (size_t)CV_BOOT_RESERVE, g_shave_n, g_mem_tight);
    ASSERT(g_mem_tight == 1 && g_shave_n == 1);
    g_flips = 120;
    safe_try_activate(1u);
    ASSERT(lowmem_refused());
}

// Review 5 (5e81601) non-blockers: no cut after the frame-120 check, and no cut on small or fragmented ranges.
static void test_reserve_limits_05571(void)
{
    // a. after a canvas refusal (here FORMAT) the game is told the real free memory, not 0
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT"));
    off_t st = 0; size_t av = 0;
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &st, &av) == 0);
    printf("CUSA05571 canvas: after CANVAS FORMAT the game is told 0x%zx (free 0x%zx)\n", av, dm_avail(0x200000u));
    ASSERT(av == dm_avail(0x200000u) && av == CV_BOOT_RESERVE);
    // tight, but the full canvas fits DirectMemory (1 GB free against 0x1ff0000): the full canvas (lite / CANVAS
    // LOWMEM only where it does not fit), no cut once the check ran
    canvas_boot_reset(0x40000000u, "CUSA05571");
    g_mem_tight = 1;
    safe_try_activate(1u);
    ASSERT(g_canvas_mode == 1 && g_last_safe_refuse[0] == 0 && g_safe_active == 1);
    ASSERT(g_pre_work_sz == CV_POOL_BYTES && g_pre_gpu != NULL);
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &st, &av) == 0 && av == dm_avail(0x200000u));

    // b. fragmented: 2 x 20 MB free, largest block 20 MB < reserve + 16 MB -> nothing cut, not tight
    canvas_boot_reset(0x40000000u, "CUSA05571");
    long f0 = 0, f1 = 0, f2 = 0;
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1EC00000u, 0x200000u, 3, &f0) == 0);   // [0, 0x1ec00000)
    ASSERT(raw_sceKernelAllocateDirectMemory(0x20000000L, 0x40000000L, 0x1EC00000u, 0x200000u, 3, &f1) == 0);
    (void)f2;
    g_own_alloc--;
    ASSERT(dm_avail(0x200000u) == 0x1400000u);
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &st, &av) == 0 && av == 0x1400000u);
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x20000000L, 0x200000u, &st, &av) == 0 && av == 0x1400000u);
    ASSERT(g_mem_tight == 0 && g_cv_boot_reserve_n == 0);
    // c. exactly reserve + 16 MB in one block: cut to 16 MB; one 2 MB step less: not cut
    canvas_boot_reset(0x40000000u, "CUSA05571");
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x40000000L, 0x40000000u - CV_BOOT_RESERVE - 0x1000000u, 0x200000u, 3, &f2) == 0);
    g_own_alloc--;
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &st, &av) == 0 && av == 0x1000000u);
    long f3 = 0;
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x40000000L, 0x200000u, 0x200000u, 3, &f3) == 0);
    g_own_alloc--;
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &st, &av) == 0 &&
           av == CV_BOOT_RESERVE + 0x1000000u - 0x200000u);
    ASSERT(g_mem_tight == 0);
}

static void test_unchanged_elsewhere(void)
{
    // 2a. another title in canvas mode: 8 MB reserve, tight, CANVAS LOWMEM (as before)
    canvas_boot_reset(0x40000000u, "CUSA00411");
    size_t av = game_takes_available();
    ASSERT(av == 0x40000000u - 0x800000u && g_mem_tight == 1);
    safe_try_activate(1u);
    ASSERT(lowmem_refused());
    // 2c. canvas fits (not tight): canvas as before
    canvas_boot_reset(0x40000000u, "CUSA00411");
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_pre_work_sz == CV_POOL_BYTES && g_nbuf - g_mbase == 1);
    // 2b. CUSA05571 outside canvas mode: 8 MB reserve, tight (as before)
    canvas_boot_reset(0x40000000u, "CUSA05571");
    g_canvas_mode = 0;
    av = game_takes_available();
    ASSERT(av == 0x40000000u - 0x800000u && g_mem_tight == 1);
    g_canvas_mode = 1;
}

__REPLAYS__

// What 2.36 had on the console for CUSA13323: arena shave 0x800000, one generated-frame buffer at index 15
// (base=15, extra=1) from the 8 MB late reserve, work memory garlic (DirectMemory), no canvas pool.
static void assert_236_classic_13323(void)
{
    ASSERT(g_shave_n == 1 && total_shaved_bytes() == 0x800000u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_mbuf_state == 1);
    ASSERT(g_mbase == 15 && g_nbuf - g_mbase == 1 && g_nmid == 1 && g_pcopy_avail == 0);
    ASSERT(g_pre_work != NULL && g_pre_work_sz == WORK_SZ_8 && g_pre_work_phys >= 0 && g_work_garlic == 1);
    ASSERT(g_pre_gpu != NULL && g_pre_gpu_phys >= 0);
}

static void test_real_traces_canvas(void)
{
    replay_CUSA13323_0x13ca00000();
    printf("CUSA13323 base PS4 trace, canvas mode: free 0x%zx (2 MB blocks 0x%zx), ours 0x%zx, shaved %d (0x%zx), tight %d, canvas needs 0x%zx\n",
           dm_avail(0x10000u), dm_avail(0x200000u), g_pre_size, g_shave_n, total_shaved_bytes(), g_mem_tight, canvas_need());
    ASSERT(g_mem_tight == 1 && dm_avail(0x10000u) + g_pre_size < canvas_need());
    safe_try_activate(1u);
    ASSERT(lowmem_refused());   // a canvas start of CUSA13323 would refuse: hence cv_classic_title

    // classic from the start (cv_classic_title: CUSA13323 boots with g_canvas_mode = 0, as 2.36)
    replay_CUSA13323_0x13ca00000();
    g_canvas_mode = 0;
    printf("CUSA13323 base PS4 trace, classic: free 0x%zx, ours 0x%zx, shaved %d (0x%zx), tight %d\n",
           dm_avail(0x10000u), g_pre_size, g_shave_n, total_shaved_bytes(), g_mem_tight);
    safe_try_activate(1u);
    printf("CUSA13323 classic, frame 120: %s, base %d extra %d, work 0x%zx (phys %s), free after 0x%zx\n",
           g_last_safe_refuse[0] ? g_last_safe_refuse : "classic activated", g_mbase, g_nbuf - g_mbase, g_pre_work_sz,
           g_pre_work_phys >= 0 ? "DirectMemory" : "FlexibleMemory", dm_avail(0x10000u));
    assert_236_classic_13323();

    replay_CUSA11456_0x13ca00000();
    printf("CUSA11456 base PS4 trace, canvas mode: free 0x%zx (2 MB blocks 0x%zx), ours 0x%zx, shaved %d (0x%zx), tight %d, canvas needs 0x%zx\n",
           dm_avail(0x10000u), dm_avail(0x200000u), g_pre_size, g_shave_n, total_shaved_bytes(), g_mem_tight, canvas_need());
    // this trace leaves the canvas enough (not tight): canvas as before, so not in cv_classic_title
    ASSERT(g_mem_tight == 0 && dm_avail(0x200000u) >= canvas_need());
    safe_try_activate(1u);
    printf("CUSA11456 canvas mode, frame 120: %s\n", g_last_safe_refuse[0] ? g_last_safe_refuse : "canvas activated");
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_pre_work_sz == CV_POOL_BYTES && g_nbuf - g_mbase == 1);

    replay_CUSA10249_0x137200000();
    printf("CUSA10249 base PS4 trace, canvas mode: free 0x%zx (2 MB blocks 0x%zx), ours 0x%zx, shaved %d, tight %d, canvas needs 0x%zx\n",
           dm_avail(0x10000u), dm_avail(0x200000u), g_pre_size, g_shave_n, g_mem_tight, canvas_need());
    ASSERT(g_mem_tight == 1 && dm_avail(0x10000u) + g_pre_size < canvas_need());
    g_t_dfmt = 9; g_cv_scanout_fmt = 0x88000000u;   // scanout 0x88000000 (2_10_10_10) at frame 120
    g_cv_10bit = cv_10bit_decide("0\n", g_title_id);   // canvas_10bit '0': off for every title
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT"));
    ASSERT(g_canvas_mode == 1 && g_safe_active == 0);   // FORMAT is checked first
    g_safe_done = 0; g_last_safe_refuse[0] = 0; g_t_dfmt = 10;   // the same memory with an 8888 scanout
    safe_try_activate(1u);
    printf("CUSA10249 (8888 scanout) canvas mode, frame 120: %s\n", g_last_safe_refuse[0] ? g_last_safe_refuse : "canvas activated");
    ASSERT(lowmem_refused());   // no generic classic fallback (variant B)

    // no canvas_10bit file: off, CANVAS FORMAT as in 6b3fe7b
    replay_CUSA10249_0x137200000();
    g_t_dfmt = 9; g_cv_scanout_fmt = 0x88000000u;
    g_cv_10bit = cv_10bit_decide(NULL, g_title_id);
    ASSERT(g_cv_10bit == 0);
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT"));
    // the same trace with its real 2_10_10_10 scanout and canvas_10bit listing CUSA10249
    replay_CUSA10249_0x137200000();
    g_t_dfmt = 9; g_cv_scanout_fmt = 0x88000000u;
    g_cv_10bit = cv_10bit_decide("CUSA10249\n", g_title_id);
    ASSERT(g_cv_10bit == 1);
    safe_try_activate(1u);
    printf("CUSA10249 (2_10_10_10 scanout, canvas_10bit on) canvas mode, frame 120: %s, free 0x%zx, canvas needs 0x%zx "
           "(short by 0x%zx)\n", g_last_safe_refuse[0] ? g_last_safe_refuse : "canvas activated", dm_avail(0x10000u),
           canvas_need(), canvas_need() - dm_avail(0x10000u) - g_pre_size);
    ASSERT(!refused("CANVAS FORMAT"));
    ASSERT(lowmem_refused());                              // memory tight, as the 8888 scanout on the same memory
    ASSERT(g_pre_work_sz != CV_POOL_BYTES);                // the canvas never gets its pool here

    // classic from the start (cv_classic_title: CUSA10249 boots with g_canvas_mode = 0, as 2.36), 2_10_10_10 scanout
    g_replay_classic = 1;
    replay_CUSA10249_0x137200000();
    g_replay_classic = 0;
    g_t_dfmt = 9; g_cv_scanout_fmt = 0x88000000u;
    printf("CUSA10249 base PS4 trace, classic:free 0x%zx, ours 0x%zx, shaved %d (0x%zx), tight %d\n",
           dm_avail(0x10000u), g_pre_size, g_shave_n, total_shaved_bytes(), g_mem_tight);
    safe_try_activate(1u);
    printf("CUSA10249 classic, frame 120: %s, base %d extra %d, work 0x%zx (phys %s), free after 0x%zx\n",
           g_last_safe_refuse[0] ? g_last_safe_refuse : "classic activated", g_mbase, g_nbuf - g_mbase, g_pre_work_sz,
           g_pre_work_phys >= 0 ? "DirectMemory" : "FlexibleMemory", dm_avail(0x10000u));
    ASSERT(g_canvas_mode == 0 && !refused("CANVAS FORMAT"));
    // the boot as on the 2.36 console (trace-CUSA10249.prev.txt:108): arena shave 0x600000, memory tight. The 2.36 display
    // buffer came from plugin_load (early mbufs, prev.txt:13 / :20), which this replay does not run.
    ASSERT(g_shave_n == 1 && total_shaved_bytes() == 0x600000u && g_mem_tight == 1);
}

// canvas_10bit (canvas_live.h): the 2_10_10_10 scanout (dfmt 9) is opt-in, dfmt 10 as before.
static void test_tenbit(void)
{
    // the decision from /data/bb_probe/canvas_10bit (NULL: no file)
    ASSERT(cv_10bit_decide(NULL, "CUSA10249") == 0);       // no file: off for every title (no default title)
    ASSERT(cv_10bit_decide(NULL, "CUSA05571") == 0 && cv_10bit_decide(NULL, "") == 0);
    ASSERT(cv_10bit_decide("CUSA10249", "CUSA10249") == 1 && cv_10bit_decide("CUSA10249", "CUSA04529") == 0);
    ASSERT(cv_10bit_decide("CUSA10249", "CUSA102490") == 0 && cv_10bit_decide("CUSA10249", "CUSA1024") == 0);
    ASSERT(cv_10bit_decide("0", "CUSA10249") == 0 && cv_10bit_decide("0\n", "CUSA05571") == 0);
    ASSERT(cv_10bit_decide("", "CUSA05571") == 1 && cv_10bit_decide(" \r\n", "CUSA05571") == 1);   // empty file: all
    ASSERT(cv_10bit_decide("1", "CUSA05571") == 1 && cv_10bit_decide("*\n", "CUSA00411") == 1);
    ASSERT(cv_10bit_decide("CUSA05571 CUSA00411\n", "CUSA00411") == 1);
    ASSERT(cv_10bit_decide("CUSA05571,CUSA00411", "CUSA05571") == 1);
    ASSERT(cv_10bit_decide("CUSA05571\n", "CUSA10249") == 0);   // a list replaces the default
    ASSERT(cv_10bit_decide("CUSA055711", "CUSA05571") == 0 && cv_10bit_decide("CUSA0557", "CUSA05571") == 0);
    ASSERT(cv_10bit_decide("10", "CUSA05571") == 0);

    // the data-format gate (safe_try_activate and canvas_build_locked)
    g_cv_10bit = 0;
    ASSERT(cv_dfmt_ok(10u, 0x80000000u) && cv_dfmt_ok(10u, 0x80002200u) && !cv_dfmt_ok(9u, 0x88000000u) &&
           !cv_dfmt_ok(0u, 0u));
    g_cv_10bit = 1;
    ASSERT(cv_dfmt_ok(10u, 0x80000000u) && cv_dfmt_ok(9u, 0x88000000u) && !cv_dfmt_ok(0u, 0u) &&
           !cv_dfmt_ok(16u, 0x88000000u));
    // only 0x88000000: HDR10 PQ 0x88740000 (the net is trained on sRGB) and the rest of the 0x88 family stay refused
    ASSERT(!cv_dfmt_ok(9u, 0x88740000u) && !cv_dfmt_ok(9u, 0x88060000u) && !cv_dfmt_ok(9u, 0x88002200u) &&
           !cv_dfmt_ok(9u, 0u));
    g_cv_10bit = 0;

    // CUSA05571 memory (the canvas fits) with a 0x88000000 scanout: canvas when allowed
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9; g_cv_scanout_fmt = 0x88000000u; g_cv_10bit = 1;
    safe_try_activate(1u);
    printf("CUSA05571 canvas, 2_10_10_10 scanout, canvas_10bit on: %s\n", g_last_safe_refuse[0] ? g_last_safe_refuse : "canvas activated");
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_pre_work_sz == CV_POOL_BYTES && g_nbuf - g_mbase == 1);
    // the flag off: CANVAS FORMAT as before
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9; g_cv_scanout_fmt = 0x88000000u;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT") && g_safe_active == 0);
    // with the flag: HDR10 PQ, another 0x88 format, the PS4 Pro and 1280x720 stay refused
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9; g_cv_10bit = 1; g_cv_scanout_fmt = 0x88740000u;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT") && g_safe_active == 0);
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9; g_cv_10bit = 1; g_cv_scanout_fmt = 0x88060000u;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT") && g_safe_active == 0);
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9; g_cv_10bit = 1; g_cv_scanout_fmt = 0x88000000u; g_is_neo = 1;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT") && g_safe_active == 0);
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_t_dfmt = 9; g_cv_10bit = 1; g_cv_scanout_fmt = 0x88000000u; g_bw = 1280; g_bh = 720; g_pitch = 1280;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS FORMAT") && g_safe_active == 0);
    // dfmt 10 with the flag on: as with the flag off (the canvas)
    canvas_boot_reset(0x40000000u, "CUSA05571");
    game_takes_available();
    g_cv_10bit = 1;
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1 && g_pre_work_sz == CV_POOL_BYTES);
    g_cv_10bit = 0;
}

// cv_classic_title (debug_hooks.h), used by plugin_load: exact title ids only.
static void test_classic_titles(void)
{
    static const char *yes[] = { "CUSA13323", "CUSA10249" };
    static const char *no[] = { "CUSA11456", "CUSA08519", "CUSA05571", "CUSA00411", "CUSA04529", "CUSA102490", "CUSA1024",
                                "CUSA13324", "CUSA1145" };
    for (unsigned i = 0; i < sizeof(yes) / sizeof(yes[0]); i++) {
        canvas_boot_reset(0x40000000u, yes[i]);
        ASSERT(cv_classic_title() == 1);
    }
    for (unsigned i = 0; i < sizeof(no) / sizeof(no[0]); i++) {
        canvas_boot_reset(0x40000000u, no[i]);
        ASSERT(cv_classic_title() == 0);
    }
}

int main(void)
{
    test_unchanged_elsewhere();
    test_reserve_05571();
    test_reserve_limits_05571();
    test_real_traces_canvas();
    test_classic_titles();
    test_tenbit();
    printf("canvas lowmem: CUSA05571 boot reserve, unchanged titles, CUSA13323 / CUSA10249 classic start, real traces and "
           "canvas_10bit passed\n");
    return 0;
}
"""


def check_sources() -> None:
    """Source checks: the boot decision in plugin_load and the 2.36 profile / arena-shave rule of the CUSA11456 family."""
    main_c = lv.MAIN_C
    # netpool: classic unless /data/bb_probe/netpool lists the title (np_install; without netpool.h np_canvas stays 0)
    assert re.search(r"int np_canvas = 0;[^\n]*\n#ifdef VCFG_NETPOOL\n\s*if \(m == 8 && !g_bench_enabled\) np_canvas = "
                     r"np_install\(cv_classic_title\(\)\);\n#endif\n\s*g_canvas_mode = m == 8 && !g_bench_enabled && "
                     r"\(!cv_classic_title\(\) \|\| np_canvas\);", main_c), \
        "plugin_load must keep CUSA13323 on the classic path (cv_classic_title) unless netpool lists it"
    assert "canvas_lowmem_to_classic" not in main_c, "no generic classic fallback at frame 120 (variant B)"
    assert "g_canvas_mode && g_mem_tight) { safe_refuse" not in main_c, "tight alone decides nothing (litepool merge)"
    assert re.search(r'else if \(!g_cv_lite\) \{\s*g_cv_720 = 0;\s*safe_refuse\("CANVAS LOWMEM"\);\s*return;', main_c), \
        "neither the full nor the lite pool fits at frame 120: CANVAS LOWMEM"
    prof = re.search(r'if \(vcfg_in_family\(g_title_id, "CUSA11456"\)\) \{(.*?)\}', main_c, re.S)
    assert prof, "CUSA11456 family profile"
    body = re.sub(r"//[^\n]*", "", prof.group(1))
    for want in ("c->present_copy = 2;", "c->two_buffer = 0;", "c->shave_mode = 2;", "c->reg_mode = 2;",
                 "c->pace_order = 3;", "c->fps_lock = 30;"):
        assert want in body, f"2.36 profile of the CUSA11456 family lost: {want}"
    assert re.search(r'strcmp\(g_title_id, "CUSA13323"\) == 0 \|\| strcmp\(g_title_id, "CUSA11456"\) == 0\) &&', main_c), \
        "alloc_pbuf_history: no history buffer for CUSA13323 / CUSA11456 (2.36)"
    hooks = lv.HOOKS_H
    assert re.search(r'vcfg_in_family\(g_title_id, "CUSA11456"\) &&', hooks) and "Never roll back to shave_mode=0" in hooks, \
        "debug_hooks.h: the family never rolls back to shave_mode=0 (2.36)"
    # canvas_10bit: one gate (cv_dfmt_ok) in both places, the file read once in plugin_load, PQ tracked by RegisterBuffers
    assert re.search(r"g_canvas_mode && \(g_is_neo \|\| g_bw != 1920u \|\| g_bh != 1080u \|\| "
                     r"!cv_dfmt_ok\(g_t_dfmt, g_cv_scanout_fmt\)\)", main_c), "safe_try_activate: CANVAS FORMAT through cv_dfmt_ok"
    assert "g_t_dfmt != 10u" not in LIVE_H, "canvas_build_locked: no 8888-only check left"
    assert re.search(r"g_cv_10bit = cv_10bit_decide\(", main_c), "plugin_load: canvas_10bit decided once"
    assert re.search(r"g_cv_scanout_fmt = attr->format;", main_c), "RegisterBuffers: the scanout format recorded"
    # canvas_build_locked reads the format globals (written by RegisterBuffers on another thread) once, at the top, and
    # builds every check and the scene T# (A / B / mid / history) from that snapshot
    body = re.search(r"static uint32_t canvas_build_locked\(.*?\n\{\n(.*?)\n\}\n", LIVE_H, re.S)
    assert body, "canvas_build_locked"
    b = body.group(1)
    assert b.count("g_t_dfmt") == 1 and b.count("g_cv_scanout_fmt") == 1, "canvas_build_locked: one read of the format"
    first = b.split("\n", 2)
    assert "g_t_dfmt" in first[0] and "g_cv_scanout_fmt" in first[0], "canvas_build_locked: the snapshot is the first line"
    assert re.search(r"g_bh != 1080u \|\| !cv_dfmt_ok\(dfmt, sfmt\) \|\|", b), "canvas_build_locked: cv_dfmt_ok on the snapshot"
    assert "cv_last_dfmt != dfmt" in b and "cv_last_dfmt = dfmt;" in b
    assert not re.search(r"\bmake_t\(", b), "canvas_build_locked: scene T# from the snapshot (canvas_scene_texture), not make_t"
    assert b.count("canvas_scene_texture(") == 4


def main() -> None:
    out = ROOT / "build" / "tests"
    out.mkdir(parents=True, exist_ok=True)
    source = out / "test_canvas_lowmem.c"
    bitcode = out / "test_canvas_lowmem.bc"
    replays = (replay_c("CUSA13323_0x13ca00000", "0x2C00000") + "\n" + replay_c("CUSA11456_0x13ca00000", "0x2C00000") + "\n"
               + replay_c("CUSA10249_0x137200000", "0xE00000"))
    check_sources()
    tenbit = lv.extract_between(LIVE_H, "/* canvas_10bit:", "/* end canvas_10bit */")
    full_c = (
        lv.HARNESS_C + PRE + tenbit + lv.HOOKS_DECLS + "\n#ifndef CV_BOOT_RESERVE\n#define CV_BOOT_RESERVE 0x2000000u\n#endif\n"
        "#ifndef CV_RESERVE_OFF_FLAG\nstatic int g_cv_reserve_off;\n#endif\n"
        + lv.HOOKS_VMAP + "\n" + lv.MAIN_ALLOC_PART1 + "\n" + lv.HOOKS_CORE
        + "\n" + lv.HOOKS_VQUERY + "\n" + lv.MAIN_ALLOC_PART2 + "\n" + lv.MAIN_SAFE_ACTIVATE + "\n" + RESET_SHAVE
        + TESTS_C.replace("__REPLAYS__", replays)
    )
    full_c = re.sub(r"\b(0x[0-9a-fA-F]+)L\b", r"\1LL", full_c)
    full_c = re.sub(r"\b(\d+)L\b", r"\1LL", full_c)
    full_c = full_c.replace("unsigned long long", "uint64_t").replace("long long", "int64_t").replace("unsigned long", "uint64_t")
    full_c = re.sub(r"\blong\b", "int64_t", full_c)
    source.write_text(full_c, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-Wall", "-Wextra",
                    "-Wno-unused-function", "-Werror", "-fno-builtin", "-emit-llvm", "-c", str(source), "-o", str(bitcode)],
                   check=True)
    subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bitcode)], check=True)


if __name__ == "__main__":
    main()
