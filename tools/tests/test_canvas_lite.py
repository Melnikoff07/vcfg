#!/usr/bin/env python3
"""Lite canvas pool: the canvas where the full pool does not fit, with the same passes and weights.

Full canvas at frame 120: 2 MB-aligned 1080p scanout + CV_POOL_BYTES (scratch | weights | 1080p history | code | depth)
+ control + base, all DirectMemory. The lite layout (canvas_live.h CV_LITE_*) keeps the scratch and the depth buffers in
DirectMemory and moves the weights and the code (read-only for the GPU) into one FlexibleMemory block, as 2.36 kept g_gpu /
g_work there (alloc_flex_gpu). Two lite modes:
  1 history: the 1080p history stays (DirectMemory, after the depth buffers): same data as the full canvas;
  2 ring: no history; on a 3/4-buffer ring (2/3/4 with ring_auto) A is read from the game's previous buffer (v2.36
    pbuf_skip), retain_b is not dispatched; a frame whose ring does not rotate in turn is a cold frame (real B).
The lite pool is chosen only where the full canvas does not fit DirectMemory at frame 120 (memory tight or not);
history first, ring second (listed titles only), CANVAS LOWMEM when neither fits or FlexibleMemory is short (no
generic classic fallback, variant B e627cd5; CUSA13323 / CUSA10249 start classic from plugin_load).
Flag /data/bb_probe/canvas_720 (canvas_720_flag, default off): the generated frame on a 1280x720 linear surface
(scanout 4 MB instead of 8 MB), always with the lite layout (the 720p passes are in the FlexibleMemory code block).

Runs the real allocator hooks and safe_try_activate on the simulator of test_lowmem_valve.py (as test_canvas_lowmem.py),
then replays every boot trace of tools/tests/real_traces.json in canvas mode and prints the fit table (full / lite / 720).
"""
import importlib.util
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
_spec = importlib.util.spec_from_file_location("canvas_lowmem_src", ROOT / "tools" / "tests" / "test_canvas_lowmem.py")
lm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lm)
lv = lm.lv
PLAN_H = (ROOT / "classic" / "source" / "canvas_plan.h").read_text(encoding="utf-8")
LIVE_H = (ROOT / "classic" / "source" / "canvas_live.h").read_text(encoding="utf-8")
TRACES = json.loads((ROOT / "tools" / "tests" / "real_traces.json").read_text(encoding="utf-8"))

PLAN_DEFS = "\n".join(re.findall(r"^#define CV_[A-Z0-9_]+ \d+u$", PLAN_H, re.M))
LITE_DEFS = "\n".join(re.findall(r"^#define CV_(?:LITE|720|PCL)_[A-Z0-9_]+ .*$", LIVE_H, re.M))

PRE = f"""
static int g_canvas_mode = 1, g_is_neo;
static unsigned g_t_dfmt = 10;
static int canvas_release_blocked(void) {{ return 0; }}
static void canvas_forget_pool(void) {{}}
{PLAN_DEFS}
#define CV_CTL_BYTES {lm.CV_CTL}
#define CV_LIMIT {lm.CV_LIMIT}
#define CV_LITE 1
{LITE_DEFS}
static int g_cv_lite, g_cv_720, g_test_720, g_cv_ring_auto;
static void *g_cv_flex;
static int canvas_720_flag(void) {{ return g_test_720; }}
static int g_test_ring, g_test_ctl_ok = 1, g_test_ctl_n;
static int canvas_ring_listed(void) {{ return g_test_ring; }}   /* /data/bb_probe/canvas_ring lists the title */
static int canvas_ctl_alloc(void) {{ g_test_ctl_n++; return g_test_ctl_ok; }}   /* control block, with the pool */
static int g_test_pcl;   /* canvas_pcl_flag: /data/bb_probe/canvas_pcl and the title listed in mv_fg */
static int canvas_pcl_flag(void) {{ return g_test_pcl; }}
"""

HELPERS = lm.TESTS_C[:lm.TESTS_C.index("static void test_reserve_05571(void)")]

