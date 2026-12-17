// DirectMemory valve, boot-stage logger & in-process crash/exception handler:
// - sceKernelAllocateDirectMemory / MapDirectMemory / MapNamedDirectMemory are always installed on game processes
//   (when not in bench mode) so our early FG reservation is automatically yielded (Memory Valve) or tail-shaved
//   (Arena Shaving) if a tight game requests nearly 100% of DirectMemory during startup.
// - sceVideoOutOpen / sceVideoOutClose and the FreeBSD amd64 crash signal handler (crash-<TITLE>.txt + boot-<TITLE>.txt)
//   are installed when the app's "Debug log" switch is on (LOG_DIR/debug_log).
// Include after boot_stage.h.
#pragma once

int32_t sceVideoOutOpen(int32_t userId, int32_t busType, int32_t index, const void *param);
int32_t sceVideoOutClose(int32_t handle);

typedef struct {
    uint32_t __bits[4];
} OrbisSigset;

typedef struct {
    void (*sa_handler)(int, void *, void *);
    int sa_flags;
    OrbisSigset sa_mask;
} OrbisSigaction;

int sigaction(int sig, const OrbisSigaction *act, OrbisSigaction *oact);

HOOK_INIT(sceVideoOutOpen);
HOOK_INIT(sceVideoOutClose);
HOOK_INIT(sceKernelAllocateDirectMemory);
HOOK_INIT(sceKernelAvailableDirectMemorySize);
HOOK_INIT(sceKernelMapDirectMemory);
HOOK_INIT(sceKernelMapNamedDirectMemory);

#include "memprobe.h"   // read-only memory forensics, off unless /data/bb_probe/memprobe[_<TITLE>] exists
#include "physhm_probe.h"   // physhm probe (stage A), off unless /data/bb_probe/physhm_probe lists the title
#include "probe_guard.h"    // crashfix: fault-guarded reads of game memory (vcfg_probe_recover below)

static int g_dbg_hooks;
static int g_dm_hooks;
static volatile int g_own_alloc;            // our own requests are logged by alloc_dm / alloc_mbufs themselves
static volatile uint32_t g_dbg_allocs;
static volatile uint32_t g_dbg_maps;
static volatile uint32_t g_dbg_alloc_fail;  // the game's own refused requests (after valve/shaving): one input of the safe-mode check

#define SHAVE_MAX 512
// GAME OOM (field RCA 2026-12-06: CUSA31991, CUSA34254, CUSA39369, CUSA45894): the game grows a pool in 16 MB
// DirectMemory chunks, ignores the 0x80020023 of the last one and writes into its unbacked reservation (SIGSEGV
// code=2 in a prot=0 anon region). The last refusal returned to the game is stamped here; the crash handler calls
// such a crash right after it the game's own out-of-memory. SELF-ADAPT keeps shave_mode 2 / reg_mode 2 only for an
// ENOMEM-class crash: a GAME OOM, or a crash within GAME_OOM_KEEP2_WINDOW_US of a refusal that came after the first
// flip (CUSA10237: SIGILL ud2 3.3 s after the last refused AllocDM at f:242). Any other shave-2 crash rolls back to
// 0/0 (shave2_failed = 1), even with refusals earlier in the session.
#define GAME_OOM_CRASH_WINDOW_US 50000ull       // crash within 50 ms of the refusal
#define GAME_OOM_MIN_LEN         0x1000000u     // refused chunk of 16 MB or more
#define GAME_OOM_KEEP2_WINDOW_US 10000000ull    // SELF-ADAPT keep-2: crash within 10 s of the refusal
// OOMADAPT (default on; flag LOG_DIR/oom_adapt whose first line starts with "0" = off, read once in plugin_load):
// Unity-style self-adapt for a game that runs out of DirectMemory. A SIGSEGV, SIGILL or SIGBUS within
// OOM_ADAPT_WINDOW_US of a refused AllocDM of GAME_OOM_MIN_LEN or more, or after OOM_ADAPT_MIN_BIG_FAILS such refusals
// this boot (g_oom_big_fail: size probes below 16 MB do not count; beta19 field: CUSA01967 / CUSA10211 / CUSA28561 crash
// minutes after the last big refusal), writes the adapt ini so the next start runs shave_mode 0 (shave2_failed = 1).
// The next such crash, already on that rollback, also turns FG off (adapt key oom_fg_off, framegen = 0, safe state 2)
// until a start reaches INJECT_AFTER_FLIPS + 600 flips without a crash (oom_fg_off_expire, main.c). Off: the rules
// below are unchanged.
#define OOM_ADAPT_WINDOW_US 30000000ull         // crash within 30 s of the last big refusal
#define OOM_ADAPT_MIN_BIG_FAILS 8u              // or any time after this many refused AllocDM of 16 MB+
static volatile int g_oom_adapt_on __attribute__((unused)) = 0;
static volatile uint32_t g_oom_big_fail __attribute__((unused)) = 0;      // refusals >= GAME_OOM_MIN_LEN returned to the game
static volatile uint64_t g_oom_big_us __attribute__((unused)) = 0;          // sceKernelGetProcessTime() of the last refusal >= GAME_OOM_MIN_LEN
static volatile uint64_t g_game_oom_us = 0;        // sceKernelGetProcessTime() of the last 0x80020023 to the game
static volatile size_t g_game_oom_len = 0;         // the refused length
static volatile uint32_t g_game_oom_flips = 0;     // max(g_flips, g_vo_submit_flips) at that refusal (0 = before the first flip)
static int g_crash_game_oom = 0;                   // crash handler: this crash is a game OOM
// The plugin's own module text (debug_hooks_install): a refused request whose caller lies outside it is the game's,
// even while another thread holds g_own_alloc (CUSA31991 AC9370: alloc_fail=0, the failing call was not logged).
static uintptr_t g_self_mod_s = 0, g_self_mod_e = 0;
static uintptr_t g_self_data_s = 0, g_self_data_e = 0;   // the plugin's own data/bss (probe_guard only)
// GAME OOM stamp for the crash handler (same clock as its 'us'): the last 0x80020023 returned to the game.
// desc_probe: a descending-size probe (smaller than the last refused request of the same thread and range), refused on
// purpose by the shave path or seen in the own_alloc branch (oom_own_desc_probe): stamped as above, but not an OOMADAPT
// refusal (neither g_oom_big_us nor g_oom_big_fail). Nor is any refusal on a passive start (safe state 2, g_safe_never:
// also the FG-off start right after OOMADAPT step 2): the plugin did not touch the game's memory there, so its probe
// ladder must not turn FG off again on a later unrelated crash.
static inline void game_oom_stamp(uint64_t len, int desc_probe)
{
    g_game_oom_len = len;
    g_game_oom_flips = g_flips > g_vo_submit_flips ? g_flips : g_vo_submit_flips;
    g_game_oom_us = sceKernelGetProcessTime();
    if (len >= GAME_OOM_MIN_LEN && !desc_probe && !g_safe_never) {   // OOMADAPT
        g_oom_big_us = g_game_oom_us;
        __atomic_add_fetch(&g_oom_big_fail, 1u, __ATOMIC_RELAXED);
    }
}
#ifndef MP_CALL
#define MP_CALL(x) do { } while (0)   // memprobe.h not included (host replay harness)
#endif
#ifndef PH_CALL
#define PH_CALL(x) do { } while (0)   // physhm_probe.h not included (host replay harness)
#endif   // PH_CALL
#ifndef LATE60_NOTE_GAME_ALLOC
#define LATE60_NOTE_GAME_ALLOC() do { } while (0)   // host replay harnesses without late60 state
#endif
static volatile uint32_t g_dbg_releases __attribute__((unused));
static volatile uint32_t g_dbg_batch_maps __attribute__((unused));
static volatile uint32_t g_dbg_batch_fail __attribute__((unused));
typedef struct {
    long phys;
    size_t real_len;
    size_t orig_len;
    int type;
} ShaveEntry;
static ShaveEntry g_shaves[SHAVE_MAX];
static int g_shave_n = 0;
static size_t g_syn_phys_cursor = 0;

static long g_shave_phys = 0, g_shave_end = 0;
static size_t g_shave_real_len = 0, g_shave_orig_len = 0;
static int g_shave_type = 0, g_shave_tail_mapped = 0, g_mem_tight = 0;
// Canvas boot reserve: in canvas mode (late_alloc) nothing is taken in plugin_load and the canvas takes one 1080p scanout
// (8 MB, 2 MB aligned) + pool + control + base at frame 120 (0x1ff0000 bytes, CANVAS: direct= line). For a title listed in
// cv_boot_reserve_title() the AvailableDirectMemorySize hook reports this much less to the game instead of 8 MB.
// main.c checks the canvas need against it (_Static_assert next to canvas_live.h).
#define CV_BOOT_RESERVE 0x2000000u
static uint32_t g_cv_boot_reserve_n = 0;   // AvailableDirectMemorySize answers cut by CV_BOOT_RESERVE
static uint32_t g_avail_reserve_n = 0;     // AvailableDirectMemorySize answers cut by the 8 MB reserve
// scanout_share (main.c "scanout_share core"): 1 once plugin_load took the 8 MB display reserve of a canvas start
// (g_pre_mem). The canvas boot reserve below then reports only the rest of the canvas budget.
static int g_ss_held = 0;
// 1 once the frame-120 check ran (safe_try_activate / safe mode given up): no canvas reserve after that.
#define CV_RESERVE_OFF_FLAG 1
static int g_cv_reserve_off __attribute__((unused)) = 0;
// CUSA05571: its 2.36 classic start held 4 x 8 MB display buffers + work + base (0x21b0000) from plugin_load and the
// game ran with no shave; the canvas start (8 MB reserve only) was marked tight and refused at frame 120 (CANVAS LOWMEM).
static inline int cv_boot_reserve_title(void)
{
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
    return g_canvas_mode && VCFG_TITLE_IS(g_title_id, "CUSA05571");   // the release in every region
}
// CUSA13323 (exact id): classic from plugin_load on, as 2.36 (profile M2-R2-P3-T0-F30, arena shave 8 MB, one
// generated-frame buffer). On its base PS4 trace frame 120 has 0x1d0000 free + the 8 MB late reserve, the canvas needs
// 0x1ff0000: the canvas never fits there, and a canvas start skips the 2.36 queue / GV / shave14 setup. CUSA11456 (same
// family) is not listed: its base PS4 trace leaves the canvas enough; when it is tight, frame 120 refuses CANVAS LOWMEM
// (no generic classic fallback).
// CUSA10249 (exact id): classic from plugin_load on, as 2.36 (trace-CUSA10249.prev.txt: early display buffer, audio_fix
// Variant C, arena shave 0x600000, FG on). The canvas needs 0x1ff0000 at frame 120, its base PS4 trace leaves 0x800000:
// a canvas start refuses CANVAS LOWMEM, also with the 2_10_10_10 scanout allowed (canvas_10bit); the rest of the
// CUSA04529 family is not listed.
static inline int __attribute__((unused)) cv_classic_title(void)   // used by plugin_load (main.c), not by the hooks
{
    return strcmp(g_title_id, "CUSA13323") == 0 || strcmp(g_title_id, "CUSA10249") == 0;
}
// Launcher engine pin ENGINE_CLASSIC (launcher/src/main.c): on a PS4 Pro the canvas never ran these titles (CUSA13801:
// PRO RES 3200x1800, FG impossible), so a launcher FG PATH NEW is ignored there (fgp_pin_classic).
static inline int __attribute__((unused)) cv_pro_classic_pin_title(void)
{
    return strcmp(g_title_id, "CUSA13801") == 0;
}
// Base PS4 classic default (fgp_base_classic): CUSA18723 family. Slim retest 2026-12-15 (#81): the canvas path starts
// 25.1 MB short (CANVAS LOWMEM, FG off) without the .early memo, and when it runs the budget governor drops FG for
// measuring windows (15 % repeated frames) and every 2nd frame shows a doubled outline. FG PATH CLASSIC on the same
// console matched 2.36 in cadence and image.
// Added for 2.37 from beta20 runs on base consoles, AUTO / NEW against CLASSIC:
//   CUSA08519 family  6.0 % repeated frames against 0.0 % (Slim, one run each)
//   CUSA17419 family  CANVAS LOWMEM and FG off on some cold starts; CLASSIC runs FG (Slim)
//   CUSA16490         budget governor keeps FG off: 29.6 -> 33.0 fps against 28.4 -> 56.9 (same console)
//   CUSA16596         budget governor keeps FG off: 30.2 -> 32.3 fps in 910 s; the tester has FG on 2.36
// CUSA16596 is matched exactly, not its CUSA16734 family: a CUSA16734 start on 2.36 stalled at flip 281 (2026-12-17).
static inline int __attribute__((unused)) cv_base_classic_title(void)   // used by plugin_load (main.c), not by the hooks
{
    return VCFG_TITLE_IS(g_title_id, "CUSA18723") || VCFG_TITLE_IS(g_title_id, "CUSA08519") ||
           VCFG_TITLE_IS(g_title_id, "CUSA17419") || strcmp(g_title_id, "CUSA16490") == 0 ||
           strcmp(g_title_id, "CUSA16596") == 0;
}
// crashfix stopgap: titles whose canvas path GPU-faults (CUSA06534: PS4 Pro, AUTO canvas try with netpool, the game
// dies ~100 ms after the first generated frame without crash handler output; classic 2.36 ran 15 min). Under AUTO
// these start classic 2.36 from plugin_load as if the canvas had refused; an explicit FG PATH (NEW / CLASSIC) wins.
static inline int __attribute__((unused)) cv_denied_title(void)   // used by plugin_load (main.c), not by the hooks
{
    return strcmp(g_title_id, "CUSA06534") == 0;
}
static long g_shave_last_probe_s = -1, g_shave_last_probe_e = -1;
static size_t g_shave_last_probe_len = 0;
static int g_shave_last_probe_tid = -1;
// OOMADAPT, own_alloc branch of the AllocDM hook (a game request refused while another thread holds g_own_alloc): the
// shave path does not run there and does not update its record, so this branch keeps its own record of the last such
// refusal. A request of the same thread and range smaller than either record is a descending-size probe (game_oom_stamp).
// Cleared with the shave record when the game's request succeeds.
static long g_oom_own_probe_s = -1, g_oom_own_probe_e = -1;
static size_t g_oom_own_probe_len = 0;
static int g_oom_own_probe_tid = -1;
static inline int oom_own_desc_probe(int tid, long s, long e, size_t len)
{
    int desc = (tid == g_oom_own_probe_tid && s == g_oom_own_probe_s && e == g_oom_own_probe_e && g_oom_own_probe_len > len) ||
               (tid == g_shave_last_probe_tid && s == g_shave_last_probe_s && e == g_shave_last_probe_e &&
                g_shave_last_probe_len > len);
    g_oom_own_probe_s = s;
    g_oom_own_probe_e = e;
    g_oom_own_probe_len = len;
    g_oom_own_probe_tid = tid;
    return desc;
}

// ---- Loading-Screen Memory Hibernation & GPU Drain state ----
static volatile int g_mem_hibernating = 0;
static volatile uint32_t g_hibernated_at_flip = 0;
static size_t g_hibernated_work_sz = 0;
static uint32_t g_hibernated_releases_base = 0;
static int g_hib_cv_vain = 0;   // this hibernation already waited in vain for a canvas frame (hibernate_work_dm)
static volatile uint32_t *g_done = NULL;
static volatile uint32_t g_last_seq = 0;
static volatile uint32_t g_gpu_drain_waits = 0;

// ---- audio_fix deferred tail & helper state (the Variant C deferred tail is CUSA10249 only; see handle_game_map_inner) ----
static int g_c10249_tail_pending = 0;
static int g_c10249_first_reg_done = 0;
static void *g_c10249_tail_va = NULL;
static size_t g_c10249_tail_len = 0;
static long g_c10249_tail_shave_cut = 0;
static int g_c10249_tail_prot = 0;
static int g_c10249_tail_type = 0;
static uintptr_t g_c10249_arena_vs = 0;
static uintptr_t g_c10249_arena_ve = 0;
static long g_c10249_arena_phys = 0;

static inline __attribute__((unused)) int cusa10249_audio_fix(void)
{
    return (strcmp(g_title_id, "CUSA10249") == 0 && (g_cfg.audio_fix == 1 || g_cfg.audio_fix == 2)) ? g_cfg.audio_fix : 0;
}

static inline int is_cusa06782(void)
{
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
    return VCFG_TITLE_IS(g_title_id, "CUSA06782");   // no other region in the table yet: the exact id
}

// ---- CUSA04529-family audio_fix (arena pre-shave, no flex-backed audio chunk; Variant C tail deferred on CUSA10249 only) ----
// The CUSA04529-family traces in tools/tests/real_traces.json (CUSA00341, CUSA00917, CUSA00918, CUSA07737, CUSA07820,
// CUSA10249) share one boot layout: a >= 1 GB type 0 main arena, a second type 0 arena, a >= 1 GB type 3 arena and a
// second type 3 arena, followed by the 0x600000 type 0 audio allocation (Alloc 5). Without the fix, Alloc 5 lands on the tail-only synthetic chunk backed by FlexibleMemory
// (CUSA00341 / CUSA07737 base PS4: game runs, no sound). The boot-budget extras above (cusa10249_audio_fix) stay
// CUSA10249 only. cfg_apply_title_defaults turns audio_fix=1 on for CUSA10249 (and, on base PS4, the rest of the family); audio_fix=2 is opt-in via config-CUSA10249.ini.
#define AUDIO_FIX_TAIL      0x600000u    // Alloc 5 length
#define AUDIO_FIX_C_MIN     0x4000000u   // Variant C, second type 0 arena: 0x8000000 .. 0x15800000 in real_traces.json
#define AUDIO_FIX_C_MAX     0x20000000u
#define AUDIO_FIX_D_MIN     0x10000000u  // Variant D, second type 3 arena: 0x2a000000 .. 0x50c00000 (incl. CUSA10249 PS4 Pro dm 0x15f200000)
#define AUDIO_FIX_D_MAX     0x52000000u
#define AUDIO_FIX_ARENA_MIN 0x40000000u  // main type 0 arena / first type 3 arena
static size_t g_af_main_t0_len = 0;      // largest type 0 game arena allocated at boot
static int g_af_t3_arenas = 0;           // >= 1 GB type 3 game arenas allocated at boot
static size_t g_af_preshave_len = 0;     // game length of the last audio pre-shaved arena
static volatile uint64_t g_af_preshave_us = 0;   // sceKernelGetProcessTime() of that pre-shave

static inline __attribute__((unused)) int cusa04529_audio_title(void)
{
    return strcmp(g_title_id, "CUSA10249") == 0 || vcfg_in_family(g_title_id, "CUSA04529");
}

static inline __attribute__((unused)) int cusa04529_audio_fix(void)
{
    return (cusa04529_audio_title() && (g_cfg.audio_fix == 1 || g_cfg.audio_fix == 2)) ? g_cfg.audio_fix : 0;
}

// The boot arena whose tail is pre-shaved by AUDIO_FIX_TAIL, matched by role and a size window (arena sizes differ by
// title version and console): Variant C the second type 0 arena, Variant D the second type 3 arena.
static inline __attribute__((unused)) int audio_fix_preshave_arena(int af, size_t len, int type)
{
    if (af == 1)
        return type == 0 && len >= AUDIO_FIX_C_MIN && len <= AUDIO_FIX_C_MAX && g_af_main_t0_len > len;
    if (af == 2)
        return type == 3 && len >= AUDIO_FIX_D_MIN && len <= AUDIO_FIX_D_MAX && g_af_t3_arenas > 0;
    return 0;
}

// ---- Lock-free API flight ring buffer (dumped on crash) ----
#define API_RING_N 64
static char g_api_ring[API_RING_N][224];
static volatile uint32_t g_api_ring_w = 0;

