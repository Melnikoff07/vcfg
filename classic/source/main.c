// bb_probe: 30 -> 60 Hz frame generation for PS4 games (GoldHEN plugin).
// Mode from the first byte of /data/bb_probe/inject (0 off .. 7 = old flow+warp, 8 = new pipeline, see build_dcb_flow8;
// v1.16:
//  - 1.1 FG Presets: Quality (strict 2x with real-timestamp midpoint phase & even hold pacing) vs Fast (aggressive 60 Hz
//        target for 20..40 fps games via fractional vblank pulldown scheduler, 1-2 mid frames at fractional t1/t2,
//        3-sample median jitter filter, queue backpressure guard, scene-cut & >66 ms repeat guard) vs Sharp (2x Catmull-Rom).
//  - 1.2 True Enhance AA: 12x12 LDS-tiled edge AA L/Z-span + directional AA directional anti-aliasing + texture gate +
//        edge-gated RCAS (Off / Light / Strong) in rcas8.ll, zero in-place neighbour race, zero 30 Hz flicker.
//  - 1.3 Corner FPS Overlay: Off / Small / Detailed with selectable corner (TL / TR / BR / BL), lock-free atomic
//        real game FPS (0.5 s window), output FPS (actual flips/s), frame time (ms) and GPU time (ms).
//  - 1.4 Universal Game Support: CUSA process filter (protects SceShellUI / Remote Play host), 2..8 display buffers,
//        auto-detection of 60 fps games (auto-disables FG), post-only native pass (build_dcb_post8) so L3+R3 menu,
//        FPS overlay and Enhance AA work even when FG is off or inert (720p/900p/60fps), periodic GOT pad patching.
#include <Common.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include "plugin_common.h"
#include "shaders.h"
static uint32_t g_hud_packed = 0;      // active HUD rectangle to copy from the real frame (8 px units)
static uint32_t g_hud_file_packed = 0; // HUD rectangle loaded from /data/bb_probe/hud_<TITLEID>
static volatile int g_opt_nofgk = 0;  // inject letter g: keep the static weight under foreground splats (A/B)
static volatile int g_opt_noanc = 0; // 8.5 inject letter L: fgs8 anchors off (head split fix A/B)
static volatile int g_opt_notp = 0;  // 8.5 inject letter T: me1 temporal candidates off (diagnostic)
static volatile int g_opt_nomf = 0;  // 8.5 inject letter M: mf8 field filter bypassed (diagnostic)
static volatile int g_opt_notex = 0; // 8.6 inject letter G: fgs8 texture gate off (A/B)
static volatile int g_opt_notpg = 0; // 8.6 inject letter P: me1 temporal support gate off (A/B)
static volatile int g_opt_sharp = 0; // inject letter S: sharper cubic (C 0.75) in the warp
static volatile int g_opt_nostr = 0; // inject letter b: straddle guard in warp8 off (A/B)
static volatile int g_opt_nocf = 0;  // inject letter k: confidence fallback off
#include "fg8_table.h"
#include "fg_res.h"
#include "gv.h"
int gv_search_locked(void);
#include "vnotify.h"   // on-screen notifications (queued anywhere, sent from io_thread)
#include "scanlog.h"   // persistent scan log /data/bb_probe/scan-<CUSA>.txt (queued anywhere, written by io_thread)
#include "thumb_live.h"   // dev builds only: 64x36 frame thumbnail + motion in probe.log (THUMB), thumb.pgm
#include "profile_pairs.h"   // pp_pool_tail (motion pairs)
#include "profile.h"   // one-run game profile /data/bb_probe/profile-<CUSA>-<ver>.bin (copies on io_thread)
#include "vov_glue.h"
#include "menu_combo.h"
#include "title_families.h"

#define PLUGIN_NAME "bb_probe"
#define LOG_DIR "/data/bb_probe"
#define LOG_PATH LOG_DIR "/probe.log"
#define INJECT 1
#define FG8_PAD 0   /* inline hooks on libScePad stay OFF (crash at ~frame 27-30); GOT patch + poll thread used */
#define INJECT_AFTER_FLIPS 120
#define MENU_NROWS 12

typedef struct {
    int framegen;        // 0 = off, 1 = on
    int mode;            // 8 = 8.6 pipeline
    int preset;          // 0 = Quality (2x), 1 = Fast (60 Hz pulldown), 2 = Sharp (2x cubic C=0.75)
    int sharpness;       // 0..100 (RCAS, 0 = off)
    int upscale;         // Enhance AA: 0 = off, 1 = Light AA, 2 = Strong AA
    int upscale_factor;  // 50..100
    int hud_protect;     // 0 = off, 1 = conservative, 2 = aggressive + hud file
    int game_vectors;    // 0 = off (safe default), 1 = on
    int fps_lock;        // 0 = auto, 20, 30, 60
    int menu_hold_ms;    // hold L3+R3 in ms to open menu (default 3000)
    int menu_opacity;    // 0..100 (default 80)
    int overlay;         // 0 = off, 1..2 = TL (Small/Detail), 3..4 = TR, 5..6 = BR, 7..8 = BL
    uint32_t menu_combo; // pad buttons held together to open the menu (menu_combo.h table, default L3+R3)
    int present_copy;    // 0 = auto, 1 = on, 2 = off; profile setting, not an overlay menu row
    int two_buffer;      // 1 = virtual flip queue for a double-buffered game (app engine choice "2-BUFFER"), read at start
    int pace_order;      // 0 = auto (!pcopy -> pre-submit), 1 = force pre-submit, 2 = force post-submit, 3 = timer pacing
    int shave_mode;      // 0 = auto (Valve+Shave), 1 = Valve only (no Shave), 2 = Late alloc (no early alloc at boot)
    int reg_mode;        // 0 = auto (inline extend + auto-reloc), 1 = separate group at top (16-N), 2 = deferred (frame 120)
    int post_mid;        // 0 = auto, 1 = generated mid frames only, 2 = generated + real frames,
                         //     3 = AA Light on the real frame too, with the static handling (Sharpness 0 only)
    int manual_mode;     // 0 = auto (algorithm), 1 = manual dev overrides active in config-<TITLE>.ini
    int vout_path;       // 0 = auto, 1 = decoupled sceVideoOutSubmitFlip path learned at runtime
    int gv_conv;         // -1 = auto/uncalibrated, 0..15 = learned motion-vector convention
    int audio_fix;       // CUSA04529-family audio DirectMemory variant: 0 = c87af66, 1 = Variant C (default for CUSA10249 and base-PS4 family titles), 2 = Variant D (opt-in via config-CUSA10249.ini)
    int below30;         // 0 = off (default), 1 = on: below 30 fps a pair predicted to take 3 refreshes shows 2 generated
                         //     frames; it only runs where the 2nd generated-frame buffer already exists (off otherwise)
    int dbg_mark_gen;    // 0 = off (default), 1 = draw 32x32 magenta marker in bottom-right corner on generated frames ONLY (T22a)
    int dbg_rec_shift;   // 0 = off (default), 1 = shift display VBlank phase by +1 VBlank so mid lands on C's VBlank parity (T22a)
    int shallow_queue;   // 0 = off (default: the game is handed back with 3-4 flips pending, as before), 1 = on
    int pro_try;         // 0 = off (default), 1 = opt-in per-title PS4 Pro conservative classic FG trial
    int fg_path;         // ENGSEL: 0 = AUTO (default), 1 = NEW (canvas), 2 = CLASSIC 2.36 (fgpath.h), read at start
    int force_fg;        // 0 = off (default), 1 = FG even on a game that runs a stable native 60 (paced to 30, forcefg core)
    int audio_fix_ini;   // 1 = audio_fix set in config.ini / config-<TITLE>.ini (the user's): wins over the adapt audio_fix_off latch
} fg_config_t;

static char g_title_id[16] = "UNKNOWN";
static int g_known_game = 0;
static int g_is_game_proc = 0;
static int g_hooks_installed = 0;
static volatile fg_config_t g_cfg = { 1, 8, 0, 0 /* SLIM: no sharpening */, 0, 100, 1, 0, 30, 3000, 80, 0, MENU_COMBO_DEFAULT, 0, 0, 0, 0, 0, 0, 0, 0, -1, 0, 0, 0, 0 };
static fg_config_t g_menu_edit    = { 1, 8, 0, 40, 0, 100, 1, 0, 30, 3000, 80, 0, MENU_COMBO_DEFAULT, 0, 0, 0, 0, 0, 0, 0, 0, -1, 0, 0, 0, 0 };
static volatile uint32_t g_mem_hibernate_count = 0;
static volatile uint32_t g_vout_fg_inited = 0;
static volatile uint32_t g_injects = 0;
static uint32_t g_last_adapt_sig = 0;
volatile int g_gv_cal_winner = -1;
volatile int g_gv_cal_locked = 0;
static volatile int g_last_pace_pre = 1;
static void pacefix_io(void);   // PACEFIX test switch (defined next to the pacers)
static volatile int g_pacefix;  // PACEFIX mode: 0 off, 1 post-submit vblank pacing, 2 + release one refresh earlier
static volatile int g_menu_open = 0, g_menu_sel = 0, g_cfg_save_req = 0;
static volatile uint64_t g_osd_toast_until = 0;
static char g_osd_toast[32] = "READY";
static char g_inert_reason[32] = "";
static volatile int g_detected_60fps = 0;
static volatile int g_fmt_supported = 1;
static volatile uint32_t g_last_gpu_ms_x100 = 0, g_last_hz_x10 = 600;
static volatile uint32_t g_vb_win_q8 = 0;   // refresh period measured over the last ~2 s of vblanks, Q24.8 us (0 = none yet)
static volatile uint32_t g_osd_real_fps_x10 = 300, g_osd_out_fps_x10 = 600, g_osd_frame_ms_x10 = 333;
static volatile uint32_t g_cur_pending_flips = 0, g_cur_gcq = 0;
// Latency of real frames: FIFO ring by submit sequence/flipArg (supports pending >= 8 without slot aliasing when pcopy=1 cycles 2 buffers).
#define LAT_FIFO_N 32u
typedef struct {
    uint64_t seq;
    uint64_t t_in;
    uint64_t t_sub;
    uint64_t pace_us;
    int64_t  flip_arg;
    int32_t  buf_idx;
    uint32_t consumed;
} LatFifoEntry;
static LatFifoEntry g_lat_fifo[LAT_FIFO_N];
static volatile uint32_t g_lat_fifo_w = 0;
static uint32_t g_lat_fifo_r = 0;
static volatile uint64_t g_sub_t[16];
static uint64_t g_lat_sum, g_lat_n, g_lat_max;
static uint64_t g_lat_pace_sum, g_lat_pace_max, g_lat_vout_sum, g_lat_vout_max;

static inline void lat_fifo_push(uint32_t buf_idx, int64_t flip_arg, uint64_t t_in, uint64_t t_sub, uint64_t pace_us)
{
    if (buf_idx >= 16u || !t_in) return;
    if (t_sub < t_in) t_sub = t_in;
    uint32_t w = __atomic_load_n(&g_lat_fifo_w, __ATOMIC_RELAXED);
    LatFifoEntry *e = &g_lat_fifo[w & (LAT_FIFO_N - 1u)];
    e->seq = (uint64_t)w + 1ull;
    e->t_in = t_in;
    e->t_sub = t_sub;
    e->pace_us = pace_us;
    e->flip_arg = flip_arg;
    e->buf_idx = (int32_t)buf_idx;
    __atomic_store_n(&e->consumed, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&g_lat_fifo_w, w + 1u, __ATOMIC_RELEASE);
}

static inline void lat_fifo_on_vout(int32_t cur_buf, int64_t flip_arg, uint64_t proc_t, uint32_t skipped_reals)
{
    if (cur_buf < 0 || cur_buf >= 16 || !proc_t) return;
    uint32_t w = __atomic_load_n(&g_lat_fifo_w, __ATOMIC_ACQUIRE);
    if (w - g_lat_fifo_r > LAT_FIFO_N) {
        uint32_t ovf = (w - g_lat_fifo_r) - LAT_FIFO_N;
        g_lat_fifo_r += ovf;
        skipped_reals = (skipped_reals > ovf) ? (skipped_reals - ovf) : 0u;
    }
    while (g_lat_fifo_r != w) {
        LatFifoEntry *eh = &g_lat_fifo[g_lat_fifo_r & (LAT_FIFO_N - 1u)];
        uint32_t c = __atomic_load_n(&eh->consumed, __ATOMIC_RELAXED);
        if (c ||
            (eh->t_sub && proc_t > eh->t_sub && proc_t - eh->t_sub >= 105000ull) ||
            (eh->t_in && proc_t > eh->t_in && proc_t - eh->t_in >= 150000ull)) {
            if (!c && skipped_reals > 0u) skipped_reals--;
            __atomic_store_n(&eh->consumed, 1u, __ATOMIC_RELAXED);
            g_lat_fifo_r++;
        } else if (skipped_reals > 0u) {
            __atomic_store_n(&eh->consumed, 1u, __ATOMIC_RELAXED);
            g_lat_fifo_r++;
            skipped_reals--;
        } else {
            break;
        }
    }
    for (uint32_t i = g_lat_fifo_r; i != w; i++) {
        LatFifoEntry *e = &g_lat_fifo[i & (LAT_FIFO_N - 1u)];
        if (__atomic_load_n(&e->consumed, __ATOMIC_RELAXED)) continue;
        if (e->buf_idx != cur_buf) continue;
        if (flip_arg != 0 && e->flip_arg != 0 && e->flip_arg != flip_arg) continue;
        if (proc_t <= e->t_in || proc_t < e->t_sub || proc_t - e->t_sub >= 105000ull || proc_t - e->t_in >= 150000ull) continue;
        uint64_t l_tot = proc_t - e->t_in;
        uint64_t l_pace = e->pace_us;
        uint64_t l_vout = proc_t - e->t_sub;
        __atomic_store_n(&e->consumed, 1u, __ATOMIC_RELAXED);
        g_lat_fifo_r = i + 1u;
        g_lat_sum += l_tot;
        if (l_tot > g_lat_max) g_lat_max = l_tot;
        g_lat_pace_sum += l_pace;
        if (l_pace > g_lat_pace_max) g_lat_pace_max = l_pace;
        g_lat_vout_sum += l_vout;
        if (l_vout > g_lat_vout_max) g_lat_vout_max = l_vout;
        g_lat_n++;
        return;
    }
}
static volatile uint32_t g_gv_letters_base = 0;
static volatile int g_ab_x_flag = 0;   // inject letter 'x' (developer A/B comparison mode: keep 30 fps pacing when FG off)

attr_public const char *g_pluginName = PLUGIN_NAME;
attr_public const char *g_pluginDesc = "Flip observer + mode 8.6 FG (2x/Fast60) + edge AA/directional AA Enhance + OSD";
attr_public const char *g_pluginAuth = "proyavka";
attr_public u32 g_pluginVersion = 0x00000110;

typedef struct {
    uint32_t format, tilingMode, aspectRatio, width, height, pitchInPixel, option, reserved0;
    uint64_t reserved1;
} VoAttr;

int32_t sceGnmSubmitAndFlipCommandBuffers(uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg);
int32_t sceGnmSubmitCommandBuffers(uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz);
int32_t sceGnmSubmitCommandBuffersForWorkload(uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz);
int32_t sceGnmSubmitAndFlipCommandBuffersForWorkload(uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[],
                                                     uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg);
int32_t sceVideoOutRegisterBuffers(int32_t handle, int32_t startIndex, void *const *addresses, int32_t bufferNum, const VoAttr *attr);
int32_t sceVideoOutUnregisterBuffers(int32_t handle, int32_t attributeIndex);
int32_t sceVideoOutSetFlipRate(int32_t handle, int32_t rate);
int32_t sceKernelAllocateDirectMemory(long searchStart, long searchEnd, size_t length, size_t alignment, int type, long *physAddrOut);
int32_t sceKernelReleaseDirectMemory(long start, size_t len);
int32_t sceKernelMapDirectMemory(void **addr, size_t length, int prot, int flags, long directMemoryStart, size_t maxPageSize);
int32_t sceKernelMapNamedDirectMemory(void **addr, size_t length, int prot, int flags, long directMemoryStart, size_t maxPageSize, const char *name);
size_t sceKernelGetDirectMemorySize(void);
int32_t sceVideoOutSubmitFlip(int32_t handle, int32_t index, uint32_t mode, int64_t arg);
int32_t sceKernelUsleep(uint32_t usec);

typedef struct {
    uint64_t count, processTime, tsc;
    int64_t flipArg;
    uint64_t submitTsc, reserved0;
    int32_t gcQueueNum, flipPendingNum, currentBuffer;
    uint32_t reserved1;
} VoFlipStatus;
typedef struct {
    uint64_t count, processTime, tsc, reserved;
    uint8_t flags, pad[7];
} VoVblankStatus;
int32_t sceVideoOutGetFlipStatus(int32_t handle, VoFlipStatus *st);
int32_t sceVideoOutGetVblankStatus(int32_t handle, VoVblankStatus *st);
int32_t sceGnmInsertWaitFlipDone(uint32_t *cmd, uint32_t numDwords, int32_t videoOutHandle, uint32_t displayBufferIndex);

int32_t scePadReadState(int32_t handle, void *data);
int32_t scePadGetHandle(int32_t userID, uint32_t controller_type, uint32_t controller_index);
int32_t sceUserServiceGetInitialUser(int32_t *userId);
int32_t scePadReadExt(int32_t handle, void *data, int32_t count);
int32_t scePadReadStateExt(int32_t handle, void *data);
int32_t scePadRead(int32_t handle, void *data, int32_t num);

HOOK_INIT(sceGnmSubmitAndFlipCommandBuffers);
HOOK_INIT(sceGnmSubmitCommandBuffers);
HOOK_INIT(sceGnmSubmitCommandBuffersForWorkload);
HOOK_INIT(sceGnmSubmitAndFlipCommandBuffersForWorkload);
HOOK_INIT(sceVideoOutRegisterBuffers);
HOOK_INIT(sceVideoOutSetFlipRate);
HOOK_INIT(sceVideoOutSubmitFlip);
HOOK_INIT(scePadReadState);
HOOK_INIT(scePadRead);

int scePthreadGetthreadid(void);
#define VCFG_TLS_SLOTS 32
static volatile int g_in_submit_tid[VCFG_TLS_SLOTS];
static volatile int g_in_submit_cnt[VCFG_TLS_SLOTS];

static inline int vcfg_in_submit_get(void)
{
    int tid = scePthreadGetthreadid();
    if (tid <= 0) tid = 1;
    for (int i = 0; i < VCFG_TLS_SLOTS; i++) {
        if (__atomic_load_n(&g_in_submit_tid[i], __ATOMIC_ACQUIRE) == tid)
            return __atomic_load_n(&g_in_submit_cnt[i], __ATOMIC_RELAXED);
    }
    return 0;
}

static inline void vcfg_in_submit_inc(void)
{
    int tid = scePthreadGetthreadid();
    if (tid <= 0) tid = 1;
    for (int i = 0; i < VCFG_TLS_SLOTS; i++) {
        if (__atomic_load_n(&g_in_submit_tid[i], __ATOMIC_ACQUIRE) == tid) {
            __atomic_add_fetch(&g_in_submit_cnt[i], 1, __ATOMIC_ACQ_REL);
            return;
        }
    }
    for (int i = 0; i < VCFG_TLS_SLOTS; i++) {
        int exp = 0;
        if (__atomic_compare_exchange_n(&g_in_submit_tid[i], &exp, tid, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
            __atomic_store_n(&g_in_submit_cnt[i], 1, __ATOMIC_RELEASE);
            return;
        }
    }
}

static inline void vcfg_in_submit_dec(void)
{
    int tid = scePthreadGetthreadid();
    if (tid <= 0) tid = 1;
    for (int i = 0; i < VCFG_TLS_SLOTS; i++) {
        if (__atomic_load_n(&g_in_submit_tid[i], __ATOMIC_ACQUIRE) == tid) {
            if (__atomic_sub_fetch(&g_in_submit_cnt[i], 1, __ATOMIC_ACQ_REL) <= 0) {
                __atomic_store_n(&g_in_submit_cnt[i], 0, __ATOMIC_RELEASE);
                __atomic_store_n(&g_in_submit_tid[i], 0, __ATOMIC_RELEASE);
            }
            return;
        }
    }
}

static volatile uint32_t g_wl_direct[2], g_wl_nested[2], g_vo_submit_flips = 0;
static int g_diag_hooks = 0;

static FILE *g_log = NULL;
static uint64_t g_freq = 0, g_t0 = 0, g_last = 0, g_win_t = 0, g_fps_win_t = 0;
static uint32_t g_flips = 0, g_win_n = 0, g_fps_win_n = 0;
static uint32_t g_ts_ticks_per_ms = 0;            // GPU timestamp clock, from the PASSES window (0 = not measured yet); moved up for net_time.h
static double g_win_max = 0.0;

// ---- 1.1: Frame interval & fractional pulldown scheduler state ----
static uint32_t g_dt_ring[3] = { 33366u, 33366u, 33366u };
static uint32_t g_ema_frame_us = 33366u;       // smoothed real frame interval in us
static int32_t  g_fast_acc_q16 = 0;            // Q16.16 fractional vblank accumulator for FG Fast (60 Hz target)
static int32_t  g_q2x_hold_acc = 0;            // Q16.16 sub-vblank hold accumulator for FG Quality (even 2x split)
static volatile uint32_t g_last_real_hold_us = 16683u; // duration previous real frame stayed on screen before mid

static void log_open(void)
{
    static int tried = 0;
    if (tried) return;
    tried = 1;
    sceKernelMkdir(LOG_DIR, 0777);
    // VCFG: the file log is written only while the app's "Debug log" switch is on (LOG_DIR/debug_log exists).
    // One file per game start; the previous one is kept as probe.prev.log for crash reports.
    FILE *on = fopen(LOG_DIR "/debug_log", "r");
    if (!on) return;
    fclose(on);
    remove(LOG_DIR "/probe.prev.log");
    rename(LOG_PATH, LOG_DIR "/probe.prev.log");
    g_log = fopen(LOG_PATH, "w");
}

#define VCFG_ENGINE "classic"
#define VCFG_TRACE_IO 1   // the trace file is written by io_thread (vcfg_trace_io_tick) once it runs
#include "vcfg_trace.h"
#include "vcfg_session.h"   // session summary (docs/telemetry/session-v1.md)
static void ses_collect(VcfgSession *s, uint64_t now_us);
#include "cpu_cost.h"
#include "rawsub_stat.h"

// Freeze diagnostics: time inside the raw submit calls and in our own hook body (rawsub_stat.h). Ticks of the process
// time counter; the io thread logs one RAWSUB line per 10 s and, at once, any single sample of 500 ms or more.
static rawsub_t g_rs_gnm, g_rs_vo, g_rs_own;
static volatile uint64_t g_raw_enter_t = 0;    // entry tick while a raw submit call runs, else 0
static volatile uint64_t g_hook_enter_t = 0;   // entry tick while our flip hook body runs, else 0
static volatile uint64_t g_raw_acc_t = 0;      // ticks spent in raw calls (hook total minus this = own time)
static volatile uint32_t g_rs_slow_us = 0, g_rs_slow_kind = 0;   // latched slow sample (1 gnm, 2 vo, 3 own)
static uint64_t rs_freq(void)
{
    if (!g_freq) g_freq = sceKernelGetProcessTimeCounterFrequency();
    return g_freq;
}
static void rs_note(rawsub_t *r, uint32_t kind, uint64_t dt)
{
    uint32_t us = rawsub_note(r, dt, rs_freq());
    if (us >= RS_SLOW_US) { __atomic_store_n(&g_rs_slow_kind, kind, __ATOMIC_RELAXED); __atomic_store_n(&g_rs_slow_us, us, __ATOMIC_RELAXED); }
}
static void rs_raw_end(rawsub_t *r, uint32_t kind, uint64_t t0)
{
    uint64_t dt = sceKernelGetProcessTimeCounter() - t0;
    g_raw_enter_t = 0;
    __atomic_fetch_add(&g_raw_acc_t, dt, __ATOMIC_RELAXED);
    rs_note(r, kind, dt);
}
// Own hook time: declared first in a hook; the cleanup runs on every return. Hook total minus the raw calls inside it.
typedef struct { uint64_t t0, acc0; int on; } rs_hook_t;
static rs_hook_t rs_hook_begin(int on)
{
    rs_hook_t h = { 0u, 0u, on };
    if (on) { h.t0 = sceKernelGetProcessTimeCounter(); h.acc0 = __atomic_load_n(&g_raw_acc_t, __ATOMIC_RELAXED); g_hook_enter_t = h.t0; }
    return h;
}
static void rs_hook_end(rs_hook_t *h)
{
    if (!h->on) return;
    g_hook_enter_t = 0;
    uint64_t tot = sceKernelGetProcessTimeCounter() - h->t0, raw = __atomic_load_n(&g_raw_acc_t, __ATOMIC_RELAXED) - h->acc0;
    rs_note(&g_rs_own, 3u, tot > raw ? tot - raw : 0u);
}
#define RS_HOOK_SCOPE(on) rs_hook_t rs_h __attribute__((cleanup(rs_hook_end))) = rs_hook_begin(on)
static int32_t vo_submit_flip_raw(int32_t handle, int32_t index, uint32_t mode, int64_t arg)
{
    uint64_t t0 = sceKernelGetProcessTimeCounter();
    g_raw_enter_t = t0;
    int32_t r = HOOK_CONTINUE(sceVideoOutSubmitFlip, int32_t (*)(int32_t, int32_t, uint32_t, int64_t), handle, index, mode, arg);
    rs_raw_end(&g_rs_vo, 2u, t0);
    return r;
}

// q-cpucost cuts (cpu_cost.h), one opt-in file each, read once by cc_read_cuts when the io thread starts.
static int g_cc_monev = 0, g_cc_iolazy = 0, g_cc_nospin = 0, g_cc_quiet = 0;
static int g_fast_pace = 0;   // FG Fast pacing (pace_policy.h fast_slots): opt-in file LOG_DIR/fastpace_<TITLE>
static volatile uint32_t g_cc_lines = 0, g_cc_klog_bytes = 0;   // lines through klog and their bytes (CPU plugin line)

static volatile uint32_t g_lgw_lock;   // lg_write may run on the game's thread (sync window) and the io thread at once
static void lg_write(const char *buf)
{
    slog_trace_line(buf);   // scanner / vectors / notify / inert lines (+ a timing burst per 10 s) to the scan log
    while (__atomic_exchange_n(&g_lgw_lock, 1u, __ATOMIC_ACQUIRE)) sceKernelUsleep(50);
    if (buf[0] == CC_QUIET_MARK) {   // quietlog: a periodic diagnostic line, probe.log only
        buf++;
    } else {
        klog("[bb_probe] %s", buf);
        g_cc_lines++;
        g_cc_klog_bytes += (uint32_t)strlen(buf) + 11u;
        vcfg_trace(buf);
    }
    log_open();
    if (g_log) { fputs(buf, g_log); fflush(g_log); }
    __atomic_store_n(&g_lgw_lock, 0u, __ATOMIC_RELEASE);
}

#define LGQ_N 32
static char g_lgq[LGQ_N][384];
static volatile uint32_t g_lgq_w = 0, g_lgq_r = 0, g_lgq_lock = 0, g_lgq_drop = 0;
static volatile int g_lg_async = 0;
// With the debug log on, the first seconds of a game start are written straight to disk on the calling thread (not
// through the queue), so a crash during loading keeps every line. Later lines go through the queue as before.
#define LG_SYNC_US 10000000ull
static uint64_t g_boot_t0;
static int lg_sync_window(void) { return g_log && g_boot_t0 && sceKernelGetProcessTime() - g_boot_t0 < LG_SYNC_US; }
static int lgq_trylock(void)
{
    for (int i = 0; i < 2000; i++)
        if (!__atomic_exchange_n(&g_lgq_lock, 1u, __ATOMIC_ACQUIRE)) return 1;
    return 0;
}
static void lgq_unlock(void) { __atomic_store_n(&g_lgq_lock, 0u, __ATOMIC_RELEASE); }

// PLLOG: plugin_load runs before libc's stdio is usable (boot_stage.h: stdio there faults in libSceLibcInternal), and
// lg_write opens the debug log with fopen. While plugin_load runs (g_pl_in, set by PL_SCOPE), a line from lg() / lgd()
// on any path goes to the kernel log and boot-<TITLE>.txt with raw kernel calls instead, so a helper that logs (e.g.
// forcefg_sync_ex with a saved Force FG) cannot fault the game start.
static volatile int g_pl_in = 0;
static void boot_stage(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void pl_scope_end(int *on) { if (*on) __atomic_store_n(&g_pl_in, 0, __ATOMIC_RELEASE); }
#define PL_SCOPE() int pl_scope __attribute__((cleanup(pl_scope_end))) = (__atomic_store_n(&g_pl_in, 1, __ATOMIC_RELEASE), 1)
static void lg_put_boot(char *buf)
{
    if (buf[0] == CC_QUIET_MARK) return;   // a periodic diagnostic line: nothing to keep from the start
    size_t n = strlen(buf);
    while (n && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) buf[--n] = 0;
    klog("[bb_probe] %s\n", buf);
    boot_stage("%s", buf);
}
// buf is a 384-byte line buffer (the size of a queue slot), so the whole slot is copied.
static void lg_put(char *buf)
{
    if (__atomic_load_n(&g_pl_in, __ATOMIC_ACQUIRE)) { lg_put_boot(buf); return; }
    if (g_lg_async && !lg_sync_window()) {
        if (lgq_trylock()) {
            if (g_lgq_w - g_lgq_r < LGQ_N) { memcpy(g_lgq[g_lgq_w % LGQ_N], buf, sizeof(g_lgq[0])); g_lgq_w++; } else g_lgq_drop++;
            lgq_unlock();
        } else g_lgq_drop++;
        return;
    }
    lg_write(buf);
}
void lg(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void lg(const char *fmt, ...)
{
    char buf[384];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    lg_put(buf);
}
// Periodic diagnostic line (LATENCY, CADENCE, PASSES, FRAMES, ...): the same as lg() unless quietlog is on; then it
// goes to probe.log only, and without the debug log it is not even formatted.
static void lgd(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void lgd(const char *fmt, ...)
{
    if (g_cc_quiet && !g_log) return;
    char buf[384];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf + (g_cc_quiet ? 1 : 0), sizeof(buf) - 1u, fmt, ap);
    va_end(ap);
    buf[sizeof(buf) - 1u] = 0;
    if (g_cc_quiet) buf[0] = CC_QUIET_MARK;
    lg_put(buf);
}

// File only (no klog, no trace copy): bulk debug lines such as FTRACE.
static void lg_file_only(const char *buf)
{
    while (__atomic_exchange_n(&g_lgw_lock, 1u, __ATOMIC_ACQUIRE)) sceKernelUsleep(50);
    if (g_log) { fputs(buf, g_log); fflush(g_log); }
    __atomic_store_n(&g_lgw_lock, 0u, __ATOMIC_RELEASE);
}

static void lg_drain(void)
{
    char buf[384];
    for (;;) {
        int have = 0;
        if (!lgq_trylock()) return;
        if (g_lgq_r != g_lgq_w) { memcpy(buf, g_lgq[g_lgq_r % LGQ_N], sizeof(buf)); g_lgq_r++; have = 1; }
        lgq_unlock();
        if (!have) return;
        lg_write(buf);
    }
}

// ---- display buffers (from RegisterBuffers) ----
static uint64_t g_buf[16];
static int g_nbuf = 0;
static uint32_t g_bw = 0, g_bh = 0, g_pitch = 0, g_prev_idx = 0xFFFFu, g_prev2_idx = 0xFFFFu;

static const uint32_t cs_code[] = {
    0x8F058804, 0x34000082, 0x7E0202FF, 0xFFFF00FF, 0xE0701000, 0x05000100, 0xBF810000,
    0xBF810000, 0xBF810000, 0xBF810000, 0xBF810000, 0xBF810000, 0xBF810000, 0xBF810000,
};

#define GPU_SZ 0x20000u
#define GPU_SZ_BASE 0x20000u
static uint32_t g_gpu_sz = GPU_SZ_BASE;
#define SLOT_SZ 0x1000u
#define SLOT0 0x1000u
#define DCB8_OFF 0x1C000u
#define DCB8_SZ  0x1000u
static uint8_t *g_gpu = NULL;
static uint64_t g_slot_cpu[4], g_ts_slot_seen = 0, g_ts_first = 0, g_ts_cpu_first = 0, g_ts_last = 0, g_ts_cpu_last = 0;
static uint32_t g_ts_n = 0;
static uint64_t g_praw[12];
static uint64_t g_ts_pass[4], g_pp[10], g_ts_span = 0, g_ts_span_max = 0;
static uint64_t g_pp_split[5];   // mode 8, per window: warp8 t2[4]..t2[5], rcas8+osd t2[5]..t2[7], pcopy8 t2[7]..t2[6],
                                 // rcas8 of the 1st mid t2[5]..t2[8], the rest (osd, 2nd mid) t2[8]..t2[7]
static uint32_t g_pp_split_n = 0;
static uint64_t g_pp_g2[3];      // 2nd generated frame (two_mids): osd + flip wait t2[8]..t2[9], phase8 + warp8 t2[9]..t2[10],
static uint32_t g_pp_g2_n = 0;   // rcas8 + osd t2[10]..t2[7]; frames that had it
static uint32_t g_ts_span_n = 0;
static uint32_t g_pend_seq = 0, g_pend_slot = 0;
static int g_inject_on = 0;
static int g_canvas_mode = 0;
static int canvas_release_blocked(void);
static void canvas_forget_pool(void);
static int g_gpu_state = 0; // 0 untried, 1 ok, -1 failed

static void *g_pre_gpu = NULL, *g_pre_work = NULL;
// netpool (netpool.h, canvas_live.h): canvas groups that live in the external physhm pool. g_np_work: g_pre_work is the
// pool's scratch group (never unmapped or released by us, only forgotten); g_cv_hist: the 1080p history as a
// DirectMemory block of its own (a 16 MB pool holds everything but the history).
#ifndef VCFG_NP_STATE_DEFINED
#define VCFG_NP_STATE_DEFINED
static uint32_t g_cv_np, g_cv_np_staged;
static uint64_t g_cv_np_base[5];
static int g_np_work;
static void *g_cv_hist;
static long g_cv_hist_phys;
static size_t g_cv_hist_sz;
static uint64_t g_cv_np_scan;   /* poolbig: our scanout in the pool (NP_FIT_SCAN), 0 = not */
static int g_np_mem;             /* poolbig: the registered scanout is g_cv_np_scan (never ours to unmap or release) */
#endif
static size_t cv_pool_need(void);
#define WORK_SZ   0x220000u
#define WORK_SZ_8 0x190000u
_Static_assert(W8_END <= WORK_SZ_8, "mode 8 work memory layout does not fit WORK_SZ_8");
_Static_assert(WORK_SZ_8 <= WORK_SZ, "WORK_SZ_8 must not exceed WORK_SZ");
_Static_assert(DCB8_OFF + 4 * DCB8_SZ <= GPU_SZ, "mode 8 DCB areas do not fit GPU_SZ");

#define MON_OFF 0xE00u
static volatile uint32_t *g_mon = NULL;
static uint32_t g_sh8_off[17];
static uint32_t g_xcam_off = 0;   // camnet: xcam8 (cam_mv) code offset in g_gpu, 0 = not placed (cam_mv off)         // code offsets in g_gpu: 0..9 pyr8..mf8, 10..13 gv8..gvz8, 14 rcas8, 15 osd8, 16 pcopy8
#define STATS_OFF 0x960u
#define CUT_BLOCKS 5600u
static uint32_t g_st_n = 0, g_st_cut_max = 0, g_st_cuts = 0, g_st_fgf = 0, g_st_fades = 0;
static uint64_t g_st_cut_sum = 0, g_st_fg_sum = 0;
static int32_t g_st_gmx = 0, g_st_gmy = 0;
static uint64_t g_pyr_last_cur_base = 0;
static uint32_t g_pyr_last_w = 0, g_pyr_last_h = 0, g_pyr_parity = 0;
static inline void pyr_cache_invalidate(void)
{
    g_pyr_last_cur_base = 0;
    g_pyr_last_w = 0;
    g_pyr_last_h = 0;
}
static int g_sh8_ok = 0;
static int g_opt_phase = 0, g_opt_early = 0, g_opt_marker = 0;
static volatile int g_fg_off = 0;
static uint8_t *g_dump_mem = NULL;
static volatile int g_dump_req = 0;
static volatile uint32_t g_dump_frame = 0;
#define DUMP_DONE_OFF 0xE20u
#define DUMP_SZ 0xC10000u
static int g_work_garlic = 0;

static int32_t g_handle = -1;
static VoAttr g_attr;
// Tile mode index of the T# descriptors we build for the game's output surfaces. tilingMode 0 (TILE) has always been index 10 (display 2D thin) and
// works on the base PS4. On a PS4 Pro (Neo mode) our writes (generated frames, overlay) come out in 128 px wide column garbage, so the layout there
// does not match. TEST build: on Neo the index sweeps through the candidates (15 s each, logged) unless tile_sweep=0; tile_idx=N in config-<TITLE>.ini
// pins one index (any console), tile_sweep=1 forces the sweep. Remove once the right Neo mode is known.
static volatile int g_tile_override = -1, g_tile_sweep = -1;   // sweep: -1 auto (Neo only), 0 off, 1 on
static volatile int g_is_neo = -1;
// PROTRY (2026-11-27): the PS4 Pro try mode. Every one of these is set / read only behind g_is_neo > 0; on a base PS4
// they stay 0 and each branch that reads them is the old one (prodiag.h pro_gate, tools/tests/test_protry.py).
static volatile int g_pro_cv_try = 0;      // PROPATH: this Pro start runs the canvas try (FG PATH AUTO / NEW, fgpath.h fgp_pro_start)
static volatile int g_pro_cls = 0;         // PROPATH: a Pro start on classic 2.36 with the classic strike + watchdog
static int g_pro_cls_off = 0;              // PROPATH: ... whose classic strike is on the disk: FG off, native
static int g_gv_boot_m8 = 0;               // plugin_load: mode 8 outside bench; pro_res_classic_now re-arms gv with it
static int g_ladder_cv_denied = 0;         // canvas denied for the title (cv_denied_title): the frame-120 ladder reason
static const char *g_pro_cls_why = 0;      // PROPATH: why this Pro start is classic (the ladder line, the notice)
static const char *volatile g_pro_strike_kind = "pro_try";   // PROPATH: strike file of this start: pro_try (canvas) / pro_cls (classic)
static int g_pro_cv_src = 0;               // where it came from: 0 off, 1 config-<CUSA>.ini / config.ini, 2 /data/bb_probe/pro_try
static int g_pro_cv_struck = 0;            // pro_try-<CUSA>.strike was on the disk at plugin_load (the try is paused)
static char g_pro_strike_why[64];          // its text
static volatile int g_pro_cv_active = 0;   // this session runs the normal canvas path on the Pro (strike armed at frame 120)
static volatile uint32_t g_pro_cv_good = 0;    // generated frames shown since then
static volatile int g_pro_cv_cleared = 0;  // the strike was removed: the try survived PRO_CV_GOOD_FRAMES generated frames
static int g_pro_gate_code = -1;           // prodiag.h PRO_G_* of this start's frame-120 check, -1 = not reached
static int g_pro_gate_said = 0;            // the Pro reason was put on screen (VN_PRO): the ladder adds no second text
static const char *g_ladder_tag_last = "none";   // the tag of the frame-120 ladder line (for the PROTRY line)
// crashfix: 1 = the frame-120 ladder ruled that no FG runs this boot (classic_refused / scan_only / classic_memo); the
// IO thread then stops the profile copier (its game-memory reads only risk a crash, CUSA37321 field crash in prof_copy)
static volatile int g_prof_fg_none = 0;
static uint32_t tile_idx_now(void)
{
    uint32_t base = (g_attr.tilingMode == 0) ? 10u : 8u;
    if (g_is_neo < 0) { g_is_neo = sceKernelIsNeoMode() ? 1 : 0; g_t_is_neo = (uint32_t)g_is_neo; }
    if (g_tile_override >= 0) return (uint32_t)g_tile_override;
    int sw = g_tile_sweep < 0 ? 0 : g_tile_sweep;   // default off; L3 + D-pad Left/Right (tile_hotkey) steps the index instead
    if (!sw || g_attr.tilingMode != 0) return base;
    static const uint32_t cand[] = { 10u, 14u, 13u, 9u, 12u, 11u };
    uint64_t sec = sceKernelGetProcessTime() / 1000000ull;
    uint32_t idx = cand[(sec / 15u) % (sizeof(cand) / sizeof(cand[0]))];
    static uint32_t last = 0xFFFFu;
    if (idx != last) { last = idx; lg("tile sweep: idx=%u at process time %llu s (neo=%d)\n", idx, (unsigned long long)sec, (int)g_is_neo); }
    return idx;
}
#define TILE_N 6
static const uint32_t k_tile_cand[TILE_N] = { 10u, 14u, 13u, 9u, 12u, 11u };
static void tile_file(char *p, size_t n) { snprintf(p, n, LOG_DIR "/tile_%s", g_title_id); }
static void tile_load(void)   // the index a tester picked with the hotkey, kept per game
{
    char p[96]; tile_file(p, sizeof(p)); FILE *f = fopen(p, "r"); if (!f) return;
    int v = -1; if (fscanf(f, "%d", &v) == 1 && v >= 0 && v < 32) g_tile_override = v;
    fclose(f); lg("tile index %d loaded from %s\n", v, p);
}
static void tile_hotkey(int dir)   // L3 + D-pad Right / Left while no menu is open: next / previous candidate, saved at once
{
    uint32_t cur = tile_idx_now(); int pos = 0;
    for (int i = 0; i < TILE_N; i++) if (k_tile_cand[i] == cur) pos = i;
    pos = (pos + dir + TILE_N) % TILE_N;
    g_tile_sweep = 0; g_tile_override = (int)k_tile_cand[pos];
    char p[96]; tile_file(p, sizeof(p)); FILE *f = fopen(p, "w"); if (f) { fprintf(f, "%d\n", g_tile_override); fclose(f); }
    snprintf(g_osd_toast, sizeof(g_osd_toast), "TILE %d", g_tile_override);
    g_osd_toast_until = sceKernelGetProcessTime() + 2500000ull;
    lg("tile hotkey: idx=%d (saved to %s)\n", g_tile_override, p);
}
static int g_mbuf_state = 0; // 0 untried, 1 ok, -1 failed
static int g_nmid = 3;
// Present copy (double-buffered games): the real frame is copied into one of two own buffers (g_ngame + 1, + 2) and
// that copy is flipped, so the game's buffer is free right after the copy instead of one refresh later. Mid frames
// use g_ngame. present_copy: 0 auto (games with 2 buffers), 1 on, 2 off.
static int g_pcopy_avail = 0, g_pcopy_k = 2;   // k mids + k copies
static volatile int g_pcopy_on = 0;
// mids: g_ngame .. g_ngame + k - 1, copies: g_ngame + k .. + 2k - 1 (rings, so the buffer the GPU writes has long
// left the screen and WaitFlipDone does not stall the GPU behind a full flip queue)
// g_mbase: index of our first extra display buffer. Verified titles: right after the game's buffers (g_ngame).
// Other titles: a separate VideoOut group at the top of the 16 indices, so a game that registers more buffers
// later (CUSA04841 crashed right after we took index 3) still finds its indices free.
static int g_mbase = 16;
#define IS_MID(b) (g_mbuf_state == 1 && (b) >= g_mbase && (b) < g_nbuf && !(g_pcopy_on && g_pcopy_k >= 2 && (b) >= g_mbase + g_pcopy_k))
static int g_ngame = 3;
// Highest display index the game itself registered + 1. Most games register one group at index 0; some register the
// same buffers again as further groups (0-1, 2-3, 4-5: seen on a 2-buffer title that then flips any of them).
static int g_game_idx_hi = 0;
static void *g_pre_mem = NULL;
static size_t g_pre_size = 0, g_pre_work_sz = 0;
static long g_pre_gpu_phys = 0, g_pre_work_phys = 0, g_pre_mem_phys = 0, g_dump_phys = 0;
// scan_tail (canvas_live.h cv_addr, scan_tail_arm): pool groups in the tail slack of our scanout allocation (g_pre_mem);
// release_early_mem clears g_cv_tail with the display, so cv_pool_need no longer matches the pool and canvas_setup stops
#ifndef VCFG_SCAN_TAIL_STATE
#define VCFG_SCAN_TAIL_STATE
static uint64_t g_cv_tail __attribute__((unused));
static uint32_t g_cv_tail_lo __attribute__((unused)), g_cv_tail_hi __attribute__((unused)), g_cv_tail_cut __attribute__((unused));
static int g_cv_fence0 __attribute__((unused));
#endif

#include "two_buffer_test.h"
#include "pace_policy.h"
#include "opt_status.h"
#include "prodiag.h"
int32_t sceVideoOutGetResolutionStatus(int32_t handle, VoResStatus *status);
static volatile int g_pro_try __attribute__((unused)) = 0;
static volatile int g_pro_try_active __attribute__((unused)) = 0;
static volatile int g_pro_try_strike_armed __attribute__((unused)) = 0;
static volatile int g_pro_try_tripped __attribute__((unused)) = 0;
static int g_pro_res_ok __attribute__((unused)) = 0;
static VoResStatus g_pro_res __attribute__((unused));
static int g_pro_downscale __attribute__((unused)) = 0;
static ProFpsStats g_pro_fps __attribute__((unused));
static ProWdState g_pro_wd __attribute__((unused));
static uint64_t g_pro_wd_last_mid_va __attribute__((unused)) = 0;
static uint32_t g_pro_wd_last_slot __attribute__((unused)) = 0;
static uint32_t g_pro_wd_last_seq __attribute__((unused)) = 0;
static size_t g_pro_wd_last_bytes __attribute__((unused)) = 0;
_Static_assert(MENU_NROWS == OPT_ROW_N, "in-game menu rows and opt_status.h rows");

// Option status (opt_status.h): copies of what the flip hooks already decided, read by the menu and the
// "options effective:" log line. Written once per real frame, never read back by a decision.
static volatile int g_st_fg_path = 0;        // path of the last generated frame: 1 SubmitAndFlip, 2 VideoOutSubmitFlip
static volatile uint32_t g_st_fg_frames = 0, g_st_fg_hits = 0;   // real frames / of them through frame generation
static volatile int g_st_fg_on = 0;          // more than half of the last ~0.25 s window (io thread): no flapping state
static volatile int g_st_shq_on = 0, g_st_pace_timer = 0;
static volatile uint32_t g_st_gv_frames = 0, g_st_gv_hits = 0;   // real frames / of them with warp8g (game vectors applied)
static volatile int g_st_gv_active = 0;      // more than half of the last ~0.25 s window (io thread)
static void opt_state_now(const fg_config_t *c, OptState *s);
static void opt_log_effective(const char *why);
#include "fg_state.h"
// FGSTATE (fg_state.h): the latest reason a real frame went out without a generated frame (FGW_NONE: generated) and
// how many real frames reached that decision. Written by the flip hooks, read by the monitor thread only.
static volatile uint32_t g_fgs_why = 0, g_fgs_noted = 0;
static inline void fgs_note(uint32_t why)
{
    __atomic_store_n(&g_fgs_why, why, __ATOMIC_RELAXED);
    __atomic_add_fetch(&g_fgs_noted, 1u, __ATOMIC_RELAXED);
}

// FTRACE (pace_policy.h): one 3 x 32-bit record per real frame, only while the debug log is on. The hook writes the
// hand-over / submit / own time, the monitor adds the time on screen and the vblanks held, the io thread prints them.
static uint32_t g_ft[FT_N][3];
static volatile uint32_t g_ft_w;          // records started by the hook
static volatile uint32_t g_ft_slot[16];   // per display buffer: record index + 1 of the real frame flipped to it
static uint32_t g_ft_r, g_ft_prev_h;      // io thread: next record to print, hand-over time of the last one printed
#include "bench_state.h"
#include "boot_stage.h"

static int g_safe = 0;            // 1: the title is not verified, observe first
static int g_safe_active = 0;     // 1: the late set-up succeeded, FG may run
static int g_safe_early = 0;      // 1: this start takes its memory early (state 1)
static int g_safe_never = 0;      // 1: state 2, never touch the game
static int g_ss_held;             // scanout_share: defined in debug_hooks.h (= 0), used by release_early_mem
static int g_ss_prev_fail = 0;    // scanout_share: the previous start did not reach frame 120 (boot marker)
static int64_t g_ss_prev_boot_sec = -1, g_ss_prev_boot_nsec = 0;   // mtime of that boot marker (-1 unknown)
static int g_ss_enabled = 0;      // scanout_share: /data/bb_probe/scanout_share not '0' (read in plugin_load)
static int g_ss_memo_boot = 0;    // scanout_share: scanout-<title>.early existed at plugin_load (a reserved start)
static int g_ss_miss_new = 0;     // scanout_share: this start wrote scanout-<title>.miss in plugin_load (kept at frame 120)
static int g_ss_scan_short = 0;   // scanout_share: frame 120, the pool held every group, only the scanout did not fit
static int g_ss_refused = -1;     // scanout_share: the frame-120 refusal step ran (-1 not yet, 1 wrote .early)
static int g_ss_load_measured = 0;   // scanout_share: plugin_load measured g_ss_load_free_2m (ss_early_hopeless)
static size_t g_ss_load_free_2m = 0; // scanout_share: free DirectMemory at plugin_load, largest 2 MB aligned block
static long g_low_sub2mb_end = 0x200000L; // end of initial partially-used sub-2MB region at boot

static inline void __attribute__((unused)) reset_mbuf_on_early_release(void)
{
    g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0; g_vq_on = 0; g_runtime_2buf = 0;
    g_scan_lin_lo = 0; g_scan_lin_hi = 0;   // the linear scanout range (fg8_table.h) goes with the buffers
}
#define VCFG_HAS_RESET_MBUF_ON_EARLY_RELEASE 1
// release_early_mem, before g_pre_mem is freed: a linear scanout range (fg8_table.h) inside the reserve goes with it,
// whatever g_mbuf_state is (a relocation failure leaves it at -1 with the buffers still in the reserve)
static inline void __attribute__((unused)) scan_lin_forget_pre_mem(void)
{
    if (g_pre_mem && g_scan_lin_lo < (uint64_t)(uintptr_t)g_pre_mem + g_pre_size &&
        g_scan_lin_hi > (uint64_t)(uintptr_t)g_pre_mem) {
        g_scan_lin_lo = 0; g_scan_lin_hi = 0;
    }
}
#define VCFG_HAS_SCAN_LIN_FORGET_PRE_MEM 1

#define FLEX_GPU_MAX 8
#ifndef VCFG_HAS_RESET_MBUF_ON_EARLY_RELEASE
static inline void __attribute__((unused)) reset_mbuf_on_early_release(void) {}
#endif
#ifndef VCFG_HAS_SCAN_LIN_FORGET_PRE_MEM
static inline void __attribute__((unused)) scan_lin_forget_pre_mem(void) {}
#endif
#define g_work_phys  g_pre_work_phys
#define g_extra_phys g_pre_mem_phys
static uint8_t *g_work = NULL;
typedef struct {
    void *aligned_va;
    void *raw_va;
    size_t raw_sz;
} FlexGpuSlot;
static FlexGpuSlot g_flex_gpu_slots[FLEX_GPU_MAX];

static volatile int g_own_alloc;
#ifndef VCFG_PBUF_STATE_DEFINED
#define VCFG_PBUF_STATE_DEFINED
static void *g_pbuf = NULL;
static long g_pbuf_phys = 0;
static size_t g_pbuf_sz = 0;
static int g_pbuf_ycocg = 0;
static int g_pbuf_valid = 0;
static uint32_t g_pbuf_last_seq = 0;
static uint64_t g_pbuf_prev_va = 0;
static uint32_t g_flip_ring_hist[8] __attribute__((unused));
static uint32_t g_flip_ring_cnt __attribute__((unused)) = 0;
#endif
// shave14, on for the CUSA18723 family when the game starts in a mode that shows two generated frames per pair (Fast
// or below30), opt-in by file for any other title (LOG_DIR/shave14_<TITLE>), decided once in plugin_load by s14_decide. A 3-buffer game whose
// boot valve shrinks the display reserve to 8 MiB (one generated-frame buffer) keeps S14_KEEP instead: two buffers, both
// DirectMemory, which VideoOut requires (it refuses FlexibleMemory, 0x80290013). The game allocation that is then short
// takes those 8 MiB as a longer FlexibleMemory tail (Arena Shaving, the mechanism that already backs 6 MiB today), and the
// history buffer g_pbuf (8 MiB of FlexibleMemory, idle in a 3-buffer ring) is not allocated, so the game ends its boot
// with the FlexibleMemory it has today. g_s14_state: 0 unused, 1 reserve kept at S14_KEEP, 2 two buffers registered,
// -1 back to today's single buffer (logged). g_s14_tail_extra > 0: the arena tail took that much more FlexibleMemory than
// it would with an 8 MiB reserve, so g_pbuf stays unallocated for the whole boot (alloc_pbuf_history).
#define S14_KEEP       0x1000000u   // 2 x (1920 x 1088 x 4 = 0x7F8000 rounded to 64 KiB) = 2 x 0x800000, on the valve's 2 MiB grid
#define S14_EXTRA      (S14_KEEP - 0x800000u)
#define S14_FLEX_FLOOR 0x1000000u   // shave_game_alloc: FlexibleMemory left after the tail, see the budget there
static int g_s14_on __attribute__((unused)) = 0;
static int g_s14_pbuf_logged __attribute__((unused)) = 0;
static volatile int g_s14_state __attribute__((unused)) = 0;
static size_t g_s14_tail_extra __attribute__((unused)) = 0, g_s14_flex_before __attribute__((unused)) = 0;
static int g_auto_canvas __attribute__((unused)) = 0;
static int g_auto_10bit_used __attribute__((unused)) = 0;
static int g_ladder_canvas_boot __attribute__((unused)) = 0;
static int g_ladder_classic_boot __attribute__((unused)) = 0;
static int g_ladder_memo_boot __attribute__((unused)) = 0;
static int g_ladder_wrote_memo __attribute__((unused)) = 0;
static char g_ladder_memo_line[160] __attribute__((unused)) = "";
static int g_auto_np_tried __attribute__((unused)) = 0;
static int g_auto_np_waiting __attribute__((unused)) = 0;
static int g_ladder_notified __attribute__((unused)) = 0;
static int g_ladder_inert_ik __attribute__((unused)) = -1;
static int g_ladder_native60 __attribute__((unused)) = 0;
static int g_ladder_60to30_logged __attribute__((unused)) = 0;
#define LATE60_MIN_30_WINS    16    // 16 x ~0.5 s windows = >= 8.0 s continuous class-30 streak
#define LATE60_GOOD_FG_FRAMES 600u  // good FG frames before clearing late60-<CUSA>.strike
#define LATE60_ALLOC_QUIET_US 8000000ull   // >= 8.0 s without game DM/BatchMap allocations
#define LATE60_WAIT_LOG_US    30000000ull  // periodic 30 s counter while game keeps allocating
static int g_late60_flag __attribute__((unused)) = 0;
static volatile int g_late60_done __attribute__((unused)) = 0;
static volatile int g_late60_req __attribute__((unused)) = 0;
static volatile int g_late60_active __attribute__((unused)) = 0;
static volatile int g_late60_np_hold __attribute__((unused)) = 0;
static volatile int g_late60_in_own __attribute__((unused)) = 0;
static volatile uint64_t g_late60_last_alloc_us __attribute__((unused)) = 0;
static volatile uint32_t g_late60_alloc_cnt __attribute__((unused)) = 0;
static int g_late60_wait_logged __attribute__((unused)) = 0;
static uint32_t g_late60_wait_checks __attribute__((unused)) = 0;
static uint64_t g_late60_wait_t_us __attribute__((unused)) = 0;
static int g_late60_30_wins __attribute__((unused)) = 0;
static volatile int g_late60_strike_armed __attribute__((unused)) = 0;
static volatile uint32_t g_late60_fg_good __attribute__((unused)) = 0;
#if VCFG_DEV_REMOTE
static int g_late60_test = 0;   // dev build only: LOG_DIR/late60_test (plugin_load reads it; see there)
#endif
/* late60 core (host-tested: tools/tests/test_betafix2.py) */
#define LATE60_OFF     0   // flag file '0' / 'off', a CUSA list without this title, a strike, or default on a PS4 Pro
#define LATE60_FORCED  1   // flag file '1' / 'on' / '*' / 'all' / empty / this CUSA: any title on the canvas path
#define LATE60_DEFAULT 2   // no flag file: only where the frame-120 canvas runs (late60_scope_ok)
/* The default scope: base PS4, 1920x1080, SDR scanout (8-bit 0x80xxxxxx, or 2_10_10_10 0x88000000; never HDR10 PQ
   0x88740000) - the same conditions the frame-120 set-up refuses on ("CANVAS NEO / RES / HDR PQ / FORMAT"), so a
   default late start never stops scan-only for a set-up that cannot run. */
static int __attribute__((unused)) late60_scope_ok(int neo, uint32_t w, uint32_t h, int fmt_ok, uint32_t dfmt, uint32_t sfmt)
{
    return !neo && w == 1920u && h == 1080u && fmt_ok && (dfmt == 10u || (dfmt == 9u && sfmt == 0x88000000u));
}
static int __attribute__((unused)) late60_gate(int flag, int scope_ok) { return flag == LATE60_FORCED || (flag == LATE60_DEFAULT && scope_ok); }
static int __attribute__((unused)) late60_boot_flag(int decided, int neo, int strike)   // plugin_load: file, console, strike
{
    if (strike) return LATE60_OFF;
    if (decided == LATE60_DEFAULT && neo > 0) return LATE60_OFF;
    return decided;
}
/* one ~0.5 s fps window: the 12..40 fps class-30 streak grows, any other window (60, a hitch, a load) restarts it */
static int __attribute__((unused)) late60_win(int wins, int cls, double rfps) { return (cls == 30 && rfps >= 12.0 && rfps < 40.0) ? wins + 1 : 0; }
enum { L60_NO = 0, L60_SCOPE, L60_COUNT, L60_WAIT, L60_FIRE };
/* tick, after a native_60fps frame 120 once the game runs at 30: NO flag off, SCOPE outside the default scope,
   COUNT streak < 8 s or memory hibernated, WAIT the game still allocates, FIRE start the late canvas set-up */
static int __attribute__((unused)) late60_fire_check(int flag, int scope_ok, int wins, int hib, int quiet)
{
    if (!late60_gate(flag, scope_ok)) return flag ? L60_SCOPE : L60_NO;
    if (wins < LATE60_MIN_30_WINS || hib) return L60_COUNT;
    return quiet ? L60_FIRE : L60_WAIT;
}
/* end late60 core */
/* fg60 core (host-tested: tools/tests/test_betafix3.py). FG is set up (canvas live) but the game itself delivers 60:
   frame 120 fell into a slow boot / logo phase. With FG running the game is paced to 30 and cannot show it; it does in
   any window FG does not generate (the governor's window without FG, its OFF tier, hibernation). One such window at
   >= 48 game submits/s (tick counts the game's own flips, never ours) starts a HOLD: FG stays off and the game's own
   rate is watched; >= 53 for 10 windows (5 s) -> LEAVE (native 60, late60 armed); a window under 53 -> RESUME (FG on
   as before). The way back after a LEAVE is the 30-class streak of the late start (8 s at 12..40 fps).
   C2 (beta18, CUSA00411): KEEP 45 let a 41-52 fps game LEAVE; it then sat at native ~46 fps (judder on 60 Hz, the
   "already 60 fps" text) because the way back needs < 40. KEEP is 53: only a game that delivers ~60 (164653: 59.9)
   leaves, one under 53 is paced to 30 with FG again. START stays 48: the governor's window without generation is 48
   frames (0.8 s at 60) and sm_rfps averages it with the paced 30 before it (one 60 window after 30 reads 45), so a
   higher START would miss a real 60 fps game there; the HOLD itself keeps FG off, so KEEP judges the game's own rate.
   KEEP judges the raw window rate (raw10 = tick's cur_rfps), not sm_rfps: sm_rfps still holds the paced-30 history, so
   a HOLD started at 48.0 would need a raw 58 to read 53, and a 53-57 fps game would flip HOLD/RESUME forever (a cold
   canvas frame on each RESUME). START stays on the smoothed rate (fps10). */
#define FG60_START_X10 480u
#define FG60_KEEP_X10  530u
#define FG60_WINS      10
typedef struct { int wins, hold; } fg60_t;
enum { FG60_NONE = 0, FG60_HOLD, FG60_RESUME, FG60_LEAVE };
static int __attribute__((unused)) fg60_step(fg60_t *s, int fg_setup, uint32_t fps10, uint32_t raw10)
{
    if (!fg_setup) { int was = s->hold; s->wins = s->hold = 0; return was ? FG60_RESUME : FG60_NONE; }
    if (fps10 > 750u) fps10 = 0u;   /* an uncapped loading spin is no frame rate */
    if (raw10 > 750u) raw10 = 0u;
    if (!s->hold) {
        if (fps10 < FG60_START_X10) return FG60_NONE;
        s->hold = 1; s->wins = 1;
        return FG60_HOLD;
    }
    if (raw10 < FG60_KEEP_X10) { s->wins = s->hold = 0; return FG60_RESUME; }
    if (++s->wins >= FG60_WINS) { s->wins = s->hold = 0; return FG60_LEAVE; }
    return FG60_HOLD;
}
/* end fg60 core */
/* forcefg core (host-tested: tools/tests/test_forcefg.py). force_fg = 1 in config-<CUSA>.ini: frame generation also on a
   game that runs a stable native 60. The game is paced to 30 by the player's fps_lock = 30 path (fps_lock 30,
   g_auto_route 0: pace_hz(30) / the FG pairs) and FG generates up to 60. The native-60 decisions (frame-120
   auto-detect, fg60 LEAVE, late60 at 60 class, dev late60_test) then leave g_detected_60fps at 0, so the frame-120
   ladder never takes its native_60fps step and late60 / LADDER 60->30 never has to bring FG back. Only while FG is
   on: every safety block ends the override, and then force_fg behaves as if it were off (a native 60 stays 60):
   FG off (early_crashes and pro_try_tripped: framegen 0, the menu), NO MBUF (g_mbuf_state -1), an INERT reason
   (CANVAS LOWMEM and the other safe-mode refusals, NO MBUF, PRO_TRY), the governor's OFF verdict for the session
   (all tiers dear; latched for the session in gov_end, see fg_forced). forcefg_sync_core keeps the player's lock and
   auto route while the force is on and gives them back when it ends (a block, the menu); a native-60 decision the force
   overrode is then taken (forcefg_sync). A late60 strike-write failure keeps its own state. fps_lock 20 stays 20. */
static int __attribute__((unused)) forcefg_active(int force_fg, int fg_off) { return force_fg && !fg_off; }
static int __attribute__((unused)) forcefg_fg60_setup(int setup, int forced) { return setup && !forced; }   /* fg60 never HOLDs / LEAVEs */
static int __attribute__((unused)) forcefg_lock(int force_fg, int framegen, int lock) { return (force_fg && framegen && lock != 20) ? 30 : lock; }
static int __attribute__((unused)) forcefg_blocked(int fg_off, int mbuf_state, int inert, int gov_off_all)
{
    return fg_off || mbuf_state < 0 || inert || gov_off_all;   /* inert: g_inert_reason starts with "INERT" */
}
/* on: the force is applied; lock / route: the player's fps_lock and auto route under it; applied: the lock it set;
   gov_end: the governor's OFF verdict ended the force, latched until force_fg is turned off (fg_forced, forcefg_sync) */
typedef struct { int on, lock, route, applied, gov_end; } forcefg_t;
/* want: force_fg, FG on, no block. plock / proute: the player's lock / auto route just taken from a config (or the FG
   path), -1 when the caller has none. Returns 1 when the force started, 2 when it ended (the player's lock and route
   given back), 0 otherwise. A given plock is the player's even when it is the forced 30 (a 30 set by hand survives
   the end); without one, a lock other than the applied one while on is the player's and the lock is given back only
   if nobody changed it since. */
static int __attribute__((unused)) forcefg_sync_core(forcefg_t *s, int want, int plock, int proute, volatile int *lock,
                                                     volatile int *route)
{
    if (want) {
        int start = !s->on;
        if (start) { s->on = 1; s->lock = plock >= 0 ? plock : *lock; s->route = proute >= 0 ? proute : *route; }
        else {
            if (plock >= 0) s->lock = plock;
            else if (*lock != s->applied) s->lock = *lock;
            if (proute >= 0) s->route = proute;
        }
        *lock = forcefg_lock(1, 1, s->lock);
        s->applied = *lock;
        *route = 0;
        return start;
    }
    if (!s->on) return 0;
    s->on = 0;
    if (plock >= 0) *lock = plock;
    else if (*lock == s->applied) *lock = s->lock;
    *route = proute >= 0 ? proute : s->route;
    return 2;
}
/* what one sync did, for its caller to log (forcefg_sync_do): r as forcefg_sync_core, took60 = the native 60 it overrode is taken */
typedef struct { int r, lock, route, plk, prt, gov_end, took60; char inert[40]; } forcefg_ev_t;
#define FORCEFG_ON_FMT   "FORCEFG: on: fps_lock %d (player %d), auto route 0 (player %d)"
#define FORCEFG_OFF_FMT  "FORCEFG: off (force_fg=%d framegen=%d fg_off=%d mbuf=%d inert='%s' gov_off=%u gov_end=%d): fps_lock %d, auto route %d"
#define FORCEFG_60_FMT   "FORCEFG: the native 60 it overrode is taken now -> FrameGen auto-disabled (60 Hz output limit)"
#define FORCEFG_OFF_ARGS(e) g_cfg.force_fg, g_cfg.framegen, g_fg_off, g_mbuf_state, (e).inert, cv_gov_off_all, (e).gov_end, (e).lock, (e).route /* (e).inert: the reason before took60 set its own */
/* end forcefg core */
static volatile uint32_t g_forcefg_seen = 0;   /* FORCEFG: one bit per native-60 decision force_fg overrode this boot */
static void __attribute__((unused)) forcefg_note(uint32_t bit, const char *what, double rfps, uint32_t n)
{
    if (__atomic_fetch_or(&g_forcefg_seen, bit, __ATOMIC_ACQ_REL) & bit) return;   /* one line per decision */
    lg("FORCEFG: native 60 seen (%s, %.1f fps, flip %u), FG kept on (force_fg=1)\n", what, rfps, n);
}
static int g_auto_route __attribute__((unused)) = 0;   /* BETAFIX5: fg_path AUTO, not manual, no in-game FG-on at 60 */
static int g_cls_auto __attribute__((unused)) = 0;     /* BETAFIX5: classic 2.36 reached by AUTO (memo / classic list) */
static int g_pro_auto __attribute__((unused)) = 0;     /* PROPATH: a Pro start under FG PATH AUTO (canvas first, classic 2.36 its fallback) */
static int g_fg60_left __attribute__((unused)) = 0;   /* fg60 left FG for native 60: FG returns only after 8 s at 30 */
static volatile int g_fg60_hold __attribute__((unused)) = 0;   /* fg60 HOLD: no generated frames, the game's own rate watched */
static volatile uint32_t g_io_gate __attribute__((unused)) = 0;
static volatile int g_mem_hibernating;
#ifndef LATE60_NOW_US
#ifdef TEX_ICON_SYSTEM
#define LATE60_NOW_US() sceKernelGetProcessTime()
#else
#define LATE60_NOW_US() 0ull
#endif
#endif
static inline int late60_alloc_quiet_now(void)
{
    uint64_t last = __atomic_load_n(&g_late60_last_alloc_us, __ATOMIC_ACQUIRE);
    if (!last) return 1;
    uint64_t now = LATE60_NOW_US();
    return now >= last && (now - last) >= LATE60_ALLOC_QUIET_US;
}
static char g_cv_fail_tag[32] __attribute__((unused)) = "";
static size_t g_cv_fail_need __attribute__((unused)) = 0;
static size_t g_cv_fail_free __attribute__((unused)) = 0;
static size_t g_cv_fail_short __attribute__((unused)) = 0;
static uint32_t g_cv_short_10th_mb __attribute__((unused)) = 0;
#ifndef LADDER_CALL
#define LADDER_CALL(x) do { } while (0)   // ladder section not included (host harness)
#endif
// Every path that shrinks or drops the display reserve reports here: below S14_KEEP shave14 is back to one buffer.
static void s14_reserve_now(size_t sz, const char *why)
{
    if (g_s14_state != 1 || sz >= S14_KEEP) return;
    g_s14_state = -1;
    STAGE("shave14: display reserve now 0x%zx (%s) -> one generated-frame buffer, as without shave14", sz, why);
}

static void free_dm_block(void **va, long *phys, size_t *sz, const char *tag)
{
    if (va != &g_pbuf && g_pbuf && (va == &g_pre_mem || va == &g_pre_work)) {
        free_dm_block(&g_pbuf, &g_pbuf_phys, &g_pbuf_sz, "pbuf");
        g_pbuf_ycocg = 0;
        g_pbuf_valid = 0;
        g_pbuf_last_seq = 0;
        g_pbuf_prev_va = 0;
    }
    if (!*va || !*sz) return;
    void *v = *va;
    long p = *phys;
    size_t s = *sz;
    *va = NULL;
    *phys = 0;
    *sz = 0;
    if (p < 0) {
        void *unmap_va = v;
        size_t unmap_sz = (s + 0x3FFFu) & ~(size_t)0x3FFFu;
        for (int i = 0; i < FLEX_GPU_MAX; i++) {
            if (g_flex_gpu_slots[i].aligned_va == v) {
                unmap_va = g_flex_gpu_slots[i].raw_va;
                unmap_sz = g_flex_gpu_slots[i].raw_sz;
                g_flex_gpu_slots[i].aligned_va = NULL;
                g_flex_gpu_slots[i].raw_va = NULL;
                g_flex_gpu_slots[i].raw_sz = 0;
                break;
            }
        }
        g_own_alloc++;
        int um = sceKernelMunmap(unmap_va, unmap_sz);
        g_own_alloc--;
        STAGE("memory valve: released flex %s va=%p (raw=%p len=0x%zx) unmap=0x%08x",
              tag, v, unmap_va, unmap_sz, (unsigned)um);
        return;
    }
    g_own_alloc++;
    int um = sceKernelMunmap(v, s);
    int rr = um == 0 ? sceKernelReleaseDirectMemory(p, s) : -1;
    g_own_alloc--;
    STAGE("memory valve: released %s va=%p phys=0x%lx len=0x%zx unmap=0x%08x release=0x%08x",
          tag, v, p, s, (unsigned)um, (unsigned)rr);
}
static void release_pbuf(void)
{
    free_dm_block(&g_pbuf, &g_pbuf_phys, &g_pbuf_sz, "pbuf");
    g_pbuf_ycocg = 0;
    g_pbuf_valid = 0;
    g_pbuf_last_seq = 0;
    g_pbuf_prev_va = 0;
}
static void release_early_dump(void)
{
    size_t sz = g_dump_mem ? (size_t)DUMP_SZ : 0;
    void *va = g_dump_mem;
    free_dm_block(&va, &g_dump_phys, &sz, "dump");
    g_dump_mem = NULL;
}
static void release_early_mem(void)
{
    if (canvas_release_blocked()) return;
#ifdef VCFG_NP_STATE_DEFINED
    if (g_np_mem)   // poolbig: the scanout is in the netpool (never g_pre_mem), not ours to unmap or release: forgotten
        STAGE("memory valve: display is the netpool scanout (0x%llx): forgotten, nothing unmapped or released",
              (unsigned long long)g_cv_np_scan);
    g_np_mem = 0;
#endif
    scan_lin_forget_pre_mem();
#ifdef VCFG_SCAN_TAIL_STATE
    g_cv_tail = 0u;   // scan_tail: the pool groups in the display tail go with it
#endif
    free_dm_block(&g_pre_mem, &g_pre_mem_phys, &g_pre_size, "display");
    if (!g_pre_mem && g_ss_held) {
        g_ss_held = 0;
        STAGE("scanout_share: the early display reserve was given back (valve or refusal)");
    }
    s14_reserve_now(0, "released");
    if (g_mbuf_state == 1) reset_mbuf_on_early_release();
    if (g_mbuf_state == 1) g_mbuf_state = -1;
    pyr_cache_invalidate();
}
#ifdef VCFG_NP_STATE_DEFINED
// g_pre_work of a netpool canvas is the pool's scratch group: not ours to unmap or release, only forgotten
static void canvas_work_free(const char *tag)
{
    if (g_np_work) {
        STAGE("memory valve: %s is the netpool's scratch group (%p): forgotten, nothing unmapped or released", tag, g_pre_work);
        if (g_pbuf) {
            free_dm_block(&g_pbuf, &g_pbuf_phys, &g_pbuf_sz, "pbuf");
            g_pbuf_ycocg = 0; g_pbuf_valid = 0; g_pbuf_last_seq = 0; g_pbuf_prev_va = 0;
        }
        g_pre_work = NULL; g_pre_work_phys = 0; g_pre_work_sz = 0; g_np_work = 0;
        return;
    }
    free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, tag);
}
// a refusal after the netpool layout was chosen: the history block goes back, the canvas forgets the pool (the pool
// itself stays mapped until the game exits: the creator frees it then)
static void canvas_np_drop(void)
{
    if (g_cv_hist) free_dm_block(&g_cv_hist, &g_cv_hist_phys, &g_cv_hist_sz, "canvas history (netpool layout)");
    g_cv_hist = NULL; g_cv_hist_sz = 0;
    g_cv_np = 0; g_cv_np_staged = 0;
    g_cv_np_scan = 0; g_np_mem = 0;   // poolbig: the pool scanout is forgotten with the layout (the pool stays mapped)
}
#endif
// memory valve step 1 (yield_early_dm_in_range, debug_hooks.h) gave the boot work block to the game this start. At frame
// 120 safe_try_activate may then take the work block from FlexibleMemory without the 8 MB headroom (CUSA17722 base PS4:
// the valve fired at boot, free DirectMemory at frame 120 0x110000 against WORK_SZ_8 0x190000, FlexibleMemory 0x200000).
static int g_valve_work_yielded = 0;
// The work block came from FlexibleMemory on that path (1); 2: it was given back to a game allocation (shave_game_alloc
// tail) and stays out of FlexibleMemory. While set, the overlay takes no FlexibleMemory either (vov_ready).
// release_early_work clears 1 once the block is gone; hibernate_flex_work sets 2 before its release (1 again if the
// block stays).
static int g_valve_flex_work = 0;
static int g_valve_flex_on __attribute__((unused)) = 0;   // VALVEFLEX: LOG_DIR/valve_flex, read once in plugin_load; 0 = the path above never starts
static void release_early_work(void)
{
    if (canvas_release_blocked()) return;
    if (g_canvas_mode) canvas_forget_pool();
#ifdef VCFG_NP_STATE_DEFINED
    canvas_work_free("work");
#else
    free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, "work");
#endif
    g_work = NULL;
    g_work_garlic = 0;
    pyr_cache_invalidate();
    // safe_refuse, ladder_enter_scan_only, shutdown: the FlexibleMemory work block is gone, the overlay may use
    // FlexibleMemory again. 2 stays: the game holds that memory (hibernate_flex_work).
    if (!g_pre_work && g_valve_flex_work == 1) g_valve_flex_work = 0;
}
static void release_early_gpu(void)
{
    if (canvas_release_blocked()) return;
    // gpu_init() made g_pre_gpu the live g_gpu (g_mon/g_done point into it, the GPU may still write labels): freeing it
    // here leaves them dangling (CUSA01004 be_fgflip SIGSEGV after safe_refuse on the flip thread). Keep the block.
    if (g_pre_gpu && (g_gpu_state != 0 || g_gpu == (uint8_t *)g_pre_gpu)) {
        STAGE("gpu block kept (live) va=%p", g_pre_gpu);
        return;
    }
    if (g_canvas_mode) canvas_forget_pool();
    size_t sz = g_pre_gpu ? (size_t)g_gpu_sz : 0;
    free_dm_block(&g_pre_gpu, &g_pre_gpu_phys, &sz, "gpu");
}

static volatile int g_adapt_shave2_failed __attribute__((unused)) = 0;
static volatile int g_adapt_early_crashes __attribute__((unused)) = 0;
// adapt key audio_fix_off: a CUSA04529-family start (not CUSA10249) crashed early after the audio_fix pre-shave. Kept by
// every adapt writer until the user deletes adapt-<TITLE>.ini or a new plugin version unlinks it
// (check_title_version_upgrade compares VCFG_TRACE_VERSION, the plugin version, not the game's: a game update alone
// keeps the latch). adapt_audio_fix_latch turns the title default audio_fix off; an audio_fix in the user's ini wins.
static volatile int g_adapt_audio_fix_off __attribute__((unused)) = 0;
// adapt key oom_adapt: an OOMADAPT rollback (game OOM crash) already ran. The 2nd one also turns FG off (oom_fg_off);
// shave2_failed alone cannot tell, a non-OOM rollback sets it too. Kept by every adapt writer.
static volatile int g_adapt_oom_adapt __attribute__((unused)) = 0;
// adapt keys oom_fg_off / oom_safe_prev: the 2nd OOMADAPT crash turned FG off (framegen = 0) and wrote safe state 2;
// oom_safe_prev is the safe state of the start that crashed. Kept by every adapt writer until oom_fg_off_expire clears
// both once a start reaches INJECT_AFTER_FLIPS + 600 flips without a crash (FG off included) and puts the state back.
static volatile int g_adapt_oom_fg_off __attribute__((unused)) = 0;
static volatile int g_adapt_oom_safe_prev __attribute__((unused)) = 0;
// safe state this start runs in (plugin_load, after the marker step); oom_fg_off_expire sets it to the state it puts
// back, so an OOM crash later in the same session records that one as oom_safe_prev. Atomic: the crash handler reads it.
static int g_safe_st_boot __attribute__((unused)) = 0;
// the adapt keys of OOMADAPT step 2 (a printf format: oom_safe_prev), one text for every adapt writer
#define ADAPT_OOM_FG_OFF_KEYS "oom_fg_off = 1\noom_safe_prev = %d\n"
// FG forced off by the adapt file: 2 consecutive early crashes, or the 2nd OOMADAPT crash (until oom_fg_off_expire)
static inline __attribute__((unused)) int adapt_fg_forced_off(void)
{
    return g_adapt_early_crashes >= 2 || g_adapt_oom_fg_off;
}
static int g_pbuf_skip_logged __attribute__((unused)) = 0;

// ---- late60 game-allocation quiescence recorder ----
static inline void late60_note_game_alloc(void)
{
    if (!g_late60_flag || __atomic_load_n(&g_late60_in_own, __ATOMIC_ACQUIRE) > 0) return;
    __atomic_add_fetch(&g_late60_alloc_cnt, 1u, __ATOMIC_RELAXED);
    uint64_t t = LATE60_NOW_US();
    __atomic_store_n(&g_late60_last_alloc_us, t ? t : 1ull, __ATOMIC_RELEASE);
}
#undef LATE60_NOTE_GAME_ALLOC
#define LATE60_NOTE_GAME_ALLOC() late60_note_game_alloc()

#include "debug_hooks.h"
#include "updnotice.h"   // once-a-day "VCFG update may be available" hint (io_thread only; after debug_hooks.h: ph_syscall6)

// Largest free direct-memory range for an alignment, for the logs: a refused allocation is a refused request (length,
// alignment, type), not proof that no memory is left. OpenOrbis declares this call with by-value outputs, hence the cast.
static size_t dm_avail(size_t align)
{
    return dm_avail_range(0, (long)sceKernelGetDirectMemorySize(), align, NULL);
}

// Allocate GPU-accessible memory from FlexibleMemory (prot 0x33 = PROT_CPU_RW | PROT_GPU_RW) so g_gpu, g_work, and
// overlay bitmaps consume 0 bytes of DirectMemory when DirectMemory is exhausted or tight.
// Verifies 256-byte shader alignment (SH_PGM_LO/HI_CS), 32-byte descriptor table alignment, 8-byte EOP label alignment,
// and 48-bit GPU virtual address range for V# descriptors.
static void *alloc_flex_gpu(size_t sz, size_t align)
{
    if (!sz) return NULL;
    if (align < 0x4000u) align = 0x4000u;
    if (align & (align - 1u)) {
        size_t p2 = 0x4000u;
        while (p2 < align) p2 <<= 1;
        align = p2;
    }
    size_t sz_al = (sz + 0x3FFFu) & ~(size_t)0x3FFFu;
    void *raw = NULL;
    size_t map_sz = sz_al;
    g_own_alloc++;
    int32_t r = sceKernelMapFlexibleMemory(&raw, map_sz, 0x33 /*PROT_CPU_RW | PROT_GPU_RW*/, 0);
    if (r == 0 && raw && (((uintptr_t)raw & (align - 1u)) != 0)) {
        sceKernelMunmap(raw, map_sz);
        raw = NULL;
        map_sz = sz_al + align - 0x4000u;
        r = sceKernelMapFlexibleMemory(&raw, map_sz, 0x33 /*PROT_CPU_RW | PROT_GPU_RW*/, 0);
    }
    g_own_alloc--;
    if (r != 0 || !raw) {
        STAGE("alloc_flex_gpu FAILED: sz=0x%zx align=0x%zx r=0x%08x", sz, align, (unsigned)r);
        return NULL;
    }
    uintptr_t raw_u = (uintptr_t)raw;
    uintptr_t aligned_u = (raw_u + align - 1u) & ~(uintptr_t)(align - 1u);
    // Verify 256-byte shader code alignment, 8-byte EOP alignment, and 48-bit V# GPU VA range:
    if ((aligned_u & 0xFFu) != 0 || (aligned_u >> 48) != 0 || ((aligned_u + sz_al - 1u) >> 48) != 0) {
        sceKernelMunmap(raw, map_sz);
        STAGE("alloc_flex_gpu FAILED alignment/VA check: raw=%p aligned=0x%lx sz=0x%zx", raw, (unsigned long)aligned_u, sz);
        return NULL;
    }
    void *aligned = (void *)aligned_u;
    for (int i = 0; i < FLEX_GPU_MAX; i++) {
        if (!g_flex_gpu_slots[i].aligned_va) {
            g_flex_gpu_slots[i].aligned_va = aligned;
            g_flex_gpu_slots[i].raw_va = raw;
            g_flex_gpu_slots[i].raw_sz = map_sz;
            break;
        }
    }
    record_flex_vmap(aligned, sz_al, -1L, 0x33, 0);
    memset(aligned, 0, sz);
    STAGE("alloc_flex_gpu ok: sz=0x%zx align=0x%zx va=%p (raw=%p map_sz=0x%zx, 0 DirectMemory bytes)",
          sz, align, aligned, raw, map_sz);
    return aligned;
}

// 1: alloc_dm_range never falls back to FlexibleMemory (the canvas pool and control: DirectMemory only)
static int g_dm_no_flex = 0;
// np_slim (/data/bb_probe/np_slim, any content; absent = off; read once in plugin_load, np_slim_note): 1. the 4 MB margin
// beside a fresh scanout drops to NP_SLIM_MARGIN (np_dm_fits, canvas_dm_fits, avail_need, the one-buffer scanout rule);
// 2. the control and base blocks (CV_CTL_BYTES + GPU_SZ_BASE) take FlexibleMemory first, so the netpool fit no longer
// counts them in game DirectMemory when FlexibleMemory holds them; 3. the np720 scanout goes on the 64 KB grid instead
// of 2 MB (VideoOut 64 KB alignment unproven: logged). 0: every rule as before.
static int g_np_slim = 0;
#define NP_SLIM_MARGIN 0x40000u
// the netpool canvas layout is active (g_cv_np, set by canvas_np_choose) AND the flag: only then the small margin
// (a title without the pool keeps the 4 MB beside its scanout)
static int g_np_slim_own_flex __attribute__((unused)) = 0;   // canvas_np_choose: control + base go to FlexibleMemory (np_slim_own_in_flex held)
static inline size_t scan_margin(void) { return g_np_slim && g_cv_np ? (size_t)NP_SLIM_MARGIN : (size_t)0x400000u; }
static void *alloc_dm_range(long s, long e, size_t len, size_t align, int type, long *phys_out)
{
    long phys = 0; void *addr = NULL;
    g_own_alloc++;
    int r = sceKernelAllocateDirectMemory(s, e, len, align, type, &phys);
    int stage = r == 0 ? 2 : 1;
    if (r == 0) r = sceKernelMapDirectMemory(&addr, len, 0x33 /*CPU rw + GPU rw*/, 0, phys, align);
    g_own_alloc--;
    if (r != 0 || !addr) {
        if (stage == 2) sceKernelReleaseDirectMemory(phys, len);
        size_t dm_sz = sceKernelGetDirectMemorySize();
        if (s == 0 && (size_t)e >= dm_sz && !g_dm_no_flex) {
            void *flex = alloc_flex_gpu(len, align);
            if (flex) {
                if (phys_out) *phys_out = -1L;
                return flex;
            }
        }
        size_t av = dm_avail(align);
        klog("[bb_probe] alloc_dm(0x%zx) failed 0x%08x\n", len, (unsigned)r);
        STAGE("alloc_dm FAILED at %s: len=0x%zx align=0x%zx type=%d range=0x%lx..0x%lx r=0x%08x largest free=0x%zx",
              stage == 1 ? "allocate" : "map", len, align, type, s, e, (unsigned)r, av);
        return NULL;
    }
    if (phys_out) *phys_out = phys;
    STAGE("alloc_dm ok: len=0x%zx align=0x%zx type=%d range=0x%lx..0x%lx phys=0x%lx va=%p", len, align, type, s, e, phys, addr);
    memset(addr, 0, len);
    return addr;
}

void *alloc_dm(size_t len, size_t align, int type);
void *alloc_dm(size_t len, size_t align, int type)
{
    return alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), len, align, type, NULL);
}

// CAMPROD R9b: alloc_gv_dm's DirectMemory branch alone (the same rule: a > 4 GB DirectMemory size and >= len + 256 MB
// free in 2 MB blocks; the top of DirectMemory first), with no FlexibleMemory fallback: both ranges start above 0, so
// alloc_dm_range never maps FlexibleMemory. NULL = refused. Session lifetime like the other gv buffers (no release).
// CAMPUB: compiled in every build; a public build hands it to gv only when the camera path is chosen (gv_campub_set /
// campub_io_tick), the dev build also at load for the dev camvec file (GV_SET_DM_ONLY, R11)
__attribute__((unused))
static void *alloc_gv_dm_only(size_t len, size_t align, int type)
{
    size_t dm_sz = sceKernelGetDirectMemorySize();
    if (!(dm_sz > 0x100000000ULL && dm_avail(0x200000) >= len + 0x10000000u)) return NULL;
    long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
    long hi_s = top_e > (long)(len + 0x2000000u) ? (top_e - (long)(len + 0x2000000u)) : 0L;
    void *p = (hi_s > 0) ? alloc_dm_range(hi_s, top_e, len, align, type, NULL) : NULL;
    if (!p) p = alloc_dm_range(0x200000L, top_e, len, align, type, NULL);
    return p;
}
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE   /* R11: dev builds only (CAMPROD's blocks at plugin load) */
#define GV_SET_DM_ONLY() gv_set_dm_only(alloc_gv_dm_only)
#else
#define GV_SET_DM_ONLY() ((void)0)
#endif

static void *alloc_gv_dm(size_t len, size_t align, int type)
{
    size_t dm_sz = sceKernelGetDirectMemorySize();
    if (dm_sz > 0x100000000ULL && dm_avail(0x200000) >= len + 0x10000000u) {
        long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
        long hi_s = top_e > (long)(len + 0x2000000u) ? (top_e - (long)(len + 0x2000000u)) : 0L;
        void *top_dm = (hi_s > 0) ? alloc_dm_range(hi_s, top_e, len, align, type, NULL) : NULL;
        if (top_dm) return top_dm;
        void *dm = alloc_dm(len, align, type);
        if (dm) return dm;
    }
    size_t flex_av = 0;
    if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av) == 0 && flex_av >= len + 0x1000000u) {
        void *flex = alloc_flex_gpu(len, align);
        if (flex) return flex;
    }
    return alloc_dm(len, align, type);
}

// Allocate an offscreen history buffer (g_pbuf) for 2-buffer titles when VideoOut present-copy buffers (m2)
// could not be allocated from DirectMemory (or to protect T#prev from being overwritten by Frame N+1).
// Priority:
//   1. If DirectMemory is not tight and has >= full_sz + 64 MB free, allocate full_sz from DirectMemory.
//   2. Otherwise, query FlexibleMemory: if >= 24 MB is free, allocate full_sz (8 MB at 1080p) via alloc_flex_gpu
//      (0 DirectMemory bytes).
//   3. If FlexibleMemory is tight (< 24 MB free), fall back to a 50%-footprint 16-bit surface (half_sz = 4.25 MB
//      at 1080p, g_pbuf_ycocg = 1) via alloc_flex_gpu (0 DirectMemory bytes).
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
static void *alloc_pbuf_history(size_t surf_sz) __attribute__((unused));
static void *alloc_pbuf_history(size_t surf_sz)
{
    if (cusa04529_audio_fix() ||
        ((VCFG_TITLE_IS(g_title_id, "CUSA44372") ||
          ((strcmp(g_title_id, "CUSA13323") == 0 || strcmp(g_title_id, "CUSA11456") == 0) &&
           surf_sz >= 0xE00000u) ||
          (VCFG_TITLE_IS(g_title_id, "CUSA11456") && surf_sz >= 0xE00000u)) &&   /* + the rest of its family */
         g_flips < INJECT_AFTER_FLIPS && g_vo_submit_flips < INJECT_AFTER_FLIPS))
        return NULL;
    if (g_pbuf && g_pbuf_sz > 0) return g_pbuf;
    if (!surf_sz) surf_sz = 0x800000u;
    size_t full_sz = (surf_sz + 0xFFFFu) & ~(size_t)0xFFFFu;
    if (g_s14_tail_extra) {   // shave14: its FlexibleMemory backs the longer arena tail (see S14_KEEP)
        if (!g_s14_pbuf_logged) {
            size_t fa = 0;
            ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa);
            g_s14_pbuf_logged = 1;
            STAGE("shave14: history buffer not allocated (0x%zx of FlexibleMemory stays with the game; the arena tail took "
                  "0x%zx more), flex_av=0x%zx", full_sz, g_s14_tail_extra, fa);
        }
        return NULL;
    }
    size_t half_sz = ((surf_sz >> 1) + 0x3FFFFu) & ~(size_t)0xFFFFu;
    if (half_sz < 0x440000u && full_sz >= 0x7E9000u) half_sz = 0x440000u;
    size_t flex_av = 0;
    int fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
    size_t min_flex_reserve = (full_sz >= 0x880000u || g_cfg.shave_mode == 2) ? 0x800000u : 0x3C0000u;
    if (fq == 0 && flex_av < half_sz + min_flex_reserve) {
        if (!g_pbuf_skip_logged) {
            g_pbuf_skip_logged = 1;
            STAGE("alloc_pbuf_history skipped: flex_av=0x%zx < half_sz(0x%zx)+reserve(0x%zx) -> preserving FlexibleMemory for game",
                  flex_av, half_sz, min_flex_reserve);
        }
        return NULL;
    }
    g_pbuf_skip_logged = 0;
    int prefer_half = (fq == 0 && flex_av > 0 && (flex_av < 0x1800000u || flex_av < full_sz + 0x1000000u));
    // CUSA02299 (2_10_10_10 display, 18 MB of FlexibleMemory at frame 120): the 16-bit history costs the generated
    // frame precision against the real frames around it, so keep the full 8-bit history whenever 8 MB of FlexibleMemory
    // still stays with the game after it. Below that it takes the 16-bit history (or none) like every other title.
    if (prefer_half && fq == 0 && vcfg_in_family(g_title_id, "CUSA02299") && flex_av >= full_sz + 0x800000u) {
        prefer_half = 0;
        STAGE("alloc_pbuf_history: CUSA02299 keeps the 8-bit history (full_sz=0x%zx, flex_av=0x%zx, 0x%zx stays with the game)",
              full_sz, flex_av, flex_av - full_sz);
    }
    if (!prefer_half) {
        void *fl = alloc_flex_gpu(full_sz, 0x10000u);
        if (fl) {
            g_pbuf = fl;
            g_pbuf_phys = -1L;
            g_pbuf_sz = full_sz;
            g_pbuf_ycocg = 0;
            g_pbuf_valid = 0;
            STAGE("alloc_pbuf_history: full FlexibleMemory buffer va=%p sz=0x%zx (flex_av=0x%zx, 0 DirectMemory bytes)",
                  fl, full_sz, flex_av);
            return fl;
        }
    }
    void *fl_half = alloc_flex_gpu(half_sz, 0x10000u);
    if (fl_half) {
        g_pbuf = fl_half;
        g_pbuf_phys = -1L;
        g_pbuf_sz = half_sz;
        g_pbuf_ycocg = 1;
        g_pbuf_valid = 0;
        STAGE("alloc_pbuf_history: 50%% compressed 5_6_5 16b FlexibleMemory buffer va=%p sz=0x%zx (flex_av=0x%zx, 0 DirectMemory bytes)",
              fl_half, half_sz, flex_av);
        return fl_half;
    }
    return NULL;
}

// A DirectMemory work block again: the FlexibleMemory path after the memory valve (safe_try_activate, vov_ready,
// try_recover_hibernated_work_at) is over.
static void *work_dm_got(void *w, size_t wsz)
{
    g_pre_work_sz = wsz;
    g_work = (uint8_t *)w;
    g_valve_work_yielded = g_valve_flex_work = 0;
    return w;
}

static void *alloc_work_early(size_t wsz, int type)
{
    size_t dm_sz = sceKernelGetDirectMemorySize();
    // 1. If g_pre_gpu sits in a partially used 2MB page whose remainder >= wsz (e.g. CUSA00918, CUSA11456), place work
    //    in the same 2MB page so it costs zero 2MB-aligned pages. Prefer the lower part [page_base, g_pre_gpu_phys)
    //    when g_pre_gpu sits at the top of the 2MB page so hibernating work merges directly with the free pool below.
    if (g_pre_gpu && g_pre_gpu_phys >= 0) {
        long page_base = g_pre_gpu_phys & ~0x1FFFFFL;
        if (g_pre_gpu_phys - page_base >= (long)wsz) {
            void *w = alloc_dm_range(page_base, g_pre_gpu_phys, wsz, 0x10000, type, &g_pre_work_phys);
            if (w) return work_dm_got(w, wsz);
        }
        long end_gpu = g_pre_gpu_phys + (long)g_gpu_sz;
        long next_2mb = (end_gpu + 0x1FFFFFL) & ~0x1FFFFFL;
        if (next_2mb - end_gpu >= (long)wsz) {
            void *w = alloc_dm_range(end_gpu, next_2mb, wsz, 0x10000, type, &g_pre_work_phys);
            if (w) return work_dm_got(w, wsz);
        }
    }
    // 2. Otherwise, if g_pre_mem was placed at the top of the pool (e.g. CUSA17419), place work right below g_pre_mem
    //    at the top so the game's contiguous arena from 0 upward is not fragmented at its start.
    if (g_pre_mem && g_pre_mem_phys >= 0x200000L) {
        void *w = alloc_dm_range(g_pre_mem_phys - 0x200000L, g_pre_mem_phys, wsz, 0x10000, type, &g_pre_work_phys);
        if (w) return work_dm_got(w, wsz);
    }
    // 3. Fallback: anywhere in the pool (or FlexibleMemory via alloc_flex_gpu if DirectMemory is exhausted).
    void *w = alloc_dm_range(0, (long)dm_sz, wsz, 0x10000, type, &g_pre_work_phys);
    if (w) return work_dm_got(w, wsz);
    if (g_valve_flex_work == 2) return NULL;   // that FlexibleMemory went to a game tail (hibernate_flex_work)
    w = alloc_flex_gpu(wsz, 0x10000);
    if (w) { g_pre_work_phys = -1L; g_pre_work_sz = wsz; g_work = (uint8_t *)w; }
    return w;
}

static int try_recover_hibernated_work_at(uint32_t cur_flips)
{
    if (!__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) return 0;
    uint32_t hib_flip = __atomic_load_n(&g_hibernated_at_flip, __ATOMIC_ACQUIRE);
    if (cur_flips < hib_flip + 180u) return 0;
#ifdef VCFG_NP_STATE_DEFINED
    if (g_mbuf_state == 1 && g_pre_mem == NULL && !g_np_mem) {   // poolbig: a scanout in the pool is not g_pre_mem
#else
    if (g_mbuf_state == 1 && g_pre_mem == NULL) {
#endif
        g_mbuf_state = -1;
    }
    if (g_mbuf_state < 0) return 0;
    if (g_pre_work) {
        g_work = (uint8_t *)g_pre_work;
        pyr_cache_invalidate();
        g_hib_cv_vain = 0;   // a new hibernation may wait for the canvas frame again
        __atomic_store_n(&g_mem_hibernating, 0, __ATOMIC_RELEASE);
        return 1;
    }
    size_t dm2m = dm_avail(0x200000u);
    uint32_t rel_now = __atomic_load_n(&g_dbg_releases, __ATOMIC_ACQUIRE);
    if (dm2m < 0x400000u && rel_now <= g_hibernated_releases_base && cur_flips < hib_flip + 360u) {
        return 0;
    }
    size_t wsz = g_hibernated_work_sz ? g_hibernated_work_sz : WORK_SZ_8;
    void *w = NULL;
#ifdef VCFG_NP_STATE_DEFINED
    if (g_canvas_mode && (g_cv_np & 1u)) {   // netpool: the scratch group is still in the pool, where it was
        wsz = cv_pool_need();
        w = (void *)(uintptr_t)g_cv_np_base[0];
        g_pre_work_phys = -1L;
        g_pre_work_sz = wsz;
        g_np_work = 1;
    } else
#endif
    if (g_canvas_mode) {   // the canvas pool: DirectMemory only (garlic), never FlexibleMemory
        g_dm_no_flex = 1;
        w = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), wsz, 0x10000u, 3, &g_pre_work_phys);
        g_dm_no_flex = 0;
        if (w) g_pre_work_sz = wsz;
    } else if (dm2m >= 0x400000u || dm_avail(0x10000u) >= wsz) {
        w = alloc_work_early(wsz, 3 /*WC_GARLIC*/);
        if (!w) w = alloc_work_early(wsz, 0 /*WB_ONION*/);
    } else if (g_valve_flex_work != 2) {   // 2: the game holds that FlexibleMemory now (shave_game_alloc tail)
        w = alloc_flex_gpu(wsz, 0x10000u);
        if (w) {
            g_pre_work_phys = -1L;
            g_pre_work_sz = wsz;
        }
    }
    if (!w) return 0;
    g_pre_work = w;
    g_work = (uint8_t *)w;
    g_work_garlic = (g_pre_work_phys >= 0);
    pyr_cache_invalidate();
    __atomic_store_n(&g_mem_hibernating, 0, __ATOMIC_RELEASE);
    STAGE("hibernation recovery at flip %u (hibernated at %u): re-allocated g_work=%p phys=0x%lx sz=0x%zx (dm_free_2m=0x%zx)",
          cur_flips, hib_flip, w, g_pre_work_phys, wsz, dm2m);
    return 1;
}

static int try_recover_hibernated_work(void)
{
    uint32_t total_flips = g_flips + g_vo_submit_flips;
    return try_recover_hibernated_work_at(total_flips);
}

static int on_sub_hibernation_gate(uint32_t cur_flips)
{
    if (!__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) return 0;
    if (try_recover_hibernated_work_at(cur_flips)) return 0;
    pyr_cache_invalidate();
    return 1;
}

// Fast-path FG submit entry helper used by the rendering hook and unit-test harness:
// returns 0 (pass-through native flip) while g_mem_hibernating is active, or 1 when FG is active.
static int on_sub(void)
{
    uint32_t cf = ++g_flips;
    if (on_sub_hibernation_gate(cf)) return 0;
    return (g_work != NULL) ? 1 : 0;
}

static void gpu_init(void)
{
    STAGE("gpu_init enter pre_gpu=%p pre_work=%p", g_pre_gpu, g_pre_work);
    g_gpu_state = -1;
    {
        char hpath[96] = LOG_DIR "/hud";
        if (g_title_id[0] && strcmp(g_title_id, "UNKNOWN") != 0)
            snprintf(hpath, sizeof(hpath), LOG_DIR "/hud_%s", g_title_id);
        int hfd = sceKernelOpen(hpath, 0 /*O_RDONLY*/, 0);
        lg("hud file: %s (%s)\n", hpath, hfd >= 0 ? "found" : "none");
        g_hud_file_packed = 0;
        if (hfd >= 0) {
            char hb[64] = {0};
            long hn = (long)sceKernelRead(hfd, hb, 63);
            sceKernelClose(hfd);
            unsigned a = 0, b = 0, c = 0, d = 0;
            int hcn = (hn > 0) ? sscanf(hb, "%u %u %u %u", &a, &b, &c, &d) : 0;
            if (hcn == 3 && a <= 2040 && b <= 2040 && c > 0 && c <= 2040) g_hud_file_packed = (a / 8) | ((b / 8) << 8) | ((c / 8) << 16);
            else if (hcn == 4 && c > a && d > b && c <= 2040 && d <= 2040)
                g_hud_file_packed = (a / 8) | ((b / 8) << 8) | (((c + 7) / 8) << 16) | (((d + 7) / 8) << 24);
            lg("hud rectangle: %u %u %u %u -> packed 0x%08x\n", a, b, c, d, g_hud_file_packed);
        }
        g_hud_packed = (g_cfg.hud_protect >= 1) ? g_hud_file_packed : 0u;
    }
    if (!g_pre_gpu) g_gpu_sz = gv_armed() ? GPU_SZ : GPU_SZ_BASE;
    void *addr = g_pre_gpu;
    if (!addr) {
        if (is_cusa06782()) {
            addr = alloc_flex_gpu(g_gpu_sz, g_gpu_sz);
            if (!addr && dm_avail(0x200000u) == 0 && dm_avail(g_gpu_sz) >= g_gpu_sz)
                addr = alloc_dm(g_gpu_sz, g_gpu_sz, 0 /*WB_ONION*/);
        } else {
            size_t dm_sz = sceKernelGetDirectMemorySize();
            long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
            long hi_s = (g_pre_mem && g_pre_mem_phys >= 0x200000L) ? (g_pre_mem_phys - 0x200000L) : (top_e > 0x2000000L ? top_e - 0x2000000L : 0L);
            long hi_e = (g_pre_mem && g_pre_mem_phys >= 0x200000L) ? g_pre_mem_phys : top_e;
            if (hi_e > hi_s) addr = alloc_dm_range(hi_s, hi_e, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
            if (!addr && cusa10249_audio_fix() && dm_avail(0x200000u) == 0 && dm_avail(g_gpu_sz) >= g_gpu_sz) {
                addr = alloc_dm_range(0, (long)dm_sz, g_gpu_sz, g_gpu_sz, 0 /*WB_ONION*/, &g_pre_gpu_phys);
                if (addr) g_pre_gpu = addr;
            }
            if (!addr && dm_avail(0x200000u) == 0 && dm_avail(g_gpu_sz) >= g_gpu_sz)
                addr = alloc_dm(g_gpu_sz, g_gpu_sz, 0 /*WB_ONION*/);
            if (!addr) addr = alloc_flex_gpu(g_gpu_sz, g_gpu_sz);
            if (!addr) addr = alloc_dm(g_gpu_sz, g_gpu_sz, 0 /*WB_ONION*/);
            if (addr && cusa10249_audio_fix() && !g_pre_gpu) g_pre_gpu = addr;
        }
    }
    if (!addr) { STAGE("gpu_init FAILED: no GPU memory (0x%zx) -> native", (size_t)g_gpu_sz); return; }
    memset(addr, 0, g_gpu_sz);
    memcpy(addr, cs_code, sizeof(cs_code));
    memcpy((uint8_t *)addr + 0x100, ghost_code, sizeof(ghost_code));
    memcpy((uint8_t *)addr + 0x400, rect_code, sizeof(rect_code));
    memcpy((uint8_t *)addr + FONT8_OFF, g_font8x8, sizeof(g_font8x8));
    memcpy((uint8_t *)addr + 0x5000, luma_code, sizeof(luma_code));
    memcpy((uint8_t *)addr + 0x5400, luma4_code, sizeof(luma4_code));
    memcpy((uint8_t *)addr + 0x5800, coarse1_code, sizeof(coarse1_code));
    memcpy((uint8_t *)addr + 0x7800, coarse2_code, sizeof(coarse2_code));
    memcpy((uint8_t *)addr + 0x5C00, flow1_code, sizeof(flow1_code));
    memcpy((uint8_t *)addr + 0x6000, flow2_code, sizeof(flow2_code));
    memcpy((uint8_t *)addr + 0x6800, warp_code, sizeof(warp_code));
    {
        const uint32_t *code[17] = { pyr8_code, me3_code, me2_code, me1_code, phase8_code, warp8_code, dump8_code, gm8_code,
                                     fgs8_code, mf8_code, gv8_code, gvc8_code, warp8g_code, gvz8_code, rcas8_code, osd8_code,
                                     pcopy8_code };
        const uint32_t nw[17] = { PYR8_NWORDS, ME3_NWORDS, ME2_NWORDS, ME1_NWORDS, PHASE8_NWORDS, WARP8_NWORDS, DUMP8_NWORDS,
                                  GM8_NWORDS, FGS8_NWORDS, MF8_NWORDS, GV8_NWORDS, GVC8_NWORDS, WARP8G_NWORDS, GVZ8_NWORDS,
                                  RCAS8_NWORDS, OSD8_NWORDS, PCOPY8_NWORDS };
        uint32_t off = 0x8000;
        g_sh8_ok = 1;
        for (int i = 0; i < 10; i++) {
            if (off + nw[i] * 4 > DCB8_OFF) { g_sh8_ok = 0; break; }
            memcpy((uint8_t *)addr + off, code[i], nw[i] * 4);
            g_sh8_off[i] = off;
            off = (off + nw[i] * 4 + 0xFFu) & ~0xFFu;
        }
        for (int i = 14; g_sh8_ok && i < 17; i++) {
            if (off + nw[i] * 4 > DCB8_OFF) { g_sh8_ok = 0; break; }
            memcpy((uint8_t *)addr + off, code[i], nw[i] * 4);
            g_sh8_off[i] = off;
            off = (off + nw[i] * 4 + 0xFFu) & ~0xFFu;
        }
        lg("gpu_init: mode 8 + rcas8/osd8 shaders %s, end 0x%x\n", g_sh8_ok ? "ok" : "DO NOT FIT", off);
#if VCFG_BENCH
        if (g_bench_enabled && g_sh8_ok) {
            if (off + sizeof(pack16_code) > DCB8_OFF) g_sh8_ok = 0;
            else { memcpy((uint8_t *)addr + off, pack16_code, sizeof(pack16_code)); g_bench_pack_off = off; }
        }
#endif
        if (g_sh8_ok && gv_armed() && g_gpu_sz == GPU_SZ) {
            int vok = 1;
            for (int i = 10; i < 14; i++) {
                if (off + nw[i] * 4 > DCB8_OFF) { vok = 0; break; }
                memcpy((uint8_t *)addr + off, code[i], nw[i] * 4);
                g_sh8_off[i] = off;
                off = (off + nw[i] * 4 + 0xFFu) & ~0xFFu;
            }
            lg("gpu_init: velocity shaders %s, end 0x%x (limit 0x%x)\n", vok ? "ok" : "DO NOT FIT: velocity off", off, DCB8_OFF);
            if (vok) {
                gv_rsrc_gv8[0] = GV8_RSRC1; gv_rsrc_gv8[1] = GV8_RSRC2;
                gv_rsrc_gvc8[0] = GVC8_RSRC1; gv_rsrc_gvc8[1] = GVC8_RSRC2;
                gv_rsrc_warp8g[0] = WARP8G_RSRC1; gv_rsrc_warp8g[1] = WARP8G_RSRC2;
                gv_set_shaders((uint8_t *)addr, g_sh8_off[10], g_sh8_off[11], g_sh8_off[12], g_sh8_off[13]);
                gv_pairs_set_pcopy(g_sh8_off[16], PCOPY8_RSRC1, PCOPY8_RSRC2);   // motion pairs, pairs_full
                if (gv_cam_mv_on()) {   // camnet: xcam8 after the velocity shaders, only with /data/bb_probe/cam_mv
                    if (off + XCAM8_NWORDS * 4 <= DCB8_OFF) {
                        memcpy((uint8_t *)addr + off, xcam8_code, XCAM8_NWORDS * 4);
                        g_xcam_off = off;
                        off = (off + XCAM8_NWORDS * 4 + 0xFFu) & ~0xFFu;
                    }
                    lg("gpu_init: cam_mv shader %s, end 0x%x (limit 0x%x)\n", g_xcam_off ? "ok" : "DOES NOT FIT: cam_mv off",
                       off, DCB8_OFF);
                }
            }
        }
    }
    if (g_pre_work) {
        g_work = (uint8_t *)g_pre_work;
    } else if (!g_canvas_mode) {
        size_t wsz = (g_inject_on == 8) ? WORK_SZ_8 : WORK_SZ;
        g_pre_work = alloc_work_early(wsz, 3);
        g_work_garlic = (g_pre_work != NULL && g_pre_work_phys >= 0);
        if (!g_pre_work) g_pre_work = alloc_work_early(wsz, 0);
        g_work = (uint8_t *)g_pre_work;
    }
    if (!g_work) lg("gpu_init: work memory unavailable, mode 6 disabled\n");
    g_mon = (volatile uint32_t *)((uint8_t *)addr + MON_OFF);
    g_gpu = (uint8_t *)addr;
    __atomic_store_n(&g_done, (volatile uint32_t *)((uint8_t *)addr + SLOT0 + 0x900), __ATOMIC_RELEASE);
    g_gpu_state = 1;
    pyr_cache_invalidate();
    STAGE("gpu_init ok at %p work %p", addr, (void *)g_work);
    lg("gpu_init: ok at %p (%s), work %p\n", addr, g_pre_gpu ? "early" : "late", (void *)g_work);
}

#define PKT3(op, nbody, st) (0xC0000000u | (((uint32_t)(nbody) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(st) << 1))

static uint32_t build_dcb(uint32_t *p0, uint64_t out_addr, uint32_t groups, uint32_t nrec, uint32_t slot, uint32_t seq, const uint32_t *nop64)
{
    uint32_t *p = p0;
    uint64_t pgm = (uint64_t)(uintptr_t)g_gpu;
    uint64_t lbl = (uint64_t)(uintptr_t)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900);
    uint32_t *vs = (uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x800);
    vs[0] = (uint32_t)out_addr;
    vs[1] = (uint32_t)(out_addr >> 32) & 0xFFFFu;
    vs[2] = nrec;
    vs[3] = 0x00027FAC;
    *(volatile uint64_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900) = 0;

    *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pgm >> 8); *p++ = (uint32_t)(pgm >> 40);
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = 0x002C0080; *p++ = 0x00000088;
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x76, 5, 1); *p++ = 0x240; *p++ = vs[0]; *p++ = vs[1]; *p++ = vs[2]; *p++ = vs[3];
    *p++ = PKT3(0x15, 4, 1); *p++ = groups; *p++ = 1; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    return (uint32_t)(p - p0);
}

static uint32_t build_dcb_ghost(uint32_t *p0, uint64_t prev, uint64_t cur, uint64_t out, uint32_t groups, uint32_t nbytes, uint32_t slot, uint32_t seq, const uint32_t *nop64)
{
    uint32_t *p = p0;
    uint64_t pgm = (uint64_t)(uintptr_t)g_gpu + 0x100;
    uint64_t lbl = (uint64_t)(uintptr_t)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900);
    uint32_t vs[12];
    uint64_t base[3] = { prev, cur, out };
    for (int i = 0; i < 3; i++) {
        vs[i * 4 + 0] = (uint32_t)base[i];
        vs[i * 4 + 1] = (uint32_t)(base[i] >> 32) & 0xFFFFu;
        vs[i * 4 + 2] = nbytes;
        vs[i * 4 + 3] = 0x00027FAC;
    }
    *(volatile uint64_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900) = 0;
    {
        uint64_t lbl2 = lbl + 8;
        *(volatile uint64_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x908) = 0;
        *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
        *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl2; *p++ = 0x40000000u | ((uint32_t)(lbl2 >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
        *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl2; *p++ = (uint32_t)(lbl2 >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003FC0; *p++ = (nbytes >> 8); *p++ = 0; *p++ = (uint32_t)(cur >> 8); *p++ = (uint32_t)(cur >> 40); *p++ = 0x0A;
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    }
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pgm >> 8); *p++ = (uint32_t)(pgm >> 40);
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = GHOST_RSRC1; *p++ = GHOST_RSRC2;
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x76, 13, 1); *p++ = 0x240; for (int i = 0; i < 12; i++) *p++ = vs[i];
    *p++ = PKT3(0x15, 4, 1); *p++ = groups; *p++ = 1; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    return (uint32_t)(p - p0);
}

static uint32_t build_dcb_rect(uint32_t *p0, uint64_t surf, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tile_idx,
                               uint32_t gx, uint32_t gy, uint32_t nbytes, uint32_t slot, uint32_t seq, const uint32_t *nop64)
{
    uint32_t *p = p0;
    uint64_t pgm = (uint64_t)(uintptr_t)g_gpu + 0x400;
    uint64_t lbl = (uint64_t)(uintptr_t)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900);
    uint64_t lbl2 = lbl + 8;
    uint32_t t[8];
    make_t_ex(t, surf, w, h, pitch, tile_idx, g_is_neo > 0 ? 1 : 0);
    *(volatile uint64_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900) = 0;
    *(volatile uint64_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x908) = 0;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl2; *p++ = 0x40000000u | ((uint32_t)(lbl2 >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl2; *p++ = (uint32_t)(lbl2 >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003FC0; *p++ = (nbytes >> 8); *p++ = 0; *p++ = (uint32_t)(surf >> 8); *p++ = (uint32_t)(surf >> 40); *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pgm >> 8); *p++ = (uint32_t)(pgm >> 40);
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = RECT_RSRC1; *p++ = RECT_RSRC2;
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x76, 9, 1); *p++ = 0x240; for (int i = 0; i < 8; i++) *p++ = t[i];
    *p++ = PKT3(0x15, 4, 1); *p++ = gx; *p++ = gy; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    return (uint32_t)(p - p0);
}

static int g_fence_logged = 0;
static uint32_t build_dcb_flow(uint32_t *p0, uint64_t P, uint64_t C, uint64_t M, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tidx,
                               uint32_t nbytes, uint32_t slot, uint32_t seq, const uint32_t *nop64,
                               int32_t vo_handle, uint32_t mid_idx, int fence)
{
    uint32_t *p = p0;
    uint32_t r = seq & 1;
    uint64_t lumaCur = (uint64_t)(uintptr_t)(g_work + (r ? 0xE1000 : 0));
    uint64_t lumaPrev = (uint64_t)(uintptr_t)(g_work + (r ? 0 : 0xE1000));
    uint64_t candS = (uint64_t)(uintptr_t)(g_work + 0x1C2000);
    uint64_t candK = (uint64_t)(uintptr_t)(g_work + 0x1DE200);
    uint64_t mv = (uint64_t)(uintptr_t)(g_work + 0x1FA400);
    uint64_t l4Cur = (uint64_t)(uintptr_t)(g_work + (r ? 0x20E100 : 0x200000));
    uint64_t l4Prev = (uint64_t)(uintptr_t)(g_work + (r ? 0x200000 : 0x20E100));
    uint64_t coarse = (uint64_t)(uintptr_t)(g_work + 0x21C200);
    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint32_t *tb = (uint32_t *)(slotb + 0xB00);
    uint64_t tbl = (uint64_t)(uintptr_t)tb;
    uint64_t lbl = (uint64_t)(uintptr_t)(slotb + 0x900), lbl2 = lbl + 8;
    uint64_t gb = (uint64_t)(uintptr_t)g_gpu;
    make_t(tb + 0, P, w, h, pitch, tidx);
    make_t(tb + 8, C, w, h, pitch, tidx);
    make_t(tb + 16, M, w, h, pitch, tidx);
    make_v(tb + 24, lumaCur, 640 * 360 * 4);
    make_v(tb + 28, lumaPrev, 640 * 360 * 4);
    make_v(tb + 32, mv, 3600 * 4);
    make_v(tb + 36, candS, 3600 * 8 * 4);
    make_v(tb + 40, candK, 3600 * 8 * 4);
    make_v(tb + 44, coarse, 240 * 4);
    make_v(tb + 52, l4Cur, 160 * 90 * 4);
    make_v(tb + 56, l4Prev, 160 * 90 * 4);
    { uint32_t sx_ = w / 640; tb[48] = sx_; tb[49] = w; tb[50] = h; tb[51] = sx_ * 8; }
    *(volatile uint64_t *)(slotb + 0x900) = 0;
    *(volatile uint64_t *)(slotb + 0x908) = 0;
    for (int i = 0; i < 5; i++) *(volatile uint64_t *)(slotb + 0x910 + i * 8) = 0;
    for (int i = 0; i < 11; i++) *(volatile uint64_t *)(slotb + 0x980 + i * 8) = 0;
#define TS_EOP(i) do { uint64_t a_ = (uint64_t)(uintptr_t)(slotb + 0x910 + (i) * 8); \
        *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)a_; *p++ = 0x60000000u | ((uint32_t)(a_ >> 32) & 0xFFFFu); *p++ = 0; *p++ = 0; } while (0)
#define TS2(j) do { uint64_t a2_ = (uint64_t)(uintptr_t)(slotb + 0x980 + (j) * 8); \
        *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)a2_; *p++ = 0x60000000u | ((uint32_t)(a2_ >> 32) & 0xFFFFu); *p++ = 0; *p++ = 0; } while (0)
#define PASS_BARRIER() do { *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407; \
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x80400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A; } while (0)
#define SET_PASS(off, r1, r2) do { uint64_t pg_ = gb + (off); \
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pg_ >> 8); *p++ = (uint32_t)(pg_ >> 40); \
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = (r1); *p++ = (r2); } while (0)
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl2; *p++ = 0x40000000u | ((uint32_t)(lbl2 >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl2; *p++ = (uint32_t)(lbl2 >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003FC0; *p++ = (nbytes >> 8); *p++ = 0; *p++ = (uint32_t)(C >> 8); *p++ = (uint32_t)(C >> 40); *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    TS_EOP(0);
    SET_PASS(0x5000, LUMA_RSRC1, LUMA_RSRC2);
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
    *p++ = PKT3(0x15, 4, 1); *p++ = 80; *p++ = 45; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    SET_PASS(0x5400, LUMA4_RSRC1, LUMA4_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = 20; *p++ = 12; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    SET_PASS(0x5800, COARSE1_RSRC1, COARSE1_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = 30; *p++ = 1; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    SET_PASS(0x7800, COARSE2_RSRC1, COARSE2_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = 4; *p++ = 1; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    TS_EOP(1);
    SET_PASS(0x5C00, FLOW1_RSRC1, FLOW1_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = 450; *p++ = 1; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    TS_EOP(2);
    SET_PASS(0x6000, FLOW2_RSRC1, FLOW2_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = 57; *p++ = 1; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    TS_EOP(3);
    if (fence) {
        int32_t fr = insert_wait_flip_done(p, 7, vo_handle, mid_idx);
        if (fr != 0) { p[0] = PKT3(0x10, 6, 0); for (int i = 1; i < 7; i++) p[i] = 0; }
        if (!g_fence_logged) {
            g_fence_logged = 1;
            lg("fence: sceGnmInsertWaitFlipDone(handle, buf %u) = 0x%08x, packet %08x %08x %08x %08x %08x %08x %08x\n",
               mid_idx, (unsigned)fr, p[0], p[1], p[2], p[3], p[4], p[5], p[6]);
        }
        p += 7;
    }
    SET_PASS(0x6800, WARP_RSRC1, WARP_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = (w + 7) / 8; *p++ = (h + 7) / 8; *p++ = 1; *p++ = 1;
    TS_EOP(4);
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    return (uint32_t)(p - p0);
}

// VCFG overlay (overlay/vov.c): menu panel and corner FPS counter in the launcher design.
// osd8 composites the bitmap; fill_table8_ext points V#palette / V#pixels at g_vov_pal / g_vov_pix.
static volatile int g_vov_state;   // 0 not tried, 2 allocating, 1 ready, -1 no memory
static volatile int g_vov_req;     // canvas mode: submit/pad thread asks io_thread to run vov_ready() off the submit path
static const uint8_t *g_vov_pal, *g_vov_pix;
static char g_vov_title[48];

static int vov_ready(void)
{
    int st = __atomic_load_n(&g_vov_state, __ATOMIC_ACQUIRE);
    if (st == 1) return 1;
    if (st < 0 || st == 2) return 0;
    int exp = 0;
    if (!__atomic_compare_exchange_n(&g_vov_state, &exp, 2, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return exp == 1;
    const size_t min_full_vsz = (VOV_BUF_SZ + 0xFFFFu) & ~(size_t)0xFFFFu; // 0x60000 (384 KB): full 720 px height (fits all 11 rows)
    const size_t dbl_full_vsz = (2u * VOV_BUF_SZ + 0xFFFFu) & ~(size_t)0xFFFFu;
    size_t vsz = ((g_mem_tight ? dbl_full_vsz : VOV_MEM_SZ) + 0xFFFFu) & ~(size_t)0xFFFFu;
    // The work block took FlexibleMemory without headroom after the memory valve (g_valve_flex_work): what is left
    // is the game's. The overlay then comes from DirectMemory or not at all.
    int no_flex = g_valve_flex_work != 0;
    void *mem = no_flex ? NULL : alloc_flex_gpu(vsz, 0x10000);
    if (!mem && !no_flex && !g_mem_tight) { vsz = dbl_full_vsz; mem = alloc_flex_gpu(vsz, 0x10000); }
    if (!mem && !no_flex) { vsz = min_full_vsz; mem = alloc_flex_gpu(vsz, 0x10000); }
    // Canvas mode keeps DirectMemory under the hard CV_LIMIT budget: never take DirectMemory for the overlay there.
    int dm_try = !is_cusa06782() && !g_canvas_mode;
    size_t dm_cap = (size_t)-1;
    if (dm_try && no_flex) {
        // Retried while the flag is set (the menu waits), and every failed alloc_dm writes klog + STAGE: one round per
        // 60 flips at most, and only the sizes the largest free DirectMemory block holds (third Fable review).
        static int s_nf_tried;
        static uint32_t s_nf_at;
        uint32_t now = __atomic_load_n(&g_flips, __ATOMIC_ACQUIRE);
        if (s_nf_tried && now - s_nf_at < 60u) {
            dm_try = 0;
        } else {
            s_nf_tried = 1;
            s_nf_at = now;
            dm_cap = dm_avail(0x10000);
        }
    }
    if (dm_try) {
        int prev_no_flex = g_dm_no_flex;
        if (no_flex) g_dm_no_flex = 1;   // alloc_dm_range falls back to FlexibleMemory otherwise
        const size_t big_vsz = (VOV_MEM_SZ + 0xFFFFu) & ~(size_t)0xFFFFu;
        const size_t quad_vsz = (4u * VOV_BUF_SZ + 0xFFFFu) & ~(size_t)0xFFFFu;
        if (!mem && !g_mem_tight && big_vsz <= dm_cap) { vsz = big_vsz; mem = alloc_dm(vsz, 0x10000, 0 /*WB_ONION*/); }
        if (!mem && !g_mem_tight && quad_vsz <= dm_cap) { vsz = quad_vsz; mem = alloc_dm(vsz, 0x10000, 0); }
        if (!mem && !g_mem_tight && dbl_full_vsz <= dm_cap) { vsz = dbl_full_vsz; mem = alloc_dm(vsz, 0x10000, 0); }
        if (!mem && (!g_mem_tight || dm_avail(0x10000) >= 0x100000u) && min_full_vsz <= dm_cap) {
            vsz = min_full_vsz;
            mem = alloc_dm(vsz, 0x10000, 0);
        }
        g_dm_no_flex = prev_no_flex;
    }
    if (!mem && !no_flex) { vsz = 0x30000u; mem = alloc_flex_gpu(vsz, 0x10000); }
    if (!mem && no_flex) {   // not for good: the flag clears when the work block goes (release_early_work, work_dm_got)
        static int s_noflex_logged;
        if (!s_noflex_logged) {
            s_noflex_logged = 1;
            lg("overlay: no DirectMemory, FlexibleMemory kept for the game: menu waits\n");
        }
        __atomic_store_n(&g_vov_state, 0, __ATOMIC_RELEASE);
        return 0;
    }
    if (!mem) {
        __atomic_store_n(&g_vov_state, -1, __ATOMIC_RELEASE);
        lg("overlay: no memory, menu disabled\n");
        return 0;
    }
    vov_init_size((uint8_t *)mem, vsz);
    vov_read_title(g_vov_title, sizeof(g_vov_title));
    if (!g_vov_title[0]) vov_cpy(g_vov_title, g_title_id, sizeof(g_vov_title));
    lg("overlay: ready at %p, %u KB (%u bitmaps), title %s\n", mem, (unsigned)(vsz >> 10), (unsigned)(vsz >= 2u * VOV_BUF_SZ ? (vsz / VOV_BUF_SZ < VOV_NBUF ? vsz / VOV_BUF_SZ : VOV_NBUF) : 1u), g_title_id);   // the id, never the game's name
    __atomic_store_n(&g_vov_state, 1, __ATOMIC_RELEASE);
    return 1;
}

static int cv_osd_want(void)
{
    if (g_menu_open || g_cfg.overlay > 0) return 1;
    if (g_cfg.dbg_mark_gen && !g_fg_off) return 1;
    uint64_t until = g_osd_toast_until;
    return until && sceKernelGetProcessTime() < until;
}

static int cv_osd_pipeline_ok(void)
{
    return g_inject_on == 8 && g_gpu_state == 1 && g_sh8_ok && g_sh8_off[15] != 0 &&
           g_fmt_supported && g_bw >= 640u && g_bh >= 360u && g_bw <= 3840u && g_bh <= 2160u &&
           !g_bench_enabled && !g_bench_offscreen;   // NOLINT(misc-redundant-expression): both are 0 macros outside bench builds
}

static int cv_menu_can_open(int *waiting_out)
{
    if (waiting_out) *waiting_out = 0;
    if (!cv_osd_pipeline_ok()) return 0;
    int vs = __atomic_load_n(&g_vov_state, __ATOMIC_ACQUIRE);
    if (vs == 1) return 1;
    if (vs < 0) return 0;
    if (vs == 2) { if (waiting_out) *waiting_out = 1; return 0; }
    return vov_ready();
}

static const char *overlay_label(int ov)
{
    static const char *names[9] = { "OFF", "SMALL TL", "DETAIL TL", "SMALL TR", "DETAIL TR", "SMALL BR", "DETAIL BR", "SMALL BL", "DETAIL BL" };
    return ov < 0 || ov > 8 ? "OFF" : names[ov];
}

static void vov_row(VovMenu *m, const char *label, int kind, int on, int pct, const char *value)
{
    VovRow *r = &m->rows[m->nrows++];
    vov_cpy(r->label, label, sizeof(r->label)); vov_cpy(r->value, value, sizeof(r->value));
    r->kind = kind; r->on = on; r->pct = pct;
}

// out_flags: 3u = write both mid & cur (when FG is active), 2u = write cur only (native/post-only mode).
static void osd_build_slot(uint8_t *osd_mem, uint32_t *xy_out, uint32_t *wh_out, uint32_t out_flags)
{
    (void)osd_mem;
    *xy_out = 0; *wh_out = 0;
    if (g_cfg.dbg_mark_gen && !g_menu_open && !g_fg_off && (out_flags & 1u)) {
        uint32_t sw = g_bw >= 640 ? g_bw : 1920u, sh = g_bh >= 360 ? g_bh : 1080u;
        uint32_t x0 = (sw > 48u ? (sw - 48u) : 0u) & ~15u;
        uint32_t y0 = (sh > 48u ? (sh - 48u) : 0u) & ~15u;
        *xy_out = (x0 & 0xFFFFu) | ((y0 & 0xFFFFu) << 16);
        *wh_out = vov_wh(32u, 32u, 255u, 1u) | (OSD_FLAG_DBG_MARK << 24);
        return;
    }
    uint64_t now = sceKernelGetProcessTime();
    int ov = g_cfg.overlay, toast = !g_menu_open && now < g_osd_toast_until;
    if (!g_menu_open && !toast && ov <= 0) return;
    if (g_canvas_mode) {
        // Canvas mode: never allocate overlay memory on the game's submit thread; io_thread handles g_vov_req.
        int vs = __atomic_load_n(&g_vov_state, __ATOMIC_ACQUIRE);
        if (vs != 1) {
            if (vs == 0) __atomic_store_n(&g_vov_req, 1, __ATOMIC_RELEASE);
            return;
        }
    } else if (!vov_ready()) {
        return;
    }
    int op = g_menu_open ? g_menu_edit.menu_opacity : g_cfg.menu_opacity;
    if (op < 20) op = 20;
    if (op > 100) op = 100;
    uint32_t alpha = (uint32_t)(op * 255 / 100);
    uint32_t rfps = __atomic_load_n(&g_osd_real_fps_x10, __ATOMIC_ACQUIRE);
    uint32_t ofps = __atomic_load_n(&g_osd_out_fps_x10, __ATOMIC_ACQUIRE);
    unsigned w = 0, h = 0;

    if (!g_menu_open && !toast) {   // corner counter
        if (!g_cfg.framegen || g_inert_reason[0]) ofps = rfps;
        VovCounter k = { ofps, (__atomic_load_n(&g_last_gpu_ms_x100, __ATOMIC_ACQUIRE) + 5u) / 10u, (ov & 1) == 0 };
        if (!vov_counter(&k, &g_vov_pal, &g_vov_pix, &w, &h)) return;
        int corner = (ov - 1) / 2;   // 0=TL, 1=TR, 2=BR, 3=BL
        uint32_t sw = g_bw >= 640 ? g_bw : 1920u, sh = g_bh >= 360 ? g_bh : 1080u;
        uint32_t x0 = (corner == 1 || corner == 2) ? (sw > w + 32u ? sw - w - 32u : 0u) : 32u;
        uint32_t y0 = (corner == 2 || corner == 3) ? (sh > h + 32u ? sh - h - 32u : 0u) : 32u;
        *xy_out = (x0 & 0xFFFFu) | ((y0 & 0xFFFFu) << 16);
        *wh_out = vov_wh(w, h, alpha, out_flags);
        return;
    }

    static VovMenu m;
    memset(&m, 0, sizeof(m));
    vov_cpy(m.title, g_vov_title, sizeof(m.title));
    fg_config_t c = toast ? g_cfg : g_menu_edit;
    m.game_fps_x10 = rfps;
    m.out_fps_x10 = (!c.framegen || g_inert_reason[0]) ? rfps : ofps;
    if (toast) {
        vov_cpy(m.status, g_osd_toast, sizeof(m.status));
    } else {
        m.sel = g_menu_sel;   // index among the visible rows (opt_menu_rows)
        if (g_inert_reason[0]) vov_cpy(m.status, g_inert_reason, sizeof(m.status));
        // A row whose setting cannot act under the other settings is hidden (opt_row_visible); a shown row that can be
        // inert gets its live state (ACTIVE / READY / INERT / LIMITED) and, when selected, its reason in the header line.
        OptState os; opt_state_now(&c, &os);
        int vis[OPT_ROW_N], nvis = opt_menu_rows_cv(c.framegen, c.preset, c.fps_lock, g_canvas_mode, vis);
        if (m.sel >= nvis) m.sel = nvis ? nvis - 1 : 0;
#define VIS(r) (opt_menu_index_of(vis, nvis, (r)) >= 0)
        vov_row(&m, "Frame generation", VOV_TOGGLE, c.framegen, 0, "");
        if (VIS(OPT_ROW_MODE)) vov_row(&m, "Mode", VOV_TEXT, 0, 0, c.preset == 1 ? "Fast" : (c.preset == 2 ? "Sharp" : "Quality"));
        if (VIS(OPT_ROW_SHARP)) vov_row(&m, "Sharpness", VOV_SEGMENTS, 0, c.sharpness, "");
        if (VIS(OPT_ROW_AA)) vov_row(&m, "Anti-aliasing", VOV_TEXT, 0, 0, c.upscale <= 0 ? "Off" : (c.upscale == 1 ? "Light" : "Strong"));
        vov_row(&m, "FPS counter", VOV_TEXT, 0, 0, overlay_label(c.overlay));
        if (VIS(OPT_ROW_GV)) vov_row(&m, "Game vectors", VOV_TOGGLE, c.game_vectors, 0, "");
        if (VIS(OPT_ROW_HUD)) vov_row(&m, "HUD protection", VOV_TEXT, 0, 0, c.hud_protect <= 0 ? "Off" : (c.hud_protect == 1 ? "Conservative" : "Aggressive"));
        char lock[16]; if (c.fps_lock <= 0) vov_cpy(lock, "Auto", sizeof(lock)); else snprintf(lock, sizeof(lock), "%d", c.fps_lock);
        vov_row(&m, "FPS lock", VOV_TEXT, 0, 0, lock);
        if (VIS(OPT_ROW_FORCE)) vov_row(&m, "Force FG", VOV_TOGGLE, c.force_fg, 0, "");
        if (VIS(OPT_ROW_B30)) vov_row(&m, "Below 30 FPS", VOV_TOGGLE, c.below30, 0, "");
        if (VIS(OPT_ROW_SHQ)) vov_row(&m, "Low latency", VOV_TOGGLE, c.shallow_queue, 0, "");
        vov_row(&m, "Opacity", VOV_SEGMENTS, 0, c.menu_opacity, "");
#undef VIS
        for (int i = 0; i < m.nrows && i < nvis; i++) {
            OptStat t = opt_row_stat(&os, vis[i]);
            m.rows[i].tag = t.st;   // OPT_ACTIVE / READY / INERT / LIMITED == VOV_TAG_ACTIVE / READY / INERT / LIMITED
            char d[48];
            if (i == m.sel && opt_row_detail(d, sizeof(d), vis[i], t)) vov_cpy(m.status, d, sizeof(m.status));
        }
        vov_cpy(m.hints, "\xe2\x86\x95 \xe2\x86\x90 \xe2\x86\x92  \xc3\x97 APPLY  \xe2\x96\xa1 RESET  \xe2\x96\xb3 SAVE  \xe2\x97\x8b", sizeof(m.hints));
    }
    if (!vov_menu(&m, &g_vov_pal, &g_vov_pix, &w, &h)) return;
    *xy_out = 64u | (64u << 16);
    *wh_out = vov_wh(w, h, alpha, out_flags);
}

static void calc_rcas_params(uint32_t target_mask, uint32_t *con_bits_out, uint32_t *flags_out)
{
    uint32_t rcas_con_bits = 0, rcas_flags = 0;
    int sharp_pct = g_cfg.sharpness;
    int enh_mode = g_cfg.upscale;
    if (enh_mode < 0) enh_mode = 0;
    if (enh_mode > 2) enh_mode = 2;
    if (g_cfg.preset == 2) sharp_pct = (sharp_pct > 0) ? (sharp_pct + 35) : 50;
    if ((sharp_pct > 0 || enh_mode > 0) && g_sh8_off[14]) {
        if (sharp_pct > 100) sharp_pct = 100;
        if (sharp_pct > 0) {
            float stops = (float)(100 - sharp_pct) * 0.02f;
            float con = 0.25f / (1.0f + stops * (0.693147f + stops * 0.240226f));
            if (sharp_pct < 25) con *= (float)sharp_pct * 0.04f;
            memcpy(&rcas_con_bits, &con, 4);
        }
        rcas_flags = (target_mask & 3u) | ((uint32_t)enh_mode << 2) | (g_cfg.preset == 2 ? 128u : 0u);
    }
    *con_bits_out = rcas_con_bits;
    *flags_out = rcas_flags;
}

// Option post_mid = 3 (first measured on CUSA18723): with Enhance AA on and Sharpness 0, the real frame gets the same
// AA as the generated one (rcas8 flags 3 in one dispatch, plus the static handling of bit 5 below), so edges are
// smoothed the same way in both frames. Not the default: the real frame is the next pair's P, so a moving edge is
// smoothed in P and again in the generated frame (corpus, Sharpness 0: moving-edge PSNR -0.32 dB training, -0.74 dB
// validation against v2.35). Sharpness > 0 keeps the generated-frame-only post-process (sharpening the real frame in
// place was measured worse, see post_mid_only). P must be the game's own 8-bit buffer (the 3-buffer ring without the
// history copy, or a full-size copy): with the 16-bpp history copy the write-back test of bit 5 cannot match, so it
// stays mid-only. Game vectors (warp8g) keep the game's alpha, so the static bits 4 and 5 below are never set and the
// real frame would get the AA on its static pixels too (offline: HUD -1.9 dB, still areas -3.2 dB): mid-only there.
static int real_aa_on(void)
{
    return g_cfg.post_mid == 3 && g_cfg.upscale > 0 && g_cfg.sharpness == 0 && !g_t_prev_half16 && !gv_warp_active();
}

// rcas8 flag bit 4: warp8 writes the mid's alpha as a static-pixel flag (1.0 where P == C in RGB, 254/255 elsewhere)
// and rcas8 leaves those pixels raw on the mid pass (no AA and, with Sharpness > 0, no sharpening either; no store,
// and a wave whose 64 pixels are all static skips the pass after its tile load): the real frames show those pixels
// raw, so a post-process only in the generated frame alternates at 30 Hz (HUD, still scenery). warp8g keeps the game's alpha, so the bit is set only for warp8, and
// only when the real frame is not post-processed in the same dispatch (bit 1, post_mid = 2): then both frames get the
// AA and a static pixel must get it in the mid too.
//
// Bit 5 (with bits 0, 1 and 4, real_aa_on() only): the real frame gets the AA too, in place, and it is the next
// pair's P. AA on the static pixels of P made warp8 stop seeing them as static (offline: HUD -1.9 dB, still areas
// -3.2 dB, HUD flicker +18 % against the mid-only AA), so the cur pass skips the AA where the mid pass found the static
// flag, and writes the pixel back raw where its AA result equals P's stored code (static, but P holds last frame's AA
// of it; without that, every edge that once moved stays AA'd in P and never compares static again).
static uint32_t rcas_static_flag(uint32_t rcas_flags)
{
    if (gv_warp_active()) return rcas_flags;
    if ((rcas_flags & 3u) == 1u) return rcas_flags | 16u;
    if ((rcas_flags & 3u) == 3u && real_aa_on()) return rcas_flags | 48u;
    return rcas_flags;
}

// bit 6: rcas8 adds back the part of the centre texel its 8-bit LDS tile drops (texel - unpack(pack(texel))), so a
// 2_10_10_10 surface keeps all 10 bits where the pass leaves the pixel unchanged. Without it every lane of a non
// 8_8_8_8 surface is stored as the 8-bit LDS value: the 2 low bits of the mid and of the real frame are lost, and a
// 1-code mid/real difference becomes a 4-code step. On 8_8_8_8 the residual is 0 (the round trip is exact).
static uint32_t rcas_precise_flag(uint32_t rcas_flags)
{
    if (rcas_flags && g_t_dfmt != 10u && ((rcas_flags & 2u) != 0u || vcfg_in_family(g_title_id, "CUSA02299"))) return rcas_flags | 64u;
    return rcas_flags;
}

// 1.4: Native post-processing pass on T#cur only (when FrameGen is OFF or inert due to resolution / 60fps / no mbuf).
// Keeps L3+R3 menu, corner FPS overlay, and Enhance AA + RCAS working in ANY game without locking to 30 fps!
static uint32_t build_dcb_post8(uint32_t *p0, uint64_t C, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tidx,
                                uint32_t nbytes, uint32_t slot, uint32_t seq, const uint32_t *nop64)
{
    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint32_t *tb = (uint32_t *)(slotb + 0xB00);
    uint64_t tbl = (uint64_t)(uintptr_t)tb;
    uint64_t lbl = (uint64_t)(uintptr_t)(slotb + 0x900), lbl2 = lbl + 8;
    uint64_t gb = (uint64_t)(uintptr_t)g_gpu;
    uint32_t rcas_con_bits = 0, rcas_flags = 0, osd_xy = 0, osd_wh = 0;
    pyr_cache_invalidate();

    calc_rcas_params(2u /*cur only*/, &rcas_con_bits, &rcas_flags);
    if (g_sh8_off[15]) osd_build_slot(slotb + OSD_SLOT_OFF, &osd_xy, &osd_wh, 2u /*cur only*/);
    if (!rcas_flags && !osd_wh) return 0; // nothing to draw -> zero-touch native pass-through!

    fill_table8_wh(tb, C, C, C, w, h, pitch, tidx, seq & 1u, 0, 0, g_work, g_mon, NULL);
    fill_table8_ext(tb, g_gpu, slotb, rcas_con_bits, rcas_flags, osd_xy, osd_wh);
    if (g_is_neo > 0 && g_pro_wd_last_seq && g_pro_wd_last_slot == slot) g_pro_wd_last_seq = 0;
    *(volatile uint64_t *)(slotb + 0x900) = 0;
    *(volatile uint64_t *)(slotb + 0x908) = 0;
    // GPU time with FG off: this slot's timestamps are written here too (the reader took stale FG-on values of all four
    // slots and divided them by the CPU time: "GPU time ... 400 ms"); pyramid / motion / fence are 0, warp/post = the
    // post pass. No frame statistics (no motion search): marked absent for the FRAMES line.
    for (int i = 0; i < 5; i++) *(volatile uint64_t *)(slotb + 0x910 + i * 8) = 0;
    for (int i = 0; i < 11; i++) *(volatile uint64_t *)(slotb + 0x980 + i * 8) = 0;
    for (int i = 0; i < 8; i++) ((volatile uint32_t *)(slotb + STATS_OFF))[i] = 0xFFFFFFFFu;

    uint32_t *p = p0;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002E;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl2; *p++ = 0x40000000u | ((uint32_t)(lbl2 >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl2; *p++ = (uint32_t)(lbl2 >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003FC0; *p++ = (nbytes >> 8); *p++ = 0; *p++ = (uint32_t)(C >> 8); *p++ = (uint32_t)(C >> 40); *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;

    TS_EOP(0); TS_EOP(1); TS_EOP(2); TS_EOP(3);
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);

    if (rcas_flags) {
        SET_PASS(g_sh8_off[14], RCAS8_RSRC1, RCAS8_RSRC2);
        *p++ = PKT3(0x15, 4, 1); *p++ = (w + 7u) / 8u; *p++ = (h + 7u) / 8u; *p++ = 1; *p++ = 1;
        PASS_BARRIER();
    }
    if (osd_wh) {
        SET_PASS(g_sh8_off[15], OSD8_RSRC1, OSD8_RSRC2);
        *p++ = PKT3(0x15, 4, 1); *p++ = (osd_wh & 0xFFu) * 2u; *p++ = ((osd_wh >> 8) & 0xFFu) * 2u; *p++ = 1; *p++ = 1;
        PASS_BARRIER();
    }
    TS_EOP(4);

    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    return (uint32_t)(p - p0);
}

// Per-title scene-change threshold (blocks of 8160 that must be unmatched for warp8 to copy the real frame instead of
// the generated one): LOG_DIR/cut_blocks_<TITLE> holds the number. No file = the original 3264 (40 %), unchanged.
// Fast camera motion with blur can push the unmatched count past 3264 although the scene did not change.
static uint32_t g_cut_blocks8 = 0;
static int g_cut_blocks_loaded = 0;
static uint32_t cut_blocks8(void)
{
    if (!g_cut_blocks_loaded) {
        g_cut_blocks_loaded = 1;
        char p[96]; snprintf(p, sizeof(p), LOG_DIR "/cut_blocks_%s", g_title_id);
        int fd = sceKernelOpen(p, 0 /*O_RDONLY*/, 0);
        if (fd >= 0) {
            char b[16] = {0};
            long n = (long)sceKernelRead(fd, b, 15);
            sceKernelClose(fd);
            unsigned v = 0;
            if (n > 0 && sscanf(b, "%u", &v) == 1 && v >= 1000u && v <= 8160u) g_cut_blocks8 = v / 8u;
        }
        if (!g_cut_blocks8 && vcfg_in_family(g_title_id, "CUSA17419")) g_cut_blocks8 = 4800u / 8u;
        lg("scene-change threshold: %u blocks (%s)\n", g_cut_blocks8 ? g_cut_blocks8 * 8u : CUT_BLOCKS, g_cut_blocks8 ? p : "default");
    }
    return g_cut_blocks8;
}

// Per-title "post-process the generated frame only": LOG_DIR/post_mid_only_<TITLE> exists -> while frames are generated,
// Sharpness / Enhance AA run on the mid frame(s) only and never on the game's real frame. The real frame is processed
// IN PLACE and that buffer is the next pair's P, so the warp blended a sharpened A with a raw B and then sharpened the mid
// again (A's half twice); the displayed real frames were sharpened too, so the mid stayed softer than its neighbours
// (offline, 12 CUSA00557 triplets at Sharpness 100: mid/real detail 0.79 in-place vs 1.03 mid-only, PSNR +0.73 dB,
// TCE -8 %). In-place also lets a tile read neighbour pixels already sharpened by another workgroup (frame-to-frame
// edge flicker on the 8-px tile grid of the real frame). With Enhance AA on, the real frame still gets Enhance AA, without
// sharpening (pass after rcas8 below). The overlay/menu still go to every frame. No file = unchanged.
static int g_mid_only = -1;
static int post_mid_only(void)
{
    if (g_cfg.post_mid == 1) return 1;
    if (g_cfg.post_mid == 2 || g_cfg.preset == 2) return 0;
    if (real_aa_on()) return 0;
    if (g_mid_only < 0) {
        g_mid_only = 1;
        lg("post-process target: generated frames only (default, keeps real C/P unmodified)\n");
    }
    return g_mid_only;
}

// C236T (c236tier.h): the 2.36 passes as a canvas tier on frames without game vectors, flag /data/bb_probe/c236tier.
// Its table flags are build_dcb_flow8's base_flags (the same expression; test_c236tier compares the text), and its
// post-process is the generated-frame-only one of post_mid_only(): rcas8 on the mid, never on the game's B (the real
// frame on screen), no overlay pass. build_dcb_flow8 itself is unchanged (it passes g_work and its own P as before).
static uint32_t fg8_c236_flags(int pyr_warm, int force_repeat)
{
    return (g_opt_phase ? 1u : 0u) | (((g_fg_off && !g_bench_offscreen) || force_repeat) ? 2u : 0u) | (g_opt_marker ? 4u : 0u)
                        | (g_opt_nocf ? 8u : 0u) | (g_opt_nofgk ? 16u : 0u) | (g_opt_noanc ? 32u : 0u)
                        | (g_opt_notp ? 64u : 0u) | (g_opt_nomf ? 128u : 0u) | (g_opt_notex ? 256u : 0u)
                        | (g_opt_notpg ? 512u : 0u) | (g_opt_sharp ? 1024u : 0u) | (g_opt_nostr ? 2048u : 0u)
                        | (pyr_warm ? FG8_FLAG_PYR_WARM : 0u)
                        | ((g_opt_fast || g_cfg.preset == 1) ? FG8_FLAG_FAST : 0u)
                        | (cut_blocks8() << 16);
}
static uint32_t fg8_c236_post(uint32_t *tb, uint8_t *slotb)
{
    uint32_t con = 0u, fl = 0u;
    if (!g_mem_tight || g_cfg.upscale > 0) calc_rcas_params(1u /*mid only*/, &con, &fl);
    fl = rcas_static_flag(fl);
    fl = rcas_precise_flag(fl);
    fill_table8_ext(tb, g_gpu, slotb, con, fl, 0u, 0u);
    return fl;
}
#define CV_C236 1
#define CV_HAVE_G_LOG 1
#define CV_CAMMV 1   // camnet: cam_mv paths compiled in (inert unless gv_cam_mv_on())
// CAMPUB: in every build (the camera path's camvec in the 2.36 tier: canvas_live.h hands it the build's depth T# and page
// under CV_CAMCAP). camcap's ZCAM check and camraw stay dev-only: their loads are dev-only, so their hooks return at once
#define CV_CAMCAP 1   // camcap (dev): the 2.36 tier hands its ZCAM samples to gv_camcap_check every 20 s
#define CV_EGOMO 1   // egomo: colour + Z32F ego-motion paths compiled in (inert unless gv_egomo_on())
// PROTRY: canvas_live.h asks g_is_neo whether the canvas may run on this console (canvas_build_locked: "|| g_is_neo";
// also its stop-note log and the shot header). canvas_live.h stays byte-identical (test_cam_cb part F guards it, and the
// standalone canvas harnesses declare g_is_neo themselves), so here, for that header only, a Pro whose frame-120 check
// passed (g_pro_cv_active) counts as "no Pro block". The macro does not recurse (C11 6.10.3.4): the inner g_is_neo is
// the variable. Base PS4: g_is_neo 0 -> 0, unchanged. Tiling is not affected: the T# Neo bit is g_t_is_neo (fg8_table.h).
#define g_is_neo (g_is_neo && !g_pro_cv_active)
#include "canvas_live.h"
#undef g_is_neo
/* FORCEFG: the force applied (forcefg core); fg_forced: force_fg with FG on and no safety block. g_ff is changed only
   under g_ff_spin (forcefg_sync_do): tick (monitor thread), the pad menu thread (cfg_apply_live) and plugin_load. */
static forcefg_t g_ff;
static char g_ff_spin;
/* The governor's OFF verdict (cv_gov_off_all) is cleared by canvas_live.h when the game's own rate class changes
   (cv_gov_is60 flips), so on a forced native 60 game it would come and go: 30+FG, native 60, 30+FG. gov_end latches
   it for the session instead: once seen with force_fg on, the force stays off until force_fg is turned off (the menu
   row, a config without it) or the plugin is loaded again. The verdict itself is canvas_live.h's, unchanged. */
static int fg_forced(void)
{
    int fg_off = g_fg_off || !g_cfg.framegen || (g_is_neo > 0 && __atomic_load_n(&g_pro_try_tripped, __ATOMIC_ACQUIRE));
    int gov_off = cv_gov_off_all != 0u || __atomic_load_n(&g_ff.gov_end, __ATOMIC_ACQUIRE);
    return forcefg_active(g_cfg.force_fg, forcefg_blocked(fg_off, g_mbuf_state, strncmp(g_inert_reason, "INERT", 5) == 0,
                                                         gov_off));
}
/* FORCEFG: the player's 30 lock path (fps_lock 30, g_auto_route 0) while fg_forced(), the player's lock and route
   back when it ends; a native-60 decision it overrode is taken then (as the frame-120 auto-detect or fg60 would have).
   plock / proute: see forcefg_sync_core. wait 0 (tick): when another thread holds g_ff_spin, nothing now (the next
   0.5 s window syncs), so the tick never blocks; the other callers spin over the few lines below (no I/O, no log). */
// The sync itself, without a log line: plugin_load calls it too, and lg() ends in stdio, which faults there
// (boot_stage.h; the binary audit of test_beta3_early_boot.py walks the call graph from plugin_load). The callers log
// what it returns: forcefg_sync_ex with lg(), forcefg_sync_boot with STAGE.
static forcefg_ev_t forcefg_sync_do(int plock, int proute, int wait)
{
    forcefg_ev_t e = { 0, 0, 0, 0, 0, 0, 0, {0} };
    while (__atomic_test_and_set(&g_ff_spin, __ATOMIC_ACQUIRE))
        if (!wait) return e;
    if (!g_cfg.force_fg) __atomic_store_n(&g_ff.gov_end, 0, __ATOMIC_RELEASE);
    else if (cv_gov_off_all) __atomic_store_n(&g_ff.gov_end, 1, __ATOMIC_RELEASE);
    e.r = forcefg_sync_core(&g_ff, fg_forced(), plock, proute, &g_cfg.fps_lock, &g_auto_route);
    e.lock = g_cfg.fps_lock; e.route = g_auto_route; e.plk = g_ff.lock; e.prt = g_ff.route; e.gov_end = g_ff.gov_end;
    __atomic_clear(&g_ff_spin, __ATOMIC_RELEASE);
    if (e.r != 2) return e;
    snprintf(e.inert, sizeof(e.inert), "%s", g_inert_reason);   // the OFF line prints it as it was before the note below
    // the menu copy already holds the player's lock (forcefg_player_lock at menu open and after each apply), never the
    // forced 30: a block that ends the force with the menu open leaves it alone (no write racing a Lock row press)
    uint32_t seen = __atomic_exchange_n(&g_forcefg_seen, 0u, __ATOMIC_ACQ_REL);
    if (seen && !g_detected_60fps) {
        g_detected_60fps = 1;
        if (!g_inert_reason[0]) snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
        if (seen & 4u) {   // fg60's LEAVE state: FG comes back after >= 8 s at 12..40 fps, as fg60 would have left
            g_fg60_left = 1;
            g_late60_30_wins = 0;
            __atomic_store_n(&g_fg60_hold, 0, __ATOMIC_RELEASE);
        }
        e.took60 = 1;
    }
    return e;
}
static void forcefg_sync_ex(int plock, int proute, int wait)
{
    forcefg_ev_t e = forcefg_sync_do(plock, proute, wait);
    if (e.r == 1) lg(FORCEFG_ON_FMT "\n", e.lock, e.plk, e.prt);
    if (e.r != 2) return;
    lg(FORCEFG_OFF_FMT "\n", FORCEFG_OFF_ARGS(e));
    if (e.took60) lg(FORCEFG_60_FMT "\n");
}
/* plugin_load only: the same sync, its lines through STAGE (boot-<TITLE>.txt, raw kernel calls) */
static void forcefg_sync_boot(int plock, int proute)
{
    forcefg_ev_t e = forcefg_sync_do(plock, proute, 1);
    if (e.r == 1) STAGE(FORCEFG_ON_FMT, e.lock, e.plk, e.prt);
    if (e.r != 2) return;
    STAGE(FORCEFG_OFF_FMT, FORCEFG_OFF_ARGS(e));
    if (e.took60) STAGE(FORCEFG_60_FMT);
}
/* FORCEFG: tick: a block that appeared or cleared since the last window */
static void forcefg_sync(void)
{
    forcefg_sync_ex(-1, -1, 0);
}
/* FORCEFG: the player's lock (the menu edits and the save writes it, never the forced 30) */
static int forcefg_player_lock(void)
{
    while (__atomic_test_and_set(&g_ff_spin, __ATOMIC_ACQUIRE)) { }
    int lock = g_ff.on ? g_ff.lock : g_cfg.fps_lock;
    __atomic_clear(&g_ff_spin, __ATOMIC_RELEASE);
    return lock;
}
/* FORCEFG: fg60 is off while forced (its set-up needs the player's lock path off, and forcefg_fg60_setup). A shadow of
   fg60 (g_ff_f60, fg60_step) runs instead on the player's lock and route (g_ff.lock / g_ff.route, read only while
   g_ff.on): its LEAVE (START at 48 smoothed, then 10 raw windows >= 53, > 75 fps no rate) is the native-60 decision
   the force overrode (bit 4), taken as fg60's LEAVE when the force ends (forcefg_sync_ex). base: fg60's set-up without
   the lock / route term, 0 when not forced (the shadow resets). Called every 0.5 s window from tick (monitor thread
   only); g_ff_spin held by another thread: this window is skipped, never waited for. */
static fg60_t g_ff_f60;
static void forcefg_fg60_seen(int base, uint32_t sm_rfps, uint32_t raw_rfps, double rfps, uint32_t n)
{
    if (__atomic_test_and_set(&g_ff_spin, __ATOMIC_ACQUIRE)) return;
    int on = g_ff.on, route = g_ff.route, lock = g_ff.lock;
    __atomic_clear(&g_ff_spin, __ATOMIC_RELEASE);
    int setup = base && on && (route || lock != 30);
    if (fg60_step(&g_ff_f60, setup, sm_rfps, raw_rfps) == FG60_LEAVE) forcefg_note(4u, "fg60 at 60 class", rfps, n);
}
#include "loop_probe.h"   // LOOP line: which wait sets the game's period (monitor thread only)
#include "fgpath.h"      // ENGSEL: the launcher's FG path choice (plugin_load)
#include "busy_memo.h"   // GOVBUSY3: the canvas cannot generate -> classic 2.36 from the next start (IO thread)
static lp_t g_lp;
#include "netpool.h"   // the canvas out of the external physhm pool, off unless /data/bb_probe/netpool lists the title
// C236T2: the 2.36 tier's set-up, off the submit path (review c236tier.h:83): the frame-120 canvas set-up and, after a
// hibernation gave the work back with the canvas pool, the io thread. cut_blocks8 opens its threshold file once: read
// here, so the first fg8_c236_flags on the submit thread finds it cached.
static void canvas_c236_setup(const char *when)
{
    if (!g_cv_c236 || g_cv_c236 == 2) return;
    (void)cut_blocks8();
    cv_c236_alloc(when);
}
// One 1080p scanout (2 MB aligned) + pool (64 KB aligned) + control + base must fit the canvas boot reserve.
_Static_assert(0x800000u + ((CV_POOL_BYTES + 0xFFFFu) & ~0xFFFFu) + CV_CTL_BYTES + GPU_SZ <= CV_BOOT_RESERVE,
               "canvas boot reserve too small for the canvas");

#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
static int shot_osd_suppress(uint32_t seq);
#else
static inline int shot_osd_suppress(uint32_t seq) { (void)seq; return 0; }
#endif

// Canvas-mode overlay pass (pass 15, osd8): uses SLOT_TB2_OFF (0x000..0x22F, unused by canvas / c236tier),
// disjoint from c236tier's 0xB00..0xDF0 table and canvas's 0x900..0x90F completion labels.
#define CV_OSD_LBL_OFF 0x240u
#define CV_OSD_EPI_DW  84u   // canvas_build_locked epilogue: stamp(6) + wait(7) + L2 wb/inv(7) + tail(64)
_Static_assert(SLOT_TB2_OFF + 140u * 4u <= CV_OSD_LBL_OFF && CV_OSD_LBL_OFF + 16u <= SLOT_FB2_OFF,
               "canvas osd table and labels fit before SLOT_FB2_OFF");
_Static_assert(OSD_SLOT_OFF + 140u * 4u <= 0x800u, "canvas 720p osd table fits in OSD_SLOT_OFF");

static uint32_t *cv_osd_emit_one(uint32_t *p, uint32_t *tb, uint64_t cur_addr, uint64_t out_addr,
                                 uint32_t w, uint32_t h, uint32_t pitch, uint32_t tile, uint32_t dfmt,
                                 uint8_t *slotb, uint32_t osd_xy, uint32_t osd_wh, uint32_t gx, uint32_t gy)
{
    uint64_t tbl = (uint64_t)(uintptr_t)tb;
    uint64_t gb = (uint64_t)(uintptr_t)g_gpu;
    canvas_scene_texture(tb + 8, cur_addr, w, h, pitch, tile, dfmt);
    canvas_scene_texture(tb + 16, out_addr, w, h, pitch, tile, dfmt);
    fill_table8_ext(tb, g_gpu, slotb, 0u, 0u, osd_xy, osd_wh);
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au; // inv scalar cache
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
    SET_PASS(g_sh8_off[15], OSD8_RSRC1, OSD8_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = gx; *p++ = gy; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    return p;
}

// Splice the osd8 overlay pass into a freshly built canvas DCB right before the final EOP stamp (after all canvas /
// c236 passes, retain_b, and pass timestamps). Returns n unchanged (bit-identical DCB) when nothing is drawn or during
// shot/bench capture frames.
static uint32_t cv_osd_splice_canvas_dcb(uint32_t *mine, uint32_t n, uint64_t B, uint64_t mid,
                                         uint32_t pitch, uint32_t tile, uint32_t slot, uint32_t seq)
{
    if (!mine || n <= CV_OSD_EPI_DW || !g_sh8_off[15]) return n;
    if (g_bench_enabled || g_bench_offscreen || shot_osd_suppress(seq)) return n;
    if (!cv_osd_want()) return n;

    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint32_t osd_xy = 0, osd_wh = 0;
    // ring mode (lite 2 / pc-lite 4): B is the next frame's A (read in place, no history), so the overlay goes on mid only
    osd_build_slot(slotb + OSD_SLOT_OFF, &osd_xy, &osd_wh, (g_cv_lite == 2 || g_cv_lite == 4) ? 1u /*mid*/ : 3u /*mid + B*/);
    if (((osd_wh >> 24) & OSD_FLAG_DBG_MARK) && (cv_gov_pend_cold || B == mid)) { osd_xy = 0u; osd_wh = 0u; }
    if (!osd_wh) return n;

    uint32_t base = n - CV_OSD_EPI_DW;
    uint64_t label = (uint64_t)(uintptr_t)(slotb + 0x900u);
    if (mine[base] != PKT3(0x47, 5, 0) || mine[base + 2] != (uint32_t)label || mine[base + 4] != seq ||
        mine[base + 6] != PKT3(0x3C, 6, 0) || mine[base + 13] != PKT3(0x58, 6, 0))
        return n;

    const uint32_t max_dw = (CV_SLOT_BYTES - CV_DCB) / 4u;
    const uint32_t need_dw = g_cv_720 ? 66u : 33u;
    if (n + need_dw > max_dw) return n;

    uint32_t epi[CV_OSD_EPI_DW];
    memcpy(epi, mine + base, sizeof(epi));

    uint32_t dfmt = cv_last_dfmt ? cv_last_dfmt : __atomic_load_n(&g_t_dfmt, __ATOMIC_ACQUIRE);
    uint32_t cols = osd_wh & 0xFFu, rows = (osd_wh >> 8) & 0xFFu;
    uint32_t *p = mine + base;
    if (!g_cv_720) {
        uint32_t *tb = (uint32_t *)(slotb + SLOT_TB2_OFF);
        p = cv_osd_emit_one(p, tb, B, mid, 1920u, 1080u, pitch, tile, dfmt, slotb, osd_xy, osd_wh, cols * 2u, rows * 2u);
    } else {
        uint32_t flags = osd_wh >> 24;
        if (flags & 2u) {
            uint32_t *tb = (uint32_t *)(slotb + SLOT_TB2_OFF);
            p = cv_osd_emit_one(p, tb, B, B, 1920u, 1080u, pitch, tile, dfmt, slotb, osd_xy,
                                (osd_wh & 0x00FFFFFFu) | (2u << 24), cols * 2u, rows * 2u);
        }
        if (flags & 1u) {
            uint32_t *tb2 = (uint32_t *)(slotb + OSD_SLOT_OFF);
            uint32_t x0 = ((osd_xy & 0xFFFu) * 2u / 3u) & ~1u;
            uint32_t y0 = (((osd_xy >> 16) & 0xFFFu) * 2u / 3u) & ~1u;
            uint32_t xy_m = (x0 & 0xFFFu) | (2u << 12) | ((y0 & 0xFFFu) << 16);
            uint32_t wh_m = (osd_wh & 0x00FFFFFFu) | ((flags & (1u | OSD_FLAG_DBG_MARK)) << 24);
            uint32_t gx_m = ((cols * 16u * 2u / 3u) + 7u) / 8u;
            uint32_t gy_m = ((rows * 16u * 2u / 3u) + 7u) / 8u;
            p = cv_osd_emit_one(p, tb2, mid, mid, 1280u, 720u, 1280u, 8u, dfmt, slotb, xy_m, wh_m, gx_m, gy_m);
        }
    }
    memcpy(p, epi, sizeof(epi));
    p += CV_OSD_EPI_DW;
    CV_SFENCE();
    return (uint32_t)(p - mine);
}

// Dedicated overlay-only builder for non-canvas frames of a canvas-mode session (busy skip, stop, hibernation,
// FG off, 60 fps native, fg60 hold). Unlike build_dcb_post8: never runs RCAS/AA, never uses g_work, never zeroes
// slotb+0x900..0x9DF or STATS_OFF, uses canvas_scene_texture() for 8-bit/10-bit safety, and avoids cv_pending_slot.
static uint32_t build_dcb_canvas_osd(uint32_t **out_mine, uint64_t C, uint32_t w, uint32_t h, uint32_t pitch,
                                     uint32_t tidx, uint32_t nbytes, uint32_t slot, uint32_t seq, const uint32_t *nop64)
{
    if (!out_mine || !C || !g_gpu || !g_sh8_off[15] || g_bench_enabled || g_bench_offscreen || !cv_osd_want())   // NOLINT(misc-redundant-expression): both are 0 macros outside bench builds
        return 0;
    uint32_t dfmt = __atomic_load_n(&g_t_dfmt, __ATOMIC_ACQUIRE);
    if (dfmt != 10u && dfmt != 9u) return 0;

    uint32_t osd_slot = (__atomic_load_n(&cv_pending_seq, __ATOMIC_ACQUIRE) && slot == cv_pending_slot)
                        ? ((slot + 1u) & 3u) : slot;
    uint8_t *slotb = g_gpu + SLOT0 + osd_slot * SLOT_SZ;
    uint32_t osd_xy = 0, osd_wh = 0;
    osd_build_slot(slotb + OSD_SLOT_OFF, &osd_xy, &osd_wh, 2u /*cur only*/);
    if (!osd_wh) return 0;

    uint32_t *p0 = (uint32_t *)(g_gpu + DCB8_OFF + osd_slot * DCB8_SZ);
    uint32_t *tb = (uint32_t *)(slotb + SLOT_TB2_OFF);
    uint64_t lbl = (uint64_t)(uintptr_t)(slotb + CV_OSD_LBL_OFF);
    uint64_t lbl2 = lbl + 8u;
    uint32_t tag = seq ? seq : 1u;
    *(volatile uint64_t *)(slotb + CV_OSD_LBL_OFF) = 0;
    *(volatile uint64_t *)(slotb + CV_OSD_LBL_OFF + 8u) = 0;

    uint32_t *p = p0;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002Eu;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407u;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528u; *p++ = (uint32_t)lbl2; *p++ = 0x40000000u | ((uint32_t)(lbl2 >> 32) & 0xFFFFu); *p++ = tag; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13u; *p++ = (uint32_t)lbl2; *p++ = (uint32_t)(lbl2 >> 32); *p++ = tag; *p++ = 0xFFFFFFFFu; *p++ = 0x0Au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003FC0u; *p++ = (nbytes >> 8); *p++ = 0; *p++ = (uint32_t)(C >> 8); *p++ = (uint32_t)(C >> 40); *p++ = 0x0Au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207u; *p++ = 64; *p++ = 1; *p++ = 1;
    p = cv_osd_emit_one(p, tb, C, C, w, h, pitch, tidx, dfmt, slotb, osd_xy, osd_wh,
                        (osd_wh & 0xFFu) * 2u, ((osd_wh >> 8) & 0xFFu) * 2u);
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528u; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = tag; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13u; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = tag; *p++ = 0xFFFFFFFFu; *p++ = 0x0Au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    CV_SFENCE();
    *out_mine = p0;
    return (uint32_t)(p - p0);
}

static uint32_t build_dcb_flow8(uint32_t *p0, uint64_t P, uint64_t C, uint64_t M1, uint64_t M2,
                                uint32_t pitch, uint32_t tidx, uint32_t nbytes, uint32_t slot, uint32_t seq,
                                const uint32_t *nop64, int32_t vo_handle, uint32_t mid1_idx, uint32_t mid2_idx,
                                uint32_t t1_q16, uint32_t t2_q16, int two_mids, int force_repeat,
                                uint64_t copy_dst, uint32_t copy_idx)
{
    uint32_t *p = p0;
    int pyr_warm = (P != 0 && P != C && P == g_pyr_last_cur_base && g_bw == g_pyr_last_w && g_bh == g_pyr_last_h);
    uint32_t r = pyr_warm ? (g_pyr_parity ^ 1u) : 0u;
    g_pyr_parity = r;
    g_pyr_last_cur_base = C;
    g_pyr_last_w = g_bw;
    g_pyr_last_h = g_bh;
    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint32_t *tb = (uint32_t *)(slotb + 0xB00);
    uint64_t tbl = (uint64_t)(uintptr_t)tb;
    uint64_t lbl = (uint64_t)(uintptr_t)(slotb + 0x900), lbl2 = lbl + 8;
    uint64_t gb = (uint64_t)(uintptr_t)g_gpu;
    volatile uint32_t *stats = (volatile uint32_t *)(slotb + STATS_OFF);
    for (int i = 0; i < 8; i++) stats[i] = 0xFFFFFFFFu;

    uint32_t base_flags = (g_opt_phase ? 1u : 0u) | (((g_fg_off && !g_bench_offscreen) || force_repeat) ? 2u : 0u) | (g_opt_marker ? 4u : 0u)
                        | (g_opt_nocf ? 8u : 0u) | (g_opt_nofgk ? 16u : 0u) | (g_opt_noanc ? 32u : 0u)
                        | (g_opt_notp ? 64u : 0u) | (g_opt_nomf ? 128u : 0u) | (g_opt_notex ? 256u : 0u)
                        | (g_opt_notpg ? 512u : 0u) | (g_opt_sharp ? 1024u : 0u) | (g_opt_nostr ? 2048u : 0u)
                        | (pyr_warm ? FG8_FLAG_PYR_WARM : 0u)
                        | ((g_opt_fast || g_cfg.preset == 1) ? FG8_FLAG_FAST : 0u)
                        | (cut_blocks8() << 16);
    uint32_t mid1_packed = (mid1_idx & 0x7FFFu) | ((t1_q16 & 0xFFFFu) << 16);
    // History copy on a 3-buffer ring (CUSA18723 only for now): the game flips its buffers strictly in turn, so the
    // previous real frame stays untouched in g_buf[g_prev_idx] until the game renders into it again two flips later,
    // which is submitted after this DCB on the same graphics ring. The full-frame pcopy8 into g_pbuf (8.3 MB written to
    // FlexibleMemory plus two barriers per real frame) then copies exactly what P already holds: skip it and keep P in
    // the game's buffer. Pacing is untouched (g_pcopy_on / g_pcopy_avail and the reserved g_pbuf stay as they are), and
    // the copy comes back by itself when the ring turns 2-buffer at runtime or a real present copy runs (copy_dst != 0).
    // More titles: add their family to the vcfg_in_family() test below once their ring is proven to rotate in turn.
    if (!g_bench_offscreen) {
        static int s_pbuf_skip_logged = 0;
        int pbuf_skip = !copy_dst && g_ngame >= 3 && !g_runtime_2buf && vcfg_in_family(g_title_id, "CUSA18723");
        if (pbuf_skip != s_pbuf_skip_logged) {
            s_pbuf_skip_logged = pbuf_skip;
            lg("history copy: %s\n", pbuf_skip ? "skipped (3-buffer ring, P read from the game's buffer)" : "on");
        }
        if (pbuf_skip) { g_t_prev_half16 = 0; g_pcopy_dst_half16 = 0; g_pbuf_valid = 0; }
        else fg8_resolve_2buf_history(&P, C, &copy_dst, &copy_idx, seq);
    }

    fill_table8_wh(tb, P, C, M1, g_bw, g_bh, pitch, tidx, r, mid1_packed, base_flags, g_work, g_mon, stats);

    uint32_t rcas_con_bits = 0, rcas_flags1 = 0, rcas_pre1 = 0, osd_xy = 0, osd_wh1 = 0;
    const int sharp_pre_warp = (g_cfg.preset == 2 && !post_mid_only() && !g_bench_offscreen);
    uint32_t mask1 = two_mids ? 1u /*mid1 only; mid2+cur done in pass 2*/ : 3u /*mid1 + cur*/;
    if (g_bench_offscreen) mask1 = 1u;  // never post-process the game's B/scanout surface during capture
    if (!g_mem_tight || g_cfg.upscale > 0)
        calc_rcas_params(sharp_pre_warp ? 2u /*cur before warp*/ : ((post_mid_only() || g_bench_offscreen) ? 1u /*mid1 only*/ : mask1), &rcas_con_bits, &rcas_flags1);
    if (g_sh8_off[15] && !g_bench_offscreen) osd_build_slot(slotb + OSD_SLOT_OFF, &osd_xy, &osd_wh1, mask1);
    if ((force_repeat || P == C || M1 == C) && ((osd_wh1 >> 24) & OSD_FLAG_DBG_MARK)) { osd_xy = 0u; osd_wh1 = 0u; }
    rcas_flags1 = rcas_static_flag(rcas_flags1);
    rcas_flags1 = rcas_precise_flag(rcas_flags1);
    fill_table8_ext(tb, g_gpu, slotb, rcas_con_bits, rcas_flags1, osd_xy, osd_wh1);
    if (sharp_pre_warp) { rcas_pre1 = rcas_flags1; rcas_flags1 = 0u; }

    *(volatile uint64_t *)(slotb + 0x900) = 0;
    *(volatile uint64_t *)(slotb + 0x908) = 0;
    for (int i = 0; i < 5; i++) *(volatile uint64_t *)(slotb + 0x910 + i * 8) = 0;
    for (int i = 0; i < 11; i++) *(volatile uint64_t *)(slotb + 0x980 + i * 8) = 0;
#define DISPATCH(x, y) do { *p++ = PKT3(0x15, 4, 1); *p++ = (x); *p++ = (y); *p++ = 1; *p++ = 1; } while (0)
    const FgDim D = fg_dim(g_bw, g_bh);   // 1080p: the literals that stood here (30 x 68, 240 x 135, ...), see fg_res.h
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002E;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl2; *p++ = 0x40000000u | ((uint32_t)(lbl2 >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl2; *p++ = (uint32_t)(lbl2 >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003FC0; *p++ = (nbytes >> 8); *p++ = 0; *p++ = (uint32_t)(C >> 8); *p++ = (uint32_t)(C >> 40); *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    TS_EOP(0);
    p = gv_emit_eof(p, seq, slot);
    gv_fill_table(tb, seq, slot);
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
    SET_PASS(g_sh8_off[0], PYR8_RSRC1, PYR8_RSRC2);   DISPATCH(D.px, D.py);
    PASS_BARRIER();
    TS_EOP(1);
    SET_PASS(g_sh8_off[1], ME3_RSRC1, ME3_RSRC2);     DISPATCH(D.m3x, D.m3y);
    PASS_BARRIER(); TS2(0);
    SET_PASS(g_sh8_off[2], ME2_RSRC1, ME2_RSRC2);     DISPATCH(D.m2x, D.m2y);
    PASS_BARRIER(); TS2(1);
    SET_PASS(g_sh8_off[7], GM8_RSRC1, GM8_RSRC2);     DISPATCH(1, 1);
    PASS_BARRIER();
    SET_PASS(g_sh8_off[8], FGS8_RSRC1, FGS8_RSRC2);   DISPATCH(32, 1);
    PASS_BARRIER(); TS2(2);
    SET_PASS(g_sh8_off[3], ME1_RSRC1, ME1_RSRC2);     DISPATCH(D.px, D.py);
    PASS_BARRIER(); TS2(3);
    SET_PASS(g_sh8_off[9], MF8_RSRC1, MF8_RSRC2);     DISPATCH(D.px, D.py);
    PASS_BARRIER();
    if (gv_pass_active()) {
        p = gv_emit_ts(p, slot, 2);
        SET_PASS(g_sh8_off[10], GV8_RSRC1, GV8_RSRC2);  DISPATCH(D.px, D.py);
        PASS_BARRIER();
        p = gv_emit_after_gv8(p, seq, slot);
        p = gv_emit_ts(p, slot, 3);
    }
    TS_EOP(2);
    if (!g_bench_offscreen) {
        int32_t fr = insert_wait_flip_done(p, 7, vo_handle, mid1_idx);
        if (fr != 0) { p[0] = PKT3(0x10, 6, 0); for (int i = 1; i < 7; i++) p[i] = 0; }
        if (!g_fence_logged) { g_fence_logged = 1; lg("fence (mode 8): 0x%08x\n", (unsigned)fr); }
        p += 7;
    }
    TS_EOP(3);
    if (g_opt_phase || t1_q16) {
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    }
    SET_PASS(g_sh8_off[4], PHASE8_RSRC1, PHASE8_RSRC2); DISPATCH(1, 1);
    PASS_BARRIER(); TS2(4);
    if (rcas_pre1) {
        SET_PASS(g_sh8_off[14], RCAS8_RSRC1, RCAS8_RSRC2); DISPATCH(D.wx, D.wy);
        PASS_BARRIER();
    }
    if (gv_warp_active()) { SET_PASS(g_sh8_off[12], WARP8G_RSRC1, WARP8G_RSRC2); }
    else { SET_PASS(g_sh8_off[5], WARP8_RSRC1, WARP8_RSRC2); }
    DISPATCH(D.wx, D.wy);
    PASS_BARRIER(); TS2(5);
#define EMIT_PCOPY8() do { \
        uint32_t *tb3 = (uint32_t *)(slotb + OSD_SLOT_OFF);   /* old text-grid OSD area, unused since the bitmap overlay */ \
        uint64_t tbl3 = (uint64_t)(uintptr_t)tb3; \
        fill_pcopy8_table(tb3, C, copy_dst, g_bw, g_bh, pitch, tidx, g_pcopy_dst_half16, g_pcopy_ycocg_mode); \
        if (copy_idx != 0xFFFFu) { \
            int32_t fr3 = insert_wait_flip_done(p, 7, vo_handle, copy_idx); \
            if (fr3 != 0) { p[0] = PKT3(0x10, 6, 0); for (int i = 1; i < 7; i++) p[i] = 0; } \
            p += 7; \
        } \
        PASS_BARRIER(); \
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A; /* inv scalar cache */ \
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl3; *p++ = (uint32_t)(tbl3 >> 32); \
        SET_PASS(g_sh8_off[16], PCOPY8_RSRC1, PCOPY8_RSRC2); DISPATCH(D.wx, D.wy); \
        PASS_BARRIER(); \
    } while (0)
    // History copy before the real frame is post-processed: when Sharpness / Enhance AA also run on the real frame
    // (post_mid = 2), copying C after that pass made the next P an already filtered frame, and the generated frame,
    // filtered again, came out filtered twice on its P side against once on the real frames around it. The history
    // buffer (copy_idx 0xFFFF, read only by the next warp) now takes C right after this warp read P from it; a present
    // copy that goes to the screen (copy_idx != 0xFFFF) and the 3-slot pair (its second warp still reads P) keep the
    // copy at the end. CUSA02299 only for now (the title it was measured on).
    const int pcopy_early = copy_dst && g_sh8_off[16] && copy_idx == 0xFFFFu && !two_mids && rcas_flags1 &&
                            !g_bench_offscreen && !post_mid_only() && vcfg_in_family(g_title_id, "CUSA02299");
    if (pcopy_early) {
        EMIT_PCOPY8();
        uint64_t tbl0 = (uint64_t)(uintptr_t)tb;   // back to this slot's table for the passes below
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl0; *p++ = (uint32_t)(tbl0 >> 32);
    }
    if (rcas_flags1) {
        SET_PASS(g_sh8_off[14], RCAS8_RSRC1, RCAS8_RSRC2); DISPATCH(D.wx, D.wy);
        PASS_BARRIER();
    }
    TS2(8);   // t2[5]..t2[8] = rcas8 of the 1st mid alone (0 without post-process)
    // post_mid_only: the real frame gets the profile's Enhance AA WITHOUT sharpening (Enhance off = real untouched), so
    // the aliasing that crawls on edges is smoothed the same way in real and generated frames, and the sharpening only
    // compensates the generated frame's softness. Separate table in the tb2 region (only FG Fast's mid2 uses it; in that
    // mode this pass is skipped). Runs after the warp has read the raw C, before the overlay is drawn.
    if (g_cfg.post_mid == 2 && post_mid_only() && !g_mem_tight && !two_mids && !g_bench_offscreen && g_sh8_off[14]) {
        int enh = g_cfg.upscale < 0 ? 0 : (g_cfg.upscale > 2 ? 2 : g_cfg.upscale);
        if (enh > 0) {
            uint32_t *tbr = (uint32_t *)(slotb + SLOT_TB2_OFF);
            uint64_t tblr = (uint64_t)(uintptr_t)tbr;
            memcpy(tbr, tb, 140 * sizeof(uint32_t));
            fill_table8_ext(tbr, g_gpu, slotb, 0u /*con 0 = no sharpening*/, 2u /*cur*/ | ((uint32_t)enh << 2), 0u, 0u);
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A; // inv scalar cache
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tblr; *p++ = (uint32_t)(tblr >> 32);
            SET_PASS(g_sh8_off[14], RCAS8_RSRC1, RCAS8_RSRC2); DISPATCH(D.wx, D.wy);
            PASS_BARRIER();
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
        }
    }
    if (gv_viz_active()) {
        PASS_BARRIER();
        SET_PASS(g_sh8_off[13], GVZ8_RSRC1, GVZ8_RSRC2); DISPATCH(D.zx, D.zy);
    }
    if (osd_wh1) {
        PASS_BARRIER();
        SET_PASS(g_sh8_off[15], OSD8_RSRC1, OSD8_RSRC2);
        DISPATCH((osd_wh1 & 0xFFu) * 2u, ((osd_wh1 >> 8) & 0xFFu) * 2u);
    }

    // 1.1 FG Fast 3-step pulldown (two_mids == 1): generate mid2 at fractional phase t2 into M2 reusing F and GK!
    if (two_mids) {
        uint32_t *tb2 = (uint32_t *)(slotb + SLOT_TB2_OFF);
        uint64_t tbl2 = (uint64_t)(uintptr_t)tb2;
        memcpy(tb2, tb, 140 * sizeof(uint32_t));
        make_t(tb2 + 16, M2, g_bw, g_bh, pitch, tidx); // T#out = M2
        tb2[29] = (mid2_idx & 0x7FFFu) | 0x8000u /*skip_st*/ | ((t2_q16 & 0xFFFFu) << 16);
        uint32_t rcas_con2 = 0, rcas_flags2 = 0;
        uint32_t osd_wh2 = ((osd_wh1 >> 24) & OSD_FLAG_DBG_MARK) ? osd_wh1 : ((osd_wh1 & 0x00FFFFFFu) | (3u << 24));
        if ((!g_mem_tight || g_cfg.upscale > 0) && !sharp_pre_warp)
            calc_rcas_params(post_mid_only() ? 1u /*mid2 only*/ : 3u /*mid2 + cur*/, &rcas_con2, &rcas_flags2);
        rcas_flags2 = rcas_static_flag(rcas_flags2);
        rcas_flags2 = rcas_precise_flag(rcas_flags2);
        fill_table8_ext(tb2, g_gpu, slotb, rcas_con2, rcas_flags2, osd_xy, osd_wh1 ? osd_wh2 : 0u);

        int32_t fr2 = insert_wait_flip_done(p, 7, vo_handle, mid2_idx);
        if (fr2 != 0) { p[0] = PKT3(0x10, 6, 0); for (int i = 1; i < 7; i++) p[i] = 0; }
        p += 7;
        TS2(9);   // t2[8]..t2[9] = osd8 of the 1st mid + the wait for the 2nd mid's buffer

        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A; // inv scalar cache
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl2; *p++ = (uint32_t)(tbl2 >> 32);
        SET_PASS(g_sh8_off[4], PHASE8_RSRC1, PHASE8_RSRC2); DISPATCH(1, 1);
        PASS_BARRIER();
        if (gv_warp_active()) { SET_PASS(g_sh8_off[12], WARP8G_RSRC1, WARP8G_RSRC2); }
        else { SET_PASS(g_sh8_off[5], WARP8_RSRC1, WARP8_RSRC2); }
        DISPATCH(D.wx, D.wy);
        PASS_BARRIER();
        TS2(10);  // t2[9]..t2[10] = phase8 + warp8 of the 2nd mid, t2[10]..t2[7] = its rcas8 + osd8
        if (rcas_flags2) {
            SET_PASS(g_sh8_off[14], RCAS8_RSRC1, RCAS8_RSRC2); DISPATCH(D.wx, D.wy);
            PASS_BARRIER();
        }
        if (osd_wh1) {
            PASS_BARRIER();
            SET_PASS(g_sh8_off[15], OSD8_RSRC1, OSD8_RSRC2);
            DISPATCH((osd_wh2 & 0xFFu) * 2u, ((osd_wh2 >> 8) & 0xFFu) * 2u);
        }
    }

    if (g_dump_req && g_dump_mem && !g_bench_offscreen) {
        PASS_BARRIER();
        make_v(tb + 88, (uint64_t)(uintptr_t)g_dump_mem, 3 * 960 * 1080 * 4 + 163200);
        SET_PASS(g_sh8_off[6], DUMP8_RSRC1, DUMP8_RSRC2); DISPATCH(D.dx, D.dy);
        {
            uint64_t dl = (uint64_t)(uintptr_t)(g_gpu + DUMP_DONE_OFF);
            *(volatile uint64_t *)(g_gpu + DUMP_DONE_OFF) = 0;
            *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
            *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)dl; *p++ = 0x40000000u | ((uint32_t)(dl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
        }
        g_dump_req = 0;
        g_dump_frame = seq;
    }
    TS2(7);   // t2[5]..t2[7] = rcas8 (+ osd8 / FG Fast mid2), t2[7]..t2[6] = pcopy8 (0 when no copy runs)
    if (copy_dst && g_sh8_off[16] && !pcopy_early) {   // present copy: finished real frame -> own display or history buffer (see g_pcopy_avail / g_pbuf)
        EMIT_PCOPY8();
    }
    TS2(6);
    TS_EOP(4);
#undef EMIT_PCOPY8
#undef DISPATCH
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu); *p++ = seq; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    for (int i = 0; i < 64; i++) *p++ = nop64[i];
    return (uint32_t)(p - p0);
}

// ---- INI config + inject reader / writer ----
static int is_strict_cusa_id(const char *s)
{
    if (!s || strncmp(s, "CUSA", 4) != 0 || s[9] != 0) return 0;
    for (int i = 4; i < 9; i++) if (s[i] < '0' || s[i] > '9') return 0;
    return 1;
}

static void init_title_id(void)
{
    static int done = 0;
    if (done) return;
    done = 1;
    struct proc_info pi;
    memset(&pi, 0, sizeof(pi));
    int pi_ok = (sys_sdk_proc_info(&pi) == 0 && pi.titleid[0] != 0);
    if (pi_ok) {
        int ok = 1;
        for (int i = 0; i < 15 && pi.titleid[i]; i++) {
            char c = pi.titleid[i];
            if (!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'))) ok = 0;
        }
        if (ok) { memcpy(g_title_id, pi.titleid, 15); g_title_id[15] = 0; }
    }
    g_known_game = vcfg_is_verified_family(g_title_id);
    // Strict game filter: attach ONLY to verified 9-char CUSA[0-9]{5} game processes; never SceShell*/NPXS*/VCFG*/RemotePlay
    g_is_game_proc = (pi_ok && is_strict_cusa_id(g_title_id) &&
                      strstr(pi.name, "SceShell") == NULL &&
                      strstr(pi.name, "RemotePlay") == NULL &&
                      strstr(pi.name, "SceSys") == NULL);
}

static uint32_t fnv1a_bytes(uint32_t h, const void *data, size_t n)
{
    const uint8_t *p = (const uint8_t *)data;
    for (size_t i = 0; i < n; i++) { h ^= p[i]; h *= 16777619u; }
    return h;
}

static void cfg_apply_title_defaults(fg_config_t *c)
{
    if (!g_title_id[0]) return;
    if (strcmp(g_title_id, "CUSA10249") == 0) {
        c->audio_fix = 1;
    } else if (vcfg_in_family(g_title_id, "CUSA04529") && g_is_neo == 0) {
        // Base PS4 (CUSA00341 / CUSA07737 boots, dm=0x120000000): the arenas leave only the 8 MB display buffer free, so
        // without the pre-shave the 0x600000 audio allocation gets a FlexibleMemory-backed chunk and the game is silent.
        // PS4 Pro stays at 0 (audio_fix=1 still opts in): no Pro boot of these titles has been verified with the fix, and the
        // upstream v2.35 notes report a startup crash with the CUSA10249 fix on PS4 Pro.
        // CUSA07820 (dm=0x137200000): SIGBUS ~40 ms after the pre-shave in 10 field crashes, so it defaults to 0
        // (an explicit audio_fix=1 in config.ini / config-<TITLE>.ini still opts in, also over the adapt audio_fix_off
        // latch: adapt_audio_fix_latch skips a value set in the ini, c->audio_fix_ini).
        c->audio_fix = strcmp(g_title_id, "CUSA07820") == 0 ? 0 : 1;
    }
    if (vcfg_in_family(g_title_id, "CUSA11456")) {
        // CUSA11456 / CUSA13323: verified profile M2-R2-P3-T0-F30-TLA (sessions 75649443a28fb1c2 / 3b554846995065e6).
        c->present_copy = 2;
        c->two_buffer = 0;
        c->shave_mode = 2;
        c->reg_mode = 2;
        c->pace_order = 3;
        c->fps_lock = 30;
    } else if (vcfg_in_family(g_title_id, "CUSA08519") ||
               vcfg_in_family(g_title_id, "CUSA12555")) {
        c->shave_mode = 1;
    } else if (vcfg_in_family(g_title_id, "CUSA16734")) {
        c->reg_mode = 1;
        c->pace_order = 2;
    } else if (vcfg_in_family(g_title_id, "CUSA02299")) {
        // CUSA02299 (base PS4 boots, dm=0x13b400000, 2.34 and 2.35): after RegisterBuffers the game asks for a 0x10000000
        // type 0 pool (BatchMap at 1900000000) when only 0xe600000 is free next to our 32 MB display reserve. With the
        // early group registered (g_mbuf_state == 1) the valve may not shrink that reserve, the arena shave needs a
        // 0x1a00000 FlexibleMemory tail, the request fails and the game never leaves the loading screen. Late activation
        // (reg_mode=2) keeps g_mbuf_state=0 during boot: nothing of ours is registered with VideoOut or submitted to the
        // GPU before frame 120, so the valve shrinks the reserve to 8 MB and shaves an 8 MB tail, or gives the reserve
        // back when FlexibleMemory is short (FG then stays off at frame 120: NO DISPLAY MEM). When the pool does not
        // need it, frame 120 registers the same 4 buffers at the top as reg_mode=1.
        c->reg_mode = 2;
        // Its display buffers are 2_10_10_10 and the generated frame alternates with the real one every refresh: with
        // Sharpness / Enhance AA on the generated frame only, the two differ and smooth areas (sky) flicker. Post-process
        // both frames (post_mid = 2).
        c->post_mid = 2;
    } else if (vcfg_in_family(g_title_id, "CUSA09311") ||
               vcfg_in_family(g_title_id, "CUSA18534") ||
               vcfg_in_family(g_title_id, "CUSA10123")) {
        // Dynamic streaming engines: 1 extra buffer in top group at index 15, GV off by default (matches v2.23).
        c->reg_mode = 1;
        c->game_vectors = 0;
    } else if (vcfg_in_family(g_title_id, "CUSA11260") ||
               vcfg_in_family(g_title_id, "CUSA06548") ||
               vcfg_in_family(g_title_id, "CUSA10237") ||
               vcfg_in_family(g_title_id, "CUSA32946")) {
        c->pace_order = 2;
    } else if (vcfg_in_family(g_title_id, "CUSA07408")) {
        c->pace_order = 1;
    } else if (vcfg_in_family(g_title_id, "CUSA28561")) {
        c->shave_mode = 2;
    } else if (vcfg_in_family(g_title_id, "CUSA17722")) {
        // CUSA17722: late activation (reg_mode=2) keeps g_mbuf_state=0 during boot so g_pre_mem shrinks to 8 MB on the
        // game's post-RegisterBuffers 0x3a00000 allocation (shaving only 1 MB instead of 25 MB) and activates at flip 120.
        c->reg_mode = 2;
    }
}

static void cfg_defaults(fg_config_t *c)
{
    c->framegen       = (g_known_game && !g_detected_60fps) ? 1 : 0;
    c->mode           = 8;
    c->preset         = 0;
    c->sharpness      = 40;
    c->upscale        = 0;
    c->upscale_factor = 100;
    c->hud_protect    = 1;
    c->game_vectors   = 0;
    c->fps_lock       = 30;
    c->menu_hold_ms   = 3000;
    c->menu_opacity   = 80;
    c->overlay        = 0;
    c->menu_combo     = MENU_COMBO_DEFAULT;
    c->present_copy   = 0;
    c->two_buffer     = 0;
    c->pace_order     = 0;
    c->shave_mode     = 0;
    c->reg_mode       = 0;
    c->post_mid       = 0;
    c->manual_mode    = 0;
    c->vout_path      = 0;
    c->gv_conv        = -1;
    c->audio_fix      = 0;
    c->below30        = 0;
    c->shallow_queue  = 0;
    c->dbg_mark_gen   = 0;
    c->dbg_rec_shift  = 0;
    c->pro_try        = 0;   // was never set: a stack copy without the key kept garbage (read only on a Pro)
    c->fg_path        = 0;
    c->force_fg       = 0;
    c->audio_fix_ini  = 0;
    cfg_apply_title_defaults(c);
}

#include "ini_kv.h"   // ini_parse_kv_int (moved out unchanged so tools/fuzz/ini_kv_fuzz.c can fuzz it)

static int parse_ini_file_ex(const char *path, fg_config_t *c, uint32_t *hash_io, int is_adapt)
{
    int fd = sceKernelOpen(path, 0 /*O_RDONLY*/, 0);
    if (fd < 0) return 0;
    static char buf[1024];
    long n = (long)sceKernelRead(fd, buf, sizeof(buf) - 1);
    sceKernelClose(fd);
    if (n <= 0) return 0;
    buf[n] = 0;
    if (hash_io) *hash_io = fnv1a_bytes(*hash_io, buf, (size_t)n);
    int file_manual = is_adapt ? 1 : (strstr(buf, "; per-game profile") ? 0 : 1);
    int raw_pace = -1, raw_shave = -1, raw_reg = -1, raw_post = -1;
    int raw_adapt_ver = 0, raw_shave2_failed = 0, raw_early_crashes = 0, raw_audio_fix_off = 0, raw_oom_adapt = 0;
    int raw_oom_fg_off = 0, raw_oom_safe_prev = 0;
    char *p = buf;
    while (*p) {
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        if (!*p) break;
        char *eol = p;
        while (*eol && *eol != '\r' && *eol != '\n') eol++;
        char saved = *eol;
        *eol = 0;
        if (*p != ';' && *p != '#' && *p != '[') {
            char key[32] = {0};
            int val = 0;
            if (ini_parse_kv_int(p, key, sizeof(key), &val)) {
                if (strcmp(key, "framegen") == 0) c->framegen = (val != 0);
                else if (strcmp(key, "mode") == 0 && val >= 0 && val <= 8) c->mode = val;
                else if (strcmp(key, "preset") == 0 && val >= 0 && val <= 2) c->preset = val;
                else if (strcmp(key, "sharpness") == 0) c->sharpness = val < 0 ? 0 : (val > 100 ? 100 : val);
                else if (strcmp(key, "upscale") == 0 || strcmp(key, "enhance") == 0) c->upscale = val < 0 ? 0 : (val > 2 ? 2 : val);
                else if (strcmp(key, "upscale_factor") == 0) c->upscale_factor = val < 50 ? 50 : (val > 100 ? 100 : val);
                else if (strcmp(key, "present_copy") == 0) c->present_copy = val < 0 ? 0 : (val > 2 ? 2 : val);
                else if (strcmp(key, "two_buffer") == 0) c->two_buffer = (val != 0);
                else if (strcmp(key, "manual_mode") == 0) { c->manual_mode = (val != 0); file_manual = (val != 0); }
                else if (strcmp(key, "pace_order") == 0) raw_pace = val < 0 ? 0 : (val > 3 ? 3 : val);
                else if (strcmp(key, "shave_mode") == 0) raw_shave = val < 0 ? 0 : (val > 2 ? 2 : val);
                else if (strcmp(key, "reg_mode") == 0) raw_reg = val < 0 ? 0 : (val > 2 ? 2 : val);
                else if (strcmp(key, "post_mid") == 0) raw_post = val < 0 ? 0 : (val > 3 ? 3 : val);
                else if (strcmp(key, "adapt_ver") == 0) raw_adapt_ver = val;
                else if (strcmp(key, "shave2_failed") == 0) raw_shave2_failed = (val != 0);
                else if (strcmp(key, "early_crashes") == 0) raw_early_crashes = val < 0 ? 0 : (val > 99 ? 99 : val);
                else if (strcmp(key, "audio_fix_off") == 0) raw_audio_fix_off = (val != 0);
                else if (strcmp(key, "oom_adapt") == 0) raw_oom_adapt = (val != 0);
                else if (strcmp(key, "oom_fg_off") == 0) raw_oom_fg_off = (val != 0);
                else if (strcmp(key, "oom_safe_prev") == 0) raw_oom_safe_prev = val < 0 ? 0 : (val > 2 ? 2 : val);
                else if (strcmp(key, "vout_path") == 0) c->vout_path = (val != 0);
                else if (strcmp(key, "gv_conv") == 0) c->gv_conv = val < -1 ? -1 : (val > 15 ? 15 : val);
                else if (strcmp(key, "audio_fix") == 0) { c->audio_fix = val < 0 ? 0 : (val > 2 ? 2 : val); if (!is_adapt) c->audio_fix_ini = 1; }
                else if (strcmp(key, "hud_protect") == 0) c->hud_protect = val < 0 ? 0 : (val > 2 ? 2 : val);
                else if (strcmp(key, "game_vectors") == 0) c->game_vectors = (val != 0);
                else if (strcmp(key, "tile_idx") == 0) g_tile_override = val < 0 ? -1 : (val > 31 ? 31 : val);
                else if (strcmp(key, "tile_sweep") == 0) g_tile_sweep = val ? 1 : 0;
                else if (strcmp(key, "t6_bit") == 0) g_t6_bit_override = val < 0 ? -1 : (val > 31 ? 31 : val);
                else if (strcmp(key, "fps_lock") == 0) c->fps_lock = (val == 20 || val == 30 || val == 60) ? val : 0;
                else if (strcmp(key, "force_fg") == 0) c->force_fg = (val != 0);
                else if (strcmp(key, "below30") == 0) c->below30 = (val != 0);
                else if (strcmp(key, "shallow_queue") == 0) c->shallow_queue = (val != 0);
                else if (strcmp(key, "pro_try") == 0) c->pro_try = (val != 0);
                else if (strcmp(key, "fg_path") == 0) c->fg_path = (val == 1 || val == 2) ? val : 0;
                else if (strcmp(key, "dbg_mark_gen") == 0) c->dbg_mark_gen = (val != 0);
                else if (strcmp(key, "dbg_rec_shift") == 0) c->dbg_rec_shift = (val != 0);
                else if (strcmp(key, "menu_hold_ms") == 0) c->menu_hold_ms = val < 500 ? 500 : (val > 10000 ? 10000 : val);
                else if (strcmp(key, "menu_opacity") == 0) c->menu_opacity = val < 20 ? 20 : (val > 100 ? 100 : val);
                else if (strcmp(key, "overlay") == 0) c->overlay = val < 0 ? 0 : (val > 8 ? 8 : val);
                else if (strcmp(key, "menu_combo") == 0) c->menu_combo = menu_combo_sanitize((uint32_t)val);   // table only, else L3+R3
            }
        }
        if (!saved) break;
        p = eol + 1;
    }
    if (is_adapt) {
        g_adapt_early_crashes = raw_early_crashes;
        g_adapt_audio_fix_off = raw_audio_fix_off;
        // Only raised here, never cleared: a reload after save_adapt_ini dropped the key (healthy session) must not turn
        // this boot's latch off. An OOM crash later in the same session is still the second one (CUSA01967: 17 min).
        if (raw_oom_adapt) g_adapt_oom_adapt = 1;
        // the file decides: oom_fg_off_expire removes the key, the crash handler sets the flag and the key together
        g_adapt_oom_fg_off = raw_oom_fg_off;
        g_adapt_oom_safe_prev = raw_oom_fg_off ? raw_oom_safe_prev : 0;
        if (adapt_fg_forced_off()) {
            c->framegen = 0;
            c->mode = 0;
        }
#ifndef VCFG_TITLE_IS   /* host harnesses without overlay/title_families.h: the exact id */
#define VCFG_TITLE_IS(id, canon) (strcmp((id), (canon)) == 0)
#endif
        if (raw_shave2_failed > 0 && VCFG_TITLE_IS(g_title_id, "CUSA06782")) {
            if (raw_shave <= 0) raw_shave = 2;
            if (raw_reg <= 0)   raw_reg = 1;
        } else if (raw_shave2_failed > 0) {
            raw_shave = -2;
            raw_reg = 0;
        } else if (raw_shave == 2 && raw_adapt_ver < 234) {
            // Auto-rescue users stuck in the legacy v2.33 R17 shave_mode=2 boot crash loop (e.g. CUSA08809)
            raw_shave = 0;
            raw_reg = 0;
        }
    }
    if (file_manual) {
        if (raw_pace >= 0)  c->pace_order = raw_pace;
        if (raw_shave == -2) c->shave_mode = -1;
        else if (raw_shave >= 0) c->shave_mode = raw_shave;
        if (raw_reg >= 0)   c->reg_mode   = raw_reg;
        if (raw_post >= 0)  c->post_mid   = raw_post;
    } else if (raw_post == 3) {
        c->post_mid = 3;
    }
    return 1;
}

static int parse_ini_file(const char *path, fg_config_t *c, uint32_t *hash_io)
{
    return parse_ini_file_ex(path, c, hash_io, 0);
}

static int load_adapt_ini(fg_config_t *c, uint32_t *hash_io)
{
    if (!g_title_id[0] || strcmp(g_title_id, "UNKNOWN") == 0) return 0;
    fg_config_t ac;
    memset(&ac, 0, sizeof(ac));
    ac.framegen = 1;
    ac.mode = 8;
    ac.gv_conv = -1;
    char apath[96];
    snprintf(apath, sizeof(apath), LOG_DIR "/adapt-%s.ini", g_title_id);
    if (!parse_ini_file_ex(apath, &ac, hash_io, 1)) return 0;
    if (g_adapt_early_crashes >= 2 || ac.framegen == 0) {
        c->framegen = 0;
        c->mode = 0;
    }
    int s2_fail = (ac.shave_mode < 0) ? 1 : 0;
    if (ac.shave_mode < 0) {
        g_adapt_shave2_failed = 1;
        ac.shave_mode = 0;
    }
    if (ac.two_buffer && c->present_copy != 2) c->two_buffer = 1;
    if (c->present_copy == 0 && ac.present_copy > 0) c->present_copy = ac.present_copy;
    if (s2_fail && c->shave_mode == 2) {
        c->shave_mode = 0;
    } else if (!c->manual_mode && ac.shave_mode > 0) {
        c->shave_mode = ac.shave_mode;
    }
    if (!c->manual_mode && ac.reg_mode > c->reg_mode) c->reg_mode = ac.reg_mode;
    if (c->pace_order == 0 && ac.pace_order > 0) c->pace_order = ac.pace_order;
    if (c->post_mid   == 0 && ac.post_mid   > 0) c->post_mid   = ac.post_mid;
    if (ac.vout_path) c->vout_path = 1;
    if (ac.gv_conv >= 0) {
        c->gv_conv = ac.gv_conv;
        g_gv_cal_winner = ac.gv_conv;
    }
    return 1;
}

static void apply_adapt_ini(fg_config_t *c, uint32_t *hash_io)
{
    load_adapt_ini(c, hash_io);
}

static int save_adapt_ini(void)
{
    if (!g_title_id[0] || strncmp(g_title_id, "CUSA", 4) != 0) return 0;
    fg_config_t ac;
    memset(&ac, 0, sizeof(ac));
    ac.gv_conv = -1;
    load_adapt_ini(&ac, NULL);
    int prev_ec = g_adapt_early_crashes;
    int healthy = g_flips >= INJECT_AFTER_FLIPS + 600 || g_vo_submit_flips >= INJECT_AFTER_FLIPS + 600;
    if (healthy) {
        g_adapt_early_crashes = 0;
    }
    if (g_mem_hibernate_count > 0 && !g_adapt_shave2_failed) {
        if (ac.shave_mode == 0) ac.shave_mode = (g_cfg.shave_mode > 0) ? g_cfg.shave_mode : 2;
        if (ac.reg_mode == 0)   ac.reg_mode   = (g_cfg.reg_mode > 0)   ? g_cfg.reg_mode   : 1;
    }
    if (g_ngame == 2 && g_cfg.present_copy != 2) {
        ac.two_buffer = 1;
        if (g_game_idx_hi > 2 && ac.reg_mode == 0) ac.reg_mode = 1;
    }
    /* CUSA11456 family: an early (reg_mode=1) or partial-shave profile fragments
       the DM pool this family fills to the last 64 MiB at boot (field CUSA13323
       s1r1 crash). Persist only the family default 2/2, like the crash writer. */
    if (vcfg_in_family(g_title_id, "CUSA11456")) {
        if (ac.shave_mode != 0) ac.shave_mode = 2;
        if (ac.reg_mode != 0)   ac.reg_mode   = 2;
    }
    if (g_vout_fg_inited > 0 && g_injects == 0) {
        ac.vout_path = 1;
    }
    if (g_gv_cal_locked > 0 && g_gv_cal_winner >= 0) {
        ac.gv_conv = g_gv_cal_winner;
    }
    int cur_ec = g_adapt_early_crashes;
    // oom_adapt leaves the file after a healthy session (600 flips past injection), as early_crashes does, so a later
    // OOM crash is a first one again. g_adapt_oom_adapt stays set for this boot: an OOM crash later in this same session
    // (CUSA01967: 17 min) is still the second one, and the crash writer puts the key back.
    int oom_ad = (g_adapt_oom_adapt && !healthy) ? 1 : 0;
    int oom_drop = g_adapt_oom_adapt && healthy;   // the loaded file holds the key: rewrite it even if nothing else is left
    int af_off = g_adapt_audio_fix_off ? 1 : 0;   // not reset after 600 flips: a pre-shave crash is a title/console property
    // oom_fg_off: kept until oom_fg_off_expire clears it (a start with FG forced on, e.g. force_fg, can still get here)
    int oom_fgo = g_adapt_oom_fg_off ? 1 : 0, oom_sp = g_adapt_oom_safe_prev;
    if (!ac.two_buffer && !ac.shave_mode && !ac.reg_mode && !ac.pace_order &&
        !ac.post_mid && !ac.vout_path && ac.gv_conv < 0 && !cur_ec && !prev_ec && !oom_ad && !oom_drop && !af_off && !oom_fgo) {
        return 0;
    }
    uint32_t sig = 2166136261u;
    sig = fnv1a_bytes(sig, &ac.two_buffer, sizeof(ac.two_buffer));
    sig = fnv1a_bytes(sig, &ac.shave_mode, sizeof(ac.shave_mode));
    sig = fnv1a_bytes(sig, &ac.reg_mode, sizeof(ac.reg_mode));
    sig = fnv1a_bytes(sig, &ac.pace_order, sizeof(ac.pace_order));
    sig = fnv1a_bytes(sig, &ac.post_mid, sizeof(ac.post_mid));
    sig = fnv1a_bytes(sig, &ac.vout_path, sizeof(ac.vout_path));
    sig = fnv1a_bytes(sig, &ac.gv_conv, sizeof(ac.gv_conv));
    sig = fnv1a_bytes(sig, &cur_ec, sizeof(cur_ec));
    sig = fnv1a_bytes(sig, &af_off, sizeof(af_off));
    sig = fnv1a_bytes(sig, &oom_ad, sizeof(oom_ad));
    sig = fnv1a_bytes(sig, &oom_fgo, sizeof(oom_fgo));
    if (sig == g_last_adapt_sig) return 0;
    g_last_adapt_sig = sig;

    char apath[96], abuf[400];
    snprintf(apath, sizeof(apath), LOG_DIR "/adapt-%s.ini", g_title_id);
    int pos = snprintf(abuf, sizeof(abuf), "; runtime auto-healer profile for %s\nadapt_ver = 234\n", g_title_id);
    if (cur_ec > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "early_crashes = %d\n", cur_ec);
    if (cur_ec >= 2 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "framegen = 0\n");
    if (g_adapt_shave2_failed > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "shave2_failed = 1\n");
    if (af_off && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "audio_fix_off = 1\n");
    if (oom_ad && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "oom_adapt = 1\n");
    if (oom_fgo && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, ADAPT_OOM_FG_OFF_KEYS, oom_sp);
    if (ac.two_buffer > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "two_buffer = %d\n", ac.two_buffer);
    if (ac.shave_mode > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "shave_mode = %d\n", ac.shave_mode);
    if (ac.reg_mode > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "reg_mode = %d\n", ac.reg_mode);
    if (ac.pace_order > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "pace_order = %d\n", ac.pace_order);
    if (ac.post_mid > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "post_mid = %d\n", ac.post_mid);
    if (ac.vout_path > 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "vout_path = %d\n", ac.vout_path);
    if (ac.gv_conv >= 0 && pos < (int)sizeof(abuf))
        pos += snprintf(abuf + pos, sizeof(abuf) - (size_t)pos, "gv_conv = %d\n", ac.gv_conv);
    sceKernelMkdir(LOG_DIR, 0777);
    int fd = sceKernelOpen(apath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0 || pos <= 0) return 0;
    sceKernelWrite(fd, abuf, (size_t)pos);
    sceKernelClose(fd);
    STAGE("self-adapt saved %s: two_buffer=%d shave_mode=%d reg_mode=%d pace_order=%d vout_path=%d gv_conv=%d",
          apath, ac.two_buffer, ac.shave_mode, ac.reg_mode, ac.pace_order, ac.vout_path, ac.gv_conv);
    return 1;
}

// SLIM (owner, 2026-11-18): the plugin does frame generation and nothing else. The picture options that are not
// frame generation are fixed here, whatever an old config file, the launcher or the in-game menu says: no sharpening
// (RCAS), no Enhance AA, the Quality 2x preset only (no Fast pulldown, no Sharp cubic), no below-30 mode, no shallow
// queue. One place, so the passes behind them never run; their code is removed step by step after the console runs.
static void cfg_slim(fg_config_t *c)
{
    c->preset = 0;
    c->sharpness = 0;
    c->upscale = 0;
    c->below30 = 0;
    c->shallow_queue = 0;
}

// reg_early_defer_apply (this boot only): runtime reg_mode/shave_mode are forced, the user's values live in g_user_*
// and are what the menu shows and cfg_save_game_ini writes, so config-<CUSA>.ini never gets the forced ones.
static int g_reg_deferred = 0, g_user_reg_mode = 0, g_user_shave_mode = 0;
static int g_af_adapt_overridden = 0;   // audio_fix value the adapt audio_fix_off latch turned off this boot
// Adapt audio_fix_off wins over the title default, not over an audio_fix the user set in config.ini / config-<TITLE>.ini
// (c->audio_fix_ini: that value is the user's choice, kept). Applied at early load and on every cfg_apply_live (reload /
// menu save), so a config reload cannot bring the default pre-shave back this boot.
static void adapt_audio_fix_latch(fg_config_t *c)
{
    if (!g_adapt_audio_fix_off || !c->audio_fix || c->audio_fix_ini || strcmp(g_title_id, "CUSA10249") == 0 ||
        !vcfg_in_family(g_title_id, "CUSA04529"))
        return;
    if (!g_af_adapt_overridden) g_af_adapt_overridden = c->audio_fix;   // logged in plugin_load (STAGE): lg()'s stdio faults this early
    c->audio_fix = 0;
}
static void cfg_apply_live(const fg_config_t *c_in, const char *reason)
{
    fg_config_t slim = *c_in;
    cfg_slim(&slim);
    if (g_reg_deferred) {
        g_user_reg_mode = slim.reg_mode;
        g_user_shave_mode = slim.shave_mode;
        slim.reg_mode = 2;
        if (!g_adapt_shave2_failed) slim.shave_mode = 2;
    }
    if (g_is_neo > 0 && g_pro_try) {
        slim.shave_mode = 2;
        slim.reg_mode = 2;
        slim.present_copy = 2;
        slim.preset = 0;
        if (__atomic_load_n(&g_pro_try_tripped, __ATOMIC_ACQUIRE)) slim.framegen = 0;
    }
    if (g_is_neo > 0 && __atomic_load_n(&g_pro_try_tripped, __ATOMIC_ACQUIRE)) slim.framegen = 0;   // PROPATH: Pro classic too
    adapt_audio_fix_latch(&slim);
    const fg_config_t *c = &slim;
    g_cfg = *c;
    g_fg_off = !c->framegen;
    forcefg_sync_ex(c->fps_lock, -1, 1);   // FORCEFG: the player's 30 lock after the safety lines; the player's lock back when it ends
    g_opt_fast = (c->preset == 1) ? 1 : 0;
    if (c->preset == 1) { g_opt_nostr = 0; g_opt_sharp = 0; }      // Fast 60 Hz pulldown keeps straddle guard active
    else if (c->preset == 2) { g_opt_nostr = 0; g_opt_sharp = 1; } // Sharp 2x cubic C=0.75
    else { g_opt_nostr = 0; g_opt_sharp = 0; }                     // Quality 2x
    g_opt_nocf = (c->hud_protect <= 0) ? 1 : 0;
    g_hud_packed = (c->hud_protect >= 1) ? g_hud_file_packed : 0u;
    uint32_t gl = g_gv_letters_base;
    if (c->game_vectors && c->framegen && !g_detected_60fps) gl |= GVL_ON;
    else if (!(g_gv_letters_base & GVL_ON)) gl &= ~GVL_ON;
    gv_set_letters(gl);
    if (reason) {
        lg("config (%s): framegen=%d mode=%d preset=%d sharpness=%d enhance=%d hud_protect=%d game_vectors=%d fps_lock=%d overlay=%d opacity=%d%% below30=%d shallow_queue=%d force_fg=%d\n",
           reason, c->framegen, c->mode, c->preset, c->sharpness, c->upscale,
           c->hud_protect, c->game_vectors, c->fps_lock, c->overlay, c->menu_opacity, c->below30, c->shallow_queue, c->force_fg);
        if (c->dbg_mark_gen || c->dbg_rec_shift || strcmp(reason, "init") == 0 || strcmp(reason, "hot-reload") == 0)
            lg("debug rec (%s): dbg_mark_gen=%d dbg_rec_shift=%d\n", reason, c->dbg_mark_gen, c->dbg_rec_shift);
        opt_log_effective(reason);
    }
}

static int read_mode_raw(void)
{
    init_title_id();
    fg_config_t c;
    cfg_defaults(&c);
    int have = 0;
    int fd = sceKernelOpen(LOG_DIR "/inject", 0 /*O_RDONLY*/, 0);
    if (fd >= 0) {
        char ch = 0;
        long n = (long)sceKernelRead(fd, &ch, 1);
        sceKernelClose(fd);
        if (n == 1 && ch >= '0' && ch <= '8') { c.mode = ch - '0'; have = 1; }
    }
    if (parse_ini_file(LOG_DIR "/config.ini", &c, NULL)) have = 1;
    if (g_title_id[0] && strcmp(g_title_id, "UNKNOWN") != 0) {
        char gpath[96];
        snprintf(gpath, sizeof(gpath), LOG_DIR "/config-%s.ini", g_title_id);
        if (parse_ini_file(gpath, &c, NULL)) have = 1;
    }
    load_adapt_ini(&c, NULL);
    if (!c.framegen || g_adapt_early_crashes >= 2) return 0;
    return have ? c.mode : 8;
}
// two_buffer / present_copy in config.ini / config-<TITLE>.ini: read once at start,
// decides whether the virtual flip queue and present-copy buffer extension are enabled.
static int read_present_copy_raw(void)
{
    fg_config_t c;
    cfg_defaults(&c);
    parse_ini_file(LOG_DIR "/config.ini", &c, NULL);
    if (g_title_id[0] && strcmp(g_title_id, "UNKNOWN") != 0) {
        char gpath[96];
        snprintf(gpath, sizeof(gpath), LOG_DIR "/config-%s.ini", g_title_id);
        parse_ini_file(gpath, &c, NULL);
    }
    load_adapt_ini(&c, NULL);
    return c.present_copy; // 0 = Auto, 1 = 2-Buffer (Force On), 2 = Standard (Force Off)
}
static int read_two_buffer_raw(void)
{
    fg_config_t c;
    cfg_defaults(&c);
    parse_ini_file(LOG_DIR "/config.ini", &c, NULL);
    if (g_title_id[0] && strcmp(g_title_id, "UNKNOWN") != 0) {
        char gpath[96];
        snprintf(gpath, sizeof(gpath), LOG_DIR "/config-%s.ini", g_title_id);
        parse_ini_file(gpath, &c, NULL);
    }
    load_adapt_ini(&c, NULL);
    if (c.present_copy == 2) return 0;   // STANDARD buffer mode forced: no virtual queue
    if (c.present_copy == 1 || c.two_buffer) return 1;
    if (vcfg_in_family(g_title_id, "CUSA17419") || vcfg_in_family(g_title_id, "CUSA05571") ||
        vcfg_in_family(g_title_id, "CUSA08809") || vcfg_in_family(g_title_id, "CUSA14209") ||
        vcfg_in_family(g_title_id, "CUSA36375") || vcfg_in_family(g_title_id, "CUSA08519") ||
        vcfg_in_family(g_title_id, "CUSA01015") ||
        vcfg_in_family(g_title_id, "CUSA15778") || vcfg_in_family(g_title_id, "CUSA00083") ||
        vcfg_in_family(g_title_id, "CUSA02299")) return 1;
    return 0;
}

// C1 (beta18 field logs: CUSA16596 / CUSA11456 / CUSA11454 / CUSA00917 on a Pro lost one launch after each update):
// a classic-<TITLE>.auto whose reason is the Pro frame itself (CANVAS RES: 1440p / 4K buffers, CANVAS NEO) gives the
// same answer under any version as long as the console is still in Pro mode, so an upgrade keeps it - only when the
// memo was written with neo=1 and this start is neo=1 too (the version check runs in plugin_load, before any frame:
// the console state is the one fact known here). HDR PQ and FORMAT follow the player's display settings (HDR on/off),
// and a base-PS4 memo follows its output resolution: those still retry the canvas once per update, as before C1, so a
// memo is never kept for good after the setting changed. Memory and GPU reasons (CANVAS LOWMEM, CANVAS GPU BUSY,
// SCANOUT_SHARE BOOT FAIL, late60 ...) always retry. When the canvas learns Pro frames, drop the reason from the list.
static int classic_memo_keeps_on_upgrade(const char *line, int neo)
{
    static const char *const keep[] = { "CANVAS RES ", "CANVAS NEO " };
    if (!line || neo <= 0) return 0;
    const char *t = strstr(line, " neo=1");   // classic_memo_write ends the line with " neo=%d"
    if (!t || (t[6] != 0 && t[6] != '\n' && t[6] != '\r')) return 0;
    for (size_t i = 0; i < sizeof(keep) / sizeof(keep[0]); i++)
        if (strncmp(line, keep[i], strlen(keep[i])) == 0) return 1;
    return 0;
}

// The other end of C1: a Pro CANVAS RES memo is kept across updates, so a Pro player who moved the output from 4K to
// 1080p would stay on classic for good. 1 when the memo is a Pro "CANVAS RES ... <W>x<H> neo=1" line, this start is
// neo=1 and its frame is the 1920x1080 the canvas takes, at a size other than the memo's: the memo is stale. Another
// non-1080p size gives CANVAS RES again (one launch lost for nothing), so that memo stays.
static int classic_memo_res_stale(const char *line, int neo, uint32_t w, uint32_t h)
{
    if (!line || neo <= 0 || w != 1920u || h != 1080u || strncmp(line, "CANVAS RES ", 11) != 0) return 0;
    const char *t = strstr(line, " neo=1");
    if (!t || (t[6] != 0 && t[6] != '\n' && t[6] != '\r')) return 0;
    const char *b = t;
    while (b > line && b[-1] != ' ') b--;
    unsigned mw = 0, mh = 0;
    char x = 0;
    if (b == t || sscanf(b, "%u%c%u", &mw, &x, &mh) != 3 || x != 'x' || !mw || !mh) return 0;
    return mw != w || mh != h;
}

// Clear stale adapt-<TITLE>.ini / safe-<TITLE>.state / safe-<TITLE>.boot when the plugin version changes so games
// that hit a boot issue on an older version automatically get a clean run under the new version.
static void check_title_version_upgrade(void)
{
    if (!g_title_id[0] || strncmp(g_title_id, "CUSA", 4) != 0) return;
    char vpath[96], buf[32] = {0};
    snprintf(vpath, sizeof(vpath), LOG_DIR "/vcfg_ver_%s", g_title_id);
    int fd = sceKernelOpen(vpath, 0 /*O_RDONLY*/, 0);
    if (fd >= 0) {
        long n = (long)sceKernelRead(fd, buf, sizeof(buf) - 1);
        sceKernelClose(fd);
        if (n > 0) {
            while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) buf[--n] = 0;
            if (strcmp(buf, VCFG_TRACE_VERSION) == 0) return;
        }
    }
    char p[96];
    snprintf(p, sizeof(p), LOG_DIR "/adapt-%s.ini", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/safe-%s.state", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/safe-%s.boot", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/safe-%s.txt", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/tile_%s", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/state-%s.ini", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/cut_blocks_%s", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/postfix_%s", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/postfix_split_%s", g_title_id);
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/gridmix_%s", g_title_id);
    sceKernelUnlink(p);
    {   // auto canvas memo: a new version retries canvas, unless the reason does not depend on the version (C1)
        snprintf(p, sizeof(p), LOG_DIR "/classic-%s.auto", g_title_id);
        char mb[192] = {0};   // the whole line: the reason first, " neo=%d" last
        int mfd = sceKernelOpen(p, 0 /*O_RDONLY*/, 0);
        long mn = -1;
        if (mfd >= 0) { mn = (long)sceKernelRead(mfd, mb, sizeof(mb) - 1); sceKernelClose(mfd); }
        if (!(mn > 0 && classic_memo_keeps_on_upgrade(mb, g_is_neo))) sceKernelUnlink(p);
    }
    snprintf(p, sizeof(p), LOG_DIR "/late60-%s.strike", g_title_id);   // late60 crash guard: a new version retries
    sceKernelUnlink(p);
    snprintf(p, sizeof(p), LOG_DIR "/camvec-%s.strike", g_title_id);   // CAMPUB crash guard: a new version retries
    sceKernelUnlink(p);
    {   // GOVBUSY3: a .nopool written by the busy-skip rule ("CANVAS GPU BUSY") retries the canvas on a new version;
        // a .nopool of a memory refusal stays until it is deleted (unchanged)
        snprintf(p, sizeof(p), LOG_DIR "/netpool-%s.nopool", g_title_id);
        char nb[32] = {0};
        int nfd = sceKernelOpen(p, 0 /*O_RDONLY*/, 0);
        if (nfd >= 0) {
            long nn = (long)sceKernelRead(nfd, nb, sizeof(nb) - 1);
            sceKernelClose(nfd);
            if (nn > 0 && gbm_nopool_expires(nb)) sceKernelUnlink(p);
        }
    }
    // the novec note of 2.37-auto18 test builds (removed: the 2.36 canvas tier replaced it): a stale note is deleted
    snprintf(p, sizeof(p), LOG_DIR "/novec-%s.txt", g_title_id);
    sceKernelUnlink(p);
    if (g_is_neo > 0) {
        snprintf(p, sizeof(p), LOG_DIR "/pro_try-%s.strike", g_title_id); // pro_try watchdog strike: cleared on version upgrade
        sceKernelUnlink(p);
        snprintf(p, sizeof(p), LOG_DIR "/pro_cls-%s.strike", g_title_id); // PROPATH: the classic strike too
        sceKernelUnlink(p);
    }
    // If config-<TITLE>.ini has manual_mode=1 saved from an older version's 05 DEV Advisor after a crash on that old
    // version, reset manual_mode to 0 so the new plugin version uses its clean verified defaults while preserving all
    // user visual preferences (framegen, preset, sharpness, enhance, overlay, menu_combo).
    snprintf(p, sizeof(p), LOG_DIR "/config-%s.ini", g_title_id);
    int cfd = sceKernelOpen(p, 0 /*O_RDONLY*/, 0);
    if (cfd >= 0) {
        static char cbuf[1024];
        long cn = (long)sceKernelRead(cfd, cbuf, sizeof(cbuf) - 1);
        sceKernelClose(cfd);
        if (cn > 0) {
            cbuf[cn] = 0;
            char *m1 = strstr(cbuf, "manual_mode=1");
            if (!m1) m1 = strstr(cbuf, "manual_mode = 1");
            if (m1) {
                char *eq = strchr(m1, '1');
                if (eq) *eq = '0';
                int wcf = sceKernelOpen(p, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
                if (wcf >= 0) {
                    sceKernelWrite(wcf, cbuf, (size_t)cn);
                    sceKernelClose(wcf);
                }
            }
        }
    }
    sceKernelMkdir(LOG_DIR, 0777);
    int wfd = sceKernelOpen(vpath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (wfd >= 0) {
        sceKernelWrite(wfd, VCFG_TRACE_VERSION "\n", strlen(VCFG_TRACE_VERSION) + 1);
        sceKernelClose(wfd);
    }
}

// The preset the game starts with (config.ini / config-<TITLE>.ini / adapt), for s14_decide only. g_cfg.preset itself
// stays at its static value until the first cfg_apply_live ("init"), as in v2.35: every other reader of it before then
// (flip hooks, boot STAGE lines) keeps today's behaviour.
static int g_boot_preset = 0;
static void load_early_adapt_cfg(void)
{
    fg_config_t c;
    cfg_defaults(&c);
    parse_ini_file(LOG_DIR "/config.ini", &c, NULL);
    if (g_title_id[0] && strcmp(g_title_id, "UNKNOWN") != 0) {
        char gpath[96];
        snprintf(gpath, sizeof(gpath), LOG_DIR "/config-%s.ini", g_title_id);
        parse_ini_file(gpath, &c, NULL);
    }
    apply_adapt_ini(&c, NULL);
    g_cfg.framegen     = c.framegen;
    g_cfg.mode         = c.mode;
    g_cfg.fps_lock     = c.fps_lock;   // FORCEFG: forced by forcefg_sync below, as cfg_apply_live
    g_cfg.force_fg     = c.force_fg;
    g_cfg.present_copy = c.present_copy;
    g_cfg.manual_mode  = c.manual_mode;
    g_cfg.two_buffer   = c.two_buffer;
    g_cfg.pace_order   = c.pace_order;
    g_cfg.shave_mode   = c.shave_mode;
    g_cfg.reg_mode     = c.reg_mode;
    g_cfg.post_mid     = c.post_mid;
    g_cfg.vout_path    = c.vout_path;
    g_cfg.gv_conv      = c.gv_conv;
    adapt_audio_fix_latch(&c);
    g_cfg.audio_fix    = c.audio_fix;
    g_cfg.audio_fix_ini = c.audio_fix_ini;   // the menu can open before cfg_reload_from_disk(1) (pad hook): its Apply keeps the user's value
    g_cfg.below30      = 0;   // SLIM (cfg_slim): no below-30 mode, whatever the file says
    g_cfg.shallow_queue = 0;   // SLIM (cfg_slim): no shallow queue, whatever the file says
    g_cfg.dbg_mark_gen  = c.dbg_mark_gen;
    g_cfg.dbg_rec_shift = c.dbg_rec_shift;
    g_cfg.pro_try       = c.pro_try;
    g_cfg.fg_path       = c.fg_path;
    g_boot_preset      = 0;   // SLIM (cfg_slim): Quality only; an old 'preset = 1' no longer makes shave14 keep 16 MiB (second review, B)
    g_fg_off           = !c.framegen;
    forcefg_sync_boot(c.fps_lock, -1);
}

// CUSA11456 family: after RegisterBuffers the game takes 0x46000000 + 0x7400000 and then 0x4000000 (after giving back
// its 0x800000 top pair) as one contiguous run up to the top of the pool. Field CUSA13323, dm=0x13ca00000: with 2/2
// (27F6A5) the largest free block at that point is exactly 0x50c00000 and the 0x4000000 retry lands at 0x138a00000,
// ending at the pool top; with s1r1 (184C6D) our 0x800000 display buffers sat at 0xeb600000, pushed the run up by
// 0x800000 and both 0x4000000 allocations failed (released later, they only left a separate hole). 0x50c00000 rounded
// up with ~52 MB margin: too high only defers a boot needlessly, too low brings the crash back.
#define FAMILY_POST_REG_DM 0x54000000u
// Early display buffers would not leave the family its post-RegisterBuffers run: defer them for this boot.
static int reg_early_must_defer(size_t mbufs_total, size_t *free_out, size_t *need_out)
{
    if (!vcfg_in_family(g_title_id, "CUSA11456")) return 0;
    if (canvas_release_blocked()) {   // the early releases would be skipped silently: keep the old path
        lg("reg early defer skipped: canvas release blocked\n");
        return 0;
    }
    size_t fr = dm_avail(0x200000), need = mbufs_total + FAMILY_POST_REG_DM;
    *free_out = fr;
    *need_out = need;
    return fr < need;
}
// This boot only (never written to config-*.ini): the late path as reg_mode=2, shave_mode=2 so FG still gets its
// memory, unless shave_mode=2 was rolled back (shave2_failed): then the user's shave stays.
// Safe to release here: this runs inside the game's first RegisterBuffers, before any flip or GPU submit by the
// plugin (the same condition safe_try_activate relies on).
static void reg_early_defer_apply(void)
{
    g_user_reg_mode = g_cfg.reg_mode;
    g_user_shave_mode = g_cfg.shave_mode;
    g_reg_deferred = 1;
    g_cfg.reg_mode = 2;
    if (!g_adapt_shave2_failed) g_cfg.shave_mode = 2;
    release_early_mem();
    release_early_work();
    release_early_gpu();
}

static void *alloc_mbufs(size_t total)
{
    long phys = 0; void *addr = NULL;
    size_t range = sceKernelGetDirectMemorySize();
    long top_e = (long)(range & ~(size_t)0x1FFFFFu);
    long top_s = (top_e > (long)total) ? (top_e - (long)total) : 0L;
    g_own_alloc++;
    int r = (top_s > 0) ? sceKernelAllocateDirectMemory(top_s, top_e, total, 0x200000, 3 /*WC_GARLIC*/, &phys) : -1;
    if (r != 0)
        r = sceKernelAllocateDirectMemory(0, (long)range, total, 0x200000, 3 /*WC_GARLIC*/, &phys);
    if (r != 0) {
        g_own_alloc--;
        size_t av = dm_avail(0x200000);
        lg("mbufs: AllocateDirectMemory = 0x%08x (len 0x%zx align 0x200000 type 3 range 0..0x%zx, largest free 0x%zx)\n",
           (unsigned)r, total, range, av);
        STAGE("mbufs allocate FAILED: len=0x%zx align=0x200000 type=3 range=0..0x%zx r=0x%08x largest free=0x%zx",
              total, range, (unsigned)r, av);
        return NULL;
    }
    r = sceKernelMapDirectMemory(&addr, total, 0x33, 0, phys, 0x200000);
    if (r != 0 || !addr) {
        sceKernelReleaseDirectMemory(phys, total);
        g_own_alloc--;
        lg("mbufs: MapDirectMemory = 0x%08x (len 0x%zx phys 0x%lx)\n", (unsigned)r, total, phys);
        STAGE("mbufs map FAILED: len=0x%zx phys=0x%lx r=0x%08x", total, phys, (unsigned)r);
        return NULL;
    }
    g_own_alloc--;
    STAGE("mbufs ok: len=0x%zx phys=0x%lx va=%p", total, phys, addr);
    memset(addr, 0, total);
    if (!g_pre_mem) {
        g_pre_mem = addr;
        g_pre_size = total;
        g_pre_mem_phys = phys;
    }
    return addr;
}

// End of the game's own display indices (its groups), never reaching into ours.
static uint32_t game_idx_end(void)
{
    int e = g_game_idx_hi > g_ngame ? g_game_idx_hi : g_ngame;
    if (g_mbuf_state == 1 && g_mbase >= g_ngame && e > g_mbase) e = g_mbase;
    return (uint32_t)e;
}

/* scanout_share core */
// scanout_share (/data/bb_probe/scanout_share: on without the file, "0" in it = off): a canvas start takes the 2.36
// display reserve in plugin_load, before the game's arenas: one 8 MB 2 MB-aligned WC_GARLIC DirectMemory block, the top
// of the pool first (plugin_load "early display memory try 3", the size 2.36 takes on CUSA10249 / stream_3buf titles),
// ONLY when /data/bb_probe/scanout-<title>.early exists. That memo is learned: a canvas start whose frame-120 set-up had
// the whole canvas in the netpool and was refused CANVAS LOWMEM only for the scanout (np_fit none / pool scanout refused
// 0x80290013) writes it instead of classic-<title>.auto and .nopool. A reserved start that is refused again, or that
// does not reach frame 120, deletes it and leaves classic-<title>.auto (+ .nopool) as before scanout_share.
// At frame 120 the netpool fit then sees a display reserve (have_reserve): game DirectMemory only for control + base,
// the scanout is ours and in game memory (VideoOut refuses a pool scanout, 0x80290013), no pool scanout is tried.
// Not taken: flag off, not canvas, netpool not armed, bench, a reserve already held, the 2.36 late-alloc profiles
// (shave_mode 2, or 1 with reg_mode 2: claim_late_pre_mem_8mb is their reserve), or the previous start did not reach
// frame 120 (boot marker). The 2.36 boot valves give the block back to the game when its own allocation fails.
#define SS_RESERVE 0x800000u
#define SS_FILE "/data/bb_probe/scanout_share"
static int ss_flag_text(const char *t)   // the file's text: on unless its first non-blank character is '0'; NULL = no file
{
    if (!t) return 1;
    while (*t == ' ' || *t == '\t' || *t == '\r' || *t == '\n') t++;
    return *t != '0';
}
// GOVDEPTH / OOMADAPT boot flags, read once in plugin_load: the file's text decides (ss_flag_text); no file = absent
static int boot_flag_read(const char *path, int absent)
{
    char t[8] = {0};
    int fd = sceKernelOpen(path, 0, 0);
    if (fd < 0) return absent;
    long n = (long)sceKernelRead(fd, t, sizeof(t) - 1u);
    sceKernelClose(fd);
    return ss_flag_text(n > 0 ? t : "");
}
// GOVDEPTH: 1 when the file exists and its text is on
static int boot_flag_on(const char *path) { return boot_flag_read(path, 0); }
// FLAGLINE: one boot line for each of the nine flag files below (np720, np_slim, avail_need, ring_auto, ring_prefer,
// classic_lean, gov_depth, oom_adapt, scan_tail) that is present in LOG_DIR; other flag files get no line. Written once
// in plugin_load (flags_note), so a run shows the flag was read even when its rung never runs (np720, avail_need and ring_* print their own line only when used). Only
// a log line: each flag keeps its own reader and its own rule for the text ("0" = off for gov_depth / oom_adapt;
// oom_adapt is on without a file as well).
static const char *const k_boot_flags[] = {"np720", "np_slim", "avail_need", "ring_auto", "ring_prefer",
                                           "classic_lean", "gov_depth", "oom_adapt", "scan_tail"};
// "FLAG <name>=<value> read": value = the file's first line without the blanks around it (at most 15 characters, a
// non-printable one as '?'), "(empty)" when there is none; t holds n bytes (n <= 0: an empty file or a failed read)
static int flag_line_fmt(char *out, size_t cap, const char *name, const char *t, long n)
{
    char v[16];
    size_t k = 0;
    long i = 0, e = 0;
    while (i < n && (t[i] == ' ' || t[i] == '\t' || t[i] == '\r' || t[i] == '\n')) i++;
    while (i + e < n && t[i + e] != '\r' && t[i + e] != '\n') e++;
    while (e > 0 && (t[i + e - 1] == ' ' || t[i + e - 1] == '\t')) e--;
    for (; e > 0 && k < sizeof(v) - 1u; i++, e--)
        v[k++] = (t[i] >= 0x20 && t[i] < 0x7f) ? t[i] : '?';
    v[k] = 0;
    return snprintf(out, cap, "FLAG %s=%s read", name, k ? v : "(empty)");
}
static void flags_note(void)
{
    for (size_t i = 0; i < sizeof(k_boot_flags) / sizeof(k_boot_flags[0]); i++) {
        char path[64], t[32], line[64];
        snprintf(path, sizeof(path), LOG_DIR "/%s", k_boot_flags[i]);
        int fd = sceKernelOpen(path, 0, 0);
        if (fd < 0) continue;
        long n = (long)sceKernelRead(fd, t, sizeof(t));
        sceKernelClose(fd);
        flag_line_fmt(line, sizeof(line), k_boot_flags[i], t, n);
        STAGE("%s", line);
    }
}
static int ss_want(int flag, int canvas, int np_on, int bench, int shave_mode, int reg_mode, int prev_fail, int have_pre)
{
    if (!flag || !canvas || !np_on || bench || prev_fail || have_pre) return 0;
    if (shave_mode == 2 || (shave_mode == 1 && reg_mode == 2)) return 0;
    return 1;
}
#define SS_MEMO_STEPS 1   /* scanout-<title>.early lifecycle (SCANOUT-b) */
enum { SS_NONE = 0, SS_TAKE, SS_DROP_CLASSIC, SS_WRITE_EARLY, SS_DROP };
/* plugin_load: memo = scanout-<title>.early exists, prev_fail = the previous start did not reach frame 120 */
static int ss_boot_step(int enabled, int memo, int prev_fail)
{
    if (!enabled || !memo) return SS_NONE;
    return prev_fail ? SS_DROP_CLASSIC : SS_TAKE;
}
/* frame-120 refusal: memo_boot = this start had the memo, scan_short = only the scanout was missing, lowmem = the
   refusal is CANVAS LOWMEM */
static int ss_refuse_step(int enabled, int canvas, int memo_boot, int scan_short, int lowmem)
{
    if (!enabled || !canvas) return SS_NONE;
    if (memo_boot) return SS_DROP;
    return scan_short && lowmem ? SS_WRITE_EARLY : SS_NONE;
}
/* plugin_load, SS_DROP_CLASSIC: 1 = demote (classic memo + .nopool). crash = the previous start left a fresh
   crash-<title>.txt; miss = scanout-<title>.miss exists: an earlier reserved start already ended before frame 120
   without one. A silent end looks like a user quit, so the first one only drops .early and leaves .miss; the second in
   a row demotes as a crash does (else the title loops .early -> silent end -> safe state 2, passive, never classic). */
static int ss_boot_demote(int crash, int miss) { return crash || miss; }
/* SS_WRITE_EARLY: 1 = do not write .early, the 8 MB reserve cannot be taken. measured = plugin_load read the free
   DirectMemory (largest 2 MB aligned block, load_free_2m) of this start; below SS_RESERVE the next start's plugin_load
   reserve fails as well (field 7c34ebc4 CUSA35016 / CUSA07211: r=0x80020023, free 2M 0x0 at plugin_load), so the
   refusal goes to the classic memo / .nopool at once instead of one wasted launch (beta19 triage K2). */
/* end scanout_share core */
static int ss_early_hopeless(int measured, size_t load_free_2m) { return measured && load_free_2m < SS_RESERVE; }
// plugin_load's free DirectMemory counts as measured only when the query answered: 0 (a size) or 0x8002000c (ENOMEM:
// no free 2 MB range, so 0 bytes is the real answer). Any other error is "not measured" (ss_early_hopeless: as before).
static int ss_load_measured(int32_t rc) { return rc == 0 || rc == (int32_t)0x8002000cu; }
static int ss_flag_read(void)
{
    char w[16];
    int fd = sceKernelOpen(SS_FILE, 0, 0);
    if (fd < 0) return ss_flag_text(NULL);
    long n = (long)sceKernelRead(fd, w, sizeof(w) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    w[n] = 0;
    return ss_flag_text(w);
}
// classic_lean (/data/bb_probe/classic_lean, any content; absent = off): classic takes at most one mid buffer (the
// stream_3buf / CUSA11456 families already do; not with present copy, at RegisterBuffers and in the late
// safe_try_activate) and, on a base PS4 only, the 8 MB early display reserve instead of 32 MB. Read once in
// plugin_load, before the early reserve.
static int g_classic_lean = 0;
static int classic_lean_read(void)
{
    int fd = sceKernelOpen(LOG_DIR "/classic_lean", 0, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}
static void ss_memo_path(char *p, size_t n) { snprintf(p, n, LOG_DIR "/scanout-%s.early", g_title_id); }
static int ss_memo_read(void)
{
    char p[64];
    ss_memo_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}
static void ss_memo_write(const char *line)
{
    char p[64];
    ss_memo_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0x601, 0666);
    if (fd < 0) return;
    sceKernelWrite(fd, line, strlen(line));
    sceKernelClose(fd);
}
static void ss_memo_drop(void)
{
    char p[64];
    ss_memo_path(p, sizeof(p));
    sceKernelUnlink(p);
}
/* scanout-<title>.miss (ss_boot_demote): left by the first silent end of a reserved start; removed when a later start
   (any, not only a reserved one; not the start that wrote it) reaches frame 120, at SS_DROP and when the demotion is
   written */
static void ss_miss_path(char *p, size_t n) { snprintf(p, n, LOG_DIR "/scanout-%s.miss", g_title_id); }
static int ss_miss_read(void)
{
    char p[64];
    ss_miss_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}
static void ss_miss_write(void)
{
    static const char line[] = "the reserved start did not reach frame 120, no crash report\n";
    char p[64];
    ss_miss_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0x601, 0666);
    if (fd < 0) return;
    sceKernelWrite(fd, line, sizeof(line) - 1u);
    sceKernelClose(fd);
}
static void ss_miss_drop(void)
{
    char p[64];
    ss_miss_path(p, sizeof(p));
    sceKernelUnlink(p);
}
/* plugin_load, SS_DROP_CLASSIC: 1 = the previous start left crash-<title>.txt (crash_sig_handler writes it, an early
   start that reaches frame 120 rotates it to crash-<title>.prev.txt). A start that only did not reach frame 120 (user quit, no crash) has none.
   The file is only moved away on that frame-120 path, so one from an OLDER start can survive: it counts only when it is
   not older than safe-<title>.boot, which the previous start wrote in plugin_load before any crash could happen
   (mtime taken before safe_marker(2); unknown mtime -> presence alone, as before). */
static int ss_crash_is_fresh(int64_t c_sec, int64_t c_nsec, int64_t b_sec, int64_t b_nsec)
{
    if (b_sec < 0) return 1;
    return c_sec > b_sec || (c_sec == b_sec && c_nsec >= b_nsec);
}
static int ss_prev_crash_read(void)
{
    char p[64];
    snprintf(p, sizeof(p), LOG_DIR "/crash-%s.txt", g_title_id);
    OrbisKernelStat st;
    memset(&st, 0, sizeof(st));
    if (sceKernelStat(p, &st) != 0) return 0;
    return ss_crash_is_fresh((int64_t)st.st_mtim.tv_sec, (int64_t)st.st_mtim.tv_nsec, g_ss_prev_boot_sec,
                             g_ss_prev_boot_nsec);
}
/* safe_refuse / ladder_memo_classic_step4, once per launch: 1 = scanout-<title>.early written (no classic memo, no
   .nopool for this refusal) */
static int ss_on_refuse(const char *why)
{
    if (g_ss_refused >= 0) return g_ss_refused;
    g_ss_refused = 0;
    int lowmem = why && strstr(why, "LOWMEM") != NULL;
    int st = ss_refuse_step(g_ss_enabled, g_canvas_mode, g_ss_memo_boot, g_ss_scan_short, lowmem);
    if (st == SS_WRITE_EARLY && ss_early_hopeless(g_ss_load_measured, g_ss_load_free_2m)) {
        STAGE("scanout_share: frame %u refused %s only for the scanout, but free DirectMemory at plugin_load was 2M 0x%zx "
              "< the 0x%x reserve -> no " LOG_DIR "/scanout-%s.early (the reserve cannot be taken), classic memo / .nopool "
              "as before", g_flips, why, g_ss_load_free_2m, SS_RESERVE, g_title_id);
        return g_ss_refused;
    }
    if (st == SS_DROP) {
        ss_memo_drop();
        ss_miss_drop();   // decided at frame 120: no silent end of this reserved start to count
        STAGE("scanout_share: the reserved start was refused at frame %u (%s, reserve %s) -> " LOG_DIR "/scanout-%s.early "
              "deleted, classic memo / .nopool as before", g_flips, why ? why : "?",
              g_ss_held ? "held" : "not taken or given back", g_title_id);
    } else if (st == SS_WRITE_EARLY) {
        char line[128];
        snprintf(line, sizeof(line), "%s: the pool held the canvas, the scanout did not fit (free 64K 0x%zx 2M 0x%zx)\n",
                 why, dm_avail(0x10000u), dm_avail(0x200000u));
        ss_memo_write(line);
        g_ss_refused = 1;
        STAGE("scanout_share: frame %u refused %s only for the scanout (the pool held every group) -> wrote " LOG_DIR
              "/scanout-%s.early: the next start takes the 8 MB display reserve in plugin_load; no classic memo, no "
              ".nopool this time", g_flips, why, g_title_id);
    } else if (g_ss_enabled && g_canvas_mode) {
        STAGE("scanout_share: frame %u refusal %s is not a scanout shortfall (pool held every group %d) -> nothing to learn",
              g_flips, why ? why : "?", g_ss_scan_short);
    }
    return g_ss_refused;
}
static void ss_take_reserve(void)
{
    size_t dm_sz = sceKernelGetDirectMemorySize();
    long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
    long hi_s = top_e > (long)SS_RESERVE ? (top_e - (long)SS_RESERVE) : 0;
    for (int hi = (hi_s > 0 ? 1 : 0); hi >= 0 && !g_pre_mem; hi--) {
        long phys = 0; void *addr = NULL;
        long s = hi ? hi_s : 0;
        long e = hi ? top_e : (long)dm_sz;
        g_own_alloc++;
        int r = sceKernelAllocateDirectMemory(s, e, SS_RESERVE, 0x200000, 3 /*WC_GARLIC*/, &phys);
        if (r == 0) {
            r = sceKernelMapDirectMemory(&addr, SS_RESERVE, 0x33, 0, phys, 0x200000);
            if (r != 0 || !addr) sceKernelReleaseDirectMemory(phys, SS_RESERVE);
        }
        g_own_alloc--;
        if (r == 0 && addr) {
            memset(addr, 0, SS_RESERVE);
            g_pre_mem = addr;
            g_pre_size = SS_RESERVE;
            g_pre_mem_phys = phys;
            g_ss_held = 1;
        }
        STAGE("scanout_share: early display reserve (%s): len=0x%x align=0x200000 type=3 range=0x%lx..0x%lx r=0x%08x "
              "phys=0x%lx%s; free DirectMemory after: 64K 0x%zx 2M 0x%zx", hi ? "top" : "full", SS_RESERVE, s, e,
              (unsigned)r, g_pre_mem ? phys : 0L, g_pre_mem ? " ok" : "", dm_avail(0x10000u), dm_avail(0x200000u));
    }
}

static int mbufs_ready(uint32_t handle)
{
    (void)handle;
#ifdef VCFG_NP_STATE_DEFINED
    if (g_mbuf_state == 1 && !g_pre_mem && !g_np_mem) {   // poolbig: a scanout in the pool is not g_pre_mem
#else
    if (g_mbuf_state == 1 && !g_pre_mem) {
#endif
        g_mbuf_state = -1;
        g_pcopy_avail = (g_pbuf != NULL) ? 1 : 0;
        g_pcopy_on = 0;
        return 0;
    }
    return g_mbuf_state == 1;
}

static size_t safe_surface_stride(void);
static void on_register_buffers_2buf(int count, size_t surf_sz)
{
    if (g_canvas_mode) {
        canvas_invalidate();
        g_runtime_2buf = count == 2;
        g_pcopy_avail = g_pcopy_on = g_vq_on = 0;
        return;
    }
    g_flip_ring_cnt = 0;
    g_pbuf_valid = 0;
    g_pbuf_last_seq = 0;
    g_pbuf_prev_va = 0;
    g_t_prev_half16 = 0;
    g_pcopy_dst_half16 = 0;
    g_pcopy_ycocg_mode = 0;
    if (count >= 2 && (g_mbuf_state >= 0 || g_pre_mem != NULL || g_pre_size > 0) && (count == 2 || g_cfg.present_copy == 1 || g_cfg.two_buffer == 1)) {
        if (count == 2) g_runtime_2buf = 1;
        if (g_cfg.present_copy != 2) {
            if (count == 2 || g_cfg.two_buffer == 1) g_vq_on = 1;
            if (!g_pcopy_avail || g_pcopy_k < 2) {
                if (alloc_pbuf_history(surf_sz)) {
                    g_pcopy_avail = 1;
                }
            }
        }
        STAGE("2-buffer setup at RegisterBuffers (count=%d): runtime_2buf=%d vq_on=%d pcopy_avail=%d pbuf=%p (sz=0x%zx ycocg=%d)",
              count, g_runtime_2buf, g_vq_on, g_pcopy_avail, g_pbuf, g_pbuf_sz, g_pbuf_ycocg);
    } else {
        g_runtime_2buf = 0;
        g_vq_on = 0;
        if (g_pbuf) release_pbuf();
    }
}

static void on_flip_2buf_track(uint32_t idx)
{
    g_flip_ring_hist[g_flip_ring_cnt & 7u] = idx;
    g_flip_ring_cnt++;
    if (g_flip_ring_cnt >= 6u) {
        uint32_t b0 = g_flip_ring_hist[(g_flip_ring_cnt - 1u) & 7u];
        uint32_t b1 = 0xFFFFFFFFu;
        int only_two = 1;
        for (uint32_t k = 1; k < 6u; k++) {
            uint32_t v = g_flip_ring_hist[(g_flip_ring_cnt - 1u - k) & 7u];
            if (v == b0) continue;
            if (b1 == 0xFFFFFFFFu) { b1 = v; continue; }
            if (v != b1) { only_two = 0; break; }
        }
        if (only_two && b1 != 0xFFFFFFFFu && b0 != b1) {
            if (!g_runtime_2buf) {
                g_runtime_2buf = 1;
                if (!g_canvas_mode && g_cfg.present_copy != 2 && (g_mbuf_state >= 0 || g_pre_mem != NULL || g_pre_size > 0)) {
                    g_vq_on = 1;
                    if (!g_pbuf && (!g_pcopy_avail || g_pcopy_k < 2)) {
                        if (alloc_pbuf_history(safe_surface_stride())) {
                            g_pcopy_avail = 1;
                        }
                    }
                }
                pyr_cache_invalidate();
                STAGE("2-buffer flip ring detected at runtime (indices %u,%u): vq_on=%d pcopy_avail=%d pbuf=%p (sz=0x%zx ycocg=%d)",
                      b0, b1, g_vq_on, g_pcopy_avail, g_pbuf, g_pbuf_sz, g_pbuf_ycocg);
            }
        } else if (g_runtime_2buf && g_ngame > 2 && g_cfg.two_buffer == 0 && g_cfg.present_copy != 1) {
            g_runtime_2buf = 0;
            g_vq_on = 0;
            g_pbuf_valid = 0;
            g_pbuf_prev_va = 0;
            pyr_cache_invalidate();
        }
    }
    if (!g_canvas_mode && (g_mbuf_state >= 0 || g_pre_mem != NULL || g_pre_size > 0) && (g_ngame == 2 || g_runtime_2buf || g_vq_on) && g_cfg.present_copy != 2 &&
        !g_pbuf && (!g_pcopy_avail || g_pcopy_k < 2)) {
        if (alloc_pbuf_history(safe_surface_stride())) {
            g_pcopy_avail = 1;
        }
    }
}

// ---- safe mode (titles not verified on hardware) ----
// Such a title gets none of our memory, no changed RegisterBuffers and no forced flip rate while it starts: the plugin
// only watches. After INJECT_AFTER_FLIPS frames safe_try_activate() checks what it saw and, only if everything is
// fine, takes the memory and registers its extra display buffers as a separate group at the top of the 16 indices.
// A refusal leaves the game exactly as it runs without the plugin ("INERT: SAFE ..." in the report).
static int g_safe_done = 0;       // the one-time check ran (either result)
static int32_t g_game_flip_rate = -1;

static int is_verified_title(void)
{
    return vcfg_is_verified_family(g_title_id);
}

// What the plugin learned about a title (LOG_DIR/safe-<TITLE>.state, one digit; raw kernel calls, stdio faults in plugin_load):
// 0/none = observe, then try to take memory late; 1 = the late set-up found no free memory (a game that claims the whole
// pool at its start), so the next start takes the memory early like a verified title; 2 = such an early start did not
// reach frame INJECT_AFTER_FLIPS (LOG_DIR/safe-<TITLE>.boot marker left behind), so this title only gets observed.
static void safe_path(char *buf, size_t n, const char *ext) { snprintf(buf, n, LOG_DIR "/safe-%s.%s", g_title_id, ext); }
static int safe_state_read(void)
{
    if (strcmp(g_title_id, "CUSA07820") == 0 && g_adapt_early_crashes < 2 && !g_adapt_oom_fg_off) return 0;
    char p[64], c = '0';
    safe_path(p, sizeof(p), "state");
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    if ((long)sceKernelRead(fd, &c, 1) != 1) c = '0';
    sceKernelClose(fd);
    return c == '1' ? 1 : c == '2' ? 2 : 0;
}
static void safe_state_write(int st)
{
    char p[64], c = (char)('0' + st);
    safe_path(p, sizeof(p), "state");
    int fd = sceKernelOpen(p, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0) return;
    sceKernelWrite(fd, &c, 1);
    sceKernelClose(fd);
}
static int safe_marker(int op)   // 0 = exists?, 1 = create, 2 = remove
{
    char p[64];
    safe_path(p, sizeof(p), "boot");
    if (op == 2) { sceKernelUnlink(p); return 0; }
    int fd = sceKernelOpen(p, op == 1 ? 0x601 : 0, 0666);
    if (fd < 0) return 0;
    if (op == 1) sceKernelWrite(fd, "1", 1);
    sceKernelClose(fd);
    return 1;
}

// adapt ini line l sets key (oom_fg_off_expire)
static int adapt_line_key(const char *l, const char *key)
{
    size_t k = strlen(key);
    return strncmp(l, key, k) == 0 && (l[k] == ' ' || l[k] == '\t' || l[k] == '=');
}
static int g_oom_fg_off_expired = 0;   // once per boot
// OOMADAPT step 2 expiry (adapt key oom_fg_off, written by the 2nd OOMADAPT crash in debug_hooks.h): the first start that
// reaches INJECT_AFTER_FLIPS + 600 flips without a crash, the "healthy session" of save_adapt_ini, clears the FG-off
// verdict. Called from both flip counters (gnm and VideoOut), so it also runs on the FG-off start itself, where
// save_adapt_ini never runs. It drops oom_fg_off / oom_safe_prev and the framegen line (kept with early_crashes >= 2) from
// the adapt ini and puts the safe state back to oom_safe_prev: the next start offers FG again. oom_adapt stays: a game
// that still runs out of memory with FG on goes FG off again after one crash. Raw kernel I/O, once per boot. The safe
// state goes back first and the ini second: a start that dies between them still finds oom_fg_off and runs the
// expiry again.
static void oom_fg_off_expire(void)
{
    if (!g_adapt_oom_fg_off || __atomic_exchange_n(&g_oom_fg_off_expired, 1, __ATOMIC_ACQ_REL)) return;
    int prev = g_adapt_oom_safe_prev;
    // this session now runs in state prev: a later OOM crash records it as oom_safe_prev, not 2. Stored before the flag
    // is cleared, so a crash in between keeps the loaded oom_safe_prev (also prev).
    __atomic_store_n(&g_safe_st_boot, prev, __ATOMIC_RELEASE);
    g_adapt_oom_fg_off = 0;
    g_adapt_oom_safe_prev = 0;
    if (prev > 0) {
        safe_state_write(prev);
    } else {
        char sp[64];
        safe_path(sp, sizeof(sp), "state");
        sceKernelUnlink(sp);
    }
    char apath[96], in[512], out[512];
    snprintf(apath, sizeof(apath), LOG_DIR "/adapt-%s.ini", g_title_id);
    int fd = sceKernelOpen(apath, 0, 0);
    long n = fd >= 0 ? (long)sceKernelRead(fd, in, sizeof(in) - 1u) : -1;
    if (fd >= 0) sceKernelClose(fd);
    if (n > 0) {
        in[n] = 0;
        size_t o = 0;
        for (char *l = in; *l;) {
            char *e = l;
            while (*e && *e != '\n') e++;
            size_t len = (size_t)(e - l) + (*e ? 1u : 0u);
            int drop = adapt_line_key(l, "oom_fg_off") || adapt_line_key(l, "oom_safe_prev") ||
                       (adapt_line_key(l, "framegen") && g_adapt_early_crashes < 2);
            if (!drop && o + len < sizeof(out)) { memcpy(out + o, l, len); o += len; }
            l += len;
        }
        fd = sceKernelOpen(apath, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
        if (fd >= 0) {
            if (o) sceKernelWrite(fd, out, o);
            sceKernelClose(fd);
        }
    }
    STAGE("oom_adapt: %u flips without a crash -> the FG-off verdict of the 2nd OOM crash expires (oom_fg_off cleared, "
          "safe state %d): FG is offered again next start", (unsigned)(INJECT_AFTER_FLIPS + 600), prev);
}
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
// OOMADAPT test (dev builds only; LOG_DIR/oom_adapt_test present and not "0", read once in plugin_load): at frame
// INJECT_AFTER_FLIPS + 180 the start records OOM_ADAPT_MIN_BIG_FAILS refusals of 16 MB+ (the last one now) and writes to
// address 0x10, so the OOMADAPT crash path runs on a console without a game that runs out of memory. Every start crashes
// while the file exists; remove it to see the clean start that clears oom_fg_off.
static int g_oom_adapt_test = 0;
#endif
// once per boot from both flip counters: n = that counter after this flip
static void oom_adapt_flip(uint32_t n)
{
    if (n == INJECT_AFTER_FLIPS + 600) oom_fg_off_expire();
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    if (g_oom_adapt_test && n == INJECT_AFTER_FLIPS + 180 && __atomic_exchange_n(&g_oom_adapt_test, 0, __ATOMIC_ACQ_REL)) {
        lg("oom_adapt_test: frame %u -> %u refusals of 16 MB+ recorded, writing to 0x10\n", n, OOM_ADAPT_MIN_BIG_FAILS);
        __atomic_store_n(&g_oom_big_fail, OOM_ADAPT_MIN_BIG_FAILS, __ATOMIC_RELEASE);
        game_oom_stamp(GAME_OOM_MIN_LEN, 0);
        volatile uintptr_t bad = 0x10;
        *(volatile int *)bad = 1;
    }
#endif
}

static void safe_refuse(const char *why)
{
    snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: SAFE %s", why);
    STAGE("safe mode frame %u: refused (%s) -> the game stays native", g_flips, why);
    lg("safe mode: refused at frame %u (%s)\n", g_flips, why);
#ifdef PRODIAG_ENABLED
    if (g_is_neo > 0 && __atomic_load_n(&g_pro_try_strike_armed, __ATOMIC_ACQUIRE) && g_mbuf_state != 1) {
        char sp[96];
        snprintf(sp, sizeof(sp), LOG_DIR "/%s-%s.strike", g_pro_strike_kind, g_title_id);
        sceKernelUnlink(sp);
        __atomic_store_n(&g_pro_try_strike_armed, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_try_active, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_cv_active, 0, __ATOMIC_RELEASE);   // PROTRY: refused before the canvas ran
    }
#endif
    int ss_early = (__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) ||
                    (why && strcmp(why, "60FPS NATIVE") == 0)) ? 0 : ss_on_refuse(why);   // 60 fps: no memory lesson
    release_early_mem();
    release_early_work();
    release_early_gpu();
#ifdef VCFG_NETPOOL
    canvas_np_drop();
    if (g_np.on) {
        np_logf("NETPOOL the frame-%u set-up refused frame generation (%s): no canvas in this launch", g_flips, why);
        if ((g_np.forced || g_auto_np_tried) && !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) &&
            strcmp(why, "60FPS NATIVE") != 0 && !ss_early) {   // remember pool failure (.nopool)
            np_strike_write(why);
            np_logf("NETPOOL %s (%s): " LOG_DIR "/netpool-%s.nopool written, the next launches skip retrying netpool "
                    "until that file is deleted", g_title_id, g_np.forced ? "classic-by-default" : "auto step 2", g_title_id);
        }
    }
#endif
    if (g_safe && !g_auto_canvas && !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) &&
        !strncmp(why, "NO ", 3) && strstr(why, "MEM")) {   // no free memory late: next start takes it early
        safe_state_write(1);
        STAGE("safe mode: state saved -> the next start takes its memory early (a start that does not reach frame %d is then given up)", INJECT_AFTER_FLIPS);
    }
}
// Neo tiled scanout (CUSA04865 console run, 2026-12-10): on a PS4 Pro the T# of a tiled surface carries alt_tile_mode
// (fg8_table.h), whose macro tiles span more rows than align64(height). The GPU wrote our 1080p scanout at +0x800000,
// +0x833000 and +0x855000, past the 0x800000 that pitch * align64(height) * 4 gives, and faulted (TC write, App Crash).
// The game's own colour buffer has 1152 rows (PRODIAG disp cb_alloch). Sized as align256(pitch) * align128(height) * 4
// (0x900000 at 1080p, 0xa00000 once rounded to 2 MB) the same start ran without a fault. This size is a floor for every
// buffer we write with the game's tiled T# on a Neo. 0 = not one (base PS4, or a linear surface): the align64 size stands.
// Since then the late scanout group on a Neo is linear (scan_lin below, 0x800000 at 1080p: the 8 MB reserves fit). The
// floor stays (safe_surface_stride) for what is still tiled: the RegisterBuffers-time mbufs (ours share the game's
// group, one attribute set), the 2-buffer history g_pbuf (alloc_pbuf_history; safe_try_activate passes it the floor, not
// the linear one), the onegroup copy size, and the late group when scan_lin is off (the /data/bb_probe/scan_tiled switch, canvas_720, a mode other than 8).
static size_t neo_tiled_scan_bytes(void)
{
    if (!g_t_is_neo || tile_idx_now() == 8u || g_pitch < 640 || g_bh < 360) return 0;
    size_t raw = (size_t)((g_pitch + 255u) & ~255u) * (size_t)((g_bh + 127u) & ~127u) * 4u;
    return (raw + 0x7FFFFu) & ~(size_t)0x7FFFFu;
}
// Surface size of one game display buffer: the VA gap between the game's buffers if it matches a single surface,
// clamped to pitch * aligned_height * 4 so interleaved depth/GBuffer allocations (e.g. CUSA14209 / CUSA36375 16 MB gap,
// CUSA32836 31.7 MB gap) never over-size our scanout buffers.
static size_t surface_stride_ex(int neo_floor)
{
    size_t one = 0;
    for (int i = 0; i + 1 < g_ngame; i++) {
        uintptr_t a0 = (uintptr_t)g_buf[i], a1 = (uintptr_t)g_buf[i + 1];
        size_t diff = a1 > a0 ? (size_t)(a1 - a0) : (size_t)(a0 - a1);
        if (diff >= 0x100000 && diff <= 0x4000000 && !(diff & 0x7FFF) && (!one || diff < one)) one = diff;
    }
    if (g_pitch >= 640 && g_bh >= 360) {
        size_t raw_sz = (size_t)g_pitch * (size_t)((g_bh + 63u) & ~63u) * 4u;
        size_t surf_sz = (raw_sz + 0x7FFFFu) & ~(size_t)0x7FFFFu;
        int clamp_interleaved = (!one || one > surf_sz + 0x100000u || (g_pre_mem && g_pre_size >= surf_sz && g_pre_size < one));
        if (surf_sz >= 0x100000 && clamp_interleaved) one = surf_sz;
    }
    size_t neo = neo_floor ? neo_tiled_scan_bytes() : 0;   // Neo tiled: never below its footprint (the game's VA gap can be smaller)
    if (one && neo > one) one = neo;
    return (one < 0x100000 || one > 0x4000000 || (one & 0x7FFF)) ? 0 : one;
}
// a buffer written with the game's tiled T# (the Neo floor applies)
static size_t safe_surface_stride(void) { return surface_stride_ex(1); }

// Lite canvas (canvas_live.h CV_LITE_*): the weights and the code in one FlexibleMemory block, scratch + depth (+ the 1080p
// history in mode 1) in DirectMemory; mode 2 needs a 3/4-buffer game ring (2/3/4 with ring_auto). Chosen only where the full pool does not fit
// in DirectMemory (checked before the scanout is allocated). The full pool and every other part of the canvas stay
// DirectMemory only (no FlexibleMemory fallback). Test builds of this part without canvas_live.h: no lite pool.
#ifndef CV_LITE
#define CV_LITE_POOL_RING 0u
#define CV_LITE_POOL_HIST 0u
#define CV_LITE_FLEX_BYTES 0u
#define CV_720_SURFACE 0u
static int g_cv_lite, g_cv_720;
static void *g_cv_flex;
static int g_cv_ring_auto;
static int canvas_720_flag(void) { return 0; }
static int canvas_ring_listed(void) { return 0; }
static int canvas_ctl_alloc(void) { return 1; }
#define CV_PCL_POOL_HY 0u
#define CV_PCL_POOL_RING 0u
static int canvas_pcl_flag(void) { return 0; }
#endif
// Linear scanout on a PS4 Pro (scan_lin): the late group (safe_try_activate) of a Neo title with a tiled surface is
// registered linear (tilingMode 1) in a group of its own, and every T# into it is linear (fg8_table.h g_scan_lin_lo/hi),
// so it is pitch * height * 4 (0x800000 at 1080p) instead of the Neo tiled floor (0xa00000 rounded) and the 8 MB early
// reserves hold it. Only our own GPU passes write it (canvas output, classic FG mids and present copies, overlay), all
// through make_t. Off: /data/bb_probe/scan_tiled (any content), canvas_720 (already linear), a mode other than 8 (the
// debug ghost modes copy the game's tiled bytes raw). The game's own group stays as the game registered it.
static int g_scan_lin = 0;   // 1: this start's late group is linear (set in safe_try_activate)
static int scan_lin_want(void)
{
    static int off = -1;
    uint32_t tidx = tile_idx_now();   // also sets g_t_is_neo
    if (!g_t_is_neo || g_attr.tilingMode != 0 || tidx == 8u || g_inject_on != 8 || g_cv_720) return 0;
    // linear scanout is validated only at 1080p 8-bit: VideoOut refused 3200x1800 10-bit linear (0x80290001)
    if (g_bw > 1920 || g_bh > 1080 || (g_attr.format >> 24) == 0x88u) return 0;
    if (off < 0) {
        FILE *f = fopen("/data/bb_probe/scan_tiled", "r");
        off = f ? 1 : 0;
        if (f) fclose(f);
        if (off) lg("SCANOUT: /data/bb_probe/scan_tiled present: the Neo late scanout stays tiled\n");
    }
    return !off;
}
// the late group's scanout: linear on a Neo (no tiled floor) when scan_lin is on, else the same as safe_surface_stride
static size_t scan_surface_stride(void) { return surface_stride_ex(!scan_lin_want()); }
// the attributes of our late group after a re-registration copied the game's into g_ext_attr
static void scan_lin_attr(VoAttr *a)
{
    if (g_scan_lin && a) a->tilingMode = 1u;
}
#define CV_LITE_FLEX_MARGIN 0x800000u   // FlexibleMemory left to the game after the weights + code block
// scan_tail (/data/bb_probe/scan_tail, any content; absent = off; read once in plugin_load, scan_tail_note; H1 a): the
// canvas pool groups that fit the tail slack of our own scanout allocation (the 2 MB rounding past the nm registered
// surfaces: 1 MB beside a Neo tiled 1080p 0x900000, none beside a linear 0x800000) live there instead of in the pool.
// The tail is our WC_GARLIC DirectMemory mapped CPU rw + GPU rw like the pool; VideoOut reads only [0, nm * one).
#ifdef VCFG_SCAN_TAIL_STATE   // defined above (main.c state); absent in the extracted test harnesses
static int g_scan_tail = 0;
// The full-layout offsets [*lo, *hi) the tail holds and the pool bytes saved (0: none). Full layout (lite 0): code +
// depth, else depth, else the code alone (the depth then sits where the code was); lite 1 / 2: the depth (the lite 1
// history then sits where the depth was). pc-lite and the netpool forms: none.
__attribute__((unused)) static uint32_t scan_tail_plan(int lite, size_t tail, uint32_t *lo, uint32_t *hi)
{
    const uint32_t code = CV_DEPTH_A_OFFSET - CV_CODE_OFFSET, depth = CV_POOL_BYTES - CV_DEPTH_A_OFFSET;
    *lo = *hi = 0u;
    if (lite == 0 && tail >= (size_t)code + depth) { *lo = CV_CODE_OFFSET; *hi = CV_POOL_BYTES; }
    else if (lite >= 0 && lite <= 2 && tail >= depth) { *lo = CV_DEPTH_A_OFFSET; *hi = CV_POOL_BYTES; }
    else if (lite == 0 && tail >= code) { *lo = CV_CODE_OFFSET; *hi = CV_DEPTH_A_OFFSET; }
    return *hi - *lo;
}
// safe_try_activate, after our scanout m (nm surfaces of `one`) and before the canvas pool is allocated: sets or clears
// the tail for this start (a pool from an earlier start keeps its size: no tail then)
__attribute__((unused)) static void scan_tail_arm(const uint8_t *m, int nm, size_t one)
{
    size_t was = 0;
    g_cv_tail = 0u;
    g_cv_tail_lo = g_cv_tail_hi = g_cv_tail_cut = 0u;
    if (!g_scan_tail || !g_canvas_mode) return;
    was = cv_pool_need();
    size_t used = (size_t)nm * one;
    if (!m || m != (const uint8_t *)g_pre_mem || g_pre_mem_phys < 0 || nm < 1 || g_pre_size <= used || g_pre_work ||
        g_cv_np || g_cv_lite > 2) {
        lg("scan_tail: off for this start (scanout %p reserve %p 0x%zx, %d x 0x%zx, pool %p, netpool 0x%x, lite %d)\n",
           (const void *)m, g_pre_mem, g_pre_size, nm, one, g_pre_work, (unsigned)g_cv_np, g_cv_lite);
        return;
    }
    uint32_t lo = 0u, hi = 0u, cut = scan_tail_plan(g_cv_lite, g_pre_size - used, &lo, &hi);
    if (cut) {
        g_cv_tail_lo = lo; g_cv_tail_hi = hi; g_cv_tail_cut = cut;
        g_cv_tail = (uint64_t)(uintptr_t)(m + used);
    }
    lg("scan_tail: mode %s, tail 0x%zx at %p (%d x 0x%zx in 0x%zx), offsets 0x%x..0x%x, saved 0x%x bytes: canvas pool "
       "0x%zx (was 0x%zx), lite %d\n", !cut ? "none" : hi - lo == CV_POOL_BYTES - CV_CODE_OFFSET ? "code+depth" :
       lo == CV_DEPTH_A_OFFSET ? "depth" : "code", g_pre_size - used, (const void *)(m + used), nm, one, g_pre_size, lo, hi,
       cut, cv_pool_need(), was, g_cv_lite);
}
__attribute__((unused)) static void scan_tail_note(void)
{
    int fd = sceKernelOpen(LOG_DIR "/scan_tail", 0, 0);
    g_scan_tail = fd >= 0;
    if (fd >= 0) {
        sceKernelClose(fd);
        STAGE("scan_tail: on (" LOG_DIR "/scan_tail): canvas pool groups in the scanout tail slack (code 0x%x, depth 0x%x)",
           CV_DEPTH_A_OFFSET - CV_CODE_OFFSET, CV_POOL_BYTES - CV_DEPTH_A_OFFSET);
    }
    fd = sceKernelOpen(LOG_DIR "/cv_fence0", 0, 0);
    g_cv_fence0 = fd >= 0;
    if (fd >= 0) {
        sceKernelClose(fd);
        STAGE("cv_fence0: on (" LOG_DIR "/cv_fence0): WaitFlipDone(mid) also before the first canvas pass (H1 b probe, saves "
           "0 bytes)");
    }
}
#endif
static size_t cv_pool_need(void)
{
#ifdef VCFG_NETPOOL
    if (g_cv_np & CV_NP_SCRATCH) return CV_WEIGHT_OFFSET;    // netpool: g_pre_work is the pool's scratch group
    if (g_cv_np & CV_NP_HISTORY) return CV_LITE_POOL_RING;   // netpool: the lite canvas without its history
#endif
    size_t need = g_cv_lite == 1 ? CV_LITE_POOL_HIST : g_cv_lite == 2 ? CV_LITE_POOL_RING : g_cv_lite == 3 ? CV_PCL_POOL_HY :
                  g_cv_lite == 4 ? CV_PCL_POOL_RING : CV_POOL_BYTES;
#ifdef VCFG_SCAN_TAIL_STATE
    need -= g_cv_tail ? g_cv_tail_cut : 0u;   // scan_tail: the groups in the scanout tail
#endif
    return need;
}
// Does a canvas pool of `pool` bytes fit in DirectMemory with its scanout (`one`, from the late reserve or a free 2 MB
// block with the 4 MB margin of the one-buffer rule below), control and base? Conservative: from free memory the scanout
// and the rest must fit in the largest 2 MB block.
static int canvas_dm_fits(size_t one, size_t pool)
{
    size_t scan = (one + 0x1FFFFFu) & ~(size_t)0x1FFFFFu, rest = pool + CV_CTL_BYTES + GPU_SZ_BASE;
    if (g_pre_mem && g_pre_size >= one) return dm_avail(0x10000u) >= rest;
    size_t big = dm_avail(0x200000u);
    return big >= scan + scan_margin() && big >= scan + rest;   // np_slim: NP_SLIM_MARGIN instead of the 4 MB
}
// ring_auto (/data/bb_probe/ring_auto, any content; absent = off): the ring modes (lite 2 / pc-lite 4) also for titles
// not in canvas_ring, on a 2/3/4-buffer ring (a 2-buffer one too: the canvas DCB ends with EOP + WAIT_REG_MEM, so the
// game's next frame cannot write A before our reads finish), when neither the full nor the lite-with-history pool fits
// (canvas_lite_choose tries the ring only after both, unless ring_prefer). LOG_DIR/ring_deny-<CUSA> keeps a title off.
// canvas_ring stays a force (3/4-buffer rings only, as before).
static int canvas_ring_auto(void)
{
    static int on = -1;
    if (on < 0) {
#ifdef LOG_DIR
        char p[64];
        int fd = sceKernelOpen(LOG_DIR "/ring_auto", 0, 0);
        on = fd >= 0;
        if (fd >= 0) sceKernelClose(fd);
        if (on) {
            snprintf(p, sizeof(p), LOG_DIR "/ring_deny-%s", g_title_id);
            fd = sceKernelOpen(p, 0, 0);
            if (fd >= 0) {
                sceKernelClose(fd);
                on = 0;
            }
            lg("canvas ring_auto: %s\n", on ? "on, the ring modes without canvas_ring on a 2/3/4-buffer ring" :
               "off for this title (ring_deny file)");
        }
#else
        on = 0;
#endif
        g_cv_ring_auto = on;
    }
    return on;
}
// ring_prefer (/data/bb_probe/ring_prefer, any content; absent = off): where the ring is allowed (canvas_ring_ok),
// canvas_lite_choose tries the ring layout (lite 2 / pc-lite 4) before the one with the history (1 / 3), so the game
// keeps the 8 MB of the history
static int canvas_ring_prefer(void)
{
    static int on = -1;
    if (on < 0) {
#ifdef LOG_DIR
        int fd = sceKernelOpen(LOG_DIR "/ring_prefer", 0, 0);
        on = fd >= 0;
        if (fd >= 0) sceKernelClose(fd);
        if (on) lg("canvas ring_prefer: on, the ring layout before the lite history where the ring is allowed\n");
#else
        on = 0;
#endif
    }
    return on;
}
static int canvas_ring_ok(void)
{
    if (g_ngame >= 3 && g_ngame <= 4 && !g_runtime_2buf && canvas_ring_listed()) return 1;
    return g_ngame >= 2 && g_ngame <= 4 && canvas_ring_auto();
}
// 1 lite with history, 2 lite ring, 3 pc-lite (Y + CoCg history), 4 pc-lite ring, 0 nothing fits (DirectMemory, or
// FlexibleMemory for weights + code + 8 MB margin); the rings (2, 4) only for titles in canvas_ring (or ring_auto),
// before the history forms (1, 3) only with ring_prefer
static int canvas_lite_choose(size_t one, int force_pcl)
{
    if (!CV_LITE_FLEX_BYTES || !one) return 0;
    int ring_ok = canvas_ring_ok(), mode = 0;   // modes 2 and 4
    int prefer = ring_ok && canvas_ring_prefer();
    if (force_pcl) {   // 'force' in /data/bb_probe/canvas_pcl: pc-lite Y + CoCg (the console check), else nothing forced
        int pm = canvas_dm_fits(one, CV_PCL_POOL_HY) ? 3 : 0;
        lg("canvas pc-lite FORCED at frame %u: pool 0x%x -> %s\n", g_flips, CV_PCL_POOL_HY, pm ? "pc-lite, A as Y + CoCg" : "does not fit");
        if (pm) return pm;
    }
    if (prefer && canvas_dm_fits(one, CV_LITE_POOL_RING)) mode = 2;
    else if (canvas_dm_fits(one, CV_LITE_POOL_HIST)) mode = 1;
    else if (ring_ok && canvas_dm_fits(one, CV_LITE_POOL_RING)) mode = 2;
    size_t flex_av = 0;
    int fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
    int flex_ok = fq == 0 && flex_av >= CV_LITE_FLEX_BYTES + CV_LITE_FLEX_MARGIN;
    lg("canvas lite at frame %u: scanout 0x%zx, DirectMemory free 0x%zx (2 MB blocks 0x%zx), lite history needs 0x%x, "
       "ring needs 0x%x (game buffers %d, 2-buffer ring %d, ring %s), FlexibleMemory 0x%zx of 0x%x + 0x%x -> %s\n", g_flips,
       one, dm_avail(0x10000u), dm_avail(0x200000u), CV_LITE_POOL_HIST, CV_LITE_POOL_RING, g_ngame, g_runtime_2buf,
       prefer ? "preferred" : ring_ok ? "allowed" : "off", flex_av,
       CV_LITE_FLEX_BYTES, CV_LITE_FLEX_MARGIN, !mode ? "does not fit" : !flex_ok ? "FlexibleMemory short" :
       mode == 1 ? "lite with history" : "lite ring");
    if (mode && flex_ok) return mode;
    // pc-lite (canvas_live.h, flag /data/bb_probe/canvas_pcl, titles listed in mv_fg): the net order alone, no FlexibleMemory
    if (!CV_PCL_POOL_HY || !canvas_pcl_flag()) return 0;
    int pm = (prefer && canvas_dm_fits(one, CV_PCL_POOL_RING)) ? 4 : canvas_dm_fits(one, CV_PCL_POOL_HY) ? 3 :
             (ring_ok && canvas_dm_fits(one, CV_PCL_POOL_RING)) ? 4 : 0;
    lg("canvas pc-lite at frame %u: Y + CoCg history needs 0x%x, ring 0x%x -> %s\n", g_flips, CV_PCL_POOL_HY,
       CV_PCL_POOL_RING, pm == 3 ? "pc-lite, A as Y + CoCg" : pm == 4 ? "pc-lite ring" : "does not fit");
    return pm;
}
// a refusal after the lite pool: the FlexibleMemory block goes back too (the pool goes in safe_refuse)
static void canvas_lite_drop(void)
{
    if (g_cv_flex) {
        long ph = -1L;
        size_t sz = CV_LITE_FLEX_BYTES;
        free_dm_block(&g_cv_flex, &ph, &sz, "canvas weights + code");
    }
    g_cv_flex = NULL;
    g_cv_lite = 0;
    g_cv_720 = 0;
    if (g_canvas_mode) canvas_forget_pool();
#ifdef VCFG_NETPOOL
    canvas_np_drop();
#endif
}

#ifdef VCFG_NETPOOL
/* poolbig core */
/* NP_FIT_SCAN: asked only where np_fit (netpool.h, unchanged) said NP_FIT_NONE, for a pool that holds all five groups,
   when no display reserve holds the scanout (CUSA10249 at frame 120: 8 MB free = the 8 MB scanout, so scanout + the
   4 MB margin of the one-buffer rule does not fit). The generated-frame scanout goes into the pool too, after the
   groups, 2 MB-aligned by absolute address (as every DirectMemory scanout) when that still fits the view, else on the
   64 KB grid (logged); game DirectMemory then holds only control + base, and the 4 MB margin stays the game's.
   np_scan_at: offset of the scanout from the view start va, 0 = no room; *a2m = 1 when 2 MB-aligned.
   `one` = the surface size, the scanout takes it rounded to 64 KB (np_scan_bytes). */
#define NP_FIT_SCAN 4
_Static_assert(NP_FIT_HIST == 3, "NP_FIT_SCAN follows the forms of np_fit");
#define NP_SCAN_MARGIN 0x400000ull
#define NP_SCAN_ALIGN2M 0x200000ull
static uint64_t np_scan_bytes(uint64_t one) { return (one + NP_ALIGN - 1u) & ~(NP_ALIGN - 1u); }
static uint64_t np_scan_at(const NpPlan *p, uint64_t va, uint64_t size, uint64_t one, int *a2m)
{
    if (a2m) *a2m = 0;
    if (p->mask != NP_ALL || !one || p->used < p->adj || p->used > size || va + size < va) return 0;
    uint64_t need = np_scan_bytes(one);
    uint64_t e2 = (va + p->used + NP_SCAN_ALIGN2M - 1u) & ~(NP_SCAN_ALIGN2M - 1u);   /* 2 MB grid, absolute */
    if (e2 >= va + p->used && e2 <= va + size && need <= va + size - e2) {
        if (a2m) *a2m = 1;
        return e2 - va;
    }
    uint64_t at = p->adj + ((p->used - p->adj + NP_ALIGN - 1u) & ~(NP_ALIGN - 1u));
    if (at < p->used || at > size || need > size - at) return 0;
    return at;
}
static int np_fit_scan(const NpPlan *p, const NpFitIn *in, uint64_t va, uint64_t size, uint64_t one)
{
    if (in->have_reserve || !np_scan_at(p, va, size, one, 0)) return NP_FIT_NONE;
    return in->dm_64k >= in->own + NP_SCAN_MARGIN ? NP_FIT_SCAN : NP_FIT_NONE;
}
/* The pool's free tail (motion pairs / cam_cb grids, gv_pairs_set_pool) and the scanout must never overlap, whichever
   thread comes first: the io thread takes the tail (0 -> 1), the frame-120 decision takes the scanout (0 -> 2). Once
   the scanout is taken its end stays reserved for the launch (also after a refusal: VideoOut may have seen it), and the
   tail starts after it; once the tail is given, no scanout goes into the pool. */
enum { NP_TAIL_FREE = 0, NP_TAIL_GIVEN = 1, NP_TAIL_SCAN = 2 };
static int g_np_tail_st;
static uint64_t g_np_scan_end;   /* offset from the view start of the end of the reserved scanout */
static int np_scan_claim(uint64_t end)
{
    int exp = NP_TAIL_FREE;
    if (!__atomic_compare_exchange_n(&g_np_tail_st, &exp, NP_TAIL_SCAN, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return 0;
    __atomic_store_n(&g_np_scan_end, end, __ATOMIC_RELEASE);
    return 1;
}
/* the start (offset from the view start) of the tail the io thread may give away: the groups' end, or after the scanout */
static uint64_t np_tail_from(uint64_t used)
{
    int exp = NP_TAIL_FREE;
    if (__atomic_compare_exchange_n(&g_np_tail_st, &exp, NP_TAIL_GIVEN, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return used;
    if (exp == NP_TAIL_SCAN) {
        uint64_t e = __atomic_load_n(&g_np_scan_end, __ATOMIC_ACQUIRE);
        return e > used ? e : used;
    }
    return used;
}
/* The io thread offers the tail only after the frame-120 canvas decision ran (g_np.decided), or once the title is not
   on the canvas path at all (not canvas mode, or scan-only started after a refusal that never reached the decision):
   g_inject_on == 8 is set before vout_fg_ctx_init reaches canvas_np_choose, so an offer at that moment would always
   win and the pool scanout would never be tried. Titles without a pool scanout get the same tail as before, later by
   the time from g_inject_on == 8 to the decision (the same frame-120 set-up). */
static int np_tail_may_offer(int canvas_mode, int decided, int scan_only)
{
    return !canvas_mode || decided || scan_only;
}
/* end poolbig core */

// poolbig: VideoOut refused a scanout in the pool. Global marker (every title keeps the scanout in game memory) only
// for 0x80290013, the code VideoOut gave FlexibleMemory (the memory type refused); any other code is this title's own
// (slots, group, attributes): a per-title marker LOG_DIR/netpool_scan-<CUSA>.refused.
#define NP_SCAN_REFUSED LOG_DIR "/netpool_scan.refused"
#define NP_SCAN_RC_MEMTYPE ((int32_t)0x80290013)
static void np_scan_title_path(char *p, size_t cap) { snprintf(p, cap, LOG_DIR "/netpool_scan-%s.refused", g_title_id); }
static int np_scan_refused(void)
{
    char p[80];
    np_scan_title_path(p, sizeof(p));
    const char *paths[2] = { NP_SCAN_REFUSED, p };
    for (int i = 0; i < 2; i++) {
        int fd = sceKernelOpen(paths[i], 0, 0666);
        if (fd >= 0) { sceKernelClose(fd); return 1; }
    }
    return 0;
}
static int np_scan_refused_write(int32_t rc)   // 1: the global marker
{
    char b[96], p[80];
    int glob = rc == NP_SCAN_RC_MEMTYPE;
    np_scan_title_path(p, sizeof(p));
    int n = snprintf(b, sizeof(b), "RegisterBuffers 0x%08x title %s\n", (unsigned)rc, g_title_id);
    int fd = sceKernelOpen(glob ? NP_SCAN_REFUSED : p, 0x601, 0666);
    if (fd < 0) return glob;
    if (n > 0) sceKernelWrite(fd, b, (size_t)n < sizeof(b) ? (size_t)n : sizeof(b) - 1u);
    sceKernelClose(fd);
    return glob;
}

// C236T2: the 2.36 tier's work (CV_C236_WORK_BYTES, 0x198000 with c236fix's W16 + tr8 / warp8t) as a sixth block of the pool, right after the five canvas groups (64 KB grid
// by absolute address, as they are), when the tier is on and a pool layout without a pool scanout is taken. It is the
// start of the tail the io thread gives the motion pairs / cam_cb (np_scan_claim: that tail then starts after it).
// No room, or the tail already given: FlexibleMemory at the canvas set-up (cv_c236_alloc), as without a pool.
#if defined(CV_C236) && CV_C236
static void canvas_np_c236(const NpPlan *pl, uint64_t va, uint64_t size)
{
    cv_c236_pool = 0;
    if (!g_cv_c236) return;
    uint64_t at = pl->adj + ((pl->used - pl->adj + NP_ALIGN - 1u) & ~(NP_ALIGN - 1u));
    if (pl->used < pl->adj || at < pl->used || at > size || CV_C236_WORK_BYTES > size - at) {
        np_logf("NETPOOL C236 no room for the 2.36 tier work (0x%x bytes) after the groups (+0x%llx of 0x%llx): "
                "FlexibleMemory at the canvas set-up", CV_C236_WORK_BYTES, (unsigned long long)pl->used,
                (unsigned long long)size);
        return;
    }
    if (!np_scan_claim(at + CV_C236_WORK_BYTES)) {
        np_logf("NETPOOL C236 the pool tail was already given to the motion pairs / cam_cb: the 2.36 tier work in "
                "FlexibleMemory at the canvas set-up");
        return;
    }
    cv_c236_pool = va + at;
    np_logf("NETPOOL C236 the 2.36 tier work 0x%x bytes in the pool at +0x%llx (va 0x%llx), 0x%llx bytes of the pool left "
            "after it for the motion pairs / cam_cb", CV_C236_WORK_BYTES, (unsigned long long)at,
            (unsigned long long)cv_c236_pool, (unsigned long long)(size - at - CV_C236_WORK_BYTES));
}
#endif

// netpool thread, once, before the pool is published: the CPU-written groups. The main passes and gmv_splat_w; the
// Y + CoCg variants live only in the pc-lite code block, which is never in the pool. The 720p passes are not staged
// here: np720 decides g_cv_720 later (canvas_np_choose), so canvas_setup writes them into the full layout's code
// group, and writes their lines back (cv_np_writeback) when that group is in the pool.
static void canvas_np_stage(uint8_t *weights, uint8_t *code)
{
    if (weights) canvas_stage_weights(weights);
    if (code) {
        for (uint32_t i = 0; i < CV_COUNT; ++i) memcpy(code + cv_pass[i].offset, cv_pass[i].code, cv_pass[i].bytes);
#if CV_WIDE
        for (uint32_t i = 0; i < CV_W_COUNT; ++i) memcpy(code + cv_passw[i].offset, cv_passw[i].code, cv_passw[i].bytes);
#endif
    }
    CV_SFENCE();
}

// netpool thread, every ~10 s: per-frame GPU time of the canvas since the last call
static int canvas_np_stats(char *buf, int n)
{
    uint32_t k = __atomic_exchange_n(&cv_np_gpu_n, 0u, __ATOMIC_RELAXED);
    uint32_t cp = __atomic_exchange_n(&cv_np_gpu_copies, 0u, __ATOMIC_RELAXED);
    uint64_t sum = __atomic_exchange_n(&cv_np_gpu_sum, 0ull, __ATOMIC_RELAXED);
    uint64_t mx = __atomic_exchange_n(&cv_np_gpu_max, 0ull, __ATOMIC_RELAXED);
    uint32_t rate = cv_rate;   // GPU counter ticks per ms, measured by canvas_harvest in its first 90-frame window
    const char *net = "own flow net";
#if CV_C2
    if (cv_c2_prev) net = __atomic_load_n(&cv_c2_bic, __ATOMIC_ACQUIRE) ? "c2 nonvec (bicubic)" : "c2 nonvec (bilinear)";
#endif
#if CV_MV_FG
    if (cv_mv_prev) net = "game vectors, gather";
#if CV_PC
    if (cv_mv_prev && cv_pc_logged == 1u) net = "game vectors, pcnet vq";
#endif
#endif
    if (!k)
        return snprintf(buf, (size_t)n, "net: no canvas frame finished in the last 10 s (canvas %s, pool groups 0x%02x, fault %d)",
                        canvas_mode_name(), g_cv_np, cv_fault);
    if (!rate)
        return snprintf(buf, (size_t)n, "net: %u canvas frames, GPU clock rate not measured yet (canvas %s, %s, pool groups 0x%02x)",
                        k, canvas_mode_name(), net, g_cv_np);
    return snprintf(buf, (size_t)n, "net GPU ms per frame: avg %.3f max %.3f over %u frames (%u real-B copies); canvas %s, %s, "
                    "pool groups 0x%02x", (double)sum / (double)rate / (double)k, (double)mx / (double)rate, k, cp,
                    canvas_mode_name(), net, g_cv_np);
}

// np720 (/data/bb_probe/np720, any content; absent = off, the old decision): the 1280x720 generated frame as a netpool
// rung. canvas_np_choose gets the 720p scanout with the canvas_720 flag, and when the 1080p scanout does not fit beside
// the pool (NP_FIT_NONE) it tries the 720p one once and sets g_cv_720 (scan_lin then stays off: the 720p group is
// linear and a group of its own). Read once per launch.
static int np_720_flag(void)
{
    static int on = -1;
    if (on < 0) {
        int fd = sceKernelOpen(LOG_DIR "/np720", 0, 0);
        on = fd >= 0;
        if (fd >= 0) sceKernelClose(fd);
    }
    return on;
}

// avail_need (/data/bb_probe/avail_need, any content; absent = off, the flat 8 MB): the generic late branch of the
// AvailableDirectMemorySize hook (debug_hooks.h, g_avail_need_fn) keeps from the game what the netpool rung that will
// be tried needs in game DirectMemory, instead of a flat 8 MB. Netpool titles only (g_np.on); others: 0, the flat 8 MB.
// The need is the np_dm_fits rule without a display reserve for the form np_fit will take (netpool.h): the 2 MB-rounded
// scanout + max(the 4 MB margin, control + base + rest), rest = 0 (NP_FIT_ALL), the history (NP_FIT_NOHIST) or the lite
// ring (NP_FIT_HIST). The form is the ready pool's plan; before the pool is ready, NP_ALL (the 32 MB pool the plugin
// asks for). A ready plan of no form (pool too small): 0, the flat 8 MB.
// Scanout: once the game registered its buffers (pitch / height known), scan_surface_stride's rule (scan_lin_want with
// the flag read here: linear on a Neo for a tiled game in mode 8, else the tiled floor). Before that: 1080p linear
// 0x800000 on a base PS4 -> 12 MB; on a Neo the larger tiled 0xa00000 -> 14 MB (the linear rule needs the attributes).
// np720: the 720p one (CV_720_SURFACE, 4 MB rounded) -> 8 MB.
// slim (np_slim): NP_SLIM_MARGIN, control + base in FlexibleMemory, the np720 scanout 64 KB-rounded.
// np_slim: control + base leave game DirectMemory only when FlexibleMemory holds them with the lite margin (flex = the
// available FlexibleMemory); canvas_np_choose, avail_need_bytes and the allocation sites use this one test
static inline int np_slim_own_in_flex(size_t flex)
{
    return g_np_slim && flex >= (size_t)CV_CTL_BYTES + GPU_SZ_BASE + CV_LITE_FLEX_MARGIN;
}
static size_t np_flex_avail(void)
{
    size_t flex_av = 0;
    int fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
    return fq == 0 ? flex_av : 0;
}
// control + base in the netpool allocation sites: FlexibleMemory first only on the netpool layout whose fit counted them there
static void *np_slim_ctl_flex(size_t sz, size_t align)
{
    return g_cv_np && g_np_slim_own_flex ? alloc_flex_gpu(sz, align) : NULL;
}
static size_t avail_need_of(size_t one, size_t rest, int slim)
{
    size_t al = slim && one == CV_720_SURFACE ? 0x10000u : 0x200000u;
    size_t scan = (one + al - 1u) & ~(al - 1u), margin = slim ? NP_SLIM_MARGIN : 0x400000u;
    if (!slim) rest += CV_CTL_BYTES + GPU_SZ_BASE;
    return scan + (rest > margin ? rest : margin);
}
// the need for the flag as it is: np_slim counts control + base unless FlexibleMemory holds them (canvas_np_choose's test)
static size_t avail_need_flex(size_t one, size_t rest, size_t flex)
{
    if (g_np_slim && !np_slim_own_in_flex(flex)) rest += CV_CTL_BYTES + GPU_SZ_BASE;
    return avail_need_of(one, rest, g_np_slim);
}
// the rest beside the scanout for a plan mask (np_fit's forms); (size_t)-1: no form
static size_t avail_need_rest(uint32_t mask)
{
    const uint32_t hist = 1u << NP_G_HISTORY;
    return mask == NP_ALL ? 0u : mask == (NP_ALL & ~hist) ? (size_t)(CV_CODE_OFFSET - CV_HISTORY_OFFSET) :
           mask == hist ? (size_t)CV_LITE_POOL_RING : (size_t)-1;
}
static size_t avail_need_bytes(void)
{
    static int on = -1, tiled = 0;
    static size_t logged = 0;
    if (on < 0) {
        int fd = sceKernelOpen(LOG_DIR "/avail_need", 0, 0);
        on = fd >= 0;
        if (fd >= 0) sceKernelClose(fd);
        if (on) {
            fd = sceKernelOpen("/data/bb_probe/scan_tiled", 0, 0);
            tiled = fd >= 0;
            if (fd >= 0) sceKernelClose(fd);
        }
    }
    if (!on || !g_np.on) return 0;
    uint64_t va = 0, size = 0;
    uint32_t staged = 0;
    const NpPlan *pl = np_ready_plan(&va, &size, &staged);
    size_t rest = avail_need_rest(pl ? pl->mask : NP_ALL);
    if (rest == (size_t)-1) return 0;
    int np720 = np_720_flag(), neo = g_is_neo >= 0 ? g_is_neo : (sceKernelIsNeoMode() ? 1 : 0), known = 0;
    size_t one = np720 ? CV_720_SURFACE : 0u;
    if (!one && g_pitch >= 640 && g_bh >= 360) {   // scan_lin_want's rule without its fopen / log
        int lin = neo && g_attr.tilingMode == 0 && tile_idx_now() != 8u && g_inject_on == 8 && !g_cv_720 && !tiled;
        one = surface_stride_ex(!lin);
        known = one != 0;
    }
    if (!one) one = neo ? 0xA00000u : 0x800000u;
    size_t need = avail_need_flex(one, rest, np_flex_avail());
    if (logged != need) {
        logged = need;
        lg("avail_need: on, the late AvailableDirectMemorySize cut is 0x%zx (netpool form %s, scanout 0x%zx: %s)\n", need,
           !pl ? "all groups (pool not ready)" : rest == 0u ? "all groups" : pl->mask == (1u << NP_G_HISTORY) ? "history" :
           "all but the history", one, np720 ? "np720 720p" : known ? "the registered surface" :
           neo ? "Neo, tiled until the attributes are known" : "1080p linear");
    }
    return need;
}
// np_slim flag (g_np_slim): read once in plugin_load; one line with the netpool rung needs in game DirectMemory
// (all groups in the pool, no display reserve: np_dm_fits) before and after.
static void np_slim_note(void)
{
    int fd = sceKernelOpen(LOG_DIR "/np_slim", 0, 0);
    g_np_slim = fd >= 0;
    if (fd < 0) return;
    sceKernelClose(fd);
    cv_ctl_flex_fn = np_slim_ctl_flex;
    STAGE("np_slim: on (" LOG_DIR "/np_slim): scanout margin 0x%x (was 0x400000), control + base 0x%x in FlexibleMemory "
       "first, np720 scanout on the 64 KB grid; netpool rung needs in game DirectMemory: 1080p linear 0x%zx (was 0x%zx), "
       "Neo tiled 0x%zx (was 0x%zx), np720 0x%zx (was 0x%zx)", NP_SLIM_MARGIN, CV_CTL_BYTES + GPU_SZ_BASE,
       avail_need_of(0x800000u, 0, 1), avail_need_of(0x800000u, 0, 0), avail_need_of(0xA00000u, 0, 1),
       avail_need_of(0xA00000u, 0, 0), avail_need_of(CV_720_SURFACE, 0, 1), avail_need_of(CV_720_SURFACE, 0, 0));
}

// The canvas decision (safe_try_activate, once per launch): a ready pool first, game memory for what is left.
// one = 0: the canvas_720 / pc-lite-force experiments keep their own layouts, the pool is not used (canvas_720 with
// np720: one is the 720p scanout).
// Returns 1 when the netpool layout was taken (g_cv_np, and g_cv_lite 1 for the history-only form).
static int canvas_np_choose(size_t one)
{
    uint64_t va = 0, size = 0;
    uint32_t staged = 0;
    const NpPlan *pl = one ? np_ready_plan(&va, &size, &staged) : NULL;
    int form = NP_FIT_NONE;
    g_cv_np_scan = 0;
    if (!pl) {
        int st = __atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE);
        np_logf("NETPOOL canvas decision at frame %u WITHOUT the pool (%s): game memory as before", g_flips,
                !one ? "canvas_720 / pc-lite force keep their own layout" : st == NP_FAILED ? "the pool failed" :
                st == NP_PENDING ? "the pool is not there yet" : "the service did not start");
    } else {
        NpFitIn in;
        in.scan = ((uint64_t)one + 0x1FFFFFu) & ~(uint64_t)0x1FFFFFu;
        in.dm_big = dm_avail(0x200000u);
        in.dm_64k = dm_avail(0x10000u);
        in.flex = np_flex_avail();
        in.own = CV_CTL_BYTES + GPU_SZ_BASE;
        in.hist = CV_CODE_OFFSET - CV_HISTORY_OFFSET;
        in.lite_ring = CV_LITE_POOL_RING;
        in.lite_flex = CV_LITE_FLEX_BYTES;
        in.flex_margin = CV_LITE_FLEX_MARGIN;
        in.have_reserve = g_pre_mem && g_pre_size >= one;
        in.margin = g_np_slim ? NP_SLIM_MARGIN : 0u;   // np_slim: NP_SLIM_MARGIN beside the scanout (0: the 4 MB)
        g_np_slim_own_flex = np_slim_own_in_flex(in.flex);
        if (g_np_slim_own_flex) {
            // np_slim: control + base go to FlexibleMemory first (canvas_ctl_alloc, safe_try_activate): not in game DM
            in.lite_flex += in.own;
            in.own = 0;
        }
        if (g_np_slim && one == CV_720_SURFACE) {   // np_slim: the 720p scanout on the 64 KB grid (safe_try_activate)
            in.scan = ((uint64_t)one + 0xFFFFu) & ~(uint64_t)0xFFFFu;
            in.dm_big = in.dm_64k;
        }
        if (g_np_slim)
            np_logf("NETPOOL np_slim at frame %u: margin 0x%llx, control + base in game DirectMemory 0x%llx (0: FlexibleMemory),"
                    " scanout 0x%llx", g_flips, (unsigned long long)NP_SLIM_MARGIN, (unsigned long long)in.own,
                    (unsigned long long)in.scan);
        form = np_fit(pl, &in);
        g_ss_scan_short = form == NP_FIT_NONE && !in.have_reserve && pl->mask == NP_ALL;
        if (form == NP_FIT_NONE && !np_scan_refused()) {   // poolbig: the scanout into the pool too (np_fit_scan)
            form = np_fit_scan(pl, &in, va, size, one);
            if (form == NP_FIT_SCAN && vcfg_in_family(g_title_id, "CUSA02299")) {
                // one-group titles re-register the game's own buffers together with ours (safe_one_group): a refusal
                // there would leave the game's group unregistered. Not with a pool scanout.
                np_logf("NETPOOL POOLBIG not tried: %s is a one-group title (CUSA02299 family)", g_title_id);
                form = NP_FIT_NONE;
            }
            if (form == NP_FIT_SCAN) {
                int a2m = 0;
                uint64_t at = np_scan_at(pl, va, size, one, &a2m);
                if (!np_scan_claim(at + np_scan_bytes(one))) {
                    np_logf("NETPOOL POOLBIG not tried: the pool tail was already given to the motion pairs / cam_cb");
                    form = NP_FIT_NONE;
                } else {
                    g_cv_np_scan = va + at;
                    np_logf("NETPOOL POOLBIG at frame %u: game DirectMemory free 0x%llx (2 MB blocks 0x%llx) < scanout 0x%llx + "
                            "margin 0x%llx + own 0x%llx -> scanout 0x%llx into the pool at +0x%llx (va 0x%llx, %s, groups end "
                            "+0x%llx, pool 0x%llx, left 0x%llx); game DirectMemory now own 0x%llx + margin 0x%llx, "
                            "FlexibleMemory 0x%llx",
                            g_flips, (unsigned long long)in.dm_64k, (unsigned long long)in.dm_big, (unsigned long long)in.scan,
                            (unsigned long long)NP_SCAN_MARGIN, (unsigned long long)in.own, (unsigned long long)one,
                            (unsigned long long)at, (unsigned long long)g_cv_np_scan,
                            a2m ? "2 MB-aligned as a DirectMemory scanout" :
                                  "64 KB-aligned ONLY: no 2 MB-aligned room after the groups (DirectMemory scanouts are 2 MB)",
                            (unsigned long long)pl->used, (unsigned long long)size,
                            (unsigned long long)(size - at - np_scan_bytes(one)),
                            (unsigned long long)in.own, (unsigned long long)NP_SCAN_MARGIN, (unsigned long long)in.flex);
                }
            }
        }
        if (np_720_flag() && (one == CV_720_SURFACE || form == NP_FIT_NONE)) {
            // np720: the 720p scanout (3.5 MB, 4 MB rounded) beside the pool when the 1080p one does not fit
            int retry = one != CV_720_SURFACE;
            if (retry) {
                in.scan = ((uint64_t)CV_720_SURFACE + 0x1FFFFFu) & ~(uint64_t)0x1FFFFFu;
                if (g_np_slim) {   // np_slim: the 720p scanout on the 64 KB grid, so a 64 KB-grid block holds it
                    in.scan = ((uint64_t)CV_720_SURFACE + 0xFFFFu) & ~(uint64_t)0xFFFFu;
                    in.dm_big = in.dm_64k;
                }
                in.have_reserve = g_pre_mem && g_pre_size >= CV_720_SURFACE;
                form = np_fit(pl, &in);
                if (form != NP_FIT_NONE) g_cv_720 = 1;
            }
            np_logf("NETPOOL 720 rung at frame %u: %s, game DirectMemory dm_big 0x%llx dm_64k 0x%llx, 720p scanout 0x%llx "
                    "-> %s", g_flips, retry ? "the 1080p scanout does not fit beside the pool" : "canvas_720 flag",
                    (unsigned long long)in.dm_big, (unsigned long long)in.dm_64k, (unsigned long long)in.scan,
                    form != NP_FIT_NONE ? "the 1280x720 generated frame with the netpool" :
                    "does not fit either: game memory as before");
        }
        np_logf("NETPOOL canvas decision at frame %u: pool %u MB (groups 0x%02x), game DirectMemory free 0x%llx (2 MB blocks "
                "0x%llx), display reserve %s, FlexibleMemory 0x%llx, scanout 0x%llx -> %s", g_flips, (unsigned)(size >> 20),
                pl->mask, (unsigned long long)in.dm_64k, (unsigned long long)in.dm_big, in.have_reserve ? "holds the scanout" : "none",
                (unsigned long long)in.flex, (unsigned long long)in.scan,
                form == NP_FIT_ALL ? "the whole canvas pool in the netpool" :
                form == NP_FIT_NOHIST ? "all but the history in the netpool, the history in game DirectMemory" :
                form == NP_FIT_HIST ? "the history in the netpool, the rest as the lite canvas" :
                form == NP_FIT_SCAN ? "the whole canvas pool AND the scanout in the netpool (poolbig)" :
                "does not fit even with the pool: game memory as before");
        if (form != NP_FIT_NONE) {
            for (int g = 0; g < NP_NG; g++) g_cv_np_base[g] = (pl->mask & (1u << g)) ? va + pl->off[g] : 0;
            g_cv_np_staged = staged & pl->mask;
            g_cv_np = pl->mask;
            if (form == NP_FIT_HIST) g_cv_lite = 1;
            __atomic_store_n(&g_np.claimed, 1, __ATOMIC_RELEASE);
#if defined(CV_C236) && CV_C236
            if (form != NP_FIT_SCAN) canvas_np_c236(pl, va, size);   // poolbig: the scanout takes that room
#endif
        }
    }
    __atomic_store_n(&g_np.decided, 1, __ATOMIC_RELEASE);
    return form != NP_FIT_NONE;
}

// Once per launch, after the activation: what went where.
static void canvas_np_report(size_t one, int nm)
{
    static const char *const gname[NP_NG] = { "scratch", "weights", "history", "code", "depth" };
    char g[200];
    size_t at = 0;
    uint64_t in_pool = 0, in_game = 0;
    for (int i = 0; i < NP_NG; i++) {
        int pool = (g_cv_np >> i) & 1;
        if (g_cv_lite >= 3 && !pool) continue;   // pc-lite: its own compact layout, counted below
        if (pool) in_pool += g_np.grp[i]; else in_game += g_np.grp[i];
        int w = snprintf(g + at, sizeof(g) - at, "%s %.2f MB %s%s", gname[i], (double)g_np.grp[i] / 1048576.0,
                         pool ? "POOL" : "game", i + 1 < NP_NG ? ", " : "");
        if (w < 0 || (size_t)w >= sizeof(g) - at) break;
        at += (size_t)w;
    }
    g[sizeof(g) - 1] = 0;
    if (!g_cv_np) in_game = g_pre_work_sz + (g_cv_flex ? CV_LITE_FLEX_BYTES : 0u);   // the layout of the build before netpool
    np_logf("NETPOOL LAYOUT title %s: pool %u MB, canvas %s; %s", g_title_id,
            __atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE) == NP_READY ? (unsigned)(g_np.size >> 20) : 0u, canvas_mode_name(),
            g_cv_lite >= 3 ? "pc-lite layout in game memory" : g);
    np_logf("NETPOOL LAYOUT totals: %.2f MB of the canvas in the pool, %.2f MB in game memory; besides, %s: "
            "scanout %d x 0x%zx%s, control 0x%x, base 0x%x", (double)in_pool / 1048576.0, (double)in_game / 1048576.0,
            g_np_mem ? "poolbig" : "always game DirectMemory", nm, one, g_np_mem ? " IN THE POOL" : "", CV_CTL_BYTES,
            (unsigned)g_gpu_sz);
#if CV_PC
    int net_on = canvas_net_on();
#else
    int net_on = 0;
#endif
    np_logf("NETPOOL LAYOUT net: %s", !gv_mvfg_on() ? "own flow net (title not in mv_fg)" :
            net_on ? "pcnet vq on the game's vectors when the target is found (mv_fg + gmv_flags), else own flow net" :
            "game-vector gather when the target is found (net off in gmv_flags), else own flow net");
}
#endif

#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
// thumb (dev builds only): about once a second (every THUMB_EVERY flips) sample the game's flip buffer on the CPU into a
// 64x36 luma grid and log its mean and the motion against the previous grid, so a test can tell menu / gameplay / a
// frozen frame (see thumb_live.h; a tiled buffer still gives a stable motion signal). Every THUMB_PGM_EVERY-th grid is
// also written to /data/bb_probe/thumb.pgm. Statics only; never reads a buffer that VirtualQuery does not show mapped
// for its whole pitch * height * 4 bytes.
#define THUMB_EVERY 60u
#define THUMB_PGM_EVERY 5u
static uint8_t g_thumb_prev[THUMB_N], g_thumb_cur[THUMB_N];
static uint32_t g_thumb_n;
static int g_thumb_have_prev, g_thumb_pgm_warned;
static void thumb_note(uint32_t idx, const char *src)
{
    if (g_flips % THUMB_EVERY || idx >= 16u || !g_bw || !g_bh || g_pitch < g_bw || g_bw > 3840u || g_bh > 2160u) return;
    uint64_t a = g_buf[idx];
    size_t bytes = (size_t)g_pitch * (size_t)g_bh * 4u;
    if (!a || (a & 3u)) return;
    OrbisKernelVirtualQueryInfo vq;
    memset(&vq, 0, sizeof(vq));
    if (sceKernelVirtualQuery((const void *)(uintptr_t)a, 0, &vq, sizeof(vq)) != 0) return;
    if ((uint64_t)(uintptr_t)vq.unk02 < a + bytes || !(vq.unk04 & 1u)) return;   // not mapped for the whole surface / not readable
    if (!thumb_sample((const volatile uint32_t *)(uintptr_t)a, g_bw, g_bh, g_pitch, g_thumb_cur)) return;
    uint32_t motion = g_thumb_have_prev ? thumb_motion_x100(g_thumb_prev, g_thumb_cur) : 0u;
    g_thumb_n++;
    lg("THUMB f=%u t=%llu luma=%u motion=%u src=%s\n", g_flips, (unsigned long long)(sceKernelGetProcessTime() / 1000ull),
       thumb_mean(g_thumb_cur), motion, src);
    if (g_thumb_n % THUMB_PGM_EVERY == 0) {
        FILE *f = fopen(LOG_DIR "/thumb.pgm", "wb");
        if (f) {
            fprintf(f, "P5\n%u %u\n255\n", THUMB_W, THUMB_H);
            fwrite(g_thumb_cur, 1, THUMB_N, f);
            fclose(f);
        } else if (!g_thumb_pgm_warned) {
            g_thumb_pgm_warned = 1;
            lg("THUMB: cannot open %s\n", LOG_DIR "/thumb.pgm");
        }
    }
    memcpy(g_thumb_prev, g_thumb_cur, THUMB_N);
    g_thumb_have_prev = 1;
}
#define THUMB_NOTE(idx, src) thumb_note((idx), (src))
#else
#define THUMB_NOTE(idx, src) ((void)0)
#endif

static void *g_ext_va[8];
static int g_ext_nm = 0;
static size_t g_ext_one = 0;   // bytes of each of our scanout buffers (safe_try_activate's one)
static int g_ext_attr_slot = -1;
static VoAttr g_ext_attr;

#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
// cvmap (dev builds only): the PS4 Pro canvas fault hunt. On the first CVMAP_FRAMES canvas frames, log every buffer the
// canvas passes write (our scanout "mid", the control page, the pool groups, the history, the work block) and the
// game's flip buffer, with VirtualQuery of the scanout's mapping and of the bytes just past it. A GPU fault VA from the
// klog then maps to one of these ranges. Bounded: nothing after CVMAP_FRAMES frames.
#define CVMAP_FRAMES 8u
static uint32_t g_cvmap_n;
static void cvmap_vq(const char *what, uint64_t a, uint64_t len)
{
    OrbisKernelVirtualQueryInfo vq;
    memset(&vq, 0, sizeof(vq));
    int rc = a ? sceKernelVirtualQuery((const void *)(uintptr_t)a, 0, &vq, sizeof(vq)) : -1;
    uint64_t lo = rc == 0 ? (uint64_t)(uintptr_t)vq.unk01 : 0, hi = rc == 0 ? (uint64_t)(uintptr_t)vq.unk02 : 0;
    lg("CVMAP   %-10s va=0x%llx len=0x%llx vq=%d map=[0x%llx,0x%llx) prot=0x%x%s\n", what, (unsigned long long)a,
       (unsigned long long)len, rc, (unsigned long long)lo, (unsigned long long)hi, rc == 0 ? (unsigned)vq.unk04 : 0u,
       rc == 0 && len && hi < a + len ? " MAP-ENDS-INSIDE" : "");
}
static void cvmap_note(uint32_t path, uint32_t game_idx, uint32_t mid, uint32_t tidx, uint32_t slot, uint32_t n)
{
    if (g_cvmap_n >= CVMAP_FRAMES) return;
    if (g_cvmap_n++ == 0) {
        size_t a64 = (size_t)g_pitch * (size_t)((g_bh + 63u) & ~63u) * 4u;
        size_t neo = (size_t)((g_pitch + 255u) & ~255u) * (size_t)((g_bh + 127u) & ~127u) * 4u;
        uint64_t m = g_buf[mid];
        lg("CVMAP start: neo=%d t_neo=%d tidx=%u alt_tile=%d %ux%u pitch=%u one=0x%zx align64=0x%zx neo_pad=0x%zx "
           "neo_tiled=0x%zx mbase=%d ngame=%d ext_nm=%d lite=%d np=0x%x scan_lin=%d lin=[0x%llx,0x%llx)\n", g_is_neo,
           g_t_is_neo, tidx, (g_t_is_neo && tidx != 8u) ? 1 : 0, g_bw, g_bh, g_pitch, g_ext_one, a64, neo, neo_tiled_scan_bytes(),
           g_mbase, g_ngame, g_ext_nm, (int)g_cv_lite, (unsigned)g_cv_np, g_scan_lin, (unsigned long long)g_scan_lin_lo,
           (unsigned long long)g_scan_lin_hi);
        for (int i = 0; i < g_ngame && i < 16; i++) lg("CVMAP   game[%d] 0x%llx\n", i, (unsigned long long)g_buf[i]);
        for (int i = 0; i < g_ext_nm; i++) {
            char w[16];
            snprintf(w, sizeof(w), "ext[%d]", i);
            cvmap_vq(w, (uint64_t)(uintptr_t)g_ext_va[i], g_ext_one);
        }
        cvmap_vq("mid", m, g_ext_one);
        cvmap_vq("mid+one", m + g_ext_one, 0);       // the first byte past our scanout: unmapped = an overrun faults
        cvmap_vq("mid+0x833k", m + 0x833000u, 0);    // the CUSA04865 fault offset (runs B / forcefg60)
        cvmap_vq("ctl", (uint64_t)(uintptr_t)cv_ctl, CV_CTL_BYTES);
        static const char *const grp[5] = { "pool.scr", "pool.wgt", "pool.hist", "pool.code", "pool.depth" };
        for (int g = 0; g < 5; g++) cvmap_vq(grp[g], cv_addr(cv_np_start[g]), cv_np_start[g + 1] - cv_np_start[g]);
        cvmap_vq("cv_hist", (uint64_t)(uintptr_t)g_cv_hist, g_cv_hist_sz);
        cvmap_vq("work", (uint64_t)(uintptr_t)g_work, 0);
        cvmap_vq("pre_gpu", (uint64_t)(uintptr_t)g_pre_gpu, g_gpu_sz);
        lg("CVMAP   label=0x%llx\n", (unsigned long long)(uintptr_t)cv_label);
    }
    lg("CVMAP #%u path%u flip=%u game B[%u]=0x%llx mid[%u]=0x%llx slot=%u ctl_slot=0x%llx dwords=%u\n", g_cvmap_n, path,
       g_flips, game_idx, (unsigned long long)g_buf[game_idx], mid, (unsigned long long)g_buf[mid], slot,
       (unsigned long long)(uintptr_t)(cv_ctl ? cv_ctl + (size_t)slot * CV_SLOT_BYTES : NULL), n);
}
#else
#define cvmap_note(path, game_idx, mid, tidx, slot, n) ((void)0)
#endif

// One display group (CUSA02299). With reg_mode = 2 the late activation at frame 120 registered our buffer as a group of
// its own at the top index; the game's group carries the output format the game set on it (HDR10 PQ, 0x88740000, set
// at gameplay entry), ours did not, and the TV alternated a PQ and a non-PQ frame every refresh. Here our buffer joins
// the game's group, the layout the early start uses. VideoOut refuses to drop a group whose buffer is on screen
// (0x80290009), so the game's buffer goes off the screen first, with our buffer already allocated:
//   1. our buffer gets a copy of the game's buffer on screen and is registered alone at the top index (temporary group);
//   2. a CPU flip shows it, and the wait ends once VideoOut reports it on screen with no flip pending;
//   3. the game's group is dropped; 4. the game's buffers, at the same indices 0..ngame-1, and ours are registered as
//   one group; 5. a flip brings the game's buffer back from the one group; 6. the temporary group is dropped (retried
//   on the next flips while it is still on screen).
// When the copy cannot be made, steps 1-2 show the blank screen (index -1) instead. When the one group is refused (the
// temporary group holds our buffer at another index), the blank screen replaces the temporary group and the one group
// is tried once more. Any other failure ends in the separate group: the game's group back alone, ours alone at the top.
// VideoOut must give the one group the slot the game already knows (it keeps using that slot for its own attribute
// changes and unregister); any other slot undoes the one group the same way. Putting the game's group back is retried
// once. Every step's return code goes to the boot log. Other titles keep the separate group.
// Later, when the game registers its buffers at index 0 again (it dropped its slot, ours went with it), ours is
// registered again as a separate group at the top index (og2_game_reregistered).
static int g_og2 = -1;                   // -1 until the activation decides: 1 on CUSA02299, 0 elsewhere
static int g_og2_active = 0;             // 1 while our buffers live in the game's group
static int32_t g_game_attr_slot = 0;     // attribute slot VideoOut returned for the game's buffers at index 0
static int32_t g_og2_pend_slot = -1;     // temporary group still to drop
static int og2_copy(void *dst, const void *src, size_t n);   // CPU copy when both are mapped for the CPU; 1 = copied

static int32_t og2_flip(int32_t handle, int idx, int64_t arg)
{
    return vo_submit_flip_raw(handle, idx, 1u /*VSYNC*/, arg);
}

// Waits up to max_ms for a flip past count0 with nothing pending and idx on screen (any buffer for the blank, -1).
static int og2_wait(int32_t handle, int idx, uint64_t count0, int max_ms, VoFlipStatus *fs, int *waited)
{
    for (*waited = 0;; (*waited)++) {
        memset(fs, 0, sizeof(*fs));
        if (read_flip_status(handle, fs) != 0) return 0;
        if (fs->flipPendingNum <= 0 && fs->count > count0 && (idx < 0 || fs->currentBuffer == idx)) return 1;
        if (*waited >= max_ms) return 0;
        sceKernelUsleep(1000);
    }
}

// Puts the game's buffers back as their own group at 0..ngame-1 after its group was dropped, one retry; logs both tries.
static int32_t og2_game_back(int32_t h, void *const *all, int32_t game_slot)
{
    int32_t rr = -1;
    for (int k = 0; k < 2 && rr < 0; k++) {
        rr = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                           h, 0, all, g_ngame, &g_attr);
        STAGE("onegroup: the game's group back alone (try %d) = 0x%08x (the game knows slot %d)", k + 1, (unsigned)rr, (int)game_slot);
    }
    if (rr >= 0) g_game_attr_slot = rr;
    else lg("onegroup: the game's group could not be registered again (0x%08x): its flips will fail\n", (unsigned)rr);
    return rr;
}

// Returns 1: one group at 0..ngame+nm-1 (*slot); 2: ours alone at base, registered here (*slot); 0: nothing of ours
// registered here (other title, or stopped before any change, or the game's group put back), the caller goes on as before.
static int safe_one_group(uint32_t handle, void *const *ext, int nm, int base, int32_t *slot)
{
    if (g_og2 < 0) g_og2 = vcfg_in_family(g_title_id, "CUSA02299") ? 1 : 0;
    if (!g_og2) return 0;
    if (g_cv_720) return 0;   // canvas_720: the 1280x720 surface is a group of its own
    if (g_scan_lin) return 0;   // scan_lin: the linear scanout is a group of its own (one group = one attribute set)
    int32_t h = (int32_t)handle;
    int n = g_ngame + nm;
    const char *why = NULL;
    STAGE("onegroup: try at frame %u: handle=%u ngame=%d nm=%d base=%d game slot=%d", g_flips, handle, g_ngame, nm, base,
          (int)g_game_attr_slot);
    if (g_ngame < 1 || nm < 1 || n > 8) why = "buffer count";
    for (int i = 0; !why && i < g_ngame; i++) if (!g_buf[i]) why = "a game buffer address is unknown";
    for (int i = g_ngame; !why && i < n; i++) if (g_buf[i]) why = "index in use";
    if (!why && g_game_idx_hi > g_ngame) why = "the game uses indices above its group";
    if (!why && (base < n || base + nm > 16)) why = "temporary indices overlap the one group";
    VoFlipStatus fs;
    int waited = 0, pend = -1, gcq = -1;
    while (!why) {
        memset(&fs, 0, sizeof(fs));
        if (read_flip_status(h, &fs) != 0) { why = "GetFlipStatus failed"; break; }
        pend = fs.flipPendingNum; gcq = fs.gcQueueNum;
        if (pend <= 0 && gcq <= 0) break;
        if (waited >= 100) { why = "flips still pending after 100 ms"; break; }
        sceKernelUsleep(1000);
        waited++;
    }
    if (why) {
        STAGE("onegroup: not tried (%s; pending=%d gcQueue=%d after %d ms)", why, pend, gcq, waited);
        lg("onegroup: not tried (%s)\n", why);
        return 0;
    }
    int cur = fs.currentBuffer;
    int64_t arg = fs.flipArg;
    uint64_t c0 = fs.count;
    // the surface as allocated: a tiled surface spans align64(height) rows (safe_surface_stride), never past one buffer
    size_t bytes = (size_t)g_pitch * (size_t)((g_bh + 63u) & ~63u) * 4u;
    size_t one = safe_surface_stride();
    if (one && bytes > one) bytes = one;
    int copied = 0;
    if (cur >= 0 && cur < g_ngame) {
        copied = 1;
        for (int i = 0; i < nm; i++) copied &= og2_copy(ext[i], (const void *)(uintptr_t)g_buf[cur], bytes);
    }
    STAGE("onegroup: on screen buf %d (flip count %llu, arg %lld), copy into ours (%zu bytes) = %d -> %s", cur,
          (unsigned long long)c0, (long long)arg, bytes, copied, copied ? "temporary group" : "blank screen");
    int32_t t = -1, fr, ur, r, ut;
    int ok;
    if (copied) {
        t = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                          h, base, ext, nm, &g_attr);
        STAGE("onegroup: step 1 register(temporary group, ours at %d) = 0x%08x", base, (unsigned)t);
        if (t < 0) return 0;
        fr = og2_flip(h, base, arg);
        ok = fr == 0 && og2_wait(h, base, c0, 100, &fs, &waited);
        STAGE("onegroup: step 2 flip(ours %d) = 0x%08x, on screen=%d after %d ms (current %d, pending %d)", base, (unsigned)fr, ok,
              waited, (int)fs.currentBuffer, (int)fs.flipPendingNum);
        if (!ok) {
            *slot = t;
            STAGE("onegroup: kept the separate group (slot %d, ours at %d)", (int)t, base);
            return 2;
        }
    } else {
        fr = og2_flip(h, -1, arg);
        ok = fr == 0 && og2_wait(h, -1, c0, 100, &fs, &waited);
        STAGE("onegroup: step 2 flip(blank) = 0x%08x, done=%d after %d ms (current %d, pending %d)", (unsigned)fr, ok, waited,
              (int)fs.currentBuffer, (int)fs.flipPendingNum);
        if (!ok) {
            STAGE("onegroup: kept the separate group (the blank flip did not complete)");
            return 0;
        }
    }
    c0 = fs.count;
    const int32_t game_slot = g_game_attr_slot;   // the slot the game keeps using after this
    ur = sceVideoOutUnregisterBuffers(h, game_slot);
    STAGE("onegroup: step 3 unregister(game slot %d) = 0x%08x", (int)g_game_attr_slot, (unsigned)ur);
    if (ur != 0) {
        if (t >= 0) { *slot = t; return 2; }
        return 0;
    }
    void *all[8];
    for (int i = 0; i < g_ngame; i++) all[i] = (void *)(uintptr_t)g_buf[i];
    for (int i = 0; i < nm; i++) all[g_ngame + i] = ext[i];
    r = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                      h, 0, all, n, &g_attr);
    STAGE("onegroup: step 4 register(0..%d, %d game + %d ours) = 0x%08x", n - 1, g_ngame, nm, (unsigned)r);
    if (r < 0 && t >= 0) {
        fr = og2_flip(h, -1, arg);
        ok = fr == 0 && og2_wait(h, -1, c0, 100, &fs, &waited);
        ut = ok ? sceVideoOutUnregisterBuffers(h, t) : -1;
        STAGE("onegroup: step 4b flip(blank) = 0x%08x done=%d, unregister(temporary slot %d) = 0x%08x", (unsigned)fr, ok, (int)t,
              (unsigned)ut);
        if (ut == 0) {
            t = -1;
            c0 = fs.count;
            r = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                              h, 0, all, n, &g_attr);
            STAGE("onegroup: step 4c register(0..%d) again = 0x%08x", n - 1, (unsigned)r);
        }
    }
    if (r >= 0 && r != game_slot) {
        // the game would keep addressing its old slot: undo the one group
        int32_t ur2 = sceVideoOutUnregisterBuffers(h, r);
        STAGE("onegroup: one group got slot %d, the game knows slot %d: unregister(%d) = 0x%08x", (int)r, (int)game_slot, (int)r,
              (unsigned)ur2);
        lg("onegroup: one group got slot %d, the game knows slot %d: unregister(%d) = 0x%08x\n", (int)r, (int)game_slot, (int)r,
           (unsigned)ur2);
        if (ur2 == 0) r = -1;
    }
    if (r < 0) {
        int32_t rr = og2_game_back(h, all, game_slot);
        lg("onegroup: one group not kept, the game's group back alone = 0x%08x\n", (unsigned)rr);
        if (t >= 0) { *slot = t; return 2; }
        return 0;
    }
    g_game_attr_slot = r;
    g_og2_active = 1;
    *slot = r;
    int show = (cur >= 0 && cur < g_ngame) ? cur : -1;
    if (show >= 0) {
        fr = og2_flip(h, show, arg);
        ok = fr == 0 && og2_wait(h, show, c0, 100, &fs, &waited);
        STAGE("onegroup: step 5 flip(game buf %d in the one group) = 0x%08x, on screen=%d after %d ms", show, (unsigned)fr, ok,
              waited);
    }
    if (t >= 0) {
        ut = sceVideoOutUnregisterBuffers(h, t);
        STAGE("onegroup: step 6 unregister(temporary slot %d) = 0x%08x%s", (int)t, (unsigned)ut,
              ut ? " (retried on the next flips)" : "");
        if (ut != 0) g_og2_pend_slot = t;
    }
    STAGE("onegroup: one group, slot %d, indices 0..%d (ours from %d)", (int)r, n - 1, g_ngame);
    lg("onegroup: one group, slot %d, indices 0..%d (ours from %d)\n", (int)r, n - 1, g_ngame);
    return 1;
}

// On the game's flips after the activation: drops the temporary group once it is off the screen (up to 600 tries).
static void og2_tick(int32_t handle)
{
    if (g_og2_pend_slot < 0) return;
    static int tries = 0;
    int32_t ut = sceVideoOutUnregisterBuffers(handle, g_og2_pend_slot);
    tries++;
    if (ut == 0 || tries >= 600) {
        STAGE("onegroup: unregister(temporary slot %d) = 0x%08x after %d more tries", (int)g_og2_pend_slot, (unsigned)ut, tries);
        g_og2_pend_slot = -1;
    }
}

// The game registered its buffers at index 0 again while ours were in its group: VideoOut dropped ours with the group it
// unregistered, so they are registered again alone at the top index, as the separate group of the late activation.
// attr: the game's new attributes (NULL keeps ours). Returns 1 when ours are registered again, 0 when frame generation
// stops (g_mbuf_state = -1, frames stay native). game_hi: the game's highest index + 1.
static int og2_game_reregistered(int32_t handle, const VoAttr *attr, int game_hi)
{
    if (!g_og2_active) return 0;
    g_og2_active = 0;
    int old = g_mbase, base = 16 - g_ext_nm;
    for (int i = 0; i < g_ext_nm && old + i < 16; i++)
        if (old + i >= game_hi && g_buf[old + i] == (uint64_t)(uintptr_t)g_ext_va[i]) g_buf[old + i] = 0;
    int32_t r1 = -1;
    if (g_ext_nm >= 1 && base >= game_hi) {
        if (attr) { g_ext_attr = *attr; scan_lin_attr(&g_ext_attr); }
        r1 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                           handle, base, g_ext_va, g_ext_nm, &g_ext_attr);
    }
    STAGE("onegroup: the game registered 0..%d again, ours (were at %d) registered alone at %d = 0x%08x", game_hi - 1, old, base,
          (unsigned)r1);
    lg("onegroup: the game registered 0..%d again, ours (were at %d) registered alone at %d = 0x%08x\n", game_hi - 1, old, base,
       (unsigned)r1);
    if (r1 < 0) {
        g_mbuf_state = -1;
        g_ext_attr_slot = -1;
        g_scan_lin_lo = 0; g_scan_lin_hi = 0;   // ours are no longer registered: no linear range
        if (g_nbuf > game_hi) g_nbuf = game_hi;
        return 0;
    }
    g_ext_attr_slot = r1;
    g_mbase = base;
    for (int i = 0; i < g_ext_nm; i++) g_buf[base + i] = (uint64_t)(uintptr_t)g_ext_va[i];
    g_nbuf = base + g_ext_nm;
    return 1;
}

#ifdef VCFG_NETPOOL
static int np_pool_present(void)
{
    if (__atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE) == NP_READY) return 1;
    static const char *const paths[3] = {
        NP_DIR "/physhm-d.cbeat",
        NP_DIR "/physhm-d.ready",
        NP_DIR "/physhm_creator.bin"
    };
    for (int i = 0; i < 3; i++) {
        int fd = sceKernelOpen(paths[i], 0, 0);
        if (fd >= 0) {
            sceKernelClose(fd);
            return 1;
        }
    }
    return 0;
}

static void np_auto_arm(int forced)
{
    g_np.on = 1;
    g_np.forced = forced;
    size_t i = 0;
    for (; i + 1u < sizeof(g_np.title) && g_title_id[i]; i++) g_np.title[i] = g_title_id[i];
    g_np.title[i] = 0;
}

static int np_auto_step2_defer(void)
{
    if (!g_auto_canvas || g_np.on || g_auto_np_tried) return 0;
    if (np_strike_read()) {
        STAGE("safe mode frame %u: step 2 skipped netpool (.nopool exists for %s)", g_flips, g_title_id);
        return 0;
    }
    if (!np_pool_present()) {
        STAGE("safe mode frame %u: step 2 skipped netpool (no external physhm pool/creator installed)", g_flips);
        return 0;
    }
    g_auto_np_tried = 1;
    g_np_hold_t0 = 0;
    g_np_hold_over = 0;
    np_auto_arm(0);
    np_start();
    g_safe_done = 0;
    g_np_deferred = 1;
    g_auto_np_waiting = 1;
    STAGE("safe mode frame %u: step 2 CANVAS LOWMEM -> starting netpool and deferring activation", g_flips);
    lg("safe mode: frame %u CANVAS LOWMEM -> auto step 2 trying external netpool\n", g_flips);
    return 1;
}
#endif

static void ladder_record_cv_shortfall(size_t one, const char *why)
{
    size_t flex_av = 0;
    int fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
    int flex_ok = CV_LITE_FLEX_BYTES && fq == 0 && flex_av >= CV_LITE_FLEX_BYTES + CV_LITE_FLEX_MARGIN;
    int ring_ok = flex_ok && canvas_ring_ok();
    size_t min_pool = ring_ok ? CV_LITE_POOL_RING : (flex_ok ? CV_LITE_POOL_HIST : CV_POOL_BYTES);
    size_t rest = min_pool + CV_CTL_BYTES + GPU_SZ_BASE;
    size_t need = 0, have = 0;
    if (g_pre_mem && g_pre_size >= one) {
        need = rest;
        have = dm_avail(0x10000u);
    } else {
        size_t scan = (one + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
        need = scan + (rest > 0x400000u ? rest : 0x400000u);
        have = dm_avail(0x200000u);
    }
    size_t sh = need > have ? (need - have) : 0u;
    snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "%s", why ? why : "CANVAS LOWMEM");
    g_cv_fail_need = need;
    g_cv_fail_free = have;
    g_cv_fail_short = sh;
    g_cv_short_10th_mb = sh ? (uint32_t)(((uint64_t)sh * 10ull + 0xFFFFFull) >> 20) : 0u;
    if (sh && !g_cv_short_10th_mb) g_cv_short_10th_mb = 1u;
}

#ifdef LOG_DIR
static void classic_memo_path(char *out, size_t cap)
{
    snprintf(out, cap, LOG_DIR "/classic-%s.auto", g_title_id);
}

// betafix A: the one rule for "plugin_load starts classic 2.36 from classic-<CUSA>.auto". plugin_load reads the memo
// with it, and the frame-120 ladder uses this launch's answer (g_memo_boots) as the forecast for the next launch: the
// player is told "classic next launch" only when the next launch with the same console state would honour the memo
// (beta14: the memo was ignored whenever netpool was armed, and 'classic next launch' was shown 14 times for nothing).
static int g_memo_boots = 0;
// ENGSEL (fgpath.h): the launcher's FG path asked (fg_path in config-<CUSA>.ini), the one this start uses, why not
static int g_fgp_want = 0, g_fgp = 0;
static int g_fgp_base = 0;   // CLASSIC came from fgp_base_classic (built-in list, base PS4), not from the launcher
static const char *g_fgp_why = 0;
static int classic_memo_boots(int neo, int auto_canvas, int m, int bench, int cls_title, int np_armed)
{
    return neo <= 0 && auto_canvas && m == 8 && !bench && !cls_title && !np_armed;
}

static int classic_memo_read(char *out, size_t cap)
{
    char p[96];
    classic_memo_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) {
        if (out && cap) out[0] = 0;
        return 0;
    }
    char b[160];
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    while (n > 0 && (b[n - 1] == '\n' || b[n - 1] == '\r')) b[--n] = 0;
    if (out && cap) snprintf(out, cap, "%s", b);
    return 1;
}

static void classic_memo_write(const char *why, uint32_t fmt)
{
    char p[96], line[192];
    classic_memo_path(p, sizeof(p));
    int n = snprintf(line, sizeof(line),
                     "%s need=0x%zx free=0x%zx short=0x%zx (%u.%uMB) fmt=0x%08x %ux%u neo=%d\n",
                     why ? why : "CANVAS LOWMEM", g_cv_fail_need, g_cv_fail_free, g_cv_fail_short,
                     g_cv_short_10th_mb / 10u, g_cv_short_10th_mb % 10u, fmt, g_bw, g_bh, (int)g_is_neo);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(line)) n = (int)(sizeof(line) - 1u);
    int fd = sceKernelOpen(p, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd >= 0) {
        sceKernelWrite(fd, line, (size_t)n);
        sceKernelClose(fd);
    }
}

// Frame INJECT_AFTER_FLIPS on a Pro: a stale CANVAS RES memo (classic_memo_res_stale) is deleted; this start keeps
// its engine, the next one decides again.
static void classic_memo_res_check(void)
{
    char line[160];
    if (!classic_memo_read(line, sizeof(line)) || !classic_memo_res_stale(line, g_is_neo, g_bw, g_bh)) return;
    char p[96];
    classic_memo_path(p, sizeof(p));
    int r = sceKernelUnlink(p);
    STAGE("auto_canvas: frame %u output %ux%u differs from classic-%s.auto (%s) -> memo deleted (ret 0x%x), the next "
          "start tries the canvas", g_flips, g_bw, g_bh, g_title_id, line, (unsigned)r);
}
#else
static void classic_memo_write(const char *why, uint32_t fmt) { (void)why; (void)fmt; }
#define classic_memo_res_check() ((void)0)
#endif

static int (*g_late60_fallback)(uint32_t fmt) = 0;   // BETAFIX4 A: late60_fallback_write, set in plugin_load
static void ladder_memo_classic_step4(const char *why)
{
    uint32_t fmt = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
    if (!g_cv_fail_tag[0]) snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "%s", why ? why : "CANVAS LOWMEM");
    if (g_late60_active) {
        // BETAFIX4 A: late60_fallback_write (after this block) writes the frame-120 fallback for a memory refusal
        if (!(g_late60_fallback && g_late60_fallback(fmt))) {
            STAGE("safe mode frame %u: late60 canvas failed (%s, short=0x%zx) -> skipping classic-%s.auto, staying native + scan-only",
                  g_flips, g_cv_fail_tag, g_cv_fail_short, g_title_id);
            lg("safe mode: frame %u late60 canvas failed (%s, need=0x%zx free=0x%zx short=0x%zx) -> no classic memo on late start\n",
               g_flips, g_cv_fail_tag, g_cv_fail_need, g_cv_fail_free, g_cv_fail_short);
        }
        canvas_lite_drop();
        safe_refuse(why ? why : "CANVAS LOWMEM");
        return;
    }
    if (ss_on_refuse(why ? why : "CANVAS LOWMEM")) {
        STAGE("safe mode frame %u: canvas failed (%s, short=0x%zx) -> scanout-%s.early instead of classic-%s.auto",
              g_flips, g_cv_fail_tag, g_cv_fail_short, g_title_id, g_title_id);
        canvas_lite_drop();
        safe_refuse(why ? why : "CANVAS LOWMEM");
        return;
    }
    classic_memo_write(g_cv_fail_tag, fmt);
    g_ladder_wrote_memo = 1;
    STAGE("safe mode frame %u: canvas failed (%s, short=0x%zx) -> wrote classic-%s.auto for next launch, refusing canvas this launch",
          g_flips, g_cv_fail_tag, g_cv_fail_short, g_title_id);
    lg("safe mode: frame %u canvas failed (%s, need=0x%zx free=0x%zx short=0x%zx) -> wrote classic-%s.auto (classic from next launch)\n",
       g_flips, g_cv_fail_tag, g_cv_fail_need, g_cv_fail_free, g_cv_fail_short, g_title_id);
    canvas_lite_drop();
    safe_refuse(why ? why : "CANVAS LOWMEM");
}

#ifdef PRODIAG_ENABLED
static void pro_try_strike_path(char *out, size_t cap)
{
    snprintf(out, cap, LOG_DIR "/%s-%s.strike", g_pro_strike_kind, g_title_id);   // PROPATH: pro_try / pro_cls
}

static int pro_try_strike_read(char *reason, size_t cap)
{
    if (reason && cap) reason[0] = 0;
    char p[96];
    pro_try_strike_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    char b[64] = {0};
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    while (n > 0 && (b[n - 1] == '\n' || b[n - 1] == '\r')) b[--n] = 0;
    if (reason && cap) snprintf(reason, cap, "%s", b[0] ? b : "strike");
    return 1;
}

static int pro_try_strike_write(const char *why)
{
    char p[96], b[80];
    pro_try_strike_path(p, sizeof(p));
    int n = snprintf(b, sizeof(b), "%s\n", (why && why[0]) ? why : "strike");
    size_t len = (n > 0) ? ((size_t)n < sizeof(b) ? (size_t)n : sizeof(b) - 1u) : 0u;
    int fd = sceKernelOpen(p, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0 || !len) {
        if (fd >= 0) sceKernelClose(fd);
        return 0;
    }
    long wr = (long)sceKernelWrite(fd, b, len);
    int cr = sceKernelClose(fd);
    if (wr != (long)len || cr < 0) {
        sceKernelUnlink(p);
        return 0;
    }
    return 1;
}

static void pro_try_strike_clear(void)
{
    char p[96];
    pro_try_strike_path(p, sizeof(p));
    sceKernelUnlink(p);
}

// 0 off, 1 the try mode, 2 the old conservative classic trial (prodiag.h pro_try_flag_mode)
static int pro_try_read_flag(void)
{
    char buf[256] = {0};
    int fd = sceKernelOpen(PRO_TRY_FILE, 0, 0);
    if (fd < 0) return 0;
    long n = (long)sceKernelRead(fd, buf, sizeof(buf) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    buf[n] = 0;
    return pro_try_flag_mode(buf, g_title_id);
}

// PROTRY: the Pro reason on screen, from the same code that refused (g_pro_gate_code); the ladder adds no second text.
// try off: the offer is said once per console (LOG_DIR/pro_try_told), later starts get the short line.
static void pro_gate_say(void)
{
    int code = g_pro_gate_code;
    uint32_t a = (uint32_t)code & 0xffu, b = 0;
    if (code == PRO_G_OFF) {
        int fd = sceKernelOpen(LOG_DIR "/pro_try_told", 0, 0);
        if (fd >= 0) { sceKernelClose(fd); a |= 0x100u; }
        else {
            fd = sceKernelOpen(LOG_DIR "/pro_try_told", 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
            if (fd >= 0) { sceKernelWrite(fd, "1\n", 2); sceKernelClose(fd); }
        }
    } else if (code == PRO_G_FMT) {
        b = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
    } else {
        b = (g_bw << 16) | (g_bh & 0xffffu);
    }
    vn_event_full(VN_PRO, a, b, NULL);
    g_pro_gate_said = 1;
    g_ladder_notified = 1;
    g_ladder_inert_ik = vn_inert_kind(g_inert_reason);
}

static void pro_gate_refuse(void)
{
    const char *tag = pro_gate_tag(g_pro_gate_code);
    if (!tag) tag = "PRO";
    snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "%s", tag);
    safe_refuse(tag);
    pro_gate_say();
}
#endif

// Called once on the game's flip thread at frame INJECT_AFTER_FLIPS, after the config was read.
static void safe_try_activate(uint32_t handle)
{
    g_safe_done = 1;
    if (!g_auto_np_tried) g_auto_10bit_used = 0;
    g_ladder_wrote_memo = 0;
    g_cv_fail_tag[0] = 0;
    g_cv_fail_need = g_cv_fail_free = g_cv_fail_short = 0;
    g_cv_short_10th_mb = 0;
    g_cv_reserve_off = 1;   // canvas boot reserve: only while this check is pending
    STAGE("safe mode frame %u: check (title %s, %ux%u fmt=0x%x ngame=%d idx_hi=%d detected60=%d game_alloc_fail=%u)", g_flips,
          g_title_id, g_bw, g_bh, g_attr.format, g_ngame, g_game_idx_hi, g_detected_60fps, g_dbg_alloc_fail);
    STAGE("safe mode frame %u: free direct memory: largest block for align 0x10000 = 0x%zx, 0x200000 = 0x%zx (pool 0x%zx)", g_flips,
          dm_avail(0x10000), dm_avail(0x200000), (size_t)sceKernelGetDirectMemorySize());
    if (g_fg_off && !g_cfg.upscale && !g_cfg.overlay && !g_detected_60fps) {
        STAGE("safe mode: FG, Enhance and overlay all off -> nothing to set up");
        release_early_mem(); release_early_work(); release_early_gpu();
        return;
    }
    if (!g_fmt_supported) { char w[24]; snprintf(w, sizeof(w), "FMT 0x%x", g_attr.format); safe_refuse(w); return; }
    int pro_cv_ok = 0;   // PROTRY: a Pro start the normal canvas path may take (prodiag.h pro_gate); always 0 on a base PS4
#ifdef PRODIAG_ENABLED
    if (g_is_neo > 0 && g_canvas_mode) {
        g_pro_gate_code = pro_gate(1, g_pro_cv_try, g_pro_cv_struck, g_bw, g_bh, g_t_dfmt,
                                   g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format);
        pro_cv_ok = g_pro_gate_code == PRO_G_OK;
    }
#endif
    if (__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) &&
        (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) || !late60_alloc_quiet_now())) {
        safe_refuse(__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) ? "MEM HIBERNATING" : "GAME ALLOCATING");
        return;
    }
    if (g_auto_canvas && g_canvas_mode && g_detected_60fps) {
        safe_refuse("60FPS NATIVE");
        return;
    }
    if (g_canvas_mode)
        lg("canvas memory at frame %u: free 0x%zx (2 MB blocks 0x%zx), need 0x%x, ours 0x%zx, tight %d, game shaves %d (0x%zx), "
           "reserve answers 8 MB %u canvas %u, scanout dfmt %u\n", g_flips, dm_avail(0x10000), dm_avail(0x200000),
           0x800000u + CV_POOL_BYTES + CV_CTL_BYTES + GPU_SZ, g_pre_size, g_mem_tight, g_shave_n, total_shaved_bytes(),
           g_avail_reserve_n, g_cv_boot_reserve_n, g_t_dfmt);
    if (g_canvas_mode && g_ss_held)
        lg("scanout_share at frame %u: display reserve %s (0x%zx at phys 0x%lx since plugin_load), game DirectMemory free "
           "64K 0x%zx 2M 0x%zx\n", g_flips, g_pre_mem ? "held" : "given back to the game by a valve", g_pre_size,
           g_pre_mem_phys, dm_avail(0x10000), dm_avail(0x200000));
#ifdef CV_10BIT_FORMAT
    if (g_auto_canvas && g_canvas_mode && !g_cv_10bit && !g_detected_60fps &&
        (!g_is_neo || pro_cv_ok) && g_bw == 1920u && g_bh == 1080u &&
        g_t_dfmt == 9u && g_cv_scanout_fmt == CV_10BIT_FORMAT) {
        g_cv_10bit = 1;
        g_auto_10bit_used = 1;
        STAGE("safe mode frame %u: step 3 auto-enabled canvas_10bit for 2_10_10_10 fmt=0x%x (~30 fps)", g_flips, g_cv_scanout_fmt);
    }
#endif
    if (g_canvas_mode && ((g_is_neo && !pro_cv_ok) || g_bw != 1920u || g_bh != 1080u || !cv_dfmt_ok(g_t_dfmt, g_cv_scanout_fmt))) {
#ifdef PRODIAG_ENABLED
        if (g_is_neo > 0 && !pro_cv_ok && !(g_pro_auto && g_pro_gate_code >= PRO_G_RES)) {   // PROTRY: the Pro reason
            pro_gate_refuse();
            return;
        }
        // PROPATH: FG PATH AUTO on a Pro, a frame the canvas cannot take (resolution / HDR PQ / format): the base route
        // below - classic-<title>.auto, classic 2.36 from the next start (fgp_pro_start reads the memo on a Pro)
#endif
        if (!g_auto_canvas || !g_ladder_canvas_boot || !fg_res_supported(g_bw, g_bh) || g_ngame < 2 || g_ngame > 8) {
            safe_refuse("CANVAS FORMAT");
            return;
        }
        const char *fwhy = (g_cv_scanout_fmt == 0x88740000u || g_attr.format == 0x88740000u) ? "CANVAS HDR PQ" :
                           (g_is_neo && !pro_cv_ok && !g_pro_auto) ? "CANVAS NEO" :
                           (g_bw != 1920u || g_bh != 1080u) ? "CANVAS RES" : "CANVAS FORMAT";
        snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "%s", fwhy);
        if (g_is_neo > 0 && !g_pro_auto) {
            // Pro outside FG PATH AUTO: no classic-<CUSA>.auto (NEW never reads it).
            safe_refuse(fwhy);
            return;
        }
        ladder_memo_classic_step4(fwhy);
        return;
    }
    if (g_canvas_mode && g_t_dfmt == 9u)
        STAGE("safe mode frame %u: canvas on the 2_10_10_10 scanout fmt=0x%x (canvas_10bit)", g_flips, g_attr.format);
    g_cv_lite = 0;
    g_cv_720 = g_canvas_mode && canvas_720_flag();   // experiment, /data/bb_probe/canvas_720: generated frame 1280x720
    if (g_canvas_mode) {
        size_t one_cv = g_cv_720 ? CV_720_SURFACE : scan_surface_stride();
        // the full pool is DirectMemory only, checked here (before the scanout): full whenever it fits (also when the
        // memory is marked tight), else lite, else pc-lite (flag canvas_pcl), else CANVAS LOWMEM (no generic classic
        // fallback, variant B; CUSA13323 and CUSA10249 start classic from plugin_load, cv_classic_title)
        int force_pcl = canvas_pcl_flag() == 2;   // 'force' in /data/bb_probe/canvas_pcl (titles in mv_fg only)
        int np_layout = 0;
#ifdef VCFG_NETPOOL
        // netpool: a ready pool takes the canvas groups first; the fit is then pool + free game memory (np_fit)
        if (g_np.on) np_layout = canvas_np_choose(force_pcl || (g_cv_720 && !np_720_flag()) ? 0 : one_cv);
#endif
        if (np_layout) {
            // the pool holds the canvas: no full / lite / pc-lite choice in game memory
        } else if (g_cv_720 || force_pcl || !one_cv || !canvas_dm_fits(one_cv, CV_POOL_BYTES)) {
            g_cv_lite = canvas_lite_choose(one_cv, force_pcl);
            int full_fits = canvas_dm_fits(scan_surface_stride(), CV_POOL_BYTES);   // also when tight
            if (!g_cv_lite && force_pcl && !g_cv_720 && full_fits) {
                lg("canvas pc-lite force: no room for it, full canvas\n");
            } else if (!g_cv_lite && g_cv_720 && full_fits) {
                lg("canvas_720: no room for the lite layout, full 1080p canvas\n");
                g_cv_720 = 0;
#ifdef VCFG_NETPOOL
            } else if (!g_cv_lite && np_auto_step2_defer()) {
                g_cv_720 = 0;
                return;
#endif
            } else if (!g_cv_lite && g_auto_canvas && g_ladder_canvas_boot) {
                g_cv_720 = 0;
                ladder_record_cv_shortfall(scan_surface_stride(), "CANVAS LOWMEM");
                ladder_memo_classic_step4("CANVAS LOWMEM");
                return;
            } else if (!g_cv_lite) {
                g_cv_720 = 0;
                safe_refuse("CANVAS LOWMEM");
                return;
            }
        }
    }
    if (!fg_res_supported(g_bw, g_bh)) { char w[24]; snprintf(w, sizeof(w), "RES %ux%u", g_bw, g_bh); safe_refuse(w); return; }
    if (g_ngame < 2 || g_ngame > 8) { safe_refuse("BUFFERS"); return; }
    g_scan_lin = scan_lin_want();
    size_t one = scan_surface_stride();
    if (!one) { safe_refuse("SURFACE SIZE"); return; }
    if (g_cv_720) one = CV_720_SURFACE;
    if (g_t_is_neo)
        lg("SCANOUT: neo linear=%d one=0x%zx path=%s\n", (g_scan_lin || g_cv_720) ? 1 : 0, one,
           g_cv_720 ? "late_canvas720" : g_canvas_mode ? "late_canvas" : "late_classic");
    int hi = g_game_idx_hi > g_ngame ? g_game_idx_hi : g_ngame;
    int want_pcopy = !g_canvas_mode && ((g_cfg.present_copy == 1) || (g_cfg.present_copy == 0 && g_ngame == 2));
    int hi_res = (g_bw > 1920 || g_bh > 1080);
    int stream_3buf = (!want_pcopy &&
                       ((!g_known_game && g_dbg_allocs >= 32u) ||
                        vcfg_in_family(g_title_id, "CUSA09311") ||
                        vcfg_in_family(g_title_id, "CUSA18534") ||
                        vcfg_in_family(g_title_id, "CUSA10123")));
    // Find the highest contiguous range of unused buffer indices [free_base, free_end) in [g_ngame, 16).
    int free_base = hi < 16 ? hi : 16;
    int free_end = 16;
    if (free_base >= 16) {
        for (int e = 16; e > g_ngame; e--) {
            if (g_buf[e - 1] != 0) continue;
            int s = e - 1;
            while (s > g_ngame && g_buf[s - 1] == 0) s--;
            free_base = s;
            free_end = e;
            break;
        }
    }
    int avail_idx = free_end - free_base;
    int want = g_canvas_mode ? 1 : (want_pcopy ? (hi_res ? 4 : 6) : (stream_3buf ? 1 : (hi_res ? 2 : 3)));
    if (g_classic_lean && !want_pcopy && want > 1) {   // classic_lean: one mid buffer, as at RegisterBuffers
        lg("classic_lean: late mid buffers capped at 1 (was %d)\n", want);
        want = 1;
    }
#ifdef PRODIAG_ENABLED
    if (g_is_neo > 0 && g_pro_try && !g_canvas_mode) {
        want = 1;
        if (g_detected_60fps) {
            safe_refuse("60FPS NATIVE");
            return;
        }
        if (!pro_try_strike_write("armed")) {
            safe_refuse("PRO_TRY STRIKE IO");
            return;
        }
        __atomic_store_n(&g_pro_try_strike_armed, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_try_active, 1, __ATOMIC_RELEASE);
        memset(&g_pro_wd, 0, sizeof(g_pro_wd));
        g_pro_wd_last_mid_va = 0; g_pro_wd_last_slot = 0; g_pro_wd_last_seq = 0; g_pro_wd_last_bytes = 0;
        STAGE("PRODIAG pro_try: armed startup strike " LOG_DIR "/pro_cls-%s.strike (conservative classic 1-mid late-alloc)", g_title_id);
    }
    if (g_is_neo > 0 && g_pro_cls_off && !g_canvas_mode) {
        if (g_pro_cls_off == 2) {
            safe_refuse("PRO_TRY STRIKE IO");
            return;
        }
        // PROPATH: classic already failed on this Pro title (pro_cls-<CUSA>.strike): FG off, native (plugin_load made
        // this start a deferred one, so this check runs before any of our display memory is taken)
        safe_refuse("PRO CLASSIC STRIKE");
        vn_event_full(VN_PRO, PRO_N_CLS_OFF, 0u, NULL);
        g_ladder_notified = 1;
        g_ladder_inert_ik = vn_inert_kind(g_inert_reason);
        return;
    }
    if (g_is_neo > 0 && g_canvas_mode && pro_cv_ok) {
        // PROTRY strike guard (the pro_try strike file of the classic trial): written before the canvas takes the
        // screen, removed after PRO_CV_GOOD_FRAMES generated frames shown (pro_cv_note_good_fg_frame). A start that
        // ends earlier - crash, hang, the player closing it - leaves it, and the next start of this title is refused
        // (PRO TRY STRIKE) until the switch is turned off and on again (the launcher deletes the file) or a new
        // plugin version starts (check_title_version_upgrade). A later refusal of this start clears it (safe_refuse).
        if (!pro_try_strike_write("armed: canvas try did not reach 600 generated frames")) {
            safe_refuse("PRO TRY STRIKE IO");
            return;
        }
        __atomic_store_n(&g_pro_try_strike_armed, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_cv_good, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_cv_active, 1, __ATOMIC_RELEASE);
        STAGE("PROTRY: armed " LOG_DIR "/pro_try-%s.strike, the normal canvas path starts (removed after %u generated frames)",
              g_title_id, (unsigned)PRO_CV_GOOD_FRAMES);
    }
#endif
    if (g_canvas_mode && ((one + 0x1fffffu) & ~(size_t)0x1fffffu) + cv_pool_need() + CV_CTL_BYTES + GPU_SZ > CV_LIMIT) {
        if (g_auto_canvas && g_ladder_canvas_boot) {
            ladder_record_cv_shortfall(scan_surface_stride(), "CANVAS DISPLAY BUDGET");
            ladder_memo_classic_step4("CANVAS DISPLAY BUDGET");
            return;
        }
        safe_refuse("CANVAS DISPLAY BUDGET");
        return;
    }
    if (want > avail_idx) want = avail_idx;
    if (want < 1) { safe_refuse("NO INDICES"); return; }
    // Allocate display buffers (m) FIRST before g_pre_gpu / g_pre_work so our 2MB-aligned scanout allocation never
    // competes with GPU/work buffers (which can fall back to FlexibleMemory via alloc_flex_gpu).
    uint8_t *m = NULL; int nm = 0;
#ifdef VCFG_NETPOOL
    if (g_canvas_mode && g_cv_np_scan && !g_pre_mem) {   // poolbig: the scanout is in the pool (NP_FIT_SCAN), one buffer
        // Not cleared on the CPU (8 MB through the non-coherent pool view: 0.35-0.5 s on the flip thread and dirty
        // lines): the canvas flips to its buffer only after canvas_build returned a DCB that writes the whole generated
        // frame into it on the GPU, ordered before that flip (flip path: flip_idx = mid only when n != 0).
        m = (uint8_t *)(uintptr_t)g_cv_np_scan;
        nm = 1;
        g_np_mem = 1;
        np_logf("NETPOOL POOLBIG scanout %p (0x%zx bytes) taken from the pool, not CPU-cleared (the GPU writes it before "
                "its first flip)", (void *)m, one);
    }
#endif
    if (!m && g_pre_mem && g_pre_size >= one) {
        nm = (int)(g_pre_size / one);
        if (nm > want) nm = want;
        size_t used_pre = (one * (size_t)nm + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
        if (used_pre > 0 && used_pre < g_pre_size) {
            shrink_early_mem_to_ex(used_pre, 0);
        }
        m = (uint8_t *)g_pre_mem;
    }
    if (!m && g_t_is_neo && g_pre_mem && g_pre_size < one) {   // Neo only: base PS4 keeps its reserve as before
        // a reserve smaller than one scanout (a Neo path that stays tiled: 0xa00000 against an 8 MB reserve) cannot hold
        // it: given back to the game here instead of staying pinned beside the fresh allocation below
        lg("SCANOUT: early reserve 0x%zx < scanout 0x%zx: released\n", g_pre_size, one);
        STAGE("SCANOUT: early reserve 0x%zx < scanout 0x%zx: released", g_pre_size, one);
        release_early_mem();
    }
    // np_slim on the np720 netpool layout: the 720p scanout on the 64 KB grid (np_fit checked it there); alloc_mbufs
    // itself stays 2 MB. Everything else: 2 MB, as before.
    size_t mb_al = (g_np_slim && g_cv_720 && g_cv_np && one == CV_720_SURFACE) ? 0x10000u : 0x200000u;
    for (int n = want; !m && n >= 1; n = (n == 6 ? 4 : n - 1)) {   // 6, 4, 3, 2, 1
        size_t need = (one * (size_t)n + mb_al - 1u) & ~(mb_al - 1u);
        if (n > 1 && dm_avail(0x200000) < need + (128ull << 20)) continue;
        if (n == 1 && dm_avail(mb_al) < need + scan_margin()) continue;   // np_slim: NP_SLIM_MARGIN, not 4 MB
        if (mb_al != 0x200000u) {
            long ph = 0;
            g_dm_no_flex = 1;   // a scanout is DirectMemory only
            m = (uint8_t *)alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), need, mb_al, 3 /*WC_GARLIC*/, &ph);
            g_dm_no_flex = 0;
            lg("np_slim: np720 scanout on the 64 KB grid: len 0x%zx align 0x%zx -> %p phys 0x%lx (VideoOut 64 KB alignment "
               "unproven)\n", need, mb_al, (void *)m, m ? ph : 0L);
            if (m) {
                memset(m, 0, need);
                if (!g_pre_mem) { g_pre_mem = m; g_pre_size = need; g_pre_mem_phys = ph; }
            }
        } else {
            m = (uint8_t *)alloc_mbufs(need);
        }
        if (m) nm = n;
    }
    if (!m) {
        if (g_auto_canvas && g_ladder_canvas_boot && g_canvas_mode) {
            if (!g_cv_fail_tag[0]) ladder_record_cv_shortfall(scan_surface_stride(), "CANVAS LOWMEM");
            ladder_memo_classic_step4("NO DISPLAY MEM");
            return;
        }
        // One explained line for the launcher and triage: the smallest start (1 buffer + 4 MB headroom) did not fit.
        STAGE("NO MBUF: not enough display memory for FG on this title: need=0x%zx largest free 2M=0x%zx 64K=0x%zx "
              "surface=0x%zx %ux%u",
              ((one + 0x1FFFFFu) & ~(size_t)0x1FFFFFu) + scan_margin(), dm_avail(0x200000), dm_avail(0x10000), one,
              g_bw, g_bh);
        safe_refuse("NO DISPLAY MEM");
        return;
    }
    // Use early pre-reserved buffers if they survived boot; otherwise use FlexibleMemory first for stream_3buf titles
    // so late activation consumes 0 extra bytes of DirectMemory.
    size_t safe_flex_av = 0;
    // The memory valve gave our boot work block to the game (g_valve_work_yielded): the game's allocation is placed and
    // the work block no longer fits in DirectMemory. Classic then takes it from FlexibleMemory (below) without the 8 MB
    // headroom beside it (CUSA17722 base PS4: DirectMemory 0x110000, FlexibleMemory 0x200000 at frame 120). 0x48000
    // more covers the alignment retry of the work map (0x19C000) and a gpu block that falls back to flex (0x3C000).
    int valve_work_flex = 0;
    const size_t flex_need = WORK_SZ_8 + 0x48000u;
    int safe_fq = ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&safe_flex_av);
    if (!g_pre_work &&
#ifdef VCFG_NETPOOL
        !(g_cv_np & CV_NP_SCRATCH) &&   // netpool: the work block is the pool's scratch group (np_fit checked the rest)
#endif
        dm_avail(0x10000) < WORK_SZ_8 &&
        safe_fq == 0 && safe_flex_av < WORK_SZ_8 + 0x800000u &&
        !(valve_work_flex = g_valve_flex_on && !g_canvas_mode && g_valve_work_yielded && safe_flex_av >= flex_need)) {
        if (g_auto_canvas && g_ladder_canvas_boot && g_canvas_mode) {
            if (!g_cv_fail_tag[0]) ladder_record_cv_shortfall(scan_surface_stride(), "NO WORK MEM");
            ladder_memo_classic_step4("NO WORK MEM");
            return;
        }
        safe_refuse("NO WORK MEM");
        return;
    }
    if (valve_work_flex)
        STAGE("safe mode frame %u: work block after the memory valve: DirectMemory 0x%zx < 0x%x, from FlexibleMemory "
              "(free 0x%zx, 0x%zx left; no 8 MB headroom)", g_flips, dm_avail(0x10000), WORK_SZ_8, safe_flex_av,
              safe_flex_av - WORK_SZ_8);
#ifdef VCFG_SCAN_TAIL_STATE
    scan_tail_arm(m, nm, one);   // scan_tail: before the canvas pool is sized
#endif
    g_gpu_sz = gv_armed() ? GPU_SZ : GPU_SZ_BASE;
    if (!g_pre_gpu && (stream_3buf || (g_np_slim && g_cv_np && g_np_slim_own_flex))) {   // np_slim: the base block in FlexibleMemory first
        g_pre_gpu = alloc_flex_gpu(g_gpu_sz, g_gpu_sz);
        g_pre_gpu_phys = -1;
    }
    if (!g_pre_gpu) g_pre_gpu = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
    if (!g_pre_gpu) {
        g_pre_gpu = alloc_flex_gpu(g_gpu_sz, g_gpu_sz);
        g_pre_gpu_phys = -1;
    }
    if (!g_pre_gpu) {
        if (g_auto_canvas && g_ladder_canvas_boot && g_canvas_mode) {
            if (!g_cv_fail_tag[0]) ladder_record_cv_shortfall(scan_surface_stride(), "NO GPU MEM");
            ladder_memo_classic_step4("NO GPU MEM");
            return;
        }
        safe_refuse("NO GPU MEM");
        return;
    }
    if (g_canvas_mode && !g_pre_work) {
#ifdef VCFG_NETPOOL
        if (g_cv_np & CV_NP_SCRATCH) {   // netpool: the pool's scratch group is the work block (nothing of the game's)
            g_pre_work = (void *)(uintptr_t)g_cv_np_base[0];
            g_pre_work_phys = -1L;
            g_np_work = 1;
        } else
#endif
        {
        g_dm_no_flex = 1;   // the canvas pool never goes to FlexibleMemory (only the lite weights + code block)
        g_pre_work = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(),
                                   cv_pool_need(), 0x10000u, 3, &g_pre_work_phys);
        g_dm_no_flex = 0;
        }
        g_pre_work_sz = g_pre_work ? cv_pool_need() : 0u;
        g_work_garlic = g_pre_work != NULL && g_pre_work_phys >= 0;
        int lite_flex = g_cv_lite == 1 || g_cv_lite == 2;   // pc-lite (3 / 4): no FlexibleMemory block
        if (g_pre_work && lite_flex && !g_cv_flex) g_cv_flex = alloc_flex_gpu(CV_LITE_FLEX_BYTES, 0x10000u);
        if (g_pre_work && lite_flex && !g_cv_flex) {
            free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, "canvas lite pool");
            g_work_garlic = 0;
        }
#ifdef VCFG_NETPOOL
        // NOHIST form (16 MB pool only): this 8 MB block is NOT seen by the memory valve (hibernate_work_dm,
        // yield_early_dm_in_range and the step-2/4 gates all key on g_pre_work_phys, here -1 = the pool). Kept so on
        // purpose: the plugin asks the creator for 32 MB (physhm-d.go "32", NOHIST never occurs then), the valve is
        // shared by every title, and teaching it a second canvas block (release + re-allocation on recovery) is a
        // change of its own, untested on the console. With a 16 MB pool (owner's go = "16") the game holds ~25 MB less
        // than under the full DirectMemory canvas, but the valve cannot hand these 8 MB back to it; np_fit checked
        // that the block fits before this layout was chosen.
        if (g_pre_work && g_cv_np && !(g_cv_np & CV_NP_HISTORY) && !g_cv_hist) {   // the history beside a 16 MB pool
            g_dm_no_flex = 1;
            g_cv_hist = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), CV_CODE_OFFSET - CV_HISTORY_OFFSET, 0x10000u, 3,
                                       &g_cv_hist_phys);
            g_dm_no_flex = 0;
            g_cv_hist_sz = g_cv_hist ? CV_CODE_OFFSET - CV_HISTORY_OFFSET : 0u;
            if (!g_cv_hist) { canvas_work_free("canvas pool (no history block)"); g_work_garlic = 0; }
        }
        if (g_pre_work && !canvas_ctl_alloc()) {   // control block with the pool (DirectMemory only)
            canvas_work_free("canvas pool (no control block)");
            g_work_garlic = 0;
        }
#else
        if (g_pre_work && !canvas_ctl_alloc()) {   // control block with the pool (DirectMemory only)
            free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, "canvas pool (no control block)");
            g_work_garlic = 0;
        }
#endif
        if (!g_pre_work) {
            lg("canvas: pool 0x%zx (lite %d) or control not in DirectMemory (free 0x%zx), FlexibleMemory block %p\n",
               cv_pool_need(), g_cv_lite, dm_avail(0x10000u), g_cv_flex);
            if (g_auto_canvas && g_ladder_canvas_boot) {
                ladder_record_cv_shortfall(scan_surface_stride(), "CANVAS POOL");
                ladder_memo_classic_step4("CANVAS POOL");
                return;
            }
            canvas_lite_drop();
            safe_refuse("CANVAS POOL");
            return;
        }
    }
    if (!g_canvas_mode && !g_pre_work && (stream_3buf || valve_work_flex)) {
        g_pre_work = alloc_flex_gpu(WORK_SZ_8, 0x10000);
        g_pre_work_phys = -1;
        g_pre_work_sz = g_pre_work ? WORK_SZ_8 : 0;
        g_work_garlic = 0;
    }
    if (!g_canvas_mode && !g_pre_work) {
        g_pre_work = alloc_work_early(WORK_SZ_8, 3);
        g_work_garlic = (g_pre_work != NULL && g_pre_work_phys >= 0);
    }
    if (!g_canvas_mode && !g_pre_work) g_pre_work = alloc_work_early(WORK_SZ_8, 0);
    if (!g_pre_work) { safe_refuse("NO WORK MEM"); return; }
    if (valve_work_flex && g_pre_work_phys < 0) g_valve_flex_work = 1;
    int base = free_end - nm;   // top of the available index range: the game's own indices stay free
    if (base < free_base) { canvas_lite_drop(); safe_refuse("NO INDICES"); return; }
    void *ext[8];
    for (int i = 0; i < nm; i++) ext[i] = m + (size_t)i * one;
    int32_t r1 = -1;
    // canvas_720: our buffer is a linear 1280x720 surface in a group of its own (safe_one_group returns 0); g_attr holds its
    // attributes only for the RegisterBuffers below and g_ext_attr, the game's are restored right after
    VoAttr game_attr = g_attr;
    if (g_cv_720) { g_attr.width = 1280u; g_attr.height = 720u; g_attr.pitchInPixel = 1280u; g_attr.tilingMode = 1u; }
    if (g_scan_lin) g_attr.tilingMode = 1u;   // scan_lin: the game's size and pitch, linear (safe_one_group returns 0)
#ifdef VCFG_NETPOOL
    int og = g_np_mem ? 0 : safe_one_group(handle, ext, nm, base, &r1);   // poolbig: the pool scanout never joins the game's group
#else
    int og = safe_one_group(handle, ext, nm, base, &r1);   // 0: separate group below, 1: one group, 2: ours at base already
#endif
    int one_grp = (og == 1);
    if (one_grp) {
        base = g_ngame;
    } else if (og == 2) {
        STAGE("safe mode RegisterBuffers (late group at %d, %d x 0x%zx, by onegroup) = 0x%08x", base, nm, one, (unsigned)r1);
    } else {
        r1 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                           (int32_t)handle, base, ext, nm, &g_attr);
        if (r1 == (int32_t)0x80290010) {
            for (int sl = 1; sl < 4; sl++) sceVideoOutUnregisterBuffers((int32_t)handle, sl);
            r1 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                               (int32_t)handle, base, ext, nm, &g_attr);
        }
        STAGE("safe mode RegisterBuffers (late group at %d, %d x 0x%zx) = 0x%08x", base, nm, one, (unsigned)r1);
    }
#ifdef VCFG_NETPOOL
    if (r1 >= 0 && g_np_mem)
        np_logf("NETPOOL POOLBIG RegisterBuffers of the pool scanout %p = 0x%08x: ACCEPTED by VideoOut (index %d); a wrong "
                "picture from here on is the pool scanout", (void *)m, (unsigned)r1, base);
    if (r1 < 0 && g_np_mem) {   // poolbig: VideoOut does not take the pool as a display buffer: as before poolbig
        g_attr = game_attr;
        int glob = np_scan_refused_write(r1);
        np_logf("NETPOOL POOLBIG RegisterBuffers of the pool scanout = 0x%08x: refused by VideoOut, %s written, this "
                "launch ends as CANVAS LOWMEM", (unsigned)r1, glob ? NP_SCAN_REFUSED " (every title: scanout in game memory)" :
                "netpool_scan-<title>.refused (this title only: not the memory-type code 0x80290013)");
        ladder_record_cv_shortfall(scan_surface_stride(), "CANVAS LOWMEM");
        if (g_auto_canvas && g_ladder_canvas_boot) { ladder_memo_classic_step4("CANVAS LOWMEM"); return; }
        safe_refuse("CANVAS LOWMEM");
        return;
    }
#endif
    if (r1 < 0 && g_scan_lin) {
        lg("SCANOUT: VideoOut refused the linear group (0x%08x); /data/bb_probe/scan_tiled turns it off\n", (unsigned)r1);
        g_scan_lin = 0;
    }
    if (r1 < 0) { g_attr = game_attr; canvas_lite_drop(); safe_refuse("REGISTER FAILED"); return; }
    if (g_scan_lin) {   // from here every T# into our buffers is linear (fg8_table.h make_t_ex)
        g_scan_lin_lo = (uint64_t)(uintptr_t)m;
        g_scan_lin_hi = g_scan_lin_lo + (uint64_t)nm * (uint64_t)one;
    }
    g_ext_attr_slot = one_grp ? -1 : r1;   // -1: ours share the game's group (never unregistered on their own)
    g_ext_nm = nm <= 8 ? nm : 8;
    for (int i = 0; i < g_ext_nm; i++) g_ext_va[i] = ext[i];
    g_ext_one = one;
    g_ext_attr = g_attr;
    g_attr = game_attr;
    for (int i = 0; i < nm; i++) g_buf[base + i] = (uint64_t)(uintptr_t)ext[i];
    g_mbase = base;
    g_nbuf = base + nm;
    g_pcopy_avail = (want_pcopy && nm >= 4);
    g_pcopy_k = nm >= 6 ? 3 : (nm >= 4 ? 2 : 1);
    g_nmid = g_pcopy_avail ? g_pcopy_k : (nm < 3 ? nm : 3);
    g_mbuf_state = 1;
    // the 2-buffer history g_pbuf is not in the linear range: written tiled (fill_pcopy8_table), it keeps the Neo floor
    on_register_buffers_2buf(g_ngame, g_scan_lin ? safe_surface_stride() : one);
    int32_t rr = HOOK_CONTINUE(sceVideoOutSetFlipRate, int32_t (*)(int32_t, int32_t), (int32_t)handle, 0);
    g_safe_active = 1;
    if (g_canvas_mode && g_ss_memo_boot)
        STAGE("scanout_share: the reserved start is active at frame %u (reserve %s) -> scanout-%s.early kept", g_flips,
              g_ss_held ? "held, the scanout" : "not used", g_title_id);
    g_inert_reason[0] = 0;
    STAGE("safe mode activated at frame %u: nm=%d base=%d game flip rate was %d, SetFlipRate(0)=0x%08x", g_flips, nm, base,
          (int)g_game_flip_rate, (unsigned)rr);
    lg("safe mode: activated at frame %u (base=%d, extra=%d, SetFlipRate(0)=0x%08x)\n", g_flips, base, nm, (unsigned)rr);
#ifdef VCFG_NETPOOL
    if (g_np.on && g_canvas_mode) canvas_np_report(one, nm);
#endif
#if defined(CV_C236) && CV_C236
    if (g_canvas_mode) canvas_c236_setup("the canvas set-up at frame 120");
#endif
}


static uint64_t g_pace_next = 0;
// BETAFIX4 A (busy_memo.h gbm_late_decide): a late60 start refused for memory writes the frame-120 fallback, so the next
// start boots classic 2.36 (inert at 60 fps, FG at 30): classic-<title>.auto, netpool-<title>.nopool when the pool is
// on (plugin_load then skips the pool: gbm_pool_yields), one notice. 1 = written (step4 then refuses as before).
static int late60_fallback_write(uint32_t fmt)
{
    if (!gbm_late_decide(g_is_neo > 0 && !g_pro_auto, g_bench_enabled, g_auto_canvas, 1, strstr(g_cv_fail_tag, "LOWMEM") != NULL)) return 0;
    classic_memo_write(g_cv_fail_tag, fmt);
    int nopool = 0;
#ifdef VCFG_NETPOOL
    if (g_np.on) { np_strike_write(GBM_LATE_WHY); nopool = 1; }
#endif
    STAGE("safe mode frame %u: late60 canvas failed (%s, short=0x%zx) -> wrote classic-%s.auto%s: classic 2.36 from the "
          "next start (inert at 60 fps, FG at 30); native + scan-only this launch", g_flips, g_cv_fail_tag, g_cv_fail_short,
          g_title_id, nopool ? " + .nopool" : "");
    lg("safe mode: frame %u late60 canvas failed (%s, need=0x%zx free=0x%zx short=0x%zx) -> classic-%s.auto%s written, "
       "classic 2.36 from the next start\n", g_flips, g_cv_fail_tag, g_cv_fail_need, g_cv_fail_free, g_cv_fail_short,
       g_title_id, nopool ? " + .nopool" : "");
    vn_event_full(VN_LADDER_CLASSIC, g_cv_short_10th_mb, fmt, g_cv_fail_tag);
    return 1;
}
// Refresh period for the pacers: the measured one (exact), or the rounded rate until the first window is measured.
static uint32_t refresh_period_q8(void)
{
    uint32_t q = __atomic_load_n(&g_vb_win_q8, __ATOMIC_ACQUIRE);
    return q ? q : vb_period_q8_from_hz10(g_last_hz_x10);
}

// ---- q-cpucost (cpu_cost.h): opt-in cuts of the plugin's own CPU work and the CPU plugin line ----
static uint32_t g_cpu_ema_us;   // defined with the pacers' state below
int32_t sceVideoOutAddVblankEvent(OrbisKernelEqueue eq, int32_t handle, void *udata);
int32_t sceVideoOutAddFlipEvent(OrbisKernelEqueue eq, int32_t handle, void *udata);
static volatile uint32_t g_cc_mon_wakes, g_cc_mon_vb, g_cc_mon_flip, g_cc_mon_to, g_cc_mon_lat_n, g_cc_mon_lat_max;
static volatile uint64_t g_cc_mon_lat_sum;
static volatile uint32_t g_cc_io_wakes, g_cc_pad_wakes, g_cc_shq_polls, g_cc_pace_n, g_cc_pace_err_max;
static volatile uint64_t g_cc_spin_us, g_cc_pace_err_sum;
static volatile uint64_t g_cc_io_cpu_us, g_cc_pad_cpu_us;   // cumulative thread CPU of the io and pad threads (us)
static uint64_t g_cc_off_rel = 0;                           // framegen=0: when the game's SubmitAndFlip returned (us)
static uint32_t g_cc_off_n = 0, g_cc_off_sum_us = 0, g_cc_off_max_us = 0;   // hook thread only
static uint32_t g_cc_late_ema = 0;                          // pacer sleep lateness (hook thread only)
static int32_t g_cc_clk_rc = 0;                             // last refusal of a CPU clock (0: none)
#define CC_CLK_THREAD  14   // FreeBSD CLOCK_THREAD_CPUTIME_ID (the toolchain's time.h has the Linux numbers)
#define CC_CLK_PROCESS 15   // FreeBSD CLOCK_PROCESS_CPUTIME_ID (Sony's header names 15 PROCTIME: checked against CLOCK_PROF)
#define CC_CLK_PROF    2    // FreeBSD CLOCK_PROF: user + system time of the process

// CPU time of the calling thread or of the whole game process (us), through sceKernelClockGettime (declared without a
// prototype in the toolchain header, so it cannot be redeclared; the cast goes through void * to keep clang 19+
// -Wcast-function-type-mismatch quiet). 0, with the error code kept in g_cc_clk_rc, when the clock is refused.
static uint64_t cc_cpu_us(int32_t clk)
{
    if (!g_log) return 0u;
    struct timespec ts;
    memset(&ts, 0, sizeof(ts));
    int32_t rc = ((int32_t (*)(int32_t, struct timespec *))(void *)sceKernelClockGettime)(clk, &ts);
    if (rc) { g_cc_clk_rc = rc; return 0u; }
    return cc_ts_us((int64_t)ts.tv_sec, (int64_t)ts.tv_nsec);
}
static int cc_file(const char *name)
{
    char p[64];
    snprintf(p, sizeof(p), LOG_DIR "/%s_%s", name, g_title_id);
    int fd = sceKernelOpen(p, 0, 0666);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}
// Once, when the io thread starts (title known, outside plugin_load).
static void cc_read_cuts(void)
{
    g_cc_monev = cc_file("monev");
    g_cc_iolazy = cc_file("iolazy");
    g_cc_nospin = cc_file("nospin");
    // tracelite: lite is the trace default now (vcfg_trace.h); the old opt-in file changes nothing.
    g_cc_quiet = cc_file("quietlog");
    lg("cpu cuts: monev=%d iolazy=%d nospin=%d tracelite=%d quietlog=%d (files " LOG_DIR "/<cut>_%s)\n",
       g_cc_monev, g_cc_iolazy, g_cc_nospin, g_tr_lite, g_cc_quiet, g_title_id);
    g_fast_pace = cc_file("fastpace");
    lg("fast pace: %d (FG Fast: queue cut %.2f refreshes, phases 1/3 2/3 1/2; file " LOG_DIR "/fastpace_%s)\n",
       g_fast_pace, FAST_QCUT_Q8 / 256.0, g_title_id);
}

// Timer pacers: wait until the process-time counter reaches target. Today: sleep until 1 ms before it (nothing below
// 1.5 ms) and spin the rest. nospin: sleep the remaining time minus the measured lateness and return, never spin.
// Both measure the spin and how far from the target the game is released.
static void cc_wait_until(uint64_t target)
{
    uint64_t now = sceKernelGetProcessTimeCounter();
    if (now >= target || !g_freq) return;
    uint64_t rem_us = (target - now) * 1000000ull / g_freq;
    uint32_t s = g_cc_nospin ? cc_nospin_sleep_us(rem_us, g_cc_late_ema) : cc_spin_sleep_us(rem_us);
    if (s) {
        uint64_t a = sceKernelGetProcessTime();
        sceKernelUsleep(s);
        g_cc_late_ema = cc_late_ema(g_cc_late_ema, s, sceKernelGetProcessTime() - a);
    }
    if (!g_cc_nospin) {
        uint64_t s0 = sceKernelGetProcessTimeCounter();
        while (sceKernelGetProcessTimeCounter() < target) { }
        uint64_t s1 = sceKernelGetProcessTimeCounter();
        if (s1 > s0) g_cc_spin_us += (s1 - s0) * 1000000ull / g_freq;
    }
    uint64_t end = sceKernelGetProcessTimeCounter();
    uint64_t err = (end > target ? end - target : target - end) * 1000000ull / g_freq;
    g_cc_pace_n++;
    g_cc_pace_err_sum += err;
    if (err > g_cc_pace_err_max) g_cc_pace_err_max = err > 0xFFFFFFFFull ? 0xFFFFFFFFu : (uint32_t)err;
}

// Pending flips for a decision in the hook. With monev the monitor sleeps between vblanks, so its sample misses the
// flips the hook submitted since: read the raw status instead (one VideoOut call per decision, a few per frame).
static uint32_t cc_pending_flips(void)
{
    if (g_cc_monev && g_handle >= 0) {
        VoFlipStatus fs;
        memset(&fs, 0, sizeof(fs));
        if (read_flip_status(g_handle, &fs) == 0) return (uint32_t)(fs.flipPendingNum > 0 ? fs.flipPendingNum : 0);
    }
    return __atomic_load_n(&g_cur_pending_flips, __ATOMIC_ACQUIRE);
}

// monev: our own event queue on the game's handle, vblank + flip events (udata tells them apart). Returns 1 while
// vblank events are on; on any refusal the monitor polls as before.
static OrbisKernelEqueue g_cc_eq;
static int g_cc_eq_made = 0, g_cc_eq_vb = 0;
static int32_t g_cc_eq_h = -1;
static int cc_mon_attach(int32_t h)
{
    if (g_cc_eq_h == h) return g_cc_eq_vb;
    if (!g_cc_eq_made) {
        int32_t r = sceKernelCreateEqueue(&g_cc_eq, "bb_mon");
        if (r) { lg("monitor events: equeue 0x%08x -> polling as before\n", (unsigned)r); g_cc_monev = 0; return 0; }
        g_cc_eq_made = 1;
    }
    int32_t rv = sceVideoOutAddVblankEvent(g_cc_eq, h, CC_EV_VBLANK);
#if VCFG_2BUF_TEST
    int32_t rf = -1;   // test builds hook sceVideoOutAddFlipEvent to find the game's own waits: vblank events only
#else
    int32_t rf = sceVideoOutAddFlipEvent(g_cc_eq, h, CC_EV_FLIP);
#endif
    g_cc_eq_h = h;
    g_cc_eq_vb = rv == 0;
    lg("monitor events on handle %d: vblank 0x%08x flip 0x%08x -> %s\n", (int)h, (unsigned)rv, (unsigned)rf,
       g_cc_eq_vb ? "event wait" : "polling as before");
    if (!g_cc_eq_vb) g_cc_monev = 0;
    return g_cc_eq_vb;
}
// Monitor wait: 1 when a vblank event woke it (the vblank status then belongs to the vblank that just happened).
static int cc_mon_wait(void)
{
    if (g_cc_monev && g_handle >= 0 && cc_mon_attach(g_handle)) {
        OrbisKernelEvent ev[4];
        int32_t n = 0, vb = 0;
        OrbisKernelUseconds to = CC_MON_EV_TIMEOUT_US;
        int32_t rc = sceKernelWaitEqueue(g_cc_eq, ev, 4, &n, &to);
        if (rc == 0 && n > 0) {
            for (int32_t i = 0; i < n && i < 4; i++) {
                if (ev[i].udata == CC_EV_VBLANK) { vb = 1; g_cc_mon_vb++; }
                else if (ev[i].udata == CC_EV_FLIP) g_cc_mon_flip++;
            }
        } else if (rc == 0 || (uint32_t)rc == 0x8002003cu || (uint32_t)rc == 0x80020004u) {
            g_cc_mon_to++;   // timeout or interrupted: sample anyway
        } else {
            lg("monitor events: wait 0x%08x -> polling as before\n", (unsigned)rc);
            g_cc_monev = 0;
        }
        return vb;
    }
    sceKernelUsleep(CC_MON_POLL_US);
    return 0;
}
static void cc_mon_vblank_latency(uint64_t vb_t)
{
    uint64_t now = sceKernelGetProcessTime();
    uint64_t l = now > vb_t ? now - vb_t : 0u;
    if (l > 0xFFFFFFFFull) l = 0xFFFFFFFFull;
    g_cc_mon_lat_n++;
    g_cc_mon_lat_sum += l;
    if ((uint32_t)l > g_cc_mon_lat_max) g_cc_mon_lat_max = (uint32_t)l;
}
// Monitor window (2 s), debug log on: wake-ups per second of each plugin thread, their CPU and the game process's CPU,
// the pacer's spin and release error, the shallow queue's polls, the flight recorder's and klog's writes, the cuts on
// and the game's own time per frame. The same line with and without a cut file compares it in the same scene.
static void cc_window_log(uint64_t dt_us)
{
    static uint64_t last_mon, last_io, last_pad, last_proc, last_prof, last_tr_bytes;
    static uint32_t last_tr_flushes;
    static int primed = 0;
    uint64_t mon = cc_cpu_us(CC_CLK_THREAD), proc = cc_cpu_us(CC_CLK_PROCESS), prof = cc_cpu_us(CC_CLK_PROF);
    uint64_t io = __atomic_load_n(&g_cc_io_cpu_us, __ATOMIC_ACQUIRE), pad = __atomic_load_n(&g_cc_pad_cpu_us, __ATOMIC_ACQUIRE);
    uint32_t wk = __atomic_exchange_n(&g_cc_mon_wakes, 0u, __ATOMIC_ACQ_REL), vb = __atomic_exchange_n(&g_cc_mon_vb, 0u, __ATOMIC_ACQ_REL);
    uint32_t fl = __atomic_exchange_n(&g_cc_mon_flip, 0u, __ATOMIC_ACQ_REL), to = __atomic_exchange_n(&g_cc_mon_to, 0u, __ATOMIC_ACQ_REL);
    uint32_t ln = __atomic_exchange_n(&g_cc_mon_lat_n, 0u, __ATOMIC_ACQ_REL), lmax = __atomic_exchange_n(&g_cc_mon_lat_max, 0u, __ATOMIC_ACQ_REL);
    uint64_t lsum = __atomic_exchange_n(&g_cc_mon_lat_sum, 0ull, __ATOMIC_ACQ_REL);
    uint32_t iow = __atomic_exchange_n(&g_cc_io_wakes, 0u, __ATOMIC_ACQ_REL), pw = __atomic_exchange_n(&g_cc_pad_wakes, 0u, __ATOMIC_ACQ_REL);
    uint32_t shq = __atomic_exchange_n(&g_cc_shq_polls, 0u, __ATOMIC_ACQ_REL), pn = __atomic_exchange_n(&g_cc_pace_n, 0u, __ATOMIC_ACQ_REL);
    uint32_t pmax = __atomic_exchange_n(&g_cc_pace_err_max, 0u, __ATOMIC_ACQ_REL);
    uint64_t psum = __atomic_exchange_n(&g_cc_pace_err_sum, 0ull, __ATOMIC_ACQ_REL), spin = __atomic_exchange_n(&g_cc_spin_us, 0ull, __ATOMIC_ACQ_REL);
    uint32_t lines = __atomic_exchange_n(&g_cc_lines, 0u, __ATOMIC_ACQ_REL), kb = __atomic_exchange_n(&g_cc_klog_bytes, 0u, __ATOMIC_ACQ_REL);
    uint32_t trf = g_tr_flushes;
    uint64_t trb = g_tr_bytes;
    if (primed && g_log && dt_us) {
        double k = 1000.0 / (double)dt_us;   // us of CPU over the window -> ms per second
        lgd("CPU plugin: wake/s mon %.0f (vb %u flip %u to %u, vb lat avg %.0f max %u us) io %.0f pad %.0f | cpu ms/s mon %.2f "
            "io %.2f pad %.2f game process %.0f (prof %.0f) | pacer spin ms/s %.2f err avg %.0f max %u us (%u) | shq polls/s %.0f | "
            "trace %u flushes %.0f B/s | klog %.1f lines/s %.0f B/s | cuts %d%d%d%d%d clk 0x%x | own %.1f ms\n",
            cc_per_s(wk, dt_us), vb, fl, to, ln ? (double)lsum / ln : 0.0, lmax, cc_per_s(iow, dt_us), cc_per_s(pw, dt_us),
            (double)(mon - last_mon) * k, (double)(io - last_io) * k,
            (double)(pad - last_pad) * k, (double)(proc - last_proc) * k, (double)(prof - last_prof) * k,
            (double)spin * k, pn ? (double)psum / pn : 0.0, pmax, pn, cc_per_s(shq, dt_us),
            trf - last_tr_flushes, cc_per_s(trb - last_tr_bytes, dt_us), cc_per_s(lines, dt_us), cc_per_s(kb, dt_us),
            g_cc_monev, g_cc_iolazy, g_cc_nospin, g_tr_lite, g_cc_quiet, (unsigned)g_cc_clk_rc, g_cpu_ema_us / 1000.0);
    }
    primed = 1;
    last_mon = mon; last_io = io; last_pad = pad; last_proc = proc; last_prof = prof; last_tr_flushes = trf; last_tr_bytes = trb;
}
// framegen=0 (no monitor thread): the game's own time per frame (its SubmitAndFlip returning -> the next one entering)
// and the process CPU, from the STAT gnm window, debug log on. The same scene with framegen=1 separates the CPU.
static void cc_fgoff_log(void)
{
    static uint64_t last_proc, last_prof, last_t;
    uint64_t proc = cc_cpu_us(CC_CLK_PROCESS), prof = cc_cpu_us(CC_CLK_PROF), t = sceKernelGetProcessTime();
    uint32_t n = g_cc_off_n, sum = g_cc_off_sum_us, mx = g_cc_off_max_us;
    g_cc_off_n = g_cc_off_sum_us = g_cc_off_max_us = 0;
    if (last_t && t > last_t && g_log)
        lgd("OWN fg-off: game release->submit avg %.1f max %.1f ms (%u frames) | game process cpu ms/s %.0f (prof %.0f) | klog %u lines clk 0x%x\n",
            n ? sum / 1000.0 / n : 0.0, mx / 1000.0, n, (double)(proc - last_proc) / (double)(t - last_t) * 1000.0,
            (double)(prof - last_prof) / (double)(t - last_t) * 1000.0,
            __atomic_exchange_n(&g_cc_lines, 0u, __ATOMIC_ACQ_REL), (unsigned)g_cc_clk_rc);
    last_proc = proc; last_prof = prof; last_t = t;
}

static void pace_hz(uint32_t hz)
{
    if (!hz || !g_freq) return;
    uint32_t vb_q8 = refresh_period_q8();
    uint64_t period = vb_ticks(g_freq, vb_q8, vb_per_frame(hz, vb_q8));   // whole refreshes: 60 -> 1, 30 -> 2, 20 -> 3
    uint64_t now = sceKernelGetProcessTimeCounter();
    if (g_pace_next == 0 || now > g_pace_next + period * 4) { g_pace_next = now + period; return; }
    if (now < g_pace_next) cc_wait_until(g_pace_next);
    g_pace_next += period;
}
// ---- shave14: 2nd generated-frame buffer from a 16 MiB display reserve (S14_KEEP) ----
// Decided once in plugin_load, before the game's first allocation. Candidates: the CUSA18723 family (where it was
// validated on the console) when the game starts in a mode that shows two generated frames per pair (s14_two_gen:
// preset 1 = Fast, or below30 on), and any title with LOG_DIR/shave14_<TITLE>. It needs the configuration where today
// the plugin takes the 8 MiB history buffer that shave14 gives back to the game (two_buffer or present_copy forced),
// FG mode 8 with Fast or below30, and arena shaving available; otherwise the boot is exactly as without shave14.
// Quality / Sharp without below30 at start keep today's boot (one generated frame per pair needs one buffer). Any
// other title keeps today's boot: Fast and the below-30 regime then get 2 generated frames per pair only where the
// mode-8 allocation already has a 2nd generated-frame buffer.
// Runs inside plugin_load: STAGE (raw kernel I/O) only. lg() opens probe.log with stdio, and stdio inside plugin_load
// faults in libSceLibcInternal (boot_stage.h); the probe.log line is written later, at RegisterBuffers (s14_log_decision).
static int g_s14_opt = 0;   // 0 not a candidate (no line), 1 LOG_DIR/shave14_<TITLE>, 2 CUSA18723 family default
static const char *g_s14_why = NULL;
static const char *g_s14_boot = "";   // the boot's mode that asks for 2 generated frames per pair ("fast", "below30", ...)
static const char k_s14_why_one_gen[] = "neither Fast nor below30 at start";   // opt_state reads it (buf2_boot)
// The start asks for a mode that shows two generated frames per pair: FG Fast (3-slot pairs at 20-30 fps) or below30.
// s14_decide runs in plugin_load before the first cfg_apply_live: the preset comes from load_early_adapt_cfg
// (g_boot_preset); g_cfg.preset is still the static default there.
static int s14_two_gen(void) { return g_cfg.below30 || g_boot_preset == 1; }
static void s14_decide(int mode)
{
    char p[64];
    snprintf(p, sizeof(p), LOG_DIR "/shave14_%s", g_title_id);
    int fd = sceKernelOpen(p, 0, 0666);
    int opt = fd >= 0 ? 1 : (vcfg_in_family(g_title_id, "CUSA18723") && s14_two_gen()) ? 2 : 0;
    g_s14_boot = g_boot_preset == 1 ? (g_cfg.below30 ? "fast, below30" : "fast") : g_cfg.below30 ? "below30" : "";
    if (fd >= 0) sceKernelClose(fd);
    const char *why = !opt ? "no file"
        : g_bench_enabled ? "bench"
        : mode != 8 ? "FG mode is not 8"
        : g_safe_never ? "safe mode only observes this title"
        : g_cfg.shave_mode != 0 ? "shave_mode is not 0 (no boot valve or no arena shaving)"
        : !s14_two_gen() ? k_s14_why_one_gen
        : (g_cfg.present_copy == 2 || (g_cfg.present_copy != 1 && g_cfg.two_buffer != 1))
          ? "no history buffer to give back (two_buffer=0), the game would lose 8 MiB of FlexibleMemory"
        : cusa04529_audio_fix() ? "audio_fix"   // the audio pre-shave owns the arena tail (CUSA04529 family)
        : NULL;
    g_s14_on = why == NULL;
    g_s14_opt = opt;
    g_s14_why = why;
    if (!opt) return;   // not a candidate: no line, the boot log stays as it is
    STAGE("shave14: %s (%s%s%s)%s%s", g_s14_on ? "on" : "off", opt == 1 ? p : "CUSA18723 family default",
          g_s14_boot[0] ? ", start in " : "", g_s14_boot, why ? ": " : "", why ? why : "");
}
// The decision in probe.log, once, from the game's RegisterBuffers (stdio is safe there; plugin_load is not).
static void s14_log_decision(void)
{
    static int done;
    if (done || !g_s14_opt) return;
    done = 1;
    if (g_s14_opt == 1)
        lg("shave14: %s (" LOG_DIR "/shave14_%s%s%s)%s%s\n", g_s14_on ? "on" : "off", g_title_id,
           g_s14_boot[0] ? ", start in " : "", g_s14_boot, g_s14_why ? ": " : "", g_s14_why ? g_s14_why : "");
    else
        lg("shave14: %s (CUSA18723 family default, start in %s)%s%s\n", g_s14_on ? "on" : "off", g_s14_boot,
           g_s14_why ? ": " : "", g_s14_why ? g_s14_why : "");
}
// RegisterBuffers (reg_mode 0 and 1) after our nm display buffers of `one` bytes at m are registered: with the reserve
// kept at S14_KEEP (trimmed to what nm buffers need below 1080p) the 2nd one is the 2nd generated-frame buffer (g_nmid = 2,
// b30_available), otherwise back to one.
static void s14_after_register(int nm, size_t one, const uint8_t *m, int idx2)
{
    s14_log_decision();
    if (g_s14_state != 1) return;
    size_t fa = 0;
    ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa);
    if (nm >= 2 && m && g_pre_mem == (const void *)m) {
        g_s14_state = 2;
        STAGE("shave14: 2nd generated-frame buffer at %p (phys=0x%lx, DirectMemory, display index %d), reserve 0x%zx, "
              "flex_av=0x%zx (before the arena tail 0x%zx)", (const void *)(m + one), g_pre_mem_phys + (long)one, idx2,
              g_pre_size, fa, g_s14_flex_before);
        lg("shave14: 2 generated-frame buffers of 0x%zx in DirectMemory (2nd at %p, index %d), arena tail +0x%zx, "
           "flex_av 0x%zx -> 0x%zx\n", one, (const void *)(m + one), idx2, g_s14_tail_extra, g_s14_flex_before, fa);
    } else {
        g_s14_state = -1;
        STAGE("shave14: %d display buffer(s) of 0x%zx from reserve 0x%zx -> one generated-frame buffer, as without shave14",
              nm, one, g_pre_size);
        lg("shave14: back to one generated-frame buffer (%d of 0x%zx from 0x%zx)\n", nm, one, g_pre_size);
    }
}

static void pace_30(void) { pace_hz(30); }

// ---- flip cadence monitor ----
static volatile int g_mon_on = 0;
static volatile uint64_t g_reals_shown = 0;
static volatile uint64_t g_mids_shown = 0;
static volatile int g_last_real_buf = -1;
static uint32_t g_hist[2][4];
static uint32_t g_mon_missed = 0, g_pace_timeouts = 0, g_pace_resync = 0, g_pace_fix = 0, g_mon_gaps = 0;
static volatile uint64_t g_rel_t = 0;
static volatile uint64_t g_vblank_t_us = 0;
static volatile uint64_t g_vblank_cnt = 0;
static volatile uint64_t g_pll_phi_us = 0;
static volatile uint64_t g_pll_vb_cnt = 0;
static volatile uint32_t g_pll_period_q8 = (16683u << 8) | 85u; // 16683.33 us (59.94 Hz) in Q24.8
static volatile uint64_t g_pll_last_real_vb_us = 0;
static volatile uint32_t g_pll_t_interp_q16 = 32768u;
static volatile uint32_t g_pll_t2_q16 = 43690u;   // phase of the 2nd generated frame of a 3-slot pair (below-30 regime)
static volatile uint32_t g_pair_slots = 2u;       // refreshes of the pair being submitted: 2, or 3 in the below-30 regime
static uint32_t b30_win_frames, b30_win_on, b30_win_on_vb, b30_win_three, b30_win_cut;   // BELOW30 log line, per HOOK window
static Below30 g_b30;                             // below-30 regime state (pace_policy.h), game thread only
// Below-30 regime cost (pace_policy.h mid_lru / b30x), with below30 on: the 1st generated frame goes into the buffer
// flipped longest ago, and the regime is fed own - our extra GPU time.
static MidLru g_mid_lru;
static B30Extra g_b30x;
static uint8_t g_slot_three[4];                   // the pair of each DCB slot had 3 slots (read back 3 frames later)
static uint32_t b30c_win_f1_after3_us, b30c_win_n_after3, b30c_win_f1_us, b30c_win_n;   // B30COST line, per HOOK window
static volatile uint32_t g_pll_t_permille = 500u;
static volatile uint32_t g_pll_lock = 0;
static uint64_t g_last_submit_enter_t = 0;
static uint64_t g_vo_last_submit_enter_t = 0;
static uint32_t g_pll_shortened = 0;

// Update VBlank Phase-Locked Loop (PLL) estimator from (vs.count, vs.processTime):
// Tracks hardware refresh period T_vb (EWMA alpha=1/16 in Q24.8 us) and phase offset phi_vb (EWMA alpha=1/4)
// to filter out OS thread wakeup/polling jitter and predict exact upcoming VBlank edges t_vb(k) = phi_vb + k * T_vb.
static void vblank_pll_update(uint64_t vb_cnt, uint64_t vb_time_us)
{
    if (!vb_time_us) return;
    if (__atomic_exchange_n(&g_pll_lock, 1u, __ATOMIC_ACQUIRE)) return;
    uint64_t prev_phi = g_pll_phi_us;
    uint64_t prev_cnt = g_pll_vb_cnt;
    uint32_t period_q8 = g_pll_period_q8;
    if (!prev_phi || vb_cnt <= prev_cnt || (vb_cnt - prev_cnt) > 120ull || vb_time_us <= prev_phi) {
        if (vb_cnt != prev_cnt) {
            g_pll_phi_us = vb_time_us;
            g_pll_vb_cnt = vb_cnt;
        }
    } else {
        uint64_t dc = vb_cnt - prev_cnt;
        uint64_t dt_us = vb_time_us - prev_phi;
        uint64_t meas_q8 = (dt_us << 8) / dc;
        if (meas_q8 >= (10000ull << 8) && meas_q8 <= (25000ull << 8)) {
            uint64_t pred_us = prev_phi + ((dc * (uint64_t)period_q8 + 128ull) >> 8);
            int64_t err_us = (int64_t)vb_time_us - (int64_t)pred_us;
            if (err_us > -4000ll && err_us < 4000ll) {
                // Alpha-beta PLL filter: alpha = 1/8 for phase, beta = 1/1024 in Q8 for sub-us crystal period tracking
                g_pll_phi_us = (uint64_t)((int64_t)pred_us + (err_us >> 3));
                int64_t p_adj = err_us / (int64_t)(dc << 2);
                int64_t new_p = (int64_t)period_q8 + p_adj;
                int64_t nom_p = (int64_t)((16683u << 8) | 85u);
                if (new_p >= nom_p - 32 && new_p <= nom_p + 32) {
                    g_pll_period_q8 = (uint32_t)new_p;
                }
            } else {
                period_q8 = (uint32_t)(((uint64_t)period_q8 * 15ull + meas_q8 + 8ull) >> 4);
                g_pll_period_q8 = period_q8;
                g_pll_phi_us = vb_time_us;
            }
            g_pll_vb_cnt = vb_cnt;
        } else {
            g_pll_phi_us = vb_time_us;
            g_pll_vb_cnt = vb_cnt;
        }
    }
    __atomic_store_n(&g_pll_lock, 0u, __ATOMIC_RELEASE);
}
static volatile uint32_t g_cpu_n = 0, g_cpu_sum_us = 0, g_cpu_max_us = 0;
static uint32_t g_cpu_ema_us = 0;   // game time release -> next submit (its own work, without our waits)

static int file_flags_ex(uint32_t *hash_io)
{
    int fd = sceKernelOpen(LOG_DIR "/inject", 0, 0);
    if (fd < 0) return -1;
    char b[16] = {0};
    long n = (long)sceKernelRead(fd, b, 15);
    sceKernelClose(fd);
    if (n > 0 && hash_io) *hash_io = fnv1a_bytes(*hash_io, b, (size_t)n);
    int f = 0;
    uint32_t g = 0;
    for (long i = 0; i < n; i++) {
        if (b[i] == 'x') f |= 1; if (b[i] == 'e') f |= 2; if (b[i] == 'm') f |= 4; if (b[i] == 'p') f |= 8; if (b[i] == 'd') f |= 16; if (b[i] == 'D') f |= 32; if (b[i] == 'k') f |= 64; if (b[i] == 'f') f |= 128; if (b[i] == 'g') f |= 256;
        if (b[i] == 'L') f |= 512; if (b[i] == 'T') f |= 1024; if (b[i] == 'M') f |= 2048;
        if (b[i] == 'G') f |= 4096; if (b[i] == 'P') f |= 8192; if (b[i] == 'S') f |= 16384; if (b[i] == 'b') f |= 32768;
        if (b[i] == 'v') g |= GVL_ON; if (b[i] == 'n') g |= GVL_NOAPPLY; if (b[i] == 's') g |= GVL_SCAN; if (b[i] == 'V') g |= GVL_DUMP;
        if (b[i] == 'r') g |= GVL_RECAL; if (b[i] == 'w') g |= GVL_SPLIT; if (b[i] == 'q') g |= GVL_NOSPLICE;
        if (b[i] == 'a') g |= GVL_ANCHOR; if (b[i] == 'z') g |= GVL_VIZ; if (b[i] == 'W') g |= GVL_WIDE;
    }
    g_ab_x_flag = (f & 1) ? 1 : 0;
    g_gv_letters_base = g;
    if (g_cfg.game_vectors && g_cfg.framegen && !g_detected_60fps) g |= GVL_ON;
    else if (!(g_gv_letters_base & GVL_ON)) g &= ~GVL_ON;
    gv_set_letters(g);
    return f;
}
static int file_flags(void) { return file_flags_ex(NULL); }

// Option status (opt_status.h) from the settings c and the state the flip hooks copied (g_st_*) or keep anyway.
static void opt_state_now(const fg_config_t *c, OptState *s)
{
    memset(s, 0, sizeof(*s));
    s->framegen = c->framegen; s->preset = c->preset; s->sharpness = c->sharpness; s->upscale = c->upscale;
    s->hud_protect = c->hud_protect; s->game_vectors = c->game_vectors; s->fps_lock = c->fps_lock; s->below30 = c->below30;
    s->shallow_queue = c->shallow_queue; s->post_mid = g_cfg.post_mid; s->present_copy = g_cfg.present_copy;
    s->started = g_flips >= INJECT_AFTER_FLIPS || g_vo_submit_flips >= INJECT_AFTER_FLIPS;
    s->fg_path = __atomic_load_n(&g_st_fg_on, __ATOMIC_RELAXED) ? __atomic_load_n(&g_st_fg_path, __ATOMIC_RELAXED) : 0;
    char why[sizeof(g_inert_reason)];
    memcpy(why, g_inert_reason, sizeof(why)); why[sizeof(why) - 1] = 0;
    opt_norm_reason(s->fg_why, sizeof(s->fg_why), why);
    s->detected_60fps = g_detected_60fps;
    s->force_fg = c->force_fg;
    s->forced60 = __atomic_load_n(&g_forcefg_seen, __ATOMIC_RELAXED) != 0;   // FORCEFG: a native-60 decision overridden
    s->mode8 = g_inject_on == 8;
    s->nmid = g_nmid;
    s->mem_tight_b30 = g_mem_tight && g_s14_state != 2;   // as the b30_available call in the flip hook
    s->mem_tight = g_mem_tight;                           // as the rcas gate of build_dcb_flow8
    s->pace_timer = __atomic_load_n(&g_st_pace_timer, __ATOMIC_RELAXED);
    s->b30_on = (int)g_b30.on;
    s->shq_on = __atomic_load_n(&g_st_shq_on, __ATOMIC_RELAXED);
    s->rcas_shader = g_sh8_off[14] != 0;
    s->real_aa = real_aa_on();
    s->mid_only = g_cfg.post_mid == 1 || (g_cfg.post_mid != 2 && c->preset != 2 && !s->real_aa);   // post_mid_only() without its log line
    s->gv_active = __atomic_load_n(&g_st_gv_active, __ATOMIC_RELAXED);
    s->hud_rect = g_hud_file_packed != 0;
    s->pcopy_on = g_pcopy_on;
    s->mid_lru = (c->below30 || c->preset == 1) && !(g_pcopy_on && g_pcopy_k >= 2) && g_nmid >= 2 && (uint32_t)g_nmid <= MID_LRU_MAX;
    s->fast_pace = g_fast_pace;
    s->canvas_mode = g_canvas_mode;
    // The 2nd generated-frame buffer of the CUSA18723 family comes from shave14, decided at start from the preset and
    // below30 then in effect (s14_decide: no LOG_DIR/shave14_<TITLE> file, not Fast and below30 = 0 -> not even a
    // candidate).
    int fam = vcfg_in_family(g_title_id, "CUSA18723");
    s->buf2_boot = (!g_s14_opt && !fam) ? OPT_BUF2_NA
                 : g_s14_state == 2 ? OPT_BUF2_ON
                 : ((!g_s14_opt && fam) || g_s14_why == k_s14_why_one_gen) ? OPT_BUF2_OFF_B30
                 : OPT_BUF2_OFF_OTHER;
}
// One "options effective:" line: the effective state of every option, not only the value asked for. why: what caused it
// (init, hot-reload, menu-apply, ..., or the runtime states that changed).
static OptState g_opt_last;
static volatile uint32_t g_opt_last_sig = 0;
static volatile uint64_t g_opt_last_t = 0;
static void opt_log_line(const OptState *s, const char *why)
{
    char tail[112], b[384];   // one log slot is 384 bytes: the tokens get what the prefix and the cause leave
    int tl = snprintf(tail, sizeof(tail), " | %s", why ? why : "");
    if (tl < 0) tl = 0;
    if (tl >= (int)sizeof(tail)) tl = (int)sizeof(tail) - 1;
    opt_format(b, sizeof(b) - (sizeof("options effective: ") - 1u) - (size_t)tl - 2u, s);
    lg("options effective: %s%s\n", b, tail);
    g_opt_last = *s;
    __atomic_store_n(&g_opt_last_sig, opt_signature(s), __ATOMIC_RELEASE);
    __atomic_store_n(&g_opt_last_t, sceKernelGetProcessTime(), __ATOMIC_RELEASE);
}
static void opt_log_effective(const char *why)
{
    OptState s;
    fg_config_t c = g_cfg;
    opt_state_now(&c, &s);
    opt_log_line(&s, why);
}
// io thread, every ~250 ms: a new line when a state or a setting changed, at most one per 2 s (a state that flips back
// within that time writes nothing). Also closes the windows of frame generation and game vectors (on when more than
// half the real frames of the window had it), so a state that changes frame by frame does not make lines.
#define OPT_TICK_US     250000ull
#define OPT_MIN_GAP_US 2000000ull
static void opt_status_tick(uint64_t now)
{
    static uint64_t last_tick;
    if (now - last_tick < OPT_TICK_US) return;
    last_tick = now;
    uint32_t fr = __atomic_exchange_n(&g_st_gv_frames, 0u, __ATOMIC_RELAXED), hit = __atomic_exchange_n(&g_st_gv_hits, 0u, __ATOMIC_RELAXED);
    if (fr) __atomic_store_n(&g_st_gv_active, hit * 2u > fr, __ATOMIC_RELAXED);
    uint32_t ff = __atomic_exchange_n(&g_st_fg_frames, 0u, __ATOMIC_RELAXED), fh = __atomic_exchange_n(&g_st_fg_hits, 0u, __ATOMIC_RELAXED);
    if (ff) __atomic_store_n(&g_st_fg_on, fh * 2u > ff, __ATOMIC_RELAXED);
    g_vs.fg_frames += ff;   // session totals (vcfg_session.h), this thread only
    g_vs.fg_hits += fh;
    if (!__atomic_load_n(&g_opt_last_t, __ATOMIC_ACQUIRE)) return;   // nothing logged yet: the init line comes first
    if (now - __atomic_load_n(&g_opt_last_t, __ATOMIC_ACQUIRE) < OPT_MIN_GAP_US) return;
    OptState s;
    fg_config_t c = g_cfg;
    opt_state_now(&c, &s);
    if (opt_signature(&s) == __atomic_load_n(&g_opt_last_sig, __ATOMIC_ACQUIRE)) return;
    char ch[80] = "runtime: ";
    if (!opt_changes(ch + 9, sizeof(ch) - 9u, &g_opt_last, &s)) snprintf(ch, sizeof(ch), "change");
    opt_log_line(&s, ch);
}

static uint32_t g_last_disk_hash = 0;
static void cfg_reload_from_disk(int force)
{
    uint32_t h = 2166136261u;
    fg_config_t c;
    cfg_defaults(&c);
    int f = file_flags_ex(&h);
    if (f >= 0) {
        c.framegen = (f & 1) ? 0 : ((g_known_game && !g_detected_60fps) ? 1 : 0);
        if (f & (1 << 15)) c.preset = 1;
        else if (f & (1 << 14)) c.preset = 2;
        if (f & (1 << 6)) c.hud_protect = 0;
        if (g_gv_letters_base & GVL_ON) c.game_vectors = 1;
    }
    int has_global = parse_ini_file(LOG_DIR "/config.ini", &c, &h);
    int has_game = 0;
    if (g_title_id[0] && strcmp(g_title_id, "UNKNOWN") != 0) {
        char gpath[96];
        snprintf(gpath, sizeof(gpath), LOG_DIR "/config-%s.ini", g_title_id);
        has_game = parse_ini_file(gpath, &c, &h);
    }
    apply_adapt_ini(&c, &h);
    if (!g_known_game && !has_game && !has_global) c.framegen = 0;
    if (g_detected_60fps && !has_game) c.framegen = 0;
    if (!force && h == g_last_disk_hash) return;
    g_last_disk_hash = h;
    if (f >= 0) {
        int e = (f >> 1) & 1, m = (f >> 2) & 1, ph = (f >> 3) & 1;
        if (e != g_opt_early) { g_opt_early = e; lg("option early release %s (switch file)\n", e ? "ON" : "OFF"); }
        if (m != g_opt_marker) { g_opt_marker = m; lg("option marker %s (switch file)\n", m ? "ON" : "OFF"); }
        if ((f & 32) && g_dump_mem && !g_dump_req && !g_dump_frame) { g_dump_req = 1; lg("dump requested\n"); }
        if (!(f & 32) && g_dump_frame == 0xFFFFFFFFu) g_dump_frame = 0;
        g_opt_notex = (f >> 12) & 1; g_opt_notpg = (f >> 13) & 1;
        g_opt_noanc = (f >> 9) & 1;  g_opt_notp  = (f >> 10) & 1; g_opt_nomf = (f >> 11) & 1;
        g_opt_nofgk = (f >> 8) & 1;  g_opt_phase = ph;
    }
    cfg_apply_live(&c, force ? "init" : "hot-reload");
    if (!g_menu_open) g_menu_edit = c;
}

static void cfg_save_game_ini(void)
{
    char path[96], tmp[104];
    snprintf(path, sizeof(path), LOG_DIR "/config-%s.ini", g_title_id);
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    sceKernelMkdir(LOG_DIR, 0777);
    FILE *f = fopen(tmp, "w");
    if (!f) {
        snprintf(g_osd_toast, sizeof(g_osd_toast), "ERR: SAVE FAILED");
        lg("config: cannot write %s\n", tmp);
        return;
    }
    fg_config_t c = g_cfg;
    if (g_reg_deferred) { c.reg_mode = g_user_reg_mode; c.shave_mode = g_user_shave_mode; }   // never the forced values
    c.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30
    fprintf(f, "[bb_probe]\n");
    fprintf(f, "; per-game profile for %s (saved from L3+R3 menu)\n", g_title_id);
    fprintf(f, "framegen = %d\n", c.framegen);
    fprintf(f, "mode = %d\n", c.mode);
    fprintf(f, "preset = %d\n", c.preset);
    fprintf(f, "sharpness = %d\n", c.sharpness);
    fprintf(f, "upscale = %d\n", c.upscale);
    fprintf(f, "upscale_factor = %d\n", c.upscale_factor);
    fprintf(f, "present_copy = %d\n", c.present_copy);
    fprintf(f, "two_buffer = %d\n", c.two_buffer);
    fprintf(f, "manual_mode = %d\n", c.manual_mode);
    if (c.manual_mode) {
        if (c.pace_order) fprintf(f, "pace_order = %d\n", c.pace_order);
        if (c.shave_mode) fprintf(f, "shave_mode = %d\n", c.shave_mode);
        if (c.reg_mode)   fprintf(f, "reg_mode = %d\n", c.reg_mode);
        if (c.post_mid)   fprintf(f, "post_mid = %d\n", c.post_mid);
    } else if (c.post_mid == 3) {
        fprintf(f, "post_mid = 3\n");
    }
    if (g_tile_override >= 0) fprintf(f, "tile_idx = %d\n", (int)g_tile_override);
    fprintf(f, "hud_protect = %d\n", c.hud_protect);
    fprintf(f, "game_vectors = %d\n", c.game_vectors);
    fprintf(f, "fps_lock = %d\n", c.fps_lock);
    fprintf(f, "force_fg = %d\n", c.force_fg);
    fprintf(f, "below30 = %d\n", c.below30);
    fprintf(f, "shallow_queue = %d\n", c.shallow_queue);
    fprintf(f, "menu_hold_ms = %d\n", c.menu_hold_ms);
    fprintf(f, "menu_opacity = %d\n", c.menu_opacity);
    fprintf(f, "overlay = %d\n", c.overlay);
    fprintf(f, "menu_combo = %u\n", (unsigned)menu_combo_sanitize(c.menu_combo));
    if (c.pro_try) fprintf(f, "pro_try = 1\n");                      // launcher 06 BETA keys: kept by a menu save
    if (c.fg_path) fprintf(f, "fg_path = %d\n", c.fg_path);
    if (c.audio_fix_ini) fprintf(f, "audio_fix = %d\n", c.audio_fix);   // the user's audio_fix: a menu save must not drop it (the adapt latch would turn it off)
    fflush(f);
    fclose(f);
    rename(tmp, path);
    g_last_disk_hash = 0;
    cfg_reload_from_disk(0);
    snprintf(g_osd_toast, sizeof(g_osd_toast), "SAVED CONFIG-%s.INI", g_title_id);
    g_osd_toast_until = sceKernelGetProcessTime() + 2500000ull;
    lg("config saved to %s\n", path);
}

// the profile's HEADER / STATE line (and the evidence pack's snapshot, gv_evpack_bind): build, display, ladder, memory,
// flags. IO thread.
static size_t prof_state_line(char *h, size_t cap, const char *kind)
{
    uint32_t prof_flips = g_flips + g_vo_submit_flips;
    size_t flex = 0;
    ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex);
    OrbisKernelSwVersion sw; memset(&sw, 0, sizeof(sw)); sw.Size = sizeof(sw);
    sceKernelGetSystemSwVersion(&sw);
    char fl[128]; size_t fo = 0;
    static const char *fn[] = { "mv_fg", "depth_fg", "gv_wide", "gv_scan", "netpool", "notify", "scanlog",
                                "canvas_10bit", "gmv_flags", "depth_probe", "late60", "cam_cb", "evpack" };
    for (size_t i = 0; i < sizeof(fn) / sizeof(fn[0]); i++) {
        char pth[64]; snprintf(pth, sizeof(pth), "/data/bb_probe/%s", fn[i]);
        OrbisKernelStat st;
        if (sceKernelStat(pth, &st) == 0 && fo + 16u < sizeof(fl)) {
            int k = snprintf(fl + fo, sizeof(fl) - fo, "%s%s", fo ? "," : "", fn[i]); if (k > 0) fo += (size_t)k;
        }
    }
    fl[fo] = 0;
    int np_on = 0;
#ifdef VCFG_NETPOOL
    np_on = g_np.on;
#endif
    int n = snprintf(h, cap, "%s v1: title %s ver %s git %s boot %08x fw %s plugin %s neo %d display fmt 0x%x tiling %u %ux%u pitch %u "
                     "| frames %u 60fps %d inert '%s' canvas %d netpool %d framegen %d | DM total 0x%zx free 2M 0x%zx "
                     "64K 0x%zx, flexible free 0x%zx | flags %s", kind, g_title_id, gv_appver(),
                     VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(), sw.VersionString, VCFG_TRACE_VERSION, sceKernelIsNeoMode(),
                     g_attr.format, g_attr.tilingMode, g_bw, g_bh, g_attr.pitchInPixel, prof_flips, g_detected_60fps,
                     g_inert_reason, g_canvas_mode, np_on, g_cfg.framegen, sceKernelGetDirectMemorySize(),
                     dm_avail(0x200000), dm_avail(0x10000), flex, fo ? fl : "none");
    return n > 0 ? (size_t)n : 0;
}
static size_t evp_state_line(char *out, size_t cap) { return prof_state_line(out, cap, "SNAP state"); }

#ifndef VCFG_DEV_REMOTE
#define VCFG_DEV_REMOTE 0
#endif
#if VCFG_DEV_REMOTE
static void remote_io_tick(uint64_t now);
#define REM_IO_TICK(now) remote_io_tick(now)
static volatile uint32_t g_ap_fg_on;   // autopilot: FGSTATE on in the last window (monitor thread -> IO thread)
#else
#define REM_IO_TICK(now) ((void)0)
#endif
// betafix A: one source of truth for the on-screen FG state. -1 = the frame-120 decision (vout_fg_ctx_init) is still
// ahead, 1 = FG live (the same expression gv_start / ladder_finish_frame120 take as fg_live, and no inert reason),
// 0 = not live (scan-only, FG off by the governor / a watchdog / the 60 fps gate, or an inert reason). The IO thread
// hands it to vnotify before each send, so a vector-search message is never shown for a launch that does not run FG.
static volatile int g_fg_decided = 0;
static int fg_live_now(void)
{
    if (g_fg_off || gv_scan_only_on() || g_detected_60fps) return __atomic_load_n(&g_fg_decided, __ATOMIC_ACQUIRE) ? 0 : -1;
    if (!__atomic_load_n(&g_fg_decided, __ATOMIC_ACQUIRE)) return -1;
    return g_inject_on == 8 && g_inert_reason[0] == 0;
}

#ifdef VCFG_NETPOOL
// betafix2 C: the netpool's send to 127.0.0.1:9090 found no listener (physhm_probe.h ph_d_autostart, g_ph_d_noconn):
// one log line and one notice per session; the canvas decides without the pool as for any pool failure
/* 1 = nothing reached 127.0.0.1:9090: no pool can come in this launch, the frame-120 set-up need not wait for it */
static int np_loader_gone(void) { return __atomic_load_n(&g_ph_d_noconn, __ATOMIC_ACQUIRE) != 0; }
static void np_loader_notice(void)
{
    static int told = 0;
    if (told || !np_loader_gone()) return;
    told = 1;
    lg("netpool: 127.0.0.1:%d (GoldHEN BinLoader) refused the connect -> no external memory pool in this launch; "
       "player told to turn the BinLoader on\n", PH_D_PORT);
    vn_event(VN_NP_OFF, 0, 0);
}
#endif

// GOVBUSY3 (IO thread, busy_memo.h gbm_decide said GBM_WRITE): the same persistent fallback as the CANVAS LOWMEM
// refusal (ladder_memo_classic_step4 + safe_refuse), without refusing this session: scanout_share's lesson first
// (ss_on_refuse: a reserved start that failed drops its .early memo; a scanout shortfall writes .early instead), then
// classic-<title>.auto, and netpool-<title>.nopool when the pool was armed by auto step 2 or forced (as safe_refuse).
// The session goes on as before (generation off, probes up).
static void busy_memo_write(void)
{
    uint32_t fmt = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
    if (ss_on_refuse(GBM_WHY)) {
        STAGE("budget governor: %s -> scanout-%s.early instead of classic-%s.auto", GBM_WHY, g_title_id, g_title_id);
        return;
    }
    snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "%s", GBM_WHY);
    g_cv_fail_need = g_cv_fail_free = g_cv_fail_short = 0;
    g_cv_short_10th_mb = 0u;
    classic_memo_write(GBM_WHY, fmt);
    int nopool = 0;
#ifdef VCFG_NETPOOL
    if (gbm_busy_nopool(g_np.on)) { np_strike_write(GBM_WHY); nopool = 1; }   // GOVBUSY6: any pool of this session
#endif
    STAGE("budget governor: %s (the busy-skip rule switched generation off twice) -> wrote classic-%s.auto%s%s%s: "
          "classic 2.36 from the next start (a new plugin version retries the canvas)", GBM_WHY, g_title_id,
          nopool ? " and netpool-" : "", nopool ? g_title_id : "", nopool ? ".nopool" : "");
    lg("CANVAS: budget governor: %s -> classic-%s.auto%s written, classic 2.36 from the next start\n", GBM_WHY,
       g_title_id, nopool ? " + .nopool" : "");
    vn_event_full(VN_LADDER_CLASSIC, 0u, fmt, GBM_WHY);
}

// Stall detector, one step per 2 s window (monitor thread, or the io thread when the monitor is off).
static void stall_step(stall_t *s, uint32_t cur_flips, const VoFlipStatus *fs, const char *src)
{
    uint32_t win = 0;
    int ev = stall_tick(s, cur_flips, &win);
    if (ev == STALL_SNAP) {
        size_t dm2m = dm_avail(0x200000), dm4k = dm_avail(0x4000);
        uint32_t rw = __atomic_load_n(&g_api_ring_w, __ATOMIC_ACQUIRE);
        const char *where = __atomic_load_n(&g_raw_enter_t, __ATOMIC_RELAXED) ? "raw_submit"
                          : (__atomic_load_n(&g_hook_enter_t, __ATOMIC_RELAXED) ? "hook_body" : "game");
        char sb[24] = "";
        if (strcmp(src, "mon") != 0) snprintf(sb, sizeof(sb), " src=%s", src);
        lg("STALL SNAPSHOT (%us no flip at flips=%u vo=%u): curBuf=%d pend=%d gcq=%d | dm_free_2m=0x%zx dm_free_4k=0x%zx | allocs=%u(fail=%u) maps=%u rel=%u batch=%u | last_api='%s' | where=%s%s\n",
           win * 2u, g_flips, g_vo_submit_flips, fs->currentBuffer, fs->flipPendingNum, fs->gcQueueNum,
           dm2m, dm4k, g_dbg_allocs, g_dbg_alloc_fail, g_dbg_maps, g_dbg_releases, g_dbg_batch_maps,
           rw ? g_api_ring[(rw - 1u) % API_RING_N] : "none", where, sb);
        STAGE("STALL SNAPSHOT (%us no flip at flips=%u vo=%u): curBuf=%d pend=%d gcq=%d dm_free_2m=0x%zx dm_free_4k=0x%zx allocs=%u(fail=%u) maps=%u rel=%u batch=%u last_api='%s' where=%s%s",
              win * 2u, g_flips, g_vo_submit_flips, fs->currentBuffer, fs->flipPendingNum, fs->gcQueueNum,
              dm2m, dm4k, g_dbg_allocs, g_dbg_alloc_fail, g_dbg_maps, g_dbg_releases, g_dbg_batch_maps,
              rw ? g_api_ring[(rw - 1u) % API_RING_N] : "none", where, sb);
    } else if (ev == STALL_RECOVERED) {
        lg("STALL RECOVERED after %us (flips=%u)\n", win * 2u, cur_flips);
        STAGE("STALL RECOVERED after %us (flips=%u)", win * 2u, cur_flips);
    }
}

// Session summary fields of this engine (vcfg_session.h fills ids, run time, fps and counters). Called by the IO
// thread, plugin_unload and the crash handler: reads only, snprintf into the caller's struct, no locks, no I/O.
static void ses_collect(VcfgSession *s, uint64_t now_us)
{
    (void)now_us;
    fg_config_t c = g_cfg;
    vs_str(s->cusa, sizeof(s->cusa), g_title_id);
    vs_str(s->app_ver, sizeof(s->app_ver), gv_appver());
    vs_str(s->vcfg_ver, sizeof(s->vcfg_ver), VCFG_TRACE_VERSION);
    vs_str(s->engine, sizeof(s->engine), "classic");
    if (g_is_neo >= 0) s->neo = g_is_neo > 0;
    if (g_bw && g_bh) {
        s->w = (int)g_bw;
        s->h = (int)g_bh;
        snprintf(s->fmt, sizeof(s->fmt), "0x%08x", (unsigned)g_attr.format);
        s->hdr = g_attr.format == 0x88740000u;   // HDR10 PQ
    }
    s->fg = c.framegen;
    s->mode = c.mode;
    vs_str(s->preset, sizeof(s->preset), opt_preset_name(c.preset));
    s->sharp = c.sharpness;
    s->enhance = c.upscale;
    s->overlay = c.overlay;
    s->fps_lock = c.fps_lock;
    s->below30 = c.below30;
    s->shallow_queue = c.shallow_queue;
    vs_str(s->fg_path, sizeof(s->fg_path), fgp_name(g_fgp));
    char inert[sizeof(g_inert_reason)];
    snprintf(inert, sizeof(inert), "%.*s", (int)sizeof(g_inert_reason) - 1, g_inert_reason);   // may change under us
    vs_str(s->inert, sizeof(s->inert), inert);
    s->two_buffer = c.two_buffer;
    s->shave = c.shave_mode;
    s->reg = c.reg_mode;
    s->pace = c.pace_order;
    int hold = __atomic_load_n(&g_fg60_hold, __ATOMIC_ACQUIRE), on = __atomic_load_n(&g_st_fg_on, __ATOMIC_RELAXED);
    vs_str(s->fg_state, sizeof(s->fg_state), hold ? "hold" : on ? "on" : "off");
    if (!on) vs_str(s->fg_reason, sizeof(s->fg_reason), hold ? "FG60 HOLD" : inert);
    // apply_reason (session-v1.md "Apply reasons"): the first rule that holds; none: the launcher's token (vs_fill_rt)
    char ar[33] = "";
    if (!g_known_game && !c.framegen) vs_str(ar, sizeof(ar), "UNSUPPORTED_TITLE");
    else if (adapt_fg_forced_off() && !c.framegen) vs_str(ar, sizeof(ar), "CRASH_GUARD_FG_OFF");
    else if (g_safe_never) vs_str(ar, sizeof(ar), "SAFE_GIVEN_UP");
    else if (g_pro_cls_off) vs_str(ar, sizeof(ar), "PRO_CLASSIC_STRIKE");
    else if (g_bw && g_bh && !fg_res_supported(g_bw, g_bh)) snprintf(ar, sizeof(ar), "RES_REJECT_%uX%u", g_bw, g_bh);
    else if (g_pro_cls && !strcmp(g_cv_fail_tag, "CANVAS RES")) vs_str(ar, sizeof(ar), "PRO_RES_TO_CLASSIC");
    else if (g_cfg.fg_path == FGP_NEW && g_fgp_want == FGP_CLASSIC && g_is_neo > 0) vs_str(ar, sizeof(ar), "FG_PIN_CLASSIC");
    else if (!on && !hold) vs_reason_from_inert(ar, inert, s->w, s->h);
    else if (g_fgp_base) vs_str(ar, sizeof(ar), "FG_BASE_CLASSIC");
    vs_str(s->apply_reason, sizeof(s->apply_reason), ar);
}

static void *io_thread(void *arg)
{
    (void)arg;
    gv_evpack_bind(evr_ops(), evp_state_line);   // evidence pack (evpack.h): writer + main's state line
    unsigned poll_n = 0;
    int no_flip_logged = 0, inert_checked = 0, busy = 1;
    uint64_t io_t0 = sceKernelGetProcessTime(), cfg_t = io_t0, cpu_t = io_t0;
    for (;;) {
        sceKernelUsleep(cc_io_sleep_us(g_cc_iolazy, busy || g_cfg.game_vectors));   // 2 ms; iolazy 10 ms while idle
        g_cc_io_wakes++;
        busy = 0;
        if (__atomic_exchange_n(&g_io_gate, 1u, __ATOMIC_ACQUIRE)) continue;
        if (g_lgq_r != g_lgq_w) { lg_drain(); busy = 1; }
        vcfg_trace_io_tick();   // the flight recorder file: written on this thread only (vcfg_trace.h)
        if (g_log) {   // FTRACE: 15 records per line, each at least 6 real frames old (the monitor has completed it)
            uint32_t w = __atomic_load_n(&g_ft_w, __ATOMIC_ACQUIRE);
            if (w - g_ft_r > FT_N - 8u) { g_ft_r = w - (FT_N - 8u); g_ft_prev_h = 0; }   // fell behind: skip, restart dh
            if (w - g_ft_r >= 6u + 15u) {
                uint32_t rec[15][3];
                for (uint32_t i = 0; i < 15u; i++)
                    for (int j = 0; j < 3; j++) rec[i][j] = __atomic_load_n(&g_ft[(g_ft_r + i) % FT_N][j], __ATOMIC_RELAXED);
                char fb[512];
                uint32_t nd = ft_format(fb, sizeof(fb), (const uint32_t (*)[3])rec, 15u, g_ft_prev_h);
                if (nd) { g_ft_prev_h = rec[nd - 1][0]; g_ft_r += nd; lg_file_only(fb); busy = 1; }
                else g_ft_r += 15u;
            }
        }
        bench_io_tick();
        if (__atomic_exchange_n(&g_cfg_save_req, 0, __ATOMIC_ACQ_REL)) cfg_save_game_ini();
        opt_status_tick(sceKernelGetProcessTime());
        vs_io_tick(sceKernelGetProcessTime(), ses_collect);   // session summary: at once, then every 30 s
        REM_IO_TICK(sceKernelGetProcessTime());   // dev builds only: LOG_DIR/remote.txt (rec / stop / play / quit)
        PH_CALL(ph_io_tick());   // physhm probe (stage A): once, off unless /data/bb_probe/physhm_probe lists the title
#ifdef VCFG_NETPOOL
        np_loader_notice();
#endif
        if (g_inject_on == 8 || gv_scan_only_on()) {
            // canvas: no depth / vector scans while the canvas cannot use them (review item 5)
            if (g_canvas_mode && g_inject_on == 8) gv_probe_idle(cv_fault == 1 || g_fg_off || (g_detected_60fps && g_cfg.fps_lock != 30));
            // gv_scan (gv.h): a scan-mode title makes no new scan while FG is inert / switched off or the canvas stopped
            // scan2 (review F2): also while memory is hibernated (loading), the work pool is not there, the mid buffers
            // are not ready or the canvas is faulted (native for the session, or a submit failure waiting for its retry)
            if (g_canvas_mode && g_inject_on == 8) gv_scan_gate(g_inert_reason[0] != 0 || !g_cfg.framegen || cv_stop_why != 0 ||
                                            g_mem_hibernating || !g_work || g_mbuf_state != 1 || cv_fault != 0);
#ifdef VCFG_NETPOOL
            {   // motion pairs: the netpool's free tail (after the canvas groups) for their grids, 0 game memory
                static int np_told = 0;
                uint64_t nva = 0, nsz = 0; uint32_t nst = 0;
                // late60: a native_60fps title may still start the canvas (scanout in the pool tail): keep the tail
                int late60_pend = g_late60_flag && g_ladder_native60 && !__atomic_load_n(&g_late60_done, __ATOMIC_ACQUIRE) &&
                                  late60_gate(g_late60_flag, late60_scope_ok(g_is_neo > 0, g_bw, g_bh, g_fmt_supported, g_t_dfmt,
                                                                             g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format));
                const NpPlan *npl = np_told || late60_pend ||
                                    !np_tail_may_offer(g_canvas_mode, __atomic_load_n(&g_np.decided, __ATOMIC_ACQUIRE),
                                                       gv_scan_only_on()) ? NULL : np_ready_plan(&nva, &nsz, &nst);
                if (npl) {   // pairs4 (review #3): the view is not 64 KB aligned: align the ABSOLUTE end of the canvas groups
                    uint64_t tva = 0, tsz = 0;
                    np_told = 1;
                    uint64_t from = np_tail_from(npl->used);   // poolbig: after the pool scanout when there is one
                    int ok = pp_pool_tail(nva, nsz, from, &tva, &tsz);
                    if (from != npl->used)
                        np_logf("NETPOOL POOLBIG pool tail for the motion pairs / cam_cb starts after the scanout / the 2.36 tier work: +0x%llx, "
                                "%s 0x%llx bytes (without the scanout: from +0x%llx); grids that do not fit go to "
                                "FlexibleMemory or stay off, as on a title without a pool", (unsigned long long)from,
                                ok ? "tail" : "NO tail,", (unsigned long long)(ok ? tsz : 0u), (unsigned long long)npl->used);
                    if (ok) gv_pairs_set_pool((void *)(uintptr_t)tva, tsz);
                }
            }
#endif
            gv_io_tick();
        }
        // C236T2: the canvas pool came back after a hibernation: the 2.36 tier's work again (the netpool block, or
        // FlexibleMemory), here and not on the submit path
        if (g_canvas_mode) cv_gov_pin_io();   // test switch /data/bb_probe/govpin (the governor held on tier 0)
        pacefix_io();                         // test switch /data/bb_probe/pacefix (post-submit vblank pacing)
        if (g_canvas_mode) {   // GOVBUSY: the busy-skip rule switched FG off (the FG-off notice, once per session)
            static uint32_t s_busy_off_seen, s_depth_off_seen;
            static int s_busy_memo;
            uint32_t n = __atomic_load_n(&cv_gov_busy_off_n, __ATOMIC_ACQUIRE);
            // GOVDEPTH2: a copies OFF without memo (gov_depth flag) shows the same notice once; the memo count stays n
            uint32_t dn = __atomic_load_n(&cv_gov_depth_off_n, __ATOMIC_ACQUIRE);
            if (dn != s_depth_off_seen) { if (!s_busy_off_seen && !s_depth_off_seen) vn_event_s(VN_INERT_OTHER, "GPU too busy"); s_depth_off_seen = dn; }
            if (n != s_busy_off_seen) { if (!s_busy_off_seen && !s_depth_off_seen) vn_event_s(VN_INERT_OTHER, "GPU too busy"); s_busy_off_seen = n; }
            // GOVBUSY3: the second busy OFF (the first probe up failed the same way): classic 2.36 from the next start
            const char *skip = 0;
            int d = gbm_decide(n, s_busy_memo, g_is_neo > 0 && !g_pro_auto, g_bench_enabled, __atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE),
                               cv_gov_is60 || g_detected_60fps, g_auto_canvas, g_canvas_mode, &skip);
            if (d != GBM_NONE) {
                s_busy_memo = 1;
                if (d == GBM_WRITE && g_fgp == FGP_NEW)   // ENGSEL: NEW never reads the memo, so none is written
                    STAGE("budget governor: %s twice, no classic memo (launcher FG path NEW)", GBM_WHY);
                else if (d == GBM_WRITE) busy_memo_write();
                else STAGE("budget governor: %s twice, no classic memo (%s: the next start would not take classic)",
                           GBM_WHY, skip ? skip : "?");
            }
        }
#if defined(CV_C236) && CV_C236
        if (g_canvas_mode && g_inject_on == 8 && __atomic_load_n(&g_cv_c236, __ATOMIC_ACQUIRE) == 3 && g_safe_active &&
            g_mbuf_state == 1 && g_work && !__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE))
            canvas_c236_setup("the canvas pool came back (io thread)");
        // c236fix: the live A/B toggle of the tier's arbiter (/data/bb_probe/c236tr), every 2 s
        if (g_canvas_mode && __atomic_load_n(&g_cv_c236, __ATOMIC_ACQUIRE) != 0) cv_c236_tr_io();
#endif
#if CV_MV_FG && defined(CV_GFLAGS2)
        if (g_canvas_mode && gv_mvfg_on()) canvas_flags_io();
#endif
#if defined(CV_LITE) && CV_C2
        if (g_canvas_mode) canvas_c2_io_tick();
#endif
#if CV_MV_FG
        if (g_canvas_mode && gv_mvfg_on()) canvas_mv_gate_io_tick(sceKernelGetProcessTime());
#endif
        if (g_canvas_mode && __atomic_exchange_n(&g_vov_req, 0, __ATOMIC_ACQ_REL)) {
            if (cv_osd_pipeline_ok()) (void)vov_ready();
        }
        poll_n++;
        uint64_t io_now = sceKernelGetProcessTime();
        {   // notify: FG inert -> one message per reason kind; queued messages go out from this thread only (never the
            // game's render / flip thread), at most one per 3 s (vnotify.h)
            char ir[sizeof(g_inert_reason)];
            memcpy(ir, g_inert_reason, sizeof(ir)); ir[sizeof(ir) - 1u] = 0;
            // said once the same reason held for 5 s (NO MBUF / HDR-FMT can be set for a moment at start and cleared)
            static int vn_ik = -1, vn_said = 0; static uint64_t vn_ik_t = 0;
            int ik = vn_inert_kind(ir);
            if (ik != g_ladder_inert_ik) g_ladder_notified = 0;
            if (ik != vn_ik) { vn_ik = ik; vn_ik_t = io_now; vn_said = 0; }
            if (ik >= 0 && !vn_said && io_now - vn_ik_t >= 5000000ull) {
                vn_said = 1;
                if (!g_ladder_notified)
                    vn_event_s((uint32_t)ik, strncmp(ir, "INERT: ", 7) == 0 ? ir + 7 : ir);
                slog_printf("INERT held 5 s: '%s' | DM free 2M-aligned 0x%zx, 4K 0x%zx | framegen %d fg_off %d 60fps %d "
                            "fmt_ok %d mbuf %d canvas %d", ir, dm_avail(0x200000), dm_avail(0x4000), g_cfg.framegen,
                            g_fg_off, g_detected_60fps, g_fmt_supported, g_mbuf_state, g_canvas_mode);
            }
            char nm[160];
            vn_fg_decide(fg_live_now());
            if (vn_io_tick(io_now, nm, sizeof(nm))) { lg("notify: %s\n", nm); busy = 1; }
            slog_io_tick(g_title_id, NULL, io_now);   // the scan log: file I/O on this thread only
            if (__atomic_load_n(&g_prof_fg_none, __ATOMIC_ACQUIRE)) {
                static int prof_stopped = 0;   // crashfix: FG inert this boot -> no profile copies of game memory
                if (!prof_stopped) {
                    static const char pwhy[] = "FG inert this boot (LADDER): profile copier off";
                    prof_stopped = 1; prof_stop(pwhy); lg("prof_stop: %s\n", pwhy);
                }
            } else if (!gv_search_locked()) {
                prof_io_tick(g_title_id, gv_appver(), io_now);   // the profile: game memory copies + file I/O, this thread
                static int prof_hdr = 0; static uint64_t prof_state_t = 0;
                uint32_t prof_flips = g_flips + g_vo_submit_flips;
                if (prof_enabled() && prof_flips >= 120u && (!prof_hdr || io_now - prof_state_t >= 60000000ull)) {
                    prof_state_t = io_now;
                    char h[384];
                    prof_state_line(h, sizeof(h), prof_hdr ? "STATE" : "HEADER");
                    prof_text(h);
                    char st2[256]; prof_stats(st2, sizeof(st2)); prof_text(st2);
                    prof_hdr = 1;
                }
            }
        }
        {   // crashfix: recovered probe-guard faults (addr, RIP, tid), each logged once, the first VCFG_PROBE_NREC only
            static unsigned pg_cur = 0;
            char pgl[400];
            if (vcfg_probe_fault_fmt(pgl, sizeof(pgl), &pg_cur)) lg("%s\n", pgl);
            crash_handler_watch(io_now);   // the SIGSEGV handler is still crash_sig_handler (else logged once)
#if VCFG_DEV_REMOTE
            static int pgt_armed = 0;   // dev self-test: LOG_DIR/probe_selftest (one-shot) -> one PGTEST line
            if (!pgt_armed) { pgt_armed = 1; vcfg_probe_selftest_arm(LOG_DIR "/probe_selftest", (uintptr_t)crash_sig_handler); }
            if (g_flips + g_vo_submit_flips >= 300u) vcfg_probe_selftest_go();
            if (vcfg_probe_selftest_fmt(pgl, sizeof(pgl))) lg("%s\n", pgl);
#endif
        }
        // Periodic jobs: by wake-up count as before (5000 x 2 ms, 250 x 2 ms), by elapsed time with iolazy.
        int inert_due = g_cc_iolazy ? (!inert_checked && io_now - io_t0 >= CC_IO_INERT_US) : (poll_n == 5000);
        int cfg_due = g_cc_iolazy ? (io_now - cfg_t >= CC_IO_CFG_US) : ((poll_n % 250) == 0);
        if (inert_due) inert_checked = 1;
        if (cfg_due) cfg_t = io_now;
        if (g_log && io_now - cpu_t >= 1000000ull) { cpu_t = io_now; __atomic_store_n(&g_cc_io_cpu_us, cc_cpu_us(CC_CLK_THREAD), __ATOMIC_RELEASE); }
        if (!no_flip_logged && inert_due && g_flips == 0 && g_vo_submit_flips == 0) {
            no_flip_logged = 1;
            snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: NO GNM FLIP");
            size_t dm2m = dm_avail(0x200000), dm4k = dm_avail(0x4000);
            uint32_t rw = __atomic_load_n(&g_api_ring_w, __ATOMIC_ACQUIRE);
            lg("inert: no flip hook (0 flips after 10 s; game does not call sceGnmSubmitAndFlipCommandBuffers, voSubmitFlips=%u, "
               "handle=%d mbuf=%d dm_free_2m=0x%zx dm_free_4k=0x%zx allocs=%u(fail=%u) maps=%u rel=%u batch=%u last_api='%s')\n",
               g_vo_submit_flips, g_handle, g_mbuf_state, dm2m, dm4k,
               g_dbg_allocs, g_dbg_alloc_fail, g_dbg_maps, g_dbg_releases, g_dbg_batch_maps,
               rw ? g_api_ring[(rw - 1u) % API_RING_N] : "none");
            STAGE("inert after 10 s: flips=0 voFlips=%u handle=%d mbuf=%d dm_free_2m=0x%zx dm_free_4k=0x%zx allocs=%u(fail=%u) maps=%u rel=%u batch=%u last_api='%s'",
                  g_vo_submit_flips, g_handle, g_mbuf_state, dm2m, dm4k,
                  g_dbg_allocs, g_dbg_alloc_fail, g_dbg_maps, g_dbg_releases, g_dbg_batch_maps,
                  rw ? g_api_ring[(rw - 1u) % API_RING_N] : "none");
        }
        if (cfg_due && g_inject_on == 8 && !g_bench_enabled) {
            save_adapt_ini();
            cfg_reload_from_disk(0);
        }
        if (g_dump_frame && g_dump_frame != 0xFFFFFFFFu && g_dump_mem && g_flips > g_dump_frame + 2 &&
            (uint32_t)*(volatile uint64_t *)(g_gpu + DUMP_DONE_OFF) != g_dump_frame && g_flips <= g_dump_frame + 120) {
        } else if (g_dump_frame && g_dump_frame != 0xFFFFFFFFu && g_dump_mem && g_flips > g_dump_frame + 120) {
            lg("dump: completion label of frame %u never seen, dump skipped\n", (unsigned)g_dump_frame);
            g_dump_frame = 0xFFFFFFFFu;
        } else if (g_dump_frame && g_dump_frame != 0xFFFFFFFFu && g_flips > g_dump_frame + 2 && g_dump_mem) {
            static const char *names[3] = { "prev", "cur", "mid" };
            for (int i = 0; i < 3; i++) {
                char path[96], tmp[104];
                snprintf(path, sizeof(path), LOG_DIR "/dump_%s.rgba", names[i]);
                snprintf(tmp, sizeof(tmp), "%s.tmp", path);
                FILE *df = fopen(tmp, "wb");
                if (df) { fwrite(g_dump_mem + (size_t)i * 960 * 1080 * 4, 1, 960 * 1080 * 4, df); fflush(df); fclose(df); rename(tmp, path); }
            }
            {
                FILE *ff = fopen(LOG_DIR "/dump_field.bin.tmp", "wb");
                if (ff) { fwrite(g_dump_mem + (size_t)3 * 960 * 1080 * 4, 1, 163200, ff); fflush(ff); fclose(ff); rename(LOG_DIR "/dump_field.bin.tmp", LOG_DIR "/dump_field.bin"); }
            }
            lg("dump written: dump_prev/cur/mid.rgba (960x1080 RGBA8, left half of the screen) + dump_field.bin at frame %u\n", (unsigned)g_dump_frame);
            g_dump_frame = 0xFFFFFFFFu;
        }
        {   // freeze diagnostics: RAWSUB window (10 s), RAWSUB SLOW at once, scan-only stall detector (2 s)
            static uint64_t rs_t = 0, st_t = 0;
            static stall_t st_io;
            if (!rs_t) rs_t = st_t = io_now;
            uint32_t sl = __atomic_exchange_n(&g_rs_slow_us, 0u, __ATOMIC_RELAXED);
            if (sl) {
                uint32_t k = __atomic_load_n(&g_rs_slow_kind, __ATOMIC_RELAXED);
                lg("RAWSUB SLOW %s %.1f ms (flips=%u vo=%u)\n", k == 1u ? "gnm" : (k == 2u ? "vo" : "own"), sl / 1000.0, g_flips, g_vo_submit_flips);
            }
            if (io_now - rs_t >= 10000000ull) {
                rs_t = io_now;
                rawsub_t a, b, c;
                rawsub_take(&g_rs_gnm, &a); rawsub_take(&g_rs_vo, &b); rawsub_take(&g_rs_own, &c);
                if (a.n || b.n || c.n)
                    lg("RAWSUB 10s gnm n=%u hist[%u,%u,%u,%u,%u,%u,%u,%u] max=%.1f ms | vo n=%u hist[%u,%u,%u,%u,%u,%u,%u,%u] max=%.1f ms | own max=%.1f ms\n",
                       a.n, a.hist[0], a.hist[1], a.hist[2], a.hist[3], a.hist[4], a.hist[5], a.hist[6], a.hist[7], a.max_t / 1000.0,
                       b.n, b.hist[0], b.hist[1], b.hist[2], b.hist[3], b.hist[4], b.hist[5], b.hist[6], b.hist[7], b.max_t / 1000.0,
                       c.max_t / 1000.0);
            }
            if (!g_mon_on && io_now - st_t >= 2000000ull) {   // scan-only: no monitor thread, so the detector runs here
                st_t = io_now;
                VoFlipStatus fs2;
                memset(&fs2, 0, sizeof(fs2));
                if (g_handle >= 0 && read_flip_status(g_handle, &fs2) != 0) memset(&fs2, 0, sizeof(fs2));
                stall_step(&st_io, g_flips + g_vo_submit_flips, &fs2, "io");
            }
        }
        __atomic_store_n(&g_io_gate, 0u, __ATOMIC_RELEASE);
        // updnotice.h: at most one manifest GET per 24 h, after 3 min of play, this thread only. Outside g_io_gate:
        // the network call can take seconds and late60_flip_step on the game's flip thread waits on that gate.
        un_io_tick(io_now);
    }
    return NULL;
}

#define REC_SHIFT_STREAK_THR   8u
#define REC_SHIFT_COOLDOWN_US  2000000ull

static volatile int g_rec_shift_applied = 0;
static uint32_t g_rec_odd_streak = 0;
static uint64_t g_rec_last_shift_us = 0;
static const char * volatile g_rec_last_event = NULL;
static const char * volatile g_rec_shift_reason = "init";

static inline uint64_t flip_vblank_count(uint64_t vs_count, uint64_t vs_pt, uint64_t fs_pt)
{
    uint64_t flip_vb = vs_count;
    if (vs_pt > fs_pt + 8341ull && flip_vb > 0) flip_vb--;
    else if (fs_pt > vs_pt + 8341ull) flip_vb++;
    return flip_vb;
}

static void rec_shift_note_event(const char *ev)
{
    if (g_cfg.dbg_rec_shift && ev) g_rec_last_event = ev;
}

static int rec_shift_on_flip(int is_mid, uint64_t flip_vb, uint64_t now_us)
{
    if (!g_cfg.dbg_rec_shift) {
        g_rec_odd_streak = 0;
        g_rec_last_event = NULL;
        g_rec_shift_reason = "init";
        return 0;
    }
    if (!is_mid) return 0;
    if ((flip_vb & 1ull) == 0ull) {
        g_rec_odd_streak = 0;
        g_rec_last_event = NULL;
        return 0;
    }
    int app = g_rec_shift_applied;
    if (app <= 0) return 0;
    g_rec_odd_streak++;
    if (g_rec_odd_streak >= REC_SHIFT_STREAK_THR &&
        (!g_rec_last_shift_us || now_us >= g_rec_last_shift_us + REC_SHIFT_COOLDOWN_US)) {
        const char *why = g_rec_last_event ? g_rec_last_event : "odd_mid_streak";
        g_rec_shift_reason = why;
        g_rec_last_event = NULL;
        uint32_t st = g_rec_odd_streak;
        g_rec_odd_streak = 0;
        g_rec_last_shift_us = now_us;
        g_rec_shift_applied = -app;
        lg("dbg_rec_shift: %u consecutive mid frames on odd vblank (vb=%llu, reason=%s) -> requesting +1 vblank shift #%d\n",
           st, (unsigned long long)flip_vb, why, app + 1);
        return 1;
    }
    return 0;
}

static void *mon_thread(void *arg)
{
    (void)arg;
    VoFlipStatus fs;
    VoVblankStatus vs;
    uint64_t last_count = 0, last_t = 0, win_t = 0, win_vb = 0, osd_t = 0, osd_fcnt = 0;
    int last_buf = -1, pend_max = 0, gcq_max = 0;
    uint32_t pend_skipped_reals = 0u;
    uint32_t ft_mid_nv = 0, ft_real_rec = 0;   // FTRACE: hold of the last generated frame, record of the real on screen
    uint32_t vb_par[2][2] = {{0, 0}, {0, 0}};  // T22a: [0=mid, 1=real][vs.count mod 2] per 2 s window
    for (;;) {
        int woke_vb = cc_mon_wait();   // 500 us sleep as before, or with monev the next vblank / flip event
        g_cc_mon_wakes++;
        if (g_handle < 0) continue;
        memset(&fs, 0, sizeof(fs));
        memset(&vs, 0, sizeof(vs));
        if (read_flip_status(g_handle, &fs) != 0) continue;
        if (sceVideoOutGetVblankStatus(g_handle, &vs) == 0 && vs.processTime) {
            __atomic_store_n(&g_vblank_t_us, vs.processTime, __ATOMIC_RELEASE);
            __atomic_store_n(&g_vblank_cnt, vs.count, __ATOMIC_RELEASE);
            vblank_pll_update(vs.count, vs.processTime);
            if (woke_vb) cc_mon_vblank_latency(vs.processTime);
        }
        __atomic_store_n(&g_cur_pending_flips, (uint32_t)(fs.flipPendingNum > 0 ? fs.flipPendingNum : 0), __ATOMIC_RELEASE);
        {   // LOOP: canvas frame finished on the GPU (seen within one monitor period)
            static uint32_t lp_seen;
            uint32_t sq = __atomic_load_n(&cv_pending_seq, __ATOMIC_ACQUIRE);
            volatile uint32_t *lb = cv_label;
            if (sq && sq != lp_seen && lb && *lb == sq) {
                uint64_t st = __atomic_load_n(&cv_lp_sub_t, __ATOMIC_RELAXED);
                lp_seen = sq;
                if (__atomic_load_n(&cv_lp_sub_seq, __ATOMIC_ACQUIRE) == sq)
                    lp_on_done(&g_lp, st, sceKernelGetProcessTime(), __atomic_load_n(&cv_lp_canvas_us, __ATOMIC_RELAXED));
            }
        }
        __atomic_store_n(&g_cur_gcq, (uint32_t)(fs.gcQueueNum > 0 ? fs.gcQueueNum : 0), __ATOMIC_RELEASE);
        if (fs.flipPendingNum > pend_max) pend_max = fs.flipPendingNum;
        if (fs.gcQueueNum > gcq_max) gcq_max = fs.gcQueueNum;
        if (fs.count != last_count) {
            if (g_mon) { g_mon[1] = (uint32_t)fs.currentBuffer; g_mon[2] = (uint32_t)vs.count; }
            if (last_count) {
                if (fs.count - last_count > 1) g_mon_missed += (uint32_t)(fs.count - last_count - 1);
                if (last_buf >= 0 && fs.processTime > last_t) {
                    uint64_t dt = fs.processTime - last_t;
                    uint32_t nv = (uint32_t)((dt + 8341) / 16683);
                    if (nv < 1) nv = 1;
                    if (nv > 4) nv = 4;
                    g_hist[IS_MID(last_buf) ? 0 : 1][nv - 1]++;
                    if (IS_MID(last_buf)) ft_mid_nv += nv;   // both generated frames of a 3-slot pair
                    else if (ft_real_rec && g_log && __atomic_load_n(&g_ft_w, __ATOMIC_ACQUIRE) - (ft_real_rec - 1u) < FT_N) {
                        uint32_t *fr = &g_ft[(ft_real_rec - 1u) % FT_N][2];
                        __atomic_store_n(fr, ft_with_real_vb(__atomic_load_n(fr, __ATOMIC_RELAXED), nv), __ATOMIC_RELAXED);
                        ft_real_rec = 0;
                    }
                    if (!IS_MID(last_buf) && g_mon) {
                        static uint32_t ema_dt = 16683u;
                        uint32_t dtu = dt > 66732u ? 66732u : (uint32_t)dt;
                        __atomic_store_n(&g_last_real_hold_us, dtu, __ATOMIC_RELEASE);
                        ema_dt = (ema_dt * 3u + dtu) >> 2;
                        uint32_t pll_t = __atomic_load_n(&g_pll_t_interp_q16, __ATOMIC_ACQUIRE);
                        uint32_t t_q16 = pll_t ? pll_t : ((ema_dt << 16) / (ema_dt + 16683u));
                        if (t_q16 < 21845u) t_q16 = 21845u;
                        if (t_q16 > 43691u) t_q16 = 43691u;
                        g_mon[3] = t_q16;
                    }
                }
                uint64_t nf = fs.count - last_count;
                int cur_mid = IS_MID(fs.currentBuffer), last_mid = IS_MID(last_buf);
                if (nf > 1 && fs.currentBuffer >= 0 && last_buf >= 0 && ((nf & 1) ? cur_mid != last_mid : cur_mid == last_mid)) {
                    uint64_t a = (nf + 1) / 2, b = nf / 2;
                    if (cur_mid) { g_mids_shown += a; g_reals_shown += b; pend_skipped_reals += (uint32_t)b; }
                    else { g_reals_shown += a; g_mids_shown += b; pend_skipped_reals += (a > 1) ? (uint32_t)(a - 1) : 0u; }
                    g_mon_gaps++;
                } else {
                    if (nf > 1) pend_skipped_reals += (uint32_t)(cur_mid ? (nf / 2) : ((nf - 1) / 2));
                    if (fs.currentBuffer >= 0 && !IS_MID(fs.currentBuffer) && last_buf >= 0 && IS_MID(last_buf)) g_reals_shown++;
                    if (IS_MID(fs.currentBuffer) && last_buf >= 0 && (!IS_MID(last_buf) || fs.currentBuffer != last_buf)) g_mids_shown++;
                }
                if (fs.currentBuffer >= 0 && !IS_MID(fs.currentBuffer) && fs.currentBuffer < 16) {
                    lat_fifo_on_vout(fs.currentBuffer, fs.flipArg, fs.processTime, pend_skipped_reals);
                    pend_skipped_reals = 0u;
                }
            } else if (fs.currentBuffer >= 0 && !IS_MID(fs.currentBuffer) && fs.currentBuffer < 16) {
                lat_fifo_on_vout(fs.currentBuffer, fs.flipArg, fs.processTime, 0u);
                pend_skipped_reals = 0u;
            }
            if (fs.currentBuffer >= 0 && vs.processTime) {
                uint64_t flip_vb = vs.count;
                if (vs.processTime > fs.processTime + 8341ull && flip_vb > 0) flip_vb--;
                else if (fs.processTime > vs.processTime + 8341ull) flip_vb++;
                vb_par[IS_MID(fs.currentBuffer) ? 0 : 1][flip_vb & 1ull]++;
            }
            if (fs.currentBuffer >= 0 && !IS_MID(fs.currentBuffer) && fs.currentBuffer < 16 && fs.currentBuffer != last_buf) {
                uint32_t fs_slot = __atomic_exchange_n(&g_ft_slot[fs.currentBuffer], 0u, __ATOMIC_ACQ_REL);
                ft_real_rec = 0;
                if (fs_slot && g_log && __atomic_load_n(&g_ft_w, __ATOMIC_ACQUIRE) - (fs_slot - 1u) < FT_N) {
                    uint32_t *fr = &g_ft[(fs_slot - 1u) % FT_N][2];
                    uint32_t fv = __atomic_load_n(fr, __ATOMIC_RELAXED);
                    uint64_t h0 = __atomic_load_n(&g_ft[(fs_slot - 1u) % FT_N][0], __ATOMIC_RELAXED);
                    uint64_t dscr = (uint32_t)fs.processTime - (uint32_t)h0;   // both are process time in us (low 32 bits)
                    fv = ft_with_mid_vb(ft_with_screen(fv, dscr), ft_mid_nv);
                    __atomic_store_n(fr, fv, __ATOMIC_RELAXED);
                    ft_real_rec = fs_slot;
                }
                ft_mid_nv = 0;
            }
            if (fs.currentBuffer >= 0 && !IS_MID(fs.currentBuffer)) g_last_real_buf = fs.currentBuffer;
            if (fs.currentBuffer >= 0 && IS_MID(fs.currentBuffer) && (last_buf < 0 || !IS_MID(last_buf) || fs.currentBuffer != last_buf))
                lp_on_mid(&g_lp, fs.processTime);   // LOOP: a generated frame came on screen
            last_count = fs.count;
            last_t = fs.processTime;
            last_buf = fs.currentBuffer;
        }
        if (g_mon) g_mon[0] = (uint32_t)vs.count;
        {
            static uint64_t rec_last_fcnt = 0;
            static uint32_t rec_last_rh = 0, rec_last_mh = 0, rec_last_miss = 0;
            if (fs.count != rec_last_fcnt) {
                rec_last_fcnt = fs.count;
                uint32_t rh = g_hist[1][1] + g_hist[1][3];
                uint32_t mh = g_hist[0][1] + g_hist[0][3];
                if (g_pace_resync) rec_shift_note_event("resync");
                if (g_pace_timeouts) rec_shift_note_event("pace_timeout");
                if (g_pace_fix) rec_shift_note_event("late_fix");
                if (g_mon_missed != rec_last_miss) { rec_last_miss = g_mon_missed; rec_shift_note_event("flip_gap"); }
                if (mh != rec_last_mh) { rec_last_mh = mh; rec_shift_note_event("mid_hold"); }
                if (rh != rec_last_rh) { rec_last_rh = rh; rec_shift_note_event("real_hold"); }
                if (fs.currentBuffer >= 0 && vs.processTime) {
                    uint64_t flip_vb = flip_vblank_count(vs.count, vs.processTime, fs.processTime);
                    rec_shift_on_flip(IS_MID(fs.currentBuffer) ? 1 : 0, flip_vb, vs.processTime);
                }
            }
        }
        if (!osd_t) { osd_t = vs.processTime; osd_fcnt = fs.count; }
        if (vs.processTime > osd_t + 500000ull) {
            double out_fps = (double)(fs.count - osd_fcnt) * 1e6 / (double)(vs.processTime - osd_t);
            if (out_fps > 60.0) out_fps = 60.0;
            uint32_t prev_out = __atomic_load_n(&g_osd_out_fps_x10, __ATOMIC_ACQUIRE);
            uint32_t cur_out = (uint32_t)(out_fps * 10.0 + 0.5);
            uint32_t sm_out = prev_out ? (prev_out * 2u + cur_out * 2u) / 4u : cur_out;
            __atomic_store_n(&g_osd_out_fps_x10, sm_out, __ATOMIC_RELEASE);
            if (g_canvas_mode) {
                uint32_t cv_us = __atomic_load_n(&cv_lp_canvas_us, __ATOMIC_RELAXED);
                if (cv_us) __atomic_store_n(&g_last_gpu_ms_x100, (cv_us + 5u) / 10u, __ATOMIC_RELEASE);
            }
            osd_t = vs.processTime;
            osd_fcnt = fs.count;
        }
        if (!win_t) { win_t = vs.processTime; win_vb = vs.count; }
        if (vs.processTime > win_t + 2000000) {
            double hz = (double)(vs.count - win_vb) * 1e6 / (double)(vs.processTime - win_t);
            g_last_hz_x10 = (uint32_t)(hz * 10.0 + 0.5);
            {
                uint32_t wq8 = vb_period_q8_from_window(vs.count - win_vb, vs.processTime - win_t);
                if (wq8) __atomic_store_n(&g_vb_win_q8, wq8, __ATOMIC_RELEASE);
            }
            uint32_t cn_ = __atomic_exchange_n(&g_cpu_n, 0u, __ATOMIC_ACQ_REL);
            uint32_t csum_ = __atomic_exchange_n(&g_cpu_sum_us, 0u, __ATOMIC_ACQ_REL);
            uint32_t cmax_ = __atomic_exchange_n(&g_cpu_max_us, 0u, __ATOMIC_ACQ_REL);
            // FGSTATE (#13): "on" only when generated frames were on screen in this window; set up but none shown ->
            // "paused (<reason>)", one FGSTATE line per change. Not set up -> "off" as before.
            static FgsTrack fgs_trk;
            static uint32_t fgs_noted0, fgs_flips0;
            uint32_t fgs_mids = g_hist[0][0] + g_hist[0][1] + g_hist[0][2] + g_hist[0][3];
            uint32_t fgs_noted = __atomic_load_n(&g_fgs_noted, __ATOMIC_RELAXED), fgs_flips = g_flips + g_vo_submit_flips;
            uint32_t fgs_why = fgs_window_why(__atomic_load_n(&g_fgs_why, __ATOMIC_RELAXED), fgs_flips != fgs_flips0,
                                              fgs_noted != fgs_noted0);
            fgs_noted0 = fgs_noted;
            fgs_flips0 = fgs_flips;
            if (fgs_step(&fgs_trk, fgs_mids != 0)) {
                if (fgs_trk.on) lg("FGSTATE on f=%u n=%u\n", fgs_flips, fgs_trk.n);
                else lg("FGSTATE off reason=%s f=%u n=%u\n", fgs_why_name(fgs_why), fgs_flips, fgs_trk.n);
            }
#if VCFG_DEV_REMOTE
            __atomic_store_n(&g_ap_fg_on, (uint32_t)fgs_trk.on, __ATOMIC_RELEASE);
#endif
            int lat_fg_set = (g_cfg.framegen && !g_fg_off && g_fmt_supported && g_mbuf_state == 1 && !g_inert_reason[0]);
            char lat_fg_b[32];
            const char *lat_fg = fgs_status(lat_fg_b, sizeof(lat_fg_b), lat_fg_set, fgs_mids, fgs_why);
            lgd("LATENCY real frame hand-over -> on screen: avg %.1f max %.1f ms (pace %.1f/%.1f vout %.1f/%.1f) (%llu frames) | FG %s preset %d | pending max %d\n",
               g_lat_n ? (double)g_lat_sum / 1000.0 / (double)g_lat_n : 0.0, (double)g_lat_max / 1000.0,
               g_lat_n ? (double)g_lat_pace_sum / 1000.0 / (double)g_lat_n : 0.0, (double)g_lat_pace_max / 1000.0,
               g_lat_n ? (double)g_lat_vout_sum / 1000.0 / (double)g_lat_n : 0.0, (double)g_lat_vout_max / 1000.0,
               (unsigned long long)g_lat_n, lat_fg, g_cfg.preset, pend_max);
            g_lat_sum = g_lat_n = g_lat_max = 0;
            g_lat_pace_sum = g_lat_pace_max = g_lat_vout_sum = g_lat_vout_max = 0;
            lgd("CADENCE (vblanks on screen) mid 1:%u 2:%u 3:%u 4+:%u | real 1:%u 2:%u 3:%u 4+:%u | refresh %.3f Hz | "
               "pending max %d gcq max %d | missed %u (gaps %u) | pace timeouts %u resync %u fix %u | game cpu release->submit avg %.1f max %.1f ms\n",
               g_hist[0][0], g_hist[0][1], g_hist[0][2], g_hist[0][3], g_hist[1][0], g_hist[1][1], g_hist[1][2], g_hist[1][3],
               hz, pend_max, gcq_max, g_mon_missed, g_mon_gaps, g_pace_timeouts, g_pace_resync, g_pace_fix,
               cn_ ? csum_ / 1000.0 / cn_ : 0.0, cmax_ / 1000.0);
            lgd("VB_PARITY (vs.count mod 2) mid even:%u odd:%u | real even:%u odd:%u | shift=%d(applied=%d) mark=%d\n",
               vb_par[0][0], vb_par[0][1], vb_par[1][0], vb_par[1][1],
               g_cfg.dbg_rec_shift, g_rec_shift_applied, g_cfg.dbg_mark_gen);
            memset(vb_par, 0, sizeof(vb_par));
            {
                static uint32_t prev_mon_missed = 0;
                uint32_t mid_w = g_hist[0][0] + g_hist[0][1] + g_hist[0][2] + g_hist[0][3];
                uint32_t real_w = g_hist[1][0] + g_hist[1][1] + g_hist[1][2] + g_hist[1][3];
                uint32_t win_missed = g_mon_missed >= prev_mon_missed ? (g_mon_missed - prev_mon_missed) : g_mon_missed;
                prev_mon_missed = g_mon_missed;
                vq_on_cadence_window(mid_w, real_w, win_missed);
            }
            memset(g_hist, 0, sizeof(g_hist));
            // Keep the CPU measurement visible in the 200-byte flight-recorder rows.
            if (tb_title()) {
                lgd("CPU release->submit avg %.1f max %.1f ms | test=%d FG=%d pcopy=%d preset=%d\n",
                   cn_ ? csum_ / 1000.0 / cn_ : 0.0, cmax_ / 1000.0,
                   VCFG_2BUF_TEST, !g_fg_off, g_pcopy_on, g_cfg.preset);
                tb_report();
            }
            vq_report();
            cc_window_log(vs.processTime - win_t);
            if (g_lp.frames || g_lp.drops) {   // LOOP line, same 2 s window as CADENCE
                char lpb[384];
                lp_format(lpb, sizeof(lpb), &g_lp, __atomic_load_n(&cv_lp_canvas_us, __ATOMIC_RELAXED));
                lgd("%s", lpb);
                lp_window_reset(&g_lp);
            }
            {
                static stall_t stall_mon;
                stall_step(&stall_mon, g_flips + g_vo_submit_flips, &fs, "mon");
            }
            pend_max = gcq_max = 0;
            g_mon_missed = g_pace_timeouts = g_pace_resync = g_pace_fix = g_mon_gaps = 0;
            win_t = vs.processTime;
            win_vb = vs.count;
        }
    }
    return NULL;
}

static void io_start(void)
{
    static int io_started = 0;
    if (io_started) return;
    io_started = 1;
    cc_read_cuts();
    OrbisPthread th2;
    int r2 = scePthreadCreate(&th2, NULL, io_thread, NULL, "bb_io");
    g_lg_async = (r2 == 0);
    lg("io thread started: 0x%08x\n", (unsigned)r2);
}

static void pad_poll_start(void);
static void mon_start(void)
{
    static int started = 0;
    io_start();
    if (started) return;
    started = 1;
    pad_poll_start();
    OrbisPthread th;
    int r = scePthreadCreate(&th, NULL, mon_thread, NULL, "bb_mon");
    g_mon_on = (r == 0);
    lg("cadence monitor thread: 0x%08x\n", (unsigned)r);
}

#define PLL_LEAD_US  2200u
#define PLL_LATCH_US 1550u

static uint32_t vblank_period_us(void)
{
    uint32_t p_q8 = __atomic_load_n(&g_pll_period_q8, __ATOMIC_ACQUIRE);
    if (p_q8 >= (10000u << 8) && p_q8 <= (25000u << 8)) {
        return (p_q8 + 128u) >> 8;
    }
    uint32_t vb_us = (refresh_period_q8() + 128u) >> 8;
    return (vb_us >= 10000u && vb_us <= 25000u) ? vb_us : 16683u;
}

// Compute microseconds remaining until the upcoming vblank edge using the VBlank PLL predictor
// t_vb(k) = phi_vb + k * T_vb (with direct sceVideoOutGetVblankStatus fallback if mon_thread has not sampled within 2 vblanks).
static uint32_t vblank_to_next_edge_us(int32_t handle, uint64_t now_us, uint32_t *out_vb_us)
{
    uint32_t vb_us = vblank_period_us();
    if (out_vb_us) *out_vb_us = vb_us;
    uint64_t vt = __atomic_load_n(&g_vblank_t_us, __ATOMIC_ACQUIRE);
    if ((!vt || now_us > vt + (uint64_t)vb_us * 2ull) && handle >= 0) {
        VoVblankStatus vs;
        memset(&vs, 0, sizeof(vs));
        if (sceVideoOutGetVblankStatus(handle, &vs) == 0 && vs.processTime) {
            vt = vs.processTime;
            __atomic_store_n(&g_vblank_t_us, vt, __ATOMIC_RELEASE);
            __atomic_store_n(&g_vblank_cnt, vs.count, __ATOMIC_RELEASE);
            vblank_pll_update(vs.count, vt);
        }
    }
    uint64_t phi = __atomic_load_n(&g_pll_phi_us, __ATOMIC_ACQUIRE);
    uint32_t p_q8 = __atomic_load_n(&g_pll_period_q8, __ATOMIC_ACQUIRE);
    if (!phi) phi = vt;
    if (p_q8 < (10000u << 8) || p_q8 > (25000u << 8)) p_q8 = vb_us << 8;
    if (!phi) return vb_us >> 1;
    if (now_us <= phi) {
        uint64_t diff = phi - now_us;
        return (diff > 0 && diff <= (uint64_t)vb_us) ? (uint32_t)diff : (vb_us >> 1);
    }
    uint64_t elapsed_q8 = (now_us - phi) << 8;
    uint64_t k = (elapsed_q8 / (uint64_t)p_q8) + 1ull;
    uint64_t next_edge_us = phi + ((k * (uint64_t)p_q8 + 128ull) >> 8);
    if (next_edge_us <= now_us) {
        k++;
        next_edge_us = phi + ((k * (uint64_t)p_q8 + 128ull) >> 8);
    }
    uint32_t rem_us = (uint32_t)(next_edge_us - now_us);
    return rem_us ? rem_us : vb_us;
}

// Predict the true display-time interpolation fraction t_interp = clamp((V_M - V_P) / (V_C - V_P), 0.333, 0.667)
// based on the PLL-predicted VBlank slots for previous real frame P, mid-frame M, and current real frame C.
static uint32_t pll_predict_t_interp_q16(int32_t handle, uint64_t now_us, uint64_t dt_enter_us, uint32_t hold_mid_us)
{
    uint32_t vb_us = 16683u;
    uint32_t to_next_vb_us = vblank_to_next_edge_us(handle, now_us, &vb_us);
    uint32_t to_mid_vb_us = (to_next_vb_us >= PLL_LATCH_US) ? to_next_vb_us : (to_next_vb_us + vb_us);
    uint64_t v_m_us = now_us + (uint64_t)to_mid_vb_us;
    uint64_t v_p_us = __atomic_load_n(&g_pll_last_real_vb_us, __ATOMIC_ACQUIRE);
    if (v_p_us > 0 && v_m_us < v_p_us + (uint64_t)vb_us) {
        v_m_us = v_p_us + (uint64_t)vb_us;
    }

    uint32_t extra_mid_vb = (hold_mid_us > (vb_us >> 1)) ? ((hold_mid_us + (vb_us >> 1)) / vb_us) : 0u;
    uint32_t vb_m_to_c = (__atomic_load_n(&g_pair_slots, __ATOMIC_ACQUIRE) == 3u ? 2u : 1u) + extra_mid_vb;

    uint32_t vb_p_to_m = 1u;
    if (v_p_us > 0 && v_m_us > v_p_us && (v_m_us - v_p_us) <= (uint64_t)vb_us * 6ull) {
        vb_p_to_m = (uint32_t)(((v_m_us - v_p_us) + (vb_us >> 1)) / vb_us);
        if (vb_p_to_m < 1u) vb_p_to_m = 1u;
    } else {
        uint64_t dt_ref = (dt_enter_us >= (uint64_t)vb_us && dt_enter_us <= (uint64_t)vb_us * 6ull)
                          ? dt_enter_us
                          : (uint64_t)(g_ema_frame_us > 20000u ? g_ema_frame_us : (vb_us * 2u));
        uint32_t total_vb = (uint32_t)((dt_ref + (vb_us >> 1)) / vb_us);
        if (total_vb < 2u) total_vb = 2u;
        if (total_vb > 5u) total_vb = 5u;
        vb_p_to_m = (total_vb > vb_m_to_c) ? (total_vb - vb_m_to_c) : 1u;
    }

    uint32_t vb_p_to_c = vb_p_to_m + vb_m_to_c;
    uint32_t t_q16 = 32768u, t2_q16 = 43690u;
    pll_slot_phases_q16(vb_p_to_m, vb_m_to_c, &t_q16, &t2_q16);
    __atomic_store_n(&g_pll_t2_q16, t2_q16, __ATOMIC_RELEASE);

    uint32_t t_permille = (vb_p_to_m * 1000u + (vb_p_to_c >> 1)) / vb_p_to_c; // NOLINT(clang-analyzer-core.UndefinedBinaryOperatorResult): false positive: vb_p_to_c is nonzero on this path
    if (t_permille < 333u) t_permille = 333u;
    if (t_permille > 667u) t_permille = 667u;

    __atomic_store_n(&g_pll_t_interp_q16, t_q16, __ATOMIC_RELEASE);
    __atomic_store_n(&g_pll_t_permille, t_permille, __ATOMIC_RELEASE);
    return t_q16;
}

static void pll_commit_frame_vblank(int32_t handle, uint64_t submit_us, uint32_t hold_mid_us)
{
    uint32_t vb_us = 16683u;
    uint32_t to_next_vb_us = vblank_to_next_edge_us(handle, submit_us, &vb_us);
    uint32_t to_mid_vb_us = (to_next_vb_us >= PLL_LATCH_US) ? to_next_vb_us : (to_next_vb_us + vb_us);
    uint64_t v_m_us = submit_us + (uint64_t)to_mid_vb_us;
    uint64_t prev_vp = __atomic_load_n(&g_pll_last_real_vb_us, __ATOMIC_ACQUIRE);
    if (prev_vp > 0 && v_m_us < prev_vp + (uint64_t)vb_us) {
        v_m_us = prev_vp + (uint64_t)vb_us;
    }
    uint32_t extra_mid_vb = (hold_mid_us > (vb_us >> 1)) ? ((hold_mid_us + (vb_us >> 1)) / vb_us) : 0u;
    uint32_t vb_m_to_c = (__atomic_load_n(&g_pair_slots, __ATOMIC_ACQUIRE) == 3u ? 2u : 1u) + extra_mid_vb;
    uint64_t v_c_us = v_m_us + (uint64_t)vb_m_to_c * (uint64_t)vb_us;
    __atomic_store_n(&g_pll_last_real_vb_us, v_c_us, __ATOMIC_RELEASE);
}

// Vblank-Phase-Aware Adaptive Hold (PRE-SUBMIT PLL):
// Uses the vblank PLL estimator (t_vb(k) = phi_vb + k * T_vb) and elapsed CPU frame interval
// (now - last_submit_enter_t) so that when a game frame arrives late in the 2-vblank window
// (e.g. 23..28 fps, 36..43 ms frame time), the pre-submit sleep automatically shortens to target
// the upcoming vblank edge with PLL_LEAD_US safety margin (guaranteeing mid is latched on the
// target vblank without slipping across the edge).
static uint32_t pll_adaptive_hold_us(int32_t handle, uint64_t now_us, uint64_t dt_enter_us, uint32_t req_hold_us)
{
    uint32_t vb_us = 16683u;
    uint32_t to_next_vb_us = vblank_to_next_edge_us(handle, now_us, &vb_us);
    uint32_t win_2vb_us = vb_us * 2u;
    uint32_t target_edge_us = (dt_enter_us > 0 && (dt_enter_us < (uint64_t)vb_us || to_next_vb_us < PLL_LEAD_US))
                              ? (to_next_vb_us + vb_us)
                              : to_next_vb_us;
    uint32_t vb_budget_us = (target_edge_us > PLL_LEAD_US) ? (target_edge_us - PLL_LEAD_US) : 0u;

    uint32_t rem_2vb_us = 0u;
    if (dt_enter_us > 0 && dt_enter_us < (uint64_t)win_2vb_us) {
        rem_2vb_us = (uint32_t)((uint64_t)win_2vb_us - dt_enter_us);
    }

    uint32_t hold_us = req_hold_us;
    if (hold_us > rem_2vb_us) hold_us = rem_2vb_us;
    if (hold_us > vb_budget_us) hold_us = vb_budget_us;
    if (to_next_vb_us > hold_us) {
        uint32_t rem_after = to_next_vb_us - hold_us;
        if (rem_after >= (PLL_LATCH_US - 200u) && rem_after <= (PLL_LATCH_US + 200u)) {
            uint32_t nudge_us = rem_after - (PLL_LATCH_US - 250u);
            if (hold_us + nudge_us <= req_hold_us) hold_us += nudge_us;
        }
    }
    if (hold_us < req_hold_us) g_pll_shortened++;
    return hold_us;
}

static uint64_t g_dbl_frames = 0;
static int64_t g_pace_off = 0;
// Present-copy state as the pacers see it. With two_buffer or present_copy forced, the history buffer makes
// g_pcopy_avail 1 (on_register_buffers_2buf), so g_pcopy_on = g_pcopy_avail && present_copy != 2 picks timer pacing,
// post-submit release and the deeper drain threshold for that title. shave14 withholds that history buffer
// (g_s14_tail_extra, alloc_pbuf_history) and takes g_pcopy_on to 0 with it; the pacers keep the decision the title has
// without shave14. Rendering still follows g_pcopy_on (no history buffer to copy into).
static int pace_pcopy(void)
{
    return g_pcopy_on || (g_s14_tail_extra && g_cfg.present_copy != 2);
}
static void pace_vblank_ex(int prev2_real, int prev_real, int cur_real, int32_t handle, uint64_t dt_enter_us, int pace_pre)
{
    if (!g_mon_on) { pace_30(); return; }
    g_dbl_frames++;
    // PACEFIX mode 2 (post-submit only): release the game when the previous pair's generated frame is on screen, one
    // refresh before its real (the early-release counter): the game's CPU work gets that refresh back
    volatile uint64_t *cnt = (g_opt_early || (!pace_pre && __atomic_load_n(&g_pacefix, __ATOMIC_ACQUIRE) == 2))
                             ? &g_mids_shown : &g_reals_shown;
    // Present copy (2-buffer games): release the game when the frame before the previous one is on screen, so its CPU
    // work overlaps the GPU of the previous frame (waiting for the previous one serialised them: 26 + 26 ms, 24 fps).
    int64_t step = pace_pcopy() ? 2 : 1;
    int64_t target = (int64_t)g_dbl_frames - step + g_pace_off;
    int64_t have = (int64_t)*cnt;
    if (have > target) {
        g_pace_off = have - ((int64_t)g_dbl_frames - step);
        g_pace_resync++;
        g_rel_t = sceKernelGetProcessTime();
        return;
    }
    if (!g_cfg.dbg_rec_shift) g_rec_shift_applied = 0;
    int do_rec_shift = (g_cfg.dbg_rec_shift && g_rec_shift_applied <= 0 && target >= 1);
    if (do_rec_shift && pace_pre && target < (int64_t)g_dbl_frames - step) {
        g_pace_off = 0;
        target = (int64_t)g_dbl_frames - step;
    }
    uint64_t t0 = sceKernelGetProcessTime();
    uint64_t max_wait_us = 60000ull;
    if (!g_cfg.dbg_rec_shift && pace_pre && dt_enter_us > 0 && cc_pending_flips() <= 1u) {
        max_wait_us = pll_adaptive_hold_us(handle, t0, dt_enter_us, 60000u);
    }
    while ((int64_t)*cnt < target) {
        uint64_t el = sceKernelGetProcessTime() - t0;
        if (!g_cfg.dbg_rec_shift && el >= max_wait_us && cc_pending_flips() <= 1u) {
            g_pace_off = (int64_t)*cnt - ((int64_t)g_dbl_frames - step);
            break;
        }
        if (el > 60000ull) {
            g_pace_off = (int64_t)*cnt - ((int64_t)g_dbl_frames - step);
            g_pace_timeouts++;
            do_rec_shift = 0;
            break;
        }
        sceKernelUsleep(200);
    }
    if (do_rec_shift) {
        uint32_t vb_us = vblank_period_us();
        sceKernelUsleep(vb_us);
        g_rec_shift_applied = (g_rec_shift_applied < 0) ? (-g_rec_shift_applied + 1) : 1;
        lg("dbg_rec_shift: shifted vblank phase by +1 vblank (%u us, active=%d, reason=%s) at flip %u\n",
           vb_us, g_rec_shift_applied, g_rec_shift_reason ? g_rec_shift_reason : "init", g_flips);
    }
    int distinct_ok = (g_ngame == 2) ? (prev_real >= 0 && prev_real != cur_real)
                                     : (prev2_real != cur_real && prev_real != cur_real && prev2_real != prev_real);
    if (distinct_ok && pace_pcopy()) {
        VoFlipStatus fs;
        memset(&fs, 0, sizeof(fs));
        if (read_flip_status(g_handle, &fs) == 0) {
            int late = fs.currentBuffer == cur_real ||
                       (g_opt_early && fs.currentBuffer >= g_mbase && g_last_real_buf == prev_real);
            if (late) { g_pace_off--; g_pace_fix++; }
        }
    }
    g_rel_t = sceKernelGetProcessTime();
}
static void pace_vblank(int prev2_real, int prev_real, int cur_real)
{
    pace_vblank_ex(prev2_real, prev_real, cur_real, g_handle, 0ull, 0);
}

// VCFG timer pacing for FG pairs, per title (LOG_DIR/pace_timer_<TITLE> exists): releases the game once per pair
// period (2 refreshes at the measured period, exact to ~0.01 us: the rounded 59.9 Hz drifted 22 us per pair and made
// the latency a 1.3 ms / 2 s sawtooth) from the previous release, instead of waiting until its previous real
// frame is on screen (pace_vblank). CUSA05571 needs 25 ms per frame but waited ~13 ms more in pace_vblank behind a
// 4-deep flip queue and ran at 24-25 fps. +2 ms on the next release while 3+ flips are pending (drift).
static int g_pace_timer = -1;
static uint64_t g_pair_next;
static void pace_pair_ex(int32_t handle, uint64_t dt_enter_us, int pace_pre, uint32_t nvb)
{
    if (!g_freq) return;
    if (nvb < 2u || nvb > 3u) nvb = 2u;
    uint64_t period = vb_ticks(g_freq, refresh_period_q8(), nvb);   // nvb refreshes (2, or 3 for a 3-slot pair) at the measured period
    uint64_t now = sceKernelGetProcessTimeCounter();
    if (!g_cfg.dbg_rec_shift) g_rec_shift_applied = 0;
    if (!g_pair_next || now > g_pair_next + period * 3) {
        g_pair_next = now + period;
        g_rel_t = sceKernelGetProcessTime();
        return;
    }
    int do_rec_shift = (g_cfg.dbg_rec_shift && g_rec_shift_applied <= 0);
    if (do_rec_shift) {
        uint64_t vb1 = vb_ticks(g_freq, refresh_period_q8(), 1u);
        if (g_pair_next < now) g_pair_next = now + vb1;
        else g_pair_next += vb1;
        g_rec_shift_applied = (g_rec_shift_applied < 0) ? (-g_rec_shift_applied + 1) : 1;
        lg("dbg_rec_shift: shifted timer phase by +1 vblank (active=%d, reason=%s) at flip %u\n",
           g_rec_shift_applied, g_rec_shift_reason ? g_rec_shift_reason : "init", g_flips);
    }
    if (now < g_pair_next) {
        uint64_t us = (g_pair_next - now) * 1000000ull / g_freq;
        if (!g_cfg.dbg_rec_shift && pace_pre && dt_enter_us > 0) {
            uint32_t pll_us = pll_adaptive_hold_us(handle, sceKernelGetProcessTime(), dt_enter_us, (uint32_t)us);
            if (pll_us < us) {
                us = pll_us;
                g_pair_next = now + (uint64_t)us * g_freq / 1000000ull;
            }
        }
        cc_wait_until(g_pair_next);
        now = sceKernelGetProcessTimeCounter();
    }
    g_pair_next += period;
    if (g_pair_next <= now) {
        if (pace_pre && !g_cfg.dbg_rec_shift) {
            uint32_t vb_us = 16683u;
            uint32_t to_next_vb_us = vblank_to_next_edge_us(handle, sceKernelGetProcessTime(), &vb_us);
            uint32_t align_us = (to_next_vb_us > PLL_LEAD_US) ? (to_next_vb_us - PLL_LEAD_US + vb_us) : vb_us;
            g_pair_next = now + (uint64_t)align_us * g_freq / 1000000ull;
        } else {
            g_pair_next = now + period;
        }
    }
    uint32_t drain_thr = pace_pcopy() ? 5u : (pace_pre ? 3u : 4u);
    if (cc_pending_flips() >= drain_thr) g_pair_next += g_freq / 500u;   // drain: +2 ms
    g_rel_t = sceKernelGetProcessTime();
}
static void pace_pair(void) { pace_pair_ex(g_handle, 0ull, 0, 2u); }
static int pace_timer_on(void)
{
    if (g_cfg.pace_order == 3) return 1;
#ifndef fopen
    if (g_cfg.pace_order == 1 || g_cfg.pace_order == 2) return 0;
    {
        static int s_no_timer = -1;
        static char s_no_tid[16];
        if (g_pace_timer < 0 || s_no_timer < 0 || strcmp(s_no_tid, g_title_id) != 0) {
            snprintf(s_no_tid, sizeof(s_no_tid), "%s", g_title_id);
            char np[96]; snprintf(np, sizeof(np), LOG_DIR "/no_pace_timer_%s", g_title_id);
            FILE *nf = fopen(np, "r"); s_no_timer = nf != NULL; if (nf) fclose(nf);
            if (s_no_timer) lg("pacing: vblank (forced by %s)\n", np);
        }
        if (s_no_timer > 0) return 0;
    }
#endif
    if (g_cfg.pace_order == 0 &&
        (pace_pcopy() ||
         vcfg_in_family(g_title_id, "CUSA05571") ||
         vcfg_in_family(g_title_id, "CUSA09311") ||
         vcfg_in_family(g_title_id, "CUSA18534") ||
         vcfg_in_family(g_title_id, "CUSA10123"))) {
        if (g_pace_timer < 0) {
            g_pace_timer = 1;
            lg("pacing: timer (auto for pcopy/%s)%s\n", g_title_id,
               (!g_pcopy_on && g_s14_tail_extra) ? " (shave14: history buffer withheld, present-copy pacing kept)" : "");
        }
        return 1;
    }
#ifndef fopen
    if (g_cfg.pace_order == 0 &&
        (g_cfg.below30 || g_cfg.shallow_queue || g_cfg.preset == 1) &&
        strcmp(g_title_id, "CUSA01439") != 0 &&
        !vcfg_in_family(g_title_id, "CUSA01439")) {
        if (g_pace_timer < 0) {
            char p[96]; snprintf(p, sizeof(p), LOG_DIR "/pace_timer_%s", g_title_id);
            FILE *f = fopen(p, "r"); g_pace_timer = f != NULL; if (f) fclose(f);
            lg("pacing: timer (auto for fast/b30/shq on %s)\n", g_title_id);
        }
        return 1;
    }
#endif
    if (g_pace_timer < 0) {
        char p[96]; snprintf(p, sizeof(p), LOG_DIR "/pace_timer_%s", g_title_id);
        FILE *f = fopen(p, "r"); g_pace_timer = f != NULL; if (f) fclose(f);
        lg("pacing: %s (%s)\n", g_pace_timer ? "timer" : "vblank", p);
    }
    return g_pace_timer;
}

// PACEFIX (live test switch /data/bb_probe/pacefix, read every 2 s by the io thread; absent = the old behaviour): with
// the automatic pacing order (pace_order 0) and vblank pacing, the game's frame is submitted at hand-over and the pacer
// waits after the submit (the post-submit order, pace_order = 2, already used for CUSA16734, CUSA11260, ...), instead
// of holding the game's finished command buffers in the hook until its previous real frame is on screen. Pre-submit
// pacing leaves the game's last GPU work + the canvas only the one refresh between "previous real on screen" and the
// next generated frame's vblank (console 2026-11-27 CUSA08519, OURS regime: pace 24 ms, 6.5 % of the reals shown twice,
// 29.0 fps). The frame reaches the screen on the same vblank either way; the GPU only starts earlier. Timer pacing
// is not changed.
// Mode 2 (file content "2"; empty or "1" = mode 1): as mode 1, and the post-submit wait ends when the previous pair's
// generated frame is on screen instead of its real one (one refresh earlier). Console 2026-11-27 (auto-20261127-204823,
// mode 1): 3.3 % of the reals still shown twice, all of them before a frame whose game time after the release was
// >= 8 ms (19.5 % of those vs 0 % after < 3 ms): the release at "previous real on screen" left the game's CPU work
// and its GPU frame one refresh short. The game, waiting by itself (SELF, 0.2 %), starts that work earlier.
static uint64_t g_pacefix_t;
static void pacefix_io(void)
{
    uint64_t now = sceKernelGetProcessTime();
    if (g_pacefix_t && now - g_pacefix_t < 2000000ull) return;
    g_pacefix_t = now;
    FILE *f = fopen(LOG_DIR "/pacefix", "r");
    int on = 0;
    if (f) { int c = fgetc(f); on = c == '2' ? 2 : 1; fclose(f); }
    if (on != __atomic_load_n(&g_pacefix, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&g_pacefix, on, __ATOMIC_RELEASE);
        lg("pacing: pacefix %s mode %d (" LOG_DIR "/pacefix): %s\n", on ? "ON" : "OFF", on,
           on == 2 ? "post-submit vblank pacing, the game released when the previous generated frame is on screen"
           : on ? "post-submit vblank pacing (the game's frame goes to the GPU at hand-over)" : "the automatic order");
    }
}
// the automatic pacing order: post-submit for present-copy titles; pre-submit otherwise, post-submit with pacefix on
// vblank pacing
static int pacefix_pre_auto(void)
{
    if (pace_pcopy()) return 0;
    return !(__atomic_load_n(&g_pacefix, __ATOMIC_ACQUIRE) && !pace_timer_on());
}

// The below-30 regime's buffer order and feed state, set up once on the game thread (never in plugin_load).
static void b30cost_init(void)
{
    static int done;
    if (done) return;
    done = 1;
    mid_lru_reset(&g_mid_lru, (uint32_t)g_nmid);
    b30x_reset(&g_b30x);
}
// Own time the below-30 regime and its accumulator read: without the GPU time the regime itself adds.
static uint32_t b30_feed(uint64_t own_us)
{
    uint32_t o = own_us < 1000000ull ? (uint32_t)own_us : 0u;
    return b30_feed_us(o, g_b30x.ema_us);
}

static uint32_t med3_u32(uint32_t a, uint32_t b, uint32_t c)
{
    if (a > b) { uint32_t t = a; a = b; b = t; }
    if (b > c) { b = c; }
    return a > b ? a : b;
}

/* N5: the conditions of the late start that do not depend on the moment (the tick adds native_60fps, the streak, the
   static scope and fps_lock); the frame-120 text promises a late start only when this and the scope hold */
static int late60_can_start(void)
{
    return g_late60_flag && g_auto_canvas && !g_bench_enabled && g_ladder_canvas_boot && !g_ladder_classic_boot &&
           g_canvas_mode && !__atomic_load_n(&g_late60_done, __ATOMIC_ACQUIRE) && g_mbuf_state == 0 && !g_safe_active &&
           g_adapt_early_crashes < 2;
}
static void tick(uint32_t n, uint32_t handle, uint32_t index, uint32_t mode)
{
    (void)handle;
    if (!g_freq) g_freq = sceKernelGetProcessTimeCounterFrequency();
    uint64_t now = sceKernelGetProcessTimeCounter();
    if (!g_t0) { g_t0 = g_last = g_win_t = g_fps_win_t = now; }
    double dt = (now - g_last) * 1000.0 / (double)g_freq;
    g_last = now;
    g_win_n++;
    g_fps_win_n++;
    vs_frame();
    if (dt > g_win_max) g_win_max = dt;

    // 1.1: Update 3-tap median filter + EMA of real game frame interval (in us)
    if (n > 2 && dt > 5.0 && dt < 200.0) {
        uint32_t dtu = (uint32_t)(dt * 1000.0 + 0.5);
        g_dt_ring[0] = g_dt_ring[1];
        g_dt_ring[1] = g_dt_ring[2];
        g_dt_ring[2] = dtu;
        uint32_t m3 = med3_u32(g_dt_ring[0], g_dt_ring[1], g_dt_ring[2]);
        g_ema_frame_us = (g_ema_frame_us * 3u + m3) >> 2;
        if (g_ema_frame_us < 16683u) g_ema_frame_us = 16683u;
        if (g_ema_frame_us > 100000u) g_ema_frame_us = 100000u;
        __atomic_store_n(&g_osd_frame_ms_x10, (g_ema_frame_us + 50u) / 100u, __ATOMIC_RELEASE);
    }

    // 1.3: Smooth ~0.5 s real game FPS counter for the corner overlay
    if (now - g_fps_win_t >= g_freq / 2) {
        double secs = (now - g_fps_win_t) / (double)g_freq;
        double rfps = g_fps_win_n / secs;
        uint32_t cur_rfps = (uint32_t)(rfps * 10.0 + 0.5);
        uint32_t prev_rfps = __atomic_load_n(&g_osd_real_fps_x10, __ATOMIC_ACQUIRE);
        uint32_t sm_rfps = prev_rfps ? (prev_rfps + cur_rfps) / 2u : cur_rfps;
        __atomic_store_n(&g_osd_real_fps_x10, sm_rfps, __ATOMIC_RELEASE);
        vs_window(sm_rfps);
        forcefg_sync();   // FORCEFG: a safety block that appeared since ends the force before the native-60 decisions
        // 1.4: Auto-detect 60 fps games during warmup (flips 60..120) before FG pacing begins.
        // Ignore uncapped loading spin-loops (> 75 fps, e.g. CUSA15090 at 754 fps) and games that explicitly set flipRate >= 1.
        if (n >= 60 && n <= INJECT_AFTER_FLIPS && sm_rfps >= 480u && sm_rfps <= 750u && !g_detected_60fps && g_game_flip_rate <= 0) {
            if (fg_forced()) forcefg_note(1u, "frame-120 auto-detect", rfps, n);
            else {
                g_detected_60fps = 1;
                snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
                lg("auto-detect: game runs at %.1f fps (48..75 fps) -> FrameGen auto-disabled (60 Hz output limit)\n", rfps);
            }
        }
        if (n > INJECT_AFTER_FLIPS) {   // fg60: FG set up on a title whose own rate is 60 (fg60 core)
            static fg60_t f60;
            int base = g_inject_on == 8 && g_canvas_mode && g_mbuf_state == 1 && !g_detected_60fps &&
                       !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) && !__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE);
            int setup = base && (g_auto_route || g_cfg.fps_lock != 30), forced = fg_forced();
            forcefg_fg60_seen(forced ? base : 0, sm_rfps, cur_rfps, rfps, n);   // FORCEFG: fg60's shadow, taken when the force ends
            setup = forcefg_fg60_setup(setup, forced);   // FORCEFG: no HOLD, no LEAVE
            int fa = fg60_step(&f60, setup, sm_rfps, cur_rfps);   // START on the smoothed rate, KEEP on the raw one
            if (fa == FG60_HOLD && f60.wins == 1) {
                __atomic_store_n(&g_fg60_hold, 1, __ATOMIC_RELEASE);
                lg("fg60: game delivers %.1f fps of its own with FG set up (flip %u) -> FG held off, watching 5 s\n", rfps, n);
            } else if (fa == FG60_RESUME) {
                __atomic_store_n(&g_fg60_hold, 0, __ATOMIC_RELEASE);   // the canvas sees the seq gap: its next frame is cold
                lg("fg60: game at %.1f fps (< 53) -> FG on again (flip %u)\n", rfps, n);
            } else if (fa == FG60_LEAVE) {
                g_detected_60fps = 1;   // the native-60 state: want_fg 0, the canvas stays resident for the way back
                snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
                g_fg60_left = 1;
                g_late60_30_wins = 0;
                __atomic_store_n(&g_fg60_hold, 0, __ATOMIC_RELEASE);
                int back = fg_auto_reenable_allowed(g_cfg.fps_lock);
                lg("fg60: game held >= 53 fps for 5 s with FG set up -> native 60 (FG off)%s\n",
                   back ? "; FG comes back after >= 8 s at 12..40 fps" : "; fps_lock=60: stays off");
                STAGE("fg60: native 60 after FG set-up at flip %u (%.1f fps)", n, rfps);
                vn_event(VN_LADDER_NATIVE_60, back ? 1u : 0u, 0);
            }
        }
#if VCFG_DEV_REMOTE
        if (g_late60_test && n >= 60 && n <= INJECT_AFTER_FLIPS && !g_detected_60fps && !fg_forced()) {   /* any flip rate: 30 fps titles set 1 */ g_detected_60fps = 1; snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)"); lg("late60_test (dev): game runs at %.1f fps, treated as 60 fps for the frame-120 decision -> native_60fps exit; the late start then needs >= 8 s at 12..40 fps\n",
           rfps); }
#endif
        if (g_is_neo > 0) {
            uint32_t sec_now = (uint32_t)((now - g_t0) / (g_freq ? g_freq : 1ull));
            int log_fps = 0;
            pro_fps_record(&g_pro_fps, sm_rfps, sec_now, &log_fps);
            if (log_fps) {
                lg("PRODIAG fps: sec=%u now=%u.%u min=%u.%u max=%u.%u wins=%u le35=%u mid=%u ge48=%u det60=%d fr=%d\n",
                   sec_now, sm_rfps / 10u, sm_rfps % 10u,
                   g_pro_fps.min_x10 / 10u, g_pro_fps.min_x10 % 10u,
                   g_pro_fps.max_x10 / 10u, g_pro_fps.max_x10 % 10u,
                   g_pro_fps.wins, g_pro_fps.le35, g_pro_fps.mid, g_pro_fps.ge48,
                   (int)g_detected_60fps, (int)g_game_flip_rate);
            }
        }
#if VCFG_DEV_REMOTE
        {
            static uint64_t devfps_t;
            if (sm_rfps && (!devfps_t || now - devfps_t >= 10ull * g_freq)) {
                devfps_t = now;
                uint32_t sec = (uint32_t)((now - g_t0) / (g_freq ? g_freq : 1ull));
                lg("DEVFPS: sec=%u now=%u.%u fg=%d\n", sec, sm_rfps / 10u, sm_rfps % 10u, __atomic_load_n(&g_st_fg_on, __ATOMIC_RELAXED) ? 1 : 0);
            }
        }
#endif
        {   // Track frame rate class transitions (e.g. 60 fps menu/splash -> 30 fps gameplay) and auto-re-enable FG.
            static int rate_class;
            static int low_fps_wins;
            int cls = (sm_rfps >= 480u && sm_rfps <= 750u) ? 60 : (sm_rfps >= 120u && sm_rfps < 400u ? 30 : 0);
            if (cls == 30) low_fps_wins++;
            else if (cls == 60) low_fps_wins = 0;
            g_late60_30_wins = late60_win(g_late60_30_wins, cls, rfps);
            if (n >= 30 && cls && cls != rate_class) {
                if (rate_class) g_vs.rate_changes++;
                if (rate_class) lg("rate change: %d -> %d fps class at flip %u (%.1f fps, detected_60=%d)\n", rate_class, cls, n, rfps, g_detected_60fps);
                rate_class = cls;
            }
            static int lock60_logged;
            if (__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) && !g_detected_60fps && cls == 60 && g_game_flip_rate <= 0) {
                if (fg_forced()) forcefg_note(2u, "late60 at 60 class", rfps, n);
                else {
                    g_detected_60fps = 1;
                    snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
                }
            }
            if (g_detected_60fps && n > INJECT_AFTER_FLIPS && low_fps_wins >= 2) {
                if (g_inject_on == 0) {
                    if (g_ladder_native60 && late60_can_start()) {
                        uint32_t lfmt = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
                        int l60 = late60_fire_check(g_late60_flag,
                                                    late60_scope_ok(g_is_neo > 0, g_bw, g_bh, g_fmt_supported, g_t_dfmt, lfmt),
                                                    g_late60_30_wins, __atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE),
                                                    late60_alloc_quiet_now());
                        if (l60 == L60_SCOPE) {
                            if (!g_ladder_60to30_logged) {
                                g_ladder_60to30_logged = 1;
                                lg("LADDER: 60->30 seen at flip %u (%.1f fps, title %s) -> late canvas skipped: outside the default "
                                   "(base PS4, 1920x1080, SDR): neo=%d %ux%u fmt=0x%x dfmt=%u ('1' in " LOG_DIR "/late60 forces it)\n",
                                   n, rfps, g_title_id, (int)(g_is_neo > 0), g_bw, g_bh, lfmt, g_t_dfmt);
                            }
                        } else if (!fg_auto_reenable_allowed(g_cfg.fps_lock)) {
                            if (!lock60_logged) {
                                lock60_logged = 1;
                                g_ladder_60to30_logged = 1;
                                lg("LADDER: 60->30 seen at flip %u (%.1f fps, title %s), fps_lock=60 -> late canvas stays off\n",
                                   n, rfps, g_title_id);
                            }
                        } else if (l60 == L60_FIRE || l60 == L60_WAIT) {
                            if (l60 == L60_FIRE) {
                                if (__atomic_exchange_n(&g_late60_done, 1, __ATOMIC_ACQ_REL) == 0) {
                                    __atomic_store_n(&g_late60_req, 1, __ATOMIC_RELEASE);
                                    g_ladder_60to30_logged = 1;
                                    lg("LADDER: 60->30 sustained >=8s at flip %u (%.1f fps, wins=%d, title %s) -> starting late canvas ladder\n",
                                       n, rfps, g_late60_30_wins, g_title_id);
                                    STAGE("LADDER: 60->30 sustained >=8s at flip %u (%.1f fps, wins=%d) -> starting late canvas ladder",
                                          n, rfps, g_late60_30_wins);
                                }
                            } else {
                                g_late60_wait_checks++;
                                uint64_t now_us = LATE60_NOW_US();
                                if (now_us < g_late60_wait_t_us) g_late60_wait_t_us = now_us;
                                int periodic = g_late60_wait_logged &&
                                               (now_us - g_late60_wait_t_us) >= LATE60_WAIT_LOG_US;
                                if (!g_late60_wait_logged || periodic) {
                                    uint64_t last_us = __atomic_load_n(&g_late60_last_alloc_us, __ATOMIC_ACQUIRE);
                                    unsigned long long ago_ms = (unsigned long long)((now_us >= last_us) ? (now_us - last_us) / 1000ull : 0ull);
                                    uint32_t acnt = __atomic_load_n(&g_late60_alloc_cnt, __ATOMIC_RELAXED);
                                    g_late60_wait_t_us = now_us;
                                    if (!g_late60_wait_logged) {
                                        g_late60_wait_logged = 1;
                                        lg("late60 wait: game allocating (last %llu ms ago, allocs=%u, flip=%u, wins=%d, title %s)\n",
                                           ago_ms, (unsigned)acnt, n, g_late60_30_wins, g_title_id);
                                        STAGE("late60 wait: game allocating (last %llu ms ago)", ago_ms);
                                    } else {
                                        lg("late60 wait: game allocating (last %llu ms ago, allocs=%u, wait_wins=%u, flip=%u, wins=%d)\n",
                                           ago_ms, (unsigned)acnt, (unsigned)g_late60_wait_checks, n, g_late60_30_wins);
                                        STAGE("late60 wait: game allocating (last %llu ms ago, allocs=%u, wait_wins=%u)",
                                              ago_ms, (unsigned)acnt, (unsigned)g_late60_wait_checks);
                                    }
                                }
                            }
                        }
                    } else if (g_ladder_native60 && !g_ladder_60to30_logged) {
                        g_ladder_60to30_logged = 1;
                        lg("LADDER: 60->30 seen at flip %u (%.1f fps, title %s) after native_60fps exit; late canvas start disabled\n",
                           n, rfps, g_title_id);
                    }
                } else if ((g_fg60_left && g_late60_30_wins < LATE60_MIN_30_WINS) || (g_cls_auto && g_late60_30_wins < LATE60_MIN_30_WINS)) {
                    // fg60 left FG for native 60: back only after the late start's 8 s at 12..40 fps (hysteresis)
                } else if (fg_auto_reenable_allowed(g_cfg.fps_lock)) {
                    if (g_fg60_left) lg("fg60: %d windows at 12..40 fps after native 60 -> FG back\n", g_late60_30_wins);
                    g_fg60_left = 0;
                    g_detected_60fps = 0;
                    g_inert_reason[0] = 0;
                    if (g_known_game && !g_menu_open) { g_cfg.framegen = 1; g_fg_off = 0; }
                    g_last_disk_hash = 0;
                    gv_start(g_inject_on == 8 && mbufs_ready(handle) && fg_res_supported(g_bw, g_bh));
                    lg("auto-detect: game dropped to %.1f fps (30 fps class) -> FrameGen auto-enabled\n", rfps);
                } else if (!lock60_logged) {   // fps_lock = 60: the player wants the game free, without frame generation
                    lock60_logged = 1;
                    lg("auto-detect: game dropped to %.1f fps (30 fps class), fps_lock=60 -> FrameGen stays off, game free up to 60 fps\n", rfps);
                }
            }
        }
        g_fps_win_t = now;
        g_fps_win_n = 0;
    }

    if (n <= 30)
        lg("gnm #%u t=%.3fs dt=%.2fms idx=%u mode=%u\n", n, (now - g_t0) / (double)g_freq, dt, index, mode);
    if (now - g_win_t >= g_freq * 2) {
        double secs = (now - g_win_t) / (double)g_freq;
        lgd("STAT gnm: %.1f flips/s, max dt %.1f ms (window %.1fs)\n", g_win_n / secs, g_win_max, secs);
        if (!g_mon_on) cc_fgoff_log();
        g_win_t = now; g_win_n = 0; g_win_max = 0.0;
    }
}

static int dcb_mem_ok(uintptr_t a, size_t n)
{
    if (!a || !n || a + n < a) return 0;
    uintptr_t end = a + n, cur = a;
    while (cur < end) {
        OrbisKernelVirtualQueryInfo vq;
        memset(&vq, 0, sizeof(vq));
        if (sceKernelVirtualQuery((const void *)cur, 0, &vq, sizeof(vq)) == 0 &&
            (uintptr_t)vq.unk01 <= cur && (uintptr_t)vq.unk02 > cur) {
            if (!vq.isCommitted) return 0;
            if ((vq.unk04 & 0x01 /*PROT_CPU_READ*/) == 0) return 0;
            cur = (uintptr_t)vq.unk02;
            continue;
        }
        void *s = NULL, *en = NULL;
        int32_t prot = 0;
        if (sceKernelQueryMemoryProtection((void *)cur, &s, &en, &prot) != 0) return 0;
        if ((uintptr_t)s > cur || (uintptr_t)en <= cur) return 0;
        if ((prot & 0x01 /*PROT_CPU_READ*/) == 0) return 0;
        cur = (uintptr_t)en;
    }
    return 1;
}

static int og2_cpu_writable(uintptr_t a, size_t n)
{
    uintptr_t end = a + n, cur = a;
    if (!a || !n || end < a) return 0;
    while (cur < end) {
        void *s = NULL, *en = NULL;
        int32_t prot = 0;
        if (sceKernelQueryMemoryProtection((void *)cur, &s, &en, &prot) != 0) return 0;
        if ((uintptr_t)s > cur || (uintptr_t)en <= cur || (prot & 0x02 /*PROT_CPU_WRITE*/) == 0) return 0;
        cur = (uintptr_t)en;
    }
    return 1;
}

// One display group: the game's buffer on screen into ours. Our buffer is write-combined: the copy is drained with
// sfence before VideoOut is asked to show it.
static int og2_copy(void *dst, const void *src, size_t n)
{
    if (!dcb_mem_ok((uintptr_t)src, n) || !og2_cpu_writable((uintptr_t)dst, n)) return 0;
    memcpy(dst, src, n);
    __asm__ volatile("sfence" ::: "memory");
    return 1;
}

#if VCFG_BENCH
#include "bench_capture.h"
#endif

#define AUTO_CANVAS_FILE LOG_DIR "/auto_canvas"

static int auto_canvas_word_char(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_';
}

// Kill-switch (/data/bb_probe/auto_canvas): returns 0 when the standalone word 'off' appears outside '#' / ';' comments.
static int auto_canvas_decide(const char *txt)
{
    if (!txt) return 1;
    const char *p = txt;
    while (*p) {
        if (*p == '#' || *p == ';') {
            while (*p && *p != '\n') p++;
            continue;
        }
        if ((p[0] == 'o' || p[0] == 'O') && (p[1] == 'f' || p[1] == 'F') && (p[2] == 'f' || p[2] == 'F') &&
            (p == txt || !auto_canvas_word_char(p[-1])) && !auto_canvas_word_char(p[3])) {
            return 0;
        }
        p++;
    }
    return 1;
}

static int auto_canvas_read_flag(void)
{
    char buf[256];
    int fd = sceKernelOpen(AUTO_CANVAS_FILE, 0, 0);
    if (fd < 0) return 1;
    long n = (long)sceKernelRead(fd, buf, sizeof(buf) - 1u);
    sceKernelClose(fd);
    if (n <= 0) return 1;
    buf[n] = 0;
    return auto_canvas_decide(buf);
}

#define LATE60_FILE LOG_DIR "/late60"

static int late60_ci_eq(const char *s, size_t n, const char *lit)
{
    size_t i = 0;
    while (i < n && lit[i]) {
        char a = s[i], b = lit[i];
        if (a >= 'A' && a <= 'Z') a = (char)(a - 'A' + 'a');
        if (a != b) return 0;
        i++;
    }
    return i == n && lit[i] == 0;
}

static int late60_title_match(const char *s, size_t n, const char *title)
{
    if (!title || !title[0]) return 0;
    size_t i = 0;
    while (i < n && title[i] == s[i]) i++;
    if (i == n && title[i] == 0) return 1;
#ifdef VCFG_TITLE_FAMILIES
    if (n == 9u && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A') {
        char id[10];
        memcpy(id, s, 9u);
        id[9] = 0;
        return strcmp(vcfg_title_family(id), vcfg_title_family(title)) == 0;
    }
#endif
    return 0;
}

/* late60 flag core */
// Late canvas start (/data/bb_probe/late60): absent (NULL) -> LATE60_DEFAULT (base PS4 1080p SDR only, late60_scope_ok);
// '0' or 'off' -> LATE60_OFF (kill switch); empty/comment-only, '1', '*', 'on', 'all', or matching CUSAxxxxx (exact or
// family) -> LATE60_FORCED; a CUSA list without this title -> LATE60_OFF.
static int __attribute__((unused)) late60_decide(const char *txt, const char *title)
{
    if (!txt) return LATE60_DEFAULT;
    int any = 0;
    for (const char *p = txt; *p;) {
        while (*p == ' ' || *p == ',' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        if (*p == '#' || *p == ';') {
            while (*p && *p != '\n') p++;
            continue;
        }
        if (!*p) break;
        const char *s = p;
        while (*p && *p != ' ' && *p != ',' && *p != '\t' && *p != '\r' && *p != '\n' && *p != '#' && *p != ';') p++;
        size_t n = (size_t)(p - s);
        if (late60_ci_eq(s, n, "0") || late60_ci_eq(s, n, "off")) return LATE60_OFF;
        if (late60_ci_eq(s, n, "1") || late60_ci_eq(s, n, "*") || late60_ci_eq(s, n, "on") || late60_ci_eq(s, n, "all"))
            return LATE60_FORCED;
        if (late60_title_match(s, n, title)) return LATE60_FORCED;
        any = 1;
    }
    return any ? LATE60_OFF : LATE60_FORCED;
}
/* end late60 flag core */

static int __attribute__((unused)) late60_read_flag(void)
{
    char buf[256];
    int fd = sceKernelOpen(LATE60_FILE, 0, 0);
    if (fd < 0) return late60_decide(NULL, g_title_id);
    long n = (long)sceKernelRead(fd, buf, sizeof(buf) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    buf[n] = 0;
    return late60_decide(buf, g_title_id);
}

static void __attribute__((unused)) late60_strike_path(char *out, size_t cap)
{
    snprintf(out, cap, LOG_DIR "/late60-%s.strike", g_title_id);
}

static int __attribute__((unused)) late60_strike_read(void)
{
    char p[96];
    late60_strike_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}

static int __attribute__((unused)) late60_strike_write(void)
{
    char p[96], b[64];
    late60_strike_path(p, sizeof(p));
    int n = snprintf(b, sizeof(b), "late60\n");
    size_t len = (n > 0) ? ((size_t)n < sizeof(b) ? (size_t)n : sizeof(b) - 1u) : 0u;
    int fd = sceKernelOpen(p, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0 || !len) {
        if (fd >= 0) sceKernelClose(fd);
        STAGE("late60 strike_write_fail: open %s failed (fd=%d) -> aborting late start", p, fd);
        return 0;
    }
    long wr = (long)sceKernelWrite(fd, b, len);
    int cr = sceKernelClose(fd);
    if (wr != (long)len || cr < 0) {
        sceKernelUnlink(p);
        STAGE("late60 strike_write_fail: write %s failed (wr=%ld/%zu close=%d) -> aborting late start",
              p, wr, len, cr);
        return 0;
    }
    return 1;
}

static void __attribute__((unused)) late60_strike_clear(void)
{
    char p[96];
    late60_strike_path(p, sizeof(p));
    sceKernelUnlink(p);
}

/* CAMPUB core */
// The per-title crash guard of a feature started during the game, late60's rule for any feature: <LOG_DIR>/<kind>-<CUSA>
// .strike written before the set-up, removed after LATE60_GOOD_FG_FRAMES good FG frames, deleted by a new plugin version
// (late60 keeps its own four helpers: test_late60_step compiles them by name, and its strike stays one-shot).
// CAMPUB2: the file holds a counter, "<kind> <n>": the sessions in a row that set the feature up and ended before the
// good frames (a crash, or a player who quit inside those ~20 s - both leave the file). An old-format / unreadable text
// counts as 1. The caller decides what a count means (camvec: 1 = try again and write 2, 2 = off).
static void vstrike_path(const char *kind, char *out, size_t cap) { snprintf(out, cap, LOG_DIR "/%s-%s.strike", kind, g_title_id); }
static int vstrike_count(const char *txt)   // "<kind> <n>": n; anything else (old format, garbage) -> 1 (the file exists)
{
    const char *q = txt;
    if (!q) return 1;
    while (*q && *q != ' ' && *q != '\t' && *q != '\r' && *q != '\n') q++;   // the kind token
    while (*q == ' ' || *q == '\t') q++;
    int n = 0, digits = 0;
    for (; *q >= '0' && *q <= '9'; q++) { if (n < 1000) n = n * 10 + (*q - '0'); digits = 1; }
    return digits && n >= 1 ? (n > 99 ? 99 : n) : 1;
}
static int vstrike_read(const char *kind)   // 0 = no file, else the counter (>= 1)
{
    char p[96], b[32];
    vstrike_path(kind, p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    b[n > 0 ? n : 0] = 0;
    return vstrike_count(b);
}
static int vstrike_write(const char *kind, int count)
{
    char p[96], b[32];
    vstrike_path(kind, p, sizeof(p));
    int n = snprintf(b, sizeof(b), "%s %d\n", kind, count < 1 ? 1 : count);
    size_t len = (n > 0) ? ((size_t)n < sizeof(b) ? (size_t)n : sizeof(b) - 1u) : 0u;
    int fd = sceKernelOpen(p, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0 || !len) {
        if (fd >= 0) sceKernelClose(fd);
        return 0;
    }
    long wr = (long)sceKernelWrite(fd, b, len);
    int cr = sceKernelClose(fd);
    if (wr != (long)len || cr < 0) { sceKernelUnlink(p); return 0; }
    return 1;
}
static void vstrike_clear(const char *kind)
{
    char p[96];
    vstrike_path(kind, p, sizeof(p));
    sceKernelUnlink(p);
}
// /data/bb_probe/camvec: late60's parser (absent -> default, '0' / 'off' / a CUSA list without the title -> off, '1' /
// '*' / 'on' / 'all' / empty / the title's CUSA -> forced) + the dev camvec modes '2' / '3' / '5' (forced)
static int camvec_decide(const char *txt, const char *title)
{
    if (txt) {
        const char *q = txt;
        while (*q == ' ' || *q == '\t' || *q == '\r' || *q == '\n') q++;
        if ((q[0] == '2' || q[0] == '3' || q[0] == '5') && (!q[1] || q[1] == ' ' || q[1] == '\t' || q[1] == '\r' || q[1] == '\n'))
            return LATE60_FORCED;
    }
    return late60_decide(txt, title);
}
static volatile int g_camvec_strike_armed = 0;
static volatile uint32_t g_camvec_fg_good = 0;
static int g_camvec_leftover = 0;   // CAMPUB2: the strike counter found at plugin load (0 none, 1 one earlier session)
static int camvec_strike_arm(void)   // gv's IO thread, before the camera path's set-up (the write stays before the map)
{
    if (!vstrike_write("camvec", g_camvec_leftover + 1)) {
        STAGE("camvec: strike_write_fail " LOG_DIR "/camvec-%s.strike -> camera path not started", g_title_id);
        return 0;
    }
    __atomic_store_n(&g_camvec_fg_good, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_camvec_strike_armed, 1, __ATOMIC_RELEASE);
    STAGE("camvec: armed crash guard " LOG_DIR "/camvec-%s.strike (count %d) before the camera set-up%s", g_title_id,
          g_camvec_leftover + 1, g_camvec_leftover ? ": one earlier session ended before 600 good FG frames, trying again" : "");
    return 1;
}
static void camvec_strike_drop(void)   // the set-up was refused: nothing runs, nothing to guard
{
    if (__atomic_exchange_n(&g_camvec_strike_armed, 0, __ATOMIC_ACQ_REL) == 1) vstrike_clear("camvec");
}
static void camvec_note_good_fg_frame(void)   // the flip paths, next to late60_note_good_fg_frame
{
    if (!__atomic_load_n(&g_camvec_strike_armed, __ATOMIC_RELAXED)) return;
    if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) return;
#ifdef CV_WINDOW
    if (g_canvas_mode && __atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE) != 0) return;
#endif
    uint32_t n = __atomic_add_fetch(&g_camvec_fg_good, 1u, __ATOMIC_ACQ_REL);
    if (n >= LATE60_GOOD_FG_FRAMES && __atomic_exchange_n(&g_camvec_strike_armed, 0, __ATOMIC_ACQ_REL) == 1) {
        vstrike_clear("camvec");
        STAGE("camvec: %u good FG frames with the camera path -> removed " LOG_DIR "/camvec-%s.strike", n, g_title_id);
    }
}
// gv's IO thread: FG live on the canvas (fg_live_now), and unless forced late60's default scope (base PS4 1920x1080 SDR)
static int camvec_scope_now(int forced)
{
    if (fg_live_now() != 1 || !g_canvas_mode) return 0;
    if (forced) return 1;
    uint32_t lf = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
    return late60_scope_ok(g_is_neo > 0, g_bw, g_bh, g_fmt_supported, g_t_dfmt, lf);
}
/* end CAMPUB core */
static void camvec_boot(void)   // plugin_load, after gv_camcap_load (the dev camvec file may have armed CAMPROD already)
{
    char buf[256];
    int fd = sceKernelOpen(LOG_DIR "/camvec", 0, 0);
    int d;
    if (fd < 0) d = camvec_decide(NULL, g_title_id);
    else {
        long n = (long)sceKernelRead(fd, buf, sizeof(buf) - 1u);
        sceKernelClose(fd);
        buf[n > 0 ? n : 0] = 0;
        d = camvec_decide(buf, g_title_id);
    }
    int pub = d == LATE60_FORCED ? 1 : d == LATE60_DEFAULT ? 2 : 0;   // gv.h CAM_PUB_*
    int left = pub ? vstrike_read("camvec") : 0;   // CAMPUB2: 1 = one session left it (a quick quit or a crash): try again
    g_camvec_leftover = left >= 1 ? 1 : 0;
    int struck = left >= 2;                          // two sessions in a row: off for the title / version
    gv_campub_set(pub, struck, alloc_gv_dm_only, camvec_scope_now, camvec_strike_arm, camvec_strike_drop);
}

// ---- PS4 Pro diagnostics & pro_try runtime watchdog (ONLY called when g_is_neo > 0) ----
static void prodiag_log_reg(int32_t handle, int32_t startIndex, int32_t bufferNum, void *const *addresses, const VoAttr *attr)
{
    if (g_is_neo <= 0 || !attr) return;
    VoResStatus rs;
    memset(&rs, 0, sizeof(rs));
    int32_t rrc = sceVideoOutGetResolutionStatus(handle, &rs);
    if (rrc == 0 && rs.width > 0u && rs.height > 0u) {
        g_pro_res_ok = 1;
        g_pro_res = rs;
        g_pro_downscale = (attr->width > rs.width || attr->height > rs.height) ? 1 : 0;
    } else {
        g_pro_res_ok = 0;
        g_pro_downscale = 0;
    }
    size_t gap = 0;
    uint32_t align_lo = 0;
    if (addresses && bufferNum > 0 && addresses[0]) {
        uintptr_t a0 = (uintptr_t)addresses[0];
        uintptr_t low = a0 & (~a0 + 1u);
        align_lo = low > 0x40000000u ? 0x40000000u : (uint32_t)low;
        if (bufferNum >= 2 && addresses[1]) {
            uintptr_t a1 = (uintptr_t)addresses[1];
            gap = a1 > a0 ? (size_t)(a1 - a0) : (size_t)(a0 - a1);
        }
    }
    size_t raw_stride = (size_t)attr->pitchInPixel * (size_t)((attr->height + 63u) & ~63u) * 4u;
    size_t est_stride = (raw_stride + 0x7FFFFu) & ~(size_t)0x7FFFFu;
    int hdr_pq = (attr->format == 0x88740000u) ? 1 : 0;
    int bit10  = ((attr->format >> 24) == 0x88u) ? 1 : 0;
    STAGE("PRODIAG reg: start=%d num=%d fmt=0x%08x tiling=%u aspect=%u buf=%ux%u pitch=%u opt=0x%08x hdr_pq=%d bit10=%d gap=0x%zx stride=0x%zx align=0x%x | vout rc=0x%x out=%ux%u pane=%ux%u hz=%llu flags=0x%x downscale=%d",
          startIndex, bufferNum, attr->format, attr->tilingMode, attr->aspectRatio,
          attr->width, attr->height, attr->pitchInPixel, attr->option, hdr_pq, bit10,
          gap, est_stride, align_lo, (unsigned)rrc, rs.width, rs.height, rs.paneWidth, rs.paneHeight,
          (unsigned long long)rs.refreshRate, (unsigned)rs.flags, g_pro_downscale);
    lg("PRODIAG reg: start=%d num=%d fmt=0x%08x tiling=%u aspect=%u buf=%ux%u pitch=%u opt=0x%08x hdr_pq=%d bit10=%d gap=0x%zx stride=0x%zx align=0x%x | vout rc=0x%x out=%ux%u pane=%ux%u hz=%llu flags=0x%x downscale=%d\n",
       startIndex, bufferNum, attr->format, attr->tilingMode, attr->aspectRatio,
       attr->width, attr->height, attr->pitchInPixel, attr->option, hdr_pq, bit10,
       gap, est_stride, align_lo, (unsigned)rrc, rs.width, rs.height, rs.paneWidth, rs.paneHeight,
       (unsigned long long)rs.refreshRate, (unsigned)rs.flags, g_pro_downscale);
}

static void prodiag_log_frame120(uint32_t handle)
{
    if (g_is_neo <= 0) return;
    VoResStatus rs;
    memset(&rs, 0, sizeof(rs));
    if (sceVideoOutGetResolutionStatus((int32_t)handle, &rs) == 0 && rs.width > 0u && rs.height > 0u) {
        g_pro_res_ok = 1;
        g_pro_res = rs;
        g_pro_downscale = (g_bw > rs.width || g_bh > rs.height) ? 1 : 0;
    }
    size_t dm_tot = (size_t)sceKernelGetDirectMemorySize();
    size_t dm64 = dm_avail(0x10000u), dm2m = dm_avail(0x200000u), flex = 0;
    ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex);
    unsigned pool_mb = 0;
#ifdef VCFG_NETPOOL
    if (__atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE) == NP_READY) pool_mb = (unsigned)(g_np.size >> 20);
#endif
    uint32_t fmt = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
    int hdr_pq = (fmt == 0x88740000u) ? 1 : 0;
    int bit10  = ((fmt >> 24) == 0x88u) ? 1 : 0;
    size_t surf1 = scan_surface_stride();
    ProMemFit mf;
    size_t cv_scan = surf1 > 0x800000u ? ((surf1 + 0x1FFFFFu) & ~(size_t)0x1FFFFFu) : 0x800000u;   // Neo tiled: 0xa00000
    size_t cv_full = cv_scan + CV_POOL_BYTES + CV_CTL_BYTES + GPU_SZ;
    size_t cv_lite = cv_scan + CV_LITE_POOL_HIST + CV_CTL_BYTES + GPU_SZ;
    pro_mem_forecast(dm64, dm2m, flex, pool_mb, surf1, cv_full, cv_lite, WORK_SZ_8 + GPU_SZ, g_bw, g_bh, &mf);
    const char *mode_s = (g_inject_on == 8 && mbufs_ready(handle) && !g_detected_60fps)
                         ? (g_pro_try ? "pro_try_classic" : (g_canvas_mode ? "canvas" : "classic"))
                         : "native_scan";
    uint32_t ow = g_pro_res_ok ? g_pro_res.width : 0u, oh = g_pro_res_ok ? g_pro_res.height : 0u;
    STAGE("PRODIAG gate: neo=1 buf=%ux%u out=%ux%u downscale=%d fmt=0x%08x tiling=%u det60=%d hdr_pq=%d bit10=%d pro_try=%d mode=%s refused='%s' classic_memo=%d",
          g_bw, g_bh, ow, oh, g_pro_downscale, fmt, (unsigned)g_attr.tilingMode, (int)g_detected_60fps,
          hdr_pq, bit10, (int)g_pro_try, mode_s, g_inert_reason, g_ladder_wrote_memo);
    lg("PRODIAG gate: neo=1 buf=%ux%u out=%ux%u downscale=%d fmt=0x%08x tiling=%u det60=%d hdr_pq=%d bit10=%d pro_try=%d mode=%s refused='%s' classic_memo=%d\n",
       g_bw, g_bh, ow, oh, g_pro_downscale, fmt, (unsigned)g_attr.tilingMode, (int)g_detected_60fps,
       hdr_pq, bit10, (int)g_pro_try, mode_s, g_inert_reason, g_ladder_wrote_memo);
    STAGE("PRODIAG mem: dm_tot=0x%zx dm_free64=0x%zx dm_free2m=0x%zx flex=0x%zx pool_mb=%u surf1=0x%zx need_cls1=0x%zx need_cls2=0x%zx fits_cv=%d fits_cls1=%d fits_cls2=%d",
          dm_tot, dm64, dm2m, flex, pool_mb, surf1, mf.need_cls1, mf.need_cls2, mf.fits_cv, mf.fits_cls1, mf.fits_cls2);
    lg("PRODIAG mem: dm_tot=0x%zx dm_free64=0x%zx dm_free2m=0x%zx flex=0x%zx pool_mb=%u surf1=0x%zx need_cls1=0x%zx need_cls2=0x%zx fits_cv=%d fits_cls1=%d fits_cls2=%d\n",
       dm_tot, dm64, dm2m, flex, pool_mb, surf1, mf.need_cls1, mf.need_cls2, mf.fits_cv, mf.fits_cls1, mf.fits_cls2);
    if (g_pro_cls) {
        int cls_unusable = !g_fmt_supported || !fg_res_supported(g_bw, g_bh) || g_inject_on != 8 || !mbufs_ready(handle);
        int cls_native60 = g_detected_60fps && (g_fg_off || !(g_cfg.fps_lock == 30 && !g_auto_route));
        if ((cls_unusable || cls_native60) && __atomic_exchange_n(&g_pro_try_strike_armed, 0, __ATOMIC_ACQ_REL) == 1) {
            pro_try_strike_clear();
            if (cls_unusable) __atomic_store_n(&g_pro_try_active, 0, __ATOMIC_RELEASE);
            STAGE("PROPATH: classic on PS4 Pro, %s at frame 120 -> removed " LOG_DIR "/pro_cls-%s.strike",
                  cls_unusable ? "FG not tried (unsupported/no buffers)" : "60 fps native", g_title_id);
        }
    }
    // PROTRY: one line with everything the next step needs (boot-<CUSA>.txt via STAGE and the trace via lg, both in the
    // 06 BETA pack): the switch, the output, format, buffers, memory free vs the canvas need, the path, the result,
    // the strike. The survive line ("PROTRY: survived ...") follows when the try reaches PRO_CV_GOOD_FRAMES.
    {
        int fg_on = g_inject_on == 8 && mbufs_ready(handle) && !g_detected_60fps && g_inert_reason[0] == 0;
        const char *res = fg_on ? "FG on" : (g_inert_reason[0] ? g_inert_reason : (g_detected_60fps ? "60 fps native" : "FG off"));
        const char *st = g_pro_cv_struck ? "paused" : __atomic_load_n(&g_pro_try_strike_armed, __ATOMIC_ACQUIRE) ? "armed"
                         : __atomic_load_n(&g_pro_cv_cleared, __ATOMIC_ACQUIRE) ? "cleared" : "none";
        size_t need = cv_scan + CV_POOL_BYTES + CV_CTL_BYTES + GPU_SZ;
        char pa[200], pb[200];   // the state half and the frame / memory half (STAGE lines hold 259 bytes, lg 383)
        snprintf(pa, sizeof(pa), "try=%d src=%s gate=%s path=%s canvas=%d result='%.48s' strike=%s%s%.40s%s",
                 (int)g_pro_cv_try, g_pro_cv_src == 2 ? "flag" : g_pro_cv_src == 1 ? "switch" : "off",
                 pro_gate_name(g_pro_gate_code), g_ladder_tag_last, (int)__atomic_load_n(&g_pro_cv_active, __ATOMIC_ACQUIRE),
                 res, st, g_pro_cv_struck ? " (" : "", g_pro_cv_struck ? g_pro_strike_why : "", g_pro_cv_struck ? ")" : "");
        snprintf(pb, sizeof(pb), "out=%ux%u buf=%ux%u pitch=%u fmt=0x%08x dfmt=%u hdr_pq=%d bufs=%d tiling=%u det60=%d "
                 "free64=%zuM free2m=%zuM flex=%zuM pool=%uM need=%zuM fits_cv=%d",
                 ow, oh, g_bw, g_bh, g_pitch, fmt, g_t_dfmt, hdr_pq, g_ngame, (unsigned)g_attr.tilingMode,
                 (int)g_detected_60fps, dm64 >> 20, dm2m >> 20, flex >> 20, pool_mb, need >> 20, mf.fits_cv);
        STAGE("PROTRY: %s", pa);
        STAGE("PROTRY frame: %s", pb);
        lg("PROTRY: %s | %s\n", pa, pb);
    }
}

static void prodiag_wd_poll(uint32_t cur_flip)
{
    if (g_is_neo <= 0 || !__atomic_load_n(&g_pro_try_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_pro_try_tripped, __ATOMIC_ACQUIRE)) return;
    if (!g_pro_wd_last_seq || !g_gpu || !g_work || !g_pro_wd_last_mid_va) return;
    uint32_t last_seq = g_pro_wd_last_seq;
    uint32_t last_slot = g_pro_wd_last_slot;
    uint64_t last_mid_va = g_pro_wd_last_mid_va;
    size_t last_bytes = g_pro_wd_last_bytes;
    g_pro_wd_last_seq = 0;   // PROPATH2 F1: consume each submitted FG seq once (do not re-poll stale seq while FG is off)
    volatile uint32_t *lbl = (volatile uint32_t *)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0x900u);
    int done = (*lbl == last_seq) ? 1 : 0;
    uint32_t luma = 0u, nz = 0u;
    if (done) {
        uint32_t l0 = *(const volatile uint32_t *)(g_work + W8_MISC + 8u);
        uint32_t l1 = *(const volatile uint32_t *)(g_work + W8_MISC + 12u);
        luma = l0 > l1 ? l0 : l1;
        nz = pro_wd_sample_mid((const volatile uint32_t *)(uintptr_t)last_mid_va, last_bytes, g_t_dfmt);
    }
    int ev = pro_wd_step(&g_pro_wd, done, luma, nz);
    if (ev == PRO_WD_CLEAR_ARMED) {
        if (__atomic_exchange_n(&g_pro_try_strike_armed, 0, __ATOMIC_ACQ_REL) == 1)
            pro_try_strike_clear();
        STAGE("PRODIAG pro_try: %u good non-black FG frames verified -> cleared startup strike", (unsigned)PRO_WD_GOOD_CLEAR);
        lg("PRODIAG pro_try: %u good non-black FG frames verified -> cleared startup strike\n", (unsigned)PRO_WD_GOOD_CLEAR);
    } else if (ev >= PRO_WD_TRIP_BLACK) {
        const char *why = pro_wd_reason(ev);
        __atomic_store_n(&g_pro_try_tripped, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_try_active, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_try_strike_armed, 0, __ATOMIC_RELEASE);
        g_fg_off = 1;
        g_inject_on = 0;
        snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: PRO_TRY %s", why);
        pro_try_strike_write(why);
        STAGE("PRODIAG watchdog: tripped (%s) at flip %u (luma=%u mid_nz=%u) -> FG off & wrote %s-%s.strike",
              why, cur_flip, luma, nz, g_pro_strike_kind, g_title_id);
        lg("PRODIAG watchdog: tripped (%s) at flip %u (luma=%u mid_nz=%u) -> FG off & wrote %s-%s.strike\n",
           why, cur_flip, luma, nz, g_pro_strike_kind, g_title_id);
        if (g_pro_cls) vn_event_full(VN_PRO, PRO_N_CLS_WD, 0u, NULL);   // PROPATH: classic picture check failed, paused
        else vn_event_s(VN_INERT_OTHER, "PRO_TRY WATCHDOG");
    }
}

static void prodiag_wd_note_submit(uint64_t mid_va, uint32_t slot, uint32_t seq, size_t surf_bytes)
{
    if (g_is_neo <= 0 || !__atomic_load_n(&g_pro_try_active, __ATOMIC_ACQUIRE)) return;
    g_pro_wd_last_mid_va = mid_va;
    g_pro_wd_last_slot   = slot;
    g_pro_wd_last_seq    = seq;
    g_pro_wd_last_bytes  = surf_bytes;
}

static size_t ladder_ours_dm(void)
{
    size_t b = 0;
    if (g_pre_mem && g_pre_mem_phys >= 0) b += g_pre_size;
    if (g_pre_work && g_pre_work_phys >= 0) b += g_pre_work_sz;
    if ((g_gpu || g_pre_gpu) && g_pre_gpu_phys >= 0) b += g_gpu_sz;
    if (g_pbuf && g_pbuf_phys >= 0) b += g_pbuf_sz;
    if (cv_ctl && cv_ctl_phys >= 0) b += CV_CTL_BYTES;
#ifdef VCFG_NETPOOL
    if (g_cv_hist && g_cv_hist_phys >= 0) b += g_cv_hist_sz;
#endif
    return b;
}

#ifndef LADDER_IO_START
#define LADDER_IO_START() io_start()
#endif

static void ladder_enter_scan_only(void)
{
    if (g_mbuf_state == 1) return;
    release_early_dump();
    release_early_mem();
    release_early_work();
    release_early_gpu();
    release_pbuf();
    canvas_lite_drop();
    canvas_close();
    g_inject_on = 0;
    if (!gv_scan_only_on()) gv_scan_only_start();
    if (g_late60_flag) __atomic_add_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
    LADDER_IO_START();
    if (g_late60_flag) __atomic_sub_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
}

static void ladder_safe_refuse_scan_only(void)
{
    if (!g_auto_canvas || g_bench_enabled || g_adapt_early_crashes >= 2 || g_fg_off) return;
    if (g_inject_on >= 1 && g_inject_on <= 7) return;
    if (strcmp(g_inert_reason, "INERT: SAFE MODE") == 0) return;
    if (g_safe && !g_safe_active) ladder_enter_scan_only();
}

#undef LADDER_CALL
#define LADDER_CALL(x) x
static void ladder_finish_frame120(uint32_t handle)
{
    if (!g_auto_canvas || g_bench_enabled) return;
    if (!g_ladder_canvas_boot && !g_ladder_classic_boot) return;
    if (g_inject_on >= 1 && g_inject_on <= 7) return;
    size_t flex_av = 0;
    ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_av);
    unsigned pool_mb = 0;
    int on_pool = 0;
#ifdef VCFG_NETPOOL
    if (__atomic_load_n(&g_np.st, __ATOMIC_ACQUIRE) == NP_READY) pool_mb = (unsigned)(g_np.size >> 20);
    on_pool = (g_cv_np != 0);
#endif
    uint32_t fmt = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
    int fg_live = (g_inject_on == 8 && mbufs_ready(handle) && fg_res_supported(g_bw, g_bh) && !g_detected_60fps);
    int step = 0;
    const char *tag = "unknown";
    const char *why = "";
    char why_buf[224];
    why_buf[0] = 0;
    int late_start = __atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE);   // the late set-up (late60_flip_step)
    if (fg_live && g_canvas_mode) {
        int tb10 = (g_auto_10bit_used || g_t_dfmt == 9u);
        if (on_pool) {
            step = 2;
            tag = tb10 ? "netpool_10bit" : "netpool";
            why = tb10 ? "2_10_10_10 (0x88000000) canvas in external physhm pool"
                       : "canvas in external physhm pool";
            if (late_start) vn_event(VN_LADDER_LATE60, 2u, tb10 ? 10u : 0u);
            else vn_event(VN_LADDER_CV_POOL, tb10 ? 10u : 0u, (uint32_t)(g_mem_tight != 0));   // 'tight' only if it is
        } else if (tb10) {
            step = 3;
            tag = g_cv_lite == 0 ? "canvas_10bit" : "canvas_10bit_lite";
            why = "2_10_10_10 (0x88000000 ~30 fps) canvas in game memory";
            if (late_start) vn_event(VN_LADDER_LATE60, 3u, (uint32_t)g_cv_lite);
            else vn_event(VN_LADDER_CV_10BIT, (uint32_t)g_cv_lite, 0);
        } else {
            step = 1;
            tag = g_cv_lite == 0 ? "canvas_full" : (g_cv_lite <= 2 ? "canvas_lite" : "canvas_pcl");
            why = "canvas fits game memory";
            if (late_start) vn_event(VN_LADDER_LATE60, 1u, (uint32_t)g_cv_lite);
            else vn_event(VN_LADDER_CV_GAME, (uint32_t)g_cv_lite, 0);
        }
        if (late_start) {
            snprintf(why_buf, sizeof(why_buf), "late60 after native_60fps: %s", why);
            why = why_buf;
        }
        g_ladder_notified = 1;
        g_ladder_inert_ik = -1;
    } else if (fg_live && !g_canvas_mode && g_ladder_classic_boot) {
        step = 4;
        tag = "classic_236";
        if (g_ladder_memo_boot) {
            snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load (memo: %.140s)", g_ladder_memo_line);
            vn_event_full(VN_LADDER_CLASSIC, 1u, fmt, "PLUGIN_LOAD");
        } else {
            int strike = 0;
#ifdef VCFG_NETPOOL
            strike = np_strike_read();
#endif
            if (g_is_neo > 0 && g_pro_cls_why) snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load (PS4 Pro: %s)", g_pro_cls_why);
            else if (g_fgp == FGP_CLASSIC && g_fgp_base) snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load (built-in classic default, base PS4)");
            else if (g_fgp == FGP_CLASSIC) snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load (launcher FG path CLASSIC 2.36)");
            else snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load (%s%s)",
                     g_ladder_cv_denied ? "canvas denied for title" : (cv_classic_title() ? "cv_classic_title" : "AUTO classic"),
                     strike ? ", .nopool" : ", no pool");
            if (g_is_neo > 0 && g_pro_auto && g_pro_cls) vn_event_full(VN_PRO, PRO_N_CLS_AUTO, 0u, NULL);   // PROPATH: AUTO fell back to classic
            else vn_event_full(VN_LADDER_CLASSIC, 0u, fmt, "PLUGIN_LOAD");
        }
        why = why_buf;
        g_ladder_notified = 1;
        g_ladder_inert_ik = -1;
    } else if (g_ladder_canvas_boot && g_adapt_early_crashes < 2 && g_detected_60fps &&
               (g_canvas_mode || g_fg_off || !mbufs_ready(handle))) {
        ladder_enter_scan_only();
        g_ladder_native60 = 1;
        g_ladder_60to30_logged = g_late60_done;
        step = 5;
        tag = "native_60fps";
        why = "game already ~60 fps -> native + scan-only";
        {
            uint32_t lf = g_cv_scanout_fmt ? g_cv_scanout_fmt : g_attr.format;
            int late_on = late60_can_start() && fg_auto_reenable_allowed(g_cfg.fps_lock) &&
                          late60_gate(g_late60_flag, late60_scope_ok(g_is_neo > 0, g_bw, g_bh, g_fmt_supported, g_t_dfmt, lf));
            if (late_on) why = "game already ~60 fps -> native + scan-only; late60 armed: FG starts after >= 8 s at 30 fps";
            vn_event(VN_LADDER_NATIVE_60, late_on ? 1u : 0u, 0);
        }
        g_ladder_notified = 1;
        g_ladder_inert_ik = vn_inert_kind(g_inert_reason);
    } else if (g_ladder_canvas_boot && g_adapt_early_crashes < 2 && !fg_live && !g_detected_60fps &&
               !g_fg_off && !g_safe_never && strcmp(g_inert_reason, "INERT: SAFE MODE") != 0) {
        ladder_enter_scan_only();
        if (g_ladder_wrote_memo && g_memo_boots) {   // else the memo will not be read: say what this launch does
            const char *cf = g_cv_fail_tag[0] ? g_cv_fail_tag : "CANVAS LOWMEM";
            step = 4;
            tag = "classic_memo";
            __atomic_store_n(&g_prof_fg_none, 1, __ATOMIC_RELEASE);   // FG inert this boot: the profile copier stops
            if (g_cv_fail_short > 0u) {
                snprintf(why_buf, sizeof(why_buf),
                         "canvas failed (%s: need=0x%zx free=0x%zx short=0x%zx %u.%uMB, fmt=0x%x) -> classic-%s.auto written; native + scan-only this launch",
                         cf, g_cv_fail_need, g_cv_fail_free, g_cv_fail_short,
                         g_cv_short_10th_mb / 10u, g_cv_short_10th_mb % 10u, fmt, g_title_id);
                vn_event_full(VN_LADDER_CLASSIC, g_cv_short_10th_mb, fmt, cf);
            } else if (strstr(cf, "RES")) {
                snprintf(why_buf, sizeof(why_buf),
                         "canvas failed (%s: %ux%u fmt=0x%x) -> classic-%s.auto written; native + scan-only this launch",
                         cf, g_bw, g_bh, fmt, g_title_id);
                vn_event_full(VN_LADDER_CLASSIC, g_bw, g_bh, cf);
            } else {
                snprintf(why_buf, sizeof(why_buf),
                         "canvas failed (%s: fmt=0x%x %ux%u neo=%d) -> classic-%s.auto written; native + scan-only this launch",
                         cf, fmt, g_bw, g_bh, (int)g_is_neo, g_title_id);
                vn_event_full(VN_LADDER_CLASSIC, 0u, fmt, cf);
            }
        } else {
            const char *cw = strncmp(g_inert_reason, "INERT: ", 7) == 0 ? g_inert_reason + 7 : g_inert_reason;
            if (!cw[0]) cw = "REFUSED";
            const char *cf = g_cv_fail_tag[0] ? g_cv_fail_tag : cw;
            if (!g_fmt_supported) cf = "CANVAS FORMAT";
            else if (!fg_res_supported(g_bw, g_bh)) cf = "CANVAS RES";
            step = 5;
            tag = "scan_only";
            __atomic_store_n(&g_prof_fg_none, 1, __ATOMIC_RELEASE);   // FG inert this boot: the profile copier stops
            if (g_cv_fail_short > 0u) {
                // The player is told to restart only when the next start will really TRY the early display reserve: the
                // memo is on the disk (a failed write leaves none, though g_ss_refused is 1) and the profile lets
                // plugin_load take it (ss_want: not shave_mode 2, not 1 with reg_mode 2). It is a try, not a promise:
                // the reserved start can be refused again (review 2026-11-18, A3), so the text says "retry".
                int learned = (g_ss_refused == 1) && ss_memo_read() &&
                              ss_want(g_ss_enabled, g_canvas_mode, 1, g_bench_enabled, g_cfg.shave_mode, g_cfg.reg_mode, 0, 0);
                char cfr[80];
                snprintf(cfr, sizeof(cfr), "%s%s", cf, learned ? " RESTART" : "");
                snprintf(why_buf, sizeof(why_buf),
                         "%s (%s: need=0x%zx free=0x%zx short=0x%zx %u.%uMB, fmt=0x%x) -> native + scan-only%s",
                         late_start ? "late60 failed" : "FG impossible",
                         cf, g_cv_fail_need, g_cv_fail_free, g_cv_fail_short,
                         g_cv_short_10th_mb / 10u, g_cv_short_10th_mb % 10u, fmt,
                         learned ? "; the player is told a restart retries FG" : "");
                if (late_start) vn_event_full(VN_LADDER_LATE60, 0u, 0u, cf);
                else if (!g_pro_gate_said) vn_event_full(VN_LADDER_SCAN_ONLY, g_cv_short_10th_mb, fmt, cfr);
            } else if (strstr(cf, "RES")) {
                snprintf(why_buf, sizeof(why_buf),
                         "%s (%s: %ux%u, %s) -> native + scan-only", late_start ? "late60 failed" : "FG impossible",
                         cf, g_bw, g_bh, cw);
                if (late_start) vn_event_full(VN_LADDER_LATE60, 0u, 0u, cf);
                else if (!g_pro_gate_said) vn_event_full(VN_LADDER_SCAN_ONLY, g_bw, g_bh, cf);
            } else {
                snprintf(why_buf, sizeof(why_buf),
                         "%s (%s: fmt=0x%x, %s) -> native + scan-only", late_start ? "late60 failed" : "FG impossible",
                         cf, fmt, cw);
                if (late_start) vn_event_full(VN_LADDER_LATE60, 0u, 0u, cf);
                else if (!g_pro_gate_said) vn_event_full(VN_LADDER_SCAN_ONLY, g_cv_short_10th_mb, fmt, cf);
            }
        }
        why = why_buf;
        g_ladder_notified = 1;
        g_ladder_inert_ik = vn_inert_kind(g_inert_reason);
    } else if (g_ladder_classic_boot && !fg_live && !g_fg_off && !g_safe_never && g_adapt_early_crashes < 2) {
        if (!g_detected_60fps && g_mbuf_state != 1) {
            ladder_enter_scan_only();
            const char *cw = strncmp(g_inert_reason, "INERT: ", 7) == 0 ? g_inert_reason + 7 : g_inert_reason;
            snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load also refused (%s) -> native + scan-only",
                     cw[0] ? cw : "NO MBUF");
            step = 5;
            tag = "classic_refused";
            __atomic_store_n(&g_prof_fg_none, 1, __ATOMIC_RELEASE);   // FG inert this boot: the profile copier stops
            why = why_buf;
        } else if (g_detected_60fps) {
            step = 5;
            tag = "native_60fps";
            why = "classic boot saw ~60 fps -> native";
            if (g_cfg.fps_lock == 30 && !g_auto_route) {   // the player's lock: FG runs at once (30 + 30), no 'not needed'
                why = "classic boot saw ~60 fps -> FG at 30 + 30 (fps_lock=30 chosen by the player)";
            } else {
                vn_event(VN_LADDER_NATIVE_60, (g_cls_auto && fg_auto_reenable_allowed(g_cfg.fps_lock)) ? 1u : 0u, 0);
            }
            g_ladder_notified = 1;
            g_ladder_inert_ik = vn_inert_kind(g_inert_reason);
        } else {
            const char *cw = strncmp(g_inert_reason, "INERT: ", 7) == 0 ? g_inert_reason + 7 : g_inert_reason;
            snprintf(why_buf, sizeof(why_buf), "classic 2.36 from plugin_load also refused (%s) -> native",
                     cw[0] ? cw : "NO MBUF");
            step = 5;
            tag = "classic_refused";
            __atomic_store_n(&g_prof_fg_none, 1, __ATOMIC_RELEASE);   // FG inert this boot: the profile copier stops
            why = why_buf;
        }
    } else {
        return;
    }
    g_ladder_tag_last = tag;   // PROTRY line (prodiag_log_frame120)
    size_t dm64 = dm_avail(0x10000u), dm2m = dm_avail(0x200000u), ours = ladder_ours_dm();
    // ENGSEL: a launcher FG path other than AUTO is named at the front of the reason (AUTO lines stay as they were)
    char fgp_pre[64];
    fgp_pre[0] = 0;
    if (g_fgp_want != FGP_AUTO && !g_fgp_base)   // the built-in base PS4 default names itself in the reason
        snprintf(fgp_pre, sizeof(fgp_pre), "[fg_path %s %s%s] ", fgp_name(g_fgp_want),
                 g_fgp == g_fgp_want ? "honoured" : "-> AUTO: ", g_fgp == g_fgp_want ? "" : (g_fgp_why ? g_fgp_why : "?"));
    lg("LADDER step %d (%s): %s%s | DM free 64K=0x%zx 2M=0x%zx ours=0x%zx flex=0x%zx pool=%uMB fmt=0x%x %ux%u 60fps=%d\n",
       step, tag, fgp_pre, why, dm64, dm2m, ours, flex_av, pool_mb, fmt, g_bw, g_bh, g_detected_60fps);
    STAGE("LADDER step %d (%s): %s%s | DM free 64K=0x%zx 2M=0x%zx ours=0x%zx flex=0x%zx pool=%uMB fmt=0x%x",
          step, tag, fgp_pre, why, dm64, dm2m, ours, flex_av, pool_mb, fmt);
    g_vs.ladder = step;
}

// Shared FG context initializer at frame INJECT_AFTER_FLIPS for both sceGnmSubmitAndFlipCommandBuffers and
// decoupled sceVideoOutSubmitFlip games.
static void vout_fg_ctx_init(uint32_t handle, int from_vout)
{
    if (g_late60_flag) __atomic_add_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
    g_inject_on = read_mode_raw();
    FILE *tf = fopen(LOG_DIR "/inject", "r");
    if (tf) {
        int ch = fgetc(tf);
        if (ch >= '1' && ch <= '8') g_inject_on = ch - '0';
        for (int k = 0; k < 8 && (ch = fgetc(tf)) != EOF; k++) {
            if (ch == 'p') g_opt_phase = 1;
            if (ch == 'e') g_opt_early = 1;
            if (ch == 'm') g_opt_marker = 1;
        }
        fclose(tf);
    }
    flush_map_run();
    if (!g_late60_active && g_dbg_hooks) { crash_load_modules(); crash_handlers_install(); }
    cfg_reload_from_disk(1);
    char safe_reason[sizeof(g_inert_reason)];
    if (!g_late60_active && g_safe_early) {
        safe_marker(2);
        // scanout_share: a start reached frame 120 -> the silent ends are no longer consecutive; the start that
        // wrote .miss itself keeps it (it is the one after the silent end, its frame 120 says nothing about it)
        if (!g_ss_miss_new) ss_miss_drop();
        char cpath[64], ppath[72];
        snprintf(cpath, sizeof(cpath), LOG_DIR "/crash-%s.txt", g_title_id);
        snprintf(ppath, sizeof(ppath), LOG_DIR "/crash-%s.prev.txt", g_title_id);
        // keep the previous start's crash report as .prev (field evidence) only if one exists: a healthy boot leaves .prev alone
        int rot = boot_rotate_prev(cpath, ppath);
        STAGE("safe mode: the early start reached frame %d (%s) -> marker set; crash report %s", INJECT_AFTER_FLIPS,
              from_vout ? "VideoOutSubmitFlip" : "SubmitAndFlip",
              rot == 0 ? "rotated to .prev" : rot > 0 ? "absent (.prev kept)" : "rotate FAILED");
        if (rot < 0) lg("crash rotate %s -> %s failed: ret 0x%x\n", cpath, ppath, (unsigned)rot);
    }
    if (g_is_neo > 0) classic_memo_res_check();
    if (g_ngame < 2 && g_game_idx_hi >= 2 && g_game_idx_hi <= 8) g_ngame = g_game_idx_hi;
    if (g_safe && g_safe_never) { g_safe_done = 1; snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: SAFE GIVEN UP"); }
    if (g_safe && !g_safe_done) {
        if (__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) &&
            (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) || !late60_alloc_quiet_now())) {
            g_safe_done = 1;
            safe_refuse(__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) ? "MEM HIBERNATING" : "GAME ALLOCATING");
        } else if (g_inject_on == 8) safe_try_activate(handle);
        else safe_refuse("MODE");
    } else if (!g_safe && !g_safe_done && g_mbuf_state != 1 && g_inject_on == 8 && g_ngame >= 2) {
        if (__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE) &&
            (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) || !late60_alloc_quiet_now())) {
            g_safe_done = 1;
            safe_refuse(__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) ? "MEM HIBERNATING" : "GAME ALLOCATING");
        } else {
            safe_try_activate(handle);
        }
    }
    if (g_auto_np_waiting) {
        g_auto_np_waiting = 0;
        g_inject_on = 0;
        if (g_late60_flag) __atomic_sub_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
        return;
    }
    memcpy(safe_reason, g_inert_reason, sizeof(safe_reason));
    if (g_safe && !g_safe_active) g_inject_on = 0;   // unverified title that was refused: observe only
    if (!g_fmt_supported) snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: HDR/FMT 0x%x", g_attr.format);
    else if (!fg_res_supported(g_bw, g_bh)) snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: RES %ux%u", g_bw, g_bh);
    else if (!mbufs_ready(handle)) snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: NO MBUF (%d)", g_nbuf);
    else if (g_detected_60fps && g_fg_off) snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
    else g_inert_reason[0] = 0;

    if (g_safe && !g_safe_active && safe_reason[0]) memcpy(g_inert_reason, safe_reason, sizeof(g_inert_reason));
    lg("injection mode %d (%s, title %s, known=%d, fg_off=%d, preset=%d, sharpness=%d%%, enhance=%d, overlay=%d, inert='%s'), work memory %s\n",
       g_inject_on, from_vout ? "vout_flip" : "gnm_flip", g_title_id, g_known_game, g_fg_off, g_cfg.preset, g_cfg.sharpness,
       g_cfg.upscale, g_cfg.overlay, g_inert_reason, g_work_garlic ? "garlic" : "onion");
    if (g_is_neo < 0) { g_is_neo = sceKernelIsNeoMode() ? 1 : 0; g_t_is_neo = (uint32_t)g_is_neo; }
    lg("console: neo=%d (T# alt_tile_mode t[6]=0x%08x), output %ux%u pitch %u tiling %u, tile index %u, overlay bitmaps %u\n",
       (int)g_is_neo, (unsigned)(g_is_neo && g_attr.tilingMode == 0 ? GNM_T6_ALT_TILE_MODE_NEO : 0u), g_bw, g_bh, g_pitch,
       (unsigned)g_attr.tilingMode, (unsigned)(g_attr.tilingMode == 0 ? 10u : 8u), (unsigned)VOV_NBUF);
    tile_load();
    lg("tile index: override %d, sweep %d (sweep default off; L3 + D-pad Left/Right changes the index in game)\n", (int)g_tile_override, (int)g_tile_sweep);
    if (g_inject_on >= 6 && mbufs_ready(handle)) mon_start();
#if VCFG_DEV_REMOTE
    io_start();   // dev: remote.txt is polled on the io thread even when injection is off
#endif
    gv_set_display(g_buf, g_nbuf, g_bw, g_bh);
    gv_start(g_inject_on == 8 && mbufs_ready(handle) && fg_res_supported(g_bw, g_bh) && !g_detected_60fps);
    LADDER_CALL(ladder_finish_frame120(handle));
    LADDER_CALL(ladder_safe_refuse_scan_only());
    if (g_is_neo > 0) prodiag_log_frame120(handle);
    if (from_vout) g_vout_fg_inited = 1;
    __atomic_store_n(&g_fg_decided, 1, __ATOMIC_RELEASE);   // fg_live_now: the frame-120 decision is taken
    save_adapt_ini();
    if (g_late60_flag) __atomic_sub_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
}

static void late60_flip_step(uint32_t handle, int from_vout)
{
#ifdef VCFG_NETPOOL
    if (!__atomic_load_n(&g_late60_req, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&g_late60_np_hold, __ATOMIC_ACQUIRE)) {
        if (NP_HOLD() && !np_loader_gone()) return;
        if (__atomic_exchange_n(&g_late60_np_hold, 0, __ATOMIC_ACQ_REL) == 1) {
            g_np_deferred = 0;
            __atomic_store_n(&g_late60_req, 1, __ATOMIC_RELEASE);
        }
    }
#endif
    int req = __atomic_exchange_n(&g_late60_req, 0, __ATOMIC_ACQ_REL);
    if (!req) return;
    while (__atomic_exchange_n(&g_io_gate, 1u, __ATOMIC_ACQUIRE)) sceKernelUsleep(50);
    __atomic_add_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
    int first = !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE);
#ifdef VCFG_NETPOOL
    int hold = NP_HOLD() && !np_loader_gone();
#else
    int hold = 0;
#endif
    if (!hold && !__atomic_load_n(&g_late60_strike_armed, __ATOMIC_RELAXED)) {
        if (!late60_strike_write()) {
            if (!first) {
                g_detected_60fps = 1;
                snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
                g_safe_done = 1;
                g_ladder_native60 = 1;
                if (from_vout) g_vout_fg_inited = 1;
                g_np_deferred = 0;
                ladder_enter_scan_only();
                __atomic_store_n(&g_late60_active, 0, __ATOMIC_RELEASE);
            }
            goto out;
        }
        __atomic_store_n(&g_late60_fg_good, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_late60_strike_armed, 1, __ATOMIC_RELEASE);
        STAGE("late60: armed crash guard " LOG_DIR "/late60-%s.strike before activation", g_title_id);
    }
    if (first) {
        __atomic_store_n(&g_late60_active, 1, __ATOMIC_RELEASE);
        g_detected_60fps = 0;
        g_inert_reason[0] = 0;
        g_safe_done = 0;
        g_ladder_native60 = 0;
        g_last_disk_hash = 0;
        if (from_vout) g_vout_fg_inited = 0;
        gv_scan_only_stop(alloc_gv_dm);
    }
#ifdef VCFG_NETPOOL
    g_np_deferred = hold;
    if (g_np_deferred) {
        __atomic_store_n(&g_late60_np_hold, 1, __ATOMIC_RELEASE);
        goto out;
    }
#endif
    vout_fg_ctx_init(handle, from_vout);
#ifdef VCFG_NETPOOL
    if (g_np_deferred) {
        __atomic_store_n(&g_late60_np_hold, 1, __ATOMIC_RELEASE);
    } else {
        __atomic_store_n(&g_late60_np_hold, 0, __ATOMIC_RELEASE);
        if (g_inject_on != 8 || !mbufs_ready(handle)) {
            if (__atomic_exchange_n(&g_late60_strike_armed, 0, __ATOMIC_ACQ_REL) == 1)
                late60_strike_clear();
        }
        __atomic_store_n(&g_late60_active, 0, __ATOMIC_RELEASE);
    }
#else
    if (g_inject_on != 8 || !mbufs_ready(handle)) {
        if (__atomic_exchange_n(&g_late60_strike_armed, 0, __ATOMIC_ACQ_REL) == 1)
            late60_strike_clear();
    }
    __atomic_store_n(&g_late60_active, 0, __ATOMIC_RELEASE);
#endif
out:
    __atomic_sub_fetch(&g_late60_in_own, 1, __ATOMIC_ACQ_REL);
    __atomic_store_n(&g_io_gate, 0u, __ATOMIC_RELEASE);
}

// PROTRY: one generated frame shown on a Pro try (both callers: canvas / classic flip paths, next to late60's note).
// PRO_CV_GOOD_FRAMES of them = the try survived: pro_try-<CUSA>.strike is removed and the next start tries again.
static void pro_cv_note_good_fg_frame(void)
{
#ifdef PRODIAG_ENABLED
    if (!__atomic_load_n(&g_pro_cv_active, __ATOMIC_RELAXED) || __atomic_load_n(&g_pro_cv_cleared, __ATOMIC_RELAXED)) return;
    if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) return;
#ifdef CV_WINDOW
    if (g_canvas_mode && __atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE) != 0) return;
#endif
    uint32_t n = __atomic_add_fetch(&g_pro_cv_good, 1u, __ATOMIC_ACQ_REL);
    if (n >= PRO_CV_GOOD_FRAMES && __atomic_exchange_n(&g_pro_try_strike_armed, 0, __ATOMIC_ACQ_REL) == 1) {
        __atomic_store_n(&g_pro_cv_cleared, 1, __ATOMIC_RELEASE);
        pro_try_strike_clear();
        STAGE("PROTRY: survived %u generated frames (~%u s at 30 fps) -> removed " LOG_DIR "/pro_try-%s.strike",
              n, n / 30u, g_title_id);
        lg("PROTRY: survived %u generated frames (~%u s at 30 fps) -> removed " LOG_DIR "/pro_try-%s.strike\n",
           n, n / 30u, g_title_id);
    }
#endif
}

static void late60_note_good_fg_frame(void)
{
    if (!__atomic_load_n(&g_late60_strike_armed, __ATOMIC_RELAXED)) return;
    if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) return;
#ifdef CV_WINDOW
    if (g_canvas_mode && __atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE) != 0) return;
#endif
    uint32_t n = __atomic_add_fetch(&g_late60_fg_good, 1u, __ATOMIC_ACQ_REL);
    if (n >= LATE60_GOOD_FG_FRAMES &&
        __atomic_exchange_n(&g_late60_strike_armed, 0, __ATOMIC_ACQ_REL) == 1) {
        late60_strike_clear();
        STAGE("late60: %u good FG frames completed -> removed " LOG_DIR "/late60-%s.strike",
              n, g_title_id);
    }
}

static int32_t gnm_sf_raw_call(int has_wl, uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz,
                               void *ccb[], uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg)
{
    if (has_wl) {
        return HOOK_CONTINUE(sceGnmSubmitAndFlipCommandBuffersForWorkload,
                             int32_t (*)(uint32_t, uint32_t, void **, uint32_t *, void **, uint32_t *, uint32_t, uint32_t, uint32_t, int64_t),
                             workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    }
    return HOOK_CONTINUE(sceGnmSubmitAndFlipCommandBuffers,
                         int32_t (*)(uint32_t, void **, uint32_t *, void **, uint32_t *, uint32_t, uint32_t, uint32_t, int64_t),
                         count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
}

// FGSTATE: why can_fg8 && want_fg is false, from the same terms (read only: g_mbuf_state, not mbufs_ready, which
// the gate already ran)
static uint32_t fgs_gate_why_now(void)
{
    FgsGate g = {
        g_inert_reason[0] ? (strncmp(g_inert_reason, "INERT: SAFE", 11) == 0 ? 2 : 1) : 0,
        g_fg_off && !(!g_canvas_mode && g_ab_x_flag), g_cfg.framegen,
        g_detected_60fps && !(g_cfg.fps_lock == 30 && !g_auto_route), __atomic_load_n(&g_fg60_hold, __ATOMIC_ACQUIRE),
        g_inject_on == 8, g_work != NULL, g_sh8_ok, g_fmt_supported, fg_res_supported(g_bw, g_bh),
        g_prev_idx < game_idx_end(), g_mbuf_state == 1 };
    return fgs_gate_why(&g);
}
static uint32_t fgs_canvas_why_now(void)
{
    return fgs_canvas_why(__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE), __atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE) != 0,
                          cv_gov_tier == CV_GOV_OFF, cv_stop_why);
}

static int32_t gnm_submit_and_flip_raw(int has_wl, uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz,
                                       void *ccb[], uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg)
{
    uint64_t t0 = sceKernelGetProcessTimeCounter();
    g_raw_enter_t = t0;
    int32_t r = gnm_sf_raw_call(has_wl, workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    rs_raw_end(&g_rs_gnm, 1u, t0);
    return r;
}

static int32_t flip_inner_ex(int has_wl, uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg)
{
    RS_HOOK_SCOPE(1);
    uint64_t t_hook_in = sceKernelGetProcessTime();
    uint64_t dt_enter_us = g_last_submit_enter_t ? (t_hook_in - g_last_submit_enter_t) : 33366ull;
    if (index < 16u) __atomic_store_n(&g_sub_t[index], t_hook_in, __ATOMIC_RELEASE);
    uint64_t prev_flip_t = g_last;
    g_flips++;
    oom_adapt_flip(g_flips);   // OOMADAPT: FG-off expiry at 720 flips, test crash
    MP_CALL(mp_tick(g_flips));   // memprobe summaries (frames 120, 1800, 9000, then every 18000)
    THUMB_NOTE(index, "game");   // dev builds: frame thumbnail every 60 flips
    if (g_flips == 1) {
#ifdef VCFG_NETPOOL
        NP_CALL(np_start());   // netpool service thread, once (off unless /data/bb_probe/netpool lists the title)
#endif
        lg("first SubmitAndFlip%s: count=%u flipMode=%u title=%s\n", has_wl ? "ForWorkload" : "", count, flipMode, g_title_id);
        lg("CLASSIC_BUILD version=%s test=%d target=%d two_buffer=%d status_hook=%d\n", VCFG_TRACE_VERSION, VCFG_2BUF_TEST, tb_title(),
           g_vq_on, g_status_hooked);
    }
    uint64_t ft_own_us = 0;
    if (g_cc_off_rel) {   // framegen=0, debug log: kept apart from g_cpu_* (the pacers' own-time average)
        uint64_t us = sceKernelGetProcessTime() - g_cc_off_rel;
        g_cc_off_rel = 0;
        if (us < 1000000) { g_cc_off_n++; g_cc_off_sum_us += (uint32_t)us; if (us > g_cc_off_max_us) g_cc_off_max_us = (uint32_t)us; }
    }
    if (g_rel_t) {
        uint64_t us = sceKernelGetProcessTime() - g_rel_t;
        ft_own_us = us;
        g_rel_t = 0;
        if (us < 1000000) { g_cpu_n++; g_cpu_sum_us += (uint32_t)us; if (us > g_cpu_max_us) g_cpu_max_us = (uint32_t)us;
                            g_cpu_ema_us = g_cpu_ema_us ? (g_cpu_ema_us * 7u + (uint32_t)us) / 8u : (uint32_t)us; }
    }
    tick(g_flips, handle, index, flipMode);
    if (g_flips > INJECT_AFTER_FLIPS) og2_tick((int32_t)handle);   // one display group: a temporary group still to drop
    uint64_t raw_dt_us = (prev_flip_t && g_freq) ? ((g_last - prev_flip_t) * 1000000ull / g_freq) : 33366ull;
#if VCFG_BENCH
    if (g_bench_enabled) return bench_flip(count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg, t_hook_in);
#endif

#if INJECT
#ifdef VCFG_NETPOOL
    // netpool: the frame-120 set-up of a listed canvas title waits while the pool is on its way (at most NP_HOLD_US;
    // the game runs native meanwhile, as before frame 120). Not listed: NP_HOLD() is 0, the set-up runs at frame 120.
    if ((g_flips == INJECT_AFTER_FLIPS || g_np_deferred) && !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE)) {
        g_np_deferred = NP_HOLD() && !np_loader_gone();
        if (!g_np_deferred) vout_fg_ctx_init(handle, 0);
    }
#else
    if (g_flips == INJECT_AFTER_FLIPS && !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE)) {
        vout_fg_ctx_init(handle, 0);
    }
#endif
    if (__atomic_load_n(&g_late60_req, __ATOMIC_ACQUIRE) || __atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE))
        late60_flip_step(handle, 0);

    int hib_skip = 0;
    if (on_sub_hibernation_gate(g_flips)) {
        fgs_note(FGW_HIBERNATION);
        hib_skip = 1;
        if (!(g_canvas_mode && g_gpu_state == 1 && cv_osd_pipeline_ok() && cv_osd_want())) {
            g_prev2_idx = g_prev_idx;
            g_prev_idx = index;
            uint64_t t_sub_hib = sceKernelGetProcessTime();
            g_last_submit_enter_t = t_sub_hib;
            lat_fifo_push(index, flipArg, t_hook_in, t_sub_hib, 0ull);
            return gnm_submit_and_flip_raw(has_wl, workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
        }
    }

    if (g_inject_on && g_flips >= INJECT_AFTER_FLIPS && count >= 1 && count <= (GV_MAXE - 1u) && dcb && dcbSz && index < (uint32_t)g_nbuf) {
        int dcb_valid = 1;
        for (uint32_t i = 0; i < count; i++) {
            if (!dcb[i] || !dcbSz[i] || (dcbSz[i] & 3u) || dcbSz[i] > (16u << 20) || !dcb_mem_ok((uintptr_t)dcb[i], dcbSz[i])) {
                dcb_valid = 0;
                static int dcb_err_logged = 0;
                if (!dcb_err_logged) {
                    dcb_err_logged = 1;
                    lg("fallback: invalid DCB[%u] ptr=%p sz=%u -> passing original SubmitAndFlip unchanged\n", i, dcb[i], dcbSz[i]);
                }
                break;
            }
        }
        if (!hib_skip && dcb_valid && g_gpu_state == 0 && mbufs_ready(handle)) gpu_init();
        if (cusa04529_audio_title() && (g_flips == INJECT_AFTER_FLIPS || g_flips == 600u))
            a10249_log_budget(g_flips == INJECT_AFTER_FLIPS ? "f:120" : "f:600");
        if (dcb_valid && g_gpu_state == 1) {
            uint32_t last = count - 1;
            uint32_t nd = dcbSz[last] / 4;
            uint32_t tail_dw = 0;
            const uint32_t *tail = NULL;
            if (nd >= 64) {
                const uint32_t *t64 = (const uint32_t *)dcb[last] + (nd - 64);
                // CUSA00411: the same 64-dword flip packet but its second dword is 0x68750778 instead of 0x68750777
                if (t64[0] == 0xC03E1000u && (t64[1] >> 8) == 0x687507u) {
                    tail = t64;
                    tail_dw = 64u;
                }
            }
            if (!tail && nd >= 16) {
                const uint32_t *dw = (const uint32_t *)dcb[last];
                uint32_t scan_s = (nd > 128u) ? (nd - 128u) : 0u;
                for (uint32_t ti = scan_s; ti + 2u <= nd; ti++) {
                    uint32_t h = dw[ti];
                    uint32_t pk_len = ((h >> 16) & 0x3FFFu) + 2u;
                    if ((h & 0xC000FF00u) == 0xC0001000u && (dw[ti + 1u] >> 8) == 0x687507u &&
                        ti + pk_len == nd && pk_len >= 16u && pk_len <= 128u) {
                        tail = dw + ti;
                        tail_dw = pk_len;
                        break;
                    }
                }
            }
            if (tail) {
                static const uint32_t k_nop64_pkt[64] = { 0 };
                const uint32_t *tail64 = (tail_dw >= 64u) ? tail : k_nop64_pkt;
                uint32_t slot = g_flips & 3;
                int dcb8 = g_inject_on == 8 && g_gpu_sz == GPU_SZ;
                uint32_t *mine = (uint32_t *)(g_gpu + (dcb8 ? DCB8_OFF + slot * DCB8_SZ : SLOT0 + slot * SLOT_SZ));
                volatile uint32_t *scr = (volatile uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0xA00);
                if (g_pend_seq && g_flips - g_pend_seq >= 4) {
                    volatile uint32_t *ps = (volatile uint32_t *)(g_gpu + SLOT0 + g_pend_slot * SLOT_SZ + 0xA00);
                    volatile uint64_t *pl = (volatile uint64_t *)(g_gpu + SLOT0 + g_pend_slot * SLOT_SZ + 0x900);
                    lg("selftest seq=%u: label=%llu scratch[0]=%08x [1]=%08x [63]=%08x [255]=%08x\n", g_pend_seq,
                       (unsigned long long)*pl, ps[0], ps[1], ps[63], ps[255]);
                    g_pend_seq = 0;
                }
                if (g_inject_on >= 6) {
                    uint32_t ps = (g_flips + 1) & 3;
                    if (g_inject_on == 8) gv_slot_stats(ps);
                    volatile uint64_t *ts = (volatile uint64_t *)(g_gpu + SLOT0 + ps * SLOT_SZ + 0x910);
                    uint64_t cpu = sceKernelGetProcessTimeCounter();
                    if (ts[0] && ts[4] > ts[0] && g_ts_slot_seen != ts[0]) {
                        g_ts_slot_seen = ts[0];
                        if (!g_ts_first) { g_ts_first = ts[0]; g_ts_cpu_first = g_slot_cpu[ps]; }
                        g_ts_last = ts[0]; g_ts_cpu_last = g_slot_cpu[ps];
                        for (int i = 0; i < 4; i++) g_ts_pass[i] += (ts[i + 1] > ts[i]) ? ts[i + 1] - ts[i] : 0;
                        {
                            volatile uint64_t *t2 = (volatile uint64_t *)(g_gpu + SLOT0 + ps * SLOT_SZ + 0x980);
                            for (int i = 0; i < 5; i++) g_praw[i] = ts[i];
                            for (int i = 0; i < 7; i++) g_praw[5 + i] = t2[i];
                            if (t2[4]) {
                                uint64_t mk[9] = { ts[0], ts[1], t2[0], t2[1], t2[2], t2[3], ts[2], ts[3], t2[4] };
                                for (int i = 0; i < 8; i++) g_pp[i] += (mk[i + 1] > mk[i]) ? mk[i + 1] - mk[i] : 0;
                                g_pp[8] += (ts[4] > t2[4]) ? ts[4] - t2[4] : 0;
                                if (t2[7] && t2[5] >= t2[4] && t2[7] >= t2[5] && t2[6] >= t2[7]) {
                                    g_pp_split[0] += t2[5] - t2[4];
                                    g_pp_split[1] += t2[7] - t2[5];
                                    g_pp_split[2] += t2[6] - t2[7];
                                    g_pp_split_n++;
                                    if (g_cfg.below30 && g_ts_ticks_per_ms)
                                        b30x_add(&g_b30x, b30x_ticks_us(ts[3] > ts[2] ? ts[3] - ts[2] : 0u, g_ts_ticks_per_ms),
                                                 b30x_ticks_us(t2[7] - t2[5], g_ts_ticks_per_ms), g_slot_three[ps]);
                                    else if (g_cfg.preset == 1 && g_ts_ticks_per_ms)
                                        b30x_add(&g_b30x, b30x_ticks_us(ts[3] > ts[2] ? ts[3] - ts[2] : 0u, g_ts_ticks_per_ms),
                                                 b30x_ticks_us(t2[7] - t2[5], g_ts_ticks_per_ms), g_slot_three[ps]);
                                    if (g_cfg.below30 || g_cfg.preset == 1) {   // B30COST: fence before the 1st generated frame, by the pair before
                                        uint32_t f1 = b30x_ticks_us(ts[3] > ts[2] ? ts[3] - ts[2] : 0u, g_ts_ticks_per_ms);
                                        b30c_win_f1_us += f1; b30c_win_n++;
                                        if (g_slot_three[(ps + 3u) & 3u]) { b30c_win_f1_after3_us += f1; b30c_win_n_after3++; }
                                    }
                                    if (t2[8] >= t2[5] && t2[7] >= t2[8]) {
                                        g_pp_split[3] += t2[8] - t2[5];
                                        g_pp_split[4] += t2[7] - t2[8];
                                        if (t2[9] >= t2[8] && t2[10] >= t2[9] && t2[7] >= t2[10]) {
                                            g_pp_g2[0] += t2[9] - t2[8];
                                            g_pp_g2[1] += t2[10] - t2[9];
                                            g_pp_g2[2] += t2[7] - t2[10];
                                            g_pp_g2_n++;
                                        }
                                    }
                                }
                            }
                        }
                        g_ts_n++;
                        if (g_inject_on == 8) {
                            volatile uint32_t *stv = (volatile uint32_t *)(g_gpu + SLOT0 + ps * SLOT_SZ + STATS_OFF);
                            uint32_t cn = stv[0], fgn = stv[3];
                            if (cn != 0xFFFFFFFFu) {
                                g_st_n++; g_st_cut_sum += cn; g_st_fg_sum += fgn;
                                if (cn > g_st_cut_max) g_st_cut_max = cn;
                                uint32_t cb_thr = cut_blocks8() ? cut_blocks8() * 8u : CUT_BLOCKS;
                                if (cn > cb_thr) g_st_cuts++;
                                if (fgn) g_st_fgf++;
                                if (stv[4] == 1u) g_st_fades++;
                                g_st_gmx = (int32_t)stv[1]; g_st_gmy = (int32_t)stv[2];
                            }
                        }
                        {
                            volatile uint64_t *tq = (volatile uint64_t *)(g_gpu + SLOT0 + ((ps + 3) & 3) * SLOT_SZ + 0x910);
                            if (tq[4] && ts[0] > tq[4] && ts[0] - tq[4] < (ts[4] - ts[0]) * 1000) {
                                uint64_t sp = ts[0] - tq[4];
                                g_ts_span += sp; g_ts_span_n++;
                                if (sp > g_ts_span_max) g_ts_span_max = sp;
                            }
                        }
                        if (g_ts_n >= 90 && g_ts_cpu_last > g_ts_cpu_first) {
                            double secs = (double)(g_ts_cpu_last - g_ts_cpu_first) / (double)g_freq;
                            double unit = (double)(g_ts_last - g_ts_first) / secs;
                            gv_set_gpu_rate(unit);
                            if (unit > 1e6 && unit < 1e10) g_ts_ticks_per_ms = (uint32_t)(unit / 1000.0 + 0.5);
                            double ms[4], tot = 0;
                            for (int i = 0; i < 4; i++) { ms[i] = (double)g_ts_pass[i] / (double)g_ts_n / unit * 1000.0; tot += ms[i]; }
                            double span = g_ts_span_n ? (double)g_ts_span / g_ts_span_n / unit * 1000.0 : 0.0;
                            double spanmax = (double)g_ts_span_max / unit * 1000.0;
                            g_ts_span = g_ts_span_max = 0; g_ts_span_n = 0;
                            if (g_inject_on == 8) {
                                double gpu_act = ms[0] + ms[1] + ms[3];
                                g_last_gpu_ms_x100 = (uint32_t)(gpu_act * 100.0 + 0.5);
                                lgd("GPU time of our passes: pyramid %.2f + motion %.2f + warp/post %.2f = %.2f ms (+ fence wait %.2f) | "
                                   "game span avg %.1f max %.1f ms\n", ms[0], ms[1], ms[3], gpu_act, ms[2], span, spanmax);
                                lgd("PASSES ms: pyr8 %.2f me3 %.2f me2 %.2f gm8+fgs8 %.2f me1 %.2f mf8 %.2f fence %.2f phase8 %.2f warp8+rcas+osd %.2f\n",
                                   (double)g_pp[0] / g_ts_n / unit * 1000.0, (double)g_pp[1] / g_ts_n / unit * 1000.0, (double)g_pp[2] / g_ts_n / unit * 1000.0,
                                   (double)g_pp[3] / g_ts_n / unit * 1000.0, (double)g_pp[4] / g_ts_n / unit * 1000.0, (double)g_pp[5] / g_ts_n / unit * 1000.0,
                                   (double)g_pp[6] / g_ts_n / unit * 1000.0, (double)g_pp[7] / g_ts_n / unit * 1000.0, (double)g_pp[8] / g_ts_n / unit * 1000.0);
                                lgd("PASS RAW last frame: ts %llu %llu %llu %llu %llu | t2 %llu %llu %llu %llu %llu %llu %llu\n", (unsigned long long)g_praw[0], (unsigned long long)g_praw[1], (unsigned long long)g_praw[2], (unsigned long long)g_praw[3], (unsigned long long)g_praw[4], (unsigned long long)g_praw[5], (unsigned long long)g_praw[6], (unsigned long long)g_praw[7], (unsigned long long)g_praw[8], (unsigned long long)g_praw[9], (unsigned long long)g_praw[10], (unsigned long long)g_praw[11]);
                                if (g_pp_split_n) {   // separate line: parsers of "PASSES ms:" / "PASS RAW" stay valid
                                    // the fields after "(frames N)" split rcas8+osd: rcas8 of the 1st mid alone, then the rest; with two
                                    // generated frames per pair (below30, FG Fast) the rest holds the 2nd mid, split again per G2 frame
                                    double g2n = g_pp_g2_n ? (double)g_pp_g2_n : 1.0;
                                    lgd("PASSES split ms: warp8 %.2f rcas8+osd %.2f pcopy8 %.2f (frames %u) | rcas8 %.2f rest %.2f | "
                                       "G2 frames %u: osd+wait %.2f phase8+warp8 %.2f rcas8+osd %.2f\n",
                                       (double)g_pp_split[0] / g_pp_split_n / unit * 1000.0, (double)g_pp_split[1] / g_pp_split_n / unit * 1000.0,
                                       (double)g_pp_split[2] / g_pp_split_n / unit * 1000.0, g_pp_split_n,
                                       (double)g_pp_split[3] / g_pp_split_n / unit * 1000.0, (double)g_pp_split[4] / g_pp_split_n / unit * 1000.0,
                                       g_pp_g2_n, (double)g_pp_g2[0] / g2n / unit * 1000.0, (double)g_pp_g2[1] / g2n / unit * 1000.0,
                                       (double)g_pp_g2[2] / g2n / unit * 1000.0);
                                }
                                for (int i = 0; i < 10; i++) g_pp[i] = 0;
                                for (int i = 0; i < 5; i++) g_pp_split[i] = 0;
                                for (int i = 0; i < 3; i++) g_pp_g2[i] = 0;
                                g_pp_split_n = 0; g_pp_g2_n = 0;
                                if (g_st_n)
                                    lgd("FRAMES %u: unmatched blocks avg %.0f max %u, scene-cut frames %u, fade frames %u | foreground: "
                                       "in %u frames, avg %.1f L2 blocks | camera %d,%d L2 px | log lines dropped %u\n", g_st_n,
                                       (double)g_st_cut_sum / g_st_n, g_st_cut_max, g_st_cuts, g_st_fades, g_st_fgf,
                                       (double)g_st_fg_sum / g_st_n, g_st_gmx, g_st_gmy, g_lgq_drop);
                                g_st_n = g_st_cut_max = g_st_cuts = g_st_fgf = g_st_fades = 0; g_st_cut_sum = g_st_fg_sum = 0;
                            }
                            else
                                lgd("GPU time of our passes: total %.2f ms = luma %.2f + search %.2f + refine %.2f + warp %.2f\n", tot, ms[0], ms[1], ms[2], ms[3]);
                            g_ts_n = 0; g_ts_first = 0; for (int i = 0; i < 4; i++) g_ts_pass[i] = 0;
                        }
                        ts[0] = 0;   // consumed: a slot no DCB rewrites (nothing injected) is not read again as new
                    }
                    g_slot_cpu[slot] = cpu;
                }

                uint32_t n = 0;
                uint32_t flip_idx = index, show_idx = index;   // show_idx: buffer flipped for the real frame
                uint32_t mid2_flip_idx = 0;
                int second_flip = 0;
                int third_flip = 0;
                int tb_fast = 0;
                uint32_t hold_mid_us = 0;

                int cv_built = 0;
                if (g_is_neo > 0 && __atomic_load_n(&g_pro_try_active, __ATOMIC_ACQUIRE)) prodiag_wd_poll(g_flips);
                int can_fg8 = (!hib_skip && g_inject_on == 8 && g_work && g_sh8_ok && g_fmt_supported &&
                               fg_res_supported(g_bw, g_bh) && g_prev_idx < game_idx_end() && mbufs_ready(handle));
                int want_fg = (!g_fg_off || (!g_canvas_mode && g_ab_x_flag)) && (!g_detected_60fps || (g_cfg.fps_lock == 30 && !g_auto_route)) &&
                              !__atomic_load_n(&g_fg60_hold, __ATOMIC_ACQUIRE);   // fg60: watching the game's own rate

                g_st_fg_frames++; if (!g_canvas_mode && can_fg8 && want_fg) { g_st_fg_hits++; __atomic_store_n(&g_st_fg_path, 1, __ATOMIC_RELAXED); }   // status copy
                fgs_note(can_fg8 && want_fg ? FGW_NONE : hib_skip ? FGW_HIBERNATION : fgs_gate_why_now());
                if (!(can_fg8 && want_fg)) {
                    pyr_cache_invalidate();
                }

                if (g_canvas_mode) {
                    if (can_fg8 && want_fg) {
                        on_flip_2buf_track(index);
                        uint32_t mid = (uint32_t)g_mbase;
                        uint32_t tidx = tile_idx_now();
                        n = canvas_build(&mine, g_buf[index], g_buf[mid], g_pitch, tidx,
                                         slot, g_flips, (uint32_t)raw_dt_us, 1u, (int32_t)handle, mid, tail64);
                        cvmap_note(1u, index, mid, tidx, slot, n);
                        if (n) {
                            cv_built = 1;
                            g_st_fg_hits++; __atomic_store_n(&g_st_fg_path, 1, __ATOMIC_RELAXED);
                            n = cv_osd_splice_canvas_dcb(mine, n, g_buf[index], g_buf[mid], g_pitch, tidx, slot, g_flips);
                            flip_idx = mid;
                            second_flip = 1;
                            g_slot_three[slot] = 0;
                            __atomic_store_n(&g_pair_slots, 2u, __ATOMIC_RELEASE);
                        } else fgs_note(fgs_canvas_why_now());
                    }
                    if (!cv_built && cv_osd_pipeline_ok()) {
                        uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                        n = build_dcb_canvas_osd(&mine, g_buf[index], g_bw, g_bh, g_pitch, tile_idx_now(), px * 4u, slot, g_flips, tail64);
                    }
                } else if (can_fg8 && want_fg) {
                    g_inert_reason[0] = 0;
                    uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                    uint32_t tidx = tile_idx_now();
                    int pcopy = g_pcopy_avail && g_cfg.present_copy != 2;   // auto and on: available when 4..6 buffers allocated
                    g_pcopy_on = pcopy;
                    uint32_t mi1 = (pcopy && g_pcopy_k >= 2) ? (uint32_t)g_mbase + (g_flips % (uint32_t)g_pcopy_k) : (uint32_t)g_mbase + (g_flips % (uint32_t)g_nmid);
                    uint32_t mi2 = (uint32_t)g_mbase + ((g_flips + 1u) % (uint32_t)g_nmid);
                    b30cost_init();
                    // below30 and FG Fast (the two that emit 3-slot pairs): the 1st generated frame goes into the buffer
                    // flipped longest ago, the 2nd into the next one (pace_policy.h mid_lru); with 2-slot pairs only this is
                    // the round robin above. Fast with the round robin waited ~5-11 ms per 3-slot pair in WaitFlipDone with
                    // our DCB on the game's ring ("fence wait" 0.5-1.7 ms per pair, CUSA18723 29/10). Fast takes this order
                    // with or without fastpace_<TITLE>, which only changes the 3rd-slot cut and the phases (fast_slots).
                    // Quality / Sharp without below30: as v2.35.
                    int mid_lru_on = (g_cfg.below30 || g_cfg.preset == 1) && !(pcopy && g_pcopy_k >= 2) && g_nmid >= 2 && (uint32_t)g_nmid <= MID_LRU_MAX;
                    if (mid_lru_on) {
                        if (g_mid_lru.n != (uint32_t)g_nmid) mid_lru_reset(&g_mid_lru, (uint32_t)g_nmid);
                        mi1 = (uint32_t)g_mbase + mid_lru_pick(&g_mid_lru, 0u);
                        mi2 = (uint32_t)g_mbase + mid_lru_pick(&g_mid_lru, 1u);
                    }
                    tb_fast = VCFG_2BUF_TEST == 3 && tb_title() && pcopy && !g_fg_off;
                    static uint32_t tb_mid_cursor;
                    if (tb_fast) {
                        mi1 = tb_mid_index((uint32_t)g_mbase, (uint32_t)g_pcopy_k, tb_mid_cursor, 0);
                        mi2 = tb_mid_index((uint32_t)g_mbase, (uint32_t)g_pcopy_k, tb_mid_cursor, 1);
                    }
                    uint32_t t1_q16 = 32768u, t2_q16 = 43690u;
                    int two_mids = 0;
                    int force_repeat = (raw_dt_us > 66667ull) ? 1 : 0; // >66.7 ms (<15 fps hitch) -> repeat frame
                    __atomic_store_n(&g_pair_slots, 2u, __ATOMIC_RELEASE);

                    if ((g_cfg.preset == 1 || tb_fast) && !g_fg_off) {
                        // 1.1 FG Fast (aggressive 60 Hz output target for 20..40 fps):
                        uint32_t f_pend = cc_pending_flips(), f_ahead = 0;
                        if (tb_fast || g_fast_pace) {
                            if (force_repeat) {
                                g_fast_acc_q16 = 0;
                                t1_q16 = 0;
                            } else {
                                // Slots and phases (pace_policy.h fast_slots / fast_phases_q16). fast_pace 0: the v2.35 rule,
                                // queue guard on >= 3 pending flips. fast_pace 1: queue cut in refreshes of flips ahead.
                                if (g_fast_pace) {
                                    uint32_t vbu = 16683u;
                                    uint32_t to_vb = vblank_to_next_edge_us((int32_t)handle, sceKernelGetProcessTime(), &vbu);
                                    f_ahead = b30_queue_ahead_q8(f_pend, to_vb, refresh_period_q8());
                                }
                                int32_t acc_prev = 0;
                                int m_out = (int)fast_slots(&g_fast_acc_q16, g_ema_frame_us, g_fast_pace, f_pend, f_ahead, &acc_prev);
                                uint32_t f_t1 = t1_q16, f_t2 = t2_q16;
                                fast_phases_q16((uint32_t)m_out, acc_prev, g_fast_pace, &f_t1, &f_t2);
                                if (m_out == 3) {
                                    t1_q16 = f_t1;
                                    t2_q16 = f_t2;
                                    if ((tb_fast ? g_pcopy_k : g_nmid) >= 2 && mi1 != mi2) {
                                        two_mids = 1;
                                        mid2_flip_idx = mi2;
                                        third_flip = 1;
                                        __atomic_store_n(&g_pair_slots, 3u, __ATOMIC_RELEASE);
                                    } else {
                                        t1_q16 = 32768u;
                                    }
                                } else {
                                    t1_q16 = f_t1;
                                }
                            }
                        } else {
                            g_q2x_hold_acc = 0;
                            uint32_t pq8 = refresh_period_q8();
                            int fast_b30_ok = b30_available(1, g_nmid, g_mem_tight && g_s14_state != 2, 0, g_fg_off, pace_timer_on(), g_cfg.fps_lock);
                            int b30_on = b30_regime_step(&g_b30, (fast_b30_ok && !force_repeat) ? b30_feed(ft_own_us) : 0u, pq8);
                            b30_win_frames++;
                            if (b30_on) b30_win_on++;
                            if (force_repeat) {
                                t1_q16 = 0u;
                            } else {
                                if (b30_on) {
                                    uint32_t vbu = 16683u;
                                    uint32_t to_vb = vblank_to_next_edge_us((int32_t)handle, sceKernelGetProcessTime(), &vbu);
                                    int cut = 0;
                                    uint32_t m_out = b30_slots(&g_b30, b30_feed(g_cpu_ema_us), pq8,
                                                               b30_queue_ahead_q8(f_pend, to_vb, pq8), &cut);
                                    if (cut) b30_win_cut++;
                                    if (m_out == 3u && g_nmid >= 2 && mi1 != mi2) {
                                        two_mids = 1;
                                        mid2_flip_idx = mi2;
                                        third_flip = 1;
                                        __atomic_store_n(&g_pair_slots, 3u, __ATOMIC_RELEASE);
                                    }
                                    b30_win_on_vb += third_flip ? 3u : 2u;
                                }
                                t1_q16 = pll_predict_t_interp_q16((int32_t)handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                                t2_q16 = __atomic_load_n(&g_pll_t2_q16, __ATOMIC_ACQUIRE);
                            }
                        }
                    } else if (!g_fg_off) {
                        // 1.1 FG Quality (strict 2x): 1 mid frame per real frame, VBlank-PLL display-slot phase.
                        // Below-30 regime (pace_policy.h b30_*): a pair predicted to take 3 refreshes shows 2 generated
                        // frames (t ~ 1/3, 2/3) in the 2nd buffer the mode-8 allocation already gave, then the real.
                        g_q2x_hold_acc = 0;
                        uint32_t pq8 = refresh_period_q8();
                        int b30_ok = b30_available(g_cfg.below30, g_nmid, g_mem_tight && g_s14_state != 2, g_cfg.preset, g_fg_off, pace_timer_on(), g_cfg.fps_lock);
                        int b30_on = b30_regime_step(&g_b30, (b30_ok && !force_repeat) ? b30_feed(ft_own_us) : 0u, pq8);
                        b30_win_frames++;
                        if (b30_on) b30_win_on++;
                        if (force_repeat) {
                            t1_q16 = 0u;
                        } else {
                            if (b30_on) {
                                uint32_t vbu = 16683u;
                                uint32_t to_vb = vblank_to_next_edge_us((int32_t)handle, sceKernelGetProcessTime(), &vbu);
                                int cut = 0;
                                uint32_t m_out = b30_slots(&g_b30, b30_feed(g_cpu_ema_us), pq8,
                                                           b30_queue_ahead_q8(cc_pending_flips(), to_vb, pq8), &cut);
                                if (cut) b30_win_cut++;
                                if (m_out == 3u && g_nmid >= 2 && mi1 != mi2) {
                                    two_mids = 1;
                                    mid2_flip_idx = mi2;
                                    third_flip = 1;
                                    __atomic_store_n(&g_pair_slots, 3u, __ATOMIC_RELEASE);
                                }
                                b30_win_on_vb += third_flip ? 3u : 2u;
                            }
                            t1_q16 = pll_predict_t_interp_q16((int32_t)handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                            t2_q16 = __atomic_load_n(&g_pll_t2_q16, __ATOMIC_ACQUIRE);
                        }
                    }

                    // 3-slot pair of the below-30 regime (FG Quality): the present-copy block below drops the 2nd generated
                    // frame whenever a copy is possible; it comes back when the copy did not run (pcopy cleared: one copy
                    // buffer or none, e.g. a 3-buffer game with g_pcopy_k = 1), because then no buffer takes the real's place.
                    int b30_two = two_mids && !tb_fast;
                    uint32_t b30_mid2 = mid2_flip_idx;
                    on_flip_2buf_track(index);
                    int two_buf_now = (g_cfg.two_buffer || g_runtime_2buf || g_ngame == 2 || g_cfg.present_copy == 1);
                    if (!pcopy && two_buf_now && g_pbuf && g_cfg.present_copy != 2) pcopy = 1;
                    uint32_t ci = 0;
                    if (pcopy) {
                        static uint32_t pc_flip;
                        pc_flip = (pc_flip + 1u) % (uint32_t)g_pcopy_k;
                        ci = (uint32_t)g_mbase + (uint32_t)g_pcopy_k + pc_flip;
                        if (!tb_fast) { two_mids = 0; third_flip = 0; }   // FAST 3-step needs a second mid buffer: only the test-3 pulldown keeps it
                        if (g_pcopy_k >= 2 && ci < (uint32_t)g_nbuf && ci < 16u && g_buf[ci]) {
                            show_idx = ci;
                            if (index < 16u) __atomic_store_n(&g_sub_t[ci], __atomic_load_n(&g_sub_t[index], __ATOMIC_ACQUIRE), __ATOMIC_RELEASE);
                        } else {
                            pcopy = 0;
                        }
                    }
                    if (tb_fast) {
                        tb_mid_cursor = (tb_mid_cursor + (two_mids ? 2u : 1u)) % (uint32_t)g_pcopy_k;
                        if ((g_flips % 60u) == 0)
                            lg("PULLDOWN dt_us=%u mids=%d mi1=%u mi2=%u copy=%u pending=%u\n", g_ema_frame_us,
                               two_mids ? 2 : 1, mi1, mi2, ci, __atomic_load_n(&g_cur_pending_flips, __ATOMIC_ACQUIRE));
                    }
                    if (b30_two && !two_mids) {
                        if (!pcopy) { two_mids = 1; third_flip = 1; mid2_flip_idx = b30_mid2; }
                        else { t2_q16 = 43690u; __atomic_store_n(&g_pair_slots, 2u, __ATOMIC_RELEASE); }   // the copy runs
                    }
                    if (third_flip && !tb_fast) b30_win_three++;
                    if (mid_lru_on)   // a 2nd generated frame outside the ring (late DirectMemory buffer) leaves the order alone
                        mid_lru_flipped(&g_mid_lru, mi1 - (uint32_t)g_mbase, third_flip && mid2_flip_idx == mi2 && mi2 >= (uint32_t)g_mbase &&
                                        mi2 < (uint32_t)g_mbase + (uint32_t)g_nmid, mi2 - (uint32_t)g_mbase);
                    g_slot_three[slot] = (uint8_t)(third_flip ? 1 : 0);
                    n = build_dcb_flow8(mine, g_buf[g_prev_idx], g_buf[index], g_buf[mi1], g_buf[mi2], g_pitch,
                                        tidx, px * 4, slot, g_flips, tail64, (int32_t)handle, mi1, mi2,
                                        t1_q16, t2_q16, two_mids, force_repeat, pcopy ? g_buf[ci] : 0ull, ci);
                    if (g_is_neo > 0 && __atomic_load_n(&g_pro_try_active, __ATOMIC_ACQUIRE) && n > 0)
                        prodiag_wd_note_submit(g_buf[mi1], slot, g_flips, (size_t)px * 4u);
                    flip_idx = mi1;
                    second_flip = 1;
                } else if (!g_canvas_mode && g_inject_on == 8 && g_sh8_ok && g_fmt_supported && g_bw >= 640 && g_bh >= 360 && g_bw <= 3840 && g_bh <= 2160) {
                    // 1.4: Native / Post-only path (FG off in menu, or 60fps game): draw OSD menu/overlay + RCAS/Enhance on cur.
                    uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                    uint32_t tidx = tile_idx_now();
                    n = build_dcb_post8(mine, g_buf[index], g_bw, g_bh, g_pitch, tidx, px * 4, slot, g_flips, tail64);
                } else if ((g_inject_on == 4 || g_inject_on == 6 || g_inject_on == 7) && g_prev_idx < game_idx_end() && mbufs_ready(handle)) {
                    uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                    uint32_t mi = (uint32_t)g_mbase + (g_flips % (uint32_t)g_nmid);
                    if (g_inject_on >= 6 && g_work && g_bw >= 1280 && (g_bw % 640) == 0 && g_bh == g_bw * 9 / 16 && g_bw / 640 <= 4)
                        n = build_dcb_flow(mine, g_buf[g_prev_idx], g_buf[index], g_buf[mi], g_bw, g_bh, g_pitch,
                                           tile_idx_now(), px * 4, slot, g_flips, tail64,
                                           (int32_t)handle, mi, g_inject_on >= 7);
                    else
                        n = build_dcb_ghost(mine, g_buf[g_prev_idx], g_buf[index], g_buf[mi], (px + 63) / 64, px * 4, slot, g_flips, tail64);
                    flip_idx = mi;
                    second_flip = 1;
                } else if (g_inject_on == 2 || g_inject_on == 3) {
                    uint32_t px = g_pitch * ((g_bh + 63u) & ~63u);
                    uint64_t prev = (g_inject_on == 3) ? g_buf[index] : g_buf[g_prev_idx < (uint32_t)g_nbuf ? g_prev_idx : index];
                    n = build_dcb_ghost(mine, prev, g_buf[index], g_buf[index], (px + 63) / 64, px * 4, slot, g_flips, tail64);
                } else if (g_inject_on == 5) {
                    uint32_t px = g_pitch * ((g_bh + 63u) & ~63u);
                    uint32_t tidx = tile_idx_now();
                    n = build_dcb_rect(mine, g_buf[index], g_bw, g_bh, g_pitch, tidx, 32, 16, px * 4, slot, g_flips, tail64);
                } else if (g_inject_on == 1) {
                    if ((g_flips & 7) == 1 && !g_pend_seq) {
                        for (int i = 0; i < 64; i++) scr[i] = 0xDEADBEEFu;
                        n = build_dcb(mine, (uint64_t)(uintptr_t)scr, 1, 256, slot, g_flips, tail64);
                        g_pend_seq = g_flips; g_pend_slot = slot;
                    } else {
                        n = build_dcb(mine, g_buf[index], 1024, 0x40000, slot, g_flips, tail64);
                    }
                }

                if (n >= 64u && tail_dw != 64u) {
                    uint32_t base_n = n - 64u;
                    for (uint32_t ti = 0; ti < tail_dw; ti++) mine[base_n + ti] = tail[ti];
                    n = base_n + tail_dw;
                }

                int pace_p2 = (int)g_prev2_idx, pace_p1 = (int)g_prev_idx;
                g_prev2_idx = g_prev_idx;
                g_prev_idx = index;

                if (n == 0) {
                    // Nothing injected (e.g. Native mode with OSD/RCAS off, or first frame before g_prev_idx is valid)
                    uint64_t t_sub0 = sceKernelGetProcessTime();
                    g_last_submit_enter_t = t_sub0;
                    lat_fifo_push(index, flipArg, t_hook_in, t_sub0, 0ull);
                    int32_t rc0 = gnm_submit_and_flip_raw(has_wl, workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
                    if (!hib_skip) {
                        if (g_cfg.fps_lock == 20) pace_hz(20);
                        else if (g_cfg.fps_lock == 30 && !g_detected_60fps && want_fg) pace_hz(30);
                    }
                    g_rel_t = sceKernelGetProcessTime();
                    return rc0;
                }

                void *d2[GV_MAXE]; uint32_t s2[GV_MAXE]; void *c2[GV_MAXE]; uint32_t cs2[GV_MAXE];
                if (n * 4u > (cv_built ? CV_SLOT_BYTES - CV_DCB : (dcb8 ? DCB8_SZ : 0x800u))) {
                    static int warned = 0;
                    if (!warned) { warned = 1; lg("ERROR: our DCB is %u dwords, memory layout overlap\n", n); }
                }
                for (uint32_t i = 0; i < count; i++) { d2[i] = dcb[i]; s2[i] = dcbSz[i]; c2[i] = ccb ? ccb[i] : 0; cs2[i] = ccbSz ? ccbSz[i] : 0; }
                uint32_t ncount = count + 1;
                if (s2[last] == tail_dw * 4u) {
                    d2[last] = mine; s2[last] = n * 4;
                    {
                        static int ccb_logged = 0;
                        if (!ccb_logged && ccb && ccbSz && ccb[last] && ccbSz[last]) {
                            ccb_logged = 1;
                            lg("WARNING: the replaced flip entry had a CCB of %u bytes (dropped, as always): report this log\n", ccbSz[last]);
                        }
                    }
                    c2[last] = 0; cs2[last] = 0; ncount = count;
                } else {
                    s2[last] -= tail_dw * 4u;
                    d2[count] = mine; s2[count] = n * 4; c2[count] = 0; cs2[count] = 0;
                }
                if (g_flips >= INJECT_AFTER_FLIPS && g_flips < INJECT_AFTER_FLIPS + 3) {
                    lg("submit args #%u: count=%u ccb=%p ccbSz=%p handle=%u index=%u flipMode=%u flipArg=%lld\n", g_flips, count,
                       (void *)ccb, (void *)ccbSz, handle, index, flipMode, (long long)flipArg);
                    for (uint32_t i = 0; i < count; i++)
                        lg("  [%u] dcb=%p sz=%u  ccb=%p sz=%u\n", i, dcb[i], dcbSz[i], ccb ? ccb[i] : NULL, ccbSz ? ccbSz[i] : 0u);
                }
                if (g_flips == INJECT_AFTER_FLIPS && dcb[last] && dcb_mem_ok((uintptr_t)dcb[last], (size_t)nd * 4u)) {
                    const uint32_t *dw = (const uint32_t *)dcb[last];
                    uint32_t nn = nd > 160u ? 160u : nd;
                    lg("flip DCB dump #%u: count=%u last=%u nd=%u (first %u dwords)\n", g_flips, count, last, nd, nn);
                    for (uint32_t i = 0; i < nn; i += 8) {
                        lg("  %03u: %08x %08x %08x %08x %08x %08x %08x %08x\n", i, dw[i], i+1<nn?dw[i+1]:0, i+2<nn?dw[i+2]:0, i+3<nn?dw[i+3]:0,
                           i+4<nn?dw[i+4]:0, i+5<nn?dw[i+5]:0, i+6<nn?dw[i+6]:0, i+7<nn?dw[i+7]:0);
                    }
                }
                if (g_flips == INJECT_AFTER_FLIPS || (g_flips % 600) == 0)
                    lg("inject #%u: count %u->%u, our DCB %u dw, out buf[%u]=%llx\n", g_flips, count, ncount, n, index, (unsigned long long)g_buf[index]);
                uint32_t *fb2 = (uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + SLOT_FB2_OFF);
                uint32_t *fb  = (uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0xE00);
                if (third_flip)  { for (uint32_t i = 0; i < tail_dw; i++) fb2[i] = tail[i]; }
                if (second_flip) { for (uint32_t i = 0; i < tail_dw; i++) fb[i]  = tail[i]; }
                static int last_show = -1;                  // with present copy the shown real buffers are the copies
                int pace_pre = (g_cfg.pace_order == 1) ? 1 : (g_cfg.pace_order == 2) ? 0 : pacefix_pre_auto();
                g_last_pace_pre = pace_pre;
                if (hold_mid_us > 0) {
                    if (pace_pre) {
                        if (g_inject_on >= 7 && second_flip) hold_mid_us = 0;
                        else hold_mid_us = pll_adaptive_hold_us((int32_t)handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                    } else {
                        uint32_t vb_us = 16683u;
                        uint32_t to_vb = vblank_to_next_edge_us((int32_t)handle, sceKernelGetProcessTime(), &vb_us);
                        if (to_vb + 1500u < hold_mid_us) { hold_mid_us = to_vb + 1500u; g_pll_shortened++; }
                    }
                }
                if (third_flip) hold_mid_us = 0;   // 3-slot pair: mid1, mid2, real flipped back to back; a late real repeats the real
                // Shallow flip queue (pace_policy.h): FG pairs on the timer pacer, the game's own time well below 2 refreshes
                // for ~4 s -> the frame enters the queue only when at most one flip is still pending (raw status, not the
                // virtual one the game sees). Before the pre-submit pacer, or before the submit with post-submit pacing.
                static ShallowQueue s_shq;
                static uint32_t s_shq_frames, s_shq_on_frames, s_shq_timeouts;
                static uint64_t s_shq_wait_sum, s_shq_wait_max;
                int want_shq = g_cfg.shallow_queue || g_cfg.preset == 1;
                int shq_ok = g_inject_on == 8 && second_flip && !third_flip && !g_fast_pace && !tb_fast && g_cfg.fps_lock != 20 && pace_timer_on();
                if (!want_shq || g_b30.on) shq_ok = 0;   // player setting or Fast mode; never in the below-30 regime (resets the dwell)
                int shq_on = shq_step(&s_shq, shq_ok ? g_cpu_ema_us : 0u);
                __atomic_store_n(&g_st_shq_on, shq_on, __ATOMIC_RELAXED);              // status copies (opt_status.h)
                __atomic_store_n(&g_st_pace_timer, pace_timer_on(), __ATOMIC_RELAXED);
                if (can_fg8 && want_fg) { g_st_gv_frames++; if (gv_warp_active()) g_st_gv_hits++; }
                uint64_t t_shq0 = sceKernelGetProcessTime();
                if (shq_on && g_cfg.pace_order != 3) pace_pre = 0;
                if (shq_on) {
                    for (;;) {
                        VoFlipStatus qs;
                        memset(&qs, 0, sizeof(qs));
                        if (read_flip_status((int32_t)handle, &qs) != 0 || qs.flipPendingNum <= SHQ_MAX_PENDING) break;
                        if (sceKernelGetProcessTime() - t_shq0 > 40000ull) { s_shq_timeouts++; break; }
                        g_cc_shq_polls++;
                        sceKernelUsleep(200);
                    }
                }
                uint64_t shq_wait = sceKernelGetProcessTime() - t_shq0;
                if (shq_ok) {
                    s_shq_frames++;
                    if (shq_on) { s_shq_on_frames++; s_shq_wait_sum += shq_wait; if (shq_wait > s_shq_wait_max) s_shq_wait_max = shq_wait; }
                }
                uint64_t t_p0 = sceKernelGetProcessTime(), t_p1 = t_p0;
                if (shq_wait > 0 && g_last_submit_enter_t && t_p0 > g_last_submit_enter_t)
                    dt_enter_us = t_p0 - g_last_submit_enter_t;
                if (pace_pre) {
                    if (g_cfg.fps_lock == 20) pace_hz(20);
                    else if (g_cfg.fps_lock == 60 && !second_flip) pace_hz(60);
                    else if (g_inject_on == 8 && second_flip && pace_timer_on()) pace_pair_ex((int32_t)handle, dt_enter_us, 1, b30_pace_nvb(g_pair_slots));
                    else if (g_inject_on >= 7 && second_flip) {
                        int shown = (int)show_idx, pp1 = show_idx != index ? last_show : pace_p1;
                        pace_vblank_ex(show_idx != index ? -1 : pace_p2, pp1, shown, (int32_t)handle, dt_enter_us, 1);
                        last_show = shown;
                    }
                    else if (second_flip) pace_30();
                    if (hold_mid_us > 0) {
                        uint32_t pre_hold = pll_adaptive_hold_us((int32_t)handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                        if (pre_hold > 200u) sceKernelUsleep(pre_hold);
                        hold_mid_us = 0;
                    }
                    t_p1 = sceKernelGetProcessTime();
                }
                uint64_t t_s1 = t_p1;
                if ((!g_canvas_mode || cv_built) && can_fg8 && want_fg && !g_fg_off && raw_dt_us <= 66667ull) {
                    if (!g_canvas_mode && (g_cfg.preset != 1 || !g_fast_pace) && !(VCFG_2BUF_TEST == 3 && tb_title() && g_pcopy_on)) {
                        uint32_t t_pll_q16 = pll_predict_t_interp_q16((int32_t)handle, t_s1, dt_enter_us, hold_mid_us);
                        uint32_t *tb_slot = (uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0xB00);
                        tb_slot[29] = (tb_slot[29] & 0xFFFFu) | ((t_pll_q16 & 0xFFFFu) << 16);
                        if (third_flip) {   // 2nd generated frame of a 3-slot pair (its table in the tb2 region of the slot)
                            uint32_t *tb2_slot = (uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + SLOT_TB2_OFF);
                            uint32_t t2n = __atomic_load_n(&g_pll_t2_q16, __ATOMIC_ACQUIRE);
                            tb2_slot[29] = (tb2_slot[29] & 0xFFFFu) | ((t2n & 0xFFFFu) << 16);
                        }
                        if (g_mon) g_mon[3] = t_pll_q16;
                    }
                    pll_commit_frame_vblank((int32_t)handle, t_s1, hold_mid_us);
                }
                g_last_submit_enter_t = t_s1;
                if (g_log && show_idx < 16u) {   // FTRACE record of this real frame (debug log only)
                    uint32_t fw = __atomic_load_n(&g_ft_w, __ATOMIC_RELAXED), fi = fw % FT_N;
                    __atomic_store_n(&g_ft[fi][0], (uint32_t)t_hook_in, __ATOMIC_RELAXED);
                    __atomic_store_n(&g_ft[fi][1], ft_pack_sub(t_s1 - t_hook_in, ft_own_us), __ATOMIC_RELAXED);
                    __atomic_store_n(&g_ft[fi][2], ft_with_ngen(0u, (second_flip && can_fg8 && want_fg && !g_fg_off && raw_dt_us <= 66667ull) ? (third_flip ? 2u : 1u) : 0u), __ATOMIC_RELAXED);
                    __atomic_store_n(&g_ft_slot[show_idx], fw + 1u, __ATOMIC_RELEASE);
                    __atomic_store_n(&g_ft_w, fw + 1u, __ATOMIC_RELEASE);
                }
                if (!g_canvas_mode || cv_built) {
                    __atomic_store_n(&g_done, (volatile uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900), __ATOMIC_RELEASE);
                    __atomic_store_n(&g_last_seq, g_flips, __ATOMIC_RELEASE);
                }
                g_injects++;
                if (!second_flip) {
                    if (g_flips > INJECT_AFTER_FLIPS) rec_shift_note_event("single_flip");
                    lat_fifo_push(flip_idx, flipArg, t_hook_in, t_s1, pace_pre ? (t_p1 - t_p0) : 0ull);
                }
                int32_t rc = gnm_submit_and_flip_raw(has_wl, workload, ncount, d2, s2, ccb ? c2 : ccb, ccbSz ? cs2 : ccbSz, handle, flip_idx, flipMode, flipArg);
                if (cv_built && rc != 0) canvas_submit_error(rc);
                uint64_t t_s1e = sceKernelGetProcessTime(), t_hold = t_s1e, t_s2e = t_s1e;
                if (third_flip) {
                    void *dm2[1] = { fb2 };
                    uint32_t sm2[1] = { tail_dw * 4u };
                    gnm_submit_and_flip_raw(has_wl, workload, 1, dm2, sm2, NULL, NULL, handle, mid2_flip_idx, flipMode, flipArg);
                }
                if (second_flip) {
                    if (hold_mid_us > 0) sceKernelUsleep(hold_mid_us);
                    t_hold = sceKernelGetProcessTime();
                    void *d3[1] = { fb };
                    uint32_t s3[1] = { tail_dw * 4u };
                    // Experiment 2: the first mid keeps the game's opaque argument;
                    // tag only the real copy. This does not virtualize status or labels.
                    int64_t real_arg = flipArg;
                    if (VCFG_2BUF_TEST == 2 && tb_title() && g_pcopy_on && show_idx != index) {
                        real_arg = tb_tag_real_arg(flipArg);
                        if (g_flips < INJECT_AFTER_FLIPS + 5)
                            lg("FLIP_ARGS mid=%lld real=%lld mid_buf=%u real_buf=%u\n", (long long)flipArg,
                               (long long)real_arg, flip_idx, show_idx);
                    }
                    uint64_t pace_sleep_us = (pace_pre ? (t_p1 - t_p0) : 0ull) + (t_hold - t_s1e);
                    lat_fifo_push(show_idx, real_arg, t_hook_in, t_hold, pace_sleep_us);
                    int32_t r2 = gnm_submit_and_flip_raw(has_wl, workload, 1, d3, s3, NULL, NULL, handle, show_idx, flipMode, real_arg);
                    t_s2e = sceKernelGetProcessTime();
                    if (rc == 0 && r2 == 0) late60_note_good_fg_frame();
                    if (rc == 0 && r2 == 0) camvec_note_good_fg_frame();
                    if (g_is_neo > 0 && rc == 0 && r2 == 0) pro_cv_note_good_fg_frame();
                    if (g_flips < INJECT_AFTER_FLIPS + 12) lg("mode4 #%u: gnm flip(mid idx %u)=0x%08x, gnm flip(cur idx %u)=0x%08x\n", g_flips, flip_idx, (unsigned)rc, index, (unsigned)r2);
                }
                if (!pace_pre) {
                    if (g_cfg.fps_lock == 20) pace_hz(20);
                    else if (g_cfg.fps_lock == 60 && !second_flip) pace_hz(60);
                    else if (g_inject_on == 8 && second_flip && pace_timer_on()) pace_pair_ex((int32_t)handle, dt_enter_us, 0, b30_pace_nvb(g_pair_slots));
                    else if (g_inject_on >= 7 && second_flip) {
                        int shown = (int)show_idx, pp1 = show_idx != index ? last_show : pace_p1;
                        pace_vblank_ex(show_idx != index ? -1 : pace_p2, pp1, shown, (int32_t)handle, dt_enter_us, 0);
                        last_show = shown;
                    }
                    else if (second_flip) pace_30();
                } else if (second_flip) {
                    g_rel_t = t_s2e;
                }
                // Canvas frame that carries only the overlay (busy skip): keep the 30 fps lock of the plain path above.
                if (g_canvas_mode && !cv_built && !hib_skip && g_cfg.fps_lock == 30 && !g_detected_60fps && want_fg) pace_hz(30);
                if (!second_flip) g_rel_t = sceKernelGetProcessTime();   // FG off: release -> submit is measured too
                if (second_flip) {   // where the game's thread spends its time inside this hook (FG frames)
                    static uint64_t a_build, a_sub, a_hold, a_flip2, a_pace, a_n;
                    uint64_t t_end = sceKernelGetProcessTime();
                    a_build += t_p0 - t_hook_in - shq_wait; a_sub += t_s1e - t_s1; a_hold += t_hold - t_s1e; a_flip2 += t_s2e - t_hold;
                    a_pace += pace_pre ? (t_p1 - t_p0) : (t_end - t_s2e); a_n++;
                    __atomic_store_n(&cv_gov_hold_now, (uint32_t)(pace_pre ? (t_p1 - t_p0) : (t_end - t_s2e)), __ATOMIC_RELAXED);
                    if (a_n >= 60) {
                        double k = 1.0 / 1000.0 / (double)a_n;
                        lgd("HOOK ms per FG frame: build %.1f submit %.1f hold %.1f flip2 %.1f pace %.1f total %.1f | game own %.1f | pending %u pll %u\n",
                           a_build * k, a_sub * k, a_hold * k, a_flip2 * k, a_pace * k, (a_build + a_sub + a_hold + a_flip2 + a_pace) * k,
                           g_cpu_ema_us / 1000.0, __atomic_load_n(&g_cur_pending_flips, __ATOMIC_ACQUIRE), g_pll_shortened);
                        a_build = a_sub = a_hold = a_flip2 = a_pace = a_n = 0;
                        if (s_shq_frames)   // separate line: parsers of "HOOK ms per FG frame" stay valid
                            lgd("QUEUE shallow %s: on in %u of %u frames, wait avg %.2f max %.2f ms, timeouts %u (on below %.1f ms own for %u frames, off above %.1f)\n",
                               shq_on ? "on" : "off", s_shq_on_frames, s_shq_frames,
                               s_shq_on_frames ? (double)s_shq_wait_sum / 1000.0 / s_shq_on_frames : 0.0, (double)s_shq_wait_max / 1000.0,
                               s_shq_timeouts, SHQ_ENTER_US / 1000.0, SHQ_DWELL, SHQ_EXIT_US / 1000.0);
                        s_shq_frames = s_shq_on_frames = s_shq_timeouts = 0; s_shq_wait_sum = s_shq_wait_max = 0;
                        if ((g_cfg.below30 || (g_cfg.preset == 1 && !g_fast_pace)) && b30_win_frames) {   // separate line, as QUEUE
                            uint32_t pq = refresh_period_q8();
                            lgd("BELOW30 %s: regime %u of %u frames (%.1f s), 3-slot pairs %u, 2nd generated dropped by the queue %u, "
                               "median own %.2f refreshes (on above %.2f, off below %.2f)%s\n",
                               g_b30.on ? "on" : "off", b30_win_on, b30_win_frames, (double)b30_win_on_vb * pq / 256.0 / 1e6,
                               b30_win_three, b30_win_cut, b30_median_q8(&g_b30) / 256.0, B30_ENTER_Q8 / 256.0, B30_EXIT_Q8 / 256.0,
                               g_s14_state == 2 ? " | 2nd buffer: shave14 DirectMemory reserve"
                               : (g_nmid < 2 || g_mem_tight) ? " | unavailable: one generated-frame buffer (memory tight)" : "");
                        }
                        if (g_cfg.below30 && b30_win_frames) {   // separate line, as BELOW30
                            lg("B30COST: fence before the 1st generated frame avg %.2f ms (%u), after a 3-slot pair %.2f ms (%u) | "
                               "extra GPU fed back avg %.2f ms (fence %.2f + 2nd generated %.2f over %u frames, %u 3-slot) | own %.1f fed %.1f ms\n",
                               b30c_win_n ? b30c_win_f1_us / 1000.0 / b30c_win_n : 0.0, b30c_win_n,
                               b30c_win_n_after3 ? b30c_win_f1_after3_us / 1000.0 / b30c_win_n_after3 : 0.0, b30c_win_n_after3,
                               g_b30x.ema_us / 1000.0, g_b30x.nw ? g_b30x.fence_sum_us / 1000.0 / g_b30x.nw : 0.0,
                               g_b30x.nw ? g_b30x.g2_sum_us / 1000.0 / g_b30x.nw : 0.0, g_b30x.nw, g_b30x.n3,
                               g_cpu_ema_us / 1000.0, b30_feed(g_cpu_ema_us) / 1000.0);
                            b30c_win_f1_us = b30c_win_n = b30c_win_f1_after3_us = b30c_win_n_after3 = 0;
                            g_b30x.fence_sum_us = g_b30x.g2_sum_us = g_b30x.nw = g_b30x.n3 = 0;
                        }
                        b30_win_frames = b30_win_on = b30_win_on_vb = b30_win_three = b30_win_cut = 0;
                    }
                }
                return rc;
            } else if (g_flips == INJECT_AFTER_FLIPS) {
                snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: NO FLIP TAIL");
                lg("inject skipped: tail marker not found (nd=%u)\n", nd);
                {   // diagnostic for games whose flip tail differs: dump the last DCB (up to 160 dwords) and the marker search result
                    static int dumped = 0;
                    if (!dumped && dcb[last] && dcb_mem_ok((uintptr_t)dcb[last], (size_t)nd * 4u)) {
                        dumped = 1;
                        const uint32_t *dw = (const uint32_t *)dcb[last];
                        uint32_t nn = nd > 160u ? 160u : nd;
                        lg("flip DCB dump: count=%u last=%u nd=%u (first %u dwords)\n", count, last, nd, nn);
                        for (uint32_t i = 0; i < nn; i += 8) {
                            lg("  %03u: %08x %08x %08x %08x %08x %08x %08x %08x\n", i, dw[i], i+1<nn?dw[i+1]:0, i+2<nn?dw[i+2]:0, i+3<nn?dw[i+3]:0,
                               i+4<nn?dw[i+4]:0, i+5<nn?dw[i+5]:0, i+6<nn?dw[i+6]:0, i+7<nn?dw[i+7]:0);
                        }
                        for (uint32_t i = 0; i + 1 < nd; i++)
                            if (dw[i] == 0xC03E1000u && dw[i+1] == 0x68750777u) lg("  marker at dword %u (tail would be %u dwords)\n", i, nd - i);
                    }
                }
            }
        }
    }
#endif
    uint64_t t_sub_fb = sceKernelGetProcessTime();
    g_last_submit_enter_t = t_sub_fb;
    if (g_mon_on) lat_fifo_push(index, flipArg, t_hook_in, t_sub_fb, 0ull);
    int32_t prc = gnm_submit_and_flip_raw(has_wl, workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    if (!g_mon_on && g_log) g_cc_off_rel = sceKernelGetProcessTime();   // framegen=0: own time per frame (cc_fgoff_log)
    return prc;
}

#include "vout_trace.h"

int32_t sceGnmSubmitAndFlipCommandBuffers_hook(uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg)
{
    if (vcfg_in_submit_get()) {
        return HOOK_CONTINUE(sceGnmSubmitAndFlipCommandBuffers,
                             int32_t (*)(uint32_t, void **, uint32_t *, void **, uint32_t *, uint32_t, uint32_t, uint32_t, int64_t),
                             count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    }
    void *gd[GV_MAXE]; uint32_t gs[GV_MAXE]; void *gc[GV_MAXE]; uint32_t gcs[GV_MAXE];
    tb_on_game_submit();            // test builds: the status poll that let the game out of its wait
    static uint32_t s_boot_flips;   // the first submits are boot stages too (B01: starts that end before the first one)
    uint32_t bf = s_boot_flips < 3 ? ++s_boot_flips : 0;
    if (bf) STAGE("SubmitAndFlip #%u enter: count=%u handle=%u index=%u flipMode=%u", bf, count, handle, index, flipMode);
    gv_note_submit(2, count, dcbSz);
    uint32_t gn = gv_rewrite(count, dcb, dcbSz, ccb, ccbSz, gd, gs, gc, gcs, 1);
    if (gn) { count = gn; dcb = gd; dcbSz = gs; if (ccb) ccb = gc; if (ccbSz) ccbSz = gcs; }
    vcfg_in_submit_inc();
    int32_t rc = flip_inner_ex(0, 0, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    vcfg_in_submit_dec();
    if (bf) STAGE("SubmitAndFlip #%u done = 0x%08x", bf, (unsigned)rc);
    gv_frame_flip(index, g_pitch, tile_idx_now(), g_t_dfmt, cv_rate);
    gv_frame_end();
    return rc;
}

// Ring buffer of recent sceGnmSubmitCommandBuffers calls for games that decouple GPU submit and sceVideoOutSubmitFlip.
#define VO_SUB_RING_N 8
typedef struct {
    uint64_t ts_us;
    uint32_t count;
    uint32_t last_sz;
    uintptr_t last_dcb;
} VoSubEntry;
static VoSubEntry g_vo_sub_ring[VO_SUB_RING_N];
static volatile uint32_t g_vo_sub_w = 0;

int32_t sceGnmSubmitCommandBuffers_hook(uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz)
{
    if (vcfg_in_submit_get()) {
        return HOOK_CONTINUE(sceGnmSubmitCommandBuffers, int32_t (*)(uint32_t, void **, uint32_t *, void **, uint32_t *),
                             count, dcb, dcbSz, ccb, ccbSz);
    }
    void *gd[GV_MAXE]; uint32_t gs[GV_MAXE]; void *gc[GV_MAXE]; uint32_t gcs[GV_MAXE];
    gv_note_submit(0, count, dcbSz);
    uint32_t gn = gv_rewrite(count, dcb, dcbSz, ccb, ccbSz, gd, gs, gc, gcs, 0);
    if (count >= 1 && dcb && dcbSz) {
        uint32_t wi = __atomic_fetch_add(&g_vo_sub_w, 1u, __ATOMIC_ACQ_REL) % VO_SUB_RING_N;
        g_vo_sub_ring[wi].ts_us = sceKernelGetProcessTime();
        g_vo_sub_ring[wi].count = count;
        g_vo_sub_ring[wi].last_sz = dcbSz[count - 1];
        g_vo_sub_ring[wi].last_dcb = (uintptr_t)dcb[count - 1];
    }
    if (g_vt_on && count >= 1 && count <= 16 && dcb && dcbSz)
        vt_rec(VT_SUBMIT, count, dcbSz[count - 1], ccbSz ? ccbSz[count - 1] : 0, (uint32_t)(uintptr_t)dcb[count - 1], (const uint32_t *)dcb[count - 1], dcbSz[count - 1]);
    int32_t rc;
    vcfg_in_submit_inc();
    if (gn)
        rc = HOOK_CONTINUE(sceGnmSubmitCommandBuffers, int32_t (*)(uint32_t, void **, uint32_t *, void **, uint32_t *),
                           gn, gd, gs, ccb ? gc : NULL, ccbSz ? gcs : NULL);
    else
        rc = HOOK_CONTINUE(sceGnmSubmitCommandBuffers, int32_t (*)(uint32_t, void **, uint32_t *, void **, uint32_t *),
                           count, dcb, dcbSz, ccb, ccbSz);
    vcfg_in_submit_dec();
    return rc;
}

static void wl_count(int k, const char *name)
{
    if (vcfg_in_submit_get()) { g_wl_nested[k]++; return; }
    uint32_t n = ++g_wl_direct[k];
    if (n == 1 || (n % 600u) == 0)
        lg("DIAG: the game calls %s directly (%u calls, %u nested in ours): routed into FG/scanner pipeline\n",
           name, n, g_wl_nested[k]);
}
int32_t sceGnmSubmitCommandBuffersForWorkload_hook(uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz)
{
    wl_count(0, "sceGnmSubmitCommandBuffersForWorkload");
    if (vcfg_in_submit_get()) {
        return HOOK_CONTINUE(sceGnmSubmitCommandBuffersForWorkload,
                             int32_t (*)(uint32_t, uint32_t, void **, uint32_t *, void **, uint32_t *),
                             workload, count, dcb, dcbSz, ccb, ccbSz);
    }
    void *gd[GV_MAXE]; uint32_t gs[GV_MAXE]; void *gc[GV_MAXE]; uint32_t gcs[GV_MAXE];
    gv_note_submit(1, count, dcbSz);
    uint32_t gn = gv_rewrite(count, dcb, dcbSz, ccb, ccbSz, gd, gs, gc, gcs, 0);
    if (count >= 1 && dcb && dcbSz) {
        uint32_t wi = __atomic_fetch_add(&g_vo_sub_w, 1u, __ATOMIC_ACQ_REL) % VO_SUB_RING_N;
        g_vo_sub_ring[wi].ts_us = sceKernelGetProcessTime();
        g_vo_sub_ring[wi].count = count;
        g_vo_sub_ring[wi].last_sz = dcbSz[count - 1];
        g_vo_sub_ring[wi].last_dcb = (uintptr_t)dcb[count - 1];
    }
    if (g_vt_on && count >= 1 && count <= 16 && dcb && dcbSz)
        vt_rec(VT_SUBMIT, count, dcbSz[count - 1], ccbSz ? ccbSz[count - 1] : 0, (uint32_t)(uintptr_t)dcb[count - 1], (const uint32_t *)dcb[count - 1], dcbSz[count - 1]);
    int32_t rc;
    vcfg_in_submit_inc();
    if (gn)
        rc = HOOK_CONTINUE(sceGnmSubmitCommandBuffersForWorkload,
                           int32_t (*)(uint32_t, uint32_t, void **, uint32_t *, void **, uint32_t *),
                           workload, gn, gd, gs, ccb ? gc : NULL, ccbSz ? gcs : NULL);
    else
        rc = HOOK_CONTINUE(sceGnmSubmitCommandBuffersForWorkload,
                           int32_t (*)(uint32_t, uint32_t, void **, uint32_t *, void **, uint32_t *),
                           workload, count, dcb, dcbSz, ccb, ccbSz);
    vcfg_in_submit_dec();
    return rc;
}
int32_t sceGnmSubmitAndFlipCommandBuffersForWorkload_hook(uint32_t workload, uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[],
                                                          uint32_t *ccbSz, uint32_t handle, uint32_t index, uint32_t flipMode, int64_t flipArg)
{
    wl_count(1, "sceGnmSubmitAndFlipCommandBuffersForWorkload");
    if (vcfg_in_submit_get()) {
        return HOOK_CONTINUE(sceGnmSubmitAndFlipCommandBuffersForWorkload,
                             int32_t (*)(uint32_t, uint32_t, void **, uint32_t *, void **, uint32_t *, uint32_t, uint32_t, uint32_t, int64_t),
                             workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    }
    void *gd[GV_MAXE]; uint32_t gs[GV_MAXE]; void *gc[GV_MAXE]; uint32_t gcs[GV_MAXE];
    tb_on_game_submit();
    static uint32_t s_wl_boot_flips;
    uint32_t bf = s_wl_boot_flips < 3 ? ++s_wl_boot_flips : 0;
    if (bf) STAGE("SubmitAndFlipForWorkload #%u enter: wl=%u count=%u handle=%u index=%u flipMode=%u", bf, workload, count, handle, index, flipMode);
    gv_note_submit(3, count, dcbSz);
    uint32_t gn = gv_rewrite(count, dcb, dcbSz, ccb, ccbSz, gd, gs, gc, gcs, 1);
    if (gn) { count = gn; dcb = gd; dcbSz = gs; if (ccb) ccb = gc; if (ccbSz) ccbSz = gcs; }
    vcfg_in_submit_inc();
    int32_t rc = flip_inner_ex(1, workload, count, dcb, dcbSz, ccb, ccbSz, handle, index, flipMode, flipArg);
    vcfg_in_submit_dec();
    if (bf) STAGE("SubmitAndFlipForWorkload #%u done = 0x%08x", bf, (unsigned)rc);
    gv_frame_flip(index, g_pitch, tile_idx_now(), g_t_dfmt, cv_rate);
    gv_frame_end();
    return rc;
}

// Submit our standalone compute DCB via sceGnmSubmitCommandBuffers for decoupled VideoOutSubmitFlip games.
// Why we do not need the 64-dword prepareFlip tail here:
//   - In sceGnmSubmitAndFlipCommandBuffers games, our DCB replaces the last 64 dwords of the game's DCB, so we copy
//     those 64 dwords (the prepareFlip EOP label write that the kernel's Gnm flip packet waits on) to the end of mine.
//   - In decoupled sceVideoOutSubmitFlip games, the game has ALREADY submitted its rendering DCB via
//     sceGnmSubmitCommandBuffers on the same graphics queue (Ring 0). Submitting our compute DCB afterwards on the
//     same in-order ring executes strictly after the game's frame rendering finishes (enforced by our CS/CB flush and
//     WaitRegMem at the start of build_dcb_flow8 / build_dcb_post8), and its trailing RELEASE_MEM + WaitRegMem on
//     slotb+0x900 completes before the subsequent sceVideoOutSubmitFlip scanout flip is consumed by DCE.
static const uint32_t k_nop64_pkt[64] = { PKT3(0x10 /*NOP*/, 63, 0) };
static int32_t vout_submit_dcb(uint32_t *mine, uint32_t n_dwords)
{
    // Strip the trailing 64-dword NOP placeholder if present so we don't send unnecessary padding.
    uint32_t send_dw = (n_dwords > 64u && mine[n_dwords - 64u] == k_nop64_pkt[0]) ? (n_dwords - 64u) : n_dwords;
    void *d2[1] = { mine };
    uint32_t s2[1] = { send_dw * 4u };
    vcfg_in_submit_inc();
    int32_t rc = HOOK_CONTINUE(sceGnmSubmitCommandBuffers,
                               int32_t (*)(uint32_t, void **, uint32_t *, void **, uint32_t *),
                               1u, d2, s2, NULL, NULL);
    vcfg_in_submit_dec();
    return rc;
}

// Full FrameGen + OSD/RCAS pipeline for games that separate sceGnmSubmitCommandBuffers and sceVideoOutSubmitFlip.
int32_t sceVideoOutSubmitFlip_hook(int32_t handle, int32_t index, uint32_t mode, int64_t arg)
{
    RS_HOOK_SCOPE(!vcfg_in_submit_get());   // nested in a gnm hook: counted there
    if (g_vt_hooked && !vcfg_in_submit_get()) {
        if (g_vo_submit_flips + 1u >= VT_START_FLIP && !g_vt_dumped) g_vt_on = 1;
        vt_rec(VT_FLIP, (uint32_t)index, mode, (uint32_t)arg, (uint32_t)handle, NULL, 0);
    }
    uint64_t t_hook_in = sceKernelGetProcessTime();
    int gnm_flip_active = (g_flips > 0 && g_last_submit_enter_t && t_hook_in >= g_last_submit_enter_t &&
                           (t_hook_in - g_last_submit_enter_t) < 250000ull);
    // If called from inside sceGnmSubmitAndFlipCommandBuffers (or while SubmitAndFlip is actively used), pass through.
    if (vcfg_in_submit_get() || gnm_flip_active || index < 0) {
        // Nested in a gnm hook: that hook already times the whole raw call (g_raw_enter_t, g_raw_acc_t, gnm
        // histogram), so call the entry directly instead of counting the same time twice.
        int32_t vr = vcfg_in_submit_get()
            ? HOOK_CONTINUE(sceVideoOutSubmitFlip, int32_t (*)(int32_t, int32_t, uint32_t, int64_t), handle, index, mode, arg)
            : vo_submit_flip_raw(handle, index, mode, arg);
        if (g_vt_hooked && g_vt_n >= VT_N) vt_dump();
        return vr;
    }
    gv_note_submit(4, 0, NULL);

    uint64_t dt_enter_us = g_vo_last_submit_enter_t ? (t_hook_in - g_vo_last_submit_enter_t) : 33366ull;
    uint32_t u_idx = (uint32_t)index;
    if (u_idx < 16u) __atomic_store_n(&g_sub_t[u_idx], t_hook_in, __ATOMIC_RELEASE);
    uint64_t prev_flip_t = g_last;
    uint32_t vf = ++g_vo_submit_flips;
    oom_adapt_flip(vf);   // OOMADAPT: FG-off expiry at 720 flips, test crash
    tb_on_game_submit();
    og2_tick(handle);   // one display group: a temporary group still to drop (returns at once otherwise)

    if (vf == 1) {
#ifdef VCFG_NETPOOL
        NP_CALL(np_start());   // netpool service thread, once
#endif
        uint32_t sw = __atomic_load_n(&g_vo_sub_w, __ATOMIC_ACQUIRE);
        lg("first VideoOutSubmitFlip: handle=%d index=%d mode=%u arg=%lld gnmSubmits=%u title=%s\n",
           handle, index, mode, (long long)arg, sw, g_title_id);
        STAGE("VideoOutSubmitFlip #1: handle=%d index=%d mode=%u gnmSubmits=%u", handle, index, mode, sw);
    }
    if (g_rel_t) {
        uint64_t us = t_hook_in - g_rel_t;
        g_rel_t = 0;
        if (us < 1000000) {
            g_cpu_n++; g_cpu_sum_us += (uint32_t)us; if (us > g_cpu_max_us) g_cpu_max_us = (uint32_t)us;
            g_cpu_ema_us = g_cpu_ema_us ? (g_cpu_ema_us * 7u + (uint32_t)us) / 8u : (uint32_t)us;
        }
    }
    tick(vf, (uint32_t)handle, u_idx, mode);
    uint64_t raw_dt_us = (prev_flip_t && g_freq) ? ((g_last - prev_flip_t) * 1000000ull / g_freq) : 33366ull;

#if INJECT
    if (((vf == INJECT_AFTER_FLIPS || (vf > INJECT_AFTER_FLIPS && !g_vout_fg_inited) ||
          (g_cfg.vout_path && !g_vout_fg_inited && (vf + g_flips) >= INJECT_AFTER_FLIPS)) &&
         !__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE))
#ifdef VCFG_NETPOOL
        && !(NP_HOLD() && !np_loader_gone())   // netpool: wait (bounded) for a pending pool; the next frames come back here
#endif
        ) {
        vout_fg_ctx_init((uint32_t)handle, 1);
    }
    if (__atomic_load_n(&g_late60_req, __ATOMIC_ACQUIRE) || __atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE))
        late60_flip_step((uint32_t)handle, 1);

    int hib_skip = 0;
    if (on_sub_hibernation_gate(vf + g_flips)) {
        fgs_note(FGW_HIBERNATION);
        hib_skip = 1;
        if (!(g_canvas_mode && g_gpu_state == 1 && cv_osd_pipeline_ok() && cv_osd_want())) {
            g_prev2_idx = g_prev_idx;
            g_prev_idx = u_idx;
            uint64_t vo_t_hib = sceKernelGetProcessTime();
            g_vo_last_submit_enter_t = vo_t_hib;
            lat_fifo_push(u_idx, arg, t_hook_in, vo_t_hib, 0ull);
            int32_t vr_hib = vo_submit_flip_raw(handle, index, mode, arg);
            gv_note_flip_dt(t_hook_in);
            if (!gv_search_locked()) prof_flip();
            if (g_vt_hooked && g_vt_n >= VT_N) vt_dump();
            return vr_hib;
        }
    }

    if (g_inject_on && (vf >= INJECT_AFTER_FLIPS || g_flips >= INJECT_AFTER_FLIPS || g_vout_fg_inited) && u_idx < (uint32_t)g_nbuf) {
        if (!hib_skip && g_gpu_state == 0 && mbufs_ready((uint32_t)handle)) gpu_init();
        if (g_gpu_state == 1) {
            uint32_t slot = vf & 3u;
            int dcb8 = g_inject_on == 8 && g_gpu_sz == GPU_SZ;
            uint32_t *mine = (uint32_t *)(g_gpu + (dcb8 ? DCB8_OFF + slot * DCB8_SZ : SLOT0 + slot * SLOT_SZ));
            uint32_t n = 0;
            uint32_t flip_idx = u_idx, show_idx = u_idx;
            uint32_t mid2_flip_idx = 0;
            int second_flip = 0, third_flip = 0;
            uint32_t hold_mid_us = 0;
            int cv_built = 0;

            if (g_is_neo > 0 && __atomic_load_n(&g_pro_try_active, __ATOMIC_ACQUIRE)) prodiag_wd_poll(vf);
            int can_fg8 = (!hib_skip && g_inject_on == 8 && g_work && g_sh8_ok && g_fmt_supported &&
                           fg_res_supported(g_bw, g_bh) && g_prev_idx < game_idx_end() && mbufs_ready((uint32_t)handle));
            int want_fg = (!g_fg_off || (!g_canvas_mode && g_ab_x_flag)) && (!g_detected_60fps || (g_cfg.fps_lock == 30 && !g_auto_route)) &&
                              !__atomic_load_n(&g_fg60_hold, __ATOMIC_ACQUIRE);   // fg60: watching the game's own rate
            g_st_fg_frames++; if (!g_canvas_mode && can_fg8 && want_fg) { g_st_fg_hits++; __atomic_store_n(&g_st_fg_path, 2, __ATOMIC_RELAXED); }   // status copy
            fgs_note(can_fg8 && want_fg ? FGW_NONE : hib_skip ? FGW_HIBERNATION : fgs_gate_why_now());

            if (g_canvas_mode) {
                if (can_fg8 && want_fg) {
                    on_flip_2buf_track(u_idx);
                    uint32_t mid = (uint32_t)g_mbase;
                    uint32_t tidx = tile_idx_now();
                    n = canvas_build(&mine, g_buf[u_idx], g_buf[mid], g_pitch, tidx,
                                     slot, vf, (uint32_t)raw_dt_us, 2u, handle, mid, k_nop64_pkt);
                    cvmap_note(2u, u_idx, mid, tidx, slot, n);
                    if (n) {
                        cv_built = 1;
                        g_st_fg_hits++; __atomic_store_n(&g_st_fg_path, 2, __ATOMIC_RELAXED);
                        n = cv_osd_splice_canvas_dcb(mine, n, g_buf[u_idx], g_buf[mid], g_pitch, tidx, slot, vf);
                        flip_idx = mid;
                        second_flip = 1;
                        __atomic_store_n(&g_pair_slots, 2u, __ATOMIC_RELEASE);
                    } else fgs_note(fgs_canvas_why_now());
                }
                if (!cv_built && cv_osd_pipeline_ok()) {
                    uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                    n = build_dcb_canvas_osd(&mine, g_buf[u_idx], g_bw, g_bh, g_pitch, tile_idx_now(), px * 4u, slot, vf, k_nop64_pkt);
                }
            } else if (can_fg8 && want_fg) {
                g_inert_reason[0] = 0;
                uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                uint32_t tidx = tile_idx_now();
                __atomic_store_n(&g_pair_slots, 2u, __ATOMIC_RELEASE);   // the below-30 regime runs on the gnm path only
                int pcopy = g_pcopy_avail && g_cfg.present_copy != 2;
                g_pcopy_on = pcopy;
                uint32_t mi1 = (pcopy && g_pcopy_k >= 2) ? (uint32_t)g_mbase + (vf % (uint32_t)g_pcopy_k)
                                                         : (uint32_t)g_mbase + (vf % (uint32_t)g_nmid);
                uint32_t mi2 = (uint32_t)g_mbase + ((vf + 1u) % (uint32_t)g_nmid);
                uint32_t t1_q16 = 32768u, t2_q16 = 43690u;
                int two_mids = 0;
                int force_repeat = (raw_dt_us > 66667ull) ? 1 : 0;

                if (g_cfg.preset == 1 && !g_fg_off && !force_repeat) {
                    uint32_t dt_clamped = g_ema_frame_us < 25000u ? 25000u : (g_ema_frame_us > 50000u ? 50000u : g_ema_frame_us);
                    int32_t r_q16 = (int32_t)(((uint64_t)dt_clamped << 16) / 16683ull);
                    int32_t acc_prev = g_fast_acc_q16;
                    int32_t acc_new = acc_prev + r_q16;
                    int m_out = (int)((acc_new + 32768) >> 16);
                    if (m_out < 2) m_out = 2;
                    if (m_out > 3) m_out = 3;
                    if (cc_pending_flips() >= 3u) m_out = 2;
                    g_fast_acc_q16 = acc_new - (m_out << 16);
                    if (g_fast_acc_q16 < -49152) g_fast_acc_q16 = -49152;
                    if (g_fast_acc_q16 >  49152) g_fast_acc_q16 =  49152;
                    int32_t phase_shift = (acc_prev * 3) >> 5;
                    if (m_out == 3 && !pcopy && g_nmid >= 2 && mi1 != mi2) {
                        int32_t p1 = 21845 + phase_shift, p2 = 43690 + phase_shift;
                        if (p1 < 16384) p1 = 16384; if (p1 > 27525) p1 = 27525;
                        if (p2 < 38010) p2 = 38010; if (p2 > 49152) p2 = 49152;
                        t1_q16 = (uint32_t)p1; t2_q16 = (uint32_t)p2;
                        two_mids = 1; mid2_flip_idx = mi2; third_flip = 1;
                    } else {
                        int32_t p1 = 32768 + phase_shift;
                        if (p1 < 22937) p1 = 22937; if (p1 > 42598) p1 = 42598;
                        t1_q16 = (uint32_t)p1;
                    }
                } else if (!g_fg_off) {
                    if (force_repeat) {
                        t1_q16 = 0u;
                    } else {
                        t1_q16 = pll_predict_t_interp_q16(handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                    }
                }

                on_flip_2buf_track(u_idx);
                int vo_two_buf_now = (g_cfg.two_buffer || g_runtime_2buf || g_ngame == 2 || g_cfg.present_copy == 1);
                if (!pcopy && vo_two_buf_now && g_pbuf && g_cfg.present_copy != 2) pcopy = 1;
                uint32_t ci = 0;
                if (pcopy) {
                    static uint32_t vo_pc_flip;
                    vo_pc_flip = (vo_pc_flip + 1u) % (uint32_t)g_pcopy_k;
                    ci = (uint32_t)g_mbase + (uint32_t)g_pcopy_k + vo_pc_flip;
                    if (g_pcopy_k >= 2 && ci < (uint32_t)g_nbuf && ci < 16u && g_buf[ci]) {
                        show_idx = ci;
                        if (u_idx < 16u)
                            __atomic_store_n(&g_sub_t[ci], __atomic_load_n(&g_sub_t[u_idx], __ATOMIC_ACQUIRE), __ATOMIC_RELEASE);
                    } else {
                        pcopy = 0;
                    }
                }
                n = build_dcb_flow8(mine, g_buf[g_prev_idx], g_buf[u_idx], g_buf[mi1], g_buf[mi2], g_pitch,
                                    tidx, px * 4u, slot, vf, k_nop64_pkt, handle, mi1, mi2,
                                    t1_q16, t2_q16, two_mids, force_repeat, pcopy ? g_buf[ci] : 0ull, ci);
                if (g_is_neo > 0 && __atomic_load_n(&g_pro_try_active, __ATOMIC_ACQUIRE) && n > 0)
                    prodiag_wd_note_submit(g_buf[mi1], slot, vf, (size_t)px * 4u);
                flip_idx = mi1;
                second_flip = 1;
            } else if (!g_canvas_mode && g_inject_on == 8 && g_sh8_ok && g_fmt_supported && g_bw >= 640 && g_bh >= 360 && g_bw <= 3840 && g_bh <= 2160) {
                uint32_t px = g_pitch * ((g_bh + 15u) & ~15u);
                uint32_t tidx = tile_idx_now();
                n = build_dcb_post8(mine, g_buf[u_idx], g_bw, g_bh, g_pitch, tidx, px * 4u, slot, vf, k_nop64_pkt);
            } else {
                pyr_cache_invalidate();
            }

            int pace_p2 = (int)g_prev2_idx, pace_p1 = (int)g_prev_idx;
            g_prev2_idx = g_prev_idx;
            g_prev_idx = u_idx;

            if (n > 0) {
                static int vo_last_show = -1;
                int pace_pre = (g_cfg.pace_order == 1) ? 1 : (g_cfg.pace_order == 2) ? 0 : pacefix_pre_auto();
                g_last_pace_pre = pace_pre;
                if (hold_mid_us > 0) {
                    if (pace_pre) {
                        hold_mid_us = pll_adaptive_hold_us(handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                    } else {
                        uint32_t vb_us = 16683u;
                        uint32_t to_vb = vblank_to_next_edge_us(handle, sceKernelGetProcessTime(), &vb_us);
                        if (to_vb + 1500u < hold_mid_us) { hold_mid_us = to_vb + 1500u; g_pll_shortened++; }
                    }
                }
                uint64_t vo_t_p0 = sceKernelGetProcessTime(), vo_t_p1 = vo_t_p0;
                if (pace_pre) {
                    if (g_cfg.fps_lock == 20) pace_hz(20);
                    else if (g_cfg.fps_lock == 60 && !second_flip) pace_hz(60);
                    else if (g_inject_on == 8 && second_flip && pace_timer_on()) pace_pair_ex(handle, dt_enter_us, 1, 2u);
                    else if (g_inject_on >= 7 && second_flip) {
                        int shown = (int)show_idx, pp1 = show_idx != u_idx ? vo_last_show : pace_p1;
                        pace_vblank_ex(show_idx != u_idx ? -1 : pace_p2, pp1, shown, handle, dt_enter_us, 1);
                        vo_last_show = shown;
                    } else if (second_flip) {
                        pace_30();
                    }
                    if (hold_mid_us > 0) {
                        uint32_t pre_hold = pll_adaptive_hold_us(handle, sceKernelGetProcessTime(), dt_enter_us, hold_mid_us);
                        if (pre_hold > 200u) sceKernelUsleep(pre_hold);
                        hold_mid_us = 0;
                    }
                    vo_t_p1 = sceKernelGetProcessTime();
                }
                uint64_t vo_t_s1 = vo_t_p1;
                if ((!g_canvas_mode || cv_built) && can_fg8 && want_fg && !g_fg_off && raw_dt_us <= 66667ull) {
                    if (!g_canvas_mode && g_cfg.preset != 1) {
                        uint32_t t_pll_q16 = pll_predict_t_interp_q16(handle, vo_t_s1, dt_enter_us, hold_mid_us);
                        uint32_t *tb_slot = (uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0xB00);
                        tb_slot[29] = (tb_slot[29] & 0xFFFFu) | ((t_pll_q16 & 0xFFFFu) << 16);
                        if (g_mon) g_mon[3] = t_pll_q16;
                    }
                    pll_commit_frame_vblank(handle, vo_t_s1, hold_mid_us);
                }
                g_vo_last_submit_enter_t = vo_t_s1;
                if (!g_canvas_mode || cv_built) {
                    __atomic_store_n(&g_done, (volatile uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900), __ATOMIC_RELEASE);
                    __atomic_store_n(&g_last_seq, vf, __ATOMIC_RELEASE);
                }
                int32_t s_rc = vout_submit_dcb(mine, n);
                if (cv_built && s_rc != 0) canvas_submit_error(s_rc);
                if (cv_built && (s_rc != 0 || !canvas_wait_screen(slot, vf))) {
                    flip_idx = u_idx;
                    second_flip = 0;
                }
                if (vf == INJECT_AFTER_FLIPS || (vf % 600u) == 0)
                    lg("vout inject #%u: dcb=%u dw submit=0x%08x flip_idx=%u show_idx=%u pcopy=%d pace_pre=%d\n",
                       vf, n, (unsigned)s_rc, flip_idx, show_idx, g_pcopy_on, pace_pre);
                if (!second_flip) {
                    lat_fifo_push(flip_idx, arg, t_hook_in, vo_t_s1, pace_pre ? (vo_t_p1 - vo_t_p0) : 0ull);
                }
                int32_t vr1 = vo_submit_flip_raw(handle, (int32_t)flip_idx, mode, arg);
                uint64_t vo_t_s1e = sceKernelGetProcessTime();
                if (third_flip) {
                    vo_submit_flip_raw(handle, (int32_t)mid2_flip_idx, mode, arg);
                }
                if (second_flip) {
                    if (hold_mid_us > 0) sceKernelUsleep(hold_mid_us);
                    uint64_t vo_t_hold = sceKernelGetProcessTime();
                    uint64_t vo_pace_us = (pace_pre ? (vo_t_p1 - vo_t_p0) : 0ull) + (vo_t_hold - vo_t_s1e);
                    lat_fifo_push(show_idx, arg, t_hook_in, vo_t_hold, vo_pace_us);
                    int32_t vr2 = vo_submit_flip_raw(handle, (int32_t)show_idx, mode, arg);
                    if (s_rc == 0 && vr1 == 0 && vr2 == 0) late60_note_good_fg_frame();
                    if (s_rc == 0 && vr1 == 0 && vr2 == 0) camvec_note_good_fg_frame();
                    if (g_is_neo > 0 && s_rc == 0 && vr1 == 0 && vr2 == 0) pro_cv_note_good_fg_frame();
                    if (vf < INJECT_AFTER_FLIPS + 12)
                        lg("vout fg #%u: flip(mid %u)=0x%08x flip(real %u)=0x%08x\n",
                           vf, flip_idx, (unsigned)vr1, show_idx, (unsigned)vr2);
                }
                if (!pace_pre) {
                    if (g_cfg.fps_lock == 20) pace_hz(20);
                    else if (g_cfg.fps_lock == 60 && !second_flip) pace_hz(60);
                    else if (g_inject_on == 8 && second_flip && pace_timer_on()) pace_pair_ex(handle, dt_enter_us, 0, 2u);
                    else if (g_inject_on >= 7 && second_flip) {
                        int shown = (int)show_idx, pp1 = show_idx != u_idx ? vo_last_show : pace_p1;
                        pace_vblank_ex(show_idx != u_idx ? -1 : pace_p2, pp1, shown, handle, dt_enter_us, 0);
                        vo_last_show = shown;
                    } else if (second_flip) {
                        pace_30();
                    }
                } else if (second_flip) {
                    g_rel_t = sceKernelGetProcessTime();
                }
                if (second_flip)   // PACEFIX: the pacer's hold of this frame, for the budget governor
                    __atomic_store_n(&cv_gov_hold_now, (uint32_t)(pace_pre ? (vo_t_p1 - vo_t_p0)
                                                                            : (sceKernelGetProcessTime() - vo_t_s1e)),
                                     __ATOMIC_RELAXED);
                gv_note_flip_dt(t_hook_in);
                gv_frame_end();
                if (g_vt_hooked && g_vt_n >= VT_N) vt_dump();
                return vr1;
            }
        }
    }
#endif
    uint64_t vo_t_fb = sceKernelGetProcessTime();
    g_vo_last_submit_enter_t = vo_t_fb;
    lat_fifo_push(u_idx, arg, t_hook_in, vo_t_fb, 0ull);
    int32_t vr = vo_submit_flip_raw(handle, index, mode, arg);
    gv_note_flip_dt(t_hook_in);
    if (!gv_search_locked()) prof_flip();
    if (gv_scan_only_on()) gv_scan_only_flip();
    gv_cam_mv_flip();   // CAMNET-b Z2: no gv_frame_end on this path
    if (g_vt_hooked && g_vt_n >= VT_N) vt_dump();
    return vr;
}

int32_t sceVideoOutUnregisterBuffers(int32_t handle, int32_t attributeIndex);

// regdefer-<title>: the launcher's note that the early display buffers did not fit this console; removed at plugin_load.
static void reg_defer_marker(int on, size_t fr, size_t need)
{
    char path[64];
    snprintf(path, sizeof(path), LOG_DIR "/regdefer-%s", g_title_id);
    if (!on) { sceKernelUnlink(path); return; }
    char b[64];
    int n = snprintf(b, sizeof(b), "free=0x%zx need=0x%zx\n", fr, need);
    int fd = sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd >= 0 && n > 0) { sceKernelWrite(fd, b, (size_t)n); sceKernelClose(fd); }
}

#ifdef PRODIAG_ENABLED
// #84 (prodiag.h pro_res_to_classic): classic 2.36 from here, deferred to frame 120 as a reg_mode=2 start (np_start sees
// no canvas launch and requests no pool), guarded by the classic strike and watchdog as in plugin_load. The memo keeps
// the next launch on classic from plugin_load, as the frame-120 refusal would.
static void pro_res_classic_now(uint32_t fmt)
{
    g_canvas_mode = 0;
    g_pro_cv_try = 0;
    g_pro_cls = 1;
    g_pro_cls_why = "the new mode cannot take this resolution";
    g_pro_strike_kind = "pro_cls";
    g_ladder_canvas_boot = 0;
    g_ladder_classic_boot = 1;
    g_cls_auto = g_auto_route;
    reg_early_defer_apply();
    g_safe = 1;
    g_vq_on = 0;
    snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "CANVAS RES");
    classic_memo_write(g_cv_fail_tag, fmt);
    lg("PROPATH: RegisterBuffers %ux%u fmt=0x%x: the new mode takes only 1920x1080 -> classic 2.36 in this launch, "
       "classic-%s.auto written\n", g_bw, g_bh, fmt, g_title_id);
    if (pro_try_strike_write("armed: classic did not reach the good-frame mark")) {
        __atomic_store_n(&g_pro_try_strike_armed, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&g_pro_try_active, 1, __ATOMIC_RELEASE);
        memset(&g_pro_wd, 0, sizeof(g_pro_wd));
        g_pro_wd_last_mid_va = 0; g_pro_wd_last_slot = 0; g_pro_wd_last_seq = 0; g_pro_wd_last_bytes = 0;
        STAGE("PROPATH: %ux%u is not 1920x1080 -> classic 2.36 in this launch (deferred to frame %d): armed " LOG_DIR
              "/pro_cls-%s.strike, watchdog on", g_bw, g_bh, INJECT_AFTER_FLIPS, g_title_id);
    } else {
        g_pro_cls_off = 2;
        STAGE("PROPATH: %ux%u is not 1920x1080 -> classic 2.36: failed to arm " LOG_DIR "/pro_cls-%s.strike -> refusing (FG off)",
              g_bw, g_bh, g_title_id);
    }
    // plugin_load armed gv for the canvas (probe: no GVO memory, yet gv_start sets g_live); the classic pass emits into
    // GVO (gv_emit_eof faulted at 0x59520, CUSA00557 force_fg): the classic boot's arming instead
    gv_canvas_disarm();
    if (g_gv_boot_m8 && !g_pro_cls_off) gv_load(alloc_gv_dm);
}
#endif

int32_t sceVideoOutRegisterBuffers_hook(int32_t handle, int32_t startIndex, void *const *addresses, int32_t bufferNum, const VoAttr *attr)
{
    cusa10249_apply_deferred_tail_if_needed();
    flush_map_run();
    if (g_dbg_hooks) crash_handlers_install();
    STAGE("RegisterBuffers enter: handle=%d start=%d num=%d", handle, startIndex, bufferNum);
    VoAttr fixed_attr;
    if (attr && attr->tilingMode == 0 && (attr->pitchInPixel & 127u) != 0) {
        fixed_attr = *attr;
        fixed_attr.pitchInPixel = (attr->pitchInPixel + 127u) & ~127u;
        STAGE("RegisterBuffers: aligned macro-tiled pitch %u -> %u for %ux%u",
              attr->pitchInPixel, fixed_attr.pitchInPixel, attr->width, attr->height);
        attr = &fixed_attr;
    }
    if (attr)
        STAGE("  attr: fmt=0x%x tiling=%u aspect=%u %ux%u pitch=%u option=%u", attr->format, attr->tilingMode,
              attr->aspectRatio, attr->width, attr->height, attr->pitchInPixel, attr->option);
    for (int i = 0; addresses && i < bufferNum && i < 8; i++) STAGE("  buf[%d]=%p", startIndex + i, addresses[i]);
    lg("RegisterBuffers handle=%d start=%d num=%d\n", handle, startIndex, bufferNum);
    int is_aux_plane = (startIndex > 0 && g_bw > 0 && attr &&
                        (attr->width != g_bw || attr->height != g_bh || attr->tilingMode != g_attr.tilingMode));
    static int s_slot0_extended = 0;
    int need_rereg_ext_fmt = 0;
    if (attr && startIndex == 0) { g_handle = handle; g_attr = *attr; }
    if (attr && !is_aux_plane) {
        g_bw = attr->width; g_bh = attr->height; g_pitch = attr->pitchInPixel;
        // Scanout formats: 8-bit 0x8000xxxx and 10-bit 0x88xxxxxx (each needs its own T# data format; treating 10-bit as
        // 8888 turned the picture into noise). When startIndex == 0, the game is registering a primary scanout set
        // (e.g. switching from an 8-bit linear splash screen to a 10-bit tiled 3D engine in CUSA04529), so reset seen_dfmt.
        uint32_t fam = attr->format >> 24, dfmt = fam == 0x80u ? 10u : fam == 0x88u ? 9u : 0u;   // 0x88740000 = HDR10 PQ
        static uint32_t seen_dfmt;
        if (startIndex == 0) {
            seen_dfmt = 0; g_fmt_supported = 1; g_game_idx_hi = 0; g_nbuf = 0;
            if (!g_safe_active) {
                g_mbuf_state = 0; g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0;
                for (int i = 0; i < 16; i++) g_buf[i] = 0;
            }
            g_prev_idx = 0xFFFFFFFFu; g_prev2_idx = 0xFFFFFFFFu;
            pyr_cache_invalidate();
        }
        if (!dfmt) {
            g_fmt_supported = 0;
        } else if (seen_dfmt && seen_dfmt != dfmt) {
            seen_dfmt = dfmt;
            g_t_dfmt = dfmt;
            g_fmt_supported = 1;
            g_attr = *attr;
            g_ext_attr = *attr;
            scan_lin_attr(&g_ext_attr);
            pyr_cache_invalidate();
            if (g_mbuf_state == 1 && g_ext_nm >= 1 && g_mbase >= startIndex + bufferNum) {
                need_rereg_ext_fmt = 1;
            }
        } else {
            seen_dfmt = dfmt;
            g_t_dfmt = dfmt;
        }
        vov_set_hdr(attr->format == 0x88740000u);   // HDR10 (BT.2020 PQ): overlay palette re-encoded, passes unchanged
        g_cv_scanout_fmt = attr->format;   // canvas_10bit: only 0x88000000 (never PQ or another 0x88 format)
        lg("  attr: fmt=0x%x (supported=%d) tiling=%u aspect=%u %ux%u pitch=%u option=%u\n",
           attr->format, g_fmt_supported, attr->tilingMode, attr->aspectRatio, attr->width, attr->height, attr->pitchInPixel, attr->option);
#ifdef PRODIAG_ENABLED
        if (g_is_neo > 0) prodiag_log_reg(handle, startIndex, bufferNum, addresses, attr);
        if (startIndex == 0 &&
            pro_res_to_classic(g_is_neo, g_pro_auto, g_pro_cv_try, g_canvas_mode && g_ladder_canvas_boot, g_pro_try, g_flips,
                               g_bw, g_bh, dfmt, attr->format, fg_res_supported(g_bw, g_bh), bufferNum))
            pro_res_classic_now(attr->format);
#endif
    }
    int overlapped_our_mbase = 0;
    if (addresses && bufferNum > 0 && !is_aux_plane) {
        if (startIndex >= 14) {
            if (g_mbuf_state == 1 && startIndex + bufferNum > g_mbase) {
                g_mbuf_state = -1; g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0;
                snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: DUAL PLUGIN CONFLICT");
            }
        } else {
            if (startIndex > 0 && g_mbuf_state == 1 && startIndex < g_nbuf && startIndex + bufferNum > g_mbase) {
                overlapped_our_mbase = 1;
                STAGE("RegisterBuffers: the game registers %d..%d over our buffers from %d -> will unregister slot 0 & relocate ours to top",
                      startIndex, startIndex + bufferNum - 1, g_mbase);
            }
            if (startIndex + bufferNum > g_game_idx_hi) g_game_idx_hi = startIndex + bufferNum;
        }
    }
    for (int i = 0; addresses && i < bufferNum && startIndex + i < 16; i++) {
        if (!is_aux_plane) {
            g_buf[startIndex + i] = (uint64_t)(uintptr_t)addresses[i];
            if (g_mbuf_state != 1 && startIndex + i + 1 > g_nbuf) g_nbuf = startIndex + i + 1;
        }
        lg("  buf[%d]=%p\n", startIndex + i, addresses[i]);
    }
    if (g_safe_active && startIndex == 0 && g_mbuf_state == 1 && g_mbase >= bufferNum && g_ext_nm >= 1) {
        for (int i = 0; i < g_ext_nm && g_mbase + i < 16; i++) {
            g_buf[g_mbase + i] = (uint64_t)(uintptr_t)g_ext_va[i];
        }
        g_nbuf = g_mbase + g_ext_nm;
    }
    if (overlapped_our_mbase && g_ext_nm >= 1) {
        // Free attribute slot 0 (which held 0..g_ngame+g_ext_nm-1) and re-register the game's original 0..startIndex-1
        // buffers alone before registering the game's new startIndex..startIndex+bufferNum-1 buffers (CUSA13323, CUSA11456).
        if (startIndex <= 8) {
            void *orig0[8];
            for (int i = 0; i < startIndex; i++) orig0[i] = (void *)(uintptr_t)g_buf[i];
            int32_t ur = sceVideoOutUnregisterBuffers(handle, 0);
            int32_t rr0 = (ur == 0) ? HOOK_CONTINUE(sceVideoOutRegisterBuffers,
                                                    int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                                    handle, 0, orig0, startIndex, &g_attr) : -1;
            STAGE("RegisterBuffers slot-0 split: unregister(0)=0x%08x re-reg(0..%d)=0x%08x",
                  (unsigned)ur, startIndex - 1, (unsigned)rr0);
        }
        int32_t r0 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                   handle, startIndex, addresses, bufferNum, attr);
        s_slot0_extended = 0;
        g_ngame = (strcmp(g_title_id, "CUSA07820") == 0 && startIndex > 0 && bufferNum >= 2 && bufferNum <= 8) ? bufferNum : g_game_idx_hi;
        if (g_ngame > 2) {
            g_pcopy_avail = 0;
            if (g_ext_nm > 3) g_ext_nm = 3;
            g_nmid = g_ext_nm;
        }
        int base = 16 - g_ext_nm;
        if (r0 >= 0 && base >= g_game_idx_hi) {
            int32_t r1 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                       handle, base, g_ext_va, g_ext_nm, &g_ext_attr);
            STAGE("RegisterBuffers auto-relocated our %d buffer(s) to index %d = 0x%08x", g_ext_nm, base, (unsigned)r1);
            lg("mbufs: auto-relocated %d buffer(s) to index %d after game registered %d..%d (r=0x%08x)\n",
               g_ext_nm, base, startIndex, startIndex + bufferNum - 1, (unsigned)r1);
            if (r1 >= 0) {
                g_ext_attr_slot = r1;
                g_mbase = base;
                for (int i = 0; i < g_ext_nm; i++) g_buf[base + i] = (uint64_t)(uintptr_t)g_ext_va[i];
                g_nbuf = base + g_ext_nm;
                g_mbuf_state = 1;
                return r0;
            }
        }
        g_mbuf_state = -1;
        g_scan_lin_lo = 0; g_scan_lin_hi = 0;   // ours are no longer registered: no linear range
        return r0;
    }
    if (g_bench_enabled) {
        if (startIndex == 0) g_ngame = bufferNum;
        int32_t rb = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                   handle, startIndex, addresses, bufferNum, attr);
        STAGE("RegisterBuffers done (bench, unchanged) = 0x%08x", (unsigned)rb);
        return rb;
    }
    // 1.4: Support 2..8 game display buffers (some engines register 4 buffers)
    if (g_safe && attr && startIndex == 0 && bufferNum >= 2 && bufferNum <= 8) g_ngame = bufferNum;   // observed only: see safe_try_activate()
    if (attr && startIndex == 0 && bufferNum >= 2 && bufferNum <= 8 && addresses && (g_mbuf_state >= 0 || g_pre_mem != NULL) && !g_safe) {
        g_ngame = bufferNum;
        if (g_ngame == 2 && g_status_hooked && !g_bench_enabled && read_present_copy_raw() != 2) g_vq_on = 1;
        int m_raw = read_mode_raw();
        int want4 = (m_raw == 4 || m_raw == 6 || m_raw == 7 || m_raw == 8);
        if (want4) {
            g_mbuf_state = -1;
            size_t one = 0;
            // Find minimum positive stride between any pair of game buffers (handles reverse-order allocations)
            for (int i = 0; i + 1 < bufferNum; i++) {
                uintptr_t a0 = (uintptr_t)addresses[i], a1 = (uintptr_t)addresses[i + 1];
                size_t diff = a1 > a0 ? (size_t)(a1 - a0) : (size_t)(a0 - a1);
                if (diff >= 0x100000 && diff <= 0x4000000 && !(diff & 0x7FFF)) {
                    if (!one || diff < one) one = diff;
                }
            }
            // B01: the VA gap between the game's buffers is not proof of the surface size when the game interleaves
            // depth/GBuffer surfaces between scanout buffers (0x1000000 = 16 MB in CUSA14209/CUSA36375,
            // 0x10f8000 = 17 MB in CUSA10454/CUSA11100, 0x1fb0000 = 31.7 MB in CUSA32836), while small tails
            // <= 1 MB (e.g. 0x870000 in CUSA08519 for DCC/CMASK metadata) are part of the scanout surface.
            if (g_pitch >= 640 && g_bh >= 360) {
                size_t calc = (size_t)g_pitch * (size_t)((g_bh + 63u) & ~63u) * 4u;
                size_t surf_sz = (calc + 0x7FFFFu) & ~(size_t)0x7FFFFu;
                int clamp_interleaved = (!one || one > surf_sz + 0x100000u ||
                                         (g_pre_mem && g_pre_size >= surf_sz && g_pre_size < one) ||
                                         (is_cusa06782() && one > surf_sz));
                STAGE("mbufs size: VA-gap stride 0x%zx, pitch*h*4 0x%zx (surf_sz 0x%zx)%s", one, calc, surf_sz,
                      (one && clamp_interleaved) ? " -> clamped to surf_sz" : "");
                if (surf_sz >= 0x100000 && clamp_interleaved) {
                    one = surf_sz;
                    lg("mbufs: using computed surface size 0x%zx from %ux%u (pitch %u)\n", one, g_bw, g_bh, g_pitch);
                }
            }
            size_t neo_one = neo_tiled_scan_bytes();   // Neo tiled: the same floor as safe_surface_stride
            if (one && neo_one > one) {
                lg("mbufs: Neo tiled surface: 0x%zx -> 0x%zx (align256(pitch) * align128(height) * 4)\n", one, neo_one);
                one = neo_one;
            }
            if (one < 0x100000 || one > 0x4000000 || (one & 0x7FFF)) {
                lg("mbufs: unexpected buffer stride 0x%zx, not extending\n", one);
                one = 0;
            }
            if (!fg_res_supported(g_bw, g_bh)) {
                lg("mbufs: output %ux%u not supported by FG -> not allocating extra display buffers\n", g_bw, g_bh);
                STAGE("mbufs skipped: unsupported resolution %ux%u", g_bw, g_bh);
                one = 0;
            }
            int pcopy_cfg = read_present_copy_raw();   // 0 = Auto, 1 = 2-Buffer (present copy forced), 2 = Standard (off)
            int want_pcopy = (pcopy_cfg == 1) || (pcopy_cfg == 0 && g_ngame == 2);
            int hi_res = (g_bw > 1920 || g_bh > 1080);
            // If Memory Valve or Arena Shaving already fired at boot, the game is tight on DirectMemory:
            // use g_pre_mem if present, or at most 1 mid buffer from the preserved 8 MB reserve when g_pre_mem is NULL.
            int mem_tight = (g_shave_orig_len > 0) || g_mem_tight || (g_pre_mem && g_pre_size < 0x2000000u);
            uint8_t *m = NULL;
            int nm = 0;
            int max_extra = 16 - g_ngame;
            int stream_3buf = (!want_pcopy &&
                               ((!g_known_game && g_dbg_allocs >= 32u) ||
                                vcfg_in_family(g_title_id, "CUSA09311") ||
                                vcfg_in_family(g_title_id, "CUSA18534") ||
                                vcfg_in_family(g_title_id, "CUSA10123")));
            int cap_extra = want_pcopy
                ? ((vcfg_in_family(g_title_id, "CUSA11456") ||
                    vcfg_in_family(g_title_id, "CUSA10454") ||
                    vcfg_in_family(g_title_id, "CUSA01967") ||
                    vcfg_in_family(g_title_id, "CUSA02636") ||
                    is_cusa06782())
                   ? 1 : ((!g_known_game && g_dbg_allocs >= 32u) ? 2 : (hi_res ? 4 : 6)))
                : (stream_3buf ? 1 : ((hi_res || !g_known_game) ? 2 : 3));
            if (max_extra > cap_extra) max_extra = cap_extra;
            if (g_classic_lean && !want_pcopy && max_extra > 1) {   // classic_lean: one mid buffer (present copy keeps its mids)
                lg("classic_lean: mid buffers capped at 1 (was %d)\n", max_extra);
                max_extra = 1;
            }
            size_t rd_free = 0, rd_need = 0;
            size_t rd_total = (one * (size_t)(mem_tight ? 1 : max_extra) + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
            if (one && reg_early_must_defer(rd_total, &rd_free, &rd_need)) {
                lg("reg_mode=%d deferred: free=0x%zx need=0x%zx\n", g_cfg.reg_mode, rd_free, rd_need);
                STAGE("reg_mode=%d deferred: free=0x%zx need=0x%zx", g_cfg.reg_mode, rd_free, rd_need);
                reg_early_defer_apply();
                reg_defer_marker(1, rd_free, rd_need);
                g_safe = 1;   // safe_try_activate takes the late separate group at frame INJECT_AFTER_FLIPS
                g_mbuf_state = 0;
                g_vq_on = 0;
                int32_t rd = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                           handle, startIndex, addresses, bufferNum, attr);
                if (rd >= 0) g_game_attr_slot = rd;
                STAGE("RegisterBuffers done (deferred to frame %d, shave_mode=%d) = 0x%08x", INJECT_AFTER_FLIPS, g_cfg.shave_mode,
                      (unsigned)rd);
                return rd;
            }
            if (g_t_is_neo && one)
                lg("SCANOUT: neo linear=0 one=0x%zx path=regbuf (ours share the game's group: tiled)\n", one);
            if (g_t_is_neo && one && g_pre_mem && g_pre_size < one) {   // Neo only: base PS4 keeps its reserve as before
                // a reserve smaller than one scanout (Neo tiled: 0xa00000 against an 8 MB reserve) cannot hold it: given
                // back to the game instead of staying pinned beside the allocation below
                lg("SCANOUT: early reserve 0x%zx < scanout 0x%zx: released\n", g_pre_size, one);
                STAGE("SCANOUT: early reserve 0x%zx < scanout 0x%zx: released", g_pre_size, one);
                release_early_mem();
            }
            if (one && g_pre_mem) {
                nm = (int)(g_pre_size / one);
                if (nm > max_extra) nm = max_extra;
                if (nm >= 1) {
                    // Shrink g_pre_mem from the LOW end via shrink_early_mem_to(used_pre) BEFORE taking m = g_pre_mem,
                    // so the retained display buffers stay at the very TOP of DirectMemory and the free DirectMemory
                    // pool below g_pre_mem remains 100% contiguous for post-RegisterBuffers arenas (e.g. CUSA13323,
                    // CUSA17722, CUSA01154, CUSA32946).
                    size_t used_pre = (one * (size_t)nm + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
                    if (used_pre < 0x800000u) used_pre = 0x800000u;
                    if (used_pre > 0 && used_pre < g_pre_size) {
                        long old_pm = g_pre_mem_phys;
                        shrink_early_mem_to_ex(used_pre, 0);
                        // If g_pre_gpu / g_pre_work were packed in the 2 MB page right below old_pm, move them right below
                        // the new g_pre_mem_phys so the reclaimed range [old_pm, g_pre_mem_phys) is not pinned in the middle.
                        if (g_pre_mem && g_pre_mem_phys > old_pm && g_pre_mem_phys >= 0x200000L && !g_gpu && !g_work) {
                            long new_pack_s = g_pre_mem_phys - 0x200000L, new_pack_e = g_pre_mem_phys;
                            if (g_pre_gpu && g_pre_gpu_phys >= old_pm - 0x200000L && g_pre_gpu_phys < old_pm) {
                                long np = 0;
                                void *nv = alloc_dm_range(new_pack_e - (long)g_gpu_sz, new_pack_e, g_gpu_sz, g_gpu_sz, 0, &np);
                                if (!nv) nv = alloc_dm_range(new_pack_s, new_pack_e, g_gpu_sz, g_gpu_sz, 0, &np);
                                if (nv) {
                                    size_t osz = g_gpu_sz;
                                    free_dm_block(&g_pre_gpu, &g_pre_gpu_phys, &osz, "gpu_repack");
                                    g_pre_gpu = nv; g_pre_gpu_phys = np;
                                }
                            }
                            int np_work = 0;
#ifdef VCFG_NP_STATE_DEFINED
                            np_work = g_np_work;   // the netpool's scratch group is not DirectMemory: nothing to repack
#endif
                            if (!np_work && g_pre_work && g_pre_work_phys >= old_pm - 0x200000L && g_pre_work_phys < old_pm) {
                                long np = 0;
                                size_t wsz = g_pre_work_sz;
                                void *nv = alloc_dm_range(new_pack_s, new_pack_e, wsz, 0x10000, g_work_garlic ? 3 : 0, &np);
                                if (nv) {
                                    free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, "work_repack");
                                    g_pre_work = nv; g_pre_work_phys = np; g_pre_work_sz = wsz;
                                }
                            }
                        }
                    }
                    m = (uint8_t *)g_pre_mem;
                }
            }
            for (int want = (mem_tight ? 1 : max_extra); one && !m && want >= 1; want--) {
                m = (uint8_t *)alloc_mbufs((one * (size_t)want + 0x1FFFFFu) & ~(size_t)0x1FFFFFu);
                if (m) nm = want;
            }
            // Double-buffered game (or forced 2-Buffer mode): mid buffers + present-copy buffers.
            // Never allocate a second DirectMemory block m2 when g_pre_mem already provides nm >= 2 buffers
            // (nm = 4 for 1080p = 2 mids + 2 present-copy buffers), or when surface size >= 16 MB (4K/1800p where m2
            // would consume an extra 16..32 MB of un-valved DirectMemory), so we don't starve games that allocate
            // arenas after RegisterBuffers (CUSA13323, CUSA11456, CUSA32946).
            static uint8_t *s_pcopy_m2 = NULL;
            static size_t s_pcopy_m2_sz = 0;
            uint8_t *m2 = NULL; int nm2 = 0;
            STAGE("pcopy gate: ngame=%d pcopy_cfg=%d want_pcopy=%d tight=%d m=%p nm=%d one=0x%zx pre=%p pre_size=0x%zx max_extra=%d",
                  g_ngame, pcopy_cfg, want_pcopy, mem_tight, (void *)m, nm, one, g_pre_mem, g_pre_size, max_extra);
            if (want_pcopy && m && nm < 2 && max_extra >= 2 && one < 0x1000000u) {
                size_t need2 = (one * (size_t)(2 - nm) + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
                if (s_pcopy_m2 && s_pcopy_m2_sz >= need2) {
                    m2 = s_pcopy_m2;
                    nm2 = 2 - nm;
                } else if (!mem_tight && dm_avail(0x200000) >= need2 + 0x4000000u) {
                    m2 = (uint8_t *)alloc_mbufs(need2);
                    if (m2) { s_pcopy_m2 = m2; s_pcopy_m2_sz = need2; nm2 = 2 - nm; }
                }
            }
            STAGE("pcopy gate done: nm=%d nm2=%d m2=%p", nm, nm2, (void *)m2);
            g_nmid = nm > 0 ? nm : 1;
            if (m && nm >= 1) {
                void *ext[16];
                for (int i = 0; i < g_ngame; i++) ext[i] = addresses[i];
                for (int i = 0; i < nm; i++) ext[g_ngame + i] = m + (size_t)i * one;
                for (int i = 0; i < nm2; i++) ext[g_ngame + nm + i] = m2 + (size_t)i * one;
                nm += nm2;
                g_ext_nm = nm <= 8 ? nm : 8;
                for (int i = 0; i < g_ext_nm; i++) g_ext_va[i] = ext[g_ngame + i];
                g_ext_attr = *attr;
                g_pcopy_avail = (want_pcopy && nm >= 4);
                g_pcopy_k = nm >= 6 ? 3 : (nm >= 4 ? 2 : 1);
                if (g_pcopy_avail) g_nmid = g_pcopy_k;
                if (g_cfg.reg_mode == 1 || (cusa10249_audio_fix() && g_is_neo > 0)) {
                    if ((g_cfg.manual_mode || g_game_idx_hi > g_ngame || (cusa10249_audio_fix() && g_is_neo > 0)) && 16 - nm >= g_ngame) {
                        int base = 16 - nm;
                        if (s_slot0_extended) {
                            sceVideoOutUnregisterBuffers(handle, 0);
                            s_slot0_extended = 0;
                        }
                        int32_t r0 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                                   handle, startIndex, addresses, bufferNum, attr);
                        if (r0 >= 0 && g_ext_attr_slot > 0) {
                            sceVideoOutUnregisterBuffers(handle, g_ext_attr_slot);
                            g_ext_attr_slot = -1;
                        }
                        int32_t r1 = r0 < 0 ? r0 : HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                                                 handle, base, ext + g_ngame, nm, attr);
                        if (r0 >= 0 && r1 == (int32_t)0x80290010) {
                            for (int sl = 1; sl < 4; sl++) sceVideoOutUnregisterBuffers(handle, sl);
                            r1 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                               handle, base, ext + g_ngame, nm, attr);
                        }
                        lg("mbufs: %d extra buffer(s) of 0x%zx in separate top group at index %d (reg_mode=1): game=0x%08x, ours=0x%08x\n",
                           nm, one, base, (unsigned)r0, (unsigned)r1);
                        STAGE("RegisterBuffers done (reg_mode=1 separate group at %d, %d x 0x%zx): game=0x%08x, ours=0x%08x",
                              base, nm, one, (unsigned)r0, (unsigned)r1);
                        if (r0 >= 0 && (r1 >= 0 || r1 == (int32_t)0x80290010)) {
                            if (r1 >= 0) g_ext_attr_slot = r1;
                            g_mbase = base;
                            for (int i = 0; i < nm; i++) g_buf[base + i] = (uint64_t)(uintptr_t)ext[g_ngame + i];
                            g_nbuf = base + nm;
                            g_mbuf_state = 1;
                            s14_after_register(nm, one, m, base + 1);
                            if (g_flips >= INJECT_AFTER_FLIPS) {
                                gv_set_display(g_buf, g_nbuf, g_bw, g_bh);
                                if (g_fmt_supported && fg_res_supported(g_bw, g_bh) &&
                                    (strncmp(g_inert_reason, "INERT: NO MBUF", 14) == 0 ||
                                     strncmp(g_inert_reason, "INERT: HDR/FMT", 14) == 0)) {
                                    g_inert_reason[0] = 0;
                                }
                            }
                            on_register_buffers_2buf(g_ngame, one);
                            return r0;
                        }
                        g_mbuf_state = -1;
                        g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0;
                        on_register_buffers_2buf(0, 0);
                        return r0;
                    }
                }
                g_mbase = g_ngame;
                if (g_pcopy_avail) lg("double-buffered game: present copy available (%d mids + %d copies from index %d)\n", g_pcopy_k, g_pcopy_k, g_ngame);
                if (s_slot0_extended) {
                    sceVideoOutUnregisterBuffers(handle, 0);
                    s_slot0_extended = 0;
                }
                int32_t r = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                          handle, startIndex, ext, g_ngame + nm, attr);
                lg("mbufs: %d extra buffer(s) of 0x%zx at %p%s, game RegisterBuffers extended to %d = 0x%08x\n", nm, one, (void *)m,
                   g_pre_mem ? " (early)" : "", g_ngame + nm, (unsigned)r);
                STAGE("RegisterBuffers done (extended to %d, %d x 0x%zx%s) = 0x%08x", g_ngame + nm, nm, one, g_pre_mem ? ", early" : "",
                      (unsigned)r);
                if (r == 0) {
                    s_slot0_extended = 1;
                    for (int i = 0; i < nm; i++) g_buf[g_ngame + i] = (uint64_t)(uintptr_t)ext[g_ngame + i];
                    g_nbuf = g_ngame + nm;
                    g_mbuf_state = 1;
                    s14_after_register(nm, one, m, g_ngame + 1);
                    if (g_flips >= INJECT_AFTER_FLIPS) {
                        gv_set_display(g_buf, g_nbuf, g_bw, g_bh);
                        if (g_fmt_supported && fg_res_supported(g_bw, g_bh) &&
                            (strncmp(g_inert_reason, "INERT: NO MBUF", 14) == 0 ||
                             strncmp(g_inert_reason, "INERT: HDR/FMT", 14) == 0)) {
                            g_inert_reason[0] = 0;
                        }
                    }
                    on_register_buffers_2buf(g_ngame, one);
                    return r;
                }
                if (r == (int32_t)0x80290013 && startIndex == 0 && 16 - nm >= g_ngame) {
                    int base = 16 - nm;
                    int32_t r0 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                               handle, startIndex, addresses, bufferNum, attr);
                    if (r0 >= 0 && g_ext_attr_slot > 0) {
                        sceVideoOutUnregisterBuffers(handle, g_ext_attr_slot);
                        g_ext_attr_slot = -1;
                    }
                    int32_t r1 = r0 < 0 ? r0 : HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                                             handle, base, ext + g_ngame, nm, attr);
                    if (r0 >= 0 && r1 == (int32_t)0x80290010) {
                        for (int sl = 1; sl < 4; sl++) sceVideoOutUnregisterBuffers(handle, sl);
                        r1 = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                           handle, base, ext + g_ngame, nm, attr);
                    }
                    if (r0 >= 0 && r1 >= 0) {
                        g_ext_attr_slot = r1;
                        g_mbase = base;
                        for (int i = 0; i < nm; i++) g_buf[base + i] = (uint64_t)(uintptr_t)ext[g_ngame + i];
                        g_nbuf = base + nm;
                        g_mbuf_state = 1;
                        on_register_buffers_2buf(g_ngame, one);
                        return r0;
                    }
                    if (r0 >= 0) {
                        g_mbuf_state = -1;
                        g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0;
                        on_register_buffers_2buf(0, 0);
                        return r0;
                    }
                }
            }
            if (g_mbuf_state != 1) {   // no own buffers: the game's registration goes through unchanged, frames stay native
                g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0;
                on_register_buffers_2buf(0, 0);
                lg("mbufs: no extra display buffers (stride 0x%zx) -> native, the game's registration unchanged\n", one);
            }
            if (startIndex == 0 && g_mbuf_state != 1 && s_slot0_extended) {
                sceVideoOutUnregisterBuffers(handle, 0);
                s_slot0_extended = 0;
            }
        }
    }
    int32_t rn = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                               handle, startIndex, addresses, bufferNum, attr);
    if (rn >= 0 && startIndex == 0) g_game_attr_slot = rn;
    if (rn >= 0 && startIndex == 0 && g_og2_active &&
        og2_game_reregistered(handle, attr, g_game_idx_hi > bufferNum ? g_game_idx_hi : bufferNum))
        need_rereg_ext_fmt = 0;   // ours were just registered again with the new attributes
    if (rn >= 0 && need_rereg_ext_fmt && attr && g_mbuf_state == 1 && g_ext_nm >= 1) {
        if (g_ext_attr_slot > 0) {
            sceVideoOutUnregisterBuffers(handle, g_ext_attr_slot);
            g_ext_attr_slot = -1;
        }
        int32_t r_ext = HOOK_CONTINUE(sceVideoOutRegisterBuffers, int32_t (*)(int32_t, int32_t, void *const *, int32_t, const VoAttr *),
                                      handle, g_mbase, g_ext_va, g_ext_nm, attr);
        if (r_ext >= 0) g_ext_attr_slot = r_ext;
        if (g_fmt_supported && fg_res_supported(g_bw, g_bh) &&
            strncmp(g_inert_reason, "INERT: HDR/FMT", 14) == 0) {
            g_inert_reason[0] = 0;
        }
        STAGE("RegisterBuffers re-registered our %d buffer(s) at index %d for format switch fmt=0x%x (dfmt=%u) = 0x%08x",
              g_ext_nm, g_mbase, attr->format, g_t_dfmt, (unsigned)r_ext);
        lg("mbufs: re-registered %d buffer(s) at index %d with new fmt=0x%x (dfmt=%u) after start=%d..%d format switch (r=0x%08x)\n",
           g_ext_nm, g_mbase, attr->format, g_t_dfmt, startIndex, startIndex + bufferNum - 1, (unsigned)r_ext);
    }
    STAGE("RegisterBuffers done (unchanged%s) = 0x%08x", g_mbuf_state == -1 ? ", no extra buffers -> native" : "", (unsigned)rn);
    return rn;
}

// ---- in-game L3+R3 (3s) menu & input swallowing on ScePadData ----
typedef struct {
    uint32_t buttons;
    uint8_t  lx, ly;
    uint8_t  rx, ry;
    uint8_t  l2, r2;
    uint16_t pad0;
    uint8_t  motion_touch_rest[0x44];
    uint64_t timestamp;
    uint8_t  tail[0x20];
} __attribute__((packed)) PadDataRaw;
_Static_assert(sizeof(PadDataRaw) == 0x78, "PadDataRaw size must equal ScePadData (0x78)");

// ---- remote control for automated runs: DEV BUILDS ONLY (classic/build.ps1 -DevRemote, VCFG_DEV_REMOTE=1) ----
// A public build has none of this: no poll of a command file, no route buffer, no pad replacement (review of
// 2026-11-18, finding 5). In a dev build the PC drops LOG_DIR/remote.txt with '<word> <TITLE>'; the file is removed
// when it is read, a command for another title is not obeyed, and a file that was already there when the game
// started is removed unread (it was meant for an earlier run):
//   rec   record the pad (every change, time since the command) until 'stop' -> LOG_DIR/route-<TITLE>.bin
//   stop  end the recording (writes the file) or the replay
//   play  replay LOG_DIR/route-<TITLE>.bin: the game reads the recorded pad instead of the real one until the
//         recorded length has passed, then the real pad again
//   quit  close the game (to the home screen)
//   auto  autopilot (autopilot.h): tap Cross every 2 s (Options once per 30 s stall) until 30/60 fps has held 20 s
//         with FG on (gameplay) or 5 min have passed (giveup); the real pad between taps. Mode 4: rec/play wait.
// Ownership (finding 6): the pad threads only touch the route between rem_enter / rem_leave; the IO thread changes
// the mode first and then waits until nobody is inside, so a route is saved or loaded only while it cannot change.
// One recorder at a time (g_rem_wr), one controller per session (the first handle that reads after the command).
#ifndef VCFG_DEV_REMOTE
#define VCFG_DEV_REMOTE 0
#endif
#if VCFG_DEV_REMOTE
typedef struct { uint32_t t_ms, buttons; uint8_t lx, ly, rx, ry, l2, r2, pad[2]; } RemEv;
typedef struct { uint32_t magic, n, dur_ms, flags; char title[16]; } RemHdr;   // flags: 1 the buffer filled up, 2 too long, 4 a read was lost
_Static_assert(sizeof(RemEv) == 16, "RemEv is 16 bytes on disk");
_Static_assert(sizeof(RemHdr) == 32, "RemHdr is 32 bytes on disk");
#define REM_MAX 16384u
#define REM_MAGIC 0x33444150u            /* 'PAD3': PAD2 plus game-state markers among the events */
#define REM_MAGIC_OLD 0x32444150u        /* 'PAD2': a route bound to the clock only; refused (record it again) */
#define REM_MAX_MS (2u * 60u * 60u * 1000u)   /* a route is at most two hours: the times stay far from 32 bits */
#define REM_ANY (-0x7fffffff)            /* no controller chosen yet: the first hooked read takes the session */
#define REM_POLL (-0x7ffffffe)           /* the plugin's own poll thread is the source (the game's reads are not hooked) */
// A MARKER is a RemEv with pad[0] = REM_MARK and pad[1] = the game state the game has just entered (rem_gs_feed); its
// buttons, sticks and triggers are a copy of the pad sample before it, so a replay standing on the marker gives the
// game the same pad as on that sample. A pad sample always has pad[0] = pad[1] = 0 (remote_rec writes them, and
// rem_route_bad refuses a route with anything else), so a marker is never taken for a sample or the other way round.
#define REM_MARK 0x4Du                   /* 'M' */
static RemEv g_rem_ev[REM_MAX];
static volatile uint32_t g_rem_n, g_rem_mode;   // mode: 0 idle, 1 recording, 2 playing, 3 the route has ended
static volatile uint32_t g_rem_in, g_rem_wr, g_rem_dur, g_rem_full, g_rem_pos, g_rem_hook_reads, g_rem_skipped;
static volatile uint32_t g_rem_first, g_rem_late, g_rem_missed;   // replay: the first sample was given; the longest delay of a change (ms, ROUTE time); reads left real
static volatile int32_t g_rem_handle = REM_ANY;
static volatile uint64_t g_rem_t0;
static uint32_t rem_game_flips(void);   // the game's flip counter (main.c: SubmitAndFlip + VideoOutSubmitFlip)

static int rem_far(uint8_t a, uint8_t b) { return (a > b ? a - b : b - a) >= 4; }
static int rem_is_mark(const RemEv *e) { return e->pad[0] == REM_MARK; }
// the mode this pad read works in (1 or 2), or 0: then the read is not inside and must not touch the route
static uint32_t rem_enter(void)
{
    __atomic_add_fetch(&g_rem_in, 1u, __ATOMIC_SEQ_CST);
    uint32_t m = __atomic_load_n(&g_rem_mode, __ATOMIC_SEQ_CST);
    if (m == 1u || m == 2u) return m;
    __atomic_sub_fetch(&g_rem_in, 1u, __ATOMIC_SEQ_CST);
    return 0u;
}
static void rem_leave(void) { __atomic_sub_fetch(&g_rem_in, 1u, __ATOMIC_SEQ_CST); }
// One pad thread at a time works on the route: two threads of a game may read the same controller. The work inside
// is a few dozen instructions, so the other thread waits for it instead of dropping its packets (second review, 6).
static int rem_lock(void)
{
    for (int i = 0; i < 20000; i++) {
        if (!__atomic_exchange_n(&g_rem_wr, 1u, __ATOMIC_SEQ_CST)) return 1;
        __builtin_ia32_pause();
    }
    return 0;
}
static void rem_unlock(void) { __atomic_store_n(&g_rem_wr, 0u, __ATOMIC_SEQ_CST); }
static int rem_mine(int32_t handle)
{
    int32_t h = __atomic_load_n(&g_rem_handle, __ATOMIC_ACQUIRE);
    if (h == REM_ANY && handle != REM_POLL) {
        int32_t any = REM_ANY;
        __atomic_compare_exchange_n(&g_rem_handle, &any, handle, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        h = __atomic_load_n(&g_rem_handle, __ATOMIC_ACQUIRE);
    }
    return h == handle;
}
static uint64_t rem_elapsed_ms(void)
{
    uint64_t now = sceKernelGetProcessTime(), t0 = __atomic_load_n(&g_rem_t0, __ATOMIC_ACQUIRE);
    return now > t0 ? (now - t0) / 1000u : 0u;
}
// ---- the game state a route is anchored to (2026-11-18, CUSA08519: a replay bound to the clock fell out of step
// for good after one loading ~10 s longer than in the recording). The state is the class of the game's OWN flip rate
// in windows of 1 s, measured by the pad read that records or replays (the flip counter of the flip hooks: no new
// hook, no allocation, none of it in a public build):
//   0 unknown (not yet 2 s of one class)   1 stalled: < 10 fps (a frozen loading)   2 slow: 18..26.5 fps (the 24 fps
//   regime: menus, cinematics)   3 thirty: 28.5..40 fps   4 sixty: 50 fps and more
// A window between two bands (10..18, 26.5..28.5, 40..50) keeps the state and breaks a run. Hysteresis: another class
// becomes the state only after it held for REM_GS_HOLD_MS of whole windows in a row: a change shorter than 2 s never
// makes a marker, one longer than 3 s always does. Latency: 2..3 s after the change (plus one pad read); the recording
// and the replay use the same detector on the same kind of reads, so the latency is in both and cancels out.
#define REM_GS_WIN_MS  1000u
#define REM_GS_HOLD_MS 2000u
#define REM_GS_TOP 4u                    /* the highest state */
static uint32_t g_rem_gs_win, g_rem_gs_w0, g_rem_gs_f0, g_rem_gs_c0, g_rem_gs_cand, g_rem_gs_rec;
static volatile uint32_t g_rem_gs, g_rem_gs_fps10;   // the state; the rate of the last window (fps x 10, for the log)
static uint32_t rem_gs_class(uint32_t fps10)
{
    if (fps10 < 100u) return 1u;
    if (fps10 >= 180u && fps10 < 265u) return 2u;
    if (fps10 >= 285u && fps10 < 400u) return 3u;
    if (fps10 >= 500u) return 4u;
    return 0u;   // between two bands
}
static void rem_gs_reset(void)
{
    g_rem_gs_win = 0; g_rem_gs_cand = 0;
    __atomic_store_n(&g_rem_gs_fps10, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&g_rem_gs, 0u, __ATOMIC_RELEASE);
}
// one pad read inside the route (rem_lock held): now_ms since the command, flips = the game's flip counter
static uint32_t rem_gs_feed(uint32_t now_ms, uint32_t flips)
{
    uint32_t gs = g_rem_gs;
    if (!g_rem_gs_win) { g_rem_gs_win = 1u; g_rem_gs_w0 = now_ms; g_rem_gs_f0 = flips; return gs; }
    uint32_t dt = now_ms - g_rem_gs_w0;
    if (dt < REM_GS_WIN_MS) return gs;
    uint32_t fps10 = (uint32_t)((uint64_t)(flips - g_rem_gs_f0) * 10000u / dt);
    uint32_t c = rem_gs_class(fps10);
    if (!c || c == gs) g_rem_gs_cand = 0;
    else if (c != g_rem_gs_cand) { g_rem_gs_cand = c; g_rem_gs_c0 = g_rem_gs_w0; }   // the run starts with this window
    if (g_rem_gs_cand && now_ms - g_rem_gs_c0 >= REM_GS_HOLD_MS) { gs = g_rem_gs_cand; g_rem_gs_cand = 0; }
    g_rem_gs_w0 = now_ms; g_rem_gs_f0 = flips;
    __atomic_store_n(&g_rem_gs_fps10, fps10, __ATOMIC_RELAXED);
    __atomic_store_n(&g_rem_gs, gs, __ATOMIC_RELEASE);
    return gs;
}
// One line per marker for the log: written by the pad read inside the route, printed by the IO thread (the pad
// threads are the game's and never print).
typedef struct { uint32_t idx, state, kind, el_ms, rt_ms, wait_ms, jump_ms, dropped; } RemPass;   // kind 0 recorded, 1 passed
#define REM_PASS_N 16u
static RemPass g_rem_pass[REM_PASS_N];
static volatile uint32_t g_rem_pass_w;
static void rem_pass_put(uint32_t idx, uint32_t state, uint32_t kind, uint32_t el, uint32_t rt, uint32_t wait, uint32_t jump,
                         uint32_t dropped)
{
    uint32_t w = g_rem_pass_w;
    RemPass *p = &g_rem_pass[w % REM_PASS_N];
    p->idx = idx; p->state = state; p->kind = kind; p->el_ms = el; p->rt_ms = rt; p->wait_ms = wait; p->jump_ms = jump;
    p->dropped = dropped;
    __atomic_store_n(&g_rem_pass_w, w + 1u, __ATOMIC_RELEASE);
}
// replay against the game state: route time g_rem_rt follows the clock, but does not run through the next marker
// (g_rem_mk) until the game is in that marker's state; the pad thread owns these (rem_lock), the IO thread only reads
static volatile uint32_t g_rem_rt, g_rem_last_el, g_rem_mk, g_rem_wait, g_rem_wait_el, g_rem_wait_lim;
static volatile uint32_t g_rem_lost, g_rem_lost_ms, g_rem_marks, g_rem_dropped, g_rem_jumped, g_rem_waited;
static uint32_t g_rem_lastsamp;   // index of the last pad sample: markers after it hold nothing back
#define REM_WAIT_MIN_MS 60000u
#define REM_WAIT_MAX_MS 600000u
// the next marker at or after `from` that holds the route (one with a pad sample after it), or g_rem_n
static uint32_t rem_next_mark(uint32_t from)
{
    uint32_t n = g_rem_n;
    for (uint32_t i = from; i < n && i < g_rem_lastsamp; i++) if (rem_is_mark(&g_rem_ev[i])) return i;
    return n;
}
// how long the route waits at marker mk: 3 times the recorded gap to the marker before (or to the start), 60 s..10 min
static uint32_t rem_wait_limit(uint32_t mk)
{
    uint32_t prev = 0;
    for (uint32_t i = mk; i-- > 0;) if (rem_is_mark(&g_rem_ev[i])) { prev = g_rem_ev[i].t_ms; break; }
    uint64_t lim = 3ull * (g_rem_ev[mk].t_ms - prev);
    return lim < REM_WAIT_MIN_MS ? REM_WAIT_MIN_MS : lim > REM_WAIT_MAX_MS ? REM_WAIT_MAX_MS : (uint32_t)lim;
}
// before a recording / a replay (nobody inside the route)
static void rem_rec_prep(void)
{
    rem_gs_reset();
    g_rem_gs_rec = 0; g_rem_marks = 0; g_rem_pass_w = 0;
}
static void rem_play_prep(void)
{
    uint32_t n = g_rem_n, ls = 0;
    for (uint32_t i = 0; i < n; i++) if (!rem_is_mark(&g_rem_ev[i])) ls = i;
    g_rem_lastsamp = ls;
    g_rem_mk = rem_next_mark(0);
    g_rem_rt = 0; g_rem_last_el = 0; g_rem_wait = 0; g_rem_wait_el = 0; g_rem_wait_lim = 0;
    g_rem_lost = 0; g_rem_lost_ms = 0; g_rem_marks = 0; g_rem_dropped = 0; g_rem_jumped = 0; g_rem_waited = 0;
    g_rem_pass_w = 0;
    rem_gs_reset();
}
// a route read from a file: 0 when it can be replayed, else the reason (1 header, 2 another title, 3 count,
// 4 the times go back, 5 the length is shorter than the last event or too long, 6 an event is neither a pad sample
// nor a marker, a marker comes first, has no state, or repeats the state of the marker before it)
static int rem_route_bad(const RemHdr *h, const RemEv *ev, uint32_t got, const char *title)
{
    if (h->magic != REM_MAGIC || !h->n || h->n > REM_MAX) return 1;
    if (strncmp(h->title, title, sizeof(h->title)) != 0 || h->title[sizeof(h->title) - 1]) return 2;
    if (got != h->n) return 3;
    for (uint32_t i = 1; i < got; i++) if (ev[i].t_ms < ev[i - 1u].t_ms) return 4;
    if (h->dur_ms < ev[got - 1u].t_ms || h->dur_ms > REM_MAX_MS) return 5;
    uint32_t last = 0;
    for (uint32_t i = 0; i < got; i++) {
        const RemEv *e = &ev[i];
        if (rem_is_mark(e)) {
            if (!i || !e->pad[1] || e->pad[1] > REM_GS_TOP || e->pad[1] == last) return 6;
            last = e->pad[1];
        } else if (e->pad[0] || e->pad[1]) return 6;
    }
    return 0;
}
// recording: every packet of the read, in order (a press and a release inside one read are two events); a change of
// the game state is a marker BEFORE this read's packets (they were read in the new state)
static void remote_rec(int32_t handle, const PadDataRaw *pkts, int count)
{
    if (handle != REM_POLL) __atomic_add_fetch(&g_rem_hook_reads, 1u, __ATOMIC_RELAXED);
    uint32_t m = rem_enter();
    if (!m) return;
    if (m == 1u && rem_mine(handle)) {
      if (!rem_lock()) __atomic_or_fetch(&g_rem_full, 4u, __ATOMIC_RELEASE);   // this read is lost: said at stop
      else {
        uint64_t el = rem_elapsed_ms();
        if (el > REM_MAX_MS) __atomic_or_fetch(&g_rem_full, 2u, __ATOMIC_RELEASE);
        else {
            uint32_t gs = rem_gs_feed((uint32_t)el, rem_game_flips()), n0 = g_rem_n;
            if (gs != g_rem_gs_rec && n0) {   // (never before the first sample: a marker copies the sample before it)
                if (n0 >= REM_MAX) __atomic_or_fetch(&g_rem_full, 1u, __ATOMIC_RELEASE);
                else {
                    RemEv *k = &g_rem_ev[n0];
                    *k = g_rem_ev[n0 - 1u];
                    k->t_ms = (uint32_t)el; k->pad[0] = (uint8_t)REM_MARK; k->pad[1] = (uint8_t)gs;
                    __atomic_store_n(&g_rem_n, n0 + 1u, __ATOMIC_RELEASE);
                    g_rem_gs_rec = gs;
                    __atomic_add_fetch(&g_rem_marks, 1u, __ATOMIC_RELAXED);
                    rem_pass_put(n0, gs, 0u, (uint32_t)el, (uint32_t)el, 0u, 0u, 0u);
                }
            }
          for (int i = 0; i < count; i++) {
            const PadDataRaw *p = &pkts[i];
            uint32_t n = g_rem_n, t_ms = (uint32_t)el;
            if (n >= REM_MAX) { __atomic_or_fetch(&g_rem_full, 1u, __ATOMIC_RELEASE); break; }
            const RemEv *l = n ? &g_rem_ev[n - 1u] : NULL;   // a marker carries the values of the sample before it
            // every change of the buttons; the sticks and triggers when they moved by 4 or more, at most every 16 ms
            int ch = !l || l->buttons != p->buttons ||
                     (t_ms - l->t_ms >= 16u && (rem_far(l->lx, p->lx) || rem_far(l->ly, p->ly) || rem_far(l->rx, p->rx) ||
                                               rem_far(l->ry, p->ry) || rem_far(l->l2, p->l2) || rem_far(l->r2, p->r2)));
            if (!ch) continue;
            RemEv *e = &g_rem_ev[n];
            e->t_ms = t_ms; e->buttons = p->buttons; e->lx = p->lx; e->ly = p->ly; e->rx = p->rx; e->ry = p->ry;
            e->l2 = p->l2; e->r2 = p->r2; e->pad[0] = e->pad[1] = 0;
            __atomic_store_n(&g_rem_n, n + 1u, __ATOMIC_RELEASE);
          }
        }
        rem_unlock();
      }
    }
    rem_leave();
}
// replay: the route is only read here, by one thread at a time (rem_lock), so the position has one owner and never
// goes back. Each packet moves on through the events that are due, but stops at every change of the buttons, so a
// short press is seen by the game in at least one packet. A game that reads the pad rarely gets the remaining
// changes after the recorded length, one per read, for at most REM_TAIL_MS more; what is still left then is counted
// (g_rem_skipped) and said in the log. Nothing is replaced before the time of the first recorded sample.
// All of this runs on ROUTE time (g_rem_rt), not on the clock. Route time follows the clock, except at a marker:
//  - the route reaches marker k and the game is not in its state: route time STOPS at the marker's time; the game
//    keeps getting the pad as it was there (a 'hold X' recorded across the marker stays held: releasing it would be
//    a new press when the route goes on). When the game enters the state, route time goes on from the marker's time,
//    so what followed the marker in the recording follows the state change by the same offset. The wait has a limit
//    (rem_wait_limit); past it the replay ends (g_rem_lost, the real pad again).
//  - the game is in marker k's state BEFORE the route got there (the loading was shorter this time): route time
//    jumps to the marker's time; the samples it skips are counted (g_rem_dropped), never given late: they were made
//    for the screen before the change, given now they would act on the new one.
#define REM_TAIL_MS 2000u
// Guaranteed: every change of the BUTTONS before a marker the game reached in its time is given to the game in its
// order, in at least one packet. Stick and trigger samples between two reads are superseded by the newest one, as on
// a real pad. A press and its release that are both overdue go to two packets of one read: a game that looks only at
// the newest packet misses it.
// What the replay could not keep of the button changes (third review, 5-7) is counted, never silent: g_rem_skipped - events not given at
// all (the first sample included: position 0 alone does not mean it was given, g_rem_first does); g_rem_late - the
// longest ROUTE time a change reached the game after its recorded moment; g_rem_missed - reads that kept the real pad
// because another thread held the route; g_rem_dropped - samples skipped by a jump to a marker.
// pad samples not given yet (markers are not counted)
static uint32_t rem_left(uint32_t n, uint32_t pos, uint32_t first)
{
    uint32_t c = 0;
    for (uint32_t i = first ? pos + 1u : pos; i < n; i++) if (!rem_is_mark(&g_rem_ev[i])) c++;
    return c;
}
static void remote_play(int32_t handle, PadDataRaw *pkts, int count)
{
    uint32_t m = rem_enter();
    if (!m) return;
    if (m == 2u && rem_mine(handle)) {
      if (!rem_lock()) __atomic_add_fetch(&g_rem_missed, 1u, __ATOMIC_RELEASE);
      else {
        uint64_t el64 = rem_elapsed_ms();
        uint32_t el = el64 > 0xfffffff0ull ? 0xfffffff0u : (uint32_t)el64;
        uint32_t n = g_rem_n, pos = g_rem_pos, dur = g_rem_dur, first = g_rem_first, late = g_rem_late;
        uint32_t mk = g_rem_mk, wait = g_rem_wait, rt = g_rem_rt;
        uint32_t gs = rem_gs_feed(el, rem_game_flips());
        if (!wait) rt += el - g_rem_last_el;
        g_rem_last_el = el;
        int lost = 0;
        if (mk < n && rem_is_mark(&g_rem_ev[mk])) {
            const RemEv *k = &g_rem_ev[mk];
            if (gs == k->pad[1]) {
                if (!wait && rt < k->t_ms) {   // the game got there first: the route jumps to the marker
                    uint32_t dropped = 0;
                    for (uint32_t i = first ? pos + 1u : pos; i < mk; i++) if (!rem_is_mark(&g_rem_ev[i])) dropped++;
                    g_rem_dropped += dropped; g_rem_jumped += k->t_ms - rt; g_rem_marks++;
                    rem_pass_put(mk, gs, 1u, el, k->t_ms, 0u, k->t_ms - rt, dropped);
                    rt = k->t_ms; pos = mk; first = 1u; mk = rem_next_mark(mk + 1u);
                }   // else the route is at the marker or waits there: it is passed below, in order
            } else if (rt >= k->t_ms) {   // the route is at the marker, the game is not in its state: route time stops
                rt = k->t_ms;
                if (!wait) { wait = mk + 1u; g_rem_wait_el = el; g_rem_wait_lim = rem_wait_limit(mk); }
                else if (el - g_rem_wait_el > g_rem_wait_lim) lost = 1;
            }
        }
        if (lost) {
            uint32_t two = 2u;   // the game never reached the marker's state: the real pad from this read on
            __atomic_store_n(&g_rem_skipped, rem_left(n, pos, first), __ATOMIC_RELEASE);
            __atomic_store_n(&g_rem_lost_ms, el - g_rem_wait_el, __ATOMIC_RELEASE);
            __atomic_store_n(&g_rem_lost, mk + 1u, __ATOMIC_RELEASE);
            __atomic_compare_exchange_n(&g_rem_mode, &two, 3u, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
        } else if (!n || pos >= n || rt >= dur + REM_TAIL_MS || (rt >= dur && first && pos + 1u >= n)) {
            uint32_t two = 2u;   // the route is over: the real pad from this read on
            __atomic_store_n(&g_rem_skipped, pos < n ? rem_left(n, pos, first) : 0u, __ATOMIC_RELEASE);
            __atomic_compare_exchange_n(&g_rem_mode, &two, 3u, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
        } else if (rt >= g_rem_ev[0].t_ms) {   // event 0 is a sample (rem_route_bad)
            for (int i = 0; i < count; i++) {
                uint32_t was = pos;
                if (!first) first = 1u;   // the first sample itself, before anything after it
                else {
                    uint32_t held = g_rem_ev[pos].buttons;
                    while (pos + 1u < n && g_rem_ev[pos + 1u].t_ms <= rt) {
                        const RemEv *x = &g_rem_ev[pos + 1u];
                        if (rem_is_mark(x) && pos + 1u < g_rem_lastsamp) {
                            if (gs != x->pad[1]) break;   // not there yet: the route stands at the marker
                            pos++;
                            rem_pass_put(pos, gs, 1u, el, x->t_ms, wait ? el - g_rem_wait_el : 0u, 0u, 0u);
                            if (wait) g_rem_waited += el - g_rem_wait_el;
                            g_rem_marks++; wait = 0u; mk = rem_next_mark(pos + 1u);
                            continue;
                        }
                        pos++;
                        if (x->buttons != held) break;
                    }
                }
                const RemEv *e = &g_rem_ev[pos];
                int fresh = (pos != was && !rem_is_mark(e)) || (i == 0 && g_rem_first == 0u);   // the first packet to show the sample
                if (fresh && rt - e->t_ms > late) late = rt - e->t_ms;
                pkts[i].buttons = e->buttons; pkts[i].lx = e->lx; pkts[i].ly = e->ly; pkts[i].rx = e->rx; pkts[i].ry = e->ry;
                pkts[i].l2 = e->l2; pkts[i].r2 = e->r2;
            }
            __atomic_store_n(&g_rem_late, late, __ATOMIC_RELEASE);
        }
        __atomic_store_n(&g_rem_pos, pos, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_first, first, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_mk, mk, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_wait, wait, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_rt, rt, __ATOMIC_RELEASE);
        rem_unlock();
      }
    }
    rem_leave();
}
/* end remote pad core */
#include "autopilot.h"
#define REM_MODE_AUTO 4u
static ApState g_ap;                               // IO thread only
static uint32_t g_ap_cls, g_ap_cls_ms;             // IO thread only: the class and when it last changed
static volatile uint32_t g_ap_btn;                 // the pad mask held until g_ap_until (process time, us)
static volatile uint64_t g_ap_until;
static int g_ap_once;                              // IO thread only: mode 4 is one `tap` (a single press), not the autopilot
// autopilot: while a tap is held the game's reads get that button alone (sticks stay real); else the real pad
static void remote_auto(PadDataRaw *pkts, int count)
{
    if (__atomic_load_n(&g_rem_mode, __ATOMIC_ACQUIRE) != REM_MODE_AUTO) return;
    if (sceKernelGetProcessTime() >= __atomic_load_n(&g_ap_until, __ATOMIC_ACQUIRE)) return;
    uint32_t b = __atomic_load_n(&g_ap_btn, __ATOMIC_ACQUIRE);
    for (int i = 0; i < count; i++) pkts[i].buttons = b;
}
static uint32_t rem_game_flips(void)   // the game's own flips: a 32-bit counter the flip hooks bump, read without a lock
{
    return __atomic_load_n(&g_flips, __ATOMIC_RELAXED) + __atomic_load_n(&g_vo_submit_flips, __ATOMIC_RELAXED);
}
static uint32_t g_rem_pass_r, g_rem_wait_said;   // IO thread only: marker lines printed; the wait already said
static const char *rem_gs_name(uint32_t s)
{
    static const char *const nm[REM_GS_TOP + 1u] = { "unknown", "stalled, under 10 fps", "slow, about 24 fps", "about 30 fps",
                                                     "about 60 fps" };
    return s <= REM_GS_TOP ? nm[s] : "?";
}
static uint32_t rem_mark_no(uint32_t idx)   // 1-based number of the marker at event idx
{
    uint32_t c = 0;
    for (uint32_t i = 0; i <= idx && i < g_rem_n; i++) if (rem_is_mark(&g_rem_ev[i])) c++;
    return c;
}
// the marker lines the pad reads left (rem_pass_put), one per marker, in order
static void rem_pass_log(void)
{
    uint32_t w = __atomic_load_n(&g_rem_pass_w, __ATOMIC_ACQUIRE);
    while (g_rem_pass_r != w) {
        if (w - g_rem_pass_r > REM_PASS_N) {
            lg("REMOTE: %u marker lines were overwritten before the IO thread printed them\n", w - g_rem_pass_r - REM_PASS_N);
            g_rem_pass_r = w - REM_PASS_N;
        }
        RemPass p = g_rem_pass[g_rem_pass_r % REM_PASS_N];
        w = __atomic_load_n(&g_rem_pass_w, __ATOMIC_ACQUIRE);
        if (w - g_rem_pass_r > REM_PASS_N) continue;   // overwritten while copied: counted above on the next turn
        g_rem_pass_r++;
        uint32_t no = rem_mark_no(p.idx);
        if (!p.kind)
            lg("REMOTE: marker %u at %u ms: the game is now in state %u (%s)\n", no, p.rt_ms, p.state, rem_gs_name(p.state));
        else if (p.jump_ms)
            lg("REMOTE: marker %u (state %u, %s) passed at route %u ms: the game came %u ms EARLY, the route jumped "
               "(%u pad samples dropped)\n", no, p.state, rem_gs_name(p.state), p.rt_ms, p.jump_ms, p.dropped);
        else if (p.wait_ms)
            lg("REMOTE: marker %u (state %u, %s) passed at route %u ms: the route WAITED %u ms for the game\n", no, p.state,
               rem_gs_name(p.state), p.rt_ms, p.wait_ms);
        else lg("REMOTE: marker %u (state %u, %s) passed at route %u ms: on time\n", no, p.state, rem_gs_name(p.state), p.rt_ms);
    }
}
static uint64_t g_rem_poll_t, g_rem_hook_t;     // IO thread only
static uint32_t g_rem_seen, g_rem_reads_prev, g_rem_full_said, g_rem_stuck;
static const char *g_rem_rep_how;   // a replay has ended and its report is owed: printed ONCE, when no pad read is inside
static uint32_t g_rem_rep_wait;
static uint32_t g_rem_pend, g_rem_pend_ms, g_rem_pend_over;   // a recording waits to be written (a pad read was still inside at stop)
int32_t sceSystemServiceLoadExec(const char *path, char *const argv[]);

// IO thread: leave the mode and wait until no pad read is inside. 0 = a read is stuck inside (nothing is changed).
static int rem_quiesce(void)
{
    __atomic_store_n(&g_rem_mode, 0u, __ATOMIC_SEQ_CST);
    for (int i = 0; i < 200; i++) {
        if (!__atomic_load_n(&g_rem_in, __ATOMIC_SEQ_CST) && !__atomic_load_n(&g_rem_wr, __ATOMIC_SEQ_CST)) return 1;
        sceKernelUsleep(1000);
    }
    return 0;
}
// 1 the command file is there, 0 it is proven absent, -1 not known (an error that is not 'no such file')
static int rem_cmd_state(void)
{
    OrbisKernelStat st;
    int r = sceKernelStat(LOG_DIR "/remote.txt", &st);
    return r == 0 ? 1 : r == (int)0x80020002 ? 0 : -1;
}
// the recording is complete and nobody can change it: write it whole under another name, then replace the old route
static void rem_save(uint32_t el_ms, int over)
{
    char path[96], tmp[104];
    snprintf(path, sizeof(path), LOG_DIR "/route-%s.bin", g_title_id);
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    RemHdr h;
    memset(&h, 0, sizeof(h));
    uint32_t n = g_rem_n;
    h.magic = REM_MAGIC; h.n = n; h.dur_ms = el_ms;
    if (n && h.dur_ms < g_rem_ev[n - 1u].t_ms) h.dur_ms = g_rem_ev[n - 1u].t_ms;
    h.flags = __atomic_load_n(&g_rem_full, __ATOMIC_ACQUIRE);
    if (over) h.flags |= 2u;   // stopped after the limit, whenever the last read was
    snprintf(h.title, sizeof(h.title), "%s", g_title_id);
    int ok = 0;
    FILE *o = n ? fopen(tmp, "wb") : NULL;
    if (o) {
        ok = fwrite(&h, sizeof(h), 1, o) == 1 && fwrite(g_rem_ev, sizeof(RemEv), n, o) == n && fflush(o) == 0;
        if (fclose(o) != 0) ok = 0;
        if (ok && rename(tmp, path) != 0) ok = 0;
        if (!ok) sceKernelUnlink(tmp);
    }
    lg("REMOTE: recording stopped: %u events, %u ms -> %s (%s%s)\n", n, h.dur_ms, path,
       ok ? "written" : n ? "WRITE FAILED, the earlier route is kept" : "NOTHING RECORDED, the earlier route is kept",
       (h.flags & 1u) ? ", CUT SHORT: the buffer filled up" : (h.flags & 2u) ? ", CUT SHORT: two hours" :
       (h.flags & 4u) ? ", EVENTS LOST: a pad read could not be recorded" : "");
    if (ok) lg("REMOTE: the route has %u game-state markers (state now %u, %s)%s\n", g_rem_marks, g_rem_gs, rem_gs_name(g_rem_gs),
               g_rem_marks ? "" : ": a replay of it runs on the clock alone");
}
// the replay is over (mode already 0 or 3 -> 0): say how it went
static void rem_report(const char *how)
{
    uint32_t lost = __atomic_load_n(&g_rem_skipped, __ATOMIC_ACQUIRE), late = __atomic_load_n(&g_rem_late, __ATOMIC_ACQUIRE);
    uint32_t missed = __atomic_load_n(&g_rem_missed, __ATOMIC_ACQUIRE), at = __atomic_load_n(&g_rem_lost, __ATOMIC_ACQUIRE);
    char lbuf[48];
    rem_pass_log();   // the markers passed before the end, first
    if (at && at <= g_rem_n) {   // the game never reached the state of a marker in time
        uint32_t idx = at - 1u, st = g_rem_ev[idx].pad[1], gs = g_rem_gs, f = g_rem_gs_fps10, no = rem_mark_no(idx);
        lg("REMOTE: replay LOST THE GAME at marker %u (event %u, route %u ms): state %u (%s) did not come in %u s, the game "
           "stayed in state %u (%s, last window %u.%u fps); the real pad again\n", no, idx, g_rem_ev[idx].t_ms, st, rem_gs_name(st),
           g_rem_lost_ms / 1000u, gs, rem_gs_name(gs), f / 10u, f % 10u);
        snprintf(lbuf, sizeof(lbuf), "LOST THE GAME at marker %u", no);
        how = lbuf;
    }
    lg("REMOTE: route played to the end (%u events, %u ms, %s): the real pad again\n", g_rem_n, g_rem_dur, how);
    if (g_rem_marks)
        lg("REMOTE: %u game-state markers passed: the route waited %u ms for the game in all, jumped %u ms in all (%u pad "
           "samples dropped by the jumps)\n", g_rem_marks, g_rem_waited, g_rem_jumped, g_rem_dropped);
    if (lost) lg("REMOTE: %u events of the route were NOT delivered: %s\n", lost,
                 at ? "they come after the marker the game never reached" : "the game read the pad too rarely");
    if (late > 50u) lg("REMOTE: the replay was SHIFTED: a change reached the game up to %u ms of route time after its recorded time\n", late);
    if (missed) lg("REMOTE: %u pad reads kept the REAL pad during the replay (another thread held the route)\n", missed);
}
static void ap_end(void)
{
    __atomic_store_n(&g_ap_until, 0ull, __ATOMIC_RELEASE);
    g_ap_once = 0;
    uint32_t four = REM_MODE_AUTO;
    __atomic_compare_exchange_n(&g_rem_mode, &four, 0u, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
}
// IO thread, every 500 ms in mode 4: the game state from the flip rate (rem_gs_feed: no pad read is inside the
// route in mode 4), one ap_step, a tap handed to the pad reads
static void ap_io_tick(uint64_t now)
{
    if (__atomic_load_n(&g_rem_mode, __ATOMIC_SEQ_CST) != REM_MODE_AUTO) return;
    if (g_ap_once) {   // `tap`: the press is over once its hold time has passed; no autopilot step
        if (now >= __atomic_load_n(&g_ap_until, __ATOMIC_ACQUIRE)) { ap_end(); lg("REMOTE: tap done\n"); }
        return;
    }
    uint64_t el64 = rem_elapsed_ms();
    uint32_t el = el64 > 0xfffffff0ull ? 0xfffffff0u : (uint32_t)el64;
    uint32_t cls = rem_gs_feed(el, rem_game_flips());
    if (cls != g_ap_cls) { g_ap_cls = cls; g_ap_cls_ms = el; }
    ApOut o = ap_step(&g_ap, el, cls, (int)__atomic_load_n(&g_ap_fg_on, __ATOMIC_ACQUIRE), el - g_ap_cls_ms);
    if (o.btn != AP_BTN_NONE) {
        __atomic_store_n(&g_ap_btn, o.btn == AP_BTN_OPTIONS ? AP_PAD_OPTIONS : AP_PAD_CROSS, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ap_until, now + AP_PRESS_MS * 1000ull, __ATOMIC_RELEASE);
        if (ap_tap_logged(g_ap.taps)) lg("AUTOPILOT: tap %s t=%u\n", o.btn == AP_BTN_OPTIONS ? "options" : "cross", el / 1000u);
    }
    if (o.state == AP_GAMEPLAY) { ap_end(); lg("AUTOPILOT: gameplay t=%u class=%u fg=%d\n", el / 1000u, cls, (int)__atomic_load_n(&g_ap_fg_on, __ATOMIC_ACQUIRE)); }
    else if (o.state == AP_GIVEUP) { ap_end(); lg("AUTOPILOT: giveup t=%u class=%u\n", el / 1000u, cls); }
}
static void shot_io_tick(uint64_t now); static void shot_handle_cmd(const char *arg, uint64_t now); static void shot_on_quit(void);
static void remote_io_tick(uint64_t now) { shot_io_tick(now);   // IO thread, twice a second
    if (now - g_rem_poll_t < 500000u) return;
    g_rem_poll_t = now;
    uint32_t reads = __atomic_load_n(&g_rem_hook_reads, __ATOMIC_RELAXED);
    if (reads != g_rem_reads_prev) { g_rem_reads_prev = reads; g_rem_hook_t = now; }
    int hooked = g_rem_hook_t && now - g_rem_hook_t < 5000000u;   // the game read the pad through our hooks lately
    if (!g_rem_seen) {
        // a command file that is already there was meant for an earlier run; while it cannot be removed, remote
        // control stays off (it would be read as a new command at the next tick)
        int stale = rem_cmd_state();   // 'cannot tell' is not 'absent': the old command could be obeyed later
        if (stale != 0 && sceKernelUnlink(LOG_DIR "/remote.txt") != 0 && rem_cmd_state() != 0) {
            if (!g_rem_stuck) { g_rem_stuck = 1; lg("REMOTE: an old command file cannot be checked or removed: remote control stays off\n"); }
            return;
        }
        g_rem_seen = 1;
        {   // one-shot line the harness waits for: written at once, not through the 32-slot queue that can drop it
            char db[384];
            snprintf(db, sizeof(db), "REMOTE: dev build, remote control on for %s%s\n", g_title_id, stale ? " (a command left from before this start was removed unread)" : "");
            lg_write(db);
        }
        return;
    }
    rem_pass_log();   // one line per marker recorded or passed
    {
        uint32_t three = 3u;
        if (__atomic_compare_exchange_n(&g_rem_mode, &three, 0u, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST))
            g_rem_rep_how = "ended by a pad read";
    }
    // Every way a replay ends (a pad read, the clock, a stop) only says HOW; the totals are taken and printed here,
    // once, after the last pad read has left - or after 10 s with a note that they may be one read short.
    if (g_rem_rep_how) {
        int idle = !__atomic_load_n(&g_rem_in, __ATOMIC_SEQ_CST) && !__atomic_load_n(&g_rem_wr, __ATOMIC_SEQ_CST);
        if (idle || ++g_rem_rep_wait > 20u) {
            __atomic_store_n(&g_rem_skipped, g_rem_pos < g_rem_n ? rem_left(g_rem_n, g_rem_pos, g_rem_first) : 0u, __ATOMIC_RELEASE);
            rem_report(g_rem_rep_how);
            if (!idle) lg("REMOTE: a pad read was still inside the route: the totals above may be one read short\n");
            g_rem_rep_how = NULL; g_rem_rep_wait = 0;
        }
    }
    if (g_rem_pend) {   // a stop found a pad read inside: the route is written as soon as that read has left
        if (!__atomic_load_n(&g_rem_in, __ATOMIC_SEQ_CST) && !__atomic_load_n(&g_rem_wr, __ATOMIC_SEQ_CST)) {
            g_rem_pend = 0;
            rem_save(g_rem_pend_ms, (int)g_rem_pend_over);
        } else if (++g_rem_pend > 20u) {
            g_rem_pend = 0;
            lg("REMOTE: recording LOST: a pad read never left the route (10 s), nothing written\n");
        }
    }
    if (__atomic_load_n(&g_rem_mode, __ATOMIC_SEQ_CST) == 2u) {
        // Route time as the last pad read left it, carried on by the clock (a wait at a marker does not run). When the
        // game stopped reading the pad no read ends the route: the clock does - after the recorded length, or after
        // the wait limit at the next marker (route time cannot run through it). The pad thread's fields are read
        // without its lock: they move by one read at most, the 1 s of slack covers that.
        uint64_t el = rem_elapsed_ms();
        uint32_t mk = g_rem_mk, n = g_rem_n, rt = g_rem_rt, last = g_rem_last_el, w = g_rem_wait;
        uint64_t proj = w ? rt : (uint64_t)rt + (el > last ? el - last : 0u);
        const char *how = NULL;
        if (mk < n && proj >= g_rem_ev[mk].t_ms) {
            uint32_t mt = g_rem_ev[mk].t_ms;
            uint64_t reach = w ? (uint64_t)g_rem_wait_el : (uint64_t)last + (mt > rt ? mt - rt : 0u);
            uint32_t lim = w ? g_rem_wait_lim : rem_wait_limit(mk);
            if (el > reach + lim + 1000u) {
                __atomic_store_n(&g_rem_lost_ms, (uint32_t)(el - reach), __ATOMIC_RELEASE);
                __atomic_store_n(&g_rem_lost, mk + 1u, __ATOMIC_RELEASE);
                how = "ended by the clock at a marker: the game stopped reading the pad";
            }
        } else if (proj > (uint64_t)g_rem_dur + REM_TAIL_MS + 1000u) how = "ended by the clock: the game stopped reading the pad";
        if (how) {
            rem_quiesce();   // the mode is left whether or not a read is still inside; the report waits for it above
            g_rem_rep_how = how;
        } else if (w && w != g_rem_wait_said && w <= n) {
            uint32_t st = g_rem_ev[w - 1u].pad[1], gs = g_rem_gs, f = g_rem_gs_fps10;
            lg("REMOTE: the route waits at marker %u (route %u ms) for state %u (%s); the game is in state %u (%s, %u.%u fps); "
               "at most %u s\n", rem_mark_no(w - 1u), g_rem_ev[w - 1u].t_ms, st, rem_gs_name(st), gs, rem_gs_name(gs), f / 10u, f % 10u,
               g_rem_wait_lim / 1000u);
        }
        g_rem_wait_said = w;
    }
    ap_io_tick(now);
    uint32_t mode = __atomic_load_n(&g_rem_mode, __ATOMIC_SEQ_CST);
    uint32_t full = __atomic_load_n(&g_rem_full, __ATOMIC_ACQUIRE);
    if (mode == 1u && full && !g_rem_full_said) {
        g_rem_full_said = 1;
        lg("REMOTE: recording DAMAGED: %s; send stop\n", (full & 1u) ? "the buffer is full" : (full & 2u) ? "longer than two hours" : "a pad read was lost (two readers)");
    }
    FILE *f = fopen(LOG_DIR "/remote.txt", "r");
    if (!f) return;
    char cmd[80];
    memset(cmd, 0, sizeof(cmd));
    if (!fgets(cmd, sizeof(cmd), f)) cmd[0] = 0;
    fclose(f);
    if (sceKernelUnlink(LOG_DIR "/remote.txt") != 0) {   // it would be read again every tick: not obeyed even once
        g_rem_seen = 0; g_rem_stuck = 1;
        lg("REMOTE: the command file cannot be removed: not obeyed, remote control off until it is gone\n");
        return;
    }
    g_rem_stuck = 0;
    char *arg = cmd + strlen(cmd);
    for (char *c = cmd; *c; c++) {
        if (*c == '\r' || *c == '\n') { *c = 0; break; }
        if (*c == ' ' && arg > c) { *c = 0; arg = c + 1; }
    }
    if (!strcmp(cmd, "shot")) { shot_handle_cmd(arg, now); return; } else if (strcmp(arg, g_title_id) != 0) { lg("REMOTE: '%s' is for '%s', not for this game: not obeyed\n", cmd, arg); return; }
    if (g_rem_pend) { lg("REMOTE: '%s' ignored: a recording is still being written\n", cmd); return; }
    if (g_rem_rep_how) { lg("REMOTE: '%s' ignored: the last replay is still being closed\n", cmd); return; }
    char path[96];
    snprintf(path, sizeof(path), LOG_DIR "/route-%s.bin", g_title_id);
    if (!strcmp(cmd, "rec")) {
        if (mode) { lg("REMOTE: rec ignored (busy, mode %u)\n", mode); return; }
        if (!rem_quiesce()) { lg("REMOTE: rec ignored (a pad read is stuck inside)\n"); return; }
        g_rem_full_said = 0;
        __atomic_store_n(&g_rem_full, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_n, 0u, __ATOMIC_RELEASE);
        rem_rec_prep();   // game state unknown, no marker yet
        g_rem_pass_r = 0; g_rem_wait_said = 0;
        __atomic_store_n(&g_rem_handle, hooked ? REM_ANY : REM_POLL, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_t0, now, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_mode, 1u, __ATOMIC_SEQ_CST);
        lg("REMOTE: recording the pad (up to %u events, source: %s)\n", REM_MAX, hooked ? "the game's reads" : "the plugin's poll");
    } else if (!strcmp(cmd, "stop")) {
        uint64_t el = rem_elapsed_ms();
        uint32_t el_ms = el > REM_MAX_MS ? REM_MAX_MS : (uint32_t)el;
        int quiet = rem_quiesce();   // the mode is left either way: no new read enters the route
        if (mode == 1u) {
            rem_pass_log();
            if (quiet) rem_save(el_ms, el > REM_MAX_MS);
            else {   // the recording is kept and written by a later tick, when the read that is inside has left
                g_rem_pend = 1; g_rem_pend_ms = el_ms; g_rem_pend_over = el > REM_MAX_MS;
                lg("REMOTE: stop: a pad read is still inside, the route is written as soon as it leaves\n");
            }
        } else if (mode == 2u || mode == 3u) {
            g_rem_rep_how = "stopped by a command";
        } else if (mode == REM_MODE_AUTO) {
            ap_end();
            lg("REMOTE: stop: autopilot stopped (t=%u)\n", (uint32_t)(el / 1000u));
        } else lg("REMOTE: stop (mode was %u)\n", mode);
    } else if (!strcmp(cmd, "play")) {
        if (mode) { lg("REMOTE: play ignored (busy, mode %u)\n", mode); return; }
        if (!hooked) { lg("REMOTE: play ignored: the game's pad reads do not pass through the plugin here, a route cannot reach the game\n"); return; }
        if (!rem_quiesce()) { lg("REMOTE: play ignored (a pad read is stuck inside)\n"); return; }
        RemHdr h;
        memset(&h, 0, sizeof(h));
        uint32_t got = 0;
        FILE *i = fopen(path, "rb");
        if (i && fread(&h, sizeof(h), 1, i) == 1 && h.magic == REM_MAGIC && h.n && h.n <= REM_MAX)
            got = (uint32_t)fread(g_rem_ev, sizeof(RemEv), h.n, i);
        if (i) fclose(i);
        if (i && h.magic == REM_MAGIC_OLD) {
            __atomic_store_n(&g_rem_n, 0u, __ATOMIC_RELEASE);
            lg("REMOTE: play: %s is an older route (PAD2, bound to the clock, no game-state markers): not played, record it again\n", path);
            return;
        }
        int bad = i ? rem_route_bad(&h, g_rem_ev, got, g_title_id) : 1;
        if (bad) { __atomic_store_n(&g_rem_n, 0u, __ATOMIC_RELEASE); lg("REMOTE: play: no usable %s (reason %d)\n", path, i ? bad : 0); return; }
        __atomic_store_n(&g_rem_pos, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_skipped, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_first, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_late, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_missed, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_n, got, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_dur, h.dur_ms, __ATOMIC_RELEASE);
        rem_play_prep();   // route time 0, the first marker, game state unknown
        g_rem_pass_r = 0; g_rem_wait_said = 0;
        __atomic_store_n(&g_rem_handle, REM_ANY, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_t0, now, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_mode, 2u, __ATOMIC_SEQ_CST);
        lg("REMOTE: playing %s: %u events, %u ms%s\n", path, got, h.dur_ms, h.flags ? " (the recording was cut short)" : "");
        {
            uint32_t nm = 0;
            for (uint32_t k = 0; k < got; k++) if (rem_is_mark(&g_rem_ev[k])) nm++;
            lg("REMOTE: the route has %u game-state markers: its time stops at each one until the game is in the recorded "
               "state%s\n", nm, nm ? "" : " (none: the replay runs on the clock alone)");
        }
    } else if (!strcmp(cmd, "tap")) {   // one Cross press (AP_PRESS_MS) through the autopilot's pad path, then back to the real pad
        if (mode) { lg("REMOTE: tap ignored (busy, mode %u)\n", mode); return; }
        if (!hooked) { lg("REMOTE: tap ignored: the game's pad reads do not pass through the plugin here, a tap cannot reach the game\n"); return; }
        g_ap_once = 1;
        __atomic_store_n(&g_ap_btn, AP_PAD_CROSS, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ap_until, now + AP_PRESS_MS * 1000ull, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_mode, REM_MODE_AUTO, __ATOMIC_SEQ_CST);
        lg("REMOTE: tap started (Cross, %u ms)\n", (unsigned)AP_PRESS_MS);
    } else if (!strcmp(cmd, "auto")) {
        if (mode) { lg("REMOTE: auto ignored (busy, mode %u)\n", mode); return; }
        if (!hooked) { lg("REMOTE: auto ignored: the game's pad reads do not pass through the plugin here, a tap cannot reach the game\n"); return; }
        memset(&g_ap, 0, sizeof(g_ap));
        g_ap_once = 0;
        g_ap_cls = 0; g_ap_cls_ms = 0;
        __atomic_store_n(&g_ap_until, 0ull, __ATOMIC_RELEASE);
        rem_gs_reset();
        __atomic_store_n(&g_rem_t0, now, __ATOMIC_RELEASE);
        __atomic_store_n(&g_rem_mode, REM_MODE_AUTO, __ATOMIC_SEQ_CST);
        lg("AUTOPILOT: start title=%s\n", g_title_id);
    } else if (!strcmp(cmd, "quit")) { shot_on_quit();
        if (mode == REM_MODE_AUTO) ap_end();
        if (mode == 1u) lg("REMOTE: quit during a recording: the recording is DROPPED (send stop first to keep it)\n");
        lg("REMOTE: quit: closing the game\n");
        lg_drain();
        if (g_log) fflush(g_log);
        sceSystemServiceLoadExec("exit", NULL);
    } else lg("REMOTE: unknown command '%s'\n", cmd);
}
#define REM_REC(handle, pkts, count) remote_rec((handle), (pkts), (count))
#define REM_PLAY(handle, pkts, count) remote_play((handle), (pkts), (count))
#define REM_AUTO(pkts, count) remote_auto((pkts), (count))
#else
#define REM_REC(handle, pkts, count) ((void)(handle))
#define REM_PLAY(handle, pkts, count) ((void)(handle))
#define REM_AUTO(pkts, count) ((void)(pkts))
#define REM_POLL 0
#endif

#define PAD_L3       0x0002u
#define PAD_R3       0x0004u
#define PAD_OPTIONS  0x0008u
#define PAD_UP       0x0010u
#define PAD_RIGHT    0x0020u
#define PAD_DOWN     0x0040u
#define PAD_LEFT     0x0080u
#define PAD_TRIANGLE 0x1000u
#define PAD_CIRCLE   0x2000u
#define PAD_CROSS    0x4000u
#define PAD_SQUARE   0x8000u

static uint64_t g_combo_t = 0, g_pad_last_ts = 0, g_pad_rep_t = 0, g_pad_swallow_until = 0;
static uint32_t g_pad_prev_nav = 0, g_pad_last_raw = 0;
static int g_combo_fired = 0;
static volatile int g_in_pad_tid[HOOK_GUARD_SLOTS];
static volatile uint32_t g_pad_calls[4];

static void pad_swallow(PadDataRaw *pkts, int count)
{
    for (int i = 0; i < count; i++) {
        pkts[i].buttons = 0;
        pkts[i].lx = 0x80; pkts[i].ly = 0x80;
        pkts[i].rx = 0x80; pkts[i].ry = 0x80;
        pkts[i].l2 = 0;    pkts[i].r2 = 0;
    }
}

static void menu_adjust_row(fg_config_t *c, int row, int dir)
{
    switch (row) {
    case OPT_ROW_FG:
        c->framegen = !c->framegen;
        if (c->framegen && g_detected_60fps && c->fps_lock != 30) c->fps_lock = 30;
        if (c->framegen && g_detected_60fps) g_auto_route = 0;   // BETAFIX5: FG on a 60 fps game, asked in game
        break;
    case OPT_ROW_MODE: c->preset = (c->preset + (dir > 0 ? 1 : 2)) % 3; break;
    case OPT_ROW_SHARP: c->sharpness += dir * 5; if (c->sharpness < 0) c->sharpness = 0; if (c->sharpness > 100) c->sharpness = 100; break;
    case OPT_ROW_AA: c->upscale = (c->upscale + (dir > 0 ? 1 : 2)) % 3; break;
    case OPT_ROW_COUNTER: c->overlay = (c->overlay + (dir > 0 ? 1 : 8)) % 9; break;
    case OPT_ROW_GV: c->game_vectors = !c->game_vectors; break;
    case OPT_ROW_HUD: c->hud_protect = (c->hud_protect + (dir > 0 ? 1 : 2)) % 3; break;
    case OPT_ROW_LOCK: {
        static const int locks[4] = { 0, 20, 30, 60 };
        int idx = 0;
        for (int i = 0; i < 4; i++) if (locks[i] == c->fps_lock) idx = i;
        idx = (idx + (dir > 0 ? 1 : 3)) & 3;
        c->fps_lock = locks[idx];
        break;
    }
    case OPT_ROW_FORCE:   // FORCEFG: FG on a native 60 fps game, paced to 30 (the player's lock path: forcefg_sync in
        c->force_fg = !c->force_fg;   // cfg_apply_live sets it and gives the player's lock and route back on Off)
        break;
    case OPT_ROW_B30: c->below30 = !c->below30; break;
    case OPT_ROW_SHQ: c->shallow_queue = !c->shallow_queue; break;
    case OPT_ROW_OPACITY: c->menu_opacity += dir * 5; if (c->menu_opacity < 20) c->menu_opacity = 20; if (c->menu_opacity > 100) c->menu_opacity = 100; break;
    default: break;
    }
}

static void pad_menu_real(PadDataRaw *pkts, int count)
{
    if (!pkts || count < 1) return;
    PadDataRaw *latest = &pkts[count - 1];
    uint32_t raw_btn = latest->buttons;
    const uint32_t combo = menu_combo_sanitize(g_cfg.menu_combo);   // buttons held together (table only, default L3+R3)
    uint64_t now = sceKernelGetProcessTime();

    if (latest->timestamp && latest->timestamp == g_pad_last_ts && raw_btn == g_pad_last_raw) {
        if (g_menu_open || now < g_pad_swallow_until) pad_swallow(pkts, count);
        return;
    }
    g_pad_last_ts = latest->timestamp;
    g_pad_last_raw = raw_btn;
    { static uint32_t tile_prev; uint32_t te = raw_btn & ~tile_prev; tile_prev = raw_btn;
      if (!g_menu_open && (raw_btn & PAD_L3) && (te & (PAD_RIGHT | PAD_LEFT))) tile_hotkey((te & PAD_RIGHT) ? 1 : -1); }

    if (!g_menu_open) {
        if (now < g_pad_swallow_until) {
            if ((raw_btn & 0xFFFFu) == 0) g_pad_swallow_until = 0;
            else { pad_swallow(pkts, count); return; }
        }
        // Canvas mode: open the menu only when pass 15, display format, and overlay memory can actually draw it.
        if ((raw_btn & combo) == combo && (!g_canvas_mode || cv_osd_pipeline_ok())) {
            if (g_canvas_mode && __atomic_load_n(&g_vov_state, __ATOMIC_ACQUIRE) == 0)
                __atomic_store_n(&g_vov_req, 1, __ATOMIC_RELEASE);
            uint64_t hold_us = (uint64_t)(g_cfg.menu_hold_ms >= 500 ? g_cfg.menu_hold_ms : 3000) * 1000ull;
            if (!g_combo_t) g_combo_t = now;
            else if (!g_combo_fired && now > g_combo_t && now - g_combo_t >= hold_us) {
                if (g_canvas_mode) {
                    int waiting = 0;
                    if (!cv_menu_can_open(&waiting)) {
                        if (!waiting) g_combo_fired = 1;
                        return;
                    }
                }
                g_combo_fired = 1;
                g_menu_edit = g_cfg;
                g_menu_edit.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30
                if (g_reg_deferred) { g_menu_edit.reg_mode = g_user_reg_mode; g_menu_edit.shave_mode = g_user_shave_mode; }
                g_menu_sel = 0;
                snprintf(g_osd_toast, sizeof(g_osd_toast), "MENU OPEN");
                g_menu_open = 1;
                g_pad_prev_nav = raw_btn;
                g_pad_rep_t = now;
                pad_swallow(pkts, count);
                char cname[32]; menu_combo_name(combo, cname, sizeof(cname));
                lg("menu opened (%s held %d ms)\n", cname, g_cfg.menu_hold_ms);
            }
        } else {
            g_combo_t = 0;
            g_combo_fired = 0;
        }
        return;
    }

    if (g_canvas_mode && (!cv_osd_pipeline_ok() || __atomic_load_n(&g_vov_state, __ATOMIC_ACQUIRE) != 1)) {
        g_menu_open = 0;
        return;
    }

    pad_swallow(pkts, count);

    if ((raw_btn & combo) != combo) g_combo_fired = 0;

    uint32_t nav_btn = raw_btn;
    if (latest->ly < 0x38) nav_btn |= PAD_UP;
    if (latest->ly > 0xC8) nav_btn |= PAD_DOWN;
    if (latest->lx < 0x38) nav_btn |= PAD_LEFT;
    if (latest->lx > 0xC8) nav_btn |= PAD_RIGHT;

    uint32_t edge = nav_btn & ~g_pad_prev_nav;
    uint32_t dpad_held = nav_btn & (PAD_UP | PAD_DOWN | PAD_LEFT | PAD_RIGHT);
    if (edge & (PAD_UP | PAD_DOWN | PAD_LEFT | PAD_RIGHT)) {
        g_pad_rep_t = now + 400000ull;
    } else if (dpad_held && now >= g_pad_rep_t) {
        edge |= dpad_held;
        g_pad_rep_t = now + 120000ull;
    }
    g_pad_prev_nav = nav_btn;

    if ((edge & (PAD_CIRCLE | PAD_OPTIONS)) || (!g_combo_fired && (raw_btn & combo) == combo)) {
        g_menu_open = 0;
        g_combo_fired = 1;
        g_combo_t = now;
        g_pad_swallow_until = now + 300000ull;
        snprintf(g_osd_toast, sizeof(g_osd_toast), "FG:%s AA:%d RCAS:%d%%",
                 g_cfg.framegen ? (g_cfg.preset == 1 ? "F60" : g_cfg.preset == 2 ? "SHARP" : "2X") : "OFF", g_cfg.upscale, g_cfg.sharpness);
        g_osd_toast_until = now + 1500000ull;
        lg("menu closed (pad wrapper calls: state %u read %u stateExt %u readExt %u)\n", g_pad_calls[0], g_pad_calls[1], g_pad_calls[2], g_pad_calls[3]);
        return;
    }
    // g_menu_sel walks the visible rows only (opt_menu_rows: of the MENU_NROWS rows, those that apply to the current
    // settings); Left/Right change the row it points at, and the selection stays on that row when others appear or hide.
    int vis[OPT_ROW_N], nvis = opt_menu_rows_cv(g_menu_edit.framegen, g_menu_edit.preset, g_menu_edit.fps_lock, g_canvas_mode, vis);
    if (g_menu_sel >= nvis) g_menu_sel = nvis ? nvis - 1 : 0;
    if (edge & PAD_UP)   g_menu_sel = (g_menu_sel + nvis - 1) % nvis; // NOLINT(clang-analyzer-core.DivideZero): false positive: opt_menu_rows always lists the 6 rows that are visible in every mode, so nvis >= 6
    if (edge & PAD_DOWN) g_menu_sel = (g_menu_sel + 1) % nvis; // NOLINT(clang-analyzer-core.DivideZero): false positive: opt_menu_rows always lists the 6 rows that are visible in every mode, so nvis >= 6
    if (edge & (PAD_LEFT | PAD_RIGHT)) {
        int dir = (edge & PAD_RIGHT) ? 1 : -1;
        int row = vis[g_menu_sel];
        menu_adjust_row(&g_menu_edit, row, dir);
        { fg_config_t e = g_menu_edit; cfg_slim(&e); g_menu_edit = e; }   // SLIM: the menu shows what is applied, not a value the plugin drops (second review, B)
        nvis = opt_menu_rows_cv(g_menu_edit.framegen, g_menu_edit.preset, g_menu_edit.fps_lock, g_canvas_mode, vis);
        int at = opt_menu_index_of(vis, nvis, row);
        if (at >= 0) g_menu_sel = at; else if (g_menu_sel >= nvis) g_menu_sel = nvis - 1;
        cfg_apply_live(&g_menu_edit, NULL);
        g_menu_edit.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30
        snprintf(g_osd_toast, sizeof(g_osd_toast), "LIVE ([/\\] SAVE)");
    }
    if (edge & PAD_CROSS) {
        cfg_apply_live(&g_menu_edit, "menu-apply");
        g_menu_edit.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30
        snprintf(g_osd_toast, sizeof(g_osd_toast), "APPLIED");
    }
    if (edge & PAD_SQUARE) {
        int present_copy = g_cfg.present_copy;
        int audio_fix = g_cfg.audio_fix, audio_fix_ini = g_cfg.audio_fix_ini;
        cfg_defaults(&g_menu_edit);
        g_menu_edit.menu_combo = g_cfg.menu_combo;   // the hotkey is not a visible setting: defaults must not change it
        g_menu_edit.present_copy = present_copy;  // profile-only option is not reset by the overlay
        g_menu_edit.audio_fix = audio_fix;            // not a menu row, and the pre-shave already ran: kept, as present_copy
        g_menu_edit.audio_fix_ini = audio_fix_ini;    // kept too: without it the adapt latch turns the user's audio_fix off
        cfg_apply_live(&g_menu_edit, "menu-defaults");
        g_menu_edit.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30
        nvis = opt_menu_rows_cv(g_menu_edit.framegen, g_menu_edit.preset, g_menu_edit.fps_lock, g_canvas_mode, vis);
        if (g_menu_sel >= nvis) g_menu_sel = nvis - 1;
        snprintf(g_osd_toast, sizeof(g_osd_toast), "DEFAULTS LOADED");
    }
    if (edge & PAD_TRIANGLE) {
        cfg_apply_live(&g_menu_edit, "menu-save");
        g_menu_edit.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30
        __atomic_store_n(&g_cfg_save_req, 1, __ATOMIC_RELEASE);
        snprintf(g_osd_toast, sizeof(g_osd_toast), "SAVING INI...");
    }
}

// A pad read of the game. Dev builds: the real pad is recorded before the plugin's menu looks at it, and a replayed
// route replaces it after: the menu always works from the real pad, never from a route.
static void pad_menu_step(int32_t handle, PadDataRaw *pkts, int count)
{
    if (!pkts || count < 1) return;
    REM_REC(handle, pkts, count);
    pad_menu_real(pkts, count);
    REM_PLAY(handle, pkts, count);
    REM_AUTO(pkts, count);
}

int32_t scePadReadState_hook(int32_t handle, void *data)
{
    int slot = tid_guard_enter(g_in_pad_tid, scePthreadGetthreadid());
    if (slot == -1) return HOOK_CONTINUE(scePadReadState, int32_t (*)(int32_t, void *), handle, data);
    int32_t r = HOOK_CONTINUE(scePadReadState, int32_t (*)(int32_t, void *), handle, data);
    if (r == 0 && data) pad_menu_step(handle, (PadDataRaw *)data, 1);
    tid_guard_leave(g_in_pad_tid, slot);
    return r;
}

int32_t scePadRead_hook(int32_t handle, void *data, int32_t num)
{
    int slot = tid_guard_enter(g_in_pad_tid, scePthreadGetthreadid());
    if (slot == -1) return HOOK_CONTINUE(scePadRead, int32_t (*)(int32_t, void *, int32_t), handle, data, num);
    int32_t r = HOOK_CONTINUE(scePadRead, int32_t (*)(int32_t, void *, int32_t), handle, data, num);
    if (r > 0 && data) pad_menu_step(handle, (PadDataRaw *)data, r > 64 ? 64 : r);
    tid_guard_leave(g_in_pad_tid, slot);
    return r;
}

#if VCFG_DEV_REMOTE
// ---- pad hook for automated runs: DEV BUILDS ONLY, and only when LOG_DIR/pad_hook exists when the game starts ----
// Without it a route never reaches a game (the plugin only polls the pad for its menu). The old inline pad hook
// (FG8_PAD, before this repository) crashed at ~frame 27-30; it went through the SDK's Detour, which copies the first
// instructions of the function into its stub with a plain memcpy, so a RIP-relative operand or a relative jump among
// them points elsewhere when run from the stub. Here a function is hooked only when every instruction the stub will
// run from its new address means the same thing there; otherwise it is refused and its first bytes are logged.
// Delete LOG_DIR/pad_hook to get out of a crash loop: the next start of the game installs nothing.
/* padhook core */
// The whole instructions covering the first `need` bytes of a function: 0 when each of them does the same thing at
// any address (decoded, no RIP-relative operand, no relative or indirect jump or call, no return, trap or syscall),
// with *len = the bytes covered; else the reason (1 not decoded, 2 relative jump/call, 3 RIP-relative operand,
// 4 return/trap/syscall, 5 indirect jump/call) and *at = the offset of that instruction.
static int padhook_prologue_bad(const uint8_t *p, size_t need, size_t *len, size_t *at)
{
    size_t off = 0;
    *len = 0;
    while (off < need) {
        hde64s hs;
        memset(&hs, 0, sizeof(hs));
        unsigned n = hde64_disasm(p + off, &hs);
        uint8_t op = hs.opcode, op2 = hs.opcode2;
        *at = off;
        if (!n || (hs.flags & F_ERROR)) return 1;
        if ((hs.flags & F_RELATIVE) || op == 0xE8 || op == 0xE9 || op == 0xEB || (op >= 0x70 && op <= 0x7F) ||
            (op >= 0xE0 && op <= 0xE3) || (op == 0x0F && op2 >= 0x80 && op2 <= 0x8F)) return 2;
        if ((hs.flags & F_MODRM) && hs.modrm_mod == 0 && hs.modrm_rm == 5) return 3;
        if (op == 0xC3 || op == 0xC2 || op == 0xCB || op == 0xCA || (op >= 0xCC && op <= 0xCF) || op == 0xF4 ||
            (op == 0x0F && (op2 == 0x05 || op2 == 0x07 || op2 == 0x0B || op2 == 0x34 || op2 == 0x35))) return 4;
        if (op == 0xFF && hs.modrm_reg >= 2 && hs.modrm_reg <= 5) return 5;
        off += n;
    }
    *len = off;
    return 0;
}
// On the owner's firmware (seen on the console 2026-11-18, first bytes logged by the refusal) the two read functions
// are 16-byte thunks: 'xor edx,edx ; jmp impl' (ReadState: 31 d2 e9 rel32) and 'xor ecx,ecx ; jmp impl' (Read:
// 31 c9 e9 rel32), then nine nops; the Ext twins load 1 instead of 0 and jump to the same implementation. That is
// why an unrelocated copy of these bytes crashed. Such a thunk needs no trampoline at all: the hook calls the
// implementation itself with the flag the thunk would have set. 1 when p is exactly that thunk, with *disp = the
// distance from p to the implementation.
static int padhook_thunk(const uint8_t *p, uint8_t xor_modrm, int64_t *disp)
{
    if (p[0] != 0x31u || p[1] != xor_modrm || p[2] != 0xE9u) return 0;
    for (int i = 7; i < 16; i++) if (p[i] != 0x90u) return 0;
    int32_t rel = (int32_t)((uint32_t)p[3] | ((uint32_t)p[4] << 8) | ((uint32_t)p[5] << 16) | ((uint32_t)p[6] << 24));
    *disp = 7 + (int64_t)rel;
    return *disp != 0;
}
// The plugin's own poll gives way while the game's reads come through the hook (one source for the menu and the
// route), unless a recording that took the poll as its source is running.
static int padhook_poll_yields(int on, uint64_t now, uint64_t last_hook, int rec_from_poll)
{
    if (!on || rec_from_poll || !last_hook) return 0;
    return now < last_hook || now - last_hook < 1000000u;
}
/* end padhook core */
static volatile int g_padhook_on;               // at least one pad read function is hooked
static int g_padhook_s, g_padhook_r;            // which ones: they are unhooked when the plugin is unloaded
typedef int32_t (*PadImplState)(int32_t, void *, int32_t);            // the thunk's target: (handle, data, ext flag)
typedef int32_t (*PadImplRead)(int32_t, void *, int32_t, int32_t);    // (handle, data, count, ext flag)
static uintptr_t g_padimpl_s, g_padimpl_r;      // set when the function was a thunk: called directly, no trampoline
static uint8_t g_padsave_s[16], g_padsave_r[16];   // the thunk's bytes, put back at unload
static volatile int g_padhook_poll_tid = -1;    // the plugin's poll thread: its own reads pass through untouched
static volatile uint64_t g_padhook_last;        // process time of the last game read that went through a hook

// One game read is processed once: the thread marks itself before the library runs, so a read made inside it (the
// library calling its other entry) and the plugin's own poll go straight through.
static int padhook_enter(void)
{
    int tid = scePthreadGetthreadid();
    if (tid == __atomic_load_n(&g_padhook_poll_tid, __ATOMIC_ACQUIRE)) return -1;
    return tid_guard_enter(g_in_pad_tid, tid);
}
static int32_t padhook_read_state(int32_t handle, void *data)
{
    int slot = padhook_enter();
    int32_t r = g_padimpl_s ? ((PadImplState)g_padimpl_s)(handle, data, 0)
                            : HOOK_CONTINUE(scePadReadState, int32_t (*)(int32_t, void *), handle, data);
    if (slot >= 0) {
        if (r == 0 && data) {
            g_pad_calls[0]++;
            __atomic_store_n(&g_padhook_last, sceKernelGetProcessTime(), __ATOMIC_RELEASE);
            pad_menu_step(handle, (PadDataRaw *)data, 1);
        }
        tid_guard_leave(g_in_pad_tid, slot);
    }
    return r;
}
static int32_t padhook_read(int32_t handle, void *data, int32_t num)
{
    int slot = padhook_enter();
    int32_t r = g_padimpl_r ? ((PadImplRead)g_padimpl_r)(handle, data, num, 0)
                            : HOOK_CONTINUE(scePadRead, int32_t (*)(int32_t, void *, int32_t), handle, data, num);
    if (slot >= 0) {
        if (r > 0 && data) {
            g_pad_calls[1]++;
            __atomic_store_n(&g_padhook_last, sceKernelGetProcessTime(), __ATOMIC_RELEASE);
            pad_menu_step(handle, (PadDataRaw *)data, r > 64 ? 64 : r);
        }
        tid_guard_leave(g_in_pad_tid, slot);
    }
    return r;
}
static void padhook_hex(uintptr_t fn, char *s, size_t n)   // the first 16 bytes of a function, for the log
{
    if (!fn) { snprintf(s, n, "(none)"); return; }
    const uint8_t *b = (const uint8_t *)fn;
    size_t o = 0;
    for (int i = 0; i < 16 && o + 3 <= n; i++) o += (size_t)snprintf(s + o, n - o, "%02x", b[i]);
}
// 1 hooked, 0 refused (why says the reason, or the size of the copied prologue)
static int padhook_try(Detour *d, uintptr_t fn, void *hk, const char *name, char *why, size_t whyn,
                       uint8_t xor_modrm, uintptr_t *impl, uint8_t *save)
{
    int64_t disp = 0;
    if (fn && padhook_thunk((const uint8_t *)fn, xor_modrm, &disp)) {
        // the whole 16-byte thunk becomes a jump to the hook; the hook calls the implementation itself
        if (sceKernelMprotect((void *)fn, 16, VM_PROT_ALL) != 0) { snprintf(why, whyn, "the thunk cannot be made writable"); return 0; }
        memcpy(save, (const void *)fn, 16);
        *impl = (uintptr_t)((int64_t)fn + disp);
        vcfg_write_pi14_jump((void *)fn, (uint64_t)(uintptr_t)hk, 16);
        snprintf(why, whyn, "thunk, implementation at %+lld, no trampoline", (long long)disp);
        return 1;
    }
    static const char *reason[6] = { "", "an instruction not decoded", "a relative jump or call", "a RIP-relative operand",
                                     "a return, trap or syscall", "an indirect jump or call" };
    size_t len = 0, at = 0;
    if (!fn) { snprintf(why, whyn, "not resolved"); return 0; }
    int bad = padhook_prologue_bad((const uint8_t *)fn, 14, &len, &at);
    if (bad) { snprintf(why, whyn, "%s at +%u", reason[bad], (unsigned)at); return 0; }
    if (!vcfg_hook_install(d, (uint64_t)fn, hk, name)) { snprintf(why, whyn, "install failed"); return 0; }
    snprintf(why, whyn, "%u bytes copied, %s", (unsigned)len, *(const uint8_t *)fn == 0x48u ? "pi14" : "x32");
    return 1;
}
// plugin_load, right after the other hooks: the game has not started reading the pad yet, so no thread runs the
// first bytes of these functions while they are rewritten
static void padhook_install(void)
{
    OrbisKernelStat st;
    if (sceKernelStat(LOG_DIR "/pad_hook", &st) != 0) return;   // off: this dev build behaves as without this code
    uintptr_t fs = (uintptr_t)scePadReadState, fr = (uintptr_t)scePadRead;
    char hs[36], hr[36], hse[36], hre[36], ws[64], wr[64];
    padhook_hex(fs, hs, sizeof(hs)); padhook_hex(fr, hr, sizeof(hr));
    padhook_hex((uintptr_t)scePadReadStateExt, hse, sizeof(hse)); padhook_hex((uintptr_t)scePadReadExt, hre, sizeof(hre));
    int ok_s = padhook_try(&Detour_scePadReadState, fs, (void *)&padhook_read_state, "scePadReadState", ws, sizeof(ws),
                           0xD2u, &g_padimpl_s, g_padsave_s);
    int ok_r = padhook_try(&Detour_scePadRead, fr, (void *)&padhook_read, "scePadRead", wr, sizeof(wr),
                           0xC9u, &g_padimpl_r, g_padsave_r);
    g_padhook_s = ok_s; g_padhook_r = ok_r;
    if (ok_s || ok_r) {
        __atomic_store_n(&g_padhook_on, 1, __ATOMIC_RELEASE);
        lg("PADHOOK: hooked%s%s%s%s%s%s: the game's pad reads pass through the plugin (delete " LOG_DIR "/pad_hook to turn off); "
           "first bytes were ReadState %s Read %s\n",
           ok_s ? " scePadReadState (" : "", ok_s ? ws : "", ok_s ? ")" : "", ok_r ? " scePadRead (" : "", ok_r ? wr : "", ok_r ? ")" : "",
           hs, hr);
    }
    if (!ok_s || !ok_r)
        lg("PADHOOK: REFUSED%s%s%s%s%s%s; first bytes: ReadState %s Read %s ReadStateExt %s ReadExt %s\n",
           ok_s ? "" : " scePadReadState (", ok_s ? "" : ws, ok_s ? "" : ")", ok_r ? "" : " scePadRead (", ok_r ? "" : wr,
           ok_r ? "" : ")", hs, hr, hse, hre);
}
#include "avtrace_voev.h"   // VOEV dev telemetry: needs padhook_prologue_bad / padhook_hex above
#endif

typedef int32_t (*pad_state_fn)(int32_t, void *);
typedef int32_t (*pad_read_fn)(int32_t, void *, int32_t);
static pad_state_fn g_orig_pad_state = 0;
static pad_read_fn g_orig_pad_read = 0;
static volatile int g_pad_got_patched = 0;
static pad_state_fn g_orig_pad_state_ext = 0;
static pad_read_fn g_orig_pad_read_ext = 0;
static int32_t got_pad_state_wrap(int32_t handle, void *data)
{
    g_pad_calls[0]++;
    int32_t r = g_orig_pad_state(handle, data);
    if (r == 0 && data) pad_menu_step(handle, (PadDataRaw *)data, 1);
    return r;
}
static int32_t got_pad_read_wrap(int32_t handle, void *data, int32_t num)
{
    g_pad_calls[1]++;
    int32_t r = g_orig_pad_read(handle, data, num);
    if (r > 0 && data) pad_menu_step(handle, (PadDataRaw *)data, r > 64 ? 64 : r);
    return r;
}
static int32_t got_pad_state_ext_wrap(int32_t handle, void *data)
{
    g_pad_calls[2]++;
    int32_t r = g_orig_pad_state_ext(handle, data);
    if (r == 0 && data) pad_menu_step(handle, (PadDataRaw *)data, 1);
    return r;
}
static int32_t got_pad_read_ext_wrap(int32_t handle, void *data, int32_t num)
{
    g_pad_calls[3]++;
    int32_t r = g_orig_pad_read_ext(handle, data, num);
    if (r > 0 && data) pad_menu_step(handle, (PadDataRaw *)data, r > 64 ? 64 : r);
    return r;
}
static int pad_got_patch(void)
{
    uintptr_t a1 = (uintptr_t)scePadReadState, a2 = (uintptr_t)scePadRead;
    if (!a1 || !a2) return 0;
    g_orig_pad_state = (pad_state_fn)a1;
    g_orig_pad_read = (pad_read_fn)a2;
    uintptr_t a3 = (uintptr_t)scePadReadStateExt, a4 = (uintptr_t)scePadReadExt;
    g_orig_pad_state_ext = (pad_state_fn)a3;
    g_orig_pad_read_ext = (pad_read_fn)a4;
    uintptr_t self_addr = (uintptr_t)&g_orig_pad_state;
    uint32_t mods[256];
    size_t nmods = 0;
    if (sceKernelGetModuleList(mods, 256, &nmods) != 0 || nmods > 256) { lg("pad got: module list failed\n"); return 0; }
    int patched = 0;
    for (size_t mi = 0; mi < nmods; mi++) {
        OrbisKernelModuleInfo info;
        memset(&info, 0, sizeof(info));
        info.size = sizeof(info);
        if (sceKernelGetModuleInfo(mods[mi], &info) != 0) continue;
        if (strstr(info.name, "bb_probe") || strstr(info.name, "libScePad") || strstr(info.name, "GoldHEN")) continue;
        int own = 0;
        for (uint32_t si = 0; si < info.segmentCount && si < 4; si++) {
            uintptr_t sb = (uintptr_t)info.segmentInfo[si].address;
            if (self_addr >= sb && self_addr - sb < info.segmentInfo[si].size) own = 1;
        }
        if (own) continue; // our own GOT/data: patching it makes the wrappers call themselves
        for (uint32_t si = 0; si < info.segmentCount && si < 4; si++) {
            // 1.4: Scan any RW segment (including RWX segments used by engine JIT/GOT tables), up to 64 MB
            if ((info.segmentInfo[si].prot & 3) != 3) continue;
            uintptr_t base = (uintptr_t)info.segmentInfo[si].address;
            size_t len = info.segmentInfo[si].size;
            if (len > 0x4000000u) len = 0x4000000u;
            len &= ~(size_t)7;
            for (size_t off = 0; off < len; off += 0x10000u) {
                size_t chunk = len - off < 0x10000u ? len - off : 0x10000u;
                if (!dcb_mem_ok(base + off, chunk)) continue;
                volatile uintptr_t *w = (volatile uintptr_t *)(base + off);
                for (size_t k = 0; k < chunk / 8; k++) {
                    uintptr_t v = w[k];
                    if (v == a1) { w[k] = (uintptr_t)got_pad_state_wrap; patched++; lg("pad got: %s +0x%llx scePadReadState\n", info.name, (unsigned long long)(off + k * 8)); }
                    else if (a3 && v == a3) { w[k] = (uintptr_t)got_pad_state_ext_wrap; patched++; lg("pad got: %s scePadReadStateExt\n", info.name); }
                    else if (a4 && v == a4) { w[k] = (uintptr_t)got_pad_read_ext_wrap; patched++; lg("pad got: %s scePadReadExt\n", info.name); }
                    else if (v == a2) { w[k] = (uintptr_t)got_pad_read_wrap; patched++; lg("pad got: %s +0x%llx scePadRead\n", info.name, (unsigned long long)(off + k * 8)); }
                }
            }
        }
    }
    return patched;
}

static void *pad_poll_thread(void *arg)
{
    (void)arg;
    int32_t uid = -1, handle = -1, errs = 0, got_tries = 0;
    uint64_t next_got_try = 0;
    uint32_t cpu_n = 0;
#if VCFG_DEV_REMOTE
    __atomic_store_n(&g_padhook_poll_tid, scePthreadGetthreadid(), __ATOMIC_RELEASE);   // its reads are not the game's
#endif
    for (;;) {
        sceKernelUsleep(16000);
        g_cc_pad_wakes++;
        if (g_log && (++cpu_n & 63u) == 0) __atomic_store_n(&g_cc_pad_cpu_us, cc_cpu_us(CC_CLK_THREAD), __ATOMIC_RELEASE);
        if (g_flips < INJECT_AFTER_FLIPS + 60 && g_vo_submit_flips < INJECT_AFTER_FLIPS + 60) continue;
        uint64_t now = sceKernelGetProcessTime();
        // 1.4: Retry GOT patching up to 12 times (every 5 s) in case the game resolves lazy PLT slots after splash screens
        // VCFG: GOT pad patching is off for every title: it crashed CUSA00207 and is the main suspect for a reported
        // CUSA00411 crash at load, and it patched nothing on CUSA08519 (the menu works by polling there).
        int got_ok = 0;
        if (!g_pad_got_patched && got_ok && got_tries < 12 && now >= next_got_try) {
            got_tries++;
            next_got_try = now + 5000000ull;
            int np = pad_got_patch();
            if (got_tries == 1 || np > 0) lg("pad got (try %d): %d slot(s) patched\n", got_tries, np);
            if (np > 0) { g_pad_got_patched = 1; return NULL; }
        }
        if (handle < 0) {
            if (uid < 0 && sceUserServiceGetInitialUser(&uid) != 0) { uid = -1; sceKernelUsleep(1000000); continue; }
            handle = scePadGetHandle(uid, 0, 0);
            if (handle < 0) { sceKernelUsleep(1000000); continue; }
            lg("pad poll: handle %d\n", (int)handle);   // never the user number (private)
            errs = 0;
        }
#if VCFG_DEV_REMOTE
        // pad hook on and the game reading through it: the hook already gives the menu and the route every read
        if (padhook_poll_yields(__atomic_load_n(&g_padhook_on, __ATOMIC_ACQUIRE), now, __atomic_load_n(&g_padhook_last, __ATOMIC_ACQUIRE),
                                __atomic_load_n(&g_rem_mode, __ATOMIC_SEQ_CST) == 1u &&
                                __atomic_load_n(&g_rem_handle, __ATOMIC_ACQUIRE) == REM_POLL)) continue;
#endif
        PadDataRaw st;
        memset(&st, 0, sizeof(st));
        int32_t r = scePadReadState(handle, (void *)&st);
        if (r == 0) { errs = 0; REM_REC(REM_POLL, &st, 1); pad_menu_real(&st, 1); }
        else if (++errs > 60) { lg("pad poll: read error 0x%08x, re-acquiring handle\n", (unsigned)r); handle = -1; sceKernelUsleep(1000000); }
    }
    return NULL;
}
static void pad_poll_start(void)
{
    static int started = 0;
    if (started) return;
    started = 1;
    OrbisPthread th;
    int r = scePthreadCreate(&th, NULL, pad_poll_thread, NULL, "bb_pad");
    lg("pad poll thread started: 0x%08x\n", (unsigned)r);
}

int32_t sceVideoOutSetFlipRate_hook(int32_t handle, int32_t rate)
{
    if (g_dbg_hooks) crash_handlers_install();
    if (rate < 0 || rate > 2) {   // valid rates are 0, 1, 2: the kernel's 0x80290001 makes the game assert
        static int s_sfr_bad_logged;
        if (!__atomic_exchange_n(&s_sfr_bad_logged, 1, __ATOMIC_RELAXED))
            lg("SETFLIPRATE bad rate=0x%08x -> ignored\n", (unsigned)rate);
        return 0;
    }
    if (g_bench_enabled) return HOOK_CONTINUE(sceVideoOutSetFlipRate, int32_t (*)(int32_t, int32_t), handle, rate);
    int m_raw = read_mode_raw();
    int want4 = (m_raw == 4 || m_raw == 6 || m_raw == 7 || m_raw == 8);
    static uint32_t s_sfr_n;   // some games call SetFlipRate every frame: only the first calls (or rate changes) are logged
    int sfr_log = (s_sfr_n < 4 || rate != g_game_flip_rate) ? (int)++s_sfr_n : 0;
    if (sfr_log) {
        lg("SetFlipRate handle=%d rate=%d%s\n", handle, rate, (want4 && (!g_safe || g_safe_active)) ? " -> forced 0 (mode 4/8: 60 Hz output, we pace the game ourselves)" : "");
        STAGE("SetFlipRate enter: handle=%d rate=%d%s", handle, rate, (want4 && (!g_safe || g_safe_active)) ? " -> 0" : "");
    }
    if (vcfg_in_family(g_title_id, "CUSA18534") && g_game_flip_rate >= 0 && rate == g_game_flip_rate) {
        return 0;
    }
    g_game_flip_rate = rate;   // safe mode: the game's own rate stays until the late set-up succeeded
    if (want4 && (!g_safe || g_safe_active)) rate = 0;
    if (!Detour_sceVideoOutSetFlipRate.StubPtr ||
        *(const uint16_t *)(uintptr_t)Detour_sceVideoOutSetFlipRate.StubPtr == 0x0000u) {
        return 0;
    }
    int32_t r = HOOK_CONTINUE(sceVideoOutSetFlipRate, int32_t (*)(int32_t, int32_t), handle, rate);
    if (sfr_log) STAGE("SetFlipRate done = 0x%08x", (unsigned)r);
    return r;
}

static int vcfg_va_readable(uintptr_t va, size_t len)
{
    if (va < 0x10000u) return 0;
    OrbisKernelVirtualQueryInfo vq;
    memset(&vq, 0, sizeof(vq));
    if (sceKernelVirtualQuery((const void *)va, 0, &vq, sizeof(vq)) != 0) return 0;
    if ((uintptr_t)vq.unk02 < va + len) return 0;
    return (vq.unk04 & 1) != 0;
}

static int vcfg_fn_already_hooked(const void *fn)
{
    uintptr_t va = (uintptr_t)fn;
    if (!vcfg_va_readable(va, 14)) return 0;
    const uint8_t *p = (const uint8_t *)va;
    // If fn points to an unpatched PLT stub (FF 25 disp32, disp32 != 0), chase its GOT target.
    if (p[0] == 0xFFu && p[1] == 0x25u) {
        int32_t disp32 = 0;
        memcpy(&disp32, p + 2, 4);
        if (disp32 == 0) return 1; // Detour_WriteJump64 (FF 25 00 00 00 00 <imm64>)
        uintptr_t got_va = (uintptr_t)((intptr_t)(va + 6u) + (intptr_t)disp32);
        if (!vcfg_va_readable(got_va, 8)) return 0;
        uintptr_t dst = 0;
        memcpy(&dst, (const void *)got_va, 8);
        if (!vcfg_va_readable(dst, 14)) return 0;
        p = (const uint8_t *)dst;
    }
    // VCFG pi14 jump: 48 B8 <imm64> FF E0 90 90 (vcfg_write_pi14_jump)
    if (p[0] == 0x48u && p[1] == 0xB8u && p[10] == 0xFFu && p[11] == 0xE0u) return 1;
    // 5-byte rel32 jump (E9) or 14-byte Jump64 (FF 25 00 00 00 00)
    if (p[0] == 0xE9u) return 1;
    if (p[0] == 0xFFu && p[1] == 0x25u) {
        uint32_t zero = 1u;
        memcpy(&zero, p + 2, 4);
        if (zero == 0u) return 1;
    }
    return 0;
}

static int vcfg_other_module_loaded(uintptr_t self_pc)
{
    static OrbisKernelModule list[256];
    static OrbisKernelModuleInfo mi;
    size_t actual = 0;
    if (sceKernelGetModuleList(list, 256, &actual) != 0 || actual == 0) return 0;
    for (size_t i = 0; i < actual && i < 256; i++) {
        memset(&mi, 0, sizeof(mi));
        mi.size = sizeof(mi);
        if (sceKernelGetModuleInfo(list[i], &mi) != 0) continue;
        uintptr_t b0 = (uintptr_t)mi.segmentInfo[0].address;
        uintptr_t e0 = b0 + mi.segmentInfo[0].size;
        if (self_pc >= b0 && self_pc < e0) return 0; // reached our own PRX first
        if (strncmp(mi.name, "vcfg", 4) == 0 || strncmp(mi.name, "bb_probe", 8) == 0)
            return 1; // another VCFG PRX was loaded before us in this process
    }
    return 0;
}

static int vcfg_required_syms_ok(void)
{
    return vcfg_va_readable((uintptr_t)sceGnmSubmitAndFlipCommandBuffers, 14) &&
           vcfg_va_readable((uintptr_t)sceGnmSubmitAndFlipCommandBuffersForWorkload, 14) &&
           vcfg_va_readable((uintptr_t)sceVideoOutRegisterBuffers, 14);
}

static int vcfg_is_turned_off(void)
{
    int fd = sceKernelOpen(LOG_DIR "/vcfg_off", 0, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}

// Defensive fallback in case a user manually adds [default] -> vcfg_classic in plugins.ini via FTP
// while [CUSAxxxxx] explicitly maps the non-classic vcfg16 engine: stream-scan without size limits.
static int ini_overrides_with_new_engine(const char *tid)
{
    if (!tid || !tid[0]) return 0;
    int fd = sceKernelOpen("/data/GoldHEN/plugins.ini", 0, 0);
    if (fd < 0) return 0;
    char hdr[24];
    snprintf(hdr, sizeof(hdr), "[%s]", tid);
    size_t hlen = strlen(hdr);
    int in_sec = 0, has_vcfg_new = 0, has_classic = 0;
    static char chunk[4096], line[256];
    size_t llen = 0;
    for (;;) {
        long n = (long)sceKernelRead(fd, chunk, sizeof(chunk));
        int eof = (n <= 0);
        size_t lim = eof ? 1u : (size_t)n;
        for (size_t i = 0; i < lim; i++) {
            char ch = eof ? '\n' : chunk[i];
            if (ch == '\r' || ch == '\n') {
                const char *s = line;
                size_t L = llen;
                while (L > 0 && (*s == ' ' || *s == '\t')) { s++; L--; }
                while (L > 0 && (s[L - 1] == ' ' || s[L - 1] == '\t')) L--;
                if (L > 0 && *s != ';' && *s != '#') {
                    if (*s == '[') {
                        in_sec = (L == hlen && memcmp(s, hdr, hlen) == 0);
                    } else if (in_sec) {
                        line[llen < sizeof(line) - 1 ? llen : sizeof(line) - 1] = 0;
                        if (strstr(s, "vcfg_classic") || strstr(s, "vcfg_alt")) has_classic = 1;
                        else if (strstr(s, "vcfg")) has_vcfg_new = 1;
                    }
                }
                llen = 0;
            } else if (llen + 1u < sizeof(line)) {
                line[llen++] = ch;
            }
        }
        if (eof) break;
    }
    sceKernelClose(fd);
    return has_vcfg_new && !has_classic;
}

s32 attr_public __attribute__((force_align_arg_pointer)) plugin_load(s32 argc, const char *argv[])
{
    (void)argc; (void)argv;
    PL_SCOPE();   // PLLOG: lg() from here to every return goes to boot-<TITLE>.txt, never through stdio
    final_printf("[GoldHEN] <%s\\Ver.0x%08x> %s\n", g_pluginName, g_pluginVersion, __func__);
    boot_ver();
    init_title_id();
    if (!g_is_game_proc) {
        klog("[bb_probe] inert: process title_id='%s' is not a CUSA game -> skipping hooks and allocations\n", g_title_id);
        return 0;
    }
    if (vcfg_is_turned_off()) {
        klog("[bb_probe] inert: " LOG_DIR "/vcfg_off present for '%s' -> skipping hooks\n", g_title_id);
        return 0;
    }
    if (!vcfg_required_syms_ok()) {
        klog("[bb_probe] inert: required Gnm/VideoOut symbols unreadable in '%s' -> skipping hooks\n", g_title_id);
        return 0;
    }
    if (vcfg_other_module_loaded((uintptr_t)&plugin_load) ||
        vcfg_fn_already_hooked((const void *)(uintptr_t)sceGnmSubmitAndFlipCommandBuffersForWorkload) ||
        vcfg_fn_already_hooked((const void *)(uintptr_t)sceGnmSubmitAndFlipCommandBuffers)) {
        klog("[bb_probe] inert: VCFG already active in '%s' -> skipping duplicate load\n", g_title_id);
        return 0;
    }
    if (ini_overrides_with_new_engine(g_title_id)) {
        klog("[bb_probe] inert: plugins.ini [%s] selects non-classic VCFG engine -> skipping\n", g_title_id);
        return 0;
    }
    g_is_neo = sceKernelIsNeoMode() ? 1 : 0;
    g_t_is_neo = (uint32_t)g_is_neo;
    check_title_version_upgrade();
    load_early_adapt_cfg();
    if (vcfg_in_family(g_title_id, "CUSA11456")) reg_defer_marker(0, 0, 0);   // once per boot; written again only on a deferral
    STAGE("plugin_load enter: title=%s (family=%s) version=" VCFG_TRACE_VERSION " engine=classic neo=%d dm=0x%zx shave_mode=%d reg_mode=%d pace_order=%d post_mid=%d",
          g_title_id, vcfg_title_family(g_title_id), (int)g_is_neo, (size_t)sceKernelGetDirectMemorySize(),
          g_cfg.shave_mode, g_cfg.reg_mode, g_cfg.pace_order, g_cfg.post_mid);
    if (cusa04529_audio_title()) {
        if (g_af_adapt_overridden)
            STAGE("AUDIO_FIX off: crashed after pre-shave (adapt audio_fix_off=1), default audio_fix=%d off; audio_fix in config-%s.ini or deleting adapt-%s.ini retries",
                  g_af_adapt_overridden, g_title_id, g_title_id);
        else if (g_adapt_audio_fix_off && g_cfg.audio_fix && strcmp(g_title_id, "CUSA10249") != 0)
            STAGE("AUDIO_FIX kept: adapt audio_fix_off=1, but audio_fix=%d is set in the ini (the user's value wins)", g_cfg.audio_fix);
        STAGE("audio_fix=%d", g_cfg.audio_fix);
    }
#if VCFG_BENCH
    if (!bench_bootstrap()) { BLOG("bench_bootstrap: inert"); return 0; }
    BLOG("bench_bootstrap ok");
#endif
    g_boot_t0 = sceKernelGetProcessTime();
    vs_start(g_boot_t0);   // session summary: launch nonce, console id, firmware; DM before the hooks (raw query)
    g_vs.dm_tot = (int)(sceKernelGetDirectMemorySize() >> 20);
    g_vs.dm_free = (int)(dm_avail(0x10000u) >> 20);
    flags_note();                         // FLAGLINE: "FLAG <name>=<value> read" per k_boot_flags file present
    np_slim_note();                       // np_slim flag (g_np_slim): before anything sizes a canvas rung
#ifdef VCFG_SCAN_TAIL_STATE
    scan_tail_note();                     // scan_tail / cv_fence0 flags (H1)
#endif
    g_avail_need_fn = avail_need_bytes;   // avail_need flag: the late AvailableDirectMemorySize cut (debug_hooks.h)
    if (!g_bench_enabled) debug_hooks_install();
    g_vq_on = !g_bench_enabled && read_two_buffer_raw();
    // Always install sceVideoOutGetFlipStatus hook unless present_copy=2 (Standard forced) so any 2-buffer game
    // discovered at RegisterBuffers time automatically gets full virtual flip queue + currentBuffer/flipArg translation.
    if (!g_bench_enabled && (read_mode_raw() == 8 || g_vq_on || tb_title() || read_present_copy_raw() != 2)) {
        HOOK32(sceVideoOutGetFlipStatus);
        g_status_hooked = 1;
        STAGE("status hook installed (two_buffer=%d, test=%d)", g_vq_on, VCFG_2BUF_TEST);
    }
#if VCFG_2BUF_TEST
    if (tb_title()) {
        HOOK32(sceVideoOutAddFlipEvent);
        HOOK32(sceGnmInsertWaitFlipDone);
        g_tb_hooks = 1;
    }
#endif
    {
        int m = g_bench_enabled ? 8 : read_mode_raw();
        const int m_cfg = m;   // before safe state 2 forces m = 0 (scanout_share demotion below still runs, file ops only)
        if (!g_bench_enabled) {
            // Progressive self-adapting boot pipeline for all titles:
            //   state 0 (default): full universal early pipeline (g_safe=0: inline RegisterBuffers + auto-relocate + SetFlipRate(0))
            //   state 1: deferred late separate-group RegisterBuffers/SetFlipRate at frame INJECT_AFTER_FLIPS (g_safe=1)
            //   state 2: passive native observation only (g_safe=1, g_safe_never=1, m=0)
            int st = safe_state_read();
            if (safe_marker(0)) {
                g_ss_prev_fail = 1;
                {
                    char bp[64];
                    OrbisKernelStat bst;
                    memset(&bst, 0, sizeof(bst));
                    safe_path(bp, sizeof(bp), "boot");
                    if (sceKernelStat(bp, &bst) == 0) {
                        g_ss_prev_boot_sec = (int64_t)bst.st_mtim.tv_sec;
                        g_ss_prev_boot_nsec = (int64_t)bst.st_mtim.tv_nsec;
                    }
                }
                safe_marker(2);
                st = (st < 2) ? (st + 1) : 2;
                safe_state_write(st);
                STAGE("safe mode: previous start did not reach frame %d -> advancing state to %d", INJECT_AFTER_FLIPS, st);
            }
            g_safe_st_boot = st;   // OOMADAPT: oom_safe_prev, the state oom_fg_off_expire puts back
            if (st == 2) {
                g_safe = 1;
                g_safe_never = 1;
                m = 0;
                STAGE("safe mode: title %s is in passive state=2 -> no early memory, hooks only observe", g_title_id);
            } else if (st == 1 || g_cfg.reg_mode == 2) {
                g_safe = 1;
                g_safe_early = 1;
                safe_marker(1);
                STAGE("safe mode: title %s in state=%d (reg_mode=%d) -> deferred RegisterBuffers/SetFlipRate to frame %d",
                      g_title_id, st, g_cfg.reg_mode, INJECT_AFTER_FLIPS);
            } else {
                g_safe = 0;
                g_safe_early = 1;
                safe_marker(1);
                STAGE("safe mode: title %s in state=0 -> universal early pipeline active (boot marker armed until frame %d)",
                      g_title_id, INJECT_AFTER_FLIPS);
            }
        }
        g_auto_canvas = g_bench_enabled ? 0 : auto_canvas_read_flag();
        STAGE("auto_canvas=%d (%s)", g_auto_canvas, g_auto_canvas ? "automatic 5-step ladder" : "off via " AUTO_CANVAS_FILE);
        g_pro_try = 0;
        g_pro_try_active = 0;
        g_pro_try_strike_armed = 0;
        g_pro_try_tripped = 0;
        g_pro_cv_try = 0;
        g_pro_auto = 0;
        g_pro_cls = 0;
        g_pro_cls_off = 0;
        g_pro_cls_why = 0;
        g_pro_strike_kind = "pro_try";
        int pro_cv_struck = 0, pro_cls_struck = 0;
        g_pro_cv_src = 0;
        g_pro_cv_struck = 0;
        g_pro_cv_active = 0;
        g_pro_cv_good = 0;
        g_pro_cv_cleared = 0;
        g_pro_gate_code = -1;
        g_pro_gate_said = 0;
        g_pro_strike_why[0] = 0;
        if (g_is_neo > 0) {
            // PROTRY: the switch (launcher 06 BETA -> pro_try=1 in config-<CUSA>.ini) or the dev flag file. The flag
            // word "classic" keeps the old conservative classic 2.36 trial; everything else is the try mode.
            // PROPATH: the FG PATH decides on a Pro (fgpath.h fgp_pro_start, after fgp_effective below); the old
            // switch (config pro_try) is ignored, the flag word "classic" keeps the conservative classic trial (dev)
            int may = (m == 8 && !g_bench_enabled && !g_safe_never && g_adapt_early_crashes < 2);
            int fmode = may ? pro_try_read_flag() : 0;
            int want_try = fmode == 2;
            char strike_why[64] = {0}, cls_why[64] = {0};
            int struck = pro_try_strike_read(strike_why, sizeof(strike_why));   // pro_try-<CUSA>.strike: the canvas try
            g_pro_strike_kind = "pro_cls";
            pro_cls_struck = pro_try_strike_read(cls_why, sizeof(cls_why));     // pro_cls-<CUSA>.strike: classic on a Pro
            g_pro_strike_kind = "pro_try";
            if (want_try && !pro_cls_struck) g_pro_try = 1;
            pro_cv_struck = struck;
            g_pro_cv_src = fmode ? 2 : 0;
            g_pro_cv_struck = struck;
            snprintf(g_pro_strike_why, sizeof(g_pro_strike_why), "%s", struck ? strike_why : "");
            size_t dm_tot_b = (size_t)sceKernelGetDirectMemorySize();
            size_t dm64_b = dm_avail(0x10000u), dm2m_b = dm_avail(0x200000u), flex_b = 0;
            ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&flex_b);
            STAGE("PRODIAG boot: neo=1 dm_tot=0x%zx dm_free64=0x%zx dm_free2m=0x%zx flex=0x%zx pro_try=%d want=%d strike=%d(%s)",
                  dm_tot_b, dm64_b, dm2m_b, flex_b, (int)g_pro_try, want_try, struck, struck ? strike_why : "none");
            STAGE("PROTRY boot: canvas strike %s%s%s, classic strike %s%s%s%s",
                  struck ? "on (" : "none", struck ? strike_why : "", struck ? ")" : "",
                  pro_cls_struck ? "on (" : "none", pro_cls_struck ? cls_why : "", pro_cls_struck ? ")" : "",
                  fmode == 2 ? ", flag: conservative classic trial" : "");
            if (want_try && struck)
                STAGE("PRODIAG pro_try: disabled for %s (" LOG_DIR "/pro_try-%s.strike exists: %s)", g_title_id, g_title_id, strike_why);
        }
        g_ladder_canvas_boot = 0;
        g_ladder_classic_boot = 0;
        g_ladder_memo_boot = 0;
        g_ladder_wrote_memo = 0;
        g_ladder_memo_line[0] = 0;
        // safe state 2 (passive, m forced to 0 above) after a reserved start that did not reach frame 120: the
        // .early / .miss / demotion file steps still run, nothing else (no reserve, g_ss_enabled stays 0)
        int ss_passive = m != 8 && m_cfg == 8 && g_safe_never;
        if ((m == 8 || ss_passive) && !g_bench_enabled) {
            g_ss_enabled = ss_flag_read();
            // ss_early_hopeless: can a later plugin_load reserve 8 MB at all
            int32_t ss_dm_rc = dm_avail_query(0, (long)sceKernelGetDirectMemorySize(), 0x200000u, NULL, &g_ss_load_free_2m);
            g_ss_load_measured = ss_load_measured(ss_dm_rc);
            int memo = g_ss_enabled ? ss_memo_read() : 0;
            int st = ss_boot_step(g_ss_enabled, memo, g_ss_prev_fail);
            if (ss_passive) {
                g_ss_enabled = 0;
                if (st == SS_TAKE) st = SS_NONE;   // passive start: no reserve, .early kept for a later active start
            }
            int ss_crash = st == SS_DROP_CLASSIC ? ss_prev_crash_read() : 0;
            int ss_miss = st == SS_DROP_CLASSIC && !ss_crash ? ss_miss_read() : 0;
            if (st == SS_DROP_CLASSIC && !ss_boot_demote(ss_crash, ss_miss)) {
                // no failure evidence (no crash-<title>.txt: a user quit looks the same, CUSA02299 12-04): only the
                // early reserve goes, no classic memo / .nopool strike; scanout-<title>.miss counts this silent end
                ss_memo_drop();
                ss_miss_write();
                g_ss_miss_new = 1;
                STAGE("scanout_share: the reserved start did not reach frame %d, no crash report -> scanout-%s.early "
                      "deleted only (no classic-%s.auto / netpool-%s.nopool), scanout-%s.miss written", INJECT_AFTER_FLIPS,
                      g_title_id, g_title_id, g_title_id, g_title_id);
            } else if (st == SS_DROP_CLASSIC) {
                ss_memo_drop();
                ss_miss_drop();
                snprintf(g_cv_fail_tag, sizeof(g_cv_fail_tag), "SCANOUT_SHARE BOOT FAIL");
                classic_memo_write(g_cv_fail_tag, 0);
#ifdef VCFG_NETPOOL
                np_strike_write("SCANOUT_SHARE BOOT FAIL");
#endif
                g_cv_fail_tag[0] = 0;
                STAGE("scanout_share: the reserved start %s before frame %d -> scanout-%s.early deleted, classic-%s.auto "
                      "and netpool-%s.nopool written (classic from this start%s)",
                      ss_crash ? "crashed" : "ended silently again (scanout-.miss)", INJECT_AFTER_FLIPS, g_title_id,
                      g_title_id, g_title_id, ss_passive ? "; passive now, safe state 2" : "");
            } else if (st == SS_TAKE) {
                g_ss_memo_boot = 1;
                STAGE("scanout_share: " LOG_DIR "/scanout-%s.early present -> this start tries the early display reserve",
                      g_title_id);
            } else if (!g_ss_enabled) {
                STAGE("scanout_share: off (" SS_FILE " says 0)");
            }
        }
        // ENGSEL (fgpath.h): the launcher's FG path for this title, once, before the canvas / classic choice; AUTO when
        // not honoured (Pro, bench, no mode 8 pipeline). AUTO = the decision of 2983c40 unchanged (test_engsel.py).
        const char *fgp_why = 0, *fgp_pin_why = 0;
        int fg_want = fgp_pin_classic(g_cfg.fg_path, g_is_neo, cv_pro_classic_pin_title(), &fgp_pin_why);
        if (fgp_pin_why) STAGE("fg_path NEW ignored: %s (PS4 Pro): classic 2.36", fgp_pin_why);
        const char *fgp_base_why = 0;
        fg_want = fgp_base_classic(fg_want, g_is_neo, m == 8 && !g_bench_enabled && cv_base_classic_title(), &fgp_base_why);
        if (fgp_base_why) STAGE("fg_path AUTO -> CLASSIC for %s: %s (built-in list): classic 2.36 from plugin_load, "
                                "no canvas, no netpool", g_title_id, fgp_base_why);
        g_fgp_base = fgp_base_why != 0;
        int fp = fgp_effective(fg_want, g_is_neo, m, g_bench_enabled, &fgp_why);
        g_fgp_want = fg_want;
        g_auto_route = fp == FGP_AUTO && !g_cfg.manual_mode;   // BETAFIX5: no lock forced onto a 60 fps game
        forcefg_sync_boot(-1, g_auto_route);   // FORCEFG: the player's 30 lock path, FG on at 60; this route is the player's
        g_fgp = fp;
        g_fgp_why = fgp_why;
        // crashfix stopgap (debug_hooks.h cv_denied_title): AUTO never takes the canvas for a title on that list
        int cv_denied = fp == FGP_AUTO && m == 8 && !g_bench_enabled && cv_denied_title();
        g_ladder_cv_denied = cv_denied;
        if (cv_denied) STAGE("canvas denied for title %s (known GPU fault): AUTO starts classic 2.36", g_title_id);
        int fp_np = fp;   // PROPATH: the value the netpool / canvas helpers see (a Pro start on classic: CLASSIC)
        if (g_is_neo > 0 && m == 8 && !g_bench_enabled) {
            const char *pw = 0;
            int memo_now = (fp == FGP_AUTO) ? classic_memo_read(0, 0) : 0;
            if (cv_denied) memo_now = 1;   // as a canvas refusal: classic 2.36 (cv_denied implies AUTO)
            int pp = g_pro_try ? FGP_PRO_CLASSIC : fgp_pro_start(fp, pro_cv_struck, pro_cls_struck, memo_now, &pw);
            if (cv_denied && pp == FGP_PRO_CLASSIC && !g_pro_try) pw = "canvas denied for title (known GPU fault)";
            g_pro_auto = fp == FGP_AUTO;
            g_pro_cv_try = pp == FGP_PRO_CANVAS;
            g_pro_cv_struck = fp == FGP_NEW && pro_cv_struck;   // NEW: paused; AUTO: a struck canvas went to classic
            g_pro_cls = !g_pro_try && pp != FGP_PRO_CANVAS;
            g_pro_cls_off = pp == FGP_PRO_OFF;
            g_pro_cls_why = g_pro_cls ? (pw ? pw : "FG PATH CLASSIC 2.36") : 0;
            if (pp != FGP_PRO_CANVAS) { fp_np = FGP_CLASSIC; g_pro_strike_kind = "pro_cls"; }
            STAGE("PROPATH: PS4 Pro, FG PATH %s -> %s%s%s%s", fgp_name(fp),
                  g_pro_try ? "conservative classic trial (flag)" : pp == FGP_PRO_CANVAS ? "new mode (canvas try)" :
                  pp == FGP_PRO_CLASSIC ? "classic 2.36" : "FG off (classic strike)",
                  pw ? " (" : "", pw ? pw : "", pw ? ")" : "");
        }
        if (g_cfg.fg_path != FGP_AUTO || fgp_why)
            STAGE("fg_path: launcher choice %s -> %s%s%s%s", fgp_name(g_cfg.fg_path), fgp_why ? "not honoured, AUTO (" : "honoured",
                  fgp_why ? fgp_why : "", fgp_why ? ")" : "",
                  fp == FGP_NEW ? ": canvas path, classic-.auto and .nopool not read, no busy memo"
                  : fp == FGP_CLASSIC ? ": classic 2.36 from plugin_load, no canvas, no netpool" : "");
        int np_canvas = 0;   // netpool: a listed classic-by-default title starts as a canvas title (netpool.h np_install)
#ifdef VCFG_NETPOOL
        g_late60_fallback = late60_fallback_write;
        // BETAFIX4 A (busy_memo.h): only under AUTO - NEW does not read the memos, CLASSIC installs no pool anyway
        int np_yield = fp == FGP_AUTO && m == 8 && !g_bench_enabled && g_is_neo <= 0 && g_auto_canvas &&
                       gbm_pool_yields(classic_memo_read(0, 0), np_strike_read(), cv_classic_title());
        if (np_yield) STAGE("netpool: skipped for %s: classic-%s.auto + netpool-%s.nopool (a late start was refused for memory) "
                            "-> classic 2.36", g_title_id, g_title_id, g_title_id);
        if (!np_yield && fgp_np_install_ok(m, g_bench_enabled, fp_np)) np_canvas = np_install((g_is_neo > 0) ? 0 : cv_classic_title());
#endif
        g_canvas_mode = fgp_canvas_mode(m, g_bench_enabled, cv_classic_title(), np_canvas, fp_np);
        int cls_title = cv_classic_title();
        int np_armed = 0;
#ifdef VCFG_NETPOOL
        if (fgp_force_pool(g_is_neo, m, g_bench_enabled, np_canvas, g_auto_canvas, cls_title, 1, 0, fp_np) &&
            np_pool_present() && (fp == FGP_NEW || !np_strike_read())) {
            np_auto_arm(1);
            np_canvas = 1;
            g_canvas_mode = 1;
            STAGE("auto_canvas: %s (cv_classic_title) -> pool present & no .nopool, starting on canvas with forced netpool",
                  g_title_id);
        }
        np_armed = g_np.on;
#endif
        g_memo_boots = classic_memo_boots(g_is_neo, g_auto_canvas, m, g_bench_enabled, cls_title, np_armed);
        g_memo_boots = fgp_memo_boots(g_memo_boots, fp);   // ENGSEL: NEW / CLASSIC read no memo (AUTO: unchanged)
        int has_memo = g_memo_boots ? classic_memo_read(g_ladder_memo_line, sizeof(g_ladder_memo_line)) : 0;
        if (has_memo) g_canvas_mode = 0;
        if (cv_denied) g_canvas_mode = 0;   // crashfix stopgap: classic 2.36, the pool is not requested (np_start)
        if (g_is_neo > 0 && m == 8 && !g_bench_enabled) {
            if (g_pro_try) {
                // Opt-in Pro trial: most conservative classic 2.36 path (0 early DM, deferred f120 separate group, 1 mid buffer, Quality 2x, watchdog armed)
                g_canvas_mode = 0;
                g_safe = 1;
                g_vq_on = 0;
                g_cfg.shave_mode = 2;
                g_cfg.reg_mode = 2;
                g_cfg.present_copy = 2;
                g_cfg.preset = 0;
                g_ss_memo_boot = 0;
                STAGE("PRODIAG pro_try: enabled for %s -> conservative classic 2.36 late-alloc (shave=2 reg=2 pcopy=2 preset=0, 1 mid, watchdog)", g_title_id);
            } else if (g_pro_cls) {
                // PROPATH: classic 2.36 on a Pro, the normal config as 2.36 ran it (Neo T# bit, CUSA10249 reg path),
                // guarded like the classic trial: pro_cls-<CUSA>.strike from here (a crash anywhere in this start
                // leaves it), removed after PRO_WD_GOOD_CLEAR good non-black generated frames (prodiag_wd_poll) or at
                // frame 120 when the game runs at 60 fps (BETAFIX5: nothing generated); black / all-zero output or a
                // GPU hang trips the watchdog (FG off, strike). The strike on the disk: FG off from the next start.
                g_canvas_mode = 0;
                g_ss_memo_boot = 0;
                has_memo = 0;
                if (g_pro_cls_off) {
                    g_safe = 1;   // deferred start: safe_try_activate refuses before taking display memory
                    g_vq_on = 0;
                } else if (pro_try_strike_write("armed: classic did not reach the good-frame mark")) {
                    __atomic_store_n(&g_pro_try_strike_armed, 1, __ATOMIC_RELEASE);
                    __atomic_store_n(&g_pro_try_active, 1, __ATOMIC_RELEASE);
                    memset(&g_pro_wd, 0, sizeof(g_pro_wd));
                    g_pro_wd_last_mid_va = 0; g_pro_wd_last_slot = 0; g_pro_wd_last_seq = 0; g_pro_wd_last_bytes = 0;
                    STAGE("PROPATH: classic 2.36 on PS4 Pro (%s): armed " LOG_DIR "/pro_cls-%s.strike, watchdog on",
                          g_pro_cls_why, g_title_id);
                } else {
                    g_pro_cls_off = 2;   // PROPATH2 F3b: strike write failed -> refuse at frame 120, never run unguarded
                    g_safe = 1;
                    g_vq_on = 0;
                    STAGE("PROPATH: classic 2.36 on PS4 Pro (%s): failed to arm " LOG_DIR "/pro_cls-%s.strike -> refusing (FG off)",
                          g_pro_cls_why, g_title_id);
                }
            } else {
                // PROPATH: the canvas try (AUTO / NEW): never the classic list or a memo here (fgp_pro_start read them)
                g_canvas_mode = 1;
                g_ss_memo_boot = 0;
                has_memo = 0;
                if (g_pro_auto) g_memo_boots = 1;   // a canvas failure writes classic-<CUSA>.auto: classic next start
            }
        }
        if (g_auto_canvas && m == 8 && !g_bench_enabled) {
            if (g_canvas_mode) {
                g_ladder_canvas_boot = 1;
            } else {
                g_ladder_classic_boot = 1;
                g_cls_auto = g_auto_route;   // BETAFIX5: classic by AUTO: no 30 lock on a 60 fps game, fg60 + probe
                g_ladder_memo_boot = has_memo;
                if (has_memo) {
                    STAGE("auto_canvas: %s has " LOG_DIR "/classic-%s.auto (%s) -> starting classic from plugin_load",
                          g_title_id, g_title_id, g_ladder_memo_line);
                }
            }
        }
        if (m == 8 && !g_bench_enabled && !g_canvas_mode)
            STAGE("canvas: title %s stays on classic frame generation (2.36 path: %s)", g_title_id,
                  fp == FGP_CLASSIC && g_fgp_base ? "built-in classic default, base PS4" :
                  fp == FGP_CLASSIC ? "the launcher's FG path CLASSIC 2.36" :
                  cv_denied ? "canvas denied for title (known GPU fault)" :
                  has_memo ? "memo classic-.auto from previous canvas failure" : "the canvas does not fit its memory");
        g_late60_done = 0;
        g_late60_req = 0;
        g_late60_active = 0;
        g_late60_np_hold = 0;
        g_late60_in_own = 0;
        g_late60_last_alloc_us = 0;
        g_late60_alloc_cnt = 0;
        g_late60_wait_logged = 0;
        g_late60_wait_checks = 0;
        g_late60_wait_t_us = 0;
        g_late60_30_wins = 0;
        g_late60_strike_armed = 0;
        g_late60_fg_good = 0;
        {
            int l60d = (g_auto_canvas && m == 8 && !g_bench_enabled && g_canvas_mode) ? late60_read_flag() : LATE60_OFF;
            int l60s = l60d != LATE60_OFF && late60_strike_read();
            g_late60_flag = late60_boot_flag(l60d, g_is_neo, l60s);
            if (l60s) {
                STAGE("late60: disabled for %s (" LOG_DIR "/late60-%s.strike exists: previous late activation did not complete %u FG frames; "
                      "delete that file or update the plugin to try again)", g_title_id, g_title_id, (unsigned)LATE60_GOOD_FG_FRAMES);
            } else if (l60d == LATE60_DEFAULT && g_late60_flag == LATE60_OFF) {
                STAGE("late60: off by default on PS4 Pro for %s ('1' in " LATE60_FILE " forces it)", g_title_id);
            } else if (g_late60_flag == LATE60_DEFAULT) {
                STAGE("late60: late canvas ladder on by default for %s (base PS4 1920x1080 SDR only; '0' in " LATE60_FILE " switches it off)",
                      g_title_id);
            } else if (g_late60_flag == LATE60_FORCED) {
                STAGE("late60: late canvas ladder forced on for %s by " LATE60_FILE " (any resolution / format)", g_title_id);
            } else if (g_auto_canvas && m == 8 && !g_bench_enabled && g_canvas_mode) {
                STAGE("late60: off for %s by " LATE60_FILE, g_title_id);
            }
#if VCFG_DEV_REMOTE
            /* late60_test (dev build only): LOG_DIR/late60_test ('1' / this CUSA) makes the frame-120 decision take the
               native_60fps exit on a title that runs at 30 (tick), so the real late60 trigger (8 s at 30 fps), the late
               canvas set-up inside the running game, its notices and the strike arm / removal run on the console.
               Nothing else is faked; the public build has no code for it (its object code is unchanged). */
            g_late60_test = 0;
            if (g_late60_flag) {
                char tb[64];
                int tfd = sceKernelOpen(LOG_DIR "/late60_test", 0, 0);
                if (tfd >= 0) {
                    long tn = (long)sceKernelRead(tfd, tb, sizeof(tb) - 1u);
                    sceKernelClose(tfd);
                    tb[tn > 0 ? tn : 0] = 0;
                    g_late60_test = late60_decide(tb, g_title_id) != LATE60_OFF;
                }
                if (g_late60_test)
                    STAGE("late60_test (dev): %s is treated as a 60 fps title at frame 120 (" LOG_DIR "/late60_test); delete the "
                          "file after the test", g_title_id);
            }
#endif
        }
        // GOVDEPTH (canvas_live.h cv_gov_depth_counts): present = on, "0" = off
        if (boot_flag_on(LOG_DIR "/gov_depth")) {
            __atomic_store_n(&cv_gov_depth_on, 1, __ATOMIC_RELEASE);
            STAGE("gov_depth: ON (" LOG_DIR "/gov_depth): a busy skip steps the canvas tier down only when the "
                  "canvas GPU time is over 25%% of the game period");
        }
        // OOMADAPT (debug_hooks.h crash handler): default on; a file whose first line starts with "0" = off, no file or
        // any other text = on. A crash within 30 s of a refused AllocDM of 16 MB+, or after 8 such refusals (size
        // probes do not count), writes shave_mode=0; a second one turns FG off (oom_fg_off) until a start reaches 720
        // flips without a crash (oom_fg_off_expire). One line either way; it names no signal: the L2 "no crash" rule
        // matches the text SIGSEGV in boot-<title>.txt
        int oom_ad = boot_flag_read(LOG_DIR "/oom_adapt", 1);
        __atomic_store_n(&g_oom_adapt_on, oom_ad ? 1 : 0, __ATOMIC_RELEASE);
        STAGE("oom_adapt: %s", oom_ad ? "ON (default)" : "OFF");
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
        // OOMADAPT test (oom_adapt_flip, dev builds only): opt-in, present = on; forces the crash path at frame
        // INJECT_AFTER_FLIPS + 180
        g_oom_adapt_test = boot_flag_on(LOG_DIR "/oom_adapt_test");
        if (g_oom_adapt_test)
            STAGE("oom_adapt_test: ON (" LOG_DIR "/oom_adapt_test): this start records %u refused AllocDM of 16 MB+ and "
                  "stops at frame %d to test oom_adapt", OOM_ADAPT_MIN_BIG_FAILS, INJECT_AFTER_FLIPS + 180);
#endif
        // VALVEFLEX (safe_try_activate): the work block from FlexibleMemory without the 8 MB headroom after the memory
        // valve, opt-in: present = on. It leaves the game 0x48000..0x70000 of FlexibleMemory, and only the AllocDM shave
        // hook gives it back (the game's own MapFlexibleMemory is not hooked). Off: "NO WORK MEM" as before.
        g_valve_flex_on = boot_flag_on(LOG_DIR "/valve_flex");
        if (g_valve_flex_on)
            STAGE("valve_flex: ON (" LOG_DIR "/valve_flex): after the memory valve the work block may come from "
                  "FlexibleMemory without the 8 MB headroom");
        g_cv_c236 = 0;
        if (m == 8 && !g_bench_enabled && g_is_neo <= 0) {
            // C236T2 (c236tier.h): the 2.36 tier inside the canvas is ON by default on a base PS4 (frames without trusted
            // game vectors); the file is an override, read once here (raw kernel IO, as canvas_10bit): "0" / "off" =
            // the own-flow tiers as before, a CUSA list = only those titles. Also for a start that goes to the canvas
            // later; the memory is taken at the canvas set-up (cv_c236_alloc), never here.
            char ct[256] = {0};
            int cfd = sceKernelOpen(CV_C236_FILE, 0, 0);
            if (cfd >= 0) {
                long cn = (long)sceKernelRead(cfd, ct, sizeof(ct) - 1u);
                sceKernelClose(cfd);
                if (cn < 0) cn = 0;
                ct[cn] = 0;
            }
            g_cv_c236 = cv_c236_on(cfd >= 0 ? ct : NULL, g_title_id) ? 1 : 0;
            STAGE("c236tier: %s %s (%s)", g_title_id,
                  g_cv_c236 ? "on: canvas frames without game vectors run the classic 2.36 passes"
                            : "off: canvas frames without game vectors run the own-flow tiers",
                  cfd >= 0 ? "override file " CV_C236_FILE : "default, no override file");
        }
        if (g_canvas_mode) {
            g_safe = 1;
            g_vq_on = 0;
            // canvas_10bit (canvas_live.h): may the canvas run on a 2_10_10_10 scanout? Decided once here (raw kernel IO: stdio inside plugin_load can fault).
            char txt[256] = {0};
            int tfd = sceKernelOpen(CV_10BIT_FILE, 0, 0);
            int have_tf = tfd >= 0;
            if (tfd >= 0) {
                long tn = (long)sceKernelRead(tfd, txt, sizeof(txt) - 1u);
                sceKernelClose(tfd);
                if (tn < 0) tn = 0;
                txt[tn] = 0;
            }
            g_cv_10bit = cv_10bit_decide(have_tf ? txt : NULL, g_title_id);
            STAGE("canvas: 2_10_10_10 scanout %s for %s (%s)", g_cv_10bit ? "allowed" : "not allowed", g_title_id,
                  have_tf ? "file " CV_10BIT_FILE : "no " CV_10BIT_FILE ": off");
        }
        int late_alloc = g_canvas_mode || g_pro_cls_off || (!g_bench_enabled &&
                          (g_cfg.shave_mode == 2 || (g_cfg.shave_mode == 1 && g_cfg.reg_mode == 2)));
        if (!g_canvas_mode && !g_pro_cls_off) s14_decide(m);
        if (late_alloc) {
            STAGE("dev override: late_alloc active (shave_mode=%d reg_mode=%d) -> skipping all early DirectMemory allocations in plugin_load",
                  g_cfg.shave_mode, g_cfg.reg_mode);
        }
        {
            int ss_flag = (m == 8 && !g_bench_enabled && g_canvas_mode && g_ss_memo_boot) ? g_ss_enabled : 0;
            int ss_np = 1;   // the memo is the pool's evidence (it may be armed only at frame 120, auto step 2)
            if (ss_flag) {
                int want = ss_want(ss_flag, g_canvas_mode, ss_np, g_bench_enabled, g_cfg.shave_mode, g_cfg.reg_mode,
                                   g_ss_prev_fail, g_pre_mem != NULL);
                STAGE("scanout_share: memo + flag on (%s), canvas %d, netpool %d, shave_mode %d reg_mode %d, previous start %s -> %s",
                      SS_FILE, g_canvas_mode, ss_np, g_cfg.shave_mode, g_cfg.reg_mode,
                      g_ss_prev_fail ? "did not reach frame 120" : "ok",
                      want ? "taking the 8 MB display reserve now" : "no early reserve");
                if (want) ss_take_reserve();
            }
        }
#ifdef PRODIAG_ENABLED
        g_gv_boot_m8 = m == 8 && !g_bench_enabled;   // pro_res_classic_now re-arms gv for classic with it
#endif
        if (m == 8 && !g_bench_enabled && !g_canvas_mode && !g_pro_try && !g_pro_cls_off) gv_load(alloc_gv_dm);
        if (m == 8 && (g_canvas_mode || g_pro_try)) vn_fg_hold();   // the search messages wait for the frame-120 decision
        if (m == 8 && (g_canvas_mode || g_pro_try)) { GV_SET_DM_ONLY(); gv_probe_load(alloc_gv_dm); gv_cam_load(alloc_gv_dm); gv_cam_mv_load(); gv_egomo_load(alloc_gv_dm); gv_camcap_load(); gv_camraw_load(); }   // diagnostics / cam_cb / egomo / camcap (dev)
        if (m == 8 && (g_canvas_mode || g_pro_try)) camvec_boot();   // CAMPUB: the camera path's flag + strike (nothing mapped)
#if VCFG_BENCH
        // capture memory (~50 MB) is taken later, from bench_flip once the game runs: taking it here crashed the game (run d, 2026-10-20)
#endif
        int stream_3buf_early = (vcfg_in_family(g_title_id, "CUSA09311") ||
                                 vcfg_in_family(g_title_id, "CUSA18534") ||
                                 vcfg_in_family(g_title_id, "CUSA10123"));
        g_classic_lean = classic_lean_read();
        // classic_lean's 8 MB early reserve only where the scanout fits it: on a Pro the scanout can exceed 8 MB
        // (hi_res, Neo tiled 0x900000+), the reserve would be released at RegisterBuffers and the game keeps none
        int lean_early = g_classic_lean && g_is_neo <= 0;
        if (g_classic_lean)
            STAGE("classic_lean: " LOG_DIR "/classic_lean present -> %s, at most 1 mid buffer (present copy: unchanged)",
                  lean_early ? "8 MB early display reserve" : "Pro: early display reserve unchanged");
        if ((m == 4 || m >= 6) && !g_bench_enabled && !late_alloc) {
            // Allocate g_pre_mem FIRST at the top of the DirectMemory pool before g_pre_gpu and g_pre_work so
            // physical address 0x0 remains 100% unfragmented and g_pre_gpu + g_pre_work can pack together into the
            // single 2 MB page immediately below g_pre_mem_phys.
            size_t dm_sz = sceKernelGetDirectMemorySize();
            long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
            const size_t try_sz[3] = { 0x2000000u, 0x1000000u, 0x800000u };
            int start_ti = (lean_early || stream_3buf_early || cusa10249_audio_fix() || is_cusa06782()) ? 2 : 0;
            int r = -1;
            for (int ti = start_ti; ti < 3 && !g_pre_mem; ti++) {
                size_t total = try_sz[ti];
                long hi_s = top_e > (long)total ? (top_e - (long)total) : 0;
                for (int hi = (hi_s > 0 ? 1 : 0); hi >= 0 && !g_pre_mem; hi--) {
                    long phys = 0; void *addr = NULL;
                    long s = hi ? hi_s : 0;
                    long e = hi ? top_e : (long)dm_sz;
                    g_own_alloc++;
                    r = sceKernelAllocateDirectMemory(s, e, total, 0x200000, 3 /*WC_GARLIC*/, &phys);
                    if (r == 0) {
                        r = sceKernelMapDirectMemory(&addr, total, 0x33, 0, phys, 0x200000);
                        if (r != 0 || !addr) sceKernelReleaseDirectMemory(phys, total);
                    }
                    g_own_alloc--;
                    if (r == 0 && addr) {
                        memset(addr, 0, total);
                        g_pre_mem = addr;
                        g_pre_size = total;
                        g_pre_mem_phys = phys;
                    }
                    STAGE("early display memory try %d (%s): len=0x%zx align=0x200000 type=3 range=0x%lx..0x%lx r=0x%08x phys=0x%lx%s",
                          ti + 1, hi ? "top" : "full", total, s, e, (unsigned)r, g_pre_mem ? phys : 0L,
                          g_pre_mem ? " ok" : "");
                }
            }
            klog("[bb_probe] early display-buffer memory: %s (size=0x%zx, r=0x%08x)\n", g_pre_mem ? "ok" : "FAILED", g_pre_size, (unsigned)r);
        }
        if (m >= 1 && m <= 8 && !late_alloc) {
            g_gpu_sz = gv_armed() ? GPU_SZ : GPU_SZ_BASE;
            size_t dm_sz = sceKernelGetDirectMemorySize();
            off_t first_2mb_start = 0;
            size_t tot_2mb = dm_avail_range(0, (long)dm_sz, 0x200000u, &first_2mb_start);
            g_low_sub2mb_end = (tot_2mb > 0 && first_2mb_start >= 0x200000L) ? (long)first_2mb_start : 0x200000L;
            if (cusa10249_audio_fix() || is_cusa06782()) {
                STAGE("%s: skipping early g_pre_gpu/g_pre_work in plugin_load (lazy init at f:120)",
                      is_cusa06782() ? "CUSA06782" : "A10249 audio_fix");
                if (cusa10249_audio_fix()) a10249_log_budget("plugin_load");
            } else {
                STAGE("alloc gpu sz=0x%zx (mode %d)", (size_t)g_gpu_sz, m);
                if (!g_pre_gpu && vcfg_in_family(g_title_id, "CUSA04529") && tot_2mb > 0 && first_2mb_start >= 0x200000L) {
                    size_t need_sub = g_gpu_sz + ((m >= 6) ? ((m == 8) ? WORK_SZ_8 : WORK_SZ) : 0u);
                    long sub_top_s = (long)first_2mb_start - 0x200000L;
                    size_t sub_av = dm_avail_range(sub_top_s, (long)first_2mb_start, 0x10000u, NULL);
                    if (sub_av >= need_sub) {
                        g_pre_gpu = alloc_dm_range(sub_top_s, (long)first_2mb_start, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
                    }
                }
                if (!g_pre_gpu && g_pre_mem && g_pre_mem_phys >= 0x200000L) {
                    g_pre_gpu = alloc_dm_range(g_pre_mem_phys - (long)g_gpu_sz, g_pre_mem_phys, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
                    if (!g_pre_gpu) {
                        g_pre_gpu = alloc_dm_range(g_pre_mem_phys - 0x200000L, g_pre_mem_phys, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
                    }
                }
                if (!g_pre_gpu) {
                    long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
                    if (top_e >= 0x200000L) {
                        g_pre_gpu = alloc_dm_range(top_e - (long)g_gpu_sz, top_e, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
                        if (!g_pre_gpu) {
                            g_pre_gpu = alloc_dm_range(top_e - 0x200000L, top_e, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
                        }
                    }
                }
                if (!g_pre_gpu) {
                    g_pre_gpu = alloc_dm_range(0, (long)dm_sz, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
                }
                STAGE("alloc gpu -> %p (phys=0x%lx)", g_pre_gpu, g_pre_gpu_phys);
                {
                    int ff = file_flags();
                    if (!g_bench_enabled && ff > 0 && (ff & 16)) {
                        g_dump_mem = (uint8_t *)alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), DUMP_SZ, 0x10000, 0, &g_dump_phys);
                        klog("[bb_probe] dump memory: %p\n", (void *)g_dump_mem);
                    }
                }
                if (strcmp(g_title_id, "CUSA10249") == 0) {
                    a10249_log_budget("plugin_load");
                }
            }
        }
        if (m >= 6 && !late_alloc && !cusa10249_audio_fix() && !is_cusa06782()) {
            size_t wsz = (m == 8) ? WORK_SZ_8 : WORK_SZ;
            if (!g_pre_work && m == 8) {
                STAGE("alloc work sz=0x%zx garlic", wsz);
                g_pre_work = alloc_work_early(wsz, 3);
                g_work_garlic = (g_pre_work != NULL && g_pre_work_phys >= 0);
            }
            if (!g_pre_work) g_pre_work = alloc_work_early(wsz, 0);
            STAGE("alloc work -> %p (phys=0x%lx) garlic=%d", g_pre_work, g_pre_work_phys, (int)g_work_garlic);
            klog("[bb_probe] early gpu/work memory: %p / %p\n", g_pre_gpu, g_pre_work);
        }
    }
    STAGE("hooking");
    HOOK32(sceGnmSubmitAndFlipCommandBuffers);
    HOOK32(sceGnmSubmitCommandBuffers);
    HOOK32(sceGnmSubmitCommandBuffersForWorkload);
    HOOK32(sceGnmSubmitAndFlipCommandBuffersForWorkload);
    HOOK32(sceVideoOutRegisterBuffers);
    HOOK32(sceVideoOutSetFlipRate);
    HOOK32(sceVideoOutSubmitFlip);
    g_hooks_installed = 1;
    STAGE("hooks installed");
#if VCFG_DEV_REMOTE
    padhook_install();   // dev build with LOG_DIR/pad_hook only: next to the other hooks, before the game reads the pad
    voev_install();      // dev build with LOG_DIR/voev or LOG_DIR/voev_<CUSA> only: the game's video-out events (avtrace_voev.h)
#endif
    {
        int ff = file_flags();
        if (ff > 0 && (ff & 128)) g_diag_hooks = 1;
    }
    if (g_dbg_hooks && g_safe && !g_bench_enabled) {   // debug log on + unverified title: research trace of VideoOut-flip games
        g_vt_hooked = 1;
        HOOK32(sceGnmSubmitDone);
        STAGE("voutrace armed: records the game's submits and flips from VideoOut flip %d (%d events)", VT_START_FLIP, VT_N);
    }
    return 0;
}

s32 attr_public __attribute__((force_align_arg_pointer)) plugin_unload(s32 argc, const char *argv[])
{
    (void)argc; (void)argv;
    if (!g_is_game_proc || !g_hooks_installed) return 0;
    g_hooks_installed = 0;
#if VCFG_BENCH
    if (!g_bench_enabled) return 0;  // bootstrap may have returned without installing hooks
#endif
    if (g_status_hooked) UNHOOK(sceVideoOutGetFlipStatus);
    release_pbuf();
    debug_hooks_remove();
#if VCFG_2BUF_TEST
    if (g_tb_hooks) {
        UNHOOK(sceVideoOutAddFlipEvent);
        UNHOOK(sceGnmInsertWaitFlipDone);
    }
#endif
    UNHOOK(sceGnmSubmitAndFlipCommandBuffers);
    UNHOOK(sceGnmSubmitCommandBuffers);
    UNHOOK(sceGnmSubmitCommandBuffersForWorkload);
    UNHOOK(sceGnmSubmitAndFlipCommandBuffersForWorkload);
    UNHOOK(sceVideoOutRegisterBuffers);
    UNHOOK(sceVideoOutSetFlipRate);
    UNHOOK(sceVideoOutSubmitFlip);
#if VCFG_DEV_REMOTE
    // the pad library must not keep a jump into a plugin that is going away
    if (g_padhook_s) { if (g_padimpl_s) memcpy((void *)(uintptr_t)scePadReadState, g_padsave_s, 16); else UNHOOK(scePadReadState); g_padhook_s = 0; }
    if (g_padhook_r) { if (g_padimpl_r) memcpy((void *)(uintptr_t)scePadRead, g_padsave_r, 16); else UNHOOK(scePadRead); g_padhook_r = 0; }
    voev_remove();
#endif
    canvas_close();
    if (g_vt_hooked) UNHOOK(sceGnmSubmitDone);
    vs_exit(sceKernelGetProcessTime(), ses_collect);   // session summary, end "exit"
    if (g_log) { fclose(g_log); g_log = NULL; }
    return 0;
}

s32 attr_module_hidden module_start(s64 argc, const void *args) { (void)argc; (void)args; return 0; }
s32 attr_module_hidden module_stop(s64 argc, const void *args) { (void)argc; (void)args; return 0; }

#if VCFG_DEV_REMOTE
#include "shot_live.h"
static int shot_osd_suppress(uint32_t seq)
{
    uint32_t st = __atomic_load_n(&g_shot_state, __ATOMIC_ACQUIRE);
    return st == SHOT_CAPTURING || st == SHOT_WAIT_GPU ||
           (seq && __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE) == seq);
}
#endif