TESTS_C = HELPERS + r"""
extern int _flushall(void);
#define printf(...) (printf(__VA_ARGS__), _flushall())
static void lite_reset(size_t dm, const char *tid)
{
    canvas_boot_reset(dm, tid);
    g_cv_lite = 0; g_cv_720 = 0; g_cv_flex = NULL; g_test_720 = 0; g_test_pcl = 0;
    g_test_ring = 0; g_test_ctl_ok = 1; g_test_ctl_n = 0;
    g_pre_work = NULL; g_pre_work_sz = 0; g_pre_gpu = NULL; g_pre_mem = NULL; g_pre_size = 0;
    g_runtime_2buf = 0;
}

// The game holds everything but `left` bytes (one block at the top of the pool), memory marked tight or not.
static void game_leaves(size_t dm, size_t left, int tight)
{
    long p = 0;
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, (long)dm, dm - left, 0x200000u, 3, &p) == 0 && p == 0);
    g_own_alloc--;
    g_mem_tight = tight;
}

static size_t full_need(void) { return 0x800000u + CV_POOL_BYTES + CV_CTL_BYTES + GPU_SZ_BASE; }
static size_t lite_need(int mode, size_t scan)
{
    return scan + (mode == 1 ? CV_LITE_POOL_HIST : CV_LITE_POOL_RING) + CV_CTL_BYTES + GPU_SZ_BASE;
}

static size_t pcl_need(int mode, size_t scan)
{
    return scan + (mode == 3 ? CV_PCL_POOL_HY : CV_PCL_POOL_RING) + CV_CTL_BYTES + GPU_SZ_BASE;
}

static void test_sizes(void)
{
    printf("canvas sizes: full DirectMemory 0x%zx (%zu); lite history 0x%zx (%zu), lite ring 0x%zx (%zu); "
           "+ FlexibleMemory 0x%x (%u); 720p scanout 0x%x -> lite ring 720p 0x%zx (%zu)\n",
           full_need(), full_need(), lite_need(1, 0x800000u), lite_need(1, 0x800000u), lite_need(2, 0x800000u),
           lite_need(2, 0x800000u), CV_LITE_FLEX_BYTES, CV_LITE_FLEX_BYTES, CV_720_SURFACE,
           lite_need(2, 0x400000u), lite_need(2, 0x400000u));
    // the layout the runtime maps: scratch | weights | history | code | depth in the full pool
    ASSERT(CV_WEIGHT_OFFSET < CV_HISTORY_OFFSET && CV_HISTORY_OFFSET < CV_CODE_OFFSET && CV_CODE_OFFSET < CV_DEPTH_A_OFFSET);
    ASSERT(CV_WEIGHT_OFFSET + CV_WEIGHT_BYTES <= CV_HISTORY_OFFSET);
    ASSERT(CV_LITE_POOL_RING == CV_WEIGHT_OFFSET + (CV_POOL_BYTES - CV_DEPTH_A_OFFSET));
    ASSERT(CV_LITE_POOL_HIST == CV_LITE_POOL_RING + (CV_CODE_OFFSET - CV_HISTORY_OFFSET));
    ASSERT(CV_LITE_FLEX_BYTES >= (CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET) + CV_CODE_ALL_BYTES);
    ASSERT(CV_LITE_POOL_HIST + CV_LITE_FLEX_BYTES >= CV_POOL_BYTES - 0x10000u);   // nothing dropped, only moved
    ASSERT(CV_720_SURFACE >= 1280u * 720u * 4u && (CV_720_SURFACE & 0x7FFFu) == 0);
}

// 1. full canvas fits: unchanged (full pool, no FlexibleMemory block, 1080p scanout), with or without memory pressure
static void test_full_unchanged(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_cv_lite == 0 && g_cv_flex == NULL && g_cv_720 == 0);
    ASSERT(g_pre_work_sz == CV_POOL_BYTES && g_nbuf - g_mbase == 1);
    ASSERT(g_ext_attr.width == g_attr.width && g_ext_attr.height == g_attr.height);
    ASSERT(g_test_ctl_n == 1);   // the control block is allocated with the pool, not lazily

    // memory marked tight, but the full pool fits DirectMemory: full canvas (not lite, not CANVAS LOWMEM)
    lite_reset(0x40000000u, "CUSA24705");
    g_mem_tight = 1;
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_cv_lite == 0 && g_cv_flex == NULL && g_pre_work_sz == CV_POOL_BYTES);
}

// 2. tight, 2 game buffers: lite with history when it fits, else CANVAS LOWMEM
static void test_tight_history(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    size_t flex0 = g_sim_flex_avail;
    game_leaves(0x40000000u, lite_need(1, 0x800000u) + 0x200000u, 1);
    safe_try_activate(1u);
    printf("tight, 2 buffers, 0x%zx free: %s, lite %d, pool 0x%zx, flex block %p (flex 0x%zx -> 0x%zx)\n",
           lite_need(1, 0x800000u) + 0x200000u, g_last_safe_refuse[0] ? g_last_safe_refuse : "activated", g_cv_lite,
           g_pre_work_sz, g_cv_flex, flex0, g_sim_flex_avail);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_cv_lite == 1 && g_pre_work_sz == CV_LITE_POOL_HIST && g_pre_work_phys >= 0 && g_work_garlic == 1);
    ASSERT(g_cv_flex != NULL && flex0 - g_sim_flex_avail >= CV_LITE_FLEX_BYTES);

    lite_reset(0x40000000u, "CUSA00411");
    game_leaves(0x40000000u, lite_need(1, 0x800000u) - 0x200000u, 1);
    safe_try_activate(1u);
    ASSERT(lowmem_refused() && g_cv_lite == 0 && g_cv_flex == NULL);   // 2 buffers: no ring, history does not fit
}

// 3. tight, 3 game buffers, less memory: lite ring (no history)
static void test_tight_ring(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    game_leaves(0x40000000u, lite_need(2, 0x800000u) + 0x600000u, 1);
    safe_try_activate(1u);
    ASSERT(lowmem_refused() && g_cv_lite == 0 && g_cv_flex == NULL);   // ring: listed titles only (default none)

    lite_reset(0x40000000u, "CUSA00411");
    g_test_ring = 1;
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    game_leaves(0x40000000u, lite_need(2, 0x800000u) + 0x600000u, 1);
    safe_try_activate(1u);
    printf("tight, 3 buffers, 0x%zx free: %s, lite %d, pool 0x%zx\n", lite_need(2, 0x800000u) + 0x600000u,
           g_last_safe_refuse[0] ? g_last_safe_refuse : "activated", g_cv_lite, g_pre_work_sz);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_cv_lite == 2 && g_pre_work_sz == CV_LITE_POOL_RING && g_cv_flex != NULL);

    // the same ring detected as a 2-buffer ring at runtime: no ring mode -> CANVAS LOWMEM
    lite_reset(0x40000000u, "CUSA00411");
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    game_leaves(0x40000000u, lite_need(2, 0x800000u) + 0x600000u, 1);
    g_test_ring = 1;
    g_runtime_2buf = 1;
    safe_try_activate(1u);
    ASSERT(lowmem_refused() && g_cv_lite == 0);
}

// 4. FlexibleMemory too small for weights + code (+ 8 MB left to the game): CANVAS LOWMEM
static void test_flex_short(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    game_leaves(0x40000000u, lite_need(2, 0x800000u) + 0x600000u, 1);
    g_test_ring = 1;
    g_sim_flex_avail = CV_LITE_FLEX_BYTES + 0x400000u;
    safe_try_activate(1u);
    ASSERT(lowmem_refused() && g_cv_lite == 0 && g_cv_flex == NULL);
}

// 5. not tight, but the full pool does not fit DirectMemory (checked before the scanout; before, alloc_dm_range put the
//    whole pool in FlexibleMemory without a word): lite pool
static void test_full_pool_refused(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    size_t left = lite_need(1, 0x800000u) + 0x200000u;   // lite history fits, scanout + full pool does not
    ASSERT(left < full_need());
    game_leaves(0x40000000u, left, 0);
    safe_try_activate(1u);
    printf("not tight, 0x%zx free (full pool refused): %s, lite %d, pool 0x%zx\n", left,
           g_last_safe_refuse[0] ? g_last_safe_refuse : "activated", g_cv_lite, g_pre_work_sz);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_cv_lite == 1 && g_pre_work_sz == CV_LITE_POOL_HIST);
}

// 7. pc-lite (flag canvas_pcl, titles with game vectors): the net order alone, DirectMemory only, Y + CoCg history (3)
//    or the ring (4); only where neither the full nor the lite canvas fits; flag off: as before
static void test_pcl(void)
{
    printf("pc-lite sizes: scratch 0x%x, Y + CoCg pool 0x%x (720p total 0x%zx), ring pool 0x%x (720p total 0x%zx); "
           "lite history 720p total 0x%zx\n", CV_PCL_SCRATCH_BYTES, CV_PCL_POOL_HY, pcl_need(3, 0x400000u), CV_PCL_POOL_RING,
           pcl_need(4, 0x400000u), lite_need(1, 0x400000u));
    ASSERT(pcl_need(3, 0x400000u) < lite_need(1, 0x400000u) && pcl_need(4, 0x400000u) < pcl_need(3, 0x400000u));
    size_t left = pcl_need(3, 0x400000u) + 0x600000u;
    ASSERT(left < lite_need(1, 0x400000u));
    lite_reset(0x40000000u, "CUSA00411");
    g_test_720 = 1;
    game_leaves(0x40000000u, left, 1);
    safe_try_activate(1u);
    ASSERT(lowmem_refused() && g_cv_lite == 0);   // flag off: neither the full nor the lite pool fits -> CANVAS LOWMEM
    lite_reset(0x40000000u, "CUSA00411");
    g_test_720 = 1; g_test_pcl = 1;
    size_t flex0 = g_sim_flex_avail;
    game_leaves(0x40000000u, left, 1);
    safe_try_activate(1u);
    printf("pc-lite, 2 buffers, 0x%zx free: %s, lite %d, 720 %d, pool 0x%zx, flex block %p\n", left,
           g_last_safe_refuse[0] ? g_last_safe_refuse : "activated", g_cv_lite, g_cv_720, g_pre_work_sz, g_cv_flex);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_canvas_mode == 1);
    ASSERT(g_cv_lite == 3 && g_cv_720 == 1 && g_pre_work_sz == CV_PCL_POOL_HY && g_cv_flex == NULL && flex0 - g_sim_flex_avail < CV_LITE_FLEX_BYTES);   // no weights + code block
    // 3 buffers and less: the ring
    lite_reset(0x40000000u, "CUSA00411");
    g_test_720 = 1; g_test_pcl = 1;
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    left = pcl_need(4, 0x400000u) + 0x80000u;   // the pc-lite ring fits, the lite ring (0x400000 + CV_LITE_POOL_RING) not
    ASSERT(left < lite_need(2, 0x400000u) && left < pcl_need(3, 0x400000u));
    game_leaves(0x40000000u, left, 1);
    safe_try_activate(1u);
    printf("pc-lite ring, title not in canvas_ring, 0x%zx free: %s\n", left, g_last_safe_refuse[0] ? g_last_safe_refuse : "activated");
    ASSERT(lowmem_refused() && g_cv_lite == 0);   // the rings (2, 4) only for titles in canvas_ring (none by default)
    lite_reset(0x40000000u, "CUSA00411");
    g_test_720 = 1; g_test_pcl = 1; g_test_ring = 1;
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    game_leaves(0x40000000u, left, 1);
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_cv_lite == 4 && g_pre_work_sz == CV_PCL_POOL_RING);
    printf("pc-lite, 3 buffers, 0x%zx free: lite %d, pool 0x%zx\n", left, g_cv_lite, g_pre_work_sz);
    // where the full canvas fits: unchanged with the flag on
    lite_reset(0x40000000u, "CUSA00411");
    g_test_pcl = 1;
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_cv_lite == 0 && g_pre_work_sz == CV_POOL_BYTES);
    // 'force' in the flag file (canvas_pcl_flag 2): pc-lite even where the full canvas fits (console check on CUSA08519)
    lite_reset(0x40000000u, "CUSA08519");
    g_test_pcl = 2;
    safe_try_activate(1u);
    printf("pc-lite force, 2 buffers, memory free: %s, lite %d, pool 0x%zx, flex block %p\n",
           g_last_safe_refuse[0] ? g_last_safe_refuse : "activated", g_cv_lite, g_pre_work_sz, g_cv_flex);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_cv_lite == 3 && g_pre_work_sz == CV_PCL_POOL_HY && g_cv_flex == NULL);
    lite_reset(0x40000000u, "CUSA08519");
    g_test_pcl = 2; g_test_720 = 1;
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_cv_lite == 3 && g_cv_720 == 1);
    // force, but pc-lite does not fit while the full canvas would not either: CANVAS LOWMEM
    lite_reset(0x40000000u, "CUSA08519");
    g_test_pcl = 2;
    game_leaves(0x40000000u, pcl_need(3, 0x800000u) - 0x200000u, 1);
    safe_try_activate(1u);
    printf("pc-lite force, 0x%zx free: %s\n", pcl_need(3, 0x800000u) - 0x200000u, g_last_safe_refuse[0] ? g_last_safe_refuse : "activated");
    ASSERT(lowmem_refused() && g_cv_lite == 0);
}

// 6. 720p flag: off by default; on -> 1280x720 linear surface (4 MB scanout), lite layout
static void test_720(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    g_test_720 = 1;
    printf("720 test: free 0x%zx flex 0x%zx ngame %d one 0x%zx\n", dm_avail(0x10000u), g_sim_flex_avail, g_ngame, safe_surface_stride());
    printf("choose %d fits %d flag %d\n", canvas_lite_choose(CV_720_SURFACE, 0), canvas_dm_fits(CV_720_SURFACE, CV_LITE_POOL_HIST), canvas_720_flag());
    safe_try_activate(1u);
    printf("canvas_720 flag: %s, lite %d, 720 %d, surface %ux%u pitch %u tiling %u, scanout 0x%zx\n",
           g_last_safe_refuse[0] ? g_last_safe_refuse : "activated", g_cv_lite, g_cv_720, g_ext_attr.width,
           g_ext_attr.height, g_ext_attr.pitchInPixel, g_ext_attr.tilingMode, g_pre_size);
    ASSERT(g_last_safe_refuse[0] == 0 && g_safe_active == 1 && g_cv_720 == 1 && g_cv_lite == 1 && g_cv_flex != NULL);
    ASSERT(g_ext_attr.width == 1280u && g_ext_attr.height == 720u && g_ext_attr.pitchInPixel == 1280u && g_ext_attr.tilingMode == 1u);
    ASSERT(g_ext_attr.format == g_attr.format);

    // tight with 720p: a 3-buffer game needs 4 MB less scanout
    lite_reset(0x40000000u, "CUSA00411");
    g_test_720 = 1; g_test_ring = 1;
    g_ngame = 3; g_game_idx_hi = 3; g_buf[2] = 0x101000000ULL;
    game_leaves(0x40000000u, lite_need(2, 0x400000u) + 0x600000u, 1);
    safe_try_activate(1u);
    ASSERT(g_last_safe_refuse[0] == 0 && g_cv_720 == 1 && g_cv_lite == 2);
}

// a refusal after the lite pool (RegisterBuffers refused, control block refused) gives the FlexibleMemory block back
static void test_refusal_frees_flex(void)
{
    lite_reset(0x40000000u, "CUSA00411");
    size_t flex0 = g_sim_flex_avail;
    game_leaves(0x40000000u, lite_need(1, 0x800000u) + 0x200000u, 1);
    g_vo_fail_count = 1;
    safe_try_activate(1u);
    printf("lite, RegisterBuffers refused: %s, flex block %p, flex 0x%zx (was 0x%zx)\n", g_last_safe_refuse, g_cv_flex,
           g_sim_flex_avail, flex0);
    ASSERT(refused("REGISTER FAILED") && g_cv_flex == NULL && g_cv_lite == 0 && g_sim_flex_avail == flex0);

    lite_reset(0x40000000u, "CUSA00411");
    game_leaves(0x40000000u, lite_need(1, 0x800000u) + 0x200000u, 1);
    g_test_ctl_ok = 0;
    safe_try_activate(1u);
    ASSERT(refused("CANVAS POOL") && g_cv_flex == NULL && g_pre_work == NULL && g_sim_flex_avail == flex0);
}

__REPLAYS__

struct fit { const char *key; size_t free64k, free2m, ours, flex; int tight, ngame; };

static const char *decision(void)
{
    if (g_last_safe_refuse[0]) return g_last_safe_refuse;
    if (g_cv_lite == 0) return "canvas full";
    if (g_cv_lite >= 3) return g_cv_lite == 3 ? "canvas pc-lite Y+CoCg" : "canvas pc-lite ring";
    return g_cv_720 ? (g_cv_lite == 1 ? "canvas lite history 720p" : "canvas lite ring 720p")
                    : (g_cv_lite == 1 ? "canvas lite history" : "canvas lite ring");
}

// DirectMemory the canvas can count on at frame 120: what is free + our late reserve (scanout), in 2 MB blocks
static const char *fits(size_t need_rest, size_t scan, struct fit *f)
{
    int from_reserve = f->ours >= scan;
    int ok = from_reserve ? f->free64k >= need_rest : (f->free2m >= scan + 0x400000u && f->free2m >= scan + need_rest);
    return ok ? "yes" : "no";
}

static void report(struct fit *f)
{
    size_t rest_full = CV_POOL_BYTES + CV_CTL_BYTES + GPU_SZ_BASE;
    size_t rest_h = CV_LITE_POOL_HIST + CV_CTL_BYTES + GPU_SZ_BASE, rest_r = CV_LITE_POOL_RING + CV_CTL_BYTES + GPU_SZ_BASE;
    printf("FIT %-30s free 0x%08zx 2MB 0x%08zx ours 0x%07zx tight %d buffers %d | full %-3s lite-hist %-3s lite-ring %-3s"
           " | 720: lite-hist %-3s lite-ring %-3s\n", f->key, f->free64k, f->free2m, f->ours, f->tight, f->ngame,
           fits(rest_full, 0x800000u, f), fits(rest_h, 0x800000u, f), f->ngame >= 3 ? fits(rest_r, 0x800000u, f) : "n/a",
           fits(rest_h, 0x400000u, f), f->ngame >= 3 ? fits(rest_r, 0x400000u, f) : "n/a");
    size_t rest_p3 = CV_PCL_POOL_HY + CV_CTL_BYTES + GPU_SZ_BASE, rest_p4 = CV_PCL_POOL_RING + CV_CTL_BYTES + GPU_SZ_BASE;
    printf("PCL %-30s pc-lite Y+CoCg %-3s ring %-3s | 720: Y+CoCg %-3s ring %-3s\n", f->key, fits(rest_p3, 0x800000u, f),
           f->ngame >= 3 ? fits(rest_p4, 0x800000u, f) : "n/a", fits(rest_p3, 0x400000u, f),
           f->ngame >= 3 ? fits(rest_p4, 0x400000u, f) : "n/a");
}

typedef void (*replay_fn)(void);
static void run_trace(const char *key, replay_fn fn, int is_full_baseline)
{
    fn();
    struct fit f = { key, dm_avail(0x10000u), dm_avail(0x200000u), g_pre_size, g_sim_flex_avail, g_mem_tight, g_ngame };
    report(&f);
    int was_tight = g_mem_tight;
    g_cv_lite = 0; g_cv_720 = 0; g_cv_flex = NULL; g_test_720 = 0; g_test_ring = 0; g_test_ctl_ok = 1;
    g_test_pcl = 0;   // the decision as shipped: flags off
    safe_try_activate(1u);
    printf("    -> frame 120: %s (pool 0x%zx)\n", decision(), g_pre_work_sz);
    ASSERT(g_cv_lite < 3);
    // never lite where the full canvas was set up before: not tight and the full pool allocated
    if (!was_tight && g_cv_lite) ASSERT(is_full_baseline == 0);
    if (is_full_baseline) ASSERT(g_cv_lite == 0 && g_pre_work_sz == CV_POOL_BYTES);
}

int main(void)
{
    test_sizes();
    test_full_unchanged();
    test_tight_history();
    test_tight_ring();
    test_flex_short();
    test_full_pool_refused();
    test_720();
    test_refusal_frees_flex();
    test_pcl();
__RUNS__
    printf("canvas lite: sizes, unchanged full canvas, lite history / ring, FlexibleMemory check, 720p flag and traces passed\n");
    return 0;
}
"""