static void api_ring_push(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void api_ring_push(const char *fmt, ...)
{
    uint32_t idx = __atomic_fetch_add(&g_api_ring_w, 1u, __ATOMIC_RELAXED);
    char *slot = g_api_ring[idx % API_RING_N];
    uint64_t us = sceKernelGetProcessTime();
    int tid = scePthreadGetthreadid();
    int pfx = snprintf(slot, 224, "#%u %llu.%03llu [t:%d f:%u] ", idx + 1u,
                       (unsigned long long)(us / 1000000ull),
                       (unsigned long long)(us / 1000ull % 1000ull), tid, g_flips);
    if (pfx < 0 || pfx >= 220) return;
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(slot + pfx, (size_t)(224 - pfx), fmt, ap);
    va_end(ap);
}

// ---- Coalesced 1-MB MapDirectMemory run tracker ----
static volatile uint32_t g_map_run_cnt = 0;
static long g_map_run_phys0 = 0, g_map_run_phys_last = 0;
static uintptr_t g_map_run_va0 = 0, g_map_run_va_last = 0;
static int g_map_run_prot = 0, g_map_run_flags = 0;

static void flush_map_run(void)
{
    uint32_t cnt = __atomic_exchange_n(&g_map_run_cnt, 0u, __ATOMIC_ACQ_REL);
    if (cnt > 1) {
        STAGE("  ... coalesced %u contiguous 1MB maps: phys=0x%lx..0x%lx -> va=0x%lx..0x%lx (prot=0x%x flags=0x%x)",
              cnt, g_map_run_phys0, g_map_run_phys_last + 0x100000L,
              (unsigned long)g_map_run_va0, (unsigned long)(g_map_run_va_last + 0x100000u),
              g_map_run_prot, g_map_run_flags);
    }
}

// ---- Tracked FlexibleMemory-backed virtual ranges ----
#define FLEX_VMAP_MAX 512
typedef struct {
    uintptr_t va_start;
    uintptr_t va_end;
    long phys_start;
    int prot;
    int type;
    uintptr_t arena_va_start;
    uintptr_t arena_va_end;
    long arena_phys_start;
} FlexVmapEntry;
static FlexVmapEntry g_flex_vmap[FLEX_VMAP_MAX];
static volatile uint32_t g_flex_vmap_n = 0;

static void record_flex_vmap_ex(void *va, size_t len, long phys, int prot, int type,
                                uintptr_t arena_vs, uintptr_t arena_ve, long arena_phys)
{
    if (!va || !len) return;
    uintptr_t vs = (uintptr_t)va, ve = vs + len;
    if (!arena_vs || !arena_ve) { arena_vs = vs; arena_ve = ve; arena_phys = phys; }
    uint32_t n = __atomic_load_n(&g_flex_vmap_n, __ATOMIC_ACQUIRE);
    for (uint32_t i = 0; i < n && i < FLEX_VMAP_MAX; i++) {
        if ((g_flex_vmap[i].va_start == vs && g_flex_vmap[i].va_end == ve) ||
            (g_flex_vmap[i].va_start == 0 && g_flex_vmap[i].va_end == 0)) {
            g_flex_vmap[i].va_start = vs;
            g_flex_vmap[i].va_end = ve;
            g_flex_vmap[i].phys_start = phys;
            g_flex_vmap[i].prot = prot;
            g_flex_vmap[i].type = type;
            g_flex_vmap[i].arena_va_start = arena_vs;
            g_flex_vmap[i].arena_va_end = arena_ve;
            g_flex_vmap[i].arena_phys_start = arena_phys;
            return;
        }
    }
    if (n >= FLEX_VMAP_MAX) return;
    uint32_t idx = __atomic_fetch_add(&g_flex_vmap_n, 1u, __ATOMIC_ACQ_REL);
    if (idx < FLEX_VMAP_MAX) {
        g_flex_vmap[idx].va_start = vs;
        g_flex_vmap[idx].va_end = ve;
        g_flex_vmap[idx].phys_start = phys;
        g_flex_vmap[idx].prot = prot;
        g_flex_vmap[idx].type = type;
        g_flex_vmap[idx].arena_va_start = arena_vs;
        g_flex_vmap[idx].arena_va_end = arena_ve;
        g_flex_vmap[idx].arena_phys_start = arena_phys;
    }
}

static void record_flex_vmap(void *va, size_t len, long phys, int prot, int type)
{
    record_flex_vmap_ex(va, len, phys, prot, type, (uintptr_t)va, (uintptr_t)va + len, phys);
}

// ---- FreeBSD / OrbisOS amd64 crash signal handler ----
static OrbisSigaction g_old_sa[16];
static const int k_crash_sigs[] = { 4 /*SIGILL*/, 5 /*SIGTRAP*/, 6 /*SIGABRT*/, 8 /*SIGFPE*/, 10 /*SIGBUS*/, 11 /*SIGSEGV*/, 12 /*SIGSYS*/ };

static const char *sig_name_str(int sig)
{
    switch (sig) {
        case 4:  return "SIGILL";
        case 5:  return "SIGTRAP";
        case 6:  return "SIGABRT";
        case 8:  return "SIGFPE";
        case 10: return "SIGBUS";
        case 11: return "SIGSEGV";
        case 12: return "SIGSYS";
        default: return "SIG?";
    }
}

typedef struct {
    char name[64];
    uintptr_t base0, end0;
    uintptr_t base1, end1;
} CrashModEntry;
static CrashModEntry g_crash_mods[256];
static int g_crash_nmods = 0;

static void crash_load_modules(void)
{
    static OrbisKernelModule list[256];
    static OrbisKernelModuleInfo mi;
    size_t actual = 0;
    if (sceKernelGetModuleList(list, 256, &actual) != 0 || actual == 0) return;
    g_crash_nmods = 0;
    for (size_t i = 0; i < actual && i < 256; i++) {
        memset(&mi, 0, sizeof(mi));
        mi.size = sizeof(mi);
        if (sceKernelGetModuleInfo(list[i], &mi) == 0) {
            int k = g_crash_nmods++;
            snprintf(g_crash_mods[k].name, sizeof(g_crash_mods[k].name), "%s", mi.name);
            g_crash_mods[k].base0 = (uintptr_t)mi.segmentInfo[0].address;
            g_crash_mods[k].end0  = g_crash_mods[k].base0 + mi.segmentInfo[0].size;
            g_crash_mods[k].base1 = (uintptr_t)mi.segmentInfo[1].address;
            g_crash_mods[k].end1  = g_crash_mods[k].base1 + mi.segmentInfo[1].size;
        }
    }
}

static int is_third_party_prx_name(const char *name)
{
    if (!name || !name[0]) return 0;
    if (!strstr(name, ".prx")) return 0;
    if (!strncmp(name, "libSce", 6) || !strncmp(name, "libkernel", 9) ||
        !strcmp(name, "libc.prx") || !strncmp(name, "vcfg", 4) ||
        !strncmp(name, "bb_probe", 8) || !strncmp(name, "GoldHEN", 7) ||
        !strcmp(name, "eboot.bin") || !strcmp(name, "PS4Util.prx") ||
        !strcmp(name, "Il2CppUserAssemblies.prx") || !strcmp(name, "MonoAssembliesPS4.prx") ||
        !strcmp(name, "fullgame.prx") || !strcmp(name, "gnmscale_plugin.prx") ||
        !strcmp(name, "gs_resident_plugin.prx") || !strcmp(name, "steamnetworkingsockets.prx") ||
        !strcmp(name, "Party.prx") || !strcmp(name, "logiWheel.prx") ||
        !strncmp(name, "EOSSDK", 6) || !strncmp(name, "libfmod", 7) || !strncmp(name, "libAk", 5))
        return 0;
    return 1;
}

static int crash_resolve_third_party_mod(uintptr_t addr, char *mod_out, size_t mod_sz)
{
    if (addr < 0x10000u) return 0;
    for (int i = 0; i < g_crash_nmods; i++) {
        if (!is_third_party_prx_name(g_crash_mods[i].name)) continue;
        if ((addr >= g_crash_mods[i].base0 && addr < g_crash_mods[i].end0) ||
            (g_crash_mods[i].end1 > g_crash_mods[i].base1 && addr >= g_crash_mods[i].base1 && addr < g_crash_mods[i].end1)) {
            if (mod_out && mod_sz > 0) snprintf(mod_out, mod_sz, "%s", g_crash_mods[i].name);
            return 1;
        }
    }
    return 0;
}

static int crash_resolve_addr(uintptr_t addr, char *out, size_t out_sz)
{
    if (addr < 0x10000u) return 0;
    for (int i = 0; i < g_crash_nmods; i++) {
        if (addr >= g_crash_mods[i].base0 && addr < g_crash_mods[i].end0) {
            snprintf(out, out_sz, "%s+0x%lx", g_crash_mods[i].name, (unsigned long)(addr - g_crash_mods[i].base0));
            return 1;
        }
        if (g_crash_mods[i].end1 > g_crash_mods[i].base1 && addr >= g_crash_mods[i].base1 && addr < g_crash_mods[i].end1) {
            snprintf(out, out_sz, "%s[seg1]+0x%lx", g_crash_mods[i].name, (unsigned long)(addr - g_crash_mods[i].base1));
            return 1;
        }
    }
    if (addr >= 0x00400000ul && addr < 0x04000000ul) {
        snprintf(out, out_sz, "eboot.bin+0x%lx", (unsigned long)(addr - 0x00400000ul));
        return 1;
    }
    uint32_t fn = __atomic_load_n(&g_flex_vmap_n, __ATOMIC_ACQUIRE);
    for (uint32_t i = 0; i < fn && i < FLEX_VMAP_MAX; i++) {
        if (addr >= g_flex_vmap[i].va_start && addr < g_flex_vmap[i].va_end) {
            snprintf(out, out_sz, "flex_vmap[%u]+0x%lx (phys=0x%lx)",
                     i, (unsigned long)(addr - g_flex_vmap[i].va_start),
                     g_flex_vmap[i].phys_start + (long)(addr - g_flex_vmap[i].va_start));
            return 1;
        }
    }
    if (addr >= 0x1000000000ul && addr < 0x2500000000ul) {
        snprintf(out, out_sz, "game_arena_va(0x%lx)", (unsigned long)addr);
        return 1;
    }
    return 0;
}

static void crash_write_both(int fd_crash, int fd_boot, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
static void crash_write_both(int fd_crash, int fd_boot, const char *fmt, ...)
{
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(buf)) n = (int)sizeof(buf) - 1;
    if (fd_crash >= 0) sceKernelWrite(fd_crash, buf, (size_t)n);
    if (fd_boot >= 0)  sceKernelWrite(fd_boot, buf, (size_t)n);
}

static int32_t dm_avail_query(long s, long e, size_t align, off_t *start_out, size_t *size_out);
static size_t
dm_avail_range(long s, long e, size_t align, off_t *start_out);
static size_t total_shaved_bytes(void);

static int crash_addr_readable(uintptr_t addr, size_t len)
{
    if (addr < 0x10000u) return 0;
    OrbisKernelVirtualQueryInfo vq;
    memset(&vq, 0, sizeof(vq));
    if (sceKernelVirtualQuery((const void *)addr, 0, &vq, sizeof(vq)) != 0) return 0;
    if ((uintptr_t)vq.unk02 < addr + len) return 0;
    return (vq.unk04 & 1) != 0;
}

static void crash_sig_handler(int sig, void *info, void *uctx)
{
    // crashfix: a SIGSEGV / SIGBUS inside an armed vcfg_probe_call guard on THIS thread (a plugin read of a game page
    // that vanished after its VirtualQuery check) jumps back to the guard and never returns here: no report, the game
    // lives. Any other fault (unguarded, another thread, si_addr in the NULL page or in the plugin's own module) falls
    // through to the normal report below.
    vcfg_probe_recover(sig, info, uctx);
    if (__atomic_exchange_n(&g_in_crash, 1, __ATOMIC_ACQ_REL) != 0) return;
    flush_map_run();

    char cpath[64], bpath[64], tname[64];
    memset(tname, 0, sizeof(tname));
    scePthreadGetname(scePthreadSelf(), tname);
    int tid = scePthreadGetthreadid();
    uint64_t us = sceKernelGetProcessTime();

    snprintf(cpath, sizeof(cpath), LOG_DIR "/crash-%s.txt", g_title_id);
    snprintf(bpath, sizeof(bpath), LOG_DIR "/boot-%s.txt", g_title_id);
    int fd_c = sceKernelOpen(cpath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    int fd_b = sceKernelOpen(bpath, 0x209 /*O_WRONLY|O_CREAT|O_APPEND*/, 0666);

    crash_load_modules();

    int si_code = info ? *(const int *)((const uint8_t *)info + 8) : 0;
    uintptr_t si_addr = info ? *(const uintptr_t *)((const uint8_t *)info + 0x18) : 0;
    char addr_sym[96] = "?";
    crash_resolve_addr(si_addr, addr_sym, sizeof(addr_sym));

    char cid_up[17] = "unknown";   /* the VCFG ID as the launcher header shows it: upper-case hex */
    if (g_vs.cid[0]) {
        int k = 0;
        for (; k < 16 && g_vs.cid[k]; k++) cid_up[k] = (g_vs.cid[k] >= 'a' && g_vs.cid[k] <= 'f') ? (char)(g_vs.cid[k] - 32) : g_vs.cid[k];
        cid_up[k] = 0;
    }

    crash_write_both(fd_c, fd_b,
        "\n=== CRASH %s (sig=%d code=%d) at %llu.%03llus | flips=%u vo_flips=%u in_submit=%d alloc_fail=%u shave=%d tight=%d | tid=%d '%s' ===\n"
        "  BUILD: version=" VCFG_TRACE_VERSION " engine=classic\n"   /* a crash file outlives the version that wrote it */
        "  console_id: %s\n"                                           /* the launcher's VCFG ID (lookup.py --cid) */
        "  plugin_version: " VCFG_TRACE_VERSION "\n"                   /* the launcher's crash upload header reads it */
        "  FAULT_ADDR: si_addr=0x%016lx (%s)\n",
        sig_name_str(sig), sig, si_code,
        (unsigned long long)(us / 1000000ull), (unsigned long long)(us / 1000ull % 1000ull),
        g_flips, g_vo_submit_flips, vcfg_in_submit_get(), g_dbg_alloc_fail, g_shave_n, g_mem_tight, tid, tname,
        cid_up, (unsigned long)si_addr, addr_sym);

    {
        OrbisKernelVirtualQueryInfo vq_si;
        memset(&vq_si, 0, sizeof(vq_si));
        if (si_addr && sceKernelVirtualQuery((const void *)si_addr, 0, &vq_si, sizeof(vq_si)) == 0) {
            crash_write_both(fd_c, fd_b,
                "  VM_QUERY(si_addr): va=0x%lx..0x%lx prot=0x%x is_flex=%d is_dm=%d name='%s'\n",
                (unsigned long)(uintptr_t)vq_si.unk01, (unsigned long)(uintptr_t)vq_si.unk02,
                (unsigned)vq_si.unk04,
                (int)vq_si.isFlexibleMemory, (int)vq_si.isDirectMemory, vq_si.name);
        } else {
            crash_write_both(fd_c, fd_b, "  VM_QUERY(si_addr): UNMAPPED (0x%016lx)\n", (unsigned long)si_addr);
        }
        if (uctx) {
            uintptr_t rip_val = (uintptr_t)((const uint64_t *)uctx)[28];
            OrbisKernelVirtualQueryInfo vq_rip;
            memset(&vq_rip, 0, sizeof(vq_rip));
            if (rip_val && sceKernelVirtualQuery((const void *)rip_val, 0, &vq_rip, sizeof(vq_rip)) == 0) {
                crash_write_both(fd_c, fd_b,
                    "  VM_QUERY(RIP):     va=0x%lx..0x%lx prot=0x%x is_flex=%d is_dm=%d name='%s'\n",
                    (unsigned long)(uintptr_t)vq_rip.unk01, (unsigned long)(uintptr_t)vq_rip.unk02,
                    (unsigned)vq_rip.unk04,
                    (int)vq_rip.isFlexibleMemory, (int)vq_rip.isDirectMemory, vq_rip.name);
            }
        }
        size_t dm_tot = sceKernelGetDirectMemorySize();
        size_t dm_2m = dm_avail_range(0, (long)dm_tot, 0x200000u, NULL);
        size_t dm_4k = dm_avail_range(0, (long)dm_tot, 0x4000u, NULL);
        crash_write_both(fd_c, fd_b,
            "  MEM_STATE: dm_total=0x%zx free_2mb=0x%zx free_16kb=0x%zx | pre_mem=%p(phys=0x%lx sz=0x%zx) pre_work=%p(phys=0x%lx sz=0x%zx) pre_gpu=%p(phys=0x%lx sz=0x%zx)\n"
            "  API_COUNTS: allocs=%u(fail=%u) maps=%u releases=%u batch_maps=%u(fail=%u) shaves=%d(shaved_bytes=0x%zx)\n"
            "  FG_STATE: res=%ux%u pitch=%u fmt=0x%x(sup=%d) ngame=%d nmid=%d mbase=%d nbuf=%d mbuf_state=%d gpu_state=%d pcopy=%d/%d safe=%d/%d\n"
            "  CFG_STATE: fg=%d mode=%d preset=%d shave_mode=%d reg_mode=%d pace_order=%d pcopy_cfg=%d two_buf=%d gv=%d\n",
            dm_tot, dm_2m, dm_4k,
            g_pre_mem, g_pre_mem_phys, g_pre_size,
            g_pre_work, g_pre_work_phys, g_pre_work_sz,
            g_pre_gpu, g_pre_gpu_phys, (size_t)g_gpu_sz,
            g_dbg_allocs, g_dbg_alloc_fail, g_dbg_maps, g_dbg_releases, g_dbg_batch_maps, g_dbg_batch_fail,
            g_shave_n, total_shaved_bytes(),
            g_bw, g_bh, g_pitch, g_attr.format, g_fmt_supported,
            g_ngame, g_nmid, g_mbase, g_nbuf, g_mbuf_state, g_gpu_state, g_pcopy_avail, g_pcopy_on, g_safe, g_safe_active,
            g_cfg.framegen, g_cfg.mode, g_cfg.preset, g_cfg.shave_mode, g_cfg.reg_mode, g_cfg.pace_order,
            g_cfg.present_copy, g_cfg.two_buffer, g_cfg.game_vectors);
    }

    if (si_addr >= 32 && crash_addr_readable(si_addr - 32, 64)) {
        const uint8_t *ip = (const uint8_t *)(si_addr - 32);
        crash_write_both(fd_c, fd_b,
            "  BYTES[si_addr-32..-17]: %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x\n"
            "  BYTES[si_addr-16.. +7]: %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x | <%02x %02x %02x %02x %02x %02x %02x %02x>\n",
            ip[0], ip[1], ip[2], ip[3], ip[4], ip[5], ip[6], ip[7],
            ip[8], ip[9], ip[10], ip[11], ip[12], ip[13], ip[14], ip[15],
            ip[16], ip[17], ip[18], ip[19], ip[20], ip[21], ip[22], ip[23],
            ip[24], ip[25], ip[26], ip[27], ip[28], ip[29], ip[30], ip[31],
            ip[32], ip[33], ip[34], ip[35], ip[36], ip[37], ip[38], ip[39]);
    }

    // Dump all 36 qwords of ucontext_t (verified on PS4 OrbisOS: uc[17]=RBP, uc[28]=RIP, uc[30]=RFLAGS, uc[31]=RSP)
    if (uctx) {
        const uint64_t *uc = (const uint64_t *)uctx;
        crash_write_both(fd_c, fd_b, "  UCONTEXT QWORDS (0..35):\n");
        uintptr_t best_rsp = 0;
        for (int i = 0; i < 36; i++) {
            uintptr_t v = (uintptr_t)uc[i];
            if (!v) continue;
            char sym[96] = "";
            int resolved = crash_resolve_addr(v, sym, sizeof(sym));
            crash_write_both(fd_c, fd_b, "    uc[%2d] (+0x%03x) = 0x%016lx%s%s\n",
                             i, i * 8, (unsigned long)v, resolved ? "  -> " : "", sym);
            if (i >= 9 && i <= 23 && v >= 0x1000000000ul && v < 0x2500000000ul && crash_addr_readable(v - 32, 96)) {
                const uint32_t *mw = (const uint32_t *)((v & ~3ul) - 32);
                crash_write_both(fd_c, fd_b,
                    "      MEM[uc[%d]-32..+60]: %08x %08x %08x %08x %08x %08x %08x %08x | <%08x %08x %08x %08x> %08x %08x %08x %08x %08x %08x %08x %08x %08x %08x %08x %08x\n",
                    i,
                    mw[0], mw[1], mw[2], mw[3], mw[4], mw[5], mw[6], mw[7],
                    mw[8], mw[9], mw[10], mw[11], mw[12], mw[13], mw[14], mw[15],
                    mw[16], mw[17], mw[18], mw[19], mw[20], mw[21], mw[22], mw[23]);
            }
            if (v >= 0x700000000ul && v < 0x800000000ul && (v & 7u) == 0 && crash_addr_readable(v, 128)) {
                if (!best_rsp || i == 31) best_rsp = v;
            }
        }
        if (best_rsp) {
            const uintptr_t *sp = (const uintptr_t *)best_rsp;
            crash_write_both(fd_c, fd_b, "  STACK BACKTRACE (from RSP=0x%lx):\n", (unsigned long)best_rsp);
            int hits = 0;
            for (int i = 0; i < 96 && hits < 24; i++) {
                if (!crash_addr_readable((uintptr_t)&sp[i], 8)) break;
                char sym[96];
                if (crash_resolve_addr(sp[i], sym, sizeof(sym))) {
                    crash_write_both(fd_c, fd_b, "    [rsp+0x%03x] 0x%016lx (%s)\n", i * 8, (unsigned long)sp[i], sym);
                    hits++;
                }
            }
        }
    }

    crash_write_both(fd_c, fd_b, "  LOADED MODULES (%d):\n", g_crash_nmods);
    for (int i = 0; i < g_crash_nmods; i++) {
        crash_write_both(fd_c, fd_b, "    [%2d] %-28s seg0=0x%lx..0x%lx seg1=0x%lx..0x%lx\n",
                         i, g_crash_mods[i].name,
                         (unsigned long)g_crash_mods[i].base0, (unsigned long)g_crash_mods[i].end0,
                         (unsigned long)g_crash_mods[i].base1, (unsigned long)g_crash_mods[i].end1);
    }

    uint32_t rw = __atomic_load_n(&g_api_ring_w, __ATOMIC_ACQUIRE);
    uint32_t rstart = rw > API_RING_N ? rw - API_RING_N : 0;
    crash_write_both(fd_c, fd_b, "  LAST API CALLS (%u total):\n", rw);
    for (uint32_t i = rstart; i < rw; i++) {
        crash_write_both(fd_c, fd_b, "    %s\n", g_api_ring[i % API_RING_N]);
    }
    // GAME OOM: SIGSEGV code=2 (SEGV_ACCERR) in a prot=0 anon reservation within GAME_OOM_CRASH_WINDOW_US after a
    // 0x80020023 for a chunk of 16 MB or more returned to the game: the game wrote into the chunk it did not get
    // (its own out-of-memory), not a shave fault.
    g_crash_game_oom = 0;
    {
        uint64_t oom_us = g_game_oom_us;
        size_t oom_len = g_game_oom_len;
        if (sig == 11 && si_code == 2 && si_addr && oom_us && oom_len >= GAME_OOM_MIN_LEN && us >= oom_us &&
            us - oom_us <= GAME_OOM_CRASH_WINDOW_US) {
            OrbisKernelVirtualQueryInfo vq_oom;
            memset(&vq_oom, 0, sizeof(vq_oom));
            if (sceKernelVirtualQuery((const void *)si_addr, 0, &vq_oom, sizeof(vq_oom)) == 0 && vq_oom.unk04 == 0 &&
                !vq_oom.isFlexibleMemory && !vq_oom.isDirectMemory && strncmp(vq_oom.name, "anon", 4) == 0) {
                g_crash_game_oom = 1;
                crash_write_both(fd_c, fd_b,
                    "  GAME_OOM: last AllocDM fail at %llu.%03llus (len=0x%zx, %llu ms before the crash, alloc_fail=%u), "
                    "fault in prot=0 '%s' -> the game's own out-of-memory; SELF-ADAPT does not roll the shave back\n",
                    (unsigned long long)(oom_us / 1000000ull), (unsigned long long)(oom_us / 1000ull % 1000ull),
                    oom_len, (unsigned long long)((us - oom_us) / 1000ull), g_dbg_alloc_fail, vq_oom.name);
            }
        }
    }
    // Crash-driven self-adaptation: persist automatic workaround in adapt-<TITLE>.ini for the next start.
    // Never mutate adapt-<TITLE>.ini when the fault originated inside a third-party PRX plugin (e.g. game_patch.prx, OxagonLite_156.prx).
    char tp_mod[64] = "";
    uintptr_t rip_check = uctx ? (uintptr_t)((const uint64_t *)uctx)[28] : 0;
    int is_tp_fault = crash_resolve_third_party_mod(rip_check, tp_mod, sizeof(tp_mod)) ||
                      crash_resolve_third_party_mod(si_addr, tp_mod, sizeof(tp_mod));
    if (is_tp_fault) {
        crash_write_both(fd_c, fd_b,
            "  THIRD_PARTY_PRX_FAULT: module='%s' (external plugin crash; SELF-ADAPT skipped)\n", tp_mod);
    } else if (strncmp(g_title_id, "CUSA", 4) == 0) {
#ifdef PRODIAG_ENABLED
        if (g_pro_try_active || (g_pro_cv_active && !g_pro_cv_cleared)) {   // PROTRY: a canvas try before it survived
            char sp[96], sb[64];
            snprintf(sp, sizeof(sp), LOG_DIR "/%s-%s.strike", g_pro_strike_kind, g_title_id);   // PROPATH: pro_try / pro_cls
            int sn = snprintf(sb, sizeof(sb), "crash sig=%d flips=%u\n", sig, g_flips);
            int fd_p = sceKernelOpen(sp, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
            if (fd_p >= 0 && sn > 0) {
                sceKernelWrite(fd_p, sb, (size_t)sn < sizeof(sb) ? (size_t)sn : sizeof(sb) - 1u);
                sceKernelClose(fd_p);
            }
            crash_write_both(fd_c, fd_b,
                "  PRODIAG watchdog: crash during pro_try (sig=%d flips=%u) -> wrote %s (disables pro_try for %s)\n",
                sig, g_flips, sp, g_title_id);
        }
#endif
        char apath[64], abuf[384];
        snprintf(apath, sizeof(apath), LOG_DIR "/adapt-%s.ini", g_title_id);
        // The field signature only (CUSA07820 base PS4, 10 crashes: SIGBUS in game code ~40 ms after this boot's audio_fix
        // pre-shave, alloc_fail=0, flips=0) latches audio_fix_off = 1; adapt_audio_fix_latch (main.c) then boots without
        // the default audio_fix. CUSA10249 is excluded: its audio_fix also drives the boot budget (cusa10249_audio_fix).
        // Only a SIGBUS within 2 s of the pre-shave, before FG injection, with no refused game allocation this boot
        // (g_dbg_alloc_fail: an out-of-memory crash, not the pre-shave's) and no game OOM counts: other early crashes
        // must not silence base-PS4 audio for good.
        int af_off_new = sig == 10 /*SIGBUS*/ && g_af_preshave_len && g_af_preshave_us && us >= g_af_preshave_us &&
                         us - g_af_preshave_us <= 2000000ull && !g_adapt_audio_fix_off && strcmp(g_title_id, "CUSA10249") != 0 &&
                         vcfg_in_family(g_title_id, "CUSA04529") &&
                         g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS && !g_crash_game_oom &&
                         g_dbg_alloc_fail == 0u;
        if (af_off_new) g_adapt_audio_fix_off = 1;
        // every O_TRUNC writer below keeps audio_fix_off, oom_adapt (an OOMADAPT rollback ran) and oom_fg_off /
        // oom_safe_prev (the 2nd OOMADAPT crash turned FG off; oom_fg_off_expire in main.c has not cleared it yet).
        // oom_adapt as save_adapt_ini (main.c) keeps it: not after a healthy session (600 flips past injection), which
        // dropped it from the file; g_adapt_oom_adapt stays set for this boot and is no longer cleared by a reload.
        int oom_keep = g_adapt_oom_adapt && g_flips < INJECT_AFTER_FLIPS + 600 &&
                       g_vo_submit_flips < INJECT_AFTER_FLIPS + 600;
        char afbuf[96], fgoff[40] = "";
        if (g_adapt_oom_fg_off) snprintf(fgoff, sizeof(fgoff), ADAPT_OOM_FG_OFF_KEYS, g_adapt_oom_safe_prev);
        snprintf(afbuf, sizeof(afbuf), "%s%s%s", g_adapt_audio_fix_off ? "audio_fix_off = 1\n" : "",
                 oom_keep ? "oom_adapt = 1\n" : "", fgoff);
        const char *afoff = afbuf;
        int adapt_written = 0;
        uint64_t big_us = g_oom_big_us;
        int oom_win = big_us && us >= big_us && us - big_us <= OOM_ADAPT_WINDOW_US;
        if (g_oom_adapt_on && (sig == 11 || sig == 4 || sig == 10) && (oom_win || g_oom_big_fail >= OOM_ADAPT_MIN_BIG_FAILS) &&
            !vcfg_in_family(g_title_id, "CUSA11456") && !VCFG_TITLE_IS(g_title_id, "CUSA06782") &&
            !VCFG_TITLE_IS(g_title_id, "CUSA10237") && !(g_cfg.shave_mode < 2 && !g_adapt_shave2_failed)) {
            // OOMADAPT: the CUSA11456 family never runs shave 0 and CUSA06782 maps shave2_failed back to 2: both keep
            // their own rules. CUSA10237 keeps the ENOMEM keep-2 rule below (a rollback to 0 re-adds the 32 MB g_pre_mem:
            // the 2->0->2 oscillation). A start below shave 2 that never failed on 2 takes the base 0->2 step below
            // first (OOMADAPT would leave it on 0 and turn FG off on the next crash). A crash already on the shave-0
            // rollback is the second one: FG off as well, under its own key oom_fg_off (not early_crashes, which never
            // expires on an FG-off start): oom_fg_off_expire (main.c) clears it and puts the safe state back to
            // oom_safe_prev once a start reaches INJECT_AFTER_FLIPS + 600 flips without a crash.
            // second = an earlier OOMADAPT rollback ran (oom_adapt key): shave2_failed alone also comes from a non-OOM rollback
            int second = g_adapt_oom_adapt > 0;
            int ec = g_adapt_early_crashes;   // the loaded count, kept as is (framegen = 0 at >= 2, as save_adapt_ini)
            g_adapt_shave2_failed = 1;
            g_adapt_oom_adapt = 1;
            if (second) {
                // already FG off: keep the first one. g_safe_st_boot: after oom_fg_off_expire, the state it put back
                if (!g_adapt_oom_fg_off) g_adapt_oom_safe_prev = __atomic_load_n(&g_safe_st_boot, __ATOMIC_ACQUIRE);
                g_adapt_oom_fg_off = 1;
                snprintf(fgoff, sizeof(fgoff), ADAPT_OOM_FG_OFF_KEYS, g_adapt_oom_safe_prev);
            }
            int fg_off = adapt_fg_forced_off();   // ec is the loaded g_adapt_early_crashes
            snprintf(afbuf, sizeof(afbuf), "%s%s%s", g_adapt_audio_fix_off ? "audio_fix_off = 1\n" : "", "oom_adapt = 1\n", fgoff);
            int keep_2buf = (g_cfg.present_copy != 2 && (g_cfg.two_buffer > 0 || g_ngame == 2)) ? 1 : 0;
            int keep_vout = (g_cfg.vout_path > 0) ? 1 : 0;
            char ecbuf[40] = "";
            if (ec > 0)
                snprintf(ecbuf, sizeof(ecbuf), "early_crashes = %d\n", ec);
            if (fg_off)
                snprintf(ecbuf + strlen(ecbuf), sizeof(ecbuf) - strlen(ecbuf), "framegen = 0\n");
            int an = snprintf(abuf, sizeof(abuf),
                              "; auto-generated on game OOM crash (oom_adapt)\nadapt_ver = 234\nshave2_failed = 1\n%s%s"
                              "shave_mode = 0\nreg_mode = 0\npace_order = %d\n%s%s",
                              ecbuf, afoff, g_cfg.pace_order, keep_2buf ? "two_buffer = 1\n" : "",
                              keep_vout ? "vout_path = 1\n" : "");
            if (g_cfg.gv_conv >= 0 && an > 0 && an < (int)sizeof(abuf))
                an += snprintf(abuf + an, sizeof(abuf) - (size_t)an, "gv_conv = %d\n", g_cfg.gv_conv);
            if (an >= (int)sizeof(abuf)) an = (int)sizeof(abuf) - 1;   // snprintf returns the untruncated length
            int fd_a = sceKernelOpen(apath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
            if (fd_a >= 0 && an > 0) { sceKernelWrite(fd_a, abuf, (size_t)an); sceKernelClose(fd_a); adapt_written = 1; }
            if (fg_off) {
                char bmarker[64], spath[64];
                snprintf(bmarker, sizeof(bmarker), LOG_DIR "/safe-%s.boot", g_title_id);
                sceKernelUnlink(bmarker);
                snprintf(spath, sizeof(spath), LOG_DIR "/safe-%s.state", g_title_id);
                int fd_s = sceKernelOpen(spath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
                if (fd_s >= 0) { sceKernelWrite(fd_s, "2\n", 2); sceKernelClose(fd_s); }
            }
            char why[64];
            if (oom_win)
                snprintf(why, sizeof(why), "%llu ms after a refused AllocDM of 16 MB+", (unsigned long long)((us - big_us) / 1000ull));
            else
                snprintf(why, sizeof(why), "after %u refused AllocDM of 16 MB+", (unsigned)g_oom_big_fail);
            crash_write_both(fd_c, fd_b,
                "  SELF-ADAPT: oom_adapt: %s %s (last refusal len=0x%zx, flips=%u alloc_fail=%u big=%u) "
                "-> shave_mode=0 (shave2_failed=1)%s in %s for next start\n",
                sig_name_str(sig), why, (size_t)g_game_oom_len, g_flips, g_dbg_alloc_fail, (unsigned)g_oom_big_fail,
                g_adapt_oom_fg_off ? " framegen=0 until a start without a crash (oom_fg_off, 2nd OOM crash)"
                                   : (ec >= 2) ? " framegen=0 (early_crashes)" : "", apath);
        } else if (vcfg_in_family(g_title_id, "CUSA11456") &&
            ((g_flips < INJECT_AFTER_FLIPS + 600 && g_vo_submit_flips < INJECT_AFTER_FLIPS + 600) || g_dbg_alloc_fail > 0)) {
            // CUSA13323 / CUSA11456 always crash at f:0 under shave_mode=0 (early 32 MB g_pre_mem starves BatchMap arenas).
            // Never roll back to shave_mode=0; after 2 consecutive early crashes, disable FG (native mode) to avoid a loop.
            int ec = g_adapt_early_crashes + 1;
            g_adapt_early_crashes = ec;
            int keep_vout = (g_cfg.vout_path > 0) ? 1 : 0;
            int an = snprintf(abuf, sizeof(abuf),
                              "; auto-generated on early crash\nadapt_ver = 234\nearly_crashes = %d\n%s%sshave_mode = 2\nreg_mode = 2\npace_order = 3\n%s",
                              ec, (ec >= 2) ? "framegen = 0\n" : "", afoff,
                              keep_vout ? "vout_path = 1\n" : "");
            if (g_cfg.gv_conv >= 0 && an > 0 && an < (int)sizeof(abuf))
                an += snprintf(abuf + an, sizeof(abuf) - (size_t)an, "gv_conv = %d\n", g_cfg.gv_conv);
            int fd_a = sceKernelOpen(apath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
            if (fd_a >= 0 && an > 0) { sceKernelWrite(fd_a, abuf, (size_t)an); sceKernelClose(fd_a); adapt_written = 1; }
            char bmarker[64];
            snprintf(bmarker, sizeof(bmarker), LOG_DIR "/safe-%s.boot", g_title_id);
            sceKernelUnlink(bmarker);
            if (ec >= 2) {
                char spath[64];
                snprintf(spath, sizeof(spath), LOG_DIR "/safe-%s.state", g_title_id);
                int fd_s = sceKernelOpen(spath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
                if (fd_s >= 0) { sceKernelWrite(fd_s, "2\n", 2); sceKernelClose(fd_s); }
            }
            crash_write_both(fd_c, fd_b,
                "  SELF-ADAPT: crash (flips=%u alloc_fail=%u early_crashes=%d) -> %s in %s for next start\n",
                g_flips, g_dbg_alloc_fail, ec,
                (ec >= 2) ? "disabled FG (native mode after 2 consecutive early crashes)" : "kept shave_mode=2 reg_mode=2",
                apath);
        } else if ((g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS) ||
            (g_cfg.shave_mode == 2 && g_flips < INJECT_AFTER_FLIPS + 600 && g_vo_submit_flips < INJECT_AFTER_FLIPS + 600) ||
            (g_dbg_alloc_fail > 0 && (g_cfg.shave_mode < 2 || g_cfg.reg_mode < 2 || g_cfg.shave_mode == 2))) {
            int next_shave = g_cfg.shave_mode;
            int next_reg = g_cfg.reg_mode;
            int rollback_shave2 = 0;
            int enomem_keep2 = 0;   // shave-2 start failed on ENOMEM: keep 2/2, count it, FG off after 2 in a row
            int enomem_early = 0;   // that ENOMEM crash came before frame INJECT_AFTER_FLIPS + 600 (a failed start)
            int ec = g_adapt_early_crashes;
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
            if (VCFG_TITLE_IS(g_title_id, "CUSA06782")) {
                if (g_cfg.shave_mode <= 0) next_shave = 2;
                if (g_cfg.reg_mode <= 0)   next_reg = 2;
                g_adapt_shave2_failed = 0;
            } else if (g_cfg.shave_mode == 2 && g_dbg_alloc_fail > 0 &&
                       (g_crash_game_oom || (g_game_oom_us && us >= g_game_oom_us &&
                                             us - g_game_oom_us <= GAME_OOM_KEEP2_WINDOW_US && g_game_oom_flips > 0))) {
                // ENOMEM under shave_mode=2: a rollback to 0 re-adds the early 32 MB g_pre_mem and makes the pressure
                // worse (CUSA10237: 2->0->2 oscillation, 7 crashes in a row). Keep 2/2; after 2 consecutive failed
                // starts write framegen = 0 (same rule as early_crashes >= 2 above). A late ENOMEM crash (a healthy
                // session) is not a failed start: early_crashes stays as loaded (no increment, no reset), no new framegen = 0.
                // GAME OOM (g_crash_game_oom: the game ran out of DirectMemory on its own, field RCA 2026-12-06) is
                // ENOMEM-class: the refused AllocDM it follows is counted in g_dbg_alloc_fail, so it takes this rule too.
                // ENOMEM-class only: a GAME OOM, or a crash within GAME_OOM_KEEP2_WINDOW_US of a refusal stamped after
                // the first flip (CUSA10237 20261206_123802: SIGILL 3.3 s after the refused AllocDM at f:242). A refusal
                // long before the crash, or during boot before any flip, is no ENOMEM evidence: the base rollback below.
                enomem_early = g_flips < INJECT_AFTER_FLIPS + 600 && g_vo_submit_flips < INJECT_AFTER_FLIPS + 600;
                if (enomem_early) {
                    ec = g_adapt_early_crashes + 1;
                    g_adapt_early_crashes = ec;
                }
                enomem_keep2 = 1;
                next_reg = 2;
            } else if (g_cfg.shave_mode == 2) {
                next_shave = 0;
                next_reg = 0;
                rollback_shave2 = 1;
                g_adapt_shave2_failed = 1;
            } else if (!g_adapt_shave2_failed && (g_cfg.shave_mode < 2 || g_cfg.reg_mode < 2)) {
                next_shave = 2;
                next_reg = 2;
            }
            if (next_shave != g_cfg.shave_mode || next_reg != g_cfg.reg_mode || rollback_shave2 || enomem_keep2) {
                int keep_2buf = (g_cfg.present_copy != 2 && (g_cfg.two_buffer > 0 || g_ngame == 2)) ? 1 : 0;
                int keep_vout = (g_cfg.vout_path > 0) ? 1 : 0;
                char ecbuf[40] = "";
                // as save_adapt_ini (main.c) writes them: O_TRUNC below would drop the loaded counter / framegen = 0
                if (ec > 0)
                    snprintf(ecbuf, sizeof(ecbuf), "early_crashes = %d\n%s", ec, (ec >= 2) ? "framegen = 0\n" : "");
                int an = snprintf(abuf, sizeof(abuf),
                                  "; auto-generated on boot/alloc crash\nadapt_ver = 234\n%s%s%sshave_mode = %d\nreg_mode = %d\npace_order = %d\n%s%s",
                                  rollback_shave2 ? "shave2_failed = 1\n" : "", ecbuf, afoff,
                                  next_shave, next_reg, g_cfg.pace_order,
                                  keep_2buf ? "two_buffer = 1\n" : "",
                                  keep_vout ? "vout_path = 1\n" : "");
                if (g_cfg.gv_conv >= 0 && an > 0 && an < (int)sizeof(abuf))
                    an += snprintf(abuf + an, sizeof(abuf) - (size_t)an, "gv_conv = %d\n", g_cfg.gv_conv);
                if (an >= (int)sizeof(abuf)) an = (int)sizeof(abuf) - 1;   // snprintf returns the untruncated length
                int fd_a = sceKernelOpen(apath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
                if (fd_a >= 0 && an > 0) { sceKernelWrite(fd_a, abuf, (size_t)an); sceKernelClose(fd_a); adapt_written = 1; }
                if (!rollback_shave2) {
                    char bmarker[64];
                    snprintf(bmarker, sizeof(bmarker), LOG_DIR "/safe-%s.boot", g_title_id);
                    sceKernelUnlink(bmarker);
                }
                const char *note = "";
                if (rollback_shave2)
                    note = " (rollback shave2_failed=1)";
                else if (enomem_keep2 && !enomem_early)
                    note = " (late ENOMEM: kept shave2, early_crashes unchanged)";
                else if (enomem_keep2 && ec >= 2)
                    note = " (ENOMEM: kept shave2, framegen=0 after 2 failed starts)";
                else if (enomem_keep2)
                    note = " (ENOMEM: kept shave2, no rollback)";
                crash_write_both(fd_c, fd_b,
                    "  SELF-ADAPT: %scrash (flips=%u alloc_fail=%u) -> wrote shave_mode=%d reg_mode=%d%s to %s for next start\n",
                    (enomem_keep2 && g_crash_game_oom) ? "game OOM " : "", g_flips, g_dbg_alloc_fail, next_shave, next_reg,
                    note, apath);
            }
        } else if ((g_flips >= INJECT_AFTER_FLIPS && g_flips < INJECT_AFTER_FLIPS + 600) ||
                   (g_vo_submit_flips >= INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS + 600)) {
            int next_pace = (g_cfg.pace_order == 2) ? 3 : (g_last_pace_pre ? 2 : 1);
            int keep_2buf = (g_cfg.present_copy != 2 && (g_cfg.two_buffer > 0 || g_ngame == 2)) ? 1 : 0;
            int keep_vout = (g_cfg.vout_path > 0) ? 1 : 0;
            int pec = g_adapt_early_crashes;   // kept as save_adapt_ini (main.c) writes it: O_TRUNC would drop it
            char pecbuf[40] = "";
            if (pec > 0)
                snprintf(pecbuf, sizeof(pecbuf), "early_crashes = %d\n%s", pec, (pec >= 2) ? "framegen = 0\n" : "");
            int an = snprintf(abuf, sizeof(abuf),
                              "; auto-generated on early FG crash (flips=%u)\nadapt_ver = 234\n%s%s%sshave_mode = %d\nreg_mode = %d\npace_order = %d\n%s%s",
                              g_flips, g_adapt_shave2_failed ? "shave2_failed = 1\n" : "", pecbuf, afoff,
                              g_cfg.shave_mode, g_cfg.reg_mode, next_pace,
                              keep_2buf ? "two_buffer = 1\n" : "",
                              keep_vout ? "vout_path = 1\n" : "");
            if (g_cfg.gv_conv >= 0 && an > 0 && an < (int)sizeof(abuf))
                an += snprintf(abuf + an, sizeof(abuf) - (size_t)an, "gv_conv = %d\n", g_cfg.gv_conv);
            if (an >= (int)sizeof(abuf)) an = (int)sizeof(abuf) - 1;   // snprintf returns the untruncated length
            int fd_a = sceKernelOpen(apath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
            if (fd_a >= 0 && an > 0) { sceKernelWrite(fd_a, abuf, (size_t)an); sceKernelClose(fd_a); adapt_written = 1; }
            crash_write_both(fd_c, fd_b,
                "  SELF-ADAPT: crash during early FG (flips=%u, pace_pre=%d) -> wrote pace_order=%d to %s for next start\n",
                g_flips, g_last_pace_pre, next_pace, apath);
        }
        if (af_off_new) {
            if (!adapt_written) {   // no rule above rewrote the file: append, the keys already in it stay
                static const char k_af_off[] = "\naudio_fix_off = 1\n";   // leading \n: the file may lack a final newline
                int fd_a = sceKernelOpen(apath, 0x209 /*O_WRONLY|O_CREAT|O_APPEND*/, 0666);
                if (fd_a >= 0) { sceKernelWrite(fd_a, k_af_off, sizeof(k_af_off) - 1u); sceKernelClose(fd_a); }
            }
            crash_write_both(fd_c, fd_b,
                "  SELF-ADAPT: early crash after the audio_fix pre-shave (flips=%u alloc_fail=%u) -> audio_fix_off = 1 in %s for next start\n",
                g_flips, g_dbg_alloc_fail, apath);
        }
    }
    crash_write_both(fd_c, fd_b, "=== END CRASH REPORT ===\n");

    if (fd_c >= 0) sceKernelClose(fd_c);
    if (fd_b >= 0) sceKernelClose(fd_b);
    vcfg_trace_crash_flush();   // the ring lines the IO thread has not written yet (raw syscalls, bounded lock tries)
    {   // session summary, end "crash", after the trace flush (the report and trace come first): integer snprintf into
        // static buffers and raw kernel I/O only, as this report above
        VcfgSession *ss = &g_vs_s_crash;
        vs_init(ss);
        ses_collect(ss, us);
        ss->sig = sig;
        ss->code = si_code;
        vs_str(ss->thread, sizeof(ss->thread), tname);
        char rs[96];
        uintptr_t rip = uctx ? (uintptr_t)((const uint64_t *)uctx)[28] : 0;
        if (rip && crash_resolve_addr(rip, rs, sizeof(rs))) {   // "module+0xoff" (module[seg1]+0x.. kept as the module)
            char *plus = strstr(rs, "+0x");
            if (plus) {
                *plus = 0;
                char *sp = strchr(plus + 1, ' ');
                if (sp) *sp = 0;
                vs_str(ss->module, sizeof(ss->module), rs);
                vs_str(ss->off, sizeof(ss->off), plus + 1);
            }
        }
        if (us >= g_vs.t0_us) ss->t_crash = (int)((us - g_vs.t0_us) / 1000000ull);
        ss->game_oom = g_crash_game_oom != 0;
        vs_crash(ss, us);
    }

    OrbisSigaction dsa;
    memset(&dsa, 0, sizeof(dsa));
    sigaction(sig, &dsa, NULL);
}

static void crash_handlers_install(void)
{
    for (size_t i = 0; i < sizeof(k_crash_sigs) / sizeof(k_crash_sigs[0]); i++) {
        int sig = k_crash_sigs[i];
        OrbisSigaction sa, osa;
        memset(&sa, 0, sizeof(sa));
        memset(&osa, 0, sizeof(osa));
        sa.sa_handler = crash_sig_handler;
        sa.sa_flags = 0x0040 /*SA_SIGINFO*/ | 0x0010 /*SA_NODEFER*/;
        if (sigaction(sig, &sa, &osa) == 0 && osa.sa_handler != crash_sig_handler)
            g_old_sa[sig] = osa;
    }
}

// crashfix: the probe guard (probe_guard.h) recovers only through crash_sig_handler. IO thread, about every 5 s while
// the crash handlers are on (g_dbg_hooks): one query of the SIGSEGV action; a handler that is not ours (the game or
// another plugin replaced it) is logged once. Nothing is reinstalled or chained.
static void crash_handler_watch(uint64_t now_us)
{
    static uint64_t t_next;
    static int logged;
    if (logged || !g_dbg_hooks || now_us < t_next) return;
    t_next = now_us + 5000000ull;
    OrbisSigaction cur;
    memset(&cur, 0, sizeof(cur));
    if (sigaction(11 /*SIGSEGV*/, NULL, &cur) != 0 || cur.sa_handler == crash_sig_handler) return;
    logged = 1;
    lg("probe guard off: SIGSEGV handler replaced (now %p)\n", (void *)cur.sa_handler);
}

static int debug_log_on(void)               // raw kernel calls: stdio inside plugin_load faults
{
    int fd = sceKernelOpen(LOG_DIR "/debug_log", 0 /*O_RDONLY*/, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}

// The host test harnesses (test_lowmem_valve, test_real_traces, ...) extract from this line on: keep it the first
// line of the dm_avail_query / dm_avail_range block.
static size_t dm_avail_range(long s, long e, size_t align, off_t *start_out);

// sceKernelAvailableDirectMemorySize over [s, e): its return code (0 = ok, 0x8002000c ENOMEM = no free range of this
// alignment, anything else = the query failed). *size_out is 0 and *start_out 0 unless it returned 0.
static int32_t dm_avail_query(long s, long e, size_t align, off_t *start_out, size_t *size_out)
{
    off_t start = 0; size_t size = 0;
    int32_t r;
    if (g_dm_hooks) {
        r = HOOK_CONTINUE(sceKernelAvailableDirectMemorySize,
                          int32_t (*)(off_t, off_t, size_t, off_t *, size_t *),
                          (off_t)s, (off_t)e, align, &start, &size);
    } else {
        r = ((int32_t (*)(off_t, off_t, size_t, off_t *, size_t *))(void *)sceKernelAvailableDirectMemorySize)(
            (off_t)s, (off_t)e, align, &start, &size);
    }
    if (start_out) *start_out = r == 0 ? start : 0;
    if (size_out) *size_out = r == 0 ? size : 0;
    return r;
}

// As dm_avail_query, 0 bytes on any error (a failed query and "no memory" look the same: logs and estimates only).
static size_t dm_avail_range(long s, long e, size_t align, off_t *start_out)
{
    size_t size = 0;
    dm_avail_query(s, e, align, start_out, &size);
    return size;
}

static void a10249_log_budget(const char *tag)
{
    if (!cusa04529_audio_title()) return;
    size_t flex_av = 0;
    ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
    size_t dm_sz = sceKernelGetDirectMemorySize();
    size_t free_dm_2m = dm_avail_range(0, (long)dm_sz, 0x200000u, NULL);
    size_t free_dm_64k = dm_avail_range(0, (long)dm_sz, 0x10000u, NULL);
    STAGE("A%s audio_fix=%d [%s]: flex_av=0x%zx free_dm_2m=0x%zx free_dm_64k=0x%zx pre_mem=%p(0x%zx@0x%lx) pre_gpu=%p(@0x%lx) pre_work=%p(0x%zx@0x%lx)",
          g_title_id + 4, g_cfg.audio_fix, tag, flex_av, free_dm_2m, free_dm_64k,
          g_pre_mem, g_pre_size, g_pre_mem_phys, g_pre_gpu, g_pre_gpu_phys, g_pre_work, g_pre_work_sz, g_pre_work_phys);
}

int32_t sceVideoOutOpen_hook(int32_t u, int32_t bus, int32_t idx, const void *p)
{
    flush_map_run();
    int32_t r = HOOK_CONTINUE(sceVideoOutOpen, int32_t (*)(int32_t, int32_t, int32_t, const void *), u, bus, idx, p);
    api_ring_push("VideoOutOpen(u=%d bus=%d idx=%d) = %d", u, bus, idx, r);
    STAGE("game VideoOutOpen(user=%d bus=%d index=%d param=%p) = %d", u, bus, idx, p, r);
    return r;
}
int32_t sceVideoOutClose_hook(int32_t h)
{
    flush_map_run();
    release_pbuf();
    STAGE("game VideoOutClose(handle=%d)", h);
    int32_t r = HOOK_CONTINUE(sceVideoOutClose, int32_t (*)(int32_t), h);
    api_ring_push("VideoOutClose(h=%d) = 0x%08x", h, (unsigned)r);
    STAGE("game VideoOutClose done = 0x%08x", (unsigned)r);
    return r;
}

static int try_recover_hibernated_work(void);

// Atomically gate FG submission (g_mem_hibernating = 1) and wait up to 25 ms (50 x 500 us) for any
// in-flight FG command buffer (*g_done != g_last_seq) to finish writing g_work / g_mid before
// releasing physical DirectMemory at runtime (g_flips > 0).
static void valve_hibernate_and_drain_gpu(void)
{
    uint32_t tot_flips = g_flips + g_vo_submit_flips;
    __atomic_store_n(&g_hibernated_at_flip, tot_flips ? tot_flips : 1u, __ATOMIC_RELEASE);
    g_hibernated_releases_base = __atomic_load_n(&g_dbg_releases, __ATOMIC_ACQUIRE);
    __atomic_store_n(&g_mem_hibernating, 1, __ATOMIC_SEQ_CST);
    if (tot_flips > 0 || g_gpu_state > 0) {
        for (int wait_i = 0; wait_i < 50; wait_i++) {
            volatile uint32_t *done_ptr = (volatile uint32_t *)__atomic_load_n(&g_done, __ATOMIC_ACQUIRE);
            uint32_t target_seq = __atomic_load_n(&g_last_seq, __ATOMIC_ACQUIRE);
            if (!done_ptr || *done_ptr == target_seq) break;
            __atomic_add_fetch(&g_gpu_drain_waits, 1u, __ATOMIC_RELAXED);
            sceKernelUsleep(500);
        }
    }
}

static int hibernate_work_dm(long s, long e, size_t eff_align)
{
    int has_work_dm = (g_pre_work && g_pre_work_phys >= 0 &&
                       g_pre_work_phys < e && g_pre_work_phys + (long)g_pre_work_sz > s &&
                       !(eff_align >= 0x200000u && g_pre_work_phys + (long)g_pre_work_sz <= g_low_sub2mb_end));
    if (!has_work_dm) return 0;
    long work_2mb_page = g_pre_work_phys & ~0x1FFFFFL;
    g_hibernated_work_sz = g_pre_work_sz ? g_pre_work_sz : WORK_SZ_8;
    valve_hibernate_and_drain_gpu();
    __atomic_add_fetch(&g_mem_hibernate_count, 1u, __ATOMIC_ACQ_REL);
    // Canvas (review item 8): release_early_work frees nothing while the canvas frame is still on the GPU (it reads
    // and writes the pool). Wait up to 100 ms more for it, once per hibernation (a frame that never finishes, e.g.
    // after a submit failure, must not stall every allocation of the game). The wait runs before g_own_alloc++:
    // while that counter is raised the allocation hooks of the game's other threads skip the valve and the shave.
    for (int i = 0; i < 200 && !g_hib_cv_vain && canvas_release_blocked(); i++) {
        __atomic_add_fetch(&g_gpu_drain_waits, 1u, __ATOMIC_RELAXED);
        sceKernelUsleep(500);
    }
    g_own_alloc++;
    release_early_work();
    if (g_pre_work) {   // nothing was given back: say so, the caller does not retry the game's allocation with it
        g_hib_cv_vain = 1;
        g_own_alloc--;
        STAGE("memory valve (step 2 hibernation): work memory NOT released at flip %u (canvas frame still on the GPU, "
              "waits=%u): FG paused, the memory stays ours", g_hibernated_at_flip, g_gpu_drain_waits);
        return 0;
    }
    g_hib_cv_vain = 0;
    if (g_gpu_state == 0 && !g_gpu && !g_mon && g_pre_gpu && g_pre_gpu_phys >= 0 &&
        (g_pre_gpu_phys & ~0x1FFFFFL) == work_2mb_page && eff_align >= 0x200000u) {
        release_early_gpu();
    }
    g_own_alloc--;
    STAGE("memory valve (step 2 hibernation): drained GPU (waits=%u) and released g_work_phys at flip %u",
          g_gpu_drain_waits, g_hibernated_at_flip);
    return 1;
}

// The work block safe_try_activate took from FlexibleMemory after the memory valve (g_valve_flex_work 1) goes back to a
// game FlexibleMemory tail that does not fit otherwise: FG pauses like in hibernate_work_dm, and
// try_recover_hibernated_work_at brings it back from DirectMemory only (state 2). Returns 1 when it was released.
static int hibernate_flex_work(void)
{
    if (g_valve_flex_work != 1 || !g_pre_work || g_pre_work_phys >= 0) return 0;
    g_hibernated_work_sz = g_pre_work_sz ? g_pre_work_sz : WORK_SZ_8;
    valve_hibernate_and_drain_gpu();
    __atomic_add_fetch(&g_mem_hibernate_count, 1u, __ATOMIC_ACQ_REL);
    // 2 before the release: release_early_work clears 1 once the block is gone, and the flag must not read 0 (the
    // overlay or recovery taking FlexibleMemory) while the block goes to the game (third Fable review).
    g_valve_flex_work = 2;
    g_own_alloc++;
    release_early_work();
    g_own_alloc--;
    if (g_pre_work) {   // the GPU still reads it: FG stays paused, recovery hands it back after 180 flips
        g_valve_flex_work = 1;
        STAGE("memory valve: FlexibleMemory work block NOT released for the game tail at flip %u (waits=%u)",
              g_hibernated_at_flip, g_gpu_drain_waits);
        return 0;
    }
    STAGE("memory valve: FlexibleMemory work block released for the game tail at flip %u (waits=%u), FG paused",
          g_hibernated_at_flip, g_gpu_drain_waits);
    return 1;
}

static void shrink_early_mem_to_ex(size_t keep, int mark_tight)
{
    if (!g_pre_mem || g_pre_size <= keep) return;
    if (g_flips > 0 || g_gpu_state > 0) valve_hibernate_and_drain_gpu();
    size_t drop = g_pre_size - keep;
    long new_phys = g_pre_mem_phys + (long)drop;
    int um = sceKernelMunmap(g_pre_mem, g_pre_size);
    g_own_alloc++;
    int rr = um == 0 ? sceKernelReleaseDirectMemory(g_pre_mem_phys, drop) : -1;
    void *new_va = NULL;
    int mr = (um == 0 && rr == 0) ? sceKernelMapDirectMemory(&new_va, keep, 0x33, 0, new_phys, 0x200000) : -1;
    g_own_alloc--;
    if (mr == 0 && new_va) {
        STAGE("memory valve: shrunk display 0x%zx -> 0x%zx (released phys=0x%lx..0x%lx, kept phys=0x%lx va=%p)",
              g_pre_size, keep, g_pre_mem_phys, new_phys, new_phys, new_va);
        g_pre_mem = new_va;
        g_pre_mem_phys = new_phys;
        g_pre_size = keep;
        if (mark_tight) g_mem_tight = 1;
        if (mark_tight) s14_reserve_now(keep, "valve");   // not the RegisterBuffers trim to nm buffers
    } else {
        if (um == 0) {
            g_own_alloc++;
            sceKernelReleaseDirectMemory(new_phys, keep);
            g_own_alloc--;
        }
        g_pre_mem = NULL;
        g_pre_mem_phys = 0;
        g_pre_size = 0;
        s14_reserve_now(0, "valve remap failed");
    }
}

static void shrink_early_mem_to(size_t keep)
{
    shrink_early_mem_to_ex(keep, 1);
}

static size_t total_shaved_bytes(void)
{
    size_t sum = 0;
    for (int i = 0; i < g_shave_n; i++) {
        if (g_shaves[i].orig_len > g_shaves[i].real_len)
            sum += g_shaves[i].orig_len - g_shaves[i].real_len;
    }
    return sum;
}

static void refresh_shave_globals(void)
{
    while (g_shave_n > 0 && g_shaves[g_shave_n - 1].orig_len == 0)
        g_shave_n--;
    if (g_shave_n > 0) {
        ShaveEntry *last = &g_shaves[g_shave_n - 1];
        g_shave_phys = last->phys;
        g_shave_real_len = last->real_len;
        g_shave_orig_len = last->orig_len;
        g_shave_type = last->type;
        g_shave_end = last->phys + (long)last->orig_len;
    } else {
        g_shave_phys = 0;
        g_shave_real_len = 0;
        g_shave_orig_len = 0;
        g_shave_type = 0;
        g_shave_end = 0;
    }
}

static void record_shave_entry(long phys, size_t real_len, size_t orig_len, int type)
{
    g_shave_phys = phys;
    g_shave_real_len = real_len;
    g_shave_orig_len = orig_len;
    g_shave_type = type;
    g_shave_end = orig_len ? (phys + (long)orig_len) : 0;
    for (int i = 0; i < g_shave_n; i++) {
        if (g_shaves[i].phys == phys && g_shaves[i].orig_len == orig_len) {
            g_shaves[i].real_len = real_len;
            g_shaves[i].type = type;
            return;
        }
    }
    for (int i = 0; i < g_shave_n; i++) {
        if (g_shaves[i].orig_len == 0) {
            g_shaves[i].phys = phys;
            g_shaves[i].real_len = real_len;
            g_shaves[i].orig_len = orig_len;
            g_shaves[i].type = type;
            return;
        }
    }
    if (g_shave_n < SHAVE_MAX) {
        g_shaves[g_shave_n].phys = phys;
        g_shaves[g_shave_n].real_len = real_len;
        g_shaves[g_shave_n].orig_len = orig_len;
        g_shaves[g_shave_n].type = type;
        g_shave_n++;
    }
}

// Relocate or trim g_pre_mem out of a range-constrained [avoid_s, avoid_e) request when free 2MB-aligned DirectMemory
// exists outside that range, preserving our scanout buffer without blocking the game's fixed-range request.
static int relocate_early_mem_outside(long avoid_s, long avoid_e)
{
    if (!g_pre_mem || !g_pre_size) return 0;
    long pm_s = g_pre_mem_phys;
    long pm_e = g_pre_mem_phys + (long)g_pre_size;
    if (pm_e <= avoid_s || pm_s >= avoid_e) return 0;
    if (g_flips > 0 || g_gpu_state > 0) valve_hibernate_and_drain_gpu();

    // If [avoid_s, avoid_e) only overlaps the upper tail of g_pre_mem (e.g. CUSA08809/CUSA08034 requesting top 2.125 MB
    // 0x127de0000..0x128000000), trim the overlapping tail in-place so g_pre_mem keeps its non-overlapping prefix
    // without moving in physical or virtual memory.
    if (pm_s < avoid_s) {
        long trim_end = avoid_s & ~(long)0x1FFFFF;
        if (trim_end > pm_s && (size_t)(trim_end - pm_s) >= 0x800000u) {
            size_t keep_prefix = ((size_t)(trim_end - pm_s)) & ~(size_t)0x7FFFFFu;
            if (keep_prefix < 0x800000u) keep_prefix = 0x800000u;
            if (keep_prefix < g_pre_size) {
                size_t rel_sz = g_pre_size - keep_prefix;
                long rel_phys = pm_s + (long)keep_prefix;
                int um = sceKernelMunmap((uint8_t *)g_pre_mem + keep_prefix, rel_sz);
                g_own_alloc++;
                int rr = (um == 0) ? sceKernelReleaseDirectMemory(rel_phys, rel_sz) : -1;
                g_own_alloc--;
                if (um == 0 && rr == 0) {
                    STAGE("memory valve: trimmed overlapping tail of g_pre_mem in-place 0x%zx->0x%zx (kept phys=0x%lx..0x%lx, freed 0x%lx..0x%lx for 0x%lx..0x%lx)",
                          g_pre_size, keep_prefix, pm_s, rel_phys, rel_phys, pm_e, avoid_s, avoid_e);
                    g_pre_size = keep_prefix;
                    s14_reserve_now(keep_prefix, "trimmed for a fixed-range request");
                    if (keep_prefix < 0x2000000u) g_mem_tight = 1;
                    return 1;
                }
            }
        }
    }

    size_t dm_sz = sceKernelGetDirectMemorySize();
    long dm_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
    long av_s_al = avoid_s & ~(long)0x1FFFFF;
    size_t keep = g_pre_size > 0x800000u ? 0x800000u : g_pre_size;
    long cand_ranges[3][2] = {
        { (avoid_e + 0x1FFFFFL) & ~(long)0x1FFFFF, dm_e },
        { av_s_al >= (long)keep ? av_s_al - (long)keep : 0L, av_s_al },
        { 0L, av_s_al }
    };
    for (int ci = 0; ci < 3; ci++) {
        long rs = cand_ranges[ci][0], re = cand_ranges[ci][1];
        if (re <= rs || (size_t)(re - rs) < keep) continue;
        long new_phys = 0;
        void *new_va = NULL;
        g_own_alloc++;
        int ar = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                               rs, re, keep, 0x200000u, 3 /*WC_GARLIC*/, &new_phys);
        int mr = (ar == 0) ? HOOK_CONTINUE(sceKernelMapDirectMemory, int32_t (*)(void **, size_t, int, int, long, size_t),
                                           &new_va, keep, 0x33, 0, new_phys, 0x200000u) : -1;
        g_own_alloc--;
        if (ar == 0 && mr == 0 && new_va) {
            memset(new_va, 0, keep);
            int um = sceKernelMunmap(g_pre_mem, g_pre_size);
            if (um == 0) {
                g_own_alloc++;
                sceKernelReleaseDirectMemory(g_pre_mem_phys, g_pre_size);
                g_own_alloc--;
            }
            STAGE("memory valve: relocated display 0x%zx->0x%zx from phys=0x%lx to phys=0x%lx va=%p (outside 0x%lx..0x%lx)",
                  g_pre_size, keep, g_pre_mem_phys, new_phys, new_va, avoid_s, avoid_e);
            g_pre_mem = new_va;
            g_pre_mem_phys = new_phys;
            g_pre_size = keep;
            s14_reserve_now(keep, "relocated for a fixed-range request");
            if (keep < 0x2000000u) g_mem_tight = 1;
            return 1;
        }
        if (ar == 0) {
            g_own_alloc++;
            sceKernelReleaseDirectMemory(new_phys, keep);
            g_own_alloc--;
        }
    }
    return 0;
}

// avail_need (main.c avail_need_bytes, flag /data/bb_probe/avail_need): what the generic late branch of the
// AvailableDirectMemorySize hook below keeps from the game, sized to the canvas rung that will be tried (netpool: scanout
// + control + base with the activation margin). NULL or 0: the flat 8 MB (1 mid buffer), as before.
static size_t (*g_avail_need_fn)(void);

// In shave_mode=2 (LATE ALLOC), plugin_load skipped early DirectMemory allocations. Right when the game's allocations
// are about to consume the final 8 MB of DirectMemory, claim 8 MB at the top of the remaining free range so our
// 1 mid display buffer is preserved and Arena Shaving can back the game's final 8 MB tail with FlexibleMemory.
static void claim_late_pre_mem_8mb(long s, long e)
{
    if (g_pre_mem || g_gpu_state != 0 || g_mbuf_state > 0) return;
    size_t keep = 0x800000u;
    off_t av_start = 0;
    size_t av_sz = dm_avail_range(s, e, 0x200000u, &av_start);
    if (av_sz < keep) return;
    long top_e = ((long)av_start + (long)av_sz) & ~0x1FFFFFL;
    long top_s = top_e - (long)keep;
    if (top_s < s || top_e > e) return;
    long phys = 0;
    void *va = NULL;
    g_own_alloc++;
    int ar = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                           top_s, top_e, keep, 0x200000u, 3 /*WC_GARLIC*/, &phys);
    int mr = (ar == 0) ? HOOK_CONTINUE(sceKernelMapDirectMemory, int32_t (*)(void **, size_t, int, int, long, size_t),
                                       &va, keep, 0x33, 0, phys, 0x200000u) : -1;
    g_own_alloc--;
    if (ar == 0 && mr == 0 && va) {
        memset(va, 0, keep);
        g_pre_mem = va;
        g_pre_mem_phys = phys;
        g_pre_size = keep;
        g_mem_tight = 1;
        STAGE("late reserve (shave_mode=2): claimed 8 MB display buffer at phys=0x%lx va=%p before pool exhaustion", phys, va);
    } else if (ar == 0) {
        sceKernelReleaseDirectMemory(phys, keep);
    }
}

int32_t sceKernelAvailableDirectMemorySize_hook(off_t s, off_t e, size_t align, off_t *startOut, size_t *sizeOut)
{
    int32_t r = HOOK_CONTINUE(sceKernelAvailableDirectMemorySize,
                              int32_t (*)(off_t, off_t, size_t, off_t *, size_t *),
                              s, e, align, startOut, sizeOut);
    if (!g_own_alloc)
        MP_CALL(mp_on_avail(r, s, e, align, startOut ? *startOut : 0, sizeOut ? *sizeOut : 0, __builtin_return_address(0)));
    if (!g_own_alloc && !g_safe_never && !g_fg_off && r == 0 && sizeOut &&
        g_gpu_state == 0 && g_mbuf_state <= 0) {
        // Canvas boot reserve (cv_boot_reserve_title): the canvas takes all of its memory at frame 120, so the game is told
        // about the whole canvas budget. Reported, not held, and not "tight": a real shortage later (arena shave) still
        // marks it and frame 120 refuses as before.
        // Only while the canvas activation is pending (g_cv_reserve_off: frame-120 check done) and, like the 8 MB branch
        // (>= 16 MB), only on an answer >= CV_BOOT_RESERVE + 16 MB: a smaller or fragmented range is answered unchanged
        // and frame 120 decides.
        if ((!g_pre_mem || g_ss_held) && g_cfg.shave_mode != 1 && g_cfg.shave_mode != 3 && cv_boot_reserve_title()) {
            if (g_cv_reserve_off || *sizeOut < CV_BOOT_RESERVE + 0x1000000u) return r;
            size_t dm_sz = sceKernelGetDirectMemorySize();
            size_t out_lo = (s > 0) ? dm_avail_range(0, (long)s, 0x200000u, NULL) : 0;
            size_t out_hi = ((size_t)e < dm_sz) ? dm_avail_range((long)e, (long)dm_sz, 0x200000u, NULL) : 0;
            if (out_lo + out_hi < CV_BOOT_RESERVE) {
                // scanout_share: the scanout part of the budget is already held (g_pre_mem), only the rest is reported
                size_t keep = CV_BOOT_RESERVE - ((g_ss_held && g_pre_mem) ? g_pre_size : 0u);
                if (align > 0x4000u && !(align & (align - 1u))) keep = (keep + align - 1u) & ~(align - 1u);
                size_t was = *sizeOut;
                *sizeOut = was > keep ? was - keep : 0;
                g_cv_boot_reserve_n++;
                STAGE("AvailableDirectMemorySize canvas reserve: reported 0x%zx of 0x%zx (reserved 0x%zx for the canvas in range 0x%lx..0x%lx)",
                      *sizeOut, was, keep, (long)s, (long)e);
            }
        // If g_pre_mem is not yet held (e.g. shave_mode=2 LATE ALLOC) and the game queries the remaining pool,
        // reserve 8 MB (0x800000) in the reported size when < 8 MB is free outside [s, e) so the game leaves 8 MB for 1 mid buffer.
        // avail_need: the need of the canvas rung that will be tried instead of the flat 8 MB.
        } else if (!g_pre_mem && g_cfg.shave_mode != 1 && g_cfg.shave_mode != 3 && *sizeOut >= 0x1000000u) {
            size_t dm_sz = sceKernelGetDirectMemorySize();
            size_t out_lo = (s > 0) ? dm_avail_range(0, (long)s, 0x200000u, NULL) : 0;
            size_t out_hi = ((size_t)e < dm_sz) ? dm_avail_range((long)e, (long)dm_sz, 0x200000u, NULL) : 0;
            size_t need = g_avail_need_fn ? g_avail_need_fn() : 0u;
            size_t base = need ? need : 0x800000u;
            // avail_need: the rung needs ONE 2 MB-grid block (np_dm_fits), so the largest side counts, not the sum
            size_t outside = need ? (out_lo > out_hi ? out_lo : out_hi) : out_lo + out_hi;
            if (outside < base) {
                size_t keep = (align > base) ? align : base;
                if (*sizeOut > keep) {
                    *sizeOut -= keep;
                    g_mem_tight = 1;
                    g_avail_reserve_n++;
                    STAGE("AvailableDirectMemorySize reserve: reported 0x%zx (reserved 0x%zx for %s in range 0x%lx..0x%lx)",
                          *sizeOut, keep, need ? "the canvas rung (avail_need)" : "1 mid buffer", (long)s, (long)e);
                }
            }
        }
    }
    return r;
}

// Does the plugin stand between the game and DirectMemory right now: does it hold any, or has it already cut a game
// arena? A synthetic tail-only chunk (a made-up physical address backed by FlexibleMemory) answers an allocation the
// kernel refused, and is right only when the refusal is the plugin's doing. When the plugin holds nothing (scan-only
// after 'already 60 fps', FG refused, everything released) the kernel's refusal is the game's own: titles probe
// ranges and expect the failure. A fake success there made CUSA04437 crash 7 ms later (open beta 14, 2026-11-18: 782 MB
// of DirectMemory free, ours 0, 'arena shave #1 (tail-only chunk)' at 69.362 s, SIGSEGV at 69.369 s).
static int shave_plugin_took_dm(size_t already_shaved)
{
    // g_pre_work also points at netpool / FlexibleMemory blocks (phys -1): only a DirectMemory block counts
    return g_pre_mem || (g_pre_work && g_pre_work_phys >= 0) || g_mbuf_state == 1 || (g_pbuf && g_pbuf_phys >= 0) ||
           already_shaved > 0;
}

// A DirectMemory block the plugin really holds (display, work, GPU or history buffer, each with a real physical
// address) overlaps the range [s, e) the game asked: only then can the plugin be why the kernel refused it there.
static int shave_plugin_holds_dm_in(long s, long e)
{
#define SHV_IN(p, phys, sz) ((p) && (phys) >= 0 && (sz) > 0 && (long)(phys) < e && (long)(phys) + (long)(sz) > s)
    return SHV_IN(g_pre_mem, g_pre_mem_phys, g_pre_size) || SHV_IN(g_pre_work, g_pre_work_phys, g_pre_work_sz) ||
           SHV_IN(g_pre_gpu, g_pre_gpu_phys, g_gpu_sz) || SHV_IN(g_pbuf, g_pbuf_phys, g_pbuf_sz);
#undef SHV_IN
}

static int32_t shave_game_alloc(long s, long e, size_t len, size_t align, int type, long *phys, int boot_phase, int is_desc_probe)
{
    size_t eff_align = align ? align : 0x4000u;
    // Post-Menu World-Streaming Arena Shave (e.g. CUSA09311 loading screen):
    // If a title has NOT triggered any boot arena shave yet (g_shave_end == 0) and allocates its large
    // world arena (len >= 256 MB) during the transition from main menu to gameplay (g_flips > 0),
    // allow shaving the tail of that first >= 256 MB world arena even when g_flips >= 120 (unless shave_mode == 1 or 3).
    int post_menu_world_arena = (!boot_phase && g_shave_end == 0 && len >= 0x10000000u);
    int has_large_arena_shave = (g_shave_n >= 1 && g_shaves[0].orig_len >= 0x10000000u && g_shaves[0].real_len > 0);
    size_t min_shave_len = (g_mbuf_state == 1 || !boot_phase || has_large_arena_shave) ? 0x4000u : 0x400000u;
    int non_2mb_giant_bundle = (len >= 0x20000000u && (len & 0xFFFFFu) != 0);
    int c06782_allow_shave = (is_cusa06782() && g_cfg.shave_mode == 1);
    if (non_2mb_giant_bundle ||
        ((g_cfg.shave_mode == 1 && !c06782_allow_shave) || g_cfg.shave_mode == 3) ||
        len < min_shave_len ||
        !(g_pre_mem || g_pre_work || g_mbuf_state == 1 || !boot_phase || post_menu_world_arena)) {
        return (int32_t)0x80020023u;
    }
    off_t av_start = 0;
    size_t shave_av = dm_avail_range(s, e, eff_align, &av_start);
    if (is_cusa06782()) {
        size_t pool_av = dm_avail_range(0, (long)sceKernelGetDirectMemorySize(), eff_align, NULL);
        if (pool_av >= len || shave_av < pool_av) {
            return (int32_t)0x80020023u;
        }
    }
    size_t reserve = 0;
    size_t already_shaved = total_shaved_bytes();
    size_t max_total_shave = (len >= 0x40000000u || post_menu_world_arena)
                             ? 0x2400000u
                             : (g_pre_size ? g_pre_size + 0x400000u : 0x800000u);
    if (post_menu_world_arena && shave_av <= len && shave_av > 0x200000u &&
        (len - (shave_av - 0x200000u)) <= 0x2400000u) {
        reserve = 0x200000u;
        shave_av -= reserve;
    } else if (boot_phase && len >= 0x10000000u && len < 0x40000000u && shave_av >= 0x1000000u) {
        if (shave_av <= len && len - shave_av < 0x800000u) {
            reserve = 0x800000u - (len - shave_av);
            shave_av -= reserve;
        }
        if (reserve && max_total_shave < (len - shave_av) + already_shaved)
            max_total_shave = (len - shave_av) + already_shaved;
    }
    if (!boot_phase && len >= 0x1000000u && shave_av > 0 && shave_av < 0x200000u &&
        av_start + (long)len <= (long)sceKernelGetDirectMemorySize() - 0x2000000L) {
        shave_av = 0;
    }
    if ((g_mbuf_state == 1 || !boot_phase || has_large_arena_shave) && max_total_shave < 0x2400000u)
        max_total_shave = 0x2400000u;
    if ((g_mbuf_state == 1 || !boot_phase || has_large_arena_shave) && shave_av < len) {
        size_t flex_av = 0;
        int fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
        if (fq == 0 && already_shaved + (len - shave_av) > max_total_shave &&
            flex_av < (len - shave_av) + 0x400000u && g_pbuf && g_pbuf_phys < 0 &&
            flex_av + g_pbuf_sz >= (len - shave_av) + 0x400000u) {
            release_pbuf();
            fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
        }
        if (fq == 0 && flex_av >= (len - shave_av) + 0x400000u && max_total_shave < 0x4000000u) {
            max_total_shave = 0x4000000u;
        }
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
        if ((VCFG_TITLE_IS(g_title_id, "CUSA26967") || VCFG_TITLE_IS(g_title_id, "CUSA31580")) &&
            fq == 0 && flex_av >= (len - shave_av) + 0x2000000u && max_total_shave < 0x6000000u) {
            max_total_shave = 0x6000000u;
        }
    }
    if (shave_av < len && (len - shave_av) <= 0x2400000u &&
        already_shaved + (len - shave_av) <= max_total_shave) {
        size_t need_tail = len - shave_av;
        size_t flex_av = 0;
        int fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
        if (fq == 0 && flex_av < need_tail && g_pbuf && g_pbuf_phys < 0 && flex_av + g_pbuf_sz >= need_tail) {
            release_pbuf();
            fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
        }
        // Which shave below runs (real part + tail, or the tail-only chunk), decided before the FlexibleMemory work
        // block goes to the game: a shave refused after the give-back (descending-size probe, no plugin DirectMemory
        // block in the range, shave14) would leave FG paused for the session (second Fable review). Both helpers
        // look at DirectMemory blocks only: releasing the FlexibleMemory work block does not change them.
        int real_shave = shave_av >= 0x4000u && (len >= 0x100000u || has_large_arena_shave) &&
                         (boot_phase || post_menu_world_arena || shave_plugin_holds_dm_in(s, e)) &&
                         !(cusa04529_audio_fix() && len == AUDIO_FIX_TAIL && type == 0) &&
                         !(is_desc_probe && len > 0x400000u && shave_av >= 0x40000u);
        int tail_only = !real_shave && shave_av == 0 && shave_plugin_took_dm(already_shaved) &&
                        !cusa04529_audio_fix() && (!boot_phase || g_mbuf_state == 1 || len >= 0x100000u) &&
                        (g_pre_mem || g_mbuf_state == 1 || !boot_phase || has_large_arena_shave) &&
                        ((g_pre_mem && len <= g_pre_size && already_shaved + len <= g_pre_size) ||
                         ((g_mbuf_state == 1 || !boot_phase || has_large_arena_shave) && len <= 0x1000000u &&
                          already_shaved + len <= max_total_shave)) &&
                        (!is_desc_probe || len <= 0x400000u);
        int s14_on = g_s14_state == 1 && g_pre_size >= S14_KEEP;
        int s14_shape = boot_phase && shave_av >= 0x4000u && (len >= 0x100000u || has_large_arena_shave) &&
                        !(is_desc_probe && len > 0x400000u && shave_av >= 0x40000u);
        int gave_work = 0;
        if (fq == 0 && flex_av < need_tail && (real_shave || tail_only) && g_valve_flex_work == 1 && g_pre_work &&
            g_pre_work_phys < 0 && flex_av + g_pre_work_sz >= need_tail &&
            (!s14_on || (s14_shape && flex_av + g_pre_work_sz >= need_tail + S14_FLEX_FLOOR)) &&
            (gave_work = hibernate_flex_work()) != 0) {
            fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
        }
        int flex_ok = (fq != 0 || flex_av >= need_tail);
        if (!flex_ok) {
            if (gave_work) g_valve_flex_work = 1;
            return (int32_t)0x80020023u;
        }
        // shave14 FlexibleMemory budget. With an 8 MiB reserve this tail would be need_tail - S14_EXTRA (at least 0) and,
        // where today's history buffer is full size, the plugin would then take 8 MiB of FlexibleMemory for it
        // (alloc_pbuf_history: full buffer only with >= 0x1800000 free). With shave14 the tail grows by up to S14_EXTRA
        // and the history buffer is never taken, so the game keeps the same FlexibleMemory exactly when today's history
        // buffer would be the full one: flex_av - (need_tail - S14_EXTRA) >= 0x1800000, i.e.
        // flex_av >= need_tail + 0x1800000 - S14_EXTRA = need_tail + S14_FLEX_FLOOR. A query error or a shorter pool
        // falls back: step 5 shrinks the reserve to 8 MiB and shaves as without shave14. Only a real shave (not the
        // synthetic tail-only chunk) uses it.
        if (s14_on) {
            int s14_ok = s14_shape && fq == 0 && flex_av >= need_tail + S14_FLEX_FLOOR;
            if (!s14_ok) {
                g_s14_state = -1;
                STAGE("shave14: FlexibleMemory 0x%zx (q=0x%08x) for tail 0x%zx + floor 0x%x, real part 0x%zx -> back to the "
                      "8 MiB display reserve and today's shave", flex_av, (unsigned)fq, need_tail, S14_FLEX_FLOOR, shave_av);
                if (gave_work) g_valve_flex_work = 1;
                return (int32_t)0x80020023u;
            }
            g_s14_flex_before = flex_av;
        }
        // After boot a real shave (the game gets shave_av real bytes and a FlexibleMemory tail for the rest) turns the
        // kernel's refusal into a success too. It is justified at boot (the arenas are being laid out around the
        // plugin's reserve) and later only when a DirectMemory block the plugin really holds lies in the range the
        // game asked: otherwise the refusal is the game's own (second review, A1 d; 109 boot traces and 46 audio_fix
        // cases do not need more).
        if (real_shave) {
            int32_t sr = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                                       s, e, shave_av, align, type, phys);
            if (sr == 0 && phys) {
                record_shave_entry(*phys, shave_av, len, type);
                g_mem_tight = 1;
                // The work block went to an earlier tail whose real part the kernel refused (state 1, no block): this
                // tail now maps that FlexibleMemory, so recovery must not take it back (third Fable review).
                if (g_valve_flex_work == 1 && !g_pre_work && len > shave_av) g_valve_flex_work = 2;
                if (g_s14_state == 1) {
                    g_s14_tail_extra = (len - shave_av) < S14_EXTRA ? (len - shave_av) : S14_EXTRA;
                    STAGE("shave14: arena tail 0x%zx = 0x%zx with an 8 MiB reserve + 0x%zx for the 2nd buffer; flex_av "
                          "0x%zx before the tail (needs tail + 0x%x)", len - shave_av, (len - shave_av) - g_s14_tail_extra,
                          g_s14_tail_extra, g_s14_flex_before, S14_FLEX_FLOOR);
                }
                STAGE("arena shave #%d OK%s: game asked len=0x%zx, allocated 0x%zx at phys=0x%lx (shaved 0x%zx, reserve=0x%zx)",
                      g_shave_n, post_menu_world_arena ? " (post-menu world arena)" : "",
                      len, shave_av, *phys, len - shave_av, reserve);
                return 0;
            }
            // The kernel refused the real part after the work block went to the game: the game gets the refusal, and
            // recovery may take FlexibleMemory again after 180 flips (state 1, not 2) so FG does not stay paused.
            if (gave_work) g_valve_flex_work = 1;
        } else if (tail_only) {
            {
                // Exact final chunk (or runtime streaming chunk up to 16 MB) when 0 bytes of unallocated DirectMemory
                // remain outside our scanout buffers, and not an intermediate step of a descending-size probe loop:
                // synthesize a tail-only shave entry backed by FlexibleMemory on MapDirectMemory/BatchMap while keeping
                // scanout buffers intact.
                // The made-up address lies ABOVE the DirectMemory pool, where the kernel never hands out a block: an
                // address inside the pool can be one the game already holds or gets later, and then Map / Release /
                // BatchMap of the game's REAL block are taken for the synthetic one. CUSA04437, open beta 14: the game
                // held a real 2 MiB block at 0x11e000000 since 1.988 s, the synthetic 8 MiB got the same address at
                // 69.362 s (pool size - 32 MiB), the game released its real block and the hook unmapped the synthetic
                // mapping it was writing to (review of 2026-11-18, finding A1). Before: g_pre_mem_phys, else size - 32 MiB.
                // No exception for a chunk inside the display block the plugin holds (second review, A1): the block is
                // given back, shrunk or moved later (release_early_mem, shrink_early_mem_to_ex,
                // relocate_early_mem_outside) while the chunk lives, and the kernel may then hand the same address to
                // a real block. The recorded audio_fix boot that expected the old address only recorded what the code
                // did that day (tools/tests/test_real_traces.py checks the chunk, not the number).
                // The ADDRESS is aligned as asked, not only the offset: the base is 2 MiB aligned, a 4 MiB request on
                // a pool of 0x137200000 would otherwise get an address with 0x200000 in its low bits.
                size_t cur_off = (g_syn_phys_cursor > already_shaved) ? g_syn_phys_cursor : already_shaved;
                size_t dm_top = (sceKernelGetDirectMemorySize() + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
                size_t syn_al = (eff_align > 0x4000u && (eff_align & (eff_align - 1u)) == 0) ? eff_align : 0x4000u;
                size_t syn_abs = (dm_top + cur_off + syn_al - 1u) & ~(syn_al - 1u);
                cur_off = syn_abs - dm_top;
                long syn_phys = (long)syn_abs;
                g_syn_phys_cursor = cur_off + len;
                if (phys) *phys = syn_phys;
                record_shave_entry(syn_phys, 0, len, type);
                g_mem_tight = 1;
                if (g_valve_flex_work == 1 && !g_pre_work) g_valve_flex_work = 2;   // as for the real shave above
                STAGE("arena shave #%d (tail-only chunk) OK: game asked len=0x%zx, synthetic phys=0x%lx (backed by flex on map)",
                      g_shave_n, len, syn_phys);
                return 0;
            }
        }
    }
    return (int32_t)0x80020023u;
}

// Release our DirectMemory-backed g_pbuf, g_pre_work and g_pre_gpu when they overlap [s, e), EXCEPT g_pre_work /
// g_pre_gpu sitting completely inside the sub-2MB region [0, g_low_sub2mb_end) for a >= 2 MB aligned request (where the
// kernel can never place it anyway). Returns 1 when anything was released.
static int yield_early_dm_in_range(long s, long e, size_t eff_align)
{
    int rel_any = 0;
    g_own_alloc++;
    if (g_pbuf && g_pbuf_phys > 0 && g_pbuf_phys < e && g_pbuf_phys + (long)g_pbuf_sz > s) {
        release_pbuf();
        rel_any = 1;
    }
    if (g_pre_work && g_pre_work_phys > 0 && g_pre_work_phys < e && g_pre_work_phys + (long)g_pre_work_sz > s &&
        !(eff_align >= 0x200000u && g_pre_work_phys + (long)g_pre_work_sz <= g_low_sub2mb_end)) {
        release_early_work();
        // safe_try_activate: the work block may come from FlexibleMemory. Not after the canvas pool (g_pre_work in
        // canvas mode).
        if (!g_pre_work && !g_canvas_mode) g_valve_work_yielded = 1;
        rel_any = 1;
    }
    if (g_pre_gpu && g_pre_gpu_phys > 0 && g_pre_gpu_phys < e && g_pre_gpu_phys + (long)g_gpu_sz > s &&
        !(eff_align >= 0x200000u && g_pre_gpu_phys + (long)g_gpu_sz <= g_low_sub2mb_end)) {
        release_early_gpu();
        if (!g_pre_gpu) rel_any = 1; // kept when live (release_early_gpu guard): game must not retry
    }
    g_own_alloc--;
    return rel_any;
}

int32_t sceKernelAllocateDirectMemory_hook(long s, long e, size_t len, size_t align, int type, long *phys)
{
    if (!g_own_alloc) flush_map_run();
    size_t eff_align = align ? align : 0x4000u;

    // In shave_mode=2 (LATE ALLOC), if this allocation would leave < 8 MB of 2MB-aligned DirectMemory in the pool,
    // claim our 8 MB g_pre_mem at the top of the free range first so Arena Shaving preserves 1 mid buffer.
    // Never claim inside a constrained fixed subrange [s, e) when rng_av < len + 8 MB (e.g. CUSA08809 [0x40100000, 0x1275e0000)):
    // only try claiming outside [s, e) so the game's exact subrange allocation is not starved.
    if (!g_own_alloc && !g_safe_never && !g_fg_off && !g_pre_mem && g_cfg.shave_mode == 2 &&
        g_gpu_state == 0 && g_mbuf_state <= 0 &&
        len >= 0x400000u && total_shaved_bytes() < 0x800000u) {
        size_t dm_sz = sceKernelGetDirectMemorySize();
        size_t pool_av2 = dm_avail_range(0, (long)dm_sz, 0x200000u, NULL);
        size_t rng_av = dm_avail_range(s, e, eff_align, NULL);
        if (rng_av >= len && pool_av2 >= 0x800000u && pool_av2 < len + 0x800000u) {
            if ((s > 0 || (size_t)e < dm_sz) && rng_av < len + 0x800000u) {
                if ((size_t)e < dm_sz) claim_late_pre_mem_8mb(e, (long)dm_sz);
                if (!g_pre_mem && s > 0) claim_late_pre_mem_8mb(0, s);
            } else {
                claim_late_pre_mem_8mb(s, e);
            }
        }
    }

    // CUSA04529-family audio_fix=1 (Variant C) & audio_fix=2 (Variant D):
    // Pre-shave Arena 2 (second type 0 arena, e.g. CUSA10249 0x15800000 -> 0x15200000, Variant C) or Arena 4 (second
    // type 3 arena, e.g. CUSA10249 0x2a000000 -> 0x29a00000 or Pro 0x50c00000 -> 0x50600000, Variant D) by 0x600000 so 6 MB of real DirectMemory
    // (CUSA10249 0x136400000..0x136a00000, CUSA00341 base PS4 0x11f200000..0x11f800000) remains free for Alloc 5
    // (audio engine 0x600000, type==0) while the 8 MB display buffer stays in real DirectMemory.
    int af_pre = cusa04529_audio_fix();
    if (!g_own_alloc && !g_safe_never && !g_fg_off &&
        g_cfg.shave_mode != 1 && g_cfg.shave_mode != 3 &&
        g_flips == 0 && g_gpu_state == 0 && g_shave_n == 0 &&
        af_pre != 0 && audio_fix_preshave_arena(af_pre, len, type) &&
        e > s && (size_t)(e - s) >= len) {
        size_t need_tail = AUDIO_FIX_TAIL;
        size_t real_len = len - need_tail;
        if (g_pre_mem && g_pre_size > 0x800000u)
            shrink_early_mem_to(0x800000u);
        int32_t sr = HOOK_CONTINUE(sceKernelAllocateDirectMemory,
                                   int32_t (*)(long, long, size_t, size_t, int, long *),
                                   s, e, real_len, align, type, phys);
        // Variant D on a boot whose g_pre_gpu / g_pre_work hold the 2 MB page below the display: yield them as Step 1
        // would, so the pre-shave still leaves AUDIO_FIX_TAIL free instead of falling back to the unshaved arena.
        if ((uint32_t)sr == 0x80020023u && yield_early_dm_in_range(s, e, eff_align))
            sr = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                               s, e, real_len, align, type, phys);
        if (sr == 0 && phys) {
            LATE60_NOTE_GAME_ALLOC();
            record_shave_entry(*phys, real_len, len, type);
            g_af_preshave_len = len;
            g_af_preshave_us = sceKernelGetProcessTime();
            g_mem_tight = 1;
            uint32_t acnt = __atomic_add_fetch(&g_dbg_allocs, 1u, __ATOMIC_RELAXED);
            (void)acnt;
            void *caller = __builtin_return_address(0);
            api_ring_push("AllocDM(pre-shave-af%d len=0x%zx real=0x%zx al=0x%zx ty=%d) = 0 phys=0x%lx c=%p",
                          g_cfg.audio_fix, len, real_len, align, type, *phys, caller);
            STAGE("A%s audio_fix=%d (%s) arena pre-shave #1 OK: game asked len=0x%zx, allocated 0x%zx at phys=0x%lx (shaved 0x%zx for audio DirectMemory)",
                  g_title_id + 4, g_cfg.audio_fix, (g_cfg.audio_fix == 1) ? "C" : "D", len, real_len, *phys, need_tail);
            STAGE("game AllocateDirectMemory(len=0x%zx align=0x%zx type=%d range=0x%lx..0x%lx) = 0x00000000 phys=0x%lx caller=%p",
                  len, align, type, s, e, *phys, caller);
            return 0;
        }
    }

    int desc_probe = 0;   // this refused request is a descending-size probe (is_desc_probe below; game_oom_stamp)
    int32_t r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                              s, e, len, align, type, phys);
    if (!g_own_alloc && !g_safe_never && (uint32_t)r == 0x80020023u && e > s && (size_t)(e - s) >= len) {
        int boot_phase = (g_flips == 0 && g_gpu_state == 0);
        int pre_gpu_phase = (g_gpu_state == 0);
        if (pre_gpu_phase && g_dump_mem) {
            g_own_alloc++;
            release_early_dump();
            g_own_alloc--;
            r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                              s, e, len, align, type, phys);
        }
        // Step 1 (boot) / Step 2 (runtime loading-screen hibernation):
        // Yield DirectMemory-backed g_pre_work (g_work_phys) and g_pre_gpu FIRST when their physical range overlaps [s, e),
        // EXCEPT when the game requests >= 2 MB alignment and g_pre_work/g_pre_gpu sit completely inside the sub-2MB
        // region [0, g_low_sub2mb_end) (where a 2MB-aligned allocation can never be placed by the kernel anyway).
        // When g_flips > 0 (!boot_phase), atomically gate on_sub (g_mem_hibernating = 1) and drain any in-flight GPU
        // command buffer (*g_done == g_last_seq, up to 25 ms) before releasing g_work_phys.
        if (pre_gpu_phase && (uint32_t)r == 0x80020023u &&
            ((g_pre_work && g_pre_work_phys > 0) || (g_pre_gpu && g_pre_gpu_phys > 0) || (g_pbuf && g_pbuf_phys > 0))) {
            if (yield_early_dm_in_range(s, e, eff_align)) {
                r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                                  s, e, len, align, type, phys);
            }
        } else if (!boot_phase && (uint32_t)r == 0x80020023u && g_pre_work && g_pre_work_phys >= 0) {
            size_t cur_av = dm_avail_range(s, e, eff_align, NULL);
            int allow_work_hib = is_cusa06782()
                ? (cur_av + 0x200000u >= len &&
                   (s == 0 || dm_avail_range(0, (long)sceKernelGetDirectMemorySize(), eff_align, NULL) < len))
                : (len < 0x10000000u || cur_av + 0x200000u >= len || g_cfg.shave_mode == 1 || g_cfg.shave_mode == 3);
            if (allow_work_hib) {
                if (hibernate_work_dm(s, e, eff_align)) {
                    r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                                      s, e, len, align, type, phys);
                }
            }
        }
        // Step 2: If the game requested a specific physical subrange [s, e) that overlaps g_pre_mem while other
        // DirectMemory outside [s, e) is still free, relocate g_pre_mem outside [s, e) and retry.
        if ((uint32_t)r == 0x80020023u && g_mbuf_state <= 0 && g_pre_mem && relocate_early_mem_outside(s, e)) {
            r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                              s, e, len, align, type, phys);
        }
        // Step 3: For sub-1GB allocations or any arena that fits in real DirectMemory once g_pre_mem is shrunk to 8 MB
        // (e.g. CUSA04529/CUSA10249/CUSA07820/CUSA00341 4th arena on both Base PS4 0x2a000000 and PS4 Pro 0x50c00000),
        // shrink g_pre_mem 32 MB -> 8 MB and retry unshaved FIRST so the arena succeeds 100% in real DirectMemory.
        // shave14 (opt-in, S14_KEEP in main.c): the first such shrink at boot keeps two buffers (16 MiB); the shave
        // below then takes the extra 8 MiB from the arena, or falls back (step 5 shrinks to 8 MiB as without it).
        if ((uint32_t)r == 0x80020023u && g_mbuf_state <= 0 && g_pre_mem && g_pre_size > 0x800000u &&
            (len < 0x40000000u || dm_avail_range(s, e, eff_align, NULL) + (g_pre_size - 0x800000u) >= len)) {
            size_t keep = 0x800000u;
            if (g_s14_on && g_s14_state == 0 && boot_phase && g_pre_size >= S14_KEEP) {
                keep = S14_KEEP;
                g_s14_state = 1;
                STAGE("shave14: display reserve 0x%zx -> 0x%zx (two generated-frame buffers) for the game's len=0x%zx",
                      g_pre_size, keep, len);
            }
            shrink_early_mem_to(keep);
            r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                              s, e, len, align, type, phys);
        }
        // Step 4: Multi-block, sequential-chunk, post-menu world-arena & runtime streaming Arena Shaving:
        int non_2mb_giant_bundle = (len >= 0x20000000u && (len & 0xFFFFFu) != 0);
        int cur_tid = scePthreadGetthreadid();
        int is_desc_probe = (cur_tid == g_shave_last_probe_tid &&
                             g_shave_last_probe_s == s &&
                             g_shave_last_probe_e == e &&
                             g_shave_last_probe_len > len);
        desc_probe = is_desc_probe;
        if ((uint32_t)r == 0x80020023u) {
            r = shave_game_alloc(s, e, len, align, type, phys, boot_phase, is_desc_probe);
            if ((uint32_t)r == 0x80020023u && !boot_phase && g_pre_work && g_pre_work_phys >= 0 &&
                (!is_cusa06782() || (dm_avail_range(s, e, eff_align, NULL) + 0x200000u >= len &&
                                     (s == 0 || dm_avail_range(0, (long)sceKernelGetDirectMemorySize(), eff_align, NULL) < len)))) {
                if (hibernate_work_dm(s, e, eff_align)) {
                    r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                                      s, e, len, align, type, phys);
                    if ((uint32_t)r == 0x80020023u)
                        r = shave_game_alloc(s, e, len, align, type, phys, boot_phase, is_desc_probe);
                }
            }
        }
        // Step 5: Memory valve fallback if the allocation still failed.
        if (pre_gpu_phase && (uint32_t)r == 0x80020023u && g_mbuf_state <= 0 && g_pre_mem && g_pre_size > 0x800000u) {
            shrink_early_mem_to(0x800000u);
            r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                              s, e, len, align, type, phys);
            if ((uint32_t)r == 0x80020023u)
                r = shave_game_alloc(s, e, len, align, type, phys, boot_phase, is_desc_probe);
        }
        int is_exact_fixed_range = (s > 0 && e > s && (size_t)(e - s) < len + 0x800000u);
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
        if ((uint32_t)r == 0x80020023u && g_pre_mem &&
            !(is_cusa06782() && !boot_phase) &&
            (g_mbuf_state <= 0 ||
             (boot_phase && g_vo_submit_flips == 0 &&
              (VCFG_TITLE_IS(g_title_id, "CUSA11456") || VCFG_TITLE_IS(g_title_id, "CUSA13323")) &&
              len >= 0x4000000u) ||
             (!boot_phase && (g_cfg.shave_mode == 1 || g_cfg.shave_mode == 3))) &&
            !(non_2mb_giant_bundle && g_cfg.shave_mode == 2 && !is_exact_fixed_range) && total_shaved_bytes() < g_pre_size) {
            size_t cur_av = dm_avail_range(s, e, eff_align, NULL);
            if (cur_av + g_pre_size >= len || (boot_phase && len >= 0x4000000u)) {
                if (!boot_phase) {
                    valve_hibernate_and_drain_gpu();
                    uint32_t tot_f = g_flips + g_vo_submit_flips;
                    g_hibernated_at_flip = tot_f ? tot_f : 1u;
                    __atomic_add_fetch(&g_mem_hibernate_count, 1u, __ATOMIC_ACQ_REL);
                }
                g_own_alloc++;
                release_early_mem();
                g_own_alloc--;
                r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                                  s, e, len, align, type, phys);
                if ((uint32_t)r == 0x80020023u && boot_phase)
                    r = shave_game_alloc(s, e, len, align, type, phys, boot_phase, is_desc_probe);
            }
        }
        // Step 6: Runtime memory hibernation for post-menu world-arena allocations when normal shaving cannot satisfy
        // the request while g_pre_mem holds DirectMemory. Always drains GPU / VideoOut scanout before releasing g_pre_mem.
        if (!boot_phase && (uint32_t)r == 0x80020023u && !is_cusa06782() && g_mbuf_state <= 0 &&
            g_pre_mem && g_pre_mem_phys > 0 && len >= 0x1000000u) {
            size_t cur_av = dm_avail_range(s, e, eff_align, NULL);
            if (cur_av + g_pre_size >= len) {
                valve_hibernate_and_drain_gpu();
                uint32_t tot_f = g_flips + g_vo_submit_flips;
                g_hibernated_at_flip = tot_f ? tot_f : 1u;
                g_own_alloc++;
                release_early_mem();
                g_own_alloc--;
                __atomic_add_fetch(&g_mem_hibernate_count, 1u, __ATOMIC_ACQ_REL);
                STAGE("memory hibernate #%u: released display DirectMemory at flip=%u for post-menu arena len=0x%zx",
                      g_mem_hibernate_count, g_flips, len);
                r = HOOK_CONTINUE(sceKernelAllocateDirectMemory, int32_t (*)(long, long, size_t, size_t, int, long *),
                                  s, e, len, align, type, phys);
            }
        }
        if ((uint32_t)r == 0x80020023u) {
            g_shave_last_probe_s = s;
            g_shave_last_probe_e = e;
            g_shave_last_probe_len = len;
            g_shave_last_probe_tid = cur_tid;
        }
    }
    if (!g_own_alloc && r == 0) {
        g_shave_last_probe_len = 0;
        g_shave_last_probe_tid = -1;
        g_oom_own_probe_len = 0;
        g_oom_own_probe_tid = -1;
    }
    void *caller = __builtin_return_address(0);   // once: both branches below use it
    if (!g_own_alloc) {
        LATE60_NOTE_GAME_ALLOC();
        if (r != 0) __atomic_add_fetch(&g_dbg_alloc_fail, 1u, __ATOMIC_RELAXED);
        uint32_t acnt = __atomic_add_fetch(&g_dbg_allocs, 1u, __ATOMIC_RELAXED);
        api_ring_push("AllocDM(len=0x%zx al=0x%zx ty=%d) = 0x%08x phys=0x%lx c=%p",
                      len, align, type, (unsigned)r, (r == 0 && phys) ? *phys : 0L, caller);
        if ((uint32_t)r == 0x80020023u) {   // GAME OOM stamp for the crash handler (same clock as its 'us')
            game_oom_stamp(len, desc_probe);
        }
        MP_CALL(mp_on_alloc(r, (r == 0 && phys) ? *phys : 0L, s, e, len, align, type, caller));
        int early_boot = (g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS);
        if (r != 0 || (early_boot && (len >= 0x100000u || acnt <= 48u)))
            STAGE("game AllocateDirectMemory(len=0x%zx align=0x%zx type=%d range=0x%lx..0x%lx) = 0x%08x phys=0x%lx caller=%p",
                  len, align, type, s, e, (unsigned)r, (r == 0 && phys) ? *phys : 0L, caller);
        if (r == 0 && g_flips == 0 && g_gpu_state == 0 && cusa04529_audio_fix()) {
            // Arena roles for audio_fix_preshave_arena (the pre-shaved arena itself returned above).
            if (type == 0 && len >= AUDIO_FIX_ARENA_MIN && len > g_af_main_t0_len) g_af_main_t0_len = len;
            if (type == 3 && len >= AUDIO_FIX_ARENA_MIN) g_af_t3_arenas++;
        }
        if (cusa04529_audio_title() && len == AUDIO_FIX_TAIL && type == 0) {
            long got_phys = (r == 0 && phys) ? *phys : 0L;
            int is_syn = 0, is_partial = 0;
            for (int si = 0; si < g_shave_n; si++) {
                if (g_shaves[si].orig_len > 0 && g_shaves[si].real_len == 0 &&
                    got_phys >= g_shaves[si].phys && got_phys < g_shaves[si].phys + (long)g_shaves[si].orig_len) {
                    is_syn = 1;
                    break;
                }
                if (g_shaves[si].phys == got_phys && g_shaves[si].orig_len == len && g_shaves[si].real_len < len)
                    is_partial = 1;
            }
            STAGE("A%s Alloc 5 result (audio_fix=%d): r=0x%08x phys=0x%lx kind=%s caller=%p",
                  g_title_id + 4, g_cfg.audio_fix, (unsigned)r, got_phys,
                  (r == 0) ? (is_syn ? "synthetic" : (is_partial ? "partial-flex" : "real")) : "failed", caller);
            a10249_log_budget("alloc5");
        }
    } else if ((uint32_t)r == 0x80020023u && g_self_mod_e > g_self_mod_s &&
               ((uintptr_t)caller < g_self_mod_s || (uintptr_t)caller >= g_self_mod_e)) {
        // The game's refused request while another thread held g_own_alloc (the counter is global, not per thread):
        // count and log it too, every 0x80020023 returned to the game is an alloc_fail (CUSA31991 AC9370 showed 0).
        __atomic_add_fetch(&g_dbg_alloc_fail, 1u, __ATOMIC_RELAXED);
        api_ring_push("AllocDM(len=0x%zx al=0x%zx ty=%d) = 0x%08x c=%p (game, own_alloc=%d)",
                      len, align, type, (unsigned)r, caller, g_own_alloc);
        game_oom_stamp(len, oom_own_desc_probe(scePthreadGetthreadid(), s, e, len));
        STAGE("game AllocateDirectMemory(len=0x%zx align=0x%zx type=%d range=0x%lx..0x%lx) = 0x%08x caller=%p "
              "(during a plugin request, own_alloc=%d)", len, align, type, s, e, (unsigned)r, caller, g_own_alloc);
    }
    return r;
}