# titles whose console logs show the full canvas running (CUSA08519 and the CUSA11456 base PS4 trace of
# test_canvas_lowmem): their replay must stay the full canvas
FULL_BASELINE = ("CUSA08519_0x128000000", "CUSA11456_0x13ca00000")
FLEX = {"CUSA13323": "0x2C00000", "CUSA11456": "0x2C00000", "CUSA10249": "0xE00000"}


def check_sources() -> None:
    """canvas_live.h / canvas_plan.h / main.c pieces the runtime needs (cheap checks before the C test)."""
    assert re.search(r"^#define CV_LITE_POOL_RING ", LIVE_H, re.M), "canvas_live.h: lite pool sizes (CV_LITE_*)"
    assert re.search(r"^#define CV_720_COUNT \d+u$", PLAN_H, re.M), "canvas_plan.h: 720p gather variants (build.py)"
    assert "cv_pass720[]" in PLAN_H and "cv_720_of[]" in PLAN_H, "canvas_plan.h: 720p pass table"
    assert re.search(r"^#define CV_CODE_ALL_BYTES \d+u$", PLAN_H, re.M), "canvas_plan.h: code bytes with the 720p passes"
    main_c = lv.MAIN_C
    assert "canvas_lite_choose(" in main_c, "main.c: lite choice in safe_try_activate"
    assert '"/data/bb_probe/canvas_720"' in LIVE_H, "canvas_live.h: 720p flag file"
    assert '"/data/bb_probe/canvas_ring"' in LIVE_H, "canvas_live.h: ring whitelist file"
    assert "canvas_ring_listed()" in main_c, "main.c: lite ring only for listed titles"
    assert "canvas_ctl_alloc()" in main_c, "main.c: control block allocated with the pool"
    assert re.search(r'lg\("PASSES ms: [^\n]*pool %s', LIVE_H), "canvas_live.h: PASSES line tells full / lite"
    # retain_b must be the last pass of every dispatch order (ring mode drops the last one)
    m = re.search(r"^#define CV_RETAIN_PASS (\d+)u$", PLAN_H, re.M)
    assert m, "canvas_plan.h: CV_RETAIN_PASS (build.py)"
    retain = int(m.group(1))
    names = re.findall(r'^    \{ "(\w+)", cv_\w+, ', PLAN_H, re.M)
    assert names[retain] == "retain_b", names[retain]
    assert int(re.search(r"^#define CV_BASE_COUNT (\d+)u$", PLAN_H, re.M).group(1)) - 1 == retain
    for arr in ("cv_mv_order", "cv_pc_order"):
        order = [int(x) for x in re.search(arr + r"\[\] = \{ ([^}]*) \}", PLAN_H).group(1).split(",")]
        assert order[-1] == retain, (arr, order[-1])
    assert "_Static_assert(CV_RETAIN_PASS == CV_BASE_COUNT - 1u" in LIVE_H, "canvas_live.h: retain_b last, compile time"
    assert re.search(r"^#define CV_PCL_POOL_HY ", LIVE_H, re.M), "canvas_live.h: pc-lite pool sizes (CV_PCL_*)"
    assert '"/data/bb_probe/canvas_pcl"' in LIVE_H, "canvas_live.h: pc-lite flag file"
    assert "canvas_pcl_flag()" in main_c, "main.c: pc-lite choice in canvas_lite_choose"
    assert "canvas_pcl_flag() == 2" in main_c, "main.c: pc-lite force ('force' in /data/bb_probe/canvas_pcl)"