static Detour Detour_sceKernelMapDirectMemory2 __attribute__((unused));
static int g_map2_dm_hooked = 0;

// Per-thread re-entrancy guards (TLS-free, safe in Orbis PRX):
// In libkernel.sprx, sceKernelMapDirectMemory / sceKernelMapNamedDirectMemory internally call sceKernelMapDirectMemory2,
// and sceKernelBatchMap internally calls sceKernelBatchMap2. Guarding by thread ID prevents mutual recursion when
// mapping shaved-tail physical addresses (e.g. CUSA04529 0x11f000000) and avoids duplicate log entries / double counting.
#define HOOK_GUARD_SLOTS 16
static volatile int g_in_map_tids[HOOK_GUARD_SLOTS];
static volatile int g_in_batch_tids[HOOK_GUARD_SLOTS] __attribute__((unused));

static int tid_guard_enter(volatile int *slots, int tid)
{
    if (tid <= 0) tid = 1;
    for (int i = 0; i < HOOK_GUARD_SLOTS; i++) {
        if (__atomic_load_n(&slots[i], __ATOMIC_ACQUIRE) == tid) return -1; // already active on this thread
    }
    for (int i = 0; i < HOOK_GUARD_SLOTS; i++) {
        int expected = 0;
        if (__atomic_compare_exchange_n(&slots[i], &expected, tid, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED))
            return i;
    }
    return -2;
}

static void tid_guard_leave(volatile int *slots, int slot)
{
    if (slot >= 0 && slot < HOOK_GUARD_SLOTS)
        __atomic_store_n(&slots[slot], 0, __ATOMIC_RELEASE);
}

static int tid_guard_active(volatile int *slots, int tid)
{
    if (tid <= 0) tid = 1;
    for (int i = 0; i < HOOK_GUARD_SLOTS; i++) {
        if (__atomic_load_n(&slots[i], __ATOMIC_ACQUIRE) == tid) return 1;
    }
    return 0;
}

static int32_t call_orig_map(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize,
                             const char *name, int map_kind)
{
    if (map_kind == 1)
        return HOOK_CONTINUE(sceKernelMapNamedDirectMemory,
                             int32_t (*)(void **, size_t, int, int, long, size_t, const char *),
                             addr, len, prot, flags, dmStart, maxPageSize, name);
    if (map_kind == 2 && g_map2_dm_hooked)
        return HOOK_CONTINUE(sceKernelMapDirectMemory2,
                             int32_t (*)(void **, size_t, int, int, int, long, size_t),
                             addr, len, type, prot, flags, dmStart, maxPageSize);
    return HOOK_CONTINUE(sceKernelMapDirectMemory,
                         int32_t (*)(void **, size_t, int, int, long, size_t),
                         addr, len, prot, flags, dmStart, maxPageSize);
}