def main() -> None:
    check_sources()
    out = ROOT / "build" / "tests"
    out.mkdir(parents=True, exist_ok=True)
    source = out / "test_canvas_lite.c"
    bitcode = out / "test_canvas_lite.bc"
    keys = [t["trace_key"] for t in TRACES]
    for t in lm.TRACES:   # replay_c maps the low range first: a trace with nothing below gets 16 KB (16 KB less to share)
        if int(t["pre_occupied_low"], 16) == 0:
            t["pre_occupied_low"] = "0x4000"
    replays, runs = [], []
    for k in keys:
        flex = FLEX.get(k.split("_")[0], "0x2C00000")
        replays.append(lm.replay_c(k, flex).replace("id_phys[64]; size_t id_len[64]", "id_phys[1024]; size_t id_len[1024]").replace(f"static void replay_{k}(void)", f"static void replay_{re.sub(r'[^A-Za-z0-9_]', '_', k)}(void)"))
        runs.append(f'    run_trace("{k}", replay_{re.sub(r"[^A-Za-z0-9_]", "_", k)}, {int(k in FULL_BASELINE)});')
    tenbit = lv.extract_between(LIVE_H, "/* canvas_10bit:", "/* end canvas_10bit */")   # cv_dfmt_ok (merge with tenbit)
    full_c = (
        lv.HARNESS_C + PRE + tenbit + lv.HOOKS_DECLS + "\n#ifndef CV_BOOT_RESERVE\n#define CV_BOOT_RESERVE 0x2000000u\n#endif\n"
        "#ifndef CV_RESERVE_OFF_FLAG\nstatic int g_cv_reserve_off;\n#endif\n"
        + lv.HOOKS_VMAP + "\n" + lv.MAIN_ALLOC_PART1 + "\n" + lv.HOOKS_CORE
        + "\n" + lv.HOOKS_VQUERY + "\n" + lv.MAIN_ALLOC_PART2 + "\n" + lv.MAIN_SAFE_ACTIVATE + "\n" + lm.RESET_SHAVE
        + TESTS_C.replace("__REPLAYS__", "\n".join(replays)).replace("__RUNS__", "\n".join(runs))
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