// Map FlexibleMemory at a fixed VA `want_va`, safely overwriting a PROT_NONE (prot==0, !isDirectMemory,
// !isFlexibleMemory) virtual address reservation if the game pre-reserved the arena VA space (e.g. CUSA50688),
// while NEVER overwriting live PRX modules or committed DirectMemory/FlexibleMemory mappings.
static int32_t map_flex_at_va(void *want_va, size_t len, int prot)
{
    if (!want_va || !len) return -1;
    void *got_va = want_va;
    int32_t rf = sceKernelMapFlexibleMemory(&got_va, len, prot, 0x90 /*MAP_FIXED | MAP_NO_OVERWRITE*/);
    if (rf == 0 && got_va == want_va) return 0;
    if (rf == 0 && got_va) sceKernelMunmap(got_va, len);

    // Check if [want_va, want_va + len) is a PROT_NONE (unk04 == 0) virtual reservation (e.g. CUSA50688 anon:...)
    OrbisKernelVirtualQueryInfo vq;
    memset(&vq, 0, sizeof(vq));
    if (sceKernelVirtualQuery(want_va, 0, &vq, sizeof(vq)) == 0 &&
        vq.unk04 == 0 && !vq.isDirectMemory && !vq.isFlexibleMemory &&
        (uintptr_t)vq.unk01 <= (uintptr_t)want_va &&
        (uintptr_t)vq.unk02 >= (uintptr_t)want_va + len) {
        size_t flex_av = 0;
        if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av) != 0 ||
            flex_av >= len) {
            got_va = want_va;
            rf = sceKernelMapFlexibleMemory(&got_va, len, prot, 0x10 /*MAP_FIXED*/);
            if (rf == 0 && got_va == want_va) return 0;
            if (rf == 0 && got_va) sceKernelMunmap(got_va, len);
            if (sceKernelMunmap(want_va, len) == 0) {
                got_va = want_va;
                rf = sceKernelMapFlexibleMemory(&got_va, len, prot, 0x90 /*MAP_FIXED | MAP_NO_OVERWRITE*/);
                if (rf == 0 && got_va == want_va) return 0;
                if (rf == 0 && got_va) sceKernelMunmap(got_va, len);
            }
        }
    }

    got_va = want_va;
    rf = sceKernelMapFlexibleMemory(&got_va, len, prot, 0);
    if (rf == 0 && got_va != want_va) {
        sceKernelMunmap(got_va, len);
        rf = -1;
    }
    return (rf == 0 && got_va == want_va) ? 0 : (rf ? rf : -1);
}

static int32_t map_shaved_flex_tail(void *want_va, size_t tail_part, long shave_cut, int prot, int type,
                                    uintptr_t arena_vs, uintptr_t arena_ve, long arena_phys)
{
    g_own_alloc++;
    int32_t rf = map_flex_at_va(want_va, tail_part, prot);
    if (rf != 0 && g_pbuf) {
        release_pbuf();
        rf = map_flex_at_va(want_va, tail_part, prot);
    }
    g_own_alloc--;
    if (rf == 0) {
        record_flex_vmap_ex(want_va, tail_part, shave_cut, prot, type, arena_vs, arena_ve, arena_phys);
        return 0;
    }
    return rf ? rf : (int32_t)0x8002000cu;
}

static void cusa10249_apply_deferred_tail_if_needed(void) __attribute__((unused));
static void cusa10249_apply_deferred_tail_if_needed(void)
{
    if (!cusa04529_audio_title()) return;
    g_c10249_first_reg_done = 1;
    if (!g_c10249_tail_pending) return;
    g_c10249_tail_pending = 0;
    int32_t rf = map_shaved_flex_tail(g_c10249_tail_va, g_c10249_tail_len, g_c10249_tail_shave_cut,
                                      g_c10249_tail_prot, g_c10249_tail_type,
                                      g_c10249_arena_vs, g_c10249_arena_ve, g_c10249_arena_phys);
    if (rf == 0) {
        g_shave_tail_mapped = 1;
        STAGE("audio_fix C tail mapped OK on RegisterBuffers #1: va=%p len=0x%zx prot=0x%x shave_cut=0x%lx",
              g_c10249_tail_va, g_c10249_tail_len, g_c10249_tail_prot, g_c10249_tail_shave_cut);
    } else {
        STAGE("audio_fix C tail FAILED: va=%p len=0x%zx prot=0x%x shave_cut=0x%lx rf=0x%08x",
              g_c10249_tail_va, g_c10249_tail_len, g_c10249_tail_prot, g_c10249_tail_shave_cut, (unsigned)rf);
    }
}

static int32_t map_flex_aligned(void **addr, void *orig_addr_in, size_t len, int prot, int flags, size_t align)
{
    *addr = orig_addr_in;
    // Always include 0x80 (MAP_NO_OVERWRITE) with 0x10 (MAP_FIXED) when orig_addr_in != NULL:
    // on Orbis OS, bare MAP_FIXED (0x10) calls vm_map_delete(orig_addr_in, len) BEFORE checking if
    // FlexibleMemory pages are available, which would unmap existing PRX modules (e.g. libc.prx at
    // 0x80190000 in CUSA07820) when the game probes candidate VAs with flags=0x90!
    g_own_alloc++;
    int32_t rf;
    if (orig_addr_in) {
        rf = map_flex_at_va(orig_addr_in, len, prot);
        if (rf == 0) {
            *addr = orig_addr_in;
            g_own_alloc--;
            return 0;
        }
        if (flags & 0x90) {
            g_own_alloc--;
            return rf;
        }
        *addr = NULL;
        rf = sceKernelMapFlexibleMemory(addr, len, prot, 0);
    } else {
        rf = sceKernelMapFlexibleMemory(addr, len, prot, 0);
    }
    if (rf == 0 && *addr && !orig_addr_in && align > 0x4000u && (align & (align - 1u)) == 0 &&
        (((uintptr_t)(*addr)) & (align - 1u)) != 0) {
        sceKernelMunmap(*addr, len);
        void *tmp = NULL;
        size_t big = len + align;
        int32_t r2 = sceKernelMapFlexibleMemory(&tmp, big, prot, 0);
        if (r2 == 0 && tmp) {
            uintptr_t base = (uintptr_t)tmp;
            uintptr_t aligned = (base + align - 1u) & ~(uintptr_t)(align - 1u);
            if (aligned > base) sceKernelMunmap((void *)base, aligned - base);
            uintptr_t end_big = base + big;
            uintptr_t end_al  = aligned + len;
            if (end_big > end_al) sceKernelMunmap((void *)end_al, end_big - end_al);
            *addr = (void *)aligned;
            rf = 0;
        } else {
            *addr = NULL;
            rf = sceKernelMapFlexibleMemory(addr, len, prot, 0);
        }
    }
    g_own_alloc--;
    return rf;
}

static int32_t handle_game_map_inner(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize,
                                     const char *name, int map_kind, void *caller)
{
    void *orig_addr_in = addr ? *addr : NULL;
    const char *mname = (map_kind == 1) ? "MapNamedDirectMemory" : ((map_kind == 2) ? "MapDirectMemory2" : "MapDirectMemory");

    // Sync legacy single-entry globals if a test or caller modified them directly.
    if (g_shave_orig_len > 0 && g_shave_n == 0) {
        record_shave_entry(g_shave_phys, g_shave_real_len, g_shave_orig_len, g_shave_type);
    } else if (g_shave_orig_len == 0 && g_shave_n > 0) {
        g_shave_n = 0;
        g_shave_end = 0;
    }

    if (!g_own_alloc && g_shave_n > 0) {
        long req_end = dmStart + (long)len;
        for (int si = g_shave_n - 1; si >= 0; si--) {
            ShaveEntry *se = &g_shaves[si];
            if (!se->orig_len) continue;
            long shave_cut = se->phys + (long)se->real_len;
            long shave_end = se->phys + (long)se->orig_len;

            // 1. Straddle map across [phys..shave_cut) (real DirectMemory) and [shave_cut..shave_end) (FlexibleMemory tail).
            if (se->real_len > 0 && dmStart >= se->phys && dmStart < shave_cut && req_end > shave_cut && req_end <= shave_end) {
                flush_map_run();
                size_t real_part = (size_t)(shave_cut - dmStart);
                size_t tail_part = len - real_part;
                int32_t r = call_orig_map(addr, real_part, type, prot, flags, dmStart, maxPageSize, name, map_kind);
                if (r == 0 && addr && *addr) {
                    void *want_va = (uint8_t *)(*addr) + real_part;
                    // Variant C defers the FlexibleMemory tail to RegisterBuffers #1 on CUSA10249 only. Elsewhere in the
                    // family the game can touch the tail VA before that (CUSA00917 base PS4: SIGSEGV on the unmapped
                    // tail_va in NdJobWorkerThread, no RegisterBuffers yet), so there the tail is mapped below, right away.
                    if (cusa10249_audio_fix() == 1 && !g_c10249_first_reg_done) {
                        g_c10249_tail_va = want_va;
                        g_c10249_tail_len = tail_part;
                        g_c10249_tail_shave_cut = shave_cut;
                        g_c10249_tail_prot = prot;
                        g_c10249_tail_type = se->type;
                        g_c10249_arena_vs = (uintptr_t)(*addr);
                        g_c10249_arena_ve = (uintptr_t)(*addr) + len;
                        g_c10249_arena_phys = dmStart;
                        g_c10249_tail_pending = 1;
                        api_ring_push("%s(shave-defer-C phys=0x%lx len=0x%zx real=0x%zx) = 0 va=%p c=%p",
                                      mname, dmStart, len, real_part, *addr, caller);
                        STAGE("A%s audio_fix=1 (C) arena shave map OK (tail deferred until RegisterBuffers #1): va=%p real=0x%zx deferred_tail=0x%zx tail_va=%p prot=0x%x",
                              g_title_id + 4, *addr, real_part, tail_part, want_va, prot);
                        STAGE("game %s(phys=0x%lx len=0x%zx prot=0x%x flags=0x%x align=0x%zx in=%p) = 0x00000000 va=%p (shaved-defer-C) caller=%p",
                              mname, dmStart, len, prot, flags, maxPageSize, orig_addr_in, *addr, caller);
                        return 0;
                    }
                    if (cusa04529_audio_fix() == 2) {
                        api_ring_push("%s(shave-unmapped-D phys=0x%lx len=0x%zx real=0x%zx) = 0 va=%p c=%p",
                                      mname, dmStart, len, real_part, *addr, caller);
                        STAGE("A%s audio_fix=2 (D) arena shave map OK (tail unmapped, 0 flex bytes): va=%p real=0x%zx unmapped_tail=0x%zx",
                              g_title_id + 4, *addr, real_part, tail_part);
                        STAGE("game %s(phys=0x%lx len=0x%zx prot=0x%x flags=0x%x align=0x%zx in=%p) = 0x00000000 va=%p (shaved-D) caller=%p",
                              mname, dmStart, len, prot, flags, maxPageSize, orig_addr_in, *addr, caller);
                        if (len == g_af_preshave_len)
                            a10249_log_budget("after_arenas");
                        return 0;
                    }
                    LATE60_NOTE_GAME_ALLOC();
                    int32_t rf = map_shaved_flex_tail(want_va, tail_part, shave_cut, prot, se->type,
                                                      (uintptr_t)(*addr), (uintptr_t)(*addr) + len, dmStart);
                    if (rf == 0) {
                        g_shave_tail_mapped = 1;
                        api_ring_push("%s(shave-straddle phys=0x%lx len=0x%zx) = 0 va=%p rf=0x%x c=%p",
                                      mname, dmStart, len, *addr, (unsigned)rf, caller);
                        STAGE("arena shave map OK: va=%p real=0x%zx shaved_tail=0x%zx flex_tail=mapped (rf=0x%08x)",
                              *addr, real_part, tail_part, (unsigned)rf);
                        STAGE("game %s(phys=0x%lx len=0x%zx prot=0x%x flags=0x%x align=0x%zx in=%p) = 0x00000000 va=%p (shaved) caller=%p",
                              mname, dmStart, len, prot, flags, maxPageSize, orig_addr_in, *addr, caller);
                        return 0;
                    }
                    sceKernelMunmap(*addr, real_part);
                }
                if (addr) *addr = orig_addr_in;
                if (dmStart == se->phys && g_flips == 0 && g_gpu_state == 0 && g_mbuf_state <= 0) {
                    g_own_alloc++;
                    int rr = sceKernelReleaseDirectMemory(se->phys, se->real_len);
                    g_own_alloc--;
                    release_early_mem();
                    release_early_work();
                    long full_phys = 0;
                    int ar = HOOK_CONTINUE(sceKernelAllocateDirectMemory,
                                           int32_t (*)(long, long, size_t, size_t, int, long *),
                                           se->phys, shave_end, se->orig_len, 0x200000u, se->type, &full_phys);
                    STAGE("arena shave fallback to valve: release_shave=0x%08x realloc_full=0x%08x phys=0x%lx",
                          (unsigned)rr, (unsigned)ar, full_phys);
                    se->orig_len = 0;
                    se->real_len = 0;
                    refresh_shave_globals();
                    if (ar == 0)
                        dmStart = full_phys;
                }
                break;
            }

            // 2. Tail-only map that overlaps g_pre_mem_phys (or a synthetic real_len==0 shaved chunk):
            //    Must map directly from FlexibleMemory BEFORE call_orig_map so we never alias g_pre_mem's physical pages!
            if (addr && dmStart >= shave_cut && req_end <= shave_end) {
                int overlaps_pre_mem = (g_pre_mem && g_pre_size > 0 &&
                                        req_end > g_pre_mem_phys && dmStart < g_pre_mem_phys + (long)g_pre_size);
                if (se->real_len == 0 || overlaps_pre_mem) {
                    flush_map_run();
                    LATE60_NOTE_GAME_ALLOC();
                    int32_t rf = map_flex_aligned(addr, orig_addr_in, len, prot, flags, maxPageSize);
                    if (rf == 0 && *addr) {
                        g_shave_tail_mapped = 1;
                        record_flex_vmap(*addr, len, dmStart, prot, se->type);
                        api_ring_push("%s(shave-tail-direct phys=0x%lx len=0x%zx prot=0x%x fl=0x%x in=%p) = 0 va=%p c=%p",
                                      mname, dmStart, len, prot, flags, orig_addr_in, *addr, caller);
                        STAGE("arena shave tail-only flex map OK (protected display phys): phys=0x%lx len=0x%zx -> va=%p caller=%p",
                              dmStart, len, *addr, caller);
                        return 0;
                    }
                    *addr = orig_addr_in;
                    return rf ? rf : (int32_t)0x8002000cu;
                }
            }
        }
    }

    int32_t r = call_orig_map(addr, len, type, prot, flags, dmStart, maxPageSize, name, map_kind);
    if (r != 0 && !g_own_alloc && g_shave_n > 0 && addr) {
        long req_end = dmStart + (long)len;
        for (int si = g_shave_n - 1; si >= 0; si--) {
            ShaveEntry *se = &g_shaves[si];
            if (!se->orig_len) continue;
            long shave_cut = se->phys + (long)se->real_len;
            long shave_end = se->phys + (long)se->orig_len;
            if (dmStart >= shave_cut && req_end <= shave_end) {
                flush_map_run();
                LATE60_NOTE_GAME_ALLOC();
                int32_t rf = map_flex_aligned(addr, orig_addr_in, len, prot, flags, maxPageSize);
                if (rf == 0 && *addr) {
                    g_shave_tail_mapped = 1;
                    record_flex_vmap(*addr, len, dmStart, prot, se->type);
                    api_ring_push("%s(shave-tail phys=0x%lx len=0x%zx prot=0x%x fl=0x%x in=%p) = 0 va=%p c=%p",
                                  mname, dmStart, len, prot, flags, orig_addr_in, *addr, caller);
                    STAGE("arena shave tail-only flex map OK: phys=0x%lx len=0x%zx prot=0x%x flags=0x%x in=%p -> va=%p caller=%p",
                          dmStart, len, prot, flags, orig_addr_in, *addr, caller);
                    return 0;
                }
                *addr = orig_addr_in;
            }
        }
    }
    if (!g_own_alloc) {
        uintptr_t va_out = (r == 0 && addr && *addr) ? (uintptr_t)(*addr) : 0;
        uint32_t mcnt = __atomic_add_fetch(&g_dbg_maps, 1u, __ATOMIC_RELAXED);
        MP_CALL(mp_on_map(r, dmStart, len, va_out, prot, caller));
        api_ring_push("%s(phys=0x%lx len=0x%zx prot=0x%x fl=0x%x in=%p) = 0x%08x va=0x%lx c=%p",
                      mname, dmStart, len, prot, flags, orig_addr_in, (unsigned)r, (unsigned long)va_out, caller);
        if (r == 0 && len == 0x100000u && map_kind != 1) {
            uint32_t cnt = __atomic_load_n(&g_map_run_cnt, __ATOMIC_ACQUIRE);
            if (cnt > 0 && dmStart == g_map_run_phys_last + 0x100000L && va_out == g_map_run_va_last + 0x100000u &&
                prot == g_map_run_prot && flags == g_map_run_flags) {
                g_map_run_phys_last = dmStart;
                g_map_run_va_last = va_out;
                __atomic_add_fetch(&g_map_run_cnt, 1u, __ATOMIC_RELEASE);
                return r;
            }
            flush_map_run();
            g_map_run_phys0 = g_map_run_phys_last = dmStart;
            g_map_run_va0 = g_map_run_va_last = va_out;
            g_map_run_prot = prot;
            g_map_run_flags = flags;
            __atomic_store_n(&g_map_run_cnt, 1u, __ATOMIC_RELEASE);
        } else {
            flush_map_run();
        }
        int early_boot = (g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS);
        if (r != 0 || (early_boot && (len >= 0x100000u || mcnt <= 48u)))
            STAGE("game %s(phys=0x%lx len=0x%zx prot=0x%x flags=0x%x align=0x%zx in=%p) = 0x%08x va=%p caller=%p",
                  mname, dmStart, len, prot, flags, maxPageSize, orig_addr_in, (unsigned)r, (void *)va_out, caller);
        if (strcmp(g_title_id, "CUSA10249") == 0 && len == 0x2a000000u)
            a10249_log_budget("after_arenas");
    }
    return r;
}

static int32_t handle_game_map(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize,
                               const char *name, int map_kind, void *caller)
{
    int tid = scePthreadGetthreadid();
    int slot = tid_guard_enter(g_in_map_tids, tid);
    int32_t r = handle_game_map_inner(addr, len, type, prot, flags, dmStart, maxPageSize, name, map_kind, caller);
    tid_guard_leave(g_in_map_tids, slot);
    return r;
}

int32_t sceKernelMapDirectMemory_hook(void **addr, size_t len, int prot, int flags, long dmStart, size_t maxPageSize)
{
    return handle_game_map(addr, len, -1, prot, flags, dmStart, maxPageSize, NULL, 0, __builtin_return_address(0));
}
int32_t sceKernelMapNamedDirectMemory_hook(void **addr, size_t len, int prot, int flags, long dmStart, size_t maxPageSize, const char *name)
{
    return handle_game_map(addr, len, -1, prot, flags, dmStart, maxPageSize, name, 1, __builtin_return_address(0));
}
int32_t sceKernelMapDirectMemory2_hook(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize)
{
    int tid = scePthreadGetthreadid();
    if (g_own_alloc > 0 || tid_guard_active(g_in_map_tids, tid)) {
        return HOOK_CONTINUE(sceKernelMapDirectMemory2,
                             int32_t (*)(void **, size_t, int, int, int, long, size_t),
                             addr, len, type, prot, flags, dmStart, maxPageSize);
    }
    return handle_game_map(addr, len, type, prot, flags, dmStart, maxPageSize, NULL, 2, __builtin_return_address(0));
}

static Detour Detour_sceKernelAllocateMainDirectMemory __attribute__((unused));
static int g_main_dm_hooked __attribute__((unused)) = 0;
int32_t sceKernelAllocateMainDirectMemory_hook(size_t len, size_t align, int type, long *phys)
{
    return sceKernelAllocateDirectMemory_hook(0, (long)sceKernelGetDirectMemorySize(), len, align, type, phys);
}

static void unmap_shave_flex_vmaps(long phys_s, long phys_e)
{
    uint32_t fn = __atomic_load_n(&g_flex_vmap_n, __ATOMIC_ACQUIRE);
    for (uint32_t i = 0; i < fn && i < FLEX_VMAP_MAX; i++) {
        if (g_flex_vmap[i].va_end <= g_flex_vmap[i].va_start || g_flex_vmap[i].phys_start < 0) continue;
        size_t vlen = (size_t)(g_flex_vmap[i].va_end - g_flex_vmap[i].va_start);
        long vp_s = g_flex_vmap[i].phys_start;
        long vp_e = vp_s + (long)vlen;
        if (vp_s >= phys_s && vp_e <= phys_e) {
            void *va = (void *)g_flex_vmap[i].va_start;
            g_flex_vmap[i].va_start = 0;
            g_flex_vmap[i].va_end = 0;
            g_flex_vmap[i].arena_va_start = 0;
            g_flex_vmap[i].arena_va_end = 0;
            g_own_alloc++;
            sceKernelMunmap(va, vlen);
            g_own_alloc--;
        } else if (vp_s < phys_s && phys_s < vp_e && phys_e >= vp_e) {
            size_t keep_len = (size_t)(phys_s - vp_s);
            size_t trim_len = (size_t)(vp_e - phys_s);
            void *trim_va = (void *)(g_flex_vmap[i].va_start + keep_len);
            g_flex_vmap[i].va_end = g_flex_vmap[i].va_start + keep_len;
            if (g_flex_vmap[i].arena_va_end > g_flex_vmap[i].va_end) {
                g_flex_vmap[i].arena_va_end = g_flex_vmap[i].va_end;
            }
            g_own_alloc++;
            sceKernelMunmap(trim_va, trim_len);
            g_own_alloc--;
        } else if (phys_s <= vp_s && phys_e > vp_s && phys_e < vp_e) {
            size_t trim_len = (size_t)(phys_e - vp_s);
            void *trim_va = (void *)g_flex_vmap[i].va_start;
            g_flex_vmap[i].va_start += trim_len;
            g_flex_vmap[i].phys_start = phys_e;
            if (g_flex_vmap[i].arena_va_start < g_flex_vmap[i].va_start &&
                g_flex_vmap[i].arena_phys_start >= phys_s) {
                g_flex_vmap[i].arena_va_start = g_flex_vmap[i].va_start;
                g_flex_vmap[i].arena_phys_start = phys_e;
            }
            g_own_alloc++;
            sceKernelMunmap(trim_va, trim_len);
            g_own_alloc--;
        }
    }
}

static Detour Detour_sceKernelReleaseDirectMemory __attribute__((unused));
static int g_rel_dm_hooked __attribute__((unused)) = 0;
static Detour Detour_sceKernelCheckedReleaseDirectMemory __attribute__((unused));
static int g_crel_dm_hooked __attribute__((unused)) = 0;

#ifdef DUMP_SZ
static inline int32_t __attribute__((unused)) fallback_raw_checked_release_dm(off_t start, size_t len)
{
    return HOOK_CONTINUE(sceKernelReleaseDirectMemory, int32_t (*)(off_t, size_t), start, len);
}
#ifndef VCFG_HAS_RAW_CHECKED_RELEASE_DM
#define raw_sceKernelCheckedReleaseDirectMemory fallback_raw_checked_release_dm
#endif
#endif

static int32_t handle_release_dm_common(off_t start, size_t len, int is_checked, void *caller)
{
    if (!g_own_alloc && g_shave_n > 0) {
        long rel_s = (long)start;
        long rel_e = rel_s + (long)len;
        for (int si = g_shave_n - 1; si >= 0; si--) {
            ShaveEntry *se = &g_shaves[si];
            if (!se->orig_len) continue;
            long shave_cut = se->phys + (long)se->real_len;
            long se_end = se->phys + (long)se->orig_len;
            // Case A: Full release covering [se->phys, se_end)
            if (rel_s <= se->phys && rel_e >= se_end) {
                size_t real_len = se->real_len;
                long real_phys = se->phys;
                if (g_af_preshave_len && se->orig_len == g_af_preshave_len) g_c10249_tail_pending = 0;
                unmap_shave_flex_vmaps(shave_cut, se_end);
                se->orig_len = 0;
                se->real_len = 0;
                refresh_shave_globals();
                if (real_len == 0) {
                    __atomic_add_fetch(&g_dbg_releases, 1u, __ATOMIC_ACQ_REL);
                    api_ring_push("ReleaseDM(shave-syn phys=0x%lx len=0x%zx) = 0", rel_s, len);
                    if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE))
                        try_recover_hibernated_work();
                    return 0;
                }
                if (rel_s == real_phys && len > real_len) len = real_len;
                break;
            }
            // Case B: Sub-range release completely inside the shaved tail [shave_cut, se_end)
            // (e.g. CUSA10213 / CUSA11260 / CUSA12607 releasing tail pages): never pass to kernel!
            // Not with audio_fix: the pre-shaved tail phys belongs to the next arena, which the kernel placed there.
            if (!cusa04529_audio_fix() && rel_s >= shave_cut && rel_e <= se_end) {
                unmap_shave_flex_vmaps(rel_s, rel_e);
                if (rel_e == se_end) {
                    se->orig_len = (size_t)(rel_s - se->phys);
                    if (se->orig_len <= se->real_len && se->real_len == 0) se->orig_len = 0;
                    refresh_shave_globals();
                }
                __atomic_add_fetch(&g_dbg_releases, 1u, __ATOMIC_ACQ_REL);
                api_ring_push("ReleaseDM(shave-tail-sub phys=0x%lx len=0x%zx) = 0", rel_s, len);
                if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE))
                    try_recover_hibernated_work();
                return 0;
            }
            // Case C: Sub-range release straddling shave_cut (rel_s < shave_cut && rel_e > shave_cut)
            // (e.g. CUSA10213 / CUSA11260 / CUSA12607 freeing the upper portion of a shaved allocation):
            // clamp len to [rel_s, shave_cut) so we NEVER release our own g_pre_gpu_phys / g_pre_mem_phys at shave_cut!
            if (rel_s >= se->phys && rel_s < shave_cut && rel_e > shave_cut && rel_e <= se_end) {
                unmap_shave_flex_vmaps(shave_cut, rel_e);
                len = (size_t)(shave_cut - rel_s);
                se->real_len = (size_t)(rel_s - se->phys);
                se->orig_len = se->real_len;
                refresh_shave_globals();
                break;
            }
        }
    }
    // Hard physical-range guard: never allow a game ReleaseDirectMemory call (!g_own_alloc) to release
    // physical pages owned by our live g_pre_gpu, g_pre_work, or g_pre_mem blocks.
    if (!g_own_alloc && len > 0) {
        long rel_s = (long)start;
        long rel_e = rel_s + (long)len;
        long prot_s[3] = {
            (g_pre_gpu && g_pre_gpu_phys > 0) ? g_pre_gpu_phys : -1L,
            (g_pre_work && g_pre_work_phys > 0) ? g_pre_work_phys : -1L,
            (g_pre_mem && g_pre_mem_phys > 0) ? g_pre_mem_phys : -1L
        };
        long prot_e[3] = {
            (g_pre_gpu && g_pre_gpu_phys > 0) ? (g_pre_gpu_phys + (long)g_gpu_sz) : -1L,
            (g_pre_work && g_pre_work_phys > 0) ? (g_pre_work_phys + (long)g_pre_work_sz) : -1L,
            (g_pre_mem && g_pre_mem_phys > 0) ? (g_pre_mem_phys + (long)g_pre_size) : -1L
        };
        for (int pi = 0; pi < 3; pi++) {
            if (prot_s[pi] < 0) continue;
            if (rel_s < prot_e[pi] && rel_e > prot_s[pi]) {
                if (rel_s < prot_s[pi]) {
                    len = (size_t)(prot_s[pi] - rel_s);
                    rel_e = prot_s[pi];
                } else {
                    return 0;
                }
            }
        }
    }
    int is_ours = (g_own_alloc > 0) ||
                  (g_pre_mem && start >= (off_t)g_pre_mem_phys && start < (off_t)(g_pre_mem_phys + (long)g_pre_size)) ||
                  (g_pre_work && start == (off_t)g_pre_work_phys) ||
                  (g_pre_gpu && start == (off_t)g_pre_gpu_phys) ||
                  (g_dump_mem && start == (off_t)g_dump_phys);
    int32_t r = is_checked
        ? HOOK_CONTINUE(sceKernelCheckedReleaseDirectMemory, int32_t (*)(off_t, size_t), start, len)
        : HOOK_CONTINUE(sceKernelReleaseDirectMemory, int32_t (*)(off_t, size_t), start, len);
    if (!is_ours) {
        uint32_t rcnt = __atomic_add_fetch(&g_dbg_releases, 1u, __ATOMIC_ACQ_REL);
        api_ring_push("ReleaseDM(phys=0x%lx len=0x%zx) = 0x%08x c=%p", (long)start, len, (unsigned)r, caller);
        MP_CALL(mp_on_release((long)start, len, r));
        int early_boot = (g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS);
        if (r != 0 || (early_boot && (len >= 0x100000u || rcnt <= 32u)))
            STAGE("game ReleaseDirectMemory(phys=0x%lx len=0x%zx) = 0x%08x caller=%p", (long)start, len, (unsigned)r, caller);
        if (r == 0 && __atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE))
            try_recover_hibernated_work();
    }
    return r;
}

int32_t sceKernelReleaseDirectMemory_hook(off_t start, size_t len)
{
    return handle_release_dm_common(start, len, 0, __builtin_return_address(0));
}

#define sceKernelCheckedReleaseDirectMemory_hook vcfg_checked_rel_dm_hook
int32_t sceKernelCheckedReleaseDirectMemory_hook(off_t start, size_t len)
{
    return handle_release_dm_common(start, len, 1, __builtin_return_address(0));
}

static void debug_hooks_install(void);

typedef struct {
    void *start;
    off_t offset;
    size_t length;
    uint8_t protection;
    uint8_t type;
    int16_t reserved;
    int32_t operation;
} OrbisBatchMapEntry;
_Static_assert(sizeof(OrbisBatchMapEntry) == 0x20, "OrbisBatchMapEntry must be 32 bytes");

static Detour Detour_sceKernelBatchMap;
static int g_batch_map_hooked = 0;
static Detour Detour_sceKernelBatchMap2;
static int g_batch_map2_hooked = 0;

static int32_t call_orig_batch_map(void *entries, int numEntries, int *numOut, int flags, int is_bm2)
{
    if (is_bm2 && g_batch_map2_hooked)
        return HOOK_CONTINUE(sceKernelBatchMap2, int32_t (*)(void *, int, int *, int), entries, numEntries, numOut, flags);
    if (!is_bm2 && g_batch_map_hooked)
        return HOOK_CONTINUE(sceKernelBatchMap, int32_t (*)(void *, int, int *, int), entries, numEntries, numOut, flags);
    if (g_batch_map2_hooked)
        return HOOK_CONTINUE(sceKernelBatchMap2, int32_t (*)(void *, int, int *, int), entries, numEntries, numOut, flags);
    return HOOK_CONTINUE(sceKernelBatchMap, int32_t (*)(void *, int, int *, int), entries, numEntries, numOut, flags);
}

static ShaveEntry *find_shave_for_batch_entry(const OrbisBatchMapEntry *e, int *kind_out)
{
    if (!e || e->operation != 0 /*ORBIS_KERNEL_MAP_OP_MAP_DIRECT*/ || e->length == 0) return NULL;
    long dmStart = (long)e->offset;
    long req_end = dmStart + (long)e->length;
    for (int si = 0; si < g_shave_n; si++) {
        ShaveEntry *se = &g_shaves[si];
        if (!se->orig_len) continue;
        long shave_cut = se->phys + (long)se->real_len;
        long shave_end = se->phys + (long)se->orig_len;
        if (se->real_len > 0 && dmStart >= se->phys && dmStart < shave_cut && req_end > shave_cut && req_end <= shave_end) {
            if (kind_out) *kind_out = 1; // straddle
            return se;
        }
        if (dmStart >= shave_cut && req_end <= shave_end) {
            if (kind_out) *kind_out = 2; // tail-only
            return se;
        }
    }
    return NULL;
}

static int32_t handle_game_batch_map(void *entries, int numEntries, int *numOut, int flags, int is_bm2, void *caller)
{
    const char *bname = is_bm2 ? "BatchMap2" : "BatchMap";
    if (!g_own_alloc) flush_map_run();
    if (g_shave_orig_len > 0 && g_shave_n == 0) {
        record_shave_entry(g_shave_phys, g_shave_real_len, g_shave_orig_len, g_shave_type);
    } else if (g_shave_orig_len == 0 && g_shave_n > 0) {
        g_shave_n = 0;
    }

    int tid = scePthreadGetthreadid();
    int slot = tid_guard_enter(g_in_batch_tids, tid);
    OrbisBatchMapEntry *ent = (OrbisBatchMapEntry *)entries;
    int has_shave_hit = 0;
    if (!g_own_alloc && g_shave_n > 0 && ent && numEntries > 0 && numEntries <= 4096) {
        for (int i = 0; i < numEntries; i++) {
            if (find_shave_for_batch_entry(&ent[i], NULL)) {
                has_shave_hit = 1;
                break;
            }
        }
    }

    int32_t r = 0;
    int total_done = 0;
    if (!has_shave_hit) {
        r = call_orig_batch_map(entries, numEntries, numOut, flags, is_bm2);
        total_done = numOut ? *numOut : (r == 0 ? numEntries : 0);
    } else {
        int i = 0;
        while (i < numEntries) {
            int sh_kind = 0;
            ShaveEntry *se = find_shave_for_batch_entry(&ent[i], &sh_kind);
            if (!se) {
                int run_start = i;
                while (i < numEntries && !find_shave_for_batch_entry(&ent[i], NULL)) i++;
                int sub_done = 0;
                r = call_orig_batch_map(&ent[run_start], i - run_start, &sub_done, flags, is_bm2);
                if (r != 0) {
                    total_done += sub_done;
                    break;
                }
                total_done += (i - run_start);
                continue;
            }
            long dmStart = (long)ent[i].offset;
            size_t orig_len = ent[i].length;
            long shave_cut = se->phys + (long)se->real_len;
            int prot = (int)ent[i].protection;
            if (sh_kind == 1) {
                size_t real_part = (size_t)(shave_cut - dmStart);
                size_t tail_part = orig_len - real_part;
                ent[i].length = real_part;
                int sub_done = 0;
                r = call_orig_batch_map(&ent[i], 1, &sub_done, flags, is_bm2);
                ent[i].length = orig_len;
                if (r != 0 || !ent[i].start) {
                    if (r == 0) r = -1;
                    break;
                }
                g_shave_tail_mapped = 1;
                void *want_va = (uint8_t *)ent[i].start + real_part;
                int32_t rf = map_shaved_flex_tail(want_va, tail_part, shave_cut, prot, se->type,
                                                  (uintptr_t)ent[i].start, (uintptr_t)ent[i].start + orig_len, dmStart);
                api_ring_push("%s(shave-straddle idx=%d/%d phys=0x%lx len=0x%zx) = 0 va=%p rf=0x%x c=%p",
                              bname, i, numEntries, dmStart, orig_len, ent[i].start, (unsigned)rf, caller);
                STAGE("arena shave %s straddle OK: entry %d/%d phys=0x%lx real=0x%zx tail=0x%zx -> va=%p (rf=0x%08x)",
                      bname, i, numEntries, dmStart, real_part, tail_part, ent[i].start, (unsigned)rf);
                total_done++;
                i++;
            } else {
                void *orig_va = ent[i].start;
                void *got_va = orig_va;
                g_own_alloc++;
                int32_t rf;
                if (orig_va) {
                    rf = map_flex_at_va(orig_va, orig_len, prot);
                    if (rf != 0) {
                        got_va = NULL;
                        rf = sceKernelMapFlexibleMemory(&got_va, orig_len, prot, 0);
                    }
                } else {
                    rf = sceKernelMapFlexibleMemory(&got_va, orig_len, prot, 0);
                }
                g_own_alloc--;
                if (rf != 0 || !got_va) {
                    r = rf ? rf : -1;
                    break;
                }
                ent[i].start = got_va;
                g_shave_tail_mapped = 1;
                record_flex_vmap_ex(got_va, orig_len, dmStart, prot, se->type,
                                    (uintptr_t)got_va, (uintptr_t)got_va + orig_len, dmStart);
                api_ring_push("%s(shave-tail idx=%d/%d phys=0x%lx len=0x%zx) = 0 va=%p c=%p",
                              bname, i, numEntries, dmStart, orig_len, got_va, caller);
                STAGE("arena shave %s tail-only OK: entry %d/%d phys=0x%lx len=0x%zx -> va=%p",
                      bname, i, numEntries, dmStart, orig_len, got_va);
                total_done++;
                i++;
            }
        }
        if (numOut) *numOut = total_done;
    }
    tid_guard_leave(g_in_batch_tids, slot);

    if (!g_own_alloc) {
        int has_flex_op = has_shave_hit;
        if (!has_flex_op && ent && numEntries > 0 && numEntries <= 4096) {
            for (int bi = 0; bi < numEntries; bi++) {
                if (ent[bi].operation == 3 /*MAP_FLEXIBLE*/) { has_flex_op = 1; break; }
            }
        }
        if (has_flex_op) LATE60_NOTE_GAME_ALLOC();
        if (r != 0) __atomic_add_fetch(&g_dbg_batch_fail, 1u, __ATOMIC_RELAXED);
        uint32_t bcnt = __atomic_add_fetch(&g_dbg_batch_maps, 1u, __ATOMIC_RELAXED);
        int n_done = numOut ? *numOut : total_done;
        MP_CALL(mp_on_batch(entries, numEntries, n_done, r, caller));
        long e0_phys = (ent && numEntries > 0) ? (long)ent[0].offset : 0L;
        size_t e0_len = (ent && numEntries > 0) ? ent[0].length : 0u;
        void *e0_va = (ent && numEntries > 0) ? ent[0].start : NULL;
        int e0_op = (ent && numEntries > 0) ? ent[0].operation : -1;
        api_ring_push("%s(n=%d out=%d fl=0x%x e0:op=%d phys=0x%lx len=0x%zx va=%p) = 0x%08x c=%p",
                      bname, numEntries, n_done, flags, e0_op, e0_phys, e0_len, e0_va, (unsigned)r, caller);
        int early_boot = (g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS);
        if (r != 0 || (early_boot && bcnt <= 24u) || has_shave_hit)
            STAGE("game %s(n=%d out=%d flags=0x%x e0:op=%d phys=0x%lx len=0x%zx va=%p) = 0x%08x caller=%p",
                  bname, numEntries, n_done, flags, e0_op, e0_phys, e0_len, e0_va, (unsigned)r, caller);
    }
    return r;
}

int32_t sceKernelBatchMap_hook(void *entries, int numEntries, int *numOut, int flags)
{
    int tid = scePthreadGetthreadid();
    if (g_own_alloc > 0 || tid_guard_active(g_in_batch_tids, tid)) {
        return HOOK_CONTINUE(sceKernelBatchMap, int32_t (*)(void *, int, int *, int), entries, numEntries, numOut, flags);
    }
    return handle_game_batch_map(entries, numEntries, numOut, flags, 0, __builtin_return_address(0));
}

int32_t sceKernelBatchMap2_hook(void *entries, int numEntries, int *numOut, int flags)
{
    int tid = scePthreadGetthreadid();
    if (g_own_alloc > 0 || tid_guard_active(g_in_batch_tids, tid)) {
        return HOOK_CONTINUE(sceKernelBatchMap2, int32_t (*)(void *, int, int *, int), entries, numEntries, numOut, flags);
    }
    return handle_game_batch_map(entries, numEntries, numOut, flags, 1, __builtin_return_address(0));
}

static Detour Detour_sceKernelVirtualQuery;
static int g_vquery_hooked = 0;
int32_t sceKernelVirtualQuery_hook(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize)
{
    int32_t r = HOOK_CONTINUE(sceKernelVirtualQuery,
                              int32_t (*)(const void *, int, OrbisKernelVirtualQueryInfo *, size_t),
                              addr, flags, info, infoSize);
    if (r == 0 && !g_in_crash && !g_own_alloc && info && infoSize >= sizeof(OrbisKernelVirtualQueryInfo)) {
        uintptr_t q_va = (uintptr_t)addr;
        uint32_t fn = __atomic_load_n(&g_flex_vmap_n, __ATOMIC_ACQUIRE);
        for (uint32_t i = 0; i < fn && i < FLEX_VMAP_MAX; i++) {
            if (g_flex_vmap[i].phys_start < 0) continue; // skip internal alloc_flex_gpu buffers
            uintptr_t avs = g_flex_vmap[i].arena_va_start;
            uintptr_t ave = g_flex_vmap[i].arena_va_end;
            if (q_va >= avs && q_va < ave) {
                info->unk01 = (void *)avs;
                info->unk02 = (void *)ave;
                info->offset = (off_t)g_flex_vmap[i].arena_phys_start;
                info->unk04 = g_flex_vmap[i].prot;
                info->unk05 = g_flex_vmap[i].type;
                info->isFlexibleMemory = 0;
                info->isDirectMemory = 1;
                info->isCommitted = 1;
                break;
            }
        }
    }
    return r;
}

static void debug_hooks_install(void)
{
    HOOK32(sceKernelAllocateDirectMemory);
    HOOK32(sceKernelAvailableDirectMemorySize);
    HOOK32(sceKernelMapDirectMemory);
    HOOK32(sceKernelMapNamedDirectMemory);
    g_dm_hooks = 1;
    crash_load_modules();
    for (int i = 0; i < g_crash_nmods; i++) {   // the plugin's own text: callers inside it are the plugin's requests
        uintptr_t self = (uintptr_t)&debug_hooks_install;
        if (self >= g_crash_mods[i].base0 && self < g_crash_mods[i].end0) {
            g_self_mod_s = g_crash_mods[i].base0;
            g_self_mod_e = g_crash_mods[i].end0;
            g_self_data_s = g_crash_mods[i].base1;
            g_self_data_e = g_crash_mods[i].end1;
            break;
        }
    }
    const char *self_src = "modlist";
    if (g_self_mod_e <= g_self_mod_s) {
        // crashfix: on hardware sceKernelGetModuleList at plugin load lists only eboot.bin/libSceFios2/libc (field
        // crash logs: "LOADED MODULES (3)"), never the GoldHEN-loaded PRX, whatever its file name. Take the mapping
        // that holds our own code instead (same source as memprobe's own-text range).
        OrbisKernelVirtualQueryInfo self_vq;
        memset(&self_vq, 0, sizeof(self_vq));
        uintptr_t self = (uintptr_t)&debug_hooks_install;
        if (sceKernelVirtualQuery((const void *)self, 0, &self_vq, sizeof(self_vq)) == 0 &&
            (uintptr_t)self_vq.unk01 <= self && self < (uintptr_t)self_vq.unk02) {
            g_self_mod_s = (uintptr_t)self_vq.unk01;
            g_self_mod_e = (uintptr_t)self_vq.unk02;
            self_src = "vquery";
        }
    }
    if (g_self_data_e <= g_self_data_s) {   // no data segment from the module list: the mapping that holds our own bss
        OrbisKernelVirtualQueryInfo data_vq;
        memset(&data_vq, 0, sizeof(data_vq));
        uintptr_t dp = (uintptr_t)&g_self_data_s;
        if (sceKernelVirtualQuery((const void *)dp, 0, &data_vq, sizeof(data_vq)) == 0 &&
            (uintptr_t)data_vq.unk01 <= dp && dp < (uintptr_t)data_vq.unk02) {
            g_self_data_s = (uintptr_t)data_vq.unk01;
            g_self_data_e = (uintptr_t)data_vq.unk02;
        }
    }
    if (g_self_mod_e <= g_self_mod_s) STAGE("GAME OOM caller-check disabled: the plugin's own module bounds were not found");
    else {
        STAGE("own module bounds 0x%lx..0x%lx (src=%s)", (unsigned long)g_self_mod_s, (unsigned long)g_self_mod_e, self_src);
        STAGE("own data/bss bounds 0x%lx..0x%lx", (unsigned long)g_self_data_s, (unsigned long)g_self_data_e);
        vcfg_probe_set_self(g_self_mod_s, g_self_mod_e, g_self_data_s, g_self_data_e);   // crashfix: guard faults inside our module are reported
    }
    mp_install();
    ph_install();   // reads /data/bb_probe/physhm_probe only; the probe itself runs later on the io thread
    // Hook libkernel DirectMemory / BatchMap / VirtualQuery entrypoints directly via their resolved PLT/GOT symbols
    // (on PS4 firmware 11.00+, sceKernelGetModuleList only enumerates user modules and omits libkernel.sprx).
    if (!g_main_dm_hooked &&
        vcfg_hook_install(&Detour_sceKernelAllocateMainDirectMemory,
                          (uint64_t)(uintptr_t)&sceKernelAllocateMainDirectMemory,
                          (void *)&sceKernelAllocateMainDirectMemory_hook, "sceKernelAllocateMainDirectMemory"))
        g_main_dm_hooked = 1;
    if (!g_map2_dm_hooked &&
        vcfg_hook_install(&Detour_sceKernelMapDirectMemory2,
                          (uint64_t)(uintptr_t)&sceKernelMapDirectMemory2,
                          (void *)&sceKernelMapDirectMemory2_hook, "sceKernelMapDirectMemory2"))
        g_map2_dm_hooked = 1;
    if (!g_rel_dm_hooked &&
        vcfg_hook_install(&Detour_sceKernelReleaseDirectMemory,
                          (uint64_t)(uintptr_t)&sceKernelReleaseDirectMemory,
                          (void *)&sceKernelReleaseDirectMemory_hook, "sceKernelReleaseDirectMemory"))
        g_rel_dm_hooked = 1;
    if (!g_crel_dm_hooked &&
        vcfg_hook_install(&Detour_sceKernelCheckedReleaseDirectMemory,
                          (uint64_t)(uintptr_t)&sceKernelCheckedReleaseDirectMemory,
                          (void *)&sceKernelCheckedReleaseDirectMemory_hook, "sceKernelCheckedReleaseDirectMemory"))
        g_crel_dm_hooked = 1;
    if (!g_batch_map_hooked &&
        vcfg_hook_install(&Detour_sceKernelBatchMap,
                          (uint64_t)(uintptr_t)&sceKernelBatchMap,
                          (void *)&sceKernelBatchMap_hook, "sceKernelBatchMap"))
        g_batch_map_hooked = 1;
    if (!g_batch_map2_hooked &&
        vcfg_hook_install(&Detour_sceKernelBatchMap2,
                          (uint64_t)(uintptr_t)&sceKernelBatchMap2,
                          (void *)&sceKernelBatchMap2_hook, "sceKernelBatchMap2"))
        g_batch_map2_hooked = 1;
    if (!g_vquery_hooked &&
        vcfg_hook_install(&Detour_sceKernelVirtualQuery,
                          (uint64_t)(uintptr_t)&sceKernelVirtualQuery,
                          (void *)&sceKernelVirtualQuery_hook, "sceKernelVirtualQuery"))
        g_vquery_hooked = 1;
    crash_handlers_install();
    HOOK32(sceVideoOutOpen);
    HOOK32(sceVideoOutClose);
    g_dbg_hooks = 1;
    STAGE("debug hooks + crash signal handlers installed (always-on logger + Allocate/Available/Map/Release/BatchMap/VQuery trace, main_dm=%d map2=%d rel=%d bm=%d/%d vq=%d)",
          g_main_dm_hooked, g_map2_dm_hooked, g_rel_dm_hooked, g_batch_map_hooked, g_batch_map2_hooked, g_vquery_hooked);
}
static void debug_hooks_remove(void)
{
    if (g_vquery_hooked) { Detour_RestoreFunction(&Detour_sceKernelVirtualQuery); g_vquery_hooked = 0; }
    mp_remove();
    if (g_main_dm_hooked) { Detour_RestoreFunction(&Detour_sceKernelAllocateMainDirectMemory); g_main_dm_hooked = 0; }
    if (g_map2_dm_hooked) { Detour_RestoreFunction(&Detour_sceKernelMapDirectMemory2); g_map2_dm_hooked = 0; }
    if (g_rel_dm_hooked) { Detour_RestoreFunction(&Detour_sceKernelReleaseDirectMemory); g_rel_dm_hooked = 0; }
    if (g_crel_dm_hooked) { Detour_RestoreFunction(&Detour_sceKernelCheckedReleaseDirectMemory); g_crel_dm_hooked = 0; }
    if (g_batch_map_hooked) { Detour_RestoreFunction(&Detour_sceKernelBatchMap); g_batch_map_hooked = 0; }
    if (g_batch_map2_hooked) { Detour_RestoreFunction(&Detour_sceKernelBatchMap2); g_batch_map2_hooked = 0; }
    if (g_dm_hooks) {
        UNHOOK(sceKernelAllocateDirectMemory);
        UNHOOK(sceKernelAvailableDirectMemorySize);
        UNHOOK(sceKernelMapDirectMemory);
        UNHOOK(sceKernelMapNamedDirectMemory);
        g_dm_hooks = 0;
    }
    if (!g_dbg_hooks) return;
    UNHOOK(sceVideoOutOpen);
    UNHOOK(sceVideoOutClose);
    g_dbg_hooks = 0;
}
