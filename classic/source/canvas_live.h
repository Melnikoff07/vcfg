/* Live midpoint renderer. Included in main.c beside the existing PM4 helpers. */
#pragma once
#include "canvas_plan.h"
#include "canvas_weights.h"
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
#ifndef SHOT_FRAME_INFO_DEFINED
#define SHOT_FRAME_INFO_DEFINED
typedef struct {
    uint64_t a_addr, g_addr, b_addr;
    uint32_t seq, format, dfmt, width, height, pitch, tiling_mode, tile_idx, neo;
    uint32_t a_w, a_h, a_pitch, a_tiling, a_tile_idx, a_bytes;
    uint8_t  a_layout;
    uint32_t g_w, g_h, g_pitch, g_tiling, g_tile_idx, g_bytes;
    uint32_t b_w, b_h, b_pitch, b_tiling, b_tile_idx, b_bytes;
    uint32_t gov_tier, pcmode, mvmode, shadow, c2mode, cammode, egomode;
    uint32_t cold, hitch_or_cold, gmv_flags, flip_period_us, route;
    int32_t  lite_level, cv_720;
    const char *out_pass;
} ShotFrameInfo;
#endif
static uint32_t *shot_emit_pre(uint32_t *p, uint32_t *dcb_end, const ShotFrameInfo *fi, int *active_out);
static uint32_t *shot_emit_post(uint32_t *p, uint32_t *dcb_end, const ShotFrameInfo *fi, int *active_io);
static void shot_on_build_abort(int *active_io);
static void shot_on_submit(uint32_t seq, volatile uint32_t *label, int active);
static void shot_on_gpu_done(uint32_t seq, uint32_t reset_reason);
static void shot_on_submit_error(void);
#endif

#define CV_LIMIT (37u << 20)
#define CV_CTL_BYTES 0x20000u
#define CV_SLOT_BYTES 0x8000u
#define CV_STAMPS 0x1000u
#define CV_DCB 0x2000u
#define CV_WINDOW 90u
#if defined(__x86_64__) || defined(_M_X64)
#define CV_SFENCE() __asm__ volatile("sfence" ::: "memory")
#else
#define CV_SFENCE() __atomic_thread_fence(__ATOMIC_RELEASE)
#endif
_Static_assert(CV_TABLE_BYTES <= CV_STAMPS, "canvas descriptor region");
_Static_assert(CV_STAMPS + (CV_COUNT + 2u) * 8u <= CV_DCB, "canvas timestamp region");
_Static_assert(CV_DCB + (80u + CV_COUNT * 32u + 128u + 160u) * 4u <= CV_SLOT_BYTES, "canvas DCB region (+ cam_mv / egomo)");

/* camnet (cam_mv, CAMNET_OPUS.md): main.c defines CV_CAMMV 1. With /data/bb_probe/cam_mv off (gv_cam_mv_on() == 0)
   none of the cam_mv code below runs: no memory, no dispatch, no table bytes, the DCB is the one of 768fdb1. On: a game
   without a velocity target and with its depth read this frame gets camera vectors when gv gives the camera of frames
   A and B (gv_cam_mv_capture: the trusted camera CB, H = M_A * M_B^-1 with the jitter removed): xcam8 writes a 480x270
   16_16 FLOAT target (FlexibleMemory, 506 KB) right after the depth flush, and that target goes into the game-vector
   T# slot as a gv_wide target of 1/4 the display size with the decode 1 * raw + 0 (gmv_splat_w, pcnet._vel: the per-cell
   choice between the vector and the own flow is the gmv / pcnet path's own photometric choice). Shadow (net frame on
   screen, gmv check in the tail) until the canvas check confirms the camera (CV_CAM_CONF good checks and good >= bad);
   a confirmed camera falls back to the shadow when bad > good in a window or after 15 bad checks in a row. */
#ifndef CV_CAMCAP
#define CV_CAMCAP 0   /* camcap (dev, main.c): c236tier.h calls gv_camcap_check */
#endif
#ifndef CV_CAMMV
#define CV_CAMMV 0
#endif
#if CV_CAMMV
#define CV_CAM_TAB 0xE00u                 /* xcam8 table in the slot page, after the canvas table */
#define CV_CAM_STAMP 0x1F00u              /* 2 GPU timestamps around xcam8 */
#define CV_CAM_BYTES (480u * 270u * 4u)
#define CV_CAM_GEN 0xCA4D0001u            /* the camera stream's vector generation (pcnet A vectors, harvest) */
#define CV_CAM_CONF 30u
_Static_assert(CV_TABLE_BYTES <= CV_CAM_TAB && CV_CAM_TAB + 128u <= CV_STAMPS, "cam_mv table");
_Static_assert(CV_STAMPS + (CV_COUNT + 2u) * 8u <= CV_CAM_STAMP && CV_CAM_STAMP + 16u <= CV_DCB, "cam_mv stamps");
static void *cv_cam_buf;
static int cv_cam_state;                  /* 0 not tried, 1 ready, -1 off for the session */
static uint32_t cv_cam_pend, cv_cam_conf, cv_cam_good, cv_cam_bad, cv_cam_neutral, cv_cam_run, cv_cam_logged;
static uint32_t cv_cam_wgood, cv_cam_wbad, cv_cam_wneutral, cv_cam_used, cv_cam_shadow_n, cv_cam_frames, cv_cam_tn;
static uint64_t cv_cam_ticks;
static uint32_t cv_cam_drops, cv_cam_frozen, cv_cam_spend;   /* cv_cam_spend: the pending camera frame was a shadow frame */   /* CAMNET-b: confirmed -> shadow drops (backoff), frozen-vector checks */
#define CV_CAM_MAX_DROPS 5u                 /* the 5th drop turns cam_mv off for the session */
#endif
/* C236T2 (c236tier.h): the classic 2.36 passes as the top canvas tier on frames without game vectors (on by default,
   /data/bb_probe/c236tier overrides). main.c defines CV_C236 1; host tests without it compile none of it. */
#ifndef CV_C236
#define CV_C236 0
#endif
#if CV_C236
static int cv_c236_frame_ok(void);
static void cv_c236_release(const char *why);
#endif
#ifndef CV_EGOMO
#define CV_EGOMO 0
#endif
#if CV_EGOMO
/* egomo (/data/bb_probe/egomo): colour + real Z32F camera ego-motion without ViewProj search. Off by default
   (gv_egomo_on() == 0): 0 memory, 0 dispatches, 0 table bytes, bit-for-bit identical to e76c369. On: 5 GCN passes
   (egomo_pyr, egomo_bm, egomo_solve, egomo_vec, egomo_ref) write a refined 480x270 16_16 FLOAT motion target in one
   1.5 MB FlexibleMemory arena (0 B DirectMemory) and bind it to the game-vector slot with gv_wide decode 1 * raw + 0.
   Shadow until 30 good checks with bad <= 20% (4*bad <= good); 15 bad in a row or window bad > 20% -> shadow again. */
#define CV_EGO_TAB 0xE00u                   /* egomo 256 B table in the slot page (never runs on the same frame as cam_mv) */
#define CV_EGO_STAMP 0x1F10u                /* GPU timestamps: [0..1] total, [2..13] sampled per-pass & barrier stamps */
#define CV_EGO_NSTAMPS 14u
#define CV_EGO_PROBE_MASK 7u                /* sample per-pass GPU stamps 1-in-8 egomo frames (~11/window, negligible cost) */
#define CV_EGO_VEC_BYTES (480u * 270u * 4u)
#define CV_EGO_BUF_BYTES 0x180000u          /* 1.5 MB FlexibleMemory arena (vectors + pyramids + samples + pose + code) */
#define CV_EGO_CODE_OFF  0x170000u          /* 64 KB aligned tail inside cv_ego_buf for the 5 egomo shaders (14.5 KB) */
#define CV_EGO_SAMP_BYTES (3600u * 16u)
#define CV_EGO_GEN 0xE60D0001u
#define CV_EGO_CONF 30u
#define CV_EGO_MAX_DROPS 5u
#define CV_EGO_SH_TAKE 4u                   /* unconfirmed egomo shadow duty cycle: 4 / 32 frames (~0.5 ms/frame avg) */
_Static_assert(CV_TABLE_BYTES <= CV_EGO_TAB && CV_EGO_TAB + 256u <= CV_STAMPS, "egomo table");
_Static_assert(CV_EGO_TAB + 256u <= 0xF00u && 0xFA0u + 32u <= CV_STAMPS, "CAMVEC (dev): cv8 table 0xF00, counters 0xFA0");
_Static_assert(CV_STAMPS + (CV_COUNT + 2u) * 8u <= CV_EGO_STAMP && CV_EGO_STAMP + CV_EGO_NSTAMPS * 8u <= CV_DCB, "egomo stamps");
_Static_assert(CV_DCB + (80u + CV_COUNT * 32u + 128u + 256u) * 4u <= CV_SLOT_BYTES, "egomo probed DCB");
static void *cv_ego_buf;
static int cv_ego_state;                    /* 0 not tried, 1 ready, -1 off for the session */
static uint32_t cv_ego_off[5];
static uint32_t cv_ego_pend, cv_ego_spend, cv_ego_spar, cv_ego_pseq, cv_ego_pprobe, cv_ego_pn;
static uint32_t cv_ego_conf, cv_ego_good, cv_ego_bad, cv_ego_neutral, cv_ego_run, cv_ego_logged, cv_ego_drops;
static uint32_t cv_ego_wgood, cv_ego_wbad, cv_ego_wneutral, cv_ego_used, cv_ego_shadow_n, cv_ego_frames, cv_ego_tn;
static uint32_t cv_ego_why_logged, cv_ego_conf_seq, cv_ego_coex_seq0, cv_ego_last_src, cv_ego_coex_conf;
static uint32_t cv_ego_sh_seq0, cv_ego_sh_armed;
static uint64_t cv_ego_coex_addr;
static uint64_t cv_ego_ticks, cv_ego_pticks[6], cv_ego_bticks;
#endif
_Static_assert(sizeof(cv_weights) == CV_WEIGHT_BYTES, "canvas packed weights");

/* canvas_10bit: the canvas on the 2_10_10_10 scanout 0x88000000 (T# dfmt 9). Every pass reads and writes the game's
   buffers, the generated frame and the history through T# with the scanout data format in t[1] (UNORM, 4 bytes per
   pixel), as the 2.36 classic did with 10-bit output: only the data format field changes. Opt-in, decided once in
   plugin_load from the file /data/bb_probe/canvas_10bit: no file -> off; '0' -> off; empty, '1' or '*' -> every title;
   otherwise the title ids listed in it (spaces, commas or new lines between). Only the VideoOut format 0x88000000
   (g_cv_scanout_fmt, recorded by RegisterBuffers): HDR10 PQ 0x88740000 (the net is trained on sRGB) and the other
   0x88xxxxxx formats stay refused. */
#define CV_10BIT_FILE "/data/bb_probe/canvas_10bit"
#define CV_10BIT_FORMAT 0x88000000u
static int g_cv_10bit = 0;
static uint32_t g_cv_scanout_fmt = 0;

/* canvas_ring / canvas_10bit lists: a token is the title when it is the same CUSA or one of its regional family
   (overlay/title_families.h, included by main.c before this file; without it - host tests - the exact id) */
static int cv_title_token(const char *s, uint32_t n, const char *title)
{
    uint32_t i = 0;
    while (i < n && title[i] == s[i]) i++;
    if (i == n && title[i] == 0) return 1;
#ifdef VCFG_TITLE_FAMILIES
    if (n == 9u && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A') {
        char id[10];
        memcpy(id, s, 9); id[9] = 0;
        return strcmp(vcfg_title_family(id), vcfg_title_family(title)) == 0;
    }
#endif
    return 0;
}
static int __attribute__((unused)) cv_10bit_decide(const char *text, const char *title)   // used by plugin_load (main.c)
{
    if (!text) return 0;
    int any = 0;
    for (const char *p = text; *p;) {
        while (*p == ' ' || *p == ',' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        if (!*p) break;
        const char *s = p;
        while (*p && *p != ' ' && *p != ',' && *p != '\t' && *p != '\r' && *p != '\n') p++;
        uint32_t n = (uint32_t)(p - s), i = 0;
        if (!any && n == 1u && s[0] == '0') return 0;
        if (n == 1u && (s[0] == '1' || s[0] == '*')) return 1;
        (void)i;
        if (cv_title_token(s, n, title)) return 1;
        any = 1;
    }
    return !any;
}

/* dfmt: T# data format of the scanout (g_t_dfmt), fmt: its VideoOut format (g_cv_scanout_fmt) */
static inline int cv_dfmt_ok(uint32_t dfmt, uint32_t fmt)
{
    return dfmt == 10u || (dfmt == 9u && g_cv_10bit && fmt == CV_10BIT_FORMAT);
}
/* end canvas_10bit */
#ifndef CV_HAVE_G_LOG
static __attribute__((unused)) int g_log = 0;
#endif

/* Lite layout (safe_try_activate: only where the full pool does not fit, or with the canvas_720 flag). The full pool is
   scratch | weights | 1080p history | code | depth A/B, all DirectMemory (garlic). Lite: the weights and the code (also
   the 720p passes, CV_CODE_ALL_BYTES) in one FlexibleMemory block (alloc_flex_gpu, read only by the GPU, as 2.36 kept
   g_gpu / g_work there); DirectMemory pool = scratch | depth A/B [| history]. g_cv_lite 1: with the history (the same
   data as the full canvas); 2: no history, A is read from the game's previous buffer on a 3/4-buffer ring that rotates
   in turn (v2.36 pbuf_skip: the game renders into it again only after this DCB on the same ring), retain_b is not
   dispatched, any other frame is cold (real B). With ring_auto also on a 2-buffer ring: the canvas DCB ends with EOP +
   WAIT_REG_MEM, so the game's next frame cannot write A before the canvas reads finish (the mid flip comes after the
   canvas). Every pool address goes through cv_addr(): pool + offset in the full
   layout, so the full canvas builds the same descriptors as before. */
#define CV_LITE 1
#define CV_LITE_POOL_RING (CV_WEIGHT_OFFSET + (CV_POOL_BYTES - CV_DEPTH_A_OFFSET))
#define CV_LITE_POOL_HIST (CV_LITE_POOL_RING + (CV_CODE_OFFSET - CV_HISTORY_OFFSET))
#define CV_LITE_FLEX_BYTES ((CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET) + ((CV_CODE_ALL_BYTES + 0xFFFFu) & ~0xFFFFu))
#define CV_720_SURFACE ((1280u * 720u * 4u + 0x7FFFu) & ~0x7FFFu)
_Static_assert(CV_WEIGHT_OFFSET + CV_WEIGHT_BYTES <= CV_HISTORY_OFFSET && CV_HISTORY_OFFSET < CV_CODE_OFFSET &&
               CV_CODE_OFFSET < CV_DEPTH_A_OFFSET && CV_DEPTH_A_OFFSET < CV_DEPTH_B_OFFSET, "canvas pool layout");
_Static_assert(CV_CODE_ALL_BYTES <= CV_DEPTH_A_OFFSET - CV_CODE_OFFSET, "np720: the 720p passes fit the full code group");
_Static_assert(CV_RETAIN_PASS == CV_BASE_COUNT - 1u, "ring mode drops the last pass: retain_b must be last (build.py checks the mv / pc orders)");
static int g_cv_lite, g_cv_720;
static void *g_cv_flex;
static int g_cv_ring_auto;   /* 1: ring_auto is on for this title (canvas_ring_auto, main.c): the ring may be 2 buffers */
static size_t cv_pool_need(void);

/* netpool (netpool.h): groups of the full layout that live in the external physhm pool instead of game memory, chosen
   once by safe_try_activate (main.c canvas_np_choose). Group g = the full-layout offsets [cv_np_start[g],
   cv_np_start[g + 1]): 0 scratch (activations), 1 weights, 2 the 1080p history, 3 code, 4 depth A/B. g_cv_np: bit g =
   the group is in the pool at g_cv_np_base[g]. g_cv_np_staged: groups whose contents the netpool thread wrote once
   (weights, code): canvas_setup never writes them. Forms: all five in the pool (g_work = the pool's scratch group,
   g_cv_lite 0); all but the history, which is a DirectMemory block of its own (g_cv_hist); the history alone, the
   rest as the lite canvas (g_cv_lite 1: g_work = scratch | depth in DirectMemory, weights + code in FlexibleMemory).
   g_cv_np 0 (no pool, flag off, pool late or failed): every address below is the one of the build before netpool. */
#ifndef VCFG_NP_STATE_DEFINED
#define VCFG_NP_STATE_DEFINED
static uint32_t g_cv_np, g_cv_np_staged;
static uint64_t g_cv_np_base[5];
static int g_np_work;
static void *g_cv_hist;
static long g_cv_hist_phys;
static size_t g_cv_hist_sz;
#endif
#define CV_NP_SCRATCH 1u
#define CV_NP_WEIGHTS 2u
#define CV_NP_HISTORY 4u
#define CV_NP_CODE 8u
#define CV_NP_DEPTH 16u
static const uint32_t cv_np_start[6] = { 0u, CV_WEIGHT_OFFSET, CV_HISTORY_OFFSET, CV_CODE_OFFSET, CV_DEPTH_A_OFFSET, CV_POOL_BYTES };
/* scan_tail (main.c scan_tail_arm, /data/bb_probe/scan_tail; absent = off): the full-layout offsets [g_cv_tail_lo,
   g_cv_tail_hi) (code + depth, depth, or code) live in the tail slack of our own scanout allocation at g_cv_tail, past
   the nm registered surfaces, and the canvas pool is g_cv_tail_cut bytes smaller: in the full layout the offsets from
   g_cv_tail_hi on (depth, when only the code moved), in the lite 1 layout the history, sit g_cv_tail_cut lower.
   g_cv_tail 0: every address as before. cv_fence0 (/data/bb_probe/cv_fence0): WaitFlipDone(mid) also before the first
   pass of the order (H1 b probe). main.c defines these first (the same guard). */
#ifndef VCFG_SCAN_TAIL_STATE
#define VCFG_SCAN_TAIL_STATE
static uint64_t g_cv_tail __attribute__((unused));
static uint32_t g_cv_tail_lo __attribute__((unused)), g_cv_tail_hi __attribute__((unused)), g_cv_tail_cut __attribute__((unused));
static int g_cv_fence0 __attribute__((unused));
#endif
/* The CPU reads a few bytes the GPU wrote (reset flag, vector check, 64 depth samples). In the pool they are read
   after a clflush of their lines, as the stage C / D probe read the pool after a GPU write (physhm_probe.h); for
   memory that is not cached at all the flush does nothing. */
static inline void cv_np_fresh(const volatile void *p, uint32_t bytes)
{
#if defined(__x86_64__) || defined(_M_X64)
    if (!g_cv_np) return;
    const volatile char *c = (const volatile char *)p;
    for (uint32_t i = 0; i < bytes + 63u; i += 64u) {
        const volatile char *q = c + (i < bytes ? i : bytes - 1u);
        __asm__ volatile("clflush (%0)" :: "r"(q) : "memory");
    }
#else
    (void)p; (void)bytes;
#endif
}
/* The CPU wrote a range of a pool group after the netpool thread's stage (np720: the 720p passes in the code group).
   The pool view is not coherent with the GPU: the written lines go back to memory before the GPU reads them, as
   netpool.h does after its own stage (o->cache_flush = ph_ps4_cache_flush: mfence, clflush per line, mfence). */
static inline void cv_np_writeback(const volatile void *p, uint32_t bytes)
{
#if defined(__x86_64__) || defined(_M_X64)
    if (!bytes) return;
    __asm__ volatile("mfence" ::: "memory");
    for (uint64_t a = (uint64_t)(uintptr_t)p & ~63ull, e = (uint64_t)(uintptr_t)p + bytes; a < e; a += 64u)
        __asm__ volatile("clflush (%0)" :: "r"((const void *)(uintptr_t)a) : "memory");
    __asm__ volatile("mfence" ::: "memory");
#else
    (void)p; (void)bytes;
#endif
}
/* per-frame GPU time of the canvas DCB (ticks of the GPU counter; cv_rate ticks per ms), read and cleared every ~10 s
   by the netpool thread (canvas_np_stats in main.c) */
static volatile uint64_t cv_np_gpu_sum, cv_np_gpu_max;
static volatile uint32_t cv_np_gpu_n, cv_np_gpu_copies;

/* lite ring only for the titles listed in /data/bb_probe/canvas_ring (title ids, any separators); none by default:
   v2.36 read P from the game's buffer for CUSA18723 only, on another path (pcopy8), so nothing is listed here */
static int canvas_ring_listed(void)
{
    FILE *f = fopen("/data/bb_probe/canvas_ring", "r");
    if (!f) return 0;
    char buf[512];
    size_t n = fread(buf, 1, sizeof(buf) - 1u, f);
    fclose(f);
    buf[n] = 0;
    for (char *s = buf; *s;) {   /* tokens = runs of letters / digits (any separators, as before) */
        while (*s && !((*s >= '0' && *s <= '9') || (*s >= 'A' && *s <= 'Z'))) s++;
        char *e = s;
        while (*e && ((*e >= '0' && *e <= '9') || (*e >= 'A' && *e <= 'Z'))) e++;
        if (e > s && cv_title_token(s, (uint32_t)(e - s), g_title_id)) return 1;
        s = e;
    }
    return 0;
}

/* pc-lite (g_cv_lite 3 / 4; flag /data/bb_probe/canvas_pcl, default off, titles listed in mv_fg; safe_try_activate only
   where neither the full nor the lite canvas fits): the canvas runs the net order (cv_pc_order) alone. Pool, all
   DirectMemory, no FlexibleMemory block: the net order's compact scratch (build.py place_pcl: cv_buffer_pcl,
   CV_PCL_*_OFFSET, cv_pc_buf_pcl; reset_flag at 0) | depth A/B | code (no RIFE weights) | history. 3: frame A kept as
   Y 1920x1080 8 bit + CoCg 960x540 8 bit x 2 (3 110 400 bytes instead of 8 294 400), read and written by the _y variants
   of box8 / pc_feat / pc_out / retain_b (cv_passy); 4: no history, A from the game's previous buffer on a 3/4-buffer
   ring as lite 2. Frames: no game vectors -> no generated frame (canvas_build 0: the game's frame as it is); vectors
   but no valid A vectors / depth A -> the net order as a cold frame (real B: pc_out copies B, pc_vcopy / depth_near /
   retain_b set up the next frame); else the net. Every address of a full-layout name goes through CV_O(). */
#define CV_PCL_DEPTH CV_PCL_SCRATCH_BYTES
#define CV_PCL_CODE (CV_PCL_DEPTH + (CV_POOL_BYTES - CV_DEPTH_A_OFFSET))
#define CV_PCL_HIST (CV_PCL_CODE + ((CV_CODE_ALL_BYTES + CV_CODE_HY_BYTES + 0xFFFFu) & ~0xFFFFu))
#define CV_PCL_HIST_Y 2073600u
#define CV_PCL_HIST_BYTES (CV_PCL_HIST_Y + 960u * 540u * 2u)
#define CV_PCL_POOL_RING CV_PCL_HIST
#define CV_PCL_POOL_HY (CV_PCL_HIST + ((CV_PCL_HIST_BYTES + 0xFFFFu) & ~0xFFFFu))
#define CV_O(N) (g_cv_lite >= 3 ? CV_PCL_##N##_OFFSET : CV_##N##_OFFSET)
_Static_assert(CV_PCL_SCRATCH_BYTES <= CV_WEIGHT_OFFSET && CV_PCL_HIST_Y == 1920u * 1080u, "pc-lite pool layout");

/* 0 off (no file, or the title not listed in mv_fg), 1 the file exists, 2 it starts with the word 'force': pc-lite even
   where the full canvas fits (a console check of the pc-lite passes against the full canvas, safe_try_activate) */
#if CV_PC
static int canvas_net_on(void);
#endif
static int canvas_pcl_flag(void)
{
#if CV_PC
    if (!gv_mvfg_on()) return 0;
    FILE *f = fopen("/data/bb_probe/canvas_pcl", "r");   /* the file first: without it gmv_flags is not read */
    if (!f) return 0;
    if (!canvas_net_on()) { fclose(f); return 0; }   /* the net off in gmv_flags: pc-lite would only copy B */
    char w[16] = {0};
    int force = fgets(w, sizeof(w), f) && w[0] == 'f' && w[1] == 'o' && w[2] == 'r' && w[3] == 'c' && w[4] == 'e';
    fclose(f);
    return force ? 2 : 1;
#else
    return 0;
#endif
}

static const char *canvas_mode_name(void)
{
    return g_cv_lite >= 3 ? "pcl" : g_cv_lite ? "lite" : "full";
}

/* an 8-bit UNORM texture, linear (tile 8): the pc-lite history (dfmt 1 = 8, 3 = 8_8); CV_LOWBIT buffers (1, 10 = 8_8_8_8) */
static void canvas_unorm_texture(uint32_t *t, uint64_t a, uint32_t w, uint32_t h, uint32_t pitch, uint32_t dfmt)
{
    make_t_ex(t, a, w, h, pitch, 8u, 0);
    t[1] = (t[1] & 255u) | (dfmt << 20);
}

static int canvas_720_flag(void)
{
    FILE *f = fopen("/data/bb_probe/canvas_720", "r");
    if (!f) return 0;
    fclose(f);
    return 1;
}

static uint64_t cv_addr(uint32_t off)
{
    uint64_t pool = (uint64_t)(uintptr_t)g_work;
    if (g_cv_tail && off >= g_cv_tail_lo && off < g_cv_tail_hi) return g_cv_tail + (off - g_cv_tail_lo);   /* scan_tail */
    if (g_cv_np) {   /* netpool: a group in the pool; the others below, as without it */
        uint32_t g = off < CV_WEIGHT_OFFSET ? 0u : off < CV_HISTORY_OFFSET ? 1u : off < CV_CODE_OFFSET ? 2u :
                     off < CV_DEPTH_A_OFFSET ? 3u : 4u;
        if (g_cv_np & (1u << g)) return g_cv_np_base[g] + (off - cv_np_start[g]);
        if (g == 2u && g_cv_hist) return (uint64_t)(uintptr_t)g_cv_hist + (off - CV_HISTORY_OFFSET);
    }
    if (!g_cv_lite) return pool + off - (g_cv_tail && off >= g_cv_tail_hi ? g_cv_tail_cut : 0u);
    if (g_cv_lite >= 3) {   /* pc-lite: a scratch offset here is a pc-lite one (cv_buffer_pcl, CV_O) */
        if (off >= CV_DEPTH_A_OFFSET) return pool + CV_PCL_DEPTH + (off - CV_DEPTH_A_OFFSET);
        if (off >= CV_CODE_OFFSET) return pool + CV_PCL_CODE + (off - CV_CODE_OFFSET);
        if (off >= CV_HISTORY_OFFSET) return pool + CV_PCL_HIST + (off - CV_HISTORY_OFFSET);
        return pool + off;
    }
    uint64_t flex = (uint64_t)(uintptr_t)g_cv_flex;
    if (off < CV_WEIGHT_OFFSET) return pool + off;
    if (off < CV_HISTORY_OFFSET) return flex + (off - CV_WEIGHT_OFFSET);
    if (off < CV_CODE_OFFSET) return pool + CV_LITE_POOL_RING - (g_cv_tail ? g_cv_tail_cut : 0u) + (off - CV_HISTORY_OFFSET);
    if (off < CV_DEPTH_A_OFFSET) return flex + (CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET) + (off - CV_CODE_OFFSET);
    return pool + CV_WEIGHT_OFFSET + (off - CV_DEPTH_A_OFFSET);
}
static uint8_t *cv_ptr(uint32_t off) { return (uint8_t *)(uintptr_t)cv_addr(off); }
#if CV_PC
_Static_assert(CV_WEIGHT_OFFSET + CV_PC_WB_VQ_OFFSET + CV_PC_WB_BYTES <= CV_HISTORY_OFFSET, "pcnet vq weights fit weight group");
_Static_assert(sizeof(pc_wb_vq) == CV_PC_WB_BYTES, "pcnet vq packed weights");
static inline uint64_t cv_pc_wb_addr(uint32_t wboff)
{
    return g_cv_lite >= 3 ? cv_addr(CV_CODE_OFFSET + CV_PC_WB_PCL_OFFSET) : cv_addr(CV_WEIGHT_OFFSET + wboff);
}
#endif
#ifndef CV_C2
#define CV_C2 0u
#endif
#if CV_C2
#ifndef CV_C2_FILE
#define CV_C2_FILE "/data/bb_probe/c2_nonvec"
#endif
#ifndef CV_C2_R1_FILE
#define CV_C2_R1_FILE "/data/bb_probe/c2_r1.fp16"
#endif
#ifndef CV_C2_BIC_FILE
#define CV_C2_BIC_FILE "/data/bb_probe/c2_bic"
#endif
_Static_assert(CV_WEIGHT_OFFSET + CV_PC_WB_C2_OFFSET + CV_PC_WB_BYTES <= CV_HISTORY_OFFSET, "c2 n7 weights fit weight group");
_Static_assert(sizeof(pc_wb_c2) == CV_PC_WB_BYTES, "c2 n7 packed weights");
static int cv_c2_state;   /* 0 unread, -1 off, 1 enabled by c2_nonvec */
static uint32_t cv_c2_r1_ok, cv_c2_r1_np, cv_c2_r1_need, cv_c2_loading, cv_c2_bic_init;
static uint64_t cv_c2_bic_t;
static volatile uint32_t cv_c2_bic;
static uint32_t cv_c2_pend, cv_c2_prev, cv_c2_warm, cv_c2_used, cv_c2_cold_n, cv_c2_logged = 2u, cv_c2_bic_logged = 2u;

static uint32_t canvas_c2_read_bic(uint32_t def)
{
    FILE *bf = fopen(CV_C2_BIC_FILE, "r");
    if (!bf) return def;
    char w[8] = {0};
    uint32_t r = 1u;
    if (fgets(w, sizeof(w), bf)) {
        const char *c = w;
        while (*c == ' ' || *c == '\t') c++;
        if (*c == '0') r = 0u;
    }
    fclose(bf);
    return r;
}

static void canvas_c2_init(void)
{
    if (__atomic_load_n(&cv_c2_state, __ATOMIC_ACQUIRE)) return;
    FILE *f = fopen(CV_C2_FILE, "r");
    if (!f) { __atomic_store_n(&cv_c2_state, -1, __ATOMIC_RELEASE); return; }
    char buf[512];
    size_t n = fread(buf, 1, sizeof(buf) - 1u, f);
    fclose(f);
    buf[n] = 0;
    int any = 0, on = 0;
    uint32_t bic = 0u;
    for (const char *p = buf; *p;) {
        while (*p == ' ' || *p == ',' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        if (!*p) break;
        const char *s = p;
        while (*p && *p != ' ' && *p != ',' && *p != '\t' && *p != '\r' && *p != '\n') p++;
        uint32_t len = (uint32_t)(p - s);
        if ((len == 3u && s[0] == 'b' && s[1] == 'i' && s[2] == 'c') ||
            (len == 4u && s[0] == 'b' && s[1] == 'i' && s[2] == 'c' && s[3] == 'o')) { bic = 1u; continue; }
        if (len == 3u && s[0] == 'b' && s[1] == 'i' && s[2] == 'l') { bic = 0u; continue; }
        if (!any && len == 1u && s[0] == '0') { __atomic_store_n(&cv_c2_state, -1, __ATOMIC_RELEASE); return; }
        if (len == 1u && (s[0] == '1' || s[0] == '*')) on = 1;
        else if (cv_title_token(s, len, g_title_id)) on = 1;
        any = 1;
    }
    if (!any) on = 1;
    if (!on) { __atomic_store_n(&cv_c2_state, -1, __ATOMIC_RELEASE); return; }
    cv_c2_bic_init = bic;
    __atomic_store_n(&cv_c2_bic, canvas_c2_read_bic(bic), __ATOMIC_RELEASE);
    __atomic_store_n(&cv_c2_state, 1, __ATOMIC_RELEASE);
}

static inline int canvas_c2_active(void)
{
    if (g_cv_np_staged & CV_NP_WEIGHTS) return __atomic_load_n(&cv_c2_r1_np, __ATOMIC_ACQUIRE) != 0u;
    return __atomic_load_n(&cv_c2_r1_ok, __ATOMIC_ACQUIRE) != 0u;
}

static int canvas_c2_stream_r1(FILE *rf, uint8_t *dst, size_t *got_out, int check_hib)
{
    size_t got = 0;
    uint8_t chunk[16384];
    while (got < CV_WEIGHT_BYTES) {
        if (check_hib && __atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) {
            if (got_out) *got_out = got;
            return -1;
        }
        size_t want = CV_WEIGHT_BYTES - got;
        if (want > sizeof(chunk)) want = sizeof(chunk);
        size_t r = fread(chunk, 1, want, rf);
        if (!r) break;
        memcpy(dst + got, chunk, r);
        got += r;
    }
    uint8_t extra = 0;
    if (got == CV_WEIGHT_BYTES && fread(&extra, 1, 1, rf) != 0) got = CV_WEIGHT_BYTES + 1u;
    if (got_out) *got_out = got;
    return got == CV_WEIGHT_BYTES ? 1 : 0;
}
#endif

/* flip thread (canvas_setup): copy embedded base weights from .rodata with 0 disk I/O; bb_io streams c2_r1.fp16 later */
static void canvas_stage_base_weights(uint8_t *dst)
{
    memcpy(dst, cv_weights, CV_WEIGHT_BYTES);
#if CV_PC
    memcpy(dst + CV_PC_WB_VQ_OFFSET, pc_wb_vq, CV_PC_WB_BYTES);
#endif
#if CV_C2
    memcpy(dst + CV_PC_WB_C2_OFFSET, pc_wb_c2, CV_PC_WB_BYTES);
    __atomic_store_n(&cv_c2_r1_ok, 0u, __ATOMIC_RELEASE);
    if (__atomic_load_n(&cv_c2_state, __ATOMIC_ACQUIRE) >= 0)
        __atomic_store_n(&cv_c2_r1_need, 1u, __ATOMIC_RELEASE);
#endif
}

/* netpool background thread (bb_np, main.c canvas_np_stage): stage weights once before the pool is published */
static __attribute__((unused)) void canvas_stage_weights(uint8_t *dst)
{
#if CV_C2
    canvas_c2_init();
    if (__atomic_load_n(&cv_c2_state, __ATOMIC_ACQUIRE) > 0) {
        FILE *rf = fopen(CV_C2_R1_FILE, "rb");
        size_t got = 0;
        int ok = rf && (canvas_c2_stream_r1(rf, dst, &got, 0) == 1);
        if (rf) fclose(rf);
        if (ok) {
            memcpy(dst + CV_PC_WB_VQ_OFFSET, pc_wb_vq, CV_PC_WB_BYTES);
            memcpy(dst + CV_PC_WB_C2_OFFSET, pc_wb_c2, CV_PC_WB_BYTES);
            __atomic_store_n(&cv_c2_r1_np, 1u, __ATOMIC_RELEASE);
            lg("CANVAS: c2_nonvec weights loaded on netpool thread: R1 %u bytes from %s + N7 %u bytes (out=%s)\n",
               CV_WEIGHT_BYTES, CV_C2_R1_FILE, CV_PC_WB_BYTES,
               __atomic_load_n(&cv_c2_bic, __ATOMIC_ACQUIRE) ? "bicubic" : "bilinear");
            return;
        }
        lg("CANVAS: c2_nonvec disabled: %s missing or wrong size (%zu != %u), staying on base canvas\n",
           CV_C2_R1_FILE, got, CV_WEIGHT_BYTES);
        __atomic_store_n(&cv_c2_r1_np, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&cv_c2_state, -1, __ATOMIC_RELEASE);
    }
#endif
    memcpy(dst, cv_weights, CV_WEIGHT_BYTES);
#if CV_PC
    memcpy(dst + CV_PC_WB_VQ_OFFSET, pc_wb_vq, CV_PC_WB_BYTES);
#endif
}

/* lite ring: the game buffer index of A (the real frame flipped before B) when the last flips rotate over 3 or 4
   distinct buffers in turn and the ring is not a 2-buffer one, or (ring_auto only) over 2 buffers on a 2-buffer ring
   (g_ngame 2 or g_runtime_2buf); -1 otherwise */
static int canvas_ring_a(uint32_t b_index)
{
    uint32_t n = (uint32_t)g_ngame, c = g_flip_ring_cnt;
    if (n == 2u || g_runtime_2buf) {
        if (!g_cv_ring_auto) return -1;
        n = 2u;   /* A = hist[c - 2], needs c >= 4 */
    }
    if (n < 2u || n > 4u || c < 2u * n) return -1;
    if (g_flip_ring_hist[(c - 1u) & 7u] != b_index) return -1;
    for (uint32_t k = 0; k < n; ++k) {
        uint32_t v = g_flip_ring_hist[(c - 1u - k) & 7u];
        if (v >= 16u || (int)v >= g_mbase || g_flip_ring_hist[(c - 1u - k - n) & 7u] != v) return -1;
        for (uint32_t j = 0; j < k; ++j)
            if (g_flip_ring_hist[(c - 1u - j) & 7u] == v) return -1;
    }
    return (int)g_flip_ring_hist[(c - 2u) & 7u];
}

static uint8_t *cv_ctl;
static long cv_ctl_phys;
static uint8_t *cv_initialized_pool;
static void *cv_initialized_flex;
static volatile uint32_t *cv_label;
static uint32_t cv_pending_seq, cv_pending_slot, cv_last_seq, cv_last_route;
/* LOOP line (loop_probe.h): submit time of the canvas frame cv_lp_sub_seq, and the last window's canvas GPU time */
static volatile uint64_t cv_lp_sub_t;
static volatile uint32_t cv_lp_sub_seq, cv_lp_canvas_us;
static uint32_t cv_last_dt, cv_pending_dt, cv_last_handle;
static uint32_t cv_pending_mid;
static uint32_t cv_last_dfmt = 10u;   // data format of the last built frame: the history holds that format
static int cv_busy, cv_fault, cv_reported_mid, cv_need_cold = 1;   /* cv_fault: 1 native for the session, 2 submit
                                                                       failure, retry pending (canvas_setup) */
/* Why the canvas shows native frames (review item 7): scanout format / size / pitch changed after activation or the
   pool is not ready (one line per episode, again every 30 s, one line when it runs again); frames skipped while the
   previous canvas frame is still on the GPU (gpu_busy_skips in PASSES, a frame stuck for 90 frames is logged once);
   submit failures (retry after 2 / 4 / 8 s, at most CV_RETRY_MAX times, only when the failed frame finished). */
#define CV_RETRY_MAX 3u
static uint32_t cv_stop_why, cv_stop_n, cv_stop_seq, cv_busy_skips, cv_busy_run, cv_retries;
static uint64_t cv_stop_t, cv_fault_t;
static uint64_t cv_cpu, cv_first_cpu, cv_first_gpu, cv_last_gpu, cv_last_cpu;
static uint64_t cv_pass_ticks[CV_COUNT], cv_fence_ticks;
static uint32_t cv_samples, cv_copies, cv_rate;

/* Unified GPU budget governor: selects the synthesis tier {0: FULL, 1: LITE, 2: CHEAP, 3: OFF} for all modes.
   GOVFULL (2026-11-27): the top tier is the default and sticky; a step down needs harm that generation causes and that
   a player feels, measured over windows long enough to average out the game's own jitter.
   Measure: the game's real frame rate = the mean period over a long window (CV_GOV_LONG blocks of 24 frames: 96 frames,
   ~3.2 s at 30 fps). Its excess over the game's own period (33.37 / 16.68 ms) is the time lost to frames shown twice.
   The period is the time between the game's submits: their jitter cancels in the mean (a 36 ms frame is followed by a
   31 ms one and the flip keeps its vblank) but not in a count of "late" frames - console 2026-11-27 CUSA08519: 5/24
   frames over period + 1/8 vblank at 30.0 flips/s, and the count rule (5 late more with FG than in the window without
   it, the window with FG being the one picked because it was late) sent the title to CHEAP for most of the session for
   its own jitter. A median does not see a game at 27 fps under vsync (33/33/50 ms); the mean does.
   Felt: CV_GOV_FELT_DIV = 1/24 of the period (1.39 ms at 30 fps: 30 -> 28.8 fps, one frame in twelve shown twice;
   beta11 CUSA00207 "plays like slow motion" was 35.4 ms with FG against 33.4 without: 2.0 ms); on time: under half.
   Suspicion: the long mean is over the period by the felt margin while the GPU did not wait for the game (slack median
   < 5 ms in every block of the window). Measurement: one window without generation (CV_GOV_OFFW blocks: 48 frames) for
   the tier it is on, then the tier's own fresh long window; the harm = min(before, after) - without (the window that
   raised the suspicion is the worst one by selection, the fresh one is not). Harm is our cost when it is >= felt AND >=
   2 standard errors of the difference of the two means (from the frames' own spread: a loading screen at 24 fps, half
   its frames 50 ms, leaves a 48-frame mean uncertain by ~1.2 ms). Our cost: one tier cheaper (the next tier of
   cv_gov_cheaper: LITE first where it is a tier), judged by its first long window against the same window without
   generation; still harmful: one more. Otherwise the game's own load: no step. The pause before the next window without
   generation: 30 s, after each verdict that changed nothing 60, 120, 240 s (one step back per 120 s without a
   suspicion); a game that got worse by the felt margin than at its verdict is measured again after 30 s. Windows
   without generation: 48 frames (1.6 s) each, at most 2 a minute, one per few minutes on a title late by itself.
   Up: on a cheaper tier on time for 15 s (doubling after a failed probe, up to 240 s), one tier up on probe, judged
   block by block against the tier below by the same harm rule (back as soon as it is significant), kept after its first
   long window. A cheaper tier measured as "the game's own load" probes up at once and then on the same pause while that
   verdict holds: CHEAP stays only while generation is the cause (review S2). */
enum { CV_GOV_FULL = 0u, CV_GOV_LITE = 1u, CV_GOV_CHEAP = 2u, CV_GOV_OFF = 3u, CV_GOV_WIN = 24u, CV_GOV_VB_US = 16683u,
       CV_GOV_LONG = 4u, CV_GOV_OFFW = 2u, CV_GOV_FELT_DIV = 24u };
#define CV_GOV_MEAS_GAP_US 30000000ull   /* the shortest time between two windows without generation */
#define CV_GOV_HOLD_US 60000000ull       /* the base pause before a verdict that changed nothing is measured again */
#define CV_GOV_PROBE_US 15000000ull      /* the base time on time on a cheaper tier before a probe up */
static uint32_t cv_gov_dt[CV_GOV_WIN], cv_gov_gpu[CV_GOV_WIN], cv_gov_slack[CV_GOV_WIN];
/* bound: the verdict of the last measurement: 1 the game's own load, 2 our cost on the cheapest tier there is */
static uint32_t cv_gov_n, cv_gov_pos, cv_gov_hold, cv_gov_tier, cv_gov_is60, cv_gov_bound;
static uint32_t cv_gov_backoff, cv_gov_probing, cv_gov_busy, cv_gov_pend_cold;
/* #83 (CUSA16596, beta19): the cheapest tier was tried after our cost and cost as much (20 fps with FG on both tiers,
   29.7 without): the revert called it the game's own load, so every later window without FG measured tier 0 again and
   tried tier 1 again (18 tier changes, the picture changing every few minutes). Such a verdict, by more than 4 x the
   felt margin, switches generation off for the session: no measurement, no probe up until cv_gov_reset (canvas set
   up again, govpin) */
static uint32_t cv_gov_off_all;
/* review of #81/#83: such a verdict is made only against a window without FG of its own, taken right after the trial
   (the window of the measurement before it was 2-3 windows old: a scene that got slower in between read as our cost);
   cv_gov_dear: that window is running, *_ex / *_v / *_gain: the trial it confirms. Never while a game-vector target
   waits for trust in the shadow (cv_gov_vpend, set by canvas_build): its frames are route 0 until trusted, and with
   FG off no shadow check runs, so route 1 would never be reached */
static uint32_t cv_gov_dear, cv_gov_vpend;
static int32_t cv_gov_dear_ex, cv_gov_dear_gain;
static uint64_t cv_gov_dear_v;
/* RELREVIEW2 S2: the tier a probe up raised to and kept (4: none). A measurement that later finds our cost on that very
   tier makes it a failed probe after all: the probe pause doubles (a game late by itself with a borderline cost went
   LITE -> FULL -> LITE every ~43 s: 42 tier changes and 14 windows without FG in 600 s) */
static uint32_t cv_gov_kept_up = 4u;
/* RELREVIEW2 S2: the cheapest tier last measured as our cost (4: none) and the game's own excess without FG then. While
   the game's own lateness is the same (within the felt margin), the "game's own load" probe up does not go to that
   tier or above: the verdict that it costs the player is still valid. A changed lateness (the load moved to the game:
   review S2 of RELREVIEW_1127) lifts it */
static uint32_t cv_gov_ceil = 4u;
/* GOVBUSY: times the busy-skip rule switched generation off (read by main.c's io thread for the "FG off" notice) */
static volatile uint32_t cv_gov_busy_off_n;
static uint32_t cv_busy_seq;   /* GOVBUSY: the game frame of the last busy skip (the C236 entry log cap) */
/* GOVBUSY4: generation that yields nothing without busy skips. Per canvas window (CV_WINDOW built frames, the PASSES
   line): copies that are not the static-scene copy (reset 1: B equal to A) and built frames with a game period over
   66.7 ms (a loading stall: the hitch copy). A window counts when >= 95 % of its built frames are such copies and at
   most a tenth are stalls, on a 30 fps title outside pc-lite; CV_GOV_COPIES_RUN windows in a row (60 s at 30 fps)
   switch generation off like the busy rule. Tester logs beta14 (port/scan/govbusy/r4/windows_dist.txt): sessions that
   generate have runs of >= 95 % copy windows of at most 12 (CUSA23264; 7 CUSA16195, 5 CUSA18534); the copies-only
   ones 146 (CUSA03041), 236 (CUSA00076), 85 (CUSA00419) */
enum { CV_GOV_COPIES_RUN = 20u };
/* GOVBUSY5 (RELREVIEW4 finding 1, console 2026-11-29 CUSA00411 auto-20261129-163327 :1847-1856: tier 0 -> 2 -> OFF
   within 0.25 s on one burst; earlier runs auto-20261120-035146, -20261127-145851, -211734: bursts of 2 canvas windows
   with 33-59 skips of 90 at the same place of the route, then 0). A busy step is judged on the frames of the new tier:
   - after a busy step the next CV_GOV_BUSY_GUARD built frames add no busy evidence: the previous tier's frame is still
     queued behind up to 4 pending flips (LATENCY "pending max 4") + the canvas frame in flight = 5, x 1.6 -> the
     existing leaky threshold 8;
   - after a busy step, the next busy step (to a cheaper tier or to OFF, outside a probe) needs CV_GOV_BUSY_WINS
     completed canvas windows in a row on the new tier with busy skips >= a third of its built frames, then the leaky
     count again: a 2-window burst steps once at most; the steady alternation of CUSA10249 (45 skips per 90, every
     window) goes on after the third window. A window with fewer skips ends that (cv_gov_busy_stepped);
   - a probe up from OFF that fails by busy skips steps back at once (its own frames: nothing is pending at a probe);
   - the busy OFFs count as one chain (busy_memo.h: the 2nd OFF writes the classic memo) only while generation never
     held for CV_GOV_HOLD_US (60 s) after a probe: two bursts far apart start a new chain each */
enum { CV_GOV_BUSY_GUARD = 8u, CV_GOV_BUSY_WINS = 2u };
static uint32_t cv_gov_busy_guard, cv_gov_busy_wins, cv_gov_busy_stepped, cv_gov_busy_built, cv_gov_busy_skips;
static void cv_gov_busy_clear(void)
{
    cv_gov_busy_guard = cv_gov_busy_wins = cv_gov_busy_stepped = cv_gov_busy_built = cv_gov_busy_skips = 0u;
}
static uint64_t cv_gov_gen_t;   /* when a probe up from OFF was kept (0: not since the last OFF) */
static void cv_gov_busy_off_count(uint64_t now)
{
    if (cv_gov_gen_t && now >= cv_gov_gen_t && now - cv_gov_gen_t >= CV_GOV_HOLD_US)
        __atomic_store_n(&cv_gov_busy_off_n, 0u, __ATOMIC_RELEASE);   /* generation held a minute: a new chain */
    __atomic_add_fetch(&cv_gov_busy_off_n, 1u, __ATOMIC_RELEASE);
    cv_gov_gen_t = 0ull;
}
static uint32_t cv_copies_static, cv_win_stall, cv_gov_copies_run;
/* GOVDEPTH (stability 2026-12-10, console CUSA04865): a game that keeps 2 frames in flight leaves our label pending at
   its next submit, so every second frame is a busy skip although the canvas costs 0.861 ms of a 33.3 ms period (PASSES
   gpu_busy_skips 89 of 90, LOOP game GPU done +42.6 ms): the leaky count reached 8, FG went off and the second busy
   OFF wrote classic-<title>.auto + netpool-<title>.nopool. With /data/bb_probe/gov_depth (plugin_load reads it once
   into cv_gov_depth_on) a busy skip counts toward the step-down only when the measured canvas GPU time (cv_lp_canvas_us,
   the last PASSES window) is over a quarter of the game period; otherwise the frame stays native (the CPU skip), the
   tier, the busy OFF count and so the classic memo / .nopool stay. No window measured yet (cv_lp_canvas_us 0: cleared on
   a tier change and in canvas_forget_pool, so the cost is unknown): counted, as without the flag. Without the
   file every skip counts, as before.
   GOVDEPTH2 (console 2026-12-11 pro-final15 b1, CUSA04865): the probe up (and every tier change) clears cv_lp_canvas_us,
   so its first skips counted as unknown and 4 of them took the probe straight back to OFF: the 2nd busy OFF wrote
   classic-<title>.auto + .nopool all the same. With the flag the last measured cost of this pool (cv_gov_depth_last_us,
   kept at the PASSES line, cleared in canvas_forget_pool) stands in for an unknown one. cv_gov_depth_win: skips not
   counted in the running canvas window, cv_gov_depth_cwin: skips counted there with the flag on (read by the GOVBUSY4
   copy rule: no memo only for a window with no counted skip; both cleared with cv_lp_canvas_us on a tier change / probe
   up). cv_gov_depth_off_n: copies OFFs without memo (main.c's io thread: the FG-off notice, never the memo) */
static volatile int cv_gov_depth_on = 0;
static uint64_t cv_gov_depth_t;
static uint32_t cv_gov_depth_n, cv_gov_depth_last_us, cv_gov_depth_win, cv_gov_depth_cwin;
static volatile uint32_t cv_gov_depth_off_n;
static int cv_gov_depth_counts(uint32_t dt_us)
{
    if (!__atomic_load_n(&cv_gov_depth_on, __ATOMIC_RELAXED)) return 1;
    uint32_t per = (dt_us >= 4000u && dt_us <= 100000u) ? dt_us : 33333u;
    uint32_t cv_us = __atomic_load_n(&cv_lp_canvas_us, __ATOMIC_RELAXED);
    if (!cv_us) cv_us = cv_gov_depth_last_us;   /* GOVDEPTH2: unknown after a probe / tier change: the last known cost */
    if (!cv_us || (uint64_t)cv_us * 4u > per) { cv_gov_depth_cwin++; return 1; }   /* unknown = count (the old behaviour) */
    cv_gov_depth_n++;
    cv_gov_depth_win++;
    uint64_t now = sceKernelGetProcessTime();
    if (!cv_gov_depth_t || now - cv_gov_depth_t >= 10000000ull) {   /* one line per 10 s at most */
        cv_gov_depth_t = now;
        lg("CANVAS: gov_depth: busy step-down suppressed, canvas GPU %u us <= 25 %% of the period %u us (the game keeps "
           "frames in flight): %u skips not counted\n", cv_us, per, cv_gov_depth_n);
        cv_gov_depth_n = 0u;
    }
    return 0;
}
static int32_t cv_gov_ceil_off;
static uint32_t cv_gov_meas, cv_gov_meas_backoff, cv_gov_meas_tier;
/* trial 2: a cheaper tier judged after our cost on trial_from; 3: the measured tier's own fresh window; a probe up is
   cv_gov_probing (trial_from = the tier below) */
static uint32_t cv_gov_trial, cv_gov_trial_from;
/* the sums of the periods of the last CV_GOV_LONG blocks of 24 frames and their frames shown twice; blocks since the
   window was cleared */
static uint32_t cv_gov_blk[CV_GOV_LONG], cv_gov_dbl[CV_GOV_LONG], cv_gov_nblk;
static uint64_t cv_gov_sq[CV_GOV_LONG];   /* the sums of the squared periods of the blocks */
static uint32_t cv_gov_slk[CV_GOV_LONG];  /* the median GPU slack of the blocks (us) */
/* mean excess over the period (us): the long window that raised the suspicion, the window without generation, the
   tier below a probe, the game's own load at its verdict, the tier a trial stepped from; *_v: variance (us^2) */
static int32_t cv_gov_before, cv_gov_off_ex, cv_gov_base, cv_gov_verdict, cv_gov_from_ex;
static uint64_t cv_gov_before_v, cv_gov_off_v, cv_gov_base_v, cv_gov_from_v;
static uint64_t cv_gov_down_t, cv_gov_meas_t, cv_gov_ok_t, cv_gov_susp_t;
/* PACEFIX: the time our pacer held the game in the hook on its last FG frame (us; written by the game thread in
   main.c after the pace wait, pre- or post-submit), its per-frame ring and the median of every block. A window where
   the pacer holds the game for half the period or more is a pacing cost, not a GPU one: the game waited for our
   release on the CPU, a cheaper tier cannot shorten that (console 2026-11-27 CUSA08519: OURS regime, pace 24 ms,
   29.0 fps on tier 0, 1 and 2 alike) */
static volatile uint32_t cv_gov_hold_now;
static uint32_t cv_gov_holdr[CV_GOV_WIN], cv_gov_hblk[CV_GOV_LONG];
/* PACEFIX: FG came back after a window without it (or a probe up from off): the first CV_GOV_SETTLE_US are not
   judged - without FG there is no pacing, the flip queue drains and the pacer re-locks into its regime */
#define CV_GOV_SETTLE_US 2000000ull
static uint64_t cv_gov_settle_t;
static uint32_t cv_gov_meas_n;   /* windows without generation so far (log) */
/* C236T2: 1 = the governor's CHEAP on route 0 was decided ON the 2.36 tier (measured / judged / busy skips there);
   0 = a CHEAP that came from the vector route (route 1) is no verdict on the 2.36 tier (console 20:27: egomo vectors
   stepped the tier down, then the frames without vectors stayed on own-flow tiers) */
static uint32_t cv_gov_c236_dear;
#ifdef CV_OTABLE
/* Own-flow GPU budget tiers (CV_GOV_FULL=0, CV_GOV_LITE=1, CV_GOV_CHEAP=2): seamless warm switching without copy-B.
   enc_stale: encode_0_3_float missed frame A's features on CHEAP (refreshed via t[62] bit 0 in cut_pause).
   zev_stale: zero_evidence4 was not updated by zero_q on LITE/CHEAP (zeroed via t[62] bit 1 in lk_mix).
   pyr_seq:   last seq where LITE/CHEAP wrote persistent 30x17 pyr_prev with reset==0 (seeds CHEAP tr_seed30). */
static uint32_t cv_own_enc_stale, cv_own_zev_stale, cv_own_pyr_seq, cv_own_pend_active, cv_own_pend_tier, cv_own_logged;
#endif

static uint32_t cv_gov_med24(const uint32_t *in, uint32_t *p25_out)
{
    uint32_t s[CV_GOV_WIN];
    for (uint32_t i = 0; i < CV_GOV_WIN; ++i) s[i] = in[i];
    for (uint32_t i = 1; i < CV_GOV_WIN; ++i) {
        uint32_t x = s[i], j = i;
        while (j && s[j - 1u] > x) { s[j] = s[j - 1u]; --j; }
        s[j] = x;
    }
    if (p25_out) *p25_out = s[CV_GOV_WIN / 4u];
    return (s[CV_GOV_WIN / 2u - 1u] + s[CV_GOV_WIN / 2u]) / 2u;
}
static void cv_gov_clear_win(void)
{
    cv_gov_n = cv_gov_pos = cv_gov_hold = cv_gov_busy = cv_gov_nblk = 0u; cv_gov_ok_t = 0ull;
}
static void cv_gov_reset(void)
{
    cv_gov_clear_win(); cv_gov_tier = cv_gov_is60 = cv_gov_bound = 0u;
    cv_gov_backoff = cv_gov_probing = cv_gov_pend_cold = 0u; cv_gov_down_t = 0ull; cv_gov_kept_up = 4u; cv_gov_ceil = 4u; cv_gov_ceil_off = 0;
    cv_gov_meas = cv_gov_meas_backoff = cv_gov_meas_tier = 0u; cv_gov_meas_t = 0ull;
    cv_gov_trial = cv_gov_trial_from = 0u;
    cv_gov_before = cv_gov_off_ex = cv_gov_base = cv_gov_verdict = cv_gov_from_ex = 0;
    cv_gov_before_v = cv_gov_off_v = cv_gov_base_v = cv_gov_from_v = 0u; cv_gov_susp_t = 0ull; cv_gov_settle_t = 0ull;
    cv_gov_c236_dear = 0u; cv_gov_off_all = cv_gov_dear = 0u;
    cv_gov_busy_clear(); cv_gov_gen_t = 0ull;   /* GOVBUSY5 */
}
/* the mean excess of the period over the game's own period t_nat in the last nb blocks (us; negative: faster) and
   the variance of that mean (us^2: the spread of the periods over the frame count) */
static int32_t cv_gov_ex(uint32_t nb, uint32_t t_nat, uint64_t *var_mean)
{
    uint64_t s = 0u, q = 0u, n = (uint64_t)nb * CV_GOV_WIN;
    for (uint32_t i = 0; i < nb; ++i) {
        s += cv_gov_blk[(cv_gov_nblk - 1u - i) % CV_GOV_LONG]; q += cv_gov_sq[(cv_gov_nblk - 1u - i) % CV_GOV_LONG];
    }
    uint64_t m = s / n, m2 = m * m, eq = q / n;
    if (var_mean) *var_mean = (eq > m2 ? eq - m2 : 0u) / n;
    return (int32_t)m - (int32_t)t_nat;
}
/* our cost: the harm is felt and beyond 2 standard errors of the difference of the two means */
static int cv_gov_harm(int32_t harm, int32_t felt, uint64_t var_a, uint64_t var_b)
{
    return harm >= felt && (uint64_t)((int64_t)harm * harm) >= 4u * (var_a + var_b);
}
static uint32_t cv_gov_dbl_n(uint32_t nb)
{
    uint32_t s = 0u;
    for (uint32_t i = 0; i < nb; ++i) s += cv_gov_dbl[(cv_gov_nblk - 1u - i) % CV_GOV_LONG];
    return s;
}
/* one window without generation for the tier it is on */
static void cv_gov_measure(uint64_t now, int32_t before, uint64_t before_v)
{
    cv_gov_meas = 1u; cv_gov_meas_tier = cv_gov_tier; cv_gov_before = before; cv_gov_before_v = before_v; cv_gov_meas_n++;
    cv_gov_tier = CV_GOV_OFF; cv_gov_trial = 0u; cv_gov_meas_t = now; cv_gov_clear_win();
}
static uint32_t cv_gov_down(uint32_t next, uint64_t now)
{
    uint32_t prev = cv_gov_tier; cv_gov_tier = next;
    cv_gov_trial = 0u;   /* a step down from outside the trial ends it: its window would judge another tier (review) */
    if (cv_gov_probing && cv_gov_backoff < 4u) cv_gov_backoff++;
    cv_gov_probing = 0u; cv_gov_down_t = now; cv_gov_clear_win(); cv_gov_busy_clear();
    __atomic_store_n(&cv_lp_canvas_us, 0u, __ATOMIC_RELAXED);   /* measured on the old tier: unknown until the next window */
    cv_gov_depth_win = cv_gov_depth_cwin = 0u;   /* GOVDEPTH2: the old tier's skips */
    return prev;
}
static uint32_t cv_gov_route_id;
/* NOCHEAP (owner decision 2026-12-01): frames without confirmed game vectors (route 0; confirmed game vectors,
   confirmed cam_mv / egomo bound to the game-vector slot, pc-lite and c2 are route 1) use only tier 0 and tier 1
   (ladder 0 -> 1 -> OFF); tier 2 (own-flow CHEAP) stays off on route 0 and unchanged on route 1. */
static int cv_gov_no_vec(void)
{
    return cv_gov_route_id == 0u;
}
/* C236T2 / NOCHEAP: on frames without confirmed game vectors (route 0) when the 2.36 tier can run, tier 0 (FULL) runs
   the 2.36 passes, tier 1 (LITE) runs own-flow LITE (cv_lite_order), then OFF where OFF is a tier (60 fps / busy).
   Route 1 (confirmed game vectors, cam_mv / egomo, pc-lite, c2) keeps FULL, LITE, CHEAP unchanged. */
static int cv_gov_c236_route(void)
{
#if CV_C236
    return cv_gov_no_vec() && cv_c236_frame_ok();
#else
    return 0;
#endif
}
/* the next cheaper tier this mode has, or the same tier when there is none: pc-lite has full and off only, route 0
   (no confirmed game vectors) has 0 -> 1 -> off, and off is a tier for the late-frame rule only at 60 fps / pc-lite */
static uint32_t cv_gov_cheaper(uint32_t t)
{
    uint32_t cheap = g_cv_lite >= 3 ? CV_GOV_FULL : cv_gov_no_vec() ? CV_GOV_LITE : CV_GOV_CHEAP;
    if (t < cheap) return t + 1u;
    if (t >= CV_GOV_OFF) return t;
    return (cv_gov_is60 || g_cv_lite >= 3) ? (uint32_t)CV_GOV_OFF : cheap;
}
/* the next dearer tier (a probe up): the inverse of cv_gov_cheaper */
static uint32_t cv_gov_dearer(uint32_t t)
{
    if (t == CV_GOV_OFF && g_cv_lite >= 3) return CV_GOV_FULL;
    if (t == CV_GOV_OFF && cv_gov_no_vec()) return CV_GOV_LITE;
    if (t == CV_GOV_CHEAP && cv_gov_no_vec()) return CV_GOV_LITE;
    return t > CV_GOV_FULL ? t - 1u : t;
}
/* the motion source of the finished frame: 0 the own flow, 1 anything else (game vectors, pc-lite, c2). A trial or a
   probe compares the period on one tier with another window; frames of another source in its window would be charged
   to the tier (review), so a change of the source ends it: a probe on the tier below, a trial down on the cheaper
   tier (the one it started from was measured too dear) */
static void cv_gov_route(uint32_t r)
{
    if (r == cv_gov_route_id) return;
    cv_gov_route_id = r;
    if (cv_gov_off_all) {   /* the verdict was on the other source's tiers */
        cv_gov_off_all = 0u; cv_gov_clear_win();
        lg("CANVAS: budget governor: the motion source changed: FG is no longer off for the session\n");
    }
    if (cv_gov_trial || cv_gov_probing) {
        if (cv_gov_probing) cv_gov_tier = cv_gov_trial_from;
        cv_gov_trial = cv_gov_probing = 0u; cv_gov_clear_win();
    }
    /* C236T2 / NOCHEAP: frames without confirmed vectors never stay on CHEAP (tier 2): back to the 2.36 tier if a
       vector-route step was never measured on the 2.36 tier, else tier 1 (LITE). */
    if (cv_gov_no_vec() && (cv_gov_tier == CV_GOV_LITE || cv_gov_tier == CV_GOV_CHEAP) &&
        !cv_gov_c236_dear && cv_gov_c236_route()) {
        uint32_t prev = cv_gov_tier;
        cv_gov_tier = CV_GOV_FULL;
        cv_gov_bound = 0u; cv_gov_clear_win(); cv_gov_busy_clear();
        lg("CANVAS: budget governor: no game vectors: back to the 2.36 tier (tier %u was decided on the vector route, "
           "never measured on the 2.36 tier)\n", prev);
    } else if (cv_gov_no_vec() && cv_gov_tier == CV_GOV_CHEAP) {
        cv_gov_tier = CV_GOV_LITE;
        cv_gov_bound = 0u; cv_gov_clear_win(); cv_gov_busy_clear();
        lg("CANVAS: budget governor: no game vectors: tier 2 -> 1 (CHEAP disabled without game vectors)\n");
    }
}
/* after any governor decision on route 0: did it step from the 2.36 tier to its cheaper tier (a verdict on the tier) */
static void cv_gov_c236_track(uint32_t t0)
{
    if (!cv_gov_c236_route()) return;
    if (cv_gov_tier == CV_GOV_FULL) cv_gov_c236_dear = 0u;
    else if (cv_gov_tier == CV_GOV_LITE && t0 != CV_GOV_LITE) cv_gov_c236_dear = 1u;
}
/* test switch, live /data/bb_probe/govpin (any content; read by cv_gov_pin_io): the governor is held on tier 0 (FULL:
   the 2.36 tier on a title without game vectors) whatever the frame times say - to see the tier without its steps to
   CHEAP. Late frames are then not answered. No file = the governor as it is. */
static volatile uint32_t cv_gov_pin;
static uint32_t cv_gov_pin_was;
static uint64_t cv_gov_pin_t;
/* io thread, every 2 s, in every canvas mode (the own-flow tiers too, not only the 2.36 tier) */
static void __attribute__((unused)) cv_gov_pin_io(void)
{
    uint64_t now = sceKernelGetProcessTime();
    if (cv_gov_pin_t && now - cv_gov_pin_t < 2000000u) return;
    cv_gov_pin_t = now;
    FILE *g = fopen("/data/bb_probe/govpin", "r");
    if (g) fclose(g);
    __atomic_store_n(&cv_gov_pin, g ? 1u : 0u, __ATOMIC_RELEASE);
}
static uint32_t cv_gov_isqrt(uint64_t v)   /* for the log */
{
    uint64_t r = v, x = v ? (v >> 1) + 1u : 0u;
    while (x < r) { r = x; x = (x + v / x) >> 1; }
    return (uint32_t)r;
}
/* fps of a mean period excess, x10, for the log */
static uint32_t cv_gov_fps10(int32_t ex, uint32_t t_nat)
{
    int64_t p = (int64_t)t_nat + ex;
    return p > 0 ? (uint32_t)(10000000ll / p) : 0u;
}
static void cv_gov_sample(uint64_t now, uint32_t dt_us, uint32_t gpu_us, uint32_t slack_us)
{
    if (__atomic_load_n(&cv_gov_pin, __ATOMIC_ACQUIRE)) {
        if (!cv_gov_pin_was || cv_gov_tier != CV_GOV_FULL) {
            cv_gov_reset(); cv_gov_pin_was = 1u;
            lg("CANVAS: budget governor: pinned on tier 0 (/data/bb_probe/govpin): no measurements, no steps\n");
        }
        return;
    }
    if (cv_gov_pin_was) {
        cv_gov_pin_was = 0u; cv_gov_reset();
        lg("CANVAS: budget governor: pin removed, starting again from tier 0\n");
    }
    if (dt_us < 4000u || dt_us > 100000u) return;
    cv_gov_dt[cv_gov_pos] = dt_us; cv_gov_gpu[cv_gov_pos] = gpu_us; cv_gov_slack[cv_gov_pos] = slack_us;
    cv_gov_holdr[cv_gov_pos] = cv_gov_tier == CV_GOV_OFF ? 0u : __atomic_load_n(&cv_gov_hold_now, __ATOMIC_RELAXED);
    cv_gov_pos = (cv_gov_pos + 1u) % CV_GOV_WIN;
    if (cv_gov_n < CV_GOV_WIN) cv_gov_n++;
    if (++cv_gov_hold < CV_GOV_WIN) return;   /* a block of 24 frames: the whole ring */
    cv_gov_hold = 0u;
    uint32_t p25 = 0u, med = cv_gov_med24(cv_gov_dt, &p25), gpu_med = cv_gov_med24(cv_gov_gpu, 0);
    uint32_t was60 = cv_gov_is60;
    if (p25 < (CV_GOV_VB_US * 3u) / 2u) cv_gov_is60 = 1u;
    else if (cv_gov_tier >= (cv_gov_no_vec() ? CV_GOV_LITE : CV_GOV_CHEAP) && p25 >= (CV_GOV_VB_US * 7u) / 4u) cv_gov_is60 = 0u;
    if (cv_gov_is60 != was60) {   /* the game's own rate changed: frames of the old rate do not count */
        /* a measurement, trial or probe across the change would compare periods of two different rates: it is
           cancelled, the tier it started from works again and the windows are collected anew (review) */
        if (cv_gov_meas) {
            cv_gov_meas = 0u; cv_gov_tier = cv_gov_meas_tier;
            __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
        }
        if (cv_gov_probing) cv_gov_tier = cv_gov_trial_from;   /* a trial down stays on the cheaper tier */
        cv_gov_trial = cv_gov_probing = 0u; cv_gov_bound = 0u;  /* verdicts at the old rate say nothing */
        cv_gov_dear = 0u;
        if (cv_gov_off_all) {
            cv_gov_off_all = 0u;
            lg("CANVAS: budget governor: the game's own rate changed: FG is no longer off for the session\n");
        }
        cv_gov_clear_win();
        return;
    }
    if (cv_gov_off_all) return;
    uint32_t t_nat = cv_gov_is60 ? CV_GOV_VB_US : (2u * CV_GOV_VB_US);
    int32_t felt = (int32_t)(t_nat / CV_GOV_FELT_DIV);
    uint32_t sum = 0u, dbl = 0u;
    uint64_t sq = 0u;
    for (uint32_t i = 0; i < CV_GOV_WIN; ++i) {
        sum += cv_gov_dt[i]; sq += (uint64_t)cv_gov_dt[i] * cv_gov_dt[i];
        if (cv_gov_dt[i] > t_nat + CV_GOV_VB_US / 2u) dbl++;
    }
    cv_gov_blk[cv_gov_nblk % CV_GOV_LONG] = sum; cv_gov_sq[cv_gov_nblk % CV_GOV_LONG] = sq;
    cv_gov_dbl[cv_gov_nblk % CV_GOV_LONG] = dbl; cv_gov_slk[cv_gov_nblk % CV_GOV_LONG] = cv_gov_med24(cv_gov_slack, 0);
    cv_gov_hblk[cv_gov_nblk % CV_GOV_LONG] = cv_gov_med24(cv_gov_holdr, 0);
    cv_gov_nblk++;   /* 32 bits: 4e9 blocks; a saturated count froze the ring (review RR2: after ~14.5 h at 30 fps) */
    /* the GPU time is an estimate until the timestamps are calibrated: it is only logged, never decides anything */
    const char *gpu_est = cv_rate ? "" : " estimated";
    if (cv_gov_meas) {   /* the window without generation */
        if (cv_gov_nblk < CV_GOV_OFFW) return;
        cv_gov_off_ex = cv_gov_ex(CV_GOV_OFFW, t_nat, &cv_gov_off_v);
        cv_gov_meas = 0u;
        if (cv_gov_dear) {
            uint32_t t = cv_gov_meas_tier, f = cv_gov_fps10(cv_gov_dear_ex, t_nat);
            int32_t harm = cv_gov_dear_ex - cv_gov_off_ex;
            int all = cv_gov_harm(harm, felt, cv_gov_dear_v, cv_gov_off_v) && harm > 4 * felt;
            cv_gov_dear = 0u; cv_gov_clear_win(); cv_gov_down_t = now;
            if (all) { cv_gov_tier = CV_GOV_OFF; cv_gov_off_all = 1u; cv_gov_bound = 2u; }
            else {
                cv_gov_tier = cv_gov_trial_from; cv_gov_bound = 1u;
                cv_gov_verdict = cv_gov_dear_ex > cv_gov_from_ex ? cv_gov_dear_ex : cv_gov_from_ex;
                if (cv_gov_meas_backoff < 3u) cv_gov_meas_backoff++;
                __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
            }
            lg("CANVAS: budget governor: trial of tier %u: %u.%u fps with FG, %u.%u fps in its own window without FG: FG "
               "costs %d us, %d us faster than tier %u (felt from %d us): %s, tier %u\n", t, f / 10u, f % 10u,
               cv_gov_fps10(cv_gov_off_ex, t_nat) / 10u, cv_gov_fps10(cv_gov_off_ex, t_nat) % 10u, harm,
               cv_gov_dear_gain, cv_gov_trial_from, felt,
               all ? "every tier costs the game's frame rate: FG off for the session (until the canvas is set up again)"
                   : "not confirmed (the game got slower by itself), back", cv_gov_tier);
            return;
        }
        cv_gov_tier = cv_gov_meas_tier;
        cv_gov_trial = 3u; cv_gov_trial_from = cv_gov_meas_tier; cv_gov_clear_win();
        cv_gov_settle_t = now + CV_GOV_SETTLE_US;
        __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
        lg("CANVAS: budget governor: without FG %u frames: %u.%u fps (%u shown twice), with FG on tier %u before: %u.%u "
           "fps: back on tier %u for its own fresh window\n", CV_GOV_OFFW * CV_GOV_WIN,
           cv_gov_fps10(cv_gov_off_ex, t_nat) / 10u, cv_gov_fps10(cv_gov_off_ex, t_nat) % 10u, cv_gov_dbl_n(CV_GOV_OFFW),
           cv_gov_meas_tier, cv_gov_fps10(cv_gov_before, t_nat) / 10u, cv_gov_fps10(cv_gov_before, t_nat) % 10u,
           cv_gov_tier);
        return;
    }
    if ((cv_gov_trial == 3u || cv_gov_probing) && cv_gov_settle_t && now < cv_gov_settle_t + 5000000ull) {
        /* FG just came back: not judged yet; the block that holds the end of the settle is dropped too */
        if (now >= cv_gov_settle_t) cv_gov_settle_t = 0ull;
        cv_gov_nblk = 0u;
        return;
    }
    uint32_t nb = cv_gov_nblk < CV_GOV_LONG ? cv_gov_nblk : CV_GOV_LONG;
    uint64_t vm = 0u;
    int32_t ex = cv_gov_ex(nb, t_nat, &vm);
    uint32_t fps = cv_gov_fps10(ex, t_nat), nd = cv_gov_dbl_n(nb);
    if (cv_gov_probing) {   /* the probe against the tier below it: back as soon as the harm is significant */
        uint32_t up = cv_gov_tier;
        int back = ex >= felt && cv_gov_harm(ex - cv_gov_base, felt, vm, cv_gov_base_v);
        if (!back && nb < CV_GOV_LONG) return;
        cv_gov_probing = 0u;
        if (back) { cv_gov_tier = cv_gov_trial_from; if (cv_gov_backoff < 4u) cv_gov_backoff++; cv_gov_kept_up = 4u; }
        else {
            if (cv_gov_backoff) cv_gov_backoff--;
            cv_gov_kept_up = up;
            if (cv_gov_trial_from == CV_GOV_OFF) cv_gov_gen_t = now;   /* GOVBUSY5: generation held after a busy OFF */
        }
        cv_gov_down_t = now; cv_gov_clear_win();
        if (back && cv_gov_tier == CV_GOV_OFF) __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
        lg("CANVAS: budget governor: probe of tier %u: %u.%u fps (%u of %u shown twice, gpu %u us%s) against %u.%u fps on "
           "tier %u: %s, tier %u\n", up, fps / 10u, fps % 10u, nd, nb * CV_GOV_WIN, gpu_med, gpu_est,
           cv_gov_fps10(cv_gov_base, t_nat) / 10u, cv_gov_fps10(cv_gov_base, t_nat) % 10u, cv_gov_trial_from,
           back ? "our cost, back" : "kept", cv_gov_tier);
        return;
    }
    if (cv_gov_trial) {   /* 3: the measured tier's own fresh window; 2: a cheaper tier after our cost */
        /* our cost is taken from 2 blocks on once it is significant there; a verdict that it fits needs the long
           window */
        uint32_t t = cv_gov_tier, kind = cv_gov_trial, next = cv_gov_cheaper(t);
        int use_before = kind == 3u && cv_gov_before < ex;
        int32_t with = use_before ? cv_gov_before : ex, harm = with - cv_gov_off_ex;
        uint64_t with_v = use_before ? cv_gov_before_v : vm;
        int ours = cv_gov_harm(harm, felt, vm, cv_gov_off_v);
        int32_t gain = kind == 2u ? cv_gov_from_ex - ex : 0;
        int helped = kind == 2u && cv_gov_harm(gain, felt, cv_gov_from_v, vm);
        int wait_gain = kind == 2u && next == t && gain >= felt && !helped;
        if (nb < CV_GOV_LONG && (!(ours && nb >= CV_GOV_OFFW) || wait_gain)) return;
        cv_gov_trial = 0u;
        /* PACEFIX: the period stretched while our pacer held the game half of it in the hook: the game waited for us
           on the CPU, not for our GPU work - a pacing cost. Logged, no step (a trial down goes back up: the cheaper
           tier cannot shorten it); measured again like the game's own load */
        uint32_t hold_w = 0u;
        for (uint32_t i = 0; i < nb; ++i) hold_w += cv_gov_hblk[(cv_gov_nblk - 1u - i) % CV_GOV_LONG];
        hold_w /= nb;
        /* GOVBUSY2 (RELREVIEW3 item 1): only a harm that repeated frames at the pacer can explain. Measured: 6.4-6.8 %
           of the reals shown twice (one refresh each) = 29.0 instead of 30.0 fps; against the window without FG 1.7-3.6
           ms (console L:1623 2030 us, L:2032 3551 us), the worst OURS 2 s window 26.5 fps = 4.9 ms. Bound 4 x felt
           (t_nat / 6: 5.56 ms at 30 fps = a third of the pairs one refresh longer; 2.78 ms at 60 fps = a third of the
           frames). Above it the normal "our cost" path runs as before PACEFIX */
        if (ours && hold_w >= t_nat / 2u && harm <= 4 * felt) {
            if (kind == 2u) cv_gov_tier = cv_gov_trial_from;
            cv_gov_bound = 1u; cv_gov_verdict = ex; cv_gov_down_t = now;
            if (cv_gov_meas_backoff < 3u) cv_gov_meas_backoff++;
            cv_gov_clear_win();
            lg("CANVAS: budget governor: %s tier %u: %u.%u fps with FG, %u.%u fps without FG: the period is %d us longer "
               "while our pacer holds the game %u us per frame: pacing cost, not GPU (a cheaper tier cannot shorten it): "
               "no step, tier %u\n", kind == 3u ? "measured" : "trial of", t, fps / 10u, fps % 10u,
               cv_gov_fps10(cv_gov_off_ex, t_nat) / 10u, cv_gov_fps10(cv_gov_off_ex, t_nat) % 10u, harm, hold_w,
               cv_gov_tier);
            return;
        }
        if (ours && kind == 3u && t == cv_gov_kept_up) {   /* the kept probe was our cost after all: it failed late */
            cv_gov_backoff = cv_gov_backoff + 2u > 4u ? 4u : cv_gov_backoff + 2u;
            cv_gov_kept_up = 4u;
        }
        /* GOVTRIAL: a trial of a cheaper tier (kind 2) keeps that tier only when it fits (harm < felt) or is
           measurably faster than the tier it came from (gain >= felt and >= 2 SE); if the trial did not help, go back
           to cv_gov_trial_from at once and treat the load as not ours for this episode */
        int fits = kind == 2u && !ours && (harm < felt || helped);
        int all_dear = kind == 2u && ours && next == t && !helped && harm > 4 * felt && !cv_gov_vpend;
        int revert = kind == 2u && !fits && !(ours && next != t) && !(ours && helped) && !all_dear;
        if (ours && (next == CV_GOV_OFF || (next == t && (kind == 3u || helped)))) {
            cv_gov_ceil = t; cv_gov_ceil_off = cv_gov_off_ex;
        } else if (kind == 2u && (fits || helped)) {
            cv_gov_ceil = cv_gov_dearer(t); cv_gov_ceil_off = cv_gov_off_ex;
        }
        if (ours && next != t) {
            if (kind == 3u || helped) { cv_gov_trial_from = t; cv_gov_from_ex = with; cv_gov_from_v = with_v; }
            cv_gov_tier = next; cv_gov_bound = 0u; cv_gov_down_t = now; cv_gov_busy_clear();
            if (next != CV_GOV_OFF) cv_gov_trial = 2u;
            else { cv_gov_bound = 2u; cv_gov_meas_backoff = 0u; }
        } else if (all_dear) {
            cv_gov_dear = 1u; cv_gov_dear_ex = ex; cv_gov_dear_v = vm; cv_gov_dear_gain = gain;
            cv_gov_measure(now, ex, vm); cv_gov_busy_clear();
        } else if (revert) {
            cv_gov_tier = cv_gov_trial_from; cv_gov_bound = 1u;
            cv_gov_verdict = ex > cv_gov_from_ex ? ex : cv_gov_from_ex;
            if (cv_gov_meas_backoff < 3u) cv_gov_meas_backoff++;
            cv_gov_down_t = now; cv_gov_busy_clear();
        } else if (ours || kind == 3u) {   /* a verdict that changes nothing: the next measurement waits longer */
            cv_gov_bound = ours ? 2u : 1u; cv_gov_verdict = ex;
            if (cv_gov_meas_backoff < 3u) cv_gov_meas_backoff++;
            /* the game's own load on a cheaper tier: the dearer tier costs the player nothing more while the game is
               late by itself - the normal probe up runs while this verdict holds (review S2: a tier stepped down for
               our cost stayed on CHEAP for as long as the game was late), after the normal probe pause from now
               (RELREVIEW2 S2: a probe at once oscillated on a borderline cost) */
            cv_gov_down_t = now;
        } else {   /* the cheaper tier fits: the one above it was our cost */
            cv_gov_bound = 0u; cv_gov_meas_backoff = 0u;
        }
        cv_gov_clear_win();
        if (all_dear)
            lg("CANVAS: budget governor: trial of tier %u: %u.%u fps (%u of %u shown twice) with FG, %u.%u fps without "
               "FG: FG costs %d us, %d us faster than tier %u (felt from %d us): every tier seems to cost the "
               "game's frame rate: one window without FG of its own to confirm\n", t, fps / 10u, fps % 10u, nd,
               nb * CV_GOV_WIN, cv_gov_fps10(cv_gov_off_ex, t_nat) / 10u, cv_gov_fps10(cv_gov_off_ex, t_nat) % 10u,
               harm, gain, cv_gov_trial_from, felt);
        else if (revert)
            lg("CANVAS: budget governor: trial of tier %u: %u.%u fps (%u of %u shown twice) with FG, %u.%u fps without "
               "FG: FG costs %d us, %d us faster than tier %u (felt from %d us, noise %u us): no faster than tier %u, "
               "back, tier %u\n", t, fps / 10u, fps % 10u, nd, nb * CV_GOV_WIN,
               cv_gov_fps10(cv_gov_off_ex, t_nat) / 10u, cv_gov_fps10(cv_gov_off_ex, t_nat) % 10u, harm, gain,
               cv_gov_trial_from, felt, cv_gov_isqrt(4u * (cv_gov_from_v + vm)), cv_gov_trial_from, cv_gov_tier);
        else
            lg("CANVAS: budget governor: %s tier %u: %u.%u fps (%u of %u shown twice) with FG, %u.%u fps without FG: FG costs "
               "%d us of the period (felt from %d us, noise %u us): %s, tier %u\n", kind == 3u ? "measured" : "trial of", t,
               fps / 10u, fps % 10u, nd, nb * CV_GOV_WIN, cv_gov_fps10(cv_gov_off_ex, t_nat) / 10u,
               cv_gov_fps10(cv_gov_off_ex, t_nat) % 10u, harm, felt, cv_gov_isqrt(4u * (vm + cv_gov_off_v)),
               fits ? "fits" : !ours ? (cv_gov_dearer(t) != t
                        ? "the game's own load (probe one tier up after the pause)" : "the game's own load (no step)") :
               cv_gov_trial ? "our cost (one tier down, judged by its first long window)" :
               cv_gov_tier == CV_GOV_OFF ? "our cost (off)" : "our cost (staying on the cheapest tier)", cv_gov_tier);
        return;
    }
    if (nb < CV_GOV_LONG) return;
    if (cv_gov_bound == 1u && ex < felt / 2) {   /* the game is on time again: its verdict ends (the pause stays) */
        cv_gov_bound = 0u;
        lg("CANVAS: budget governor: on time again (%u.%u fps) on tier %u: the game's own load is over\n", fps / 10u,
           fps % 10u, cv_gov_tier);
    }
    uint64_t since = !cv_gov_meas_t ? ~0ull : now >= cv_gov_meas_t ? now - cv_gov_meas_t : 0ull;
    /* a block where our work waited >= 5 ms for the game's frame (CPU-bound) leaves the GPU spare time: the window
       cannot charge its lateness to generation */
    uint32_t slk_max = 0u;
    for (uint32_t i = 0; i < CV_GOV_LONG; ++i) if (cv_gov_slk[i] > slk_max) slk_max = cv_gov_slk[i];
    if (ex >= felt && cv_gov_tier != CV_GOV_OFF && slk_max < 5000u) {
        if (cv_gov_bound != 1u) cv_gov_ok_t = 0ull;
        cv_gov_susp_t = now;
        uint64_t pause = cv_gov_meas_backoff ? CV_GOV_HOLD_US << (cv_gov_meas_backoff - 1u) : CV_GOV_MEAS_GAP_US;
        int go = since >= CV_GOV_MEAS_GAP_US &&
                 (since >= pause || (cv_gov_meas_backoff && ex >= cv_gov_verdict + felt));
        if (go) {
            lg("CANVAS: budget governor: %u.%u fps on tier %u for %u frames (%u shown twice, period %u us median, own %u "
               "us, gpu %u us%s)%s: one window without FG to measure whose load it is\n", fps / 10u, fps % 10u,
               cv_gov_tier, CV_GOV_LONG * CV_GOV_WIN, nd, med, t_nat, gpu_med, gpu_est,
               cv_gov_bound == 1u ? " under 'the game's own load'" : cv_gov_bound == 2u ? " under 'our cost'" : "");
            cv_gov_measure(now, ex, vm);
            return;
        }
        if (cv_gov_bound != 1u) return;   /* late by itself (measured): the probe up below still runs */
    }
    /* no suspicion for 120 s: the pause before a measurement steps back */
    if (cv_gov_meas_backoff && (!cv_gov_susp_t || now < cv_gov_susp_t || now - cv_gov_susp_t >= 120000000ull)) {
        cv_gov_meas_backoff--; cv_gov_susp_t = now;
    }
    /* on a cheaper tier on time, or late by itself (measured): a probe up */
    uint32_t up_t = cv_gov_dearer(cv_gov_tier);
    int own_up = cv_gov_bound == 1u &&
                 !(cv_gov_ceil < 4u && up_t <= cv_gov_ceil &&
                   cv_gov_off_ex - cv_gov_ceil_off < felt && cv_gov_ceil_off - cv_gov_off_ex < felt);
    if ((ex < felt / 2 || own_up) && up_t != cv_gov_tier) {
        if (!cv_gov_ok_t) cv_gov_ok_t = now;
        uint64_t need = CV_GOV_PROBE_US << cv_gov_backoff;
        if (now >= cv_gov_ok_t && now - cv_gov_ok_t >= need && now >= cv_gov_down_t && now - cv_gov_down_t >= need) {
            uint32_t prev = cv_gov_tier;
            cv_gov_tier = cv_gov_dearer(prev); if (cv_gov_bound == 2u) cv_gov_bound = 0u;
            cv_gov_probing = 1u; cv_gov_trial_from = prev; cv_gov_base = ex; cv_gov_base_v = vm;
            cv_gov_down_t = now; cv_gov_clear_win(); cv_gov_busy_clear();
            __atomic_store_n(&cv_lp_canvas_us, 0u, __ATOMIC_RELAXED);   /* probe up: the old tier's cost no longer applies */
            cv_gov_depth_win = cv_gov_depth_cwin = 0u;   /* GOVDEPTH2: the old tier's skips */
            if (prev == CV_GOV_OFF) cv_gov_settle_t = now + CV_GOV_SETTLE_US;
            if (prev == CV_GOV_OFF) __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
            lg("CANVAS: budget governor: probe tier %u -> %u (%u.%u fps, pause %u s)\n", prev, cv_gov_tier, fps / 10u,
               fps % 10u, (uint32_t)(need / 1000000ull));
        }
    } else cv_gov_ok_t = 0ull;
}
#ifndef CV_DEPTH_FG
#define CV_DEPTH_FG 0u
#endif
#if CV_DEPTH_FG
/* depth_fg (gv_zfg_target): depth_near writes the game's near depth into one of two pool buffers, the other one
   holds the previous frame's. depth_mbs runs only when the previous frame's depth passed the CPU check in
   canvas_harvest (cv_zok_seq) for the same target generation. Otherwise both passes exit at once. */
static uint32_t cv_zpar, cv_zpend_read, cv_zpend_slot, cv_zpend_gen, cv_zok_seq, cv_zok_gen, cv_zbad;
static uint32_t cv_zn_read, cv_zn_used, cv_zn_bad, cv_zlogged;
static uint64_t cv_zaddr_log;

static float cv_half(uint16_t h)
{
    uint32_t e = (h >> 10) & 31u, m = h & 1023u, sgn = (uint32_t)(h >> 15) << 31, b;
    if (e == 0) { float v = (float)m * (1.0f / 16777216.0f); return sgn ? -v : v; }
    if (e == 31) b = sgn | 0x7f800000u | (m << 13);
    else b = sgn | ((e + 112u) << 23) | (m << 13);
    float v; memcpy(&v, &b, 4); return v;
}

/* 64 cells spread over the frame: finite, in [0, 1], at least 8 non-zero and 3 distinct values.
   Sky-dominant scenes (e.g. hero large against open reversed-Z=0 sky) can miss an 8x8 grid (0..6 hits):
   when all 64 coarse samples are finite in [0, 1] but sparse, fall back to a 16x16 scan (nz >= 6, nd >= 3),
   which still rejects cleared / constant depth buffers (nd == 1) while keeping zero extra cost on normal frames. */
static int canvas_depth_plausible(const uint8_t *buf)
{
    const uint16_t *z = (const uint16_t *)buf;
    uint32_t nz = 0, nd = 0;
    uint16_t seen[3] = {0, 0, 0};
    for (uint32_t j = 0; j < 64u; ++j) {
        uint32_t x = 7u + (j & 7u) * 59u, y = 5u + (j >> 3) * 33u;
        cv_np_fresh(&z[y * 480u + x], 2u);
        uint16_t h = z[y * 480u + x];
        float v = cv_half(h);
        if (!(v >= 0.f && v <= 1.f)) return 0;
        if (v > 0.f) nz++;
        int known = 0;
        for (uint32_t i = 0; i < nd; ++i) known |= seen[i] == h;
        if (!known && nd < 3u) seen[nd++] = h;
    }
    if (nz >= 8u && nd >= 3u) return 1;
    nz = 0; nd = 0;
    for (uint32_t j = 0; j < 256u; ++j) {
        uint32_t x = 14u + (j & 15u) * 30u, y = 10u + (j >> 4) * 16u;
        cv_np_fresh(&z[y * 480u + x], 2u);
        uint16_t h = z[y * 480u + x];
        float v = cv_half(h);
        if (!(v >= 0.f && v <= 1.f)) return 0;
        if (v > 0.f) nz++;
        int known = 0;
        for (uint32_t i = 0; i < nd; ++i) known |= seen[i] == h;
        if (!known && nd < 3u) seen[nd++] = h;
    }
    return nz >= 6u && nd >= 3u;
}

/* depthfix (wave5, 13.11): hysteresis of the depth drop. Before, 30 implausible frames in a row (1 s) dropped any
   target: a menu / loading / fade where the game clears its depth (CUSA13323 1504a08000 'always 1' in the menu,
   CUSA08519 120 s of loading) dropped it again and again (24 times in 60 s), and the vectors could not be checked
   meanwhile. A target generation with CV_Z_PROVEN plausible frames is the game's depth: an implausible run means the
   game does not draw 3D now; an identified target is never dropped by canvas (FG uses no depth meanwhile:
   cv_zok_seq needs the previous frame plausible). A new / seeded target still drops after CV_Z_BAD_NEW.
   Returns the run length that drops the target (gv_zfg_invalid), 0 = keep. */
#define CV_Z_BAD_NEW 30u
#define CV_Z_PROVEN 30u
#define CV_Z_STALE 90u
#define CV_Z_FRESH 30u
static uint32_t cv_zgood_gen, cv_zbad_gen = 0xffffffffu;
static uint32_t cv_zstale, cv_zfresh, cv_zstale_gen = 0xffffffffu;
static uint32_t cv_zcheck(int plausible, uint32_t gen)
{
    if (gen != cv_zbad_gen) { cv_zbad_gen = gen; cv_zbad = 0; cv_zgood_gen = 0; }   /* NP11: per target generation */
    if (plausible) {
        cv_zbad = 0;
        if (cv_zgood_gen < 0xffffffffu) cv_zgood_gen++;
        return 0;
    }
    if (cv_zgood_gen >= CV_Z_PROVEN) { cv_zbad++; return 0; }   /* identified: per-frame zuse = 0 only, never dropped */
    if (++cv_zbad < CV_Z_BAD_NEW) return 0;
    cv_zbad = 0;
    return CV_Z_BAD_NEW;
}
/* DEPTHFIX-b: after cv_zcheck of the same frame. +1: the proven target is implausible for CV_Z_STALE frames in a row
   (gv_zfg_stale on: the search may rescan depth while LOCKED); -1: CV_Z_FRESH plausible in a row ended it; 0 nothing.
   At most one change per CV_Z_FRESH / CV_Z_STALE frames (no flapping). */
static int cv_zstale_step(int plausible, uint32_t gen)
{
    if (gen != cv_zstale_gen) { cv_zstale_gen = gen; cv_zstale = 0; cv_zfresh = 0; }   /* gv: another generation */
    if (plausible) {
        if (cv_zstale && ++cv_zfresh >= CV_Z_FRESH) { cv_zstale = 0; cv_zfresh = 0; return -1; }
        return 0;
    }
    cv_zfresh = 0;
    if (!cv_zstale && cv_zgood_gen >= CV_Z_PROVEN && cv_zbad >= CV_Z_STALE) { cv_zstale = 1; return 1; }
    return 0;
}
#endif
#ifndef CV_MV_FG
#define CV_MV_FG 0u
#endif
#if CV_MV_FG && !CV_DEPTH_FG
#error "mv_fg needs the depth_fg passes (build.py --depth-fg --mv-fg)"
#endif
#if CV_MV_FG
/* mv_fg (gv_mvfg_target): in mv mode the DCB dispatches cv_mv_order (box8 .. hud, depth_near, gmv_clear / splat /
   resolve / post / gather (screen_gather + the v2.36 HUD guard), retain): the game's vectors replace the net, LK, depth_mbs and zero_q. mv mode needs the
   velocity target, the game's depth read this frame and no failed check: gmv_resolve writes a photometric check on 64
   cells (gmv_stats), canvas_harvest compares |A(x+fA) - B(x+fB)| with |A - B| where the cells move; 15 failed frames
   in a row -> gv_mvfg_invalid (rescan), after 3 of those the title runs without vectors for the session. */
static uint32_t cv_mv_pend, cv_mv_prev, cv_mv_bad, cv_mv_logged;
#if defined(GV_HAS_SCAN)
/* gv_scan summary (gv.h): why the next drop of the velocity target happens (2 moving without evidence, 3 zero vectors;
   0 = 15 failed checks); handed to gv right before gv_mvfg_invalid(_gen), with 0x100 when the vectors go off */
static uint32_t cv_mv_why;
#define CV_MV_WHY(w) (cv_mv_why = (w))
#else
#define CV_MV_WHY(w) ((void)0)
#endif
#if CV_PC
/* pcnet vq (classic/canvas/pcnet.py): in mv mode with the net flag (gmv_flags 4th field, default on) the DCB
   dispatches cv_pc_order (box8 .. depth_near, gmv_clear / splat / resolve, pc_cell .. pc_out, pc_vcopy, retain)
   instead of cv_mv_order. The net needs A's vectors (vprev, written by pc_vcopy in either mv order: valid when the
   previous frame was mv mode with seq - 1 and the same velocity target generation, and this frame is not cold) and
   A's depth (zuse); otherwise this frame takes cv_mv_order (the gmv gather with the first three flags). */
static uint32_t cv_pc_vseq, cv_pc_vgen, cv_pcn_used, cv_pcn_noa, cv_pc_logged = 2u;
#endif
static uint32_t cv_mvn_used, cv_mvn_good, cv_mvn_neutral, cv_mvn_bad;
static uint64_t cv_mv_addr_log;
/* gvwalk round 2 (gv.h GV_HAS_TRUST): an unconfirmed velocity target runs in the shadow: the DCB is the net order
   (the middle frame from the own flow, as without vectors) and, after screen_gather and before retain_b, gmv_clear /
   splat(_w) / resolve (gmv buffers and gmv_stats are placed outside every persistent buffer; resolve's other outputs,
   corrected_flow / edge_guide4, are dead after screen_gather), so canvas_harvest still judges the decode. f4x: no
   second box8 any more: a4 / b4 live until screen_gather (graph.py), and box8's other outputs (pool8 / lum4 / static4 /
   changed8) share bytes with corrected_flow, the own flow gmv_resolve reads for gvfit (NP13: 56 of the 64 cells were
   box8's data, gvfit never decided). Moving
   frames without a single good check accumulate (a quiet frame does not reset them, a good one does); at
   GV_MV_QUIET_MAX the decode fails like 15 bad frames (wide: the next decode). pc-lite has no own flow: an unconfirmed
   target is not used there at all. Without GV_HAS_TRUST (host harnesses) everything is trusted, as before. */
#if CV_C2
#define CV_C2_SH_ZBUF_INDEX 125u    /* zero_evidence4 (259 200 B, dead in C2): depth_near scratch in C2 shadow */
#define CV_C2_SH_GUIDE_INDEX 133u   /* edge_guide4 (shares bytes with c2:key_b/key_a): V# size 0 in C2 shadow */
#endif
#if defined(GV_HAS_TRUST)
#define CV_TRUST 1
static uint32_t cv_mv_spend, cv_mv_pid, cv_mv_pgen, cv_mv_qgen, cv_mv_quiet, cv_mvn_shadow, cv_sh_count, cv_sh_ok;
static uint32_t cv_mv_sgood, cv_mv_sbad;
static uint32_t cv_mv_fb, cv_mv_fb_run, cv_mv_fb_gen = 0xffffffffu, cv_mv_id_good, cv_mv_id_bad;
static uint8_t cv_sh_order[CV_BASE_COUNT + 8u];
#ifdef CV_OTABLE
static uint32_t cv_sh_lite_count, cv_sh_cheap_count;
static uint8_t cv_sh_lite_order[CV_LITE_COUNT + 8u], cv_sh_cheap_order[CV_CHEAP_COUNT + 8u];
#endif
/* the shadow order: own-flow order (FULL / LITE / CHEAP) without retain_b, then the gmv passes up to gmv_resolve
   (no box8: a4 / b4 still live, f4x; depth_near already ran in all three own-flow orders), then retain_b */
static int cv_shadow_build(void)
{
    if (cv_sh_ok) return cv_sh_ok > 0;
    cv_sh_ok = (uint32_t)-1;
    if (CV_BASE_COUNT < 2u || CV_BASE_COUNT - 1u != CV_RETAIN_PASS || cv_mv_order[0] != 0u) return 0;
    uint8_t tail[8];
    uint32_t nt = 0;
    int got = 0;
    for (uint32_t k = 0; k < CV_MV_COUNT && !got; ++k) {
        uint8_t i = cv_mv_order[k];
        if (i < CV_BASE_COUNT) continue;                         /* kept net passes: already ran */
        if (nt >= sizeof(tail)) return 0;
        tail[nt++] = i;
        got = strcmp(cv_pass[i].name, "gmv_resolve") == 0;
    }
    if (!got) return 0;
    if (CV_BASE_COUNT + nt > sizeof(cv_sh_order)) return 0;
    uint32_t n = 0;
    for (uint32_t i = 0; i + 1u < CV_BASE_COUNT; ++i) cv_sh_order[n++] = (uint8_t)i;
    for (uint32_t j = 0; j < nt; ++j) cv_sh_order[n++] = tail[j];
    cv_sh_order[n++] = (uint8_t)CV_RETAIN_PASS;
    cv_sh_count = n;
#ifdef CV_OTABLE
    if (CV_LITE_COUNT < 2u || cv_lite_order[CV_LITE_COUNT - 1u] != CV_RETAIN_PASS ||
        CV_LITE_COUNT + nt > sizeof(cv_sh_lite_order)) return 0;
    if (CV_CHEAP_COUNT < 2u || cv_cheap_order[CV_CHEAP_COUNT - 1u] != CV_RETAIN_PASS ||
        CV_CHEAP_COUNT + nt > sizeof(cv_sh_cheap_order)) return 0;
    uint32_t nl = 0, nc = 0;
    for (uint32_t k = 0; k + 1u < CV_LITE_COUNT; ++k) cv_sh_lite_order[nl++] = cv_lite_order[k];
    for (uint32_t j = 0; j < nt; ++j) cv_sh_lite_order[nl++] = tail[j];
    cv_sh_lite_order[nl++] = (uint8_t)CV_RETAIN_PASS;
    cv_sh_lite_count = nl;
    for (uint32_t k = 0; k + 1u < CV_CHEAP_COUNT; ++k) cv_sh_cheap_order[nc++] = cv_cheap_order[k];
    for (uint32_t j = 0; j < nt; ++j) cv_sh_cheap_order[nc++] = tail[j];
    cv_sh_cheap_order[nc++] = (uint8_t)CV_RETAIN_PASS;
    cv_sh_cheap_count = nc;
#endif
    cv_sh_ok = 1;
    return 1;
}
#if CV_C2
/* C2 shadow order: C2 keeps running warm on c2_r1.fp16 + pc_wb_c2; right after c2_splat (which saved qf to qfp_* while
   qf, a4 and b4 are still intact), depth_near .. gmv_resolve judge the unconfirmed game vectors into gmv_stats, and
   c2_vb restores cellstat (vB_q) from qfp_* before c2_resolve .. c2_out finish the C2 midpoint. */
static uint32_t cv_c2_sh_count, cv_c2_sh_wait, cv_c2_sh_ok;
static uint8_t cv_c2_sh_order[CV_C2_COUNT + 8u];
static int cv_c2_shadow_build(void)
{
    if (cv_c2_sh_ok) return (int)cv_c2_sh_ok > 0;
    cv_c2_sh_ok = (uint32_t)-1;
    if (CV_C2_COUNT < 4u || cv_c2_order[CV_C2_COUNT - 1u] != CV_RETAIN_PASS) return 0;
    if (CV_C2_SH_ZBUF_INDEX >= sizeof(cv_buffer) / sizeof(cv_buffer[0]) ||
        cv_buffer[CV_C2_SH_ZBUF_INDEX].bytes != CV_DEPTH_BYTES ||
        CV_C2_SH_GUIDE_INDEX >= sizeof(cv_buffer) / sizeof(cv_buffer[0]) ||
        cv_buffer[CV_C2_SH_GUIDE_INDEX].offset != CV_GUIDE_OFFSET)
        return 0;
    uint32_t splat = CV_COUNT, vb = CV_COUNT;
    for (uint32_t i = 0; i < CV_COUNT; ++i) {
        if (strcmp(cv_pass[i].name, "c2_splat") == 0) splat = i;
        else if (strcmp(cv_pass[i].name, "c2_vb") == 0) vb = i;
    }
    if (splat >= CV_COUNT || vb >= CV_COUNT) return 0;
    uint32_t n = 0, ins = 0;
    for (uint32_t k = 0; k < CV_C2_COUNT; ++k) {
        if (n >= sizeof(cv_c2_sh_order)) return 0;
        uint8_t p = cv_c2_order[k];
        if (k == CV_C2_WAIT) cv_c2_sh_wait = n;
        cv_c2_sh_order[n++] = p;
        if (p == splat && !ins) {
            int take = 0, got = 0;
            for (uint32_t m = 0; m < CV_MV_COUNT && !got; ++m) {
                uint8_t g = cv_mv_order[m];
                if (strcmp(cv_pass[g].name, "depth_near") == 0) take = 1;
                if (!take) continue;
                if (n + 2u >= sizeof(cv_c2_sh_order)) return 0;
                cv_c2_sh_order[n++] = g;
                got = strcmp(cv_pass[g].name, "gmv_resolve") == 0;
            }
            if (!got) return 0;
            cv_c2_sh_order[n++] = (uint8_t)vb;
            ins = 1;
        }
    }
    if (!ins || n > CV_COUNT) return 0;
    cv_c2_sh_count = n; cv_c2_sh_ok = 1u;
    return 1;
}
#endif
#else
#define CV_TRUST 0
#endif
/* gv_wide (gv.h, flag file /data/bb_probe/gv_wide): for a wide target (16_16 UNORM / SNORM / FLOAT, 1/2 .. 2 x display,
   per-axis decode) the DCB dispatches gmv_splat_w (cv_passw, code right after the main passes) where the order has
   gmv_splat, with the decode at CV_GWIDE. Its check: as the standard one, plus zero vectors on a picture that moves
   (gv_mvfg_check_wide) for 45 frames in a row drop it too, but only before the target earned 30 good checks (a fade,
   a flash or a still scene never drops a proven target); each drop moves gv to the next decode. The canvas never
   turns the vectors off for the session: gv owns the search and its end. Titles not listed: the
   code is not even copied, the order, the table and the check are the ones of 3121338. */
#if defined(GV_HAS_WIDE) && defined(CV_W_COUNT)
#define CV_WIDE 1
static uint32_t cv_mv_wide, cv_mv_wpend, cv_mv_wgen, cv_mv_wpgen, cv_mv_wgood, cv_mv_zrun, cv_mv_srun;
static uint32_t cv_passw_staged, cv_passw_flex_staged, cv_passw_warned;
#if defined(GV_HAS_FIT)
static uint32_t cv_mv_wpstrict, cv_mv_bgen = 0xffffffffu;   /* gvfit: px-scale decode pending; generation of cv_mv_bad */
static uint32_t cv_mv_subpx, cv_mv_dmov;
#if CV_GMV_STATS_BYTES >= 3072u
/* Shadow wide decode: 1 = screen has >= 8 cells of verified multi-pixel own flow (>= 2 px, e_own <= 0.5 e0) while
   almost no cells (< 8) have |decoded_v| >= 0.5 px (e.g. 'px' / '-px' on an NDC/UV buffer); -1 = vectors reach >= 0.5 px;
   0 = quiet / uninformative frame (does not advance or reset cv_mv_subpx). */
static int canvas_mv_subpx_moving(const float *st)
{
    uint32_t vmov = 0, omov = 0;
    for (uint32_t j = 0; j < 64u; ++j) {
        float e0 = st[4u * j + 1u], mag = st[4u * j + 2u];
        float fx = st[256u + 4u * j], fy = st[256u + 4u * j + 1u];
        float eown = st[512u + 4u * j];
        if (mag >= .5f) vmov++;
        if (e0 > .02f && fx * fx + fy * fy >= 4.f && eown >= 0.f && eown <= .5f * e0) omov++;
    }
    return vmov < 8u && omov >= 8u ? 1 : (vmov >= 8u ? -1 : 0);
}
/* 1 = the raw values of the target are the same in all 64 cells (a buffer the game does not write now: a menu, a video,
   a loading screen). Every decode a * raw + b gives the same field there, so such a frame says nothing about the
   decode: it must not advance the decode walk (beta12 CUSA13323: the right decode was failed on a still screen,
   the real motion began on a wrong one). */
static int canvas_mv_raw_silent(const float *st)
{
    float x0 = st[258], x1 = x0, y0 = st[259], y1 = y0;
    for (uint32_t j = 1; j < 64u; ++j) {
        float x = st[256u + 4u * j + 2u], y = st[256u + 4u * j + 3u];
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        if (y > y1) y1 = y;
    }
    return x1 - x0 <= 8e-6f && y1 - y0 <= 8e-6f;
}
#endif
#endif
#else
#define CV_WIDE 0
#endif
/* 1 vectors explain the motion, 0 no evidence (still / flat / few cells), -1 they do not (or garbage) */
static int canvas_mv_check_k(const float *st, float k);
static int canvas_mv_check(const float *st) { return canvas_mv_check_k(st, .75f); }
/* k: share of surface-anchored |A - B| at x +- v/2 (es in gmv_stats block 2, floor .03) the vectors must explain */
static int canvas_mv_check_k(const float *st, float k)
{
    int has_es = st[514] == 1.f;
    float sv = 0.f, s0 = 0.f, f0 = has_es ? .03f : 0.f;
    uint32_t n = 0;
    for (uint32_t j = 0; j < 64u; ++j) {
        float ev = st[4u * j], e0 = st[4u * j + 1u], mag = st[4u * j + 2u], m = st[4u * j + 3u];
        float es = has_es ? st[512u + 4u * j + 1u] : e0;
        if (!(ev >= 0.f && ev <= 4.f && e0 >= 0.f && e0 <= 4.f && es >= 0.f && es <= 4.f &&
              mag >= 0.f && mag <= 300.f && m >= 0.f && m <= 1.f))
            return -1;
        if (mag >= .5f && m > .25f && m < .75f && es >= f0) { sv += ev; s0 += es; n++; }
    }
    if (n < 8u || s0 < .02f * (float)n) return 0;
    return sv <= k * s0 ? 1 : -1;
}
#endif
#ifndef CV_PC
#define CV_PC 0u
#endif
#if CV_PC && !defined(CV_GFLAGS2)
#error "pcnet needs the gmv runtime flags (gflags2)"
#endif
#if CV_MV_FG && defined(CV_GFLAGS2)
/* gmv_gather runtime flags (gflags2.x), file /data/bb_probe/gmv_flags 'cell guards hud236 [net [mask [gatherfix [subfix]]]]'
   read by the IO thread every 2 s: cell 0 bilinear flow/mask (f2596069), 1 best of the 4 cells by |A(x + fA) - B(x + fB)|,
   2 nearest cell (3 = 2: no full-resolution mode in this build); guards 1 = stationary / edge guards (protect4 ch 1-2
   when gatherfix 0, unboosted contrast-gated edge_guide4.w when gatherfix 1); hud236 1 = the v2.36 HUD guard + hud file;
   net (pcnet builds, bit 4): 1 = pcnet vq makes the middle frame in mv mode (the default, also when the 4th field is
   missing), 0 = the gather above; 5th field (bits 5-6, diagnostics): candidate mask of the net, 1 = without A0 / B0,
   2 = without WA1, 3 = both; 6th field gatherfix (bit 7 = 128): 1 = hud-file source drop, edge valid-side / both-out
   -> B(p), and contrast-gated stationary guards (0 = legacy gmv_gather bit-identical); 7th field subfix (bit 8 = 256):
   1 = generalized static-overlay source drop, transient pop-up handling, and steady core lock across all output passes
   (0 = auto10 bit-identical). No file: 1 1 1 1 0 1 1 (413).
   f2596069 exactly: 0 1 0 0; 8dcd623 (e9231a0f): 0 1 1 0. */
#if CV_PC
#define CV_GMV_FLAGS_DEFAULT (1u | 4u | 8u | 16u | 128u | 256u)
#else
#define CV_GMV_FLAGS_DEFAULT (1u | 4u | 8u | 128u | 256u)
#endif
static volatile uint32_t cv_gmv_flags = CV_GMV_FLAGS_DEFAULT;
static uint64_t cv_gmv_flags_t;
static uint32_t cv_gmv_flags_logged = 0xffffffffu;
#ifdef CV_F1Q
/* F1q (gflags2.y): gmv_splat / gmv_splat_w / pc_vcopy read the game vector at the nearest of depth_near's 4 depth
   samples of the quarter cell (build.py depth.f1q_sample, from the game depth T#) instead of the cell centre (2, 2).
   File /data/bb_probe/f1q, re-read with gmv_flags every 2 s: '0' off, anything else or no file on. The shaders also
   need zflags.x (depth read this frame); mv mode has it. */
static volatile uint32_t cv_f1q = 1u;
static uint32_t cv_f1q_logged = 0xffffffffu;
#endif
#if CV_PC && CV_WIDE
/* gv_wide target (cv_mv_wide) and pcnet. F4: every game-vector read of pcnet (pcnet.py _vel: pc_cell, pc_feat, pc_out,
   pc_vcopy -> vprev) decodes a gv_wide target itself as gmv_splat_w does: the display pixel maps to the target texel
   by ptable flags.z / .w = size / display (FP32 bits, 0 on a standard target, canvas_build below) and v = a * raw + b
   per axis from CV_GWIDE. So pcnet runs on gv_wide targets by default. File /data/bb_probe/pcw, re-read with gmv_flags
   every 2 s (one log line per change):
     no file / anything but '0' = pcnet on a gv_wide target too, with the decode (default since F4);
     '0' = the gw2 guard: a gv_wide frame takes cv_mv_order (the gmv gather, gmv_splat_w), A's vectors of that frame
           are not kept (cv_pc_vseq = 0), pc-lite (no gather) gives the native frame.
   Standard targets: flags.z = 0, pcnet's reads are those of before F4 bit for bit (tools/pcnet_port/wide_check.py).
   (gw2 / d092dc3 had the opposite default: no file = guard, '1' = pcnet with the raw read, without the decode.) */
#define CV_PCW 1
static volatile uint32_t cv_pcw = 1u;
static uint32_t cv_pcw_logged = 0xffffffffu, cv_pcw_glogged;
#endif

static void canvas_flags_io(void)
{
    uint64_t now = sceKernelGetProcessTime();
    if (cv_gmv_flags_t && now - cv_gmv_flags_t < 2000000u) return;
    cv_gmv_flags_t = now;
    uint32_t v = CV_GMV_FLAGS_DEFAULT;
    int from_file = 0;
    FILE *f = fopen("/data/bb_probe/gmv_flags", "r");
    if (f) {
        unsigned c = 0, g = 0, h = 0, n = 1, m = 0, gf = 0, sf = 0;
        int got = fscanf(f, "%u %u %u %u %u %u %u", &c, &g, &h, &n, &m, &gf, &sf);
        if (got >= 3 && c <= 3u && g <= 1u && h <= 1u && n <= 1u && m <= 3u && gf <= 1u && sf <= 1u) {
            v = c | (g << 2) | (h << 3);
            if (CV_PC && (got == 3 || n)) v |= 16u;
            if (CV_PC && got >= 5) v |= m << 5;     /* pcnet candidate mask: 1 no A0 / B0, 2 no WA1 */
            if (got >= 6 && gf) v |= 128u;          /* gatherfix: hud-file source drop, edge valid-side / B(p), contrast-gated guards */
            if (got >= 7 && sf) v |= 256u;          /* subfix: generalized static-overlay source drop, pop-up handling, steady core lock */
            from_file = 1;
        }
        fclose(f);
    }
    __atomic_store_n(&cv_gmv_flags, v, __ATOMIC_RELEASE);
    if (v != cv_gmv_flags_logged) {
        static const char *cells[4] = { "bilinear (f2596069)", "best of 4 cells", "nearest cell", "nearest cell (3: no full-res)" };
        lg("CANVAS: gmv flags %s: cell %u %s, guards %s, hud236 %s, gatherfix %s, subfix %s%s%s\n", from_file ? "from /data/bb_probe/gmv_flags" : "default",
           v & 3u, cells[v & 3u], (v & 4u) ? "on" : "off", (v & 8u) ? "on" : "off", (v & 128u) ? "on" : "off", (v & 256u) ? "on" : "off",
           !CV_PC ? "" : (v & 16u) ? ((v & 96u) == 0 ? ", net pcnet vq (gather unused)" : (v & 96u) == 32u ? ", net pcnet vq without A0/B0" :
                                      (v & 96u) == 64u ? ", net pcnet vq without WA1" : ", net pcnet vq without A0/B0 and WA1") : ", net off: gather",
           (v & 399u) == 4u ? " = f2596069" : (v & 399u) == 12u ? " = 8dcd623 (e9231a0f)" : "");
        cv_gmv_flags_logged = v;
    }
#ifdef CV_F1Q
    {
        uint32_t q = 1u;
        int qfile = 0;
        FILE *qf = fopen("/data/bb_probe/f1q", "r");
        if (qf) {
            char w[8] = {0};
            if (fgets(w, sizeof(w), qf)) {
                const char *c = w;
                while (*c == ' ' || *c == '\t') c++;
                if (*c == '0') q = 0u;
            }
            qfile = 1;
            fclose(qf);
        }
        __atomic_store_n(&cv_f1q, q, __ATOMIC_RELEASE);
        if (q != cv_f1q_logged) {
            lg("CANVAS: f1q %s (%s): game vector at the %s\n", q ? "on" : "off",
               qfile ? "from /data/bb_probe/f1q" : "default, no /data/bb_probe/f1q",
               q ? "nearest depth sample of the quarter cell" : "quarter cell centre (2, 2)");
            cv_f1q_logged = q;
        }
    }
#endif
#ifdef CV_PCW
    {
        uint32_t w = 1u;
        int wfile = 0;
        FILE *wf = fopen("/data/bb_probe/pcw", "r");
        if (wf) {
            char c4[8] = {0};
            if (fgets(c4, sizeof(c4), wf)) {
                const char *c = c4;
                while (*c == ' ' || *c == '\t') c++;
                if (*c == '0') w = 0u;   /* F4: '0' = the gw2 guard, anything else = pcnet with the decode */
            }
            wfile = 1;
            fclose(wf);
        }
        __atomic_store_n(&cv_pcw, w, __ATOMIC_RELEASE);
        if (w != cv_pcw_logged) {
            lg("CANVAS: pcw %s (%s): pcnet on a gv_wide target %s\n", w ? "1" : "0",
               wfile ? "from /data/bb_probe/pcw" : "default, no /data/bb_probe/pcw",
               w ? "on with the decode (pcnet reads a * raw + b at the target texel)"
                 : "off ('0': gw2 guard), gmv gather with the decode");
            cv_pcw_logged = w;
        }
    }
#endif
}
#endif
#if CV_PC
/* the net flag of /data/bb_probe/gmv_flags, read now (safe_try_activate runs before the IO thread's first read) */
static int canvas_net_on(void)
{
    cv_gmv_flags_t = 0;
    canvas_flags_io();
    return (__atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE) & 16u) != 0;
}
#endif
#if CV_MV_FG
static volatile uint32_t cv_mvg_zread = 0, cv_mvg_shadow = 0, cv_mvg_mvmode = 0, cv_mvg_vtgt = 0, cv_mvg_seq = 0;
#if defined(GV_HAS_MV_GATE)
static uint64_t cv_mvg_cand_sig = 0, cv_mvg_last_sig = 0, cv_mvg_cand_t0 = 0, cv_mvg_act_t0 = 0;
static void canvas_mv_gate_reset(void)
{
    cv_mvg_cand_sig = cv_mvg_last_sig = cv_mvg_cand_t0 = cv_mvg_act_t0 = 0;
    cv_mvg_zread = cv_mvg_shadow = cv_mvg_mvmode = cv_mvg_vtgt = cv_mvg_seq = 0;
}
static const char *canvas_stop_name(uint32_t why);
/* IO thread: log MV_GATE to scan-*.txt + profile when vector checking is idle > 2 s and the idle reason changed */
static void canvas_mv_gate_io_tick(uint64_t now)
{
    if (!g_canvas_mode || !gv_mvfg_on() || g_inject_on != 8) {
        cv_mvg_cand_sig = 0;
        cv_mvg_cand_t0 = 0;
        return;
    }
    uint32_t stop_why = __atomic_load_n(&cv_stop_why, __ATOMIC_RELAXED);
    uint32_t fault = (uint32_t)__atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE);
    uint32_t hib = (uint32_t)__atomic_load_n(&g_mem_hibernating, __ATOMIC_RELAXED);
    uint32_t seq = __atomic_load_n(&cv_mvg_seq, __ATOMIC_ACQUIRE);
    uint32_t zread = __atomic_load_n(&cv_mvg_zread, __ATOMIC_RELAXED);
    uint32_t shadow = __atomic_load_n(&cv_mvg_shadow, __ATOMIC_RELAXED);
    uint32_t mvmode = __atomic_load_n(&cv_mvg_mvmode, __ATOMIC_RELAXED);
    uint32_t vtgt = __atomic_load_n(&cv_mvg_vtgt, __ATOMIC_RELAXED);
    uint32_t zw = 0, zh = 0, zfmt = 0, vw = 0, vh = 0;
    int zok = 0, vok = 0;
    gv_mv_gate_diag(&zw, &zh, &zfmt, &zok, &vw, &vh, &vok);
    uint32_t reason = 0;
    const char *rname = "active";
    if (stop_why) { reason = 1u; rname = "cv_stop"; }
    else if (fault) { reason = 2u; rname = "cv_fault"; }
    else if (hib) { reason = 3u; rname = "hibernating"; }
    else if (!seq) { reason = 4u; rname = "no_canvas_frame"; }
    else if (shadow || mvmode) { reason = 0u; }
    else if (!zread) {
        if (!gv_zfg_on()) { reason = 5u; rname = "zfg_off"; }
        else if (!zok) { reason = 6u; rname = "zread=0(no_z)"; }
        else if (zw != 1920u || zh != 1080u) { reason = 7u; rname = "zread=0(z_size)"; }
        else { reason = 8u; rname = "zread=0(z_fmt_or_mem)"; }
    }
    else if (!vok) { reason = 10u; rname = "no_mv_cand"; }
    else if (!vtgt) { reason = 11u; rname = "mv_target_rejected"; }
    else if (g_cv_lite >= 3) { reason = 12u; rname = "shadow=0(pcl)"; }
    else { reason = 13u; rname = "shadow=0(no_build)"; }
    if (!reason) {
        cv_mvg_cand_sig = 0;
        cv_mvg_cand_t0 = 0;
        if (!cv_mvg_act_t0) cv_mvg_act_t0 = now;
        else if (now > cv_mvg_act_t0 && now - cv_mvg_act_t0 > 2000000ull) cv_mvg_last_sig = 0;
        return;
    }
    cv_mvg_act_t0 = 0;
    uint64_t sig = ((uint64_t)reason << 56) | ((uint64_t)(stop_why & 0xFu) << 52) | ((uint64_t)(zread & 1u) << 51) |
                   ((uint64_t)(shadow & 1u) << 50) |
                   ((uint64_t)(zw & 0x3FFFu) << 35) | ((uint64_t)(zh & 0x3FFFu) << 21) |
                   ((uint64_t)(vw & 0x3FFFu) << 7) | (uint64_t)((vh >> 4) & 0x7Fu);
    if (sig != cv_mvg_cand_sig) {
        cv_mvg_cand_sig = sig;
        cv_mvg_cand_t0 = now;
        return;
    }
    if (!cv_mvg_cand_t0 || now <= cv_mvg_cand_t0 || now - cv_mvg_cand_t0 <= 2000000ull || sig == cv_mvg_last_sig) return;
    cv_mvg_last_sig = sig;
    {
        char mb[240];
        snprintf(mb, sizeof(mb),
                 "MV_GATE: idle %.1fs reason=%s zread=%u z=%ux%u(fmt=%u,ok=%d) v=%ux%u(ok=%d) shadow=%u(lite=%d) cv_stop_why=%u(%s)",
                 (double)(now - cv_mvg_cand_t0) / 1e6, rname, zread, zw, zh, zfmt, zok, vw, vh, vok, shadow, g_cv_lite,
                 stop_why, stop_why ? canvas_stop_name(stop_why) : "running");
        lg("%s\n", mb);
#if defined(PROF_MAGIC)
        if (!slog_enabled()) prof_text(mb);
#endif
    }
}
#endif
#endif
static const uint8_t *cv_pend_order;
static uint32_t cv_pend_count = CV_COUNT, cv_pend_wait = CV_WAIT_PASS;

static int canvas_release_blocked(void)
{
    if (!g_canvas_mode) return 0;
#if CV_C2
    if (__atomic_load_n(&cv_c2_loading, __ATOMIC_SEQ_CST)) return 1;
#endif
    if (__atomic_load_n(&cv_busy, __ATOMIC_SEQ_CST)) return 1;
    uint32_t seq = __atomic_load_n(&cv_pending_seq, __ATOMIC_ACQUIRE);
    return seq && cv_label && *cv_label != seq;
}

static void canvas_invalidate(void)
{
#if CV_C2
    cv_c2_warm = 0u;
#endif
#ifdef CV_OTABLE
    cv_own_enc_stale = cv_own_zev_stale = cv_own_pyr_seq = 0u;
#endif
    __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
}

static void canvas_forget_pool(void)
{
    __atomic_store_n(&cv_initialized_pool, NULL, __ATOMIC_RELEASE);
    __atomic_store_n(&cv_lp_canvas_us, 0u, __ATOMIC_RELAXED);   /* the pool (and its tier) is gone: cost unknown */
    cv_gov_depth_last_us = cv_gov_depth_win = cv_gov_depth_cwin = 0u;   /* GOVDEPTH2: no last known cost either */
#if CV_C236
    cv_c236_release("canvas_forget_pool");   /* review canvas_live.h:2365: its FlexibleMemory goes back with the pool */
#endif
    if (!g_cv_flex) {
        cv_initialized_flex = NULL;
#if CV_WIDE
        cv_passw_flex_staged = 0u;
#endif
    }
#if CV_WIDE
    cv_passw_staged = 0u;
#if defined(GV_HAS_WIDE_POSSIBLE)
    gv_wide_code_ready(-1);
#endif
#endif
#if CV_C2
    if (!(g_cv_np_staged & CV_NP_WEIGHTS) && !(g_cv_lite && g_cv_lite < 3 && g_cv_flex && cv_initialized_flex == g_cv_flex)) {
        __atomic_store_n(&cv_c2_r1_ok, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&cv_c2_r1_need, 0u, __ATOMIC_RELEASE);
    }
#endif
    cv_gov_reset();
#ifdef CV_OTABLE
    cv_own_pend_active = cv_own_pend_tier = cv_own_logged = 0u;
#endif
#if CV_MV_FG && CV_TRUST
    cv_mv_fb = cv_mv_fb_run = cv_mv_id_good = cv_mv_id_bad = 0u;
    cv_mv_fb_gen = 0xffffffffu;
#endif
    __atomic_store_n(&cv_pending_seq, 0, __ATOMIC_RELEASE);
    cv_label = NULL;
    canvas_invalidate();
}

#if CV_C2
/* IO thread (bb_io): stream c2_r1.fp16 into the already-allocated weight region off the flip thread, and poll c2_bic.
   Until ready, C2 stays off and the normal canvas path runs on cv_weights. */
static __attribute__((unused)) void canvas_c2_io_tick(void)
{
    if (__atomic_load_n(&cv_c2_r1_need, __ATOMIC_ACQUIRE) && !(g_cv_np_staged & CV_NP_WEIGHTS)) {
        canvas_c2_init();
        if (__atomic_load_n(&cv_c2_state, __ATOMIC_ACQUIRE) <= 0) {
            __atomic_store_n(&cv_c2_r1_need, 0u, __ATOMIC_RELEASE);
            return;
        }
        if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) ||
            __atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE) == 1 ||
            !__atomic_load_n(&cv_initialized_pool, __ATOMIC_ACQUIRE))
            return;
        FILE *rf = fopen(CV_C2_R1_FILE, "rb");
        long fsz = -1L;
        if (rf) {
            if (fseek(rf, 0, SEEK_END) == 0) fsz = ftell(rf);
            if (fsz == (long)CV_WEIGHT_BYTES && fseek(rf, 0, SEEK_SET) != 0) fsz = -1L;
        }
        if (fsz != (long)CV_WEIGHT_BYTES) {
            if (rf) fclose(rf);
            lg("CANVAS: c2_nonvec disabled: %s missing or wrong size (%ld != %u), staying on base canvas\n",
               CV_C2_R1_FILE, fsz, CV_WEIGHT_BYTES);
            __atomic_store_n(&cv_c2_r1_ok, 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_state, -1, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_r1_need, 0u, __ATOMIC_RELEASE);
            return;
        }
        __atomic_store_n(&cv_c2_loading, 1u, __ATOMIC_SEQ_CST);
        if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_SEQ_CST) ||
            !__atomic_load_n(&cv_initialized_pool, __ATOMIC_SEQ_CST) ||
            !__atomic_load_n(&cv_c2_r1_need, __ATOMIC_SEQ_CST)) {
            __atomic_store_n(&cv_c2_loading, 0u, __ATOMIC_RELEASE);
            fclose(rf);
            return;
        }
        int drained = 0;
        for (uint32_t w = 0; w < 500u; ++w) {
            if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) ||
                !__atomic_load_n(&cv_initialized_pool, __ATOMIC_ACQUIRE))
                break;
            if (!__atomic_load_n(&cv_busy, __ATOMIC_SEQ_CST)) {
                uint32_t ps = __atomic_load_n(&cv_pending_seq, __ATOMIC_ACQUIRE);
                if (!ps || !cv_label || *cv_label == ps) { drained = 1; break; }
            }
            sceKernelUsleep(200);
        }
        if (!drained) {
            __atomic_store_n(&cv_c2_loading, 0u, __ATOMIC_RELEASE);
            fclose(rf);
            return;
        }
        uint8_t *dst = cv_ptr(CV_WEIGHT_OFFSET);
        size_t got = 0;
        int rc = canvas_c2_stream_r1(rf, dst, &got, 1);
        fclose(rf);
        if (rc < 0) {   /* hibernation requested mid-stream: yield within 16 KB and re-stage on wake */
            cv_initialized_flex = NULL;
            __atomic_store_n(&cv_initialized_pool, NULL, __ATOMIC_RELEASE);
            canvas_invalidate();
            __atomic_store_n(&cv_c2_loading, 0u, __ATOMIC_SEQ_CST);
            return;
        }
        if (rc > 0) {
            memcpy(dst + CV_PC_WB_VQ_OFFSET, pc_wb_vq, CV_PC_WB_BYTES);
            memcpy(dst + CV_PC_WB_C2_OFFSET, pc_wb_c2, CV_PC_WB_BYTES);
            CV_SFENCE();
            canvas_invalidate();
            __atomic_store_n(&cv_c2_r1_ok, 1u, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_r1_need, 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_loading, 0u, __ATOMIC_RELEASE);
            lg("CANVAS: c2_nonvec weights loaded on io thread: R1 %u bytes from %s + N7 %u bytes (out=%s)\n",
               CV_WEIGHT_BYTES, CV_C2_R1_FILE, CV_PC_WB_BYTES,
               __atomic_load_n(&cv_c2_bic, __ATOMIC_ACQUIRE) ? "bicubic" : "bilinear");
        } else {
            memcpy(dst, cv_weights, CV_WEIGHT_BYTES);
#if CV_PC
            memcpy(dst + CV_PC_WB_VQ_OFFSET, pc_wb_vq, CV_PC_WB_BYTES);
#endif
            CV_SFENCE();
            canvas_invalidate();
            __atomic_store_n(&cv_c2_r1_ok, 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_state, -1, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_r1_need, 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&cv_c2_loading, 0u, __ATOMIC_RELEASE);
            lg("CANVAS: c2_nonvec disabled: %s short or altered read (%zu != %u), staying on base canvas\n",
               CV_C2_R1_FILE, got, CV_WEIGHT_BYTES);
        }
    }
    if (canvas_c2_active()) {
        uint64_t now = sceKernelGetProcessTime();
        if (!cv_c2_bic_t || now - cv_c2_bic_t >= 2000000u) {
            cv_c2_bic_t = now;
            uint32_t bic = canvas_c2_read_bic(cv_c2_bic_init);
            __atomic_store_n(&cv_c2_bic, bic, __ATOMIC_RELEASE);
            if (bic != cv_c2_bic_logged) {
                lg("CANVAS: c2_nonvec candidate fetch: %s\n", bic ? "bicubic" : "bilinear");
                cv_c2_bic_logged = bic;
            }
        }
    }
}
#endif

static void canvas_close(void)
{
    if (!cv_ctl || canvas_release_blocked()) return;
    canvas_forget_pool();
    size_t bytes = CV_CTL_BYTES;
    void *ctl = cv_ctl;
    free_dm_block(&ctl, &cv_ctl_phys, &bytes, "canvas control");
    cv_ctl = NULL;
}

static const char *canvas_stop_name(uint32_t why)
{
    return why == 1u ? "scanout format or size changed" : why == 2u ? "scanout pitch changed" : "canvas pool not ready";
}

/* one log line per stop episode, again at most every 30 s while it lasts (submit thread) */
static void canvas_stop_note(uint32_t why, uint32_t pitch)
{
    uint64_t now = sceKernelGetProcessTime();
    if (why != cv_stop_why) { cv_stop_n = 0; cv_stop_seq = cv_last_seq + 1u; }
    cv_stop_n++;
    if (why != cv_stop_why || now - cv_stop_t >= 30000000u) {
        lg("CANVAS: native frames since seq %u: %s (scanout %ux%u dfmt %u fmt 0x%x pitch %u neo %d; the canvas needs "
           "1920x1080 dfmt 10, or dfmt 9 fmt 0x88000000 with canvas_10bit), %u frames so far\n", cv_stop_seq,
           canvas_stop_name(why), (unsigned)g_bw, (unsigned)g_bh, (unsigned)g_t_dfmt, (unsigned)g_cv_scanout_fmt, pitch,
           (int)g_is_neo, cv_stop_n);
        cv_stop_why = why;
        cv_stop_t = now;
    }
}

/* submit failure (cv_fault 2): after 2 / 4 / 8 s run again if the failed canvas frame finished on the GPU (its label
   arrived: nothing of ours is left in the ring), else native for the session */
static void canvas_retry_check(void)
{
    if (sceKernelGetProcessTime() - cv_fault_t < (2000000ull << cv_retries)) return;
    uint32_t ps = cv_pending_seq;
    if (!ps || (cv_label && *cv_label == ps)) {
        cv_retries++;
        __atomic_store_n(&cv_fault, 0, __ATOMIC_RELEASE);
        canvas_invalidate();
        lg("CANVAS: retry %u/%u after the submit failure (the failed canvas frame finished on the GPU)\n", cv_retries,
           CV_RETRY_MAX);
    } else {
        __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
        lg("CANVAS: no retry after the submit failure (the failed canvas frame seq %u never finished on the GPU): native "
           "only for this session\n", ps);
    }
}

/* the control block (descriptor tables, DCBs, labels): DirectMemory only, allocated with the pool at frame 120 */
#if CV_CAMMV
/* CAMNET-b Z3: a drop from confirmed back to the shadow; the CV_CAM_MAX_DROPS-th turns cam_mv off for the session */
static void canvas_cam_dropped(void)
{
    if (++cv_cam_drops >= CV_CAM_MAX_DROPS && cv_cam_state > 0) {
        cv_cam_state = -1;
        lg("CANVAS: cam_mv dropped %u times: off for this session (own flow)\n", cv_cam_drops);
    }
}

static int canvas_cam_ready(void)
{
    if (cv_cam_state) return cv_cam_state > 0;
    cv_cam_state = -1;
    if (!g_xcam_off) { lg("CANVAS: cam_mv: xcam8 not placed: off\n"); return 0; }
    size_t fa = 0;
    if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa) != 0 || fa < CV_CAM_BYTES + (16u << 20)) {
        lg("CANVAS: cam_mv: FlexibleMemory free 0x%zx < 0x%x + 16 MB kept for the game: off\n", fa, CV_CAM_BYTES);
        return 0;
    }
    cv_cam_buf = alloc_flex_gpu(CV_CAM_BYTES, 0x10000u);
    if (!cv_cam_buf) { lg("CANVAS: cam_mv: FlexibleMemory map failed: off\n"); return 0; }
    memset(cv_cam_buf, 0, CV_CAM_BYTES);
    cv_cam_state = 1;
    lg("CANVAS: cam_mv ready: 480x270 camera vector target %p (0x%x bytes FlexibleMemory, 0 DirectMemory)\n", cv_cam_buf,
       CV_CAM_BYTES);
    return 1;
}

/* harvest of a camera frame: r = canvas_mv_check (1 good, 0 no evidence, -1 bad); the camera's own trust, never the
   game-vector state (gv_mvfg_*) */
/* CAMNET-b Z1 / F1: frozen camera vectors (a stale CB at an old address: the matrix bytes never change, H = I, v = 0)
   while the camera really pans. Only on a shadow frame (the net's own flow is in gmv_stats block 1) and only when gv
   says the matrix bytes were identical for CV_CAM_STATIC_N captures: every check cell |v| < 0.5 px, and the own flow
   of the changing cells (zero-motion error > .03, >= 24 of 64) is one coherent global motion: median |own| >= 2 px
   and the resultant of their unit vectors >= 0.8. Grass / water under a still camera changes too, but its own flow
   is small or points every way: not frozen (review F1). */
#define CV_CAM_STATIC_N 8u
static float cv_sqrtf(float x)   /* no libm in the plugin: bit-hack start + 4 Newton steps (rel. error < 1e-6) */
{
    if (!(x > 0.f)) return 0.f;
    union { float f; uint32_t u; } v = { x };
    v.u = 0x1fbd1df5u + (v.u >> 1);
    float r = v.f;
    for (int k = 0; k < 4; ++k) r = .5f * (r + x / r);
    return r;
}
static int canvas_cam_frozen(const float *st)
{
    float mags[64], ux = 0.f, uy = 0.f;
    uint32_t moving = 0;
    for (uint32_t j = 0; j < 64u; ++j) {
        float e0 = st[4u * j + 1u], mag = st[4u * j + 2u];
        if (!(mag >= 0.f && mag < .5f)) return 0;
        if (!(e0 > .03f)) continue;
        float ox = st[256u + 4u * j], oy = st[256u + 4u * j + 1u];
        float n2 = ox * ox + oy * oy;
        if (!(n2 >= 0.f && n2 < 1e8f)) continue;
        float n = n2 > 0.f ? cv_sqrtf(n2) : 0.f;
        mags[moving++] = n;
        if (n > 0.f) { ux += ox / n; uy += oy / n; }
    }
    if (moving < 24u) return 0;
    for (uint32_t a = 1; a < moving; ++a)   /* insertion sort, 64 at most */
        for (uint32_t b = a; b > 0 && mags[b] < mags[b - 1u]; --b) { float t = mags[b]; mags[b] = mags[b - 1u]; mags[b - 1u] = t; }
    float med = mags[moving / 2u];
    float res = cv_sqrtf(ux * ux + uy * uy) / (float)moving;
    return med >= 2.f && res >= .8f;
}

static void canvas_cam_judge(int r)
{
    if (r > 0) { cv_cam_good++; cv_cam_wgood++; cv_cam_run = 0; }
    else if (r < 0) { cv_cam_bad++; cv_cam_wbad++; cv_cam_run++; }
    else { cv_cam_neutral++; cv_cam_wneutral++; }
    uint32_t was = cv_cam_conf;
    if (!cv_cam_conf) {
        /* CAMNET-b Z3: each drop doubles the good checks a new confirmation needs (30, 60, 120, 240) */
        uint32_t need = CV_CAM_CONF << (cv_cam_drops < 3u ? cv_cam_drops : 3u);
        if (cv_cam_good >= need && cv_cam_good >= cv_cam_bad) cv_cam_conf = 1;
    } else if (cv_cam_run >= 15u) {
        cv_cam_conf = 0;
    }
    if (was != cv_cam_conf) {
        lg("CANVAS: cam_mv camera vectors %s (check good %u, no evidence %u, bad %u%s)\n",
           cv_cam_conf ? "CONFIRMED: used for the generated frame" : "dropped back to the shadow", cv_cam_good, cv_cam_neutral,
           cv_cam_bad, cv_cam_run >= 15u ? ", 15 bad in a row" : "");
        cv_cam_good = cv_cam_bad = cv_cam_neutral = cv_cam_run = 0;
        gv_cam_mv_confirm((int)cv_cam_conf);
        if (!cv_cam_conf) canvas_cam_dropped();
    }
}

/* window end (CV_WINDOW frames): a confirmed camera with more bad than good checks in the window goes back to the shadow;
   CAMNET-b Z3: a confirmed camera that gave no camera frame in the whole window (the follow died, no capture, no
   depth) is no longer confirmed either: gv must not hold LOCKED on it */
static void canvas_cam_window(int frames)
{
    if (cv_cam_conf && (!frames || cv_cam_wbad > cv_cam_wgood)) {
        cv_cam_conf = 0;
        if (frames)
            lg("CANVAS: cam_mv camera vectors dropped back to the shadow (window good %u < bad %u)\n", cv_cam_wgood, cv_cam_wbad);
        else
            lg("CANVAS: cam_mv no camera frame in a whole window: the camera is no longer confirmed\n");
        cv_cam_good = cv_cam_bad = cv_cam_neutral = cv_cam_run = 0;
        gv_cam_mv_confirm(0);
        if (frames) canvas_cam_dropped();
    }
    cv_cam_wgood = cv_cam_wbad = cv_cam_wneutral = 0;
}
#endif

#if CV_EGOMO
static void canvas_ego_dropped(void)
{
    if (++cv_ego_drops >= CV_EGO_MAX_DROPS && cv_ego_state > 0) {
        cv_ego_state = -1;
        lg("CANVAS: egomo dropped %u times: off for this session (own flow)\n", cv_ego_drops);
    }
}

static int canvas_ego_ready(void)
{
    if (cv_ego_state) return cv_ego_state > 0;
    cv_ego_state = -1;
    size_t fa = 0;
    if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa) != 0 || fa < CV_EGO_BUF_BYTES + (16u << 20)) {
        lg("CANVAS: egomo: FlexibleMemory free 0x%zx < 0x%x + 16 MB kept for the game: off\n", fa, CV_EGO_BUF_BYTES);
        return 0;
    }
    cv_ego_buf = alloc_flex_gpu(CV_EGO_BUF_BYTES, 0x10000u);
    if (!cv_ego_buf) { lg("CANVAS: egomo: FlexibleMemory map failed: off\n"); return 0; }
    memset(cv_ego_buf, 0, CV_EGO_BUF_BYTES);
    static const struct { const uint32_t *code; uint32_t bytes; } sh[5] = {
        { egomo_pyr_code,   (uint32_t)sizeof(egomo_pyr_code)   },
        { egomo_bm_code,    (uint32_t)sizeof(egomo_bm_code)    },
        { egomo_solve_code, (uint32_t)sizeof(egomo_solve_code) },
        { egomo_vec_code,   (uint32_t)sizeof(egomo_vec_code)   },
        { egomo_ref_code,   (uint32_t)sizeof(egomo_ref_code)   },
    };
    uint32_t off = CV_EGO_CODE_OFF;
    for (uint32_t i = 0; i < 5u; ++i) {
        off = (off + 255u) & ~255u;
        if (off + sh[i].bytes > CV_EGO_BUF_BYTES) {
            lg("CANVAS: egomo: shader slice overflow: off\n");
            return 0;
        }
        cv_ego_off[i] = off;
        memcpy((uint8_t *)cv_ego_buf + off, sh[i].code, sh[i].bytes);
        off += sh[i].bytes;
    }
    CV_SFENCE();
    cv_ego_state = 1;
    lg("CANVAS: egomo ready: 480x270 ego-motion arena %p (0x%x bytes FlexibleMemory, code 0x%x B, 0 DirectMemory)\n",
       cv_ego_buf, CV_EGO_BUF_BYTES, off - CV_EGO_CODE_OFF);
    return 1;
}

static void canvas_ego_clear_targets(void)
{
    if (!cv_ego_buf) return;
    memset(cv_ego_buf, 0, CV_EGO_VEC_BYTES);                           /* +0x000000 480x270 ego_vec_out */
    memset((uint8_t *)cv_ego_buf + 0x080000u, 0, CV_EGO_VEC_BYTES);    /* +0x080000 480x270 ego_vec_raw (flex fallback) */
    memset((uint8_t *)cv_ego_buf + 0x168000u, 0, 0x2800u);             /* +0x168000 ego_pose + 10 KB scratch (still flags) */
    CV_SFENCE();
}

static void canvas_ego_judge(int r)
{
    if (r > 0) { cv_ego_good++; cv_ego_wgood++; cv_ego_run = 0; }
    else if (r < 0) { cv_ego_bad++; cv_ego_wbad++; cv_ego_run++; }
    else { cv_ego_neutral++; cv_ego_wneutral++; }
    uint32_t was = cv_ego_conf;
    if (!cv_ego_conf) {
        uint32_t need = CV_EGO_CONF << (cv_ego_drops < 3u ? cv_ego_drops : 3u);
        if (cv_ego_good >= need) {
            if (cv_ego_bad * 4u <= cv_ego_good) {   /* bad / (good + bad) <= 20% */
                cv_ego_conf = 1;
                cv_ego_conf_seq = cv_pending_seq + 1u;
            } else {
                lg("CANVAS: egomo shadow window rejected (good %u, bad %u > 20%%): staying in shadow\n",
                   cv_ego_good, cv_ego_bad);
                cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0;
            }
        }
    } else if (cv_ego_run >= 15u) {
        cv_ego_conf = 0;
    }
    if (was != cv_ego_conf) {
        lg("CANVAS: egomo vectors %s (check good %u, no evidence %u, bad %u%s)\n",
           cv_ego_conf ? "CONFIRMED (bad <= 20%): used for the generated frame" : "dropped back to the shadow",
           cv_ego_good, cv_ego_neutral, cv_ego_bad, cv_ego_run >= 15u ? ", 15 bad in a row" : "");
        cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0;
        cv_ego_sh_armed = 0u;
        gv_egomo_confirm((int)cv_ego_conf);
        if (!cv_ego_conf) canvas_ego_dropped();
    }
}

static void canvas_ego_window(int frames)
{
    if (cv_ego_conf && (!frames || cv_ego_wbad * 4u > cv_ego_wgood)) {
        cv_ego_conf = 0;
        if (frames)
            lg("CANVAS: egomo vectors dropped back to the shadow (window good %u, bad %u > 20%%)\n", cv_ego_wgood, cv_ego_wbad);
        else
            lg("CANVAS: egomo no frame in a whole window: no longer confirmed\n");
        cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0;
        cv_ego_sh_armed = 0u;
        gv_egomo_confirm(0);
        if (frames) canvas_ego_dropped();
    }
    cv_ego_wgood = cv_ego_wbad = cv_ego_wneutral = 0;
}
#endif

/* np_slim (main.c np_slim_note sets it to np_slim_ctl_flex): the control block in FlexibleMemory first, game
   DirectMemory when that fails or returns 0 (no netpool layout, or FlexibleMemory short: np_slim_own_in_flex);
   0 = no flag, the block stays in game DirectMemory as before */
static void *(*cv_ctl_flex_fn)(size_t sz, size_t align) = 0;
static void canvas_ctl_flex(void)
{
    if (cv_ctl || !cv_ctl_flex_fn) return;
    cv_ctl = (uint8_t *)cv_ctl_flex_fn(CV_CTL_BYTES, 0x10000u);
    if (!cv_ctl) return;
    cv_ctl_phys = -1L;
    memset(cv_ctl, 0, CV_CTL_BYTES);
}

static int canvas_ctl_alloc(void)
{
    canvas_ctl_flex();
    if (!cv_ctl) {
        g_dm_no_flex = 1;
        cv_ctl = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), CV_CTL_BYTES, 0x10000u, 0, &cv_ctl_phys);
        g_dm_no_flex = 0;
        if (cv_ctl) memset(cv_ctl, 0, CV_CTL_BYTES);
    }
    return cv_ctl != NULL;
}

static int canvas_setup(void)
{
    if (__atomic_load_n(&cv_fault, __ATOMIC_RELAXED) == 2) canvas_retry_check();
    if (__atomic_load_n(&cv_fault, __ATOMIC_RELAXED)) return 0;
    if (!g_work || g_work != g_pre_work || g_pre_work_sz != cv_pool_need() || (g_cv_lite && g_cv_lite < 3 && !g_cv_flex)) {
        canvas_stop_note(3u, 0);
        return 0;
    }
    if (g_pre_size + g_gpu_sz + cv_pool_need() + CV_CTL_BYTES > CV_LIMIT) {
        lg("CANVAS: allocation exceeds budget, native only\n");
        __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
        return 0;
    }
    canvas_ctl_flex();
    if (!cv_ctl) {
        g_dm_no_flex = 1;   /* DirectMemory only */
        cv_ctl = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), CV_CTL_BYTES, 0x10000u, 0, &cv_ctl_phys);
        g_dm_no_flex = 0;
        if (!cv_ctl) {
            lg("CANVAS: no descriptor memory, native only\n");
            __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
            return 0;
        }
        memset(cv_ctl, 0, CV_CTL_BYTES);
    }
    if (__atomic_load_n(&cv_initialized_pool, __ATOMIC_ACQUIRE) != g_work) {
        int flex_kept = g_cv_lite && g_cv_lite < 3 && g_cv_flex && cv_initialized_flex == g_cv_flex;
        /* netpool: weights / code in the pool were written once by the netpool thread and stay there;
           lite: weights / code in g_cv_flex survive DirectMemory hibernation without a disk re-read */
        if (g_cv_lite < 3 && !(g_cv_np_staged & CV_NP_WEIGHTS) && !flex_kept)
            canvas_stage_base_weights(cv_ptr(CV_WEIGHT_OFFSET));   /* pc-lite: no RIFE pass; R1 loads on bb_io */
        if (!(g_cv_np_staged & CV_NP_CODE) && !flex_kept) {
        for (uint32_t i = 0; i < CV_COUNT; ++i) {
            memcpy(cv_ptr(CV_CODE_OFFSET) + cv_pass[i].offset, cv_pass[i].code, cv_pass[i].bytes);
        }
        if (g_cv_lite)   /* the 720p passes: only the FlexibleMemory code block (or the pc-lite pool) has room for them */
            for (uint32_t i = 0; i < CV_720_COUNT; ++i)
                memcpy(cv_ptr(CV_CODE_OFFSET) + cv_pass720[i].offset, cv_pass720[i].code, cv_pass720[i].bytes);
        if (g_cv_lite >= 3) {   /* the Y + CoCg history variants (after the 720p code) */
            for (uint32_t i = 0; i < CV_HY_COUNT; ++i)
                memcpy(cv_ptr(CV_CODE_OFFSET) + cv_passy[i].offset, cv_passy[i].code, cv_passy[i].bytes);
#if CV_PC
            memcpy(cv_ptr(CV_CODE_OFFSET) + CV_PC_WB_PCL_OFFSET, pc_wb_vq, CV_PC_WB_BYTES);
#endif
        }
#if CV_WIDE
        uint32_t wst = 0u;
        if (gv_wide_on()
#if defined(GV_HAS_WIDE_POSSIBLE)
            || gv_wide_possible()   /* pinned mv_fg: stage gmv_splat_w upfront in case pin falls back to gv_wide */
#endif
#if CV_CAMMV
            || gv_cam_mv_on()   /* cam_mv: the camera target is read by gmv_splat_w */
#endif
#if CV_EGOMO
            || gv_egomo_on()    /* egomo: the 480x270 ego-motion target is read by gmv_splat_w */
#endif
            ) {   /* gmv_splat_w: right after the main code, inside its 64 KB rounding (every layout) */
            for (uint32_t i = 0; i < CV_W_COUNT; ++i)
                memcpy(cv_ptr(CV_CODE_OFFSET) + cv_passw[i].offset, cv_passw[i].code, cv_passw[i].bytes);
            wst = 1u;
        }
        cv_passw_staged = wst;
        if (g_cv_lite && g_cv_lite < 3) cv_passw_flex_staged = wst;
#endif
        }
#if CV_WIDE
        else {
            cv_passw_staged = (g_cv_np_staged & CV_NP_CODE) ? 1u : cv_passw_flex_staged;
        }
        cv_passw_warned = 0u;
#if defined(GV_HAS_WIDE_POSSIBLE)
        gv_wide_code_ready((int)cv_passw_staged);
#endif
#endif
        if (g_cv_720 && !g_cv_lite)   /* np720 (main.c canvas_np_choose): the full layout's code group (in the pool or
                                         not) gets the 720p passes after the main code; the group has room for them */
            for (uint32_t i = 0; i < CV_720_COUNT; ++i) {
                memcpy(cv_ptr(CV_CODE_OFFSET) + cv_pass720[i].offset, cv_pass720[i].code, cv_pass720[i].bytes);
                if (g_cv_np & CV_NP_CODE)   /* the code group in the non-coherent pool view: write the lines back */
                    cv_np_writeback(cv_ptr(CV_CODE_OFFSET) + cv_pass720[i].offset, cv_pass720[i].bytes);
            }
        if (g_cv_lite && g_cv_lite < 3) cv_initialized_flex = g_cv_flex;
        CV_SFENCE();
        __atomic_store_n(&cv_initialized_pool, g_work, __ATOMIC_RELEASE);
        canvas_invalidate();
        lg("CANVAS: live 1080p midpoint, %u passes, direct=%zu bytes (pool %u, scanout %zu, control %u, base %u)\n",
           CV_COUNT, g_pre_size + g_gpu_sz + cv_pool_need() + CV_CTL_BYTES, (unsigned)cv_pool_need(),
           g_pre_size, CV_CTL_BYTES, g_gpu_sz);
        if (g_cv_lite >= 3)
            lg("CANVAS: pc-lite pool (%s): the net order only (game vectors), DirectMemory pool %zu (scratch %u, depth, code, "
               "history %u) instead of %u + FlexibleMemory, no frame without the game's vectors, scanout %s\n",
               g_cv_lite == 3 ? "frame A as Y 1080p + CoCg 540p" : "no history: A from the game's previous buffer on its 2/3/4-buffer ring",
               cv_pool_need(), CV_PCL_SCRATCH_BYTES, g_cv_lite == 3 ? CV_PCL_HIST_BYTES : 0u, CV_POOL_BYTES,
               g_cv_720 ? "1280x720 (canvas_720 flag)" : "1080p");
        else if (g_cv_lite)
            lg("CANVAS: lite pool (%s): weights + code in FlexibleMemory %p (%u bytes), DirectMemory pool %zu instead of %u, scanout %s\n",
               g_cv_lite == 1 ? "1080p history kept" : "no history: A from the game's previous buffer on its 2/3/4-buffer ring",
               g_cv_flex, CV_LITE_FLEX_BYTES, cv_pool_need(), CV_POOL_BYTES, g_cv_720 ? "1280x720 (canvas_720 flag)" : "1080p");
        if (g_cv_np)
            lg("CANVAS: netpool layout: groups 0x%02x in the external pool (scratch %s, weights %s, history %s, code %s, depth %s), "
               "written by the netpool thread 0x%02x; game DirectMemory for the canvas pool %zu bytes%s\n", g_cv_np,
               (g_cv_np & CV_NP_SCRATCH) ? "pool" : "game", (g_cv_np & CV_NP_WEIGHTS) ? "pool" : "game",
               (g_cv_np & CV_NP_HISTORY) ? "pool" : "game", (g_cv_np & CV_NP_CODE) ? "pool" : "game",
               (g_cv_np & CV_NP_DEPTH) ? "pool" : "game", g_cv_np_staged,
               (g_np_work ? (size_t)0 : cv_pool_need()) + g_cv_hist_sz, g_cv_lite ? " + the lite FlexibleMemory block" : "");
        if (CV_STEADY_ANCHOR) lg("CANVAS: stationary layer guard active (RGB + structure)\n");
        if (CV_EDGE_HISTORY) lg("CANVAS: full-resolution edge guide and stationary history active\n");
        if (CV_DEPTH_FG) lg("CANVAS: depth_fg passes built in (depth_near, depth_mbs); %s\n",
                            gv_zfg_on() ? "this title is listed in depth_fg" : "title not in depth_fg: passes exit at once");
#if CV_MV_FG
        lg("CANVAS: mv_fg passes built in (gmv_clear, gmv_splat, gmv_resolve, gmv_post, gmv_gather = gather + v2.36 HUD guard); %s\n",
           gv_mvfg_on() ? "this title is listed in mv_fg: game vectors replace the net when the target is found"
                        : "title not in mv_fg: never dispatched");
#endif
        lg("CANVAS: quarter-grid zero-motion candidate (stillness evidence, 5x5 opening) active\n");
    }
    return 1;
}

static void canvas_float_texture(uint32_t *t, uint64_t a, uint32_t w, uint32_t h, uint32_t pitch, uint32_t format)
{
    make_t_ex(t, a, w, h, pitch, 8u, 0);
    t[1] = (t[1] & 255u) | (format << 20) | (7u << 26);
}

/* T# of a scanout-format surface (A / B / mid / history) with the data format the caller read once (make_t reads the
   global g_t_dfmt, which RegisterBuffers may change on another thread meanwhile) */
static void canvas_scene_texture(uint32_t *t, uint64_t a, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tidx, uint32_t dfmt)
{
    make_t(t, a, w, h, pitch, tidx);
    t[1] = (t[1] & ~(63u << 20)) | (dfmt << 20);
}

static uint32_t *canvas_stamp(uint32_t *p, uint64_t addr, int counter, uint32_t value)
{
    *p++ = PKT3(0x47, 5, 0);
    *p++ = 0x00000528;
    *p++ = (uint32_t)addr;
    *p++ = (counter ? 0x60000000u : 0x40000000u) | ((uint32_t)(addr >> 32) & 0xffffu);
    *p++ = value;
    *p++ = 0;
    return p;
}

#if CV_C236
#include "c236tier.h"
#endif

/* GOVBUSY4: one canvas window is complete (canvas_harvest, at the PASSES line). Generation that yields only copies for
   CV_GOV_COPIES_RUN windows in a row goes off like the busy rule (the same counter: the FG-off notice and, the second
   time, the classic memo of busy_memo.h), with the verdict "the game's own load" so that the probe up runs on the
   normal pause also while the game is late without generation (a 20-27 fps title would never be on time).
   GOVDEPTH2: with the gov_depth flag, a run whose last window had busy skips not counted (cheap canvas, the game keeps
   frames in flight: every built frame cold after a skip, so copies) still switches FG off, but not as a busy OFF: no
   cv_gov_busy_off_count, so no classic memo / .nopool from busy_memo.h (the cheapest tier is not too slow there) */
static void cv_gov_copies_window(void)
{
    uint32_t n = cv_samples, cp = cv_copies > cv_copies_static ? cv_copies - cv_copies_static : 0u;
    uint32_t dwin = cv_gov_depth_win, dcnt = cv_gov_depth_cwin;
    cv_gov_depth_win = cv_gov_depth_cwin = 0u;
    int ok = n >= CV_WINDOW && cp * 100u >= n * 95u && cv_win_stall * 10u <= n && g_cv_lite < 3 && !cv_gov_is60 &&
             cv_gov_tier != CV_GOV_OFF && !__atomic_load_n(&cv_gov_pin, __ATOMIC_ACQUIRE);
    cv_gov_copies_run = ok ? cv_gov_copies_run + 1u : 0u;
    if (cv_gov_copies_run < CV_GOV_COPIES_RUN) return;
    cv_gov_copies_run = 0u;
    uint32_t prev = cv_gov_down(CV_GOV_OFF, sceKernelGetProcessTime());
    cv_gov_bound = 1u; cv_gov_verdict = 0; cv_gov_trial = 0u;
    if (__atomic_load_n(&cv_gov_depth_on, __ATOMIC_RELAXED) && dwin && !dcnt) {
        cv_gov_gen_t = 0ull;   /* as cv_gov_busy_off_count: no probe kept since this OFF */
        __atomic_add_fetch(&cv_gov_depth_off_n, 1u, __ATOMIC_RELEASE);   /* the FG-off notice, not the memo count */
        lg("CANVAS: gov_depth: copies OFF without memo (%u busy skips not counted in the last window: the game keeps "
           "frames in flight, not the canvas cost)\n", dwin);
    } else
        cv_gov_busy_off_count(sceKernelGetProcessTime());
    __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
    lg("CANVAS: budget governor: %u windows in a row with >= 95 %% copies of the real frame (%u of %u, %u static): "
       "generation yields nothing: tier %u -> 3 (FG off, a probe up after the pause)\n", CV_GOV_COPIES_RUN, cp, n,
       cv_copies_static, prev);
}

static void canvas_harvest(void)
{
    if (!cv_pending_seq || !cv_label || *cv_label != cv_pending_seq) return;
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    /* stamp k + 1 follows the k-th dispatched pass (cv_pend_order[k], or pass k) */
    if (t[cv_pend_count] <= t[0]) return;
    uint64_t before_gather = t[CV_COUNT + 1u];
    uint64_t fence = before_gather > t[cv_pend_wait] ? before_gather - t[cv_pend_wait] : 0;
    cv_fence_ticks += fence;
#if CV_C236
    if (cv_pend_c236) cv_c236_harvest(t, before_gather, fence);   /* its own pass list, not the net's passes */
    else
#endif
    for (uint32_t k = 0; k < cv_pend_count; ++k) {
        uint32_t i = cv_pend_order ? cv_pend_order[k] : k;
        uint64_t start = k == cv_pend_wait ? before_gather : t[k];
        if (t[k + 1] >= start) cv_pass_ticks[i] += t[k + 1] - start;
    }
    if (!cv_samples) {
        cv_first_cpu = cv_cpu;
        cv_first_gpu = t[0];
    }
    cv_last_cpu = cv_cpu;
    cv_last_gpu = t[0];
    uint64_t gov_ticks = 0;
    {   /* netpool statistics: GPU time of this canvas DCB without the wait for the flip */
        uint64_t ft = t[cv_pend_count] - t[0];
        ft = ft > fence ? ft - fence : 0;
        gov_ticks = ft;
        __atomic_add_fetch(&cv_np_gpu_sum, ft, __ATOMIC_RELAXED);
        if (ft > __atomic_load_n(&cv_np_gpu_max, __ATOMIC_RELAXED)) __atomic_store_n(&cv_np_gpu_max, ft, __ATOMIC_RELAXED);
        __atomic_add_fetch(&cv_np_gpu_n, 1u, __ATOMIC_RELAXED);
    }
#if CV_DEPTH_FG
    if (cv_zpend_read) {
        int zpl = canvas_depth_plausible(cv_ptr(cv_zpend_slot));
        if (zpl) {
            cv_zok_seq = cv_pending_seq; cv_zok_gen = cv_zpend_gen;
            gv_zfg_good();   /* gvcache: confirmation */
        } else {
            cv_zn_bad++;
        }
        uint32_t zrun = cv_zcheck(zpl, cv_zpend_gen);
        int zst = zrun ? 0 : cv_zstale_step(zpl, cv_zpend_gen);
        if (zst) gv_zfg_stale(cv_zpend_gen, zst > 0);
        if (zrun) {
            lg("CANVAS: game depth implausible for %u frames: FG without depth until gv finds the target again\n", zrun);
            gv_zfg_invalid(cv_zpend_gen);
        }
        cv_zpend_read = 0;
    }
#endif
    cv_np_fresh(g_work + CV_O(RESET), 12u);
    float reason = *(volatile float *)(g_work + CV_O(RESET));
#if CV_C236
    if (cv_pend_c236) reason = cv_pend_c236 == 2u ? 1.f : 0.f;   /* the net did not run: its reset flag is from before */
#endif
#if CV_EDGE_HISTORY && defined(GV_HAS_NOTE_MOTION)
    /* observed motion for gv_wide's re-search: cut_pause's luminance distance of the net, or on a 2.36 frame its own
       statistics (dominant motion, foreground blocks; review canvas_live.h:2013) */
    if (reason == 0.f &&
#if CV_C236
        (cv_pend_c236 ? cv_c236_moving(cv_pending_slot) :
#endif
        *((const volatile float *)(g_work + CV_O(RESET)) + 2) >= .02f
#if CV_C236
        )
#endif
        )
        gv_mvfg_note_motion(cv_pending_dt);
#endif
#if CV_C2
    cv_c2_warm = (cv_c2_pend && reason == 0.f) ? 1u : 0u;
    cv_c2_pend = 0u;
#endif
#if CV_MV_FG
    if (cv_mv_pend) cv_np_fresh(g_work + CV_O(GMV_STATS), CV_GMV_STATS_BYTES);
#if CV_CAMMV
    if (cv_cam_pend) {   /* a camera frame: its own trust (canvas_cam_judge), none of the game-vector state below */
        if (reason == 0.f) {
            const float *cst = (const float *)(g_work + CV_O(GMV_STATS));
            int r = canvas_mv_check(cst);
            if (r == 0 && cv_cam_spend && gv_cam_mv_static() >= CV_CAM_STATIC_N && canvas_cam_frozen(cst)) {
                r = -1; cv_cam_frozen++;   /* CAMNET-b Z1 / F1 */
            }
            canvas_cam_judge(r);
        }
        volatile uint64_t *cs = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_CAM_STAMP);
        if (cs[1] > cs[0]) { uint64_t ct = cs[1] - cs[0]; cv_cam_ticks += ct; gov_ticks += ct; cv_cam_tn++; }
        cs[0] = cs[1] = 0;
        cv_cam_pend = 0;
        cv_mv_pend = 0;
    }
#endif
#if CV_EGOMO
    if (cv_ego_pend) {   /* an egomo frame: its own trust (canvas_ego_judge), none of the game-vector state below */
        if (reason == 0.f) {
            const uint8_t *es = (const uint8_t *)cv_ego_buf + ((cv_ego_spar ^ 1u) ? 0x158000u : 0x148000u);
            cv_np_fresh(es, CV_EGO_SAMP_BYTES);
            gv_egomo_submit_samples(es, cv_ego_pseq);
            const float *cst = (const float *)(g_work + CV_O(GMV_STATS));
            canvas_ego_judge(canvas_mv_check(cst));
        }
        volatile uint64_t *es = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_EGO_STAMP);
        if (es[1] > es[0]) {
            uint64_t etick = es[1] - es[0];
            cv_ego_ticks += etick;
            gov_ticks += etick;
            cv_ego_tn++;
            if (cv_ego_pprobe) {
                uint64_t cur = es[0];
                for (uint32_t ei = 0u; ei < 6u; ++ei) {
                    uint64_t tp = es[2u + 2u * ei], tb = es[3u + 2u * ei];
                    if (tp >= cur) { cv_ego_pticks[ei] += tp - cur; cur = tp; }
                    if (tb >= cur) { cv_ego_bticks += tb - cur; cur = tb; }
                }
                cv_ego_pn++;
            }
        }
        for (uint32_t si = 0u; si < CV_EGO_NSTAMPS; ++si) es[si] = 0u;
        cv_ego_pend = cv_ego_spend = cv_ego_pprobe = 0u;
        cv_mv_pend = 0;
    }
#endif
    if (cv_mv_pend && reason == 0.f) {
        const float *mst = (const float *)(g_work + CV_O(GMV_STATS));
        int r = canvas_mv_check(mst);
#if CV_WIDE && CV_TRUST && defined(GV_HAS_FIT)
        if (r > 0 && cv_mv_wpstrict) r = canvas_mv_check_k(mst, .5f);
#endif
#if CV_TRUST
        if (cv_mv_pid || gv_mvfg_trusted(cv_mv_pgen)) {
            /* Identified target: photometric check decides ONLY for this frame (bad -> fallback next frame).
               Revoked only by identity in scanner or long-term statistical incompatibility (>= 360 checks, < 10% good). */
            if (r > 0) { cv_mvn_good++; gv_mvfg_good(); cv_mv_id_good++; }
            else if (r == 0) cv_mvn_neutral++;
            else { cv_mvn_bad++; cv_mv_id_bad++; }
            cv_mv_fb = r < 0 ? 1u : 0u;
#if defined(GV_HAS_VSTALE)
            if (!cv_mv_fb && cv_mv_fb_run >= 90u) gv_mvfg_stale(cv_mv_pgen, 0);
            cv_mv_fb_run = cv_mv_fb ? cv_mv_fb_run + 1u : 0u;
            if (cv_mv_fb_run == 90u) gv_mvfg_stale(cv_mv_pgen, 1);
#endif
            if (cv_mv_id_good >= cv_mv_id_bad && cv_mv_id_good >= 15u) cv_mv_id_good = cv_mv_id_bad = 0u;
            else if (cv_mv_id_good + cv_mv_id_bad >= 360u && cv_mv_id_good * 9u < cv_mv_id_bad) {
                lg("CANVAS: identified game vectors incompatible over %u checks (good %u, bad %u): revoking identification\n",
                   cv_mv_id_good + cv_mv_id_bad, cv_mv_id_good, cv_mv_id_bad);
                cv_mv_id_good = cv_mv_id_bad = cv_mv_fb = cv_mv_fb_run = 0u;
#if defined(GV_HAS_VSTALE)
                gv_mvfg_stale(cv_mv_pgen, 0);
#endif
#if defined(GV_HAS_SCAN)
                gv_mvfg_fail_why(1u);
#endif
#if defined(GV_HAS_FIT)
                gv_mvfg_invalid_gen(cv_mv_pgen);
#else
                gv_mvfg_invalid();
#endif
            }
        } else
#endif
        {   /* CHECKING (pre-identification only): fast reject of wrong candidates / decodes */
            int silent = 0, srep = 0;   /* srep: this drop is a silent report, not a failed check */
#if CV_WIDE
#if CV_TRUST && defined(GV_HAS_FIT)
            if (cv_mv_pgen != cv_mv_bgen) {
                cv_mv_bgen = cv_mv_pgen;
                cv_mv_bad = cv_mv_subpx = cv_mv_sgood = cv_mv_sbad = cv_mv_dmov = 0u;
            }
            if (gv_mvfg_moving(mst)) cv_mv_dmov++;
#endif
#if CV_TRUST && defined(GV_HAS_FIT) && CV_GMV_STATS_BYTES >= 3072u
            silent = cv_mv_wpend && r == 0 && canvas_mv_raw_silent(mst);
#endif
            if (cv_mv_wpend && cv_mv_wgen != cv_mv_wpgen) { cv_mv_wgen = cv_mv_wpgen; cv_mv_wgood = 0; cv_mv_zrun = 0; cv_mv_srun = 0; }
            if (silent) {
                /* no evidence about the decode; 90 such frames while the picture moves hand the trial to another
                   candidate (gv keeps the decode index: why 4) */
                if (gv_mvfg_moving(mst) && ++cv_mv_srun >= 90u) { cv_mv_srun = 0; cv_mv_bad = 14u; r = -1; srep = 1; CV_MV_WHY(4u); }
            } else if (cv_mv_wpend) {
                cv_mv_srun = 0;
                if (r > 0) { cv_mv_wgood++; cv_mv_zrun = 0; }
                else if (r < 0) cv_mv_zrun = 0;
                else if (cv_mv_wgood < 30u && gv_mvfg_check_wide(mst)) {
                    if (++cv_mv_zrun >= 45u) { cv_mv_zrun = 0; cv_mv_bad = 14u; r = -1; CV_MV_WHY(3u); }
                } else cv_mv_zrun = 0;
#if CV_TRUST && defined(GV_HAS_FIT) && CV_GMV_STATS_BYTES >= 3072u
                if (cv_mv_spend && cv_mv_wgood < 30u) {
                    if (r > 0) cv_mv_subpx = 0;
                    else if (r == 0) {
                        int sp = canvas_mv_subpx_moving(mst);
                        if (sp < 0) cv_mv_subpx = 0;
                        else if (sp > 0 && ++cv_mv_subpx >= 15u) { cv_mv_subpx = 0; cv_mv_bad = 14u; r = -1; CV_MV_WHY(3u); }
                    }
                }
#endif
            }
#endif
#if CV_TRUST
            if (cv_mv_pgen != cv_mv_qgen) { cv_mv_qgen = cv_mv_pgen; cv_mv_quiet = 0; cv_mv_sgood = cv_mv_sbad = 0; }
            if (cv_mv_spend && !silent) {
                if (r > 0) cv_mv_sgood++;
                else if (r < 0 && ++cv_mv_sbad >= 30u && cv_mv_sbad * 3u > cv_mv_sgood && cv_mv_bad < 14u)
                    cv_mv_bad = 14u;
            }
            if (r > 0) cv_mv_quiet = 0;
            else if (r == 0 && !silent && cv_mv_spend && gv_mvfg_moving(mst) && ++cv_mv_quiet >= GV_MV_QUIET_MAX) {
                lg("CANVAS: unconfirmed game vectors: %u moving frames without one good check: the decode fails\n", cv_mv_quiet);
                cv_mv_quiet = 0; cv_mv_bad = 14u; r = -1; CV_MV_WHY(2u);
            }
#endif
#if CV_TRUST && CV_WIDE && defined(GV_HAS_FIT)
            if (cv_mv_spend && cv_mv_wpend) gv_mvfg_fit(mst, cv_mv_wpgen);
#endif
            if (r > 0) { cv_mvn_good++; cv_mv_bad = 0; gv_mvfg_good(); }
            else if (r == 0) cv_mvn_neutral++;
            else {
                cv_mvn_bad++;
#if defined(GV_HAS_BAD)
                if (!srep) gv_mvfg_bad();
#endif
                /* #81: a gvcache entry with fails 0 stays in the shadow through a bad streak (CUSA13323: 15 bad in a row
                   on right vectors); the rules above that set cv_mv_bad = 14 still drop it */
                if (gv_mvfg_seeded() == 1 && cv_mv_bad < 14u) {}
                else if (++cv_mv_bad == 15u) {
                    cv_mv_bad = 0;
                    if (!srep) {
#if CV_WIDE
                        if (cv_mv_wpend) { gv_mvfg_wide_note(cv_mvn_good, cv_mvn_neutral, cv_mvn_bad); cv_mv_wgood = 0; }
#endif
                        lg("CANVAS: %sgame vectors failed the check for 15 frames: own flow until gv finds the target again\n",
                           gv_mvfg_seeded() ? "seeded " : "");
                    }
#if defined(GV_HAS_SCAN)
                    {
                        uint32_t fwhy = cv_mv_why ? cv_mv_why : 1u;
#if CV_WIDE && CV_TRUST && defined(GV_HAS_FIT)
                        uint32_t dmov = cv_mv_dmov < 0xFFFFu ? cv_mv_dmov : 0xFFFFu;
                        fwhy |= 0x8000u | (dmov << 16);
                        cv_mv_dmov = 0u;
#endif
                        gv_mvfg_fail_why(fwhy);
                    }
                    cv_mv_why = 0;
#endif
#if CV_TRUST && defined(GV_HAS_FIT)
                    gv_mvfg_invalid_gen(cv_mv_pgen);
#else
                    gv_mvfg_invalid();
#endif
                }
            }
        }
    }
    cv_mv_pend = 0;
#endif
#ifdef CV_OTABLE
    if (cv_own_pend_active) {
        cv_own_enc_stale = (cv_own_pend_tier == 2u) ? 1u : 0u;
        cv_own_zev_stale = (cv_own_pend_tier > 0u) ? 1u : 0u;
        if (reason == 0.f && cv_own_pend_tier > 0u) cv_own_pyr_seq = cv_pending_seq;
        cv_own_pend_active = 0u;
    }
#endif
    if (reason == 0.f && !cv_gov_pend_cold
#if CV_C236
        && !cv_pend_c236x   /* a shadow check on the 2.36 tier's ladder: not the tier's cost */
#endif
        ) {
        uint32_t est_us = cv_pend_order == cv_mv_order ? 2000u : 5500u;
#if CV_C236
        if (cv_pend_c236) est_us = 3000u;   /* a 2.36 frame: route 0 (no game vectors), measured like every tier */
#endif
#ifdef CV_OTABLE
        if (cv_pend_order == cv_lite_order) est_us = 2800u;
        else if (cv_pend_order == cv_cheap_order) est_us = 1500u;
#if CV_MV_FG && CV_TRUST
        else if (cv_pend_order == cv_sh_lite_order) est_us = 2800u;
        else if (cv_pend_order == cv_sh_cheap_order) est_us = 1500u;
#endif
#endif
        uint32_t gpu_us = cv_rate ? (uint32_t)((gov_ticks * 1000ull) / cv_rate) : est_us;
        uint32_t slk_us = cv_rate ? (uint32_t)((fence * 1000ull) / cv_rate) : 0u;
        uint32_t route = cv_pend_order ? 1u : 0u;   /* NULL: the base own-flow order */
#ifdef CV_OTABLE
        if (cv_pend_order == cv_lite_order || cv_pend_order == cv_cheap_order) route = 0u;
#endif
#if CV_MV_FG && CV_TRUST
        if (cv_pend_order == cv_sh_order) route = 0u;
#ifdef CV_OTABLE
        if (cv_pend_order == cv_sh_lite_order || cv_pend_order == cv_sh_cheap_order) route = 0u;
#endif
#endif
        uint32_t gt0 = cv_gov_tier;
        cv_gov_route(route);
        cv_gov_sample(sceKernelGetProcessTime(), cv_pending_dt, gpu_us, slk_us);
        cv_gov_c236_track(gt0);
    }
    if (reason == 1.f) cv_copies_static++;   /* GOVBUSY4: the static-scene copy is not "nothing generated" */
    if (reason != 0.f) {
        __atomic_add_fetch(&cv_np_gpu_copies, 1u, __ATOMIC_RELAXED);
        cv_copies++;
        cv_last_dt = 0;
        if (cv_copies == 1 || (cv_pending_seq % CV_WINDOW) == 0)
            lg("CANVAS: real B copied to mid, reset=%u seq=%u\n", (unsigned)reason, cv_pending_seq);
    } else if (!cv_reported_mid) {
        lg("CANVAS: computed midpoint completed seq=%u scanout_idx=%u\n", cv_pending_seq, cv_pending_mid);
        cv_reported_mid = 1;
    }
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    shot_on_gpu_done(cv_pending_seq, (reason > 0.f && reason < 1000.f) ? (uint32_t)reason : 0u);
#endif
    __atomic_store_n(&cv_pending_seq, 0, __ATOMIC_RELEASE);
    if (++cv_samples < CV_WINDOW || cv_last_cpu <= cv_first_cpu || cv_last_gpu <= cv_first_gpu) return;
    double freq = (double)(cv_last_gpu - cv_first_gpu) * 1000.0 / (double)(cv_last_cpu - cv_first_cpu);
    if (freq >= 1000.0 && freq <= 10000000.0) cv_rate = (uint32_t)(freq + .5);
    if (!cv_rate) return;
    double scale = (double)cv_rate * cv_samples;
    double total = 0;
    for (uint32_t i = 0; i < CV_COUNT; ++i) total += (double)cv_pass_ticks[i] / scale;
#if CV_C236
    total += (double)cv_c236_win / scale;   /* the 2.36 frames of the window (their retain_b is in its column) */
    cv_c236_win = 0;
#endif
    __atomic_store_n(&cv_lp_canvas_us, (uint32_t)(total * 1000.0), __ATOMIC_RELAXED);
    if (__atomic_load_n(&cv_gov_depth_on, __ATOMIC_RELAXED) && total > 0.0)
        cv_gov_depth_last_us = (uint32_t)(total * 1000.0);   /* GOVDEPTH2: the last known cost of this pool */
    double sg_ticks = (double)cv_pass_ticks[CV_WAIT_PASS];
#ifdef CV_OTABLE
    sg_ticks += (double)cv_pass_ticks[cv_lite_order[CV_LITE_WAIT]];
#endif
    lg("PASSES ms: mode %s canvas %.3f fence %.3f screen_gather %.3f retain_b %.3f frames %u real_copies %u pool %s gpu_busy_skips %u\n",
       canvas_mode_name(), total, (double)cv_fence_ticks / scale, sg_ticks / scale,
       (double)cv_pass_ticks[CV_RETAIN_PASS] / scale, cv_samples, cv_copies,
       g_cv_lite == 0 ? "full" : g_cv_lite == 1 ? "lite history (weights+code in flex)" :
       g_cv_lite == 2 ? "lite ring (weights+code in flex)" : g_cv_lite == 3 ? "pc-lite Y + CoCg history (DirectMemory)" :
       "pc-lite ring (DirectMemory)", cv_busy_skips);
#if CV_MV_FG
    if (cv_mvn_used || cv_mvn_bad)
        lg("CANVAS: game vectors used %u frames (check good %u, no evidence %u, failed %u), own flow %u (of %u)\n",
           cv_mvn_used, cv_mvn_good, cv_mvn_neutral, cv_mvn_bad, cv_samples - cv_mvn_used, cv_samples);
#if CV_TRUST
    if (cv_mvn_shadow) gv_mvfg_window(cv_mvn_shadow, cv_mvn_good, cv_mvn_neutral, cv_mvn_bad, cv_mv_quiet);
    cv_mvn_shadow = 0;
#endif
    cv_mvn_used = cv_mvn_good = cv_mvn_neutral = cv_mvn_bad = 0;
#if CV_PC
    if (cv_pcn_used || cv_pcn_noa)
        lg("CANVAS: pcnet vq made %u frames, gather %u frames for want of A's vectors / depth (of %u)\n",
           cv_pcn_used, cv_pcn_noa, cv_samples);
    cv_pcn_used = cv_pcn_noa = 0;
#endif
#endif
#if CV_C2
    if (cv_c2_used)
        lg("CANVAS: c2_nonvec made %u frames (%u cold, out=%s, c2_out %.3f ms) of %u\n",
           cv_c2_used, cv_c2_cold_n, __atomic_load_n(&cv_c2_bic, __ATOMIC_ACQUIRE) ? "bicubic" : "bilinear",
           (double)cv_pass_ticks[cv_c2_order[CV_C2_WAIT]] / scale, cv_samples);
    cv_c2_used = cv_c2_cold_n = 0;
#endif
#if CV_CAMMV
    if (cv_cam_frames) {
        lg("CANVAS: cam_mv camera frames %u (used %u, shadow %u), xcam8 %.3f ms, confirmed %u (check good %u, no evidence %u, "
           "bad %u in the window)\n", cv_cam_frames, cv_cam_used, cv_cam_shadow_n,
           cv_cam_tn && cv_rate ? (double)cv_cam_ticks / ((double)cv_rate * cv_cam_tn) : 0.0, cv_cam_conf, cv_cam_wgood,
           cv_cam_wneutral, cv_cam_wbad);
        if (cv_cam_frozen) lg("CANVAS: cam_mv %u frozen-vector checks (image moves, |v| < 0.5)\n", cv_cam_frozen);
        canvas_cam_window(1);
    } else if (cv_cam_conf) {
        canvas_cam_window(0);
    }
    cv_cam_frozen = 0;
    cv_cam_frames = cv_cam_used = cv_cam_shadow_n = 0; cv_cam_ticks = 0; cv_cam_tn = 0;
#endif
#if CV_EGOMO
    if (cv_ego_frames) {
        double ego_ms = (cv_ego_tn && cv_rate) ? (double)cv_ego_ticks / ((double)cv_rate * cv_ego_tn) : 0.0;
        lg("CANVAS: egomo frames %u (used %u, shadow %u), egomo %.3f ms, confirmed %u (check good %u, no evidence %u, "
           "bad %u in the window)\n", cv_ego_frames, cv_ego_used, cv_ego_shadow_n,
           ego_ms, cv_ego_conf, cv_ego_wgood, cv_ego_wneutral, cv_ego_wbad);
        {
            uint32_t cpu_us = 0u, cpu_max = 0u, cpu_n = 0u;
            gv_egomo_cpu_stats(&cpu_us, &cpu_max, &cpu_n);
            double ps = (cv_ego_pn && cv_rate) ? 1.0 / ((double)cv_rate * (double)cv_ego_pn) : 0.0;
            lg("EGOMO pass: pyr %.3f bm %.3f solve1 %.3f solve2 %.3f ref %.3f vec %.3f bar %.3f cpu %.2f (max %.2f, fits %u)\n",
               ps * (double)cv_ego_pticks[0], ps * (double)cv_ego_pticks[1],
               ps * (double)cv_ego_pticks[2], ps * (double)cv_ego_pticks[3],
               ps * (double)cv_ego_pticks[5], ps * (double)cv_ego_pticks[4],
               ps * (double)cv_ego_bticks,
               cpu_n ? (double)cpu_us / (1000.0 * (double)cpu_n) : 0.0,
               (double)cpu_max / 1000.0, cpu_n);
        }
        canvas_ego_window(1);
    } else if (cv_ego_conf) {
        canvas_ego_window(0);
    }
    cv_ego_frames = cv_ego_used = cv_ego_shadow_n = 0; cv_ego_ticks = 0; cv_ego_tn = 0;
    memset(cv_ego_pticks, 0, sizeof(cv_ego_pticks)); cv_ego_bticks = 0; cv_ego_pn = 0;
#endif
#if CV_DEPTH_FG
    if (cv_zn_read || cv_zn_bad)
        lg("CANVAS: game depth %u frames read, %u used by depth_mbs, %u implausible (of %u)\n", cv_zn_read, cv_zn_used,
           cv_zn_bad, cv_samples);
    cv_zn_read = cv_zn_used = cv_zn_bad = 0;
#endif
    if (g_log) {
        for (uint32_t i = 0; i < CV_COUNT; i += 8u) {
            char line[240] = {0};
            size_t at = 0;
            for (uint32_t j = i; j < CV_COUNT && j < i + 8u; ++j) {
                int written = snprintf(line + at, sizeof(line) - at, "%s %.3f ", cv_pass[j].name, (double)cv_pass_ticks[j] / scale);
                if (written < 0 || (size_t)written >= sizeof(line) - at) break;
                at += (size_t)written;
            }
            lg("NET pass: %s\n", line);
        }
    }
    memset(cv_pass_ticks, 0, sizeof(cv_pass_ticks));
    cv_gov_copies_window();
    cv_samples = cv_copies = cv_busy_skips = 0;
    cv_copies_static = cv_win_stall = 0u;
    cv_fence_ticks = 0;
}

static uint32_t canvas_build_locked(uint32_t **out, uint64_t B, uint64_t mid, uint32_t pitch, uint32_t tile,
                                    uint32_t slot, uint32_t seq, uint32_t dt_us, uint32_t route,
                                    int32_t handle, uint32_t mid_index, const uint32_t *tail)
{
    uint32_t dfmt = __atomic_load_n(&g_t_dfmt, __ATOMIC_ACQUIRE), sfmt = __atomic_load_n(&g_cv_scanout_fmt, __ATOMIC_ACQUIRE);
    uint32_t b_index = g_flip_ring_cnt ? g_flip_ring_hist[(g_flip_ring_cnt - 1u) & 7u] : 0xFFFFu;   /* on_flip_2buf_track(B) ran just before */
    if (!seq || !B || !mid || B == mid) return 0;
#if CV_CAMCAP
    if (gv_camraw_on()) gv_camraw_seq(seq);   /* camraw (dev): this game frame's canvas seq */
#endif
    if (g_bw != 1920u || g_bh != 1080u || !cv_dfmt_ok(dfmt, sfmt) || pitch < 1920u || g_is_neo) {
        if (!__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE)) canvas_stop_note(pitch < 1920u ? 2u : 1u, pitch);
        return 0;
    }
    if (__atomic_load_n(&g_mem_hibernating, __ATOMIC_ACQUIRE) || !canvas_setup()) return 0;
    if (cv_stop_why) {
        lg("CANVAS: running again after %u native frames (%s)\n", cv_stop_n, canvas_stop_name(cv_stop_why));
        cv_stop_why = 0;
    }
    canvas_harvest();
#if CV_C2
    if (__atomic_load_n(&cv_c2_loading, __ATOMIC_SEQ_CST)) return 0;
#endif
    if (cv_pending_seq) {   /* the previous canvas frame is still on the GPU: native frame, the next one is cold */
        cv_busy_skips++;
        cv_busy_seq = seq;
        /* one tier cheaper, by the same list of tiers as the late-frame rule (review: pc-lite stepped to LITE here) */
        /* a leaky count (betafix2): +2 per skip, -1 per built frame. 4 skips in a row step down as before; a strict
           alternation (every second game frame native because ours is still on the GPU: every canvas frame cold, the
           2.36 tier re-entered each time) reaches it after 7 skips; one skip per two built frames never does */
        /* GOVBUSY: on the cheapest generating tier the rule goes on to OFF for every title, a 30 fps one too (the
           late-frame rule keeps off for 60 fps / pc-lite only). A skip means our previous frame did not even finish
           before the game's next flip; a strict alternation there makes every built frame cold, so it only copies the
           real frame (console 2026-11-27 CUSA10249: CHEAP, real_copies 89-90 of 90, gpu_busy_skips 45 of 90, 36 flips/s
           of which a third copies, no generated frame for the rest of the session). The late-frame rule never saw it:
           copy frames are not sampled. The probe up from OFF (15 s on time, doubling while it fails) tries again */
        uint32_t busy_next = cv_gov_cheaper(cv_gov_tier);
        if (busy_next == cv_gov_tier && cv_gov_tier < CV_GOV_OFF) busy_next = CV_GOV_OFF;
        /* GOVBUSY5/7: after a busy step the next one needs CV_GOV_BUSY_WINS completed windows of CV_WINDOW built frames
           on the new tier (after the guard) with skips >= a third of built frames, except on a probe up from OFF (its
           own frames failed at once) and the 60 fps / pc-lite step to OFF (as before). Do not grow cv_gov_busy while
           blocked by the window gate, so a light window ending the episode starts clean at 0 */
        int busy_ok = !cv_gov_busy_stepped || cv_gov_probing || cv_gov_busy_wins >= CV_GOV_BUSY_WINS ||
                      (busy_next == CV_GOV_OFF && cv_gov_cheaper(cv_gov_tier) == CV_GOV_OFF);
        int busy_counts = cv_gov_depth_counts(dt_us);   /* GOVDEPTH: 1 without the flag */
        if (!cv_gov_busy_guard && busy_counts) {
            if (cv_gov_busy_stepped && !cv_gov_probing && cv_gov_tier < CV_GOV_OFF) cv_gov_busy_skips++;
            if (busy_ok) cv_gov_busy += 2u;   /* GOVBUSY5/7: not during the guard or before the new tier's windows */
        }
        if (cv_gov_busy >= 8u && busy_next != cv_gov_tier && busy_ok && busy_counts) {
            uint32_t prev = cv_gov_down(busy_next, sceKernelGetProcessTime());
            if (cv_gov_tier != CV_GOV_OFF) { cv_gov_busy_guard = CV_GOV_BUSY_GUARD; cv_gov_busy_stepped = 1u; }
            cv_gov_c236_track(prev);
            if (cv_gov_tier == CV_GOV_OFF) {
                cv_gov_bound = 2u; cv_gov_trial = 0u;
                cv_gov_busy_off_count(sceKernelGetProcessTime());
                __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
            }
            lg("CANVAS: budget governor: 4 gpu_busy_skips: tier %u -> %u%s\n", prev, cv_gov_tier,
               cv_gov_tier == CV_GOV_OFF ? " (the cheapest tier still cannot finish before the next flip: FG off, a "
                                           "probe up after the pause)" : "");
            cv_gov_busy = 0u;   /* the cheaper tier gets its own evidence */
        }
        if (++cv_busy_run == 90u)
            lg("CANVAS: canvas frame seq %u still on the GPU after %u frames: native frames until it finishes\n",
               cv_pending_seq, cv_busy_run);
        return 0;
    }
    cv_busy_run = 0; if (cv_gov_busy) cv_gov_busy--;
    if (dt_us > 66667u) cv_win_stall++;   /* GOVBUSY4: a stalled game frame of this window (loading) */
    if (cv_gov_tier == CV_GOV_OFF) {
        cv_gov_sample(sceKernelGetProcessTime(), dt_us, 0u, 0u);
        cv_gov_c236_track(CV_GOV_OFF);   /* the end of a measurement window */
        if (cv_gov_tier == CV_GOV_OFF) { cv_last_dt = dt_us; return 0; }
    }
    /* GOVBUSY5/7: guard and completed windows counted purely on frames built on the new tier (never straddling the
       shared PASSES window of the old tier) */
    if (cv_gov_busy_guard) cv_gov_busy_guard--;
    else if (cv_gov_busy_stepped && !cv_gov_probing && ++cv_gov_busy_built >= CV_WINDOW) {
        if (cv_gov_busy_skips * 3u >= cv_gov_busy_built) {
            if (cv_gov_busy_wins < CV_GOV_BUSY_WINS) cv_gov_busy_wins++;
        } else {
            cv_gov_busy_wins = 0u; cv_gov_busy_stepped = 0u;
        }
        cv_gov_busy_built = cv_gov_busy_skips = 0u;
    }
    uint8_t *page = cv_ctl + slot * CV_SLOT_BYTES;
    uint32_t *t = (uint32_t *)page;
    uint64_t pool = (uint64_t)(uintptr_t)g_work;
    uint64_t history = cv_addr(CV_HISTORY_OFFSET);
    int ringm = g_cv_lite == 2 || g_cv_lite == 4;
    int ring_a = ringm ? canvas_ring_a(b_index) : -1;
    int cold = __atomic_exchange_n(&cv_need_cold, 0, __ATOMIC_ACQ_REL) || cv_last_seq + 1u != seq ||
               cv_last_route != route || cv_last_handle != (uint32_t)handle || cv_last_dfmt != dfmt ||
               (ringm && ring_a < 0);
    int hitch = dt_us > 66667u || (cv_last_dt &&
                 ((uint64_t)dt_us * 100u < (uint64_t)cv_last_dt * 67u ||
                  (uint64_t)dt_us * 100u > (uint64_t)cv_last_dt * 150u));
    if (ringm && ring_a < 0 && seq % CV_WINDOW == 0) lg("CANVAS: lite ring: the flips do not rotate over 2/3/4 buffers in turn: real B\n");
    if (g_cv_lite == 3) {   /* pc-lite: A = Y plane + CoCg plane of the history, also cold (pc_out copies B then) */
        canvas_unorm_texture(t, history, 1920u, 1080u, 1920u, 1u);
        canvas_unorm_texture(t + 24, history + CV_PCL_HIST_Y, 960u, 540u, 960u, 3u);
    } else {   /* ring (2, 4): no history, A is the game's previous buffer (same pitch / tile as B), T# history = B,
                  never written (retain_b is not dispatched) */
        uint64_t a_addr = cold ? B : ringm ? g_buf[ring_a < 0 ? 0 : ring_a] : history;
        canvas_scene_texture(t, a_addr, 1920u, 1080u, (cold || ringm) ? pitch : 1920u, (cold || ringm) ? tile : 8u, dfmt);
        canvas_scene_texture(t + 24, ringm ? B : history, 1920u, 1080u, ringm ? pitch : 1920u, ringm ? tile : 8u, dfmt);
    }
    canvas_scene_texture(t + 8, B, 1920u, 1080u, pitch, tile, dfmt);
    /* canvas_720: linear 1280x720 surface (safe_try_activate) */
    canvas_scene_texture(t + 16, mid, g_cv_720 ? 1280u : 1920u, g_cv_720 ? 720u : 1080u, g_cv_720 ? 1280u : pitch,
                         g_cv_720 ? 8u : tile, dfmt);
    /* pc-lite: the names the net order never reads (flow, ga4, gb4, zero_weight, the RIFE mask) point at its pool start */
    canvas_float_texture(t + 32, pool + CV_O(FLOW), 256u, 128u, 256u, 14u);
#if CV_LOWBIT
    /* build.py --lowbit: masktex / zero_weight R8, protect4 / a4 / b4 RGBA8 (UNORM), corrected_flow RGBA16F */
    canvas_unorm_texture(t + 40, pool + CV_O(MASK), 256u, 128u, 256u, 1u);
    canvas_unorm_texture(t + 48, pool + CV_O(HUD), 480u, 270u, 512u, CV_STEADY_ANCHOR ? 10u : 1u);
    canvas_unorm_texture(t + 64, pool + CV_O(A4), 480u, 270u, 480u, 10u);
    canvas_unorm_texture(t + 72, pool + CV_O(B4), 480u, 270u, 480u, 10u);
#else
    canvas_float_texture(t + 40, pool + CV_O(MASK), 256u, 128u, 256u, 4u);
    canvas_float_texture(t + 48, pool + CV_O(HUD), 480u, 270u, 512u, CV_STEADY_ANCHOR ? 12u : 2u);
    canvas_float_texture(t + 64, pool + CV_O(A4), 480u, 270u, 480u, 12u);
    canvas_float_texture(t + 72, pool + CV_O(B4), 480u, 270u, 480u, 12u);
#endif
    canvas_float_texture(t + 80, pool + CV_O(GA4), 480u, 270u, 480u, 12u);
    canvas_float_texture(t + 88, pool + CV_O(GB4), 480u, 270u, 480u, 12u);
    canvas_float_texture(t + 96, pool + CV_O(CORRECTED_FLOW), 480u, 270u, 480u, CV_LOWBIT ? 12u : 14u);
    if (CV_EDGE_HISTORY) canvas_float_texture(t + 104, pool + CV_O(GUIDE), 480u, 270u, 480u, 12u);
#if CV_LOWBIT
    canvas_unorm_texture(t + 112, pool + CV_O(ZERO_WEIGHT), 480u, 270u, 480u, 1u);
#else
    canvas_float_texture(t + 112, pool + CV_O(ZERO_WEIGHT), 480u, 270u, 480u, 4u);
#endif
    t[56] = 2u | (2u << 3) | (2u << 6);   // normalized UV: every canvas sample passes [0,1] coordinates
    t[57] = 0; t[58] = (1u << 20) | (1u << 22); t[59] = 0;
    t[60] = (uint32_t)(cold || hitch);
    t[61] = (uint32_t)cold;
    t[62] = t[63] = 0;
    for (uint32_t i = 0; i < sizeof(cv_buffer) / sizeof(cv_buffer[0]); ++i) {
        if (g_cv_lite >= 3)   /* bytes 0: not touched by the net order */
            make_v(t + CV_BUFFER_BASE / 4u + i * 4u, cv_addr(cv_buffer_pcl[i].offset), cv_buffer_pcl[i].bytes);
        else
            make_v(t + CV_BUFFER_BASE / 4u + i * 4u, cv_addr(cv_buffer[i].offset), cv_buffer[i].bytes);
    }
#if CV_DEPTH_FG
    uint64_t zaddr = 0;
    uint32_t zbytes = 0, zgen = 0, zread = 0, zuse = 0, zslot = cv_zpar ? CV_DEPTH_B_OFFSET : CV_DEPTH_A_OFFSET;
    int zrev = 0;
    uint32_t *zf = t + CV_ZFLAGS / 4u;
    zf[0] = zf[1] = zf[2] = zf[3] = 0;
    if (gv_zfg_on() && gv_zfg_target(t + CV_ZTEX / 4u, &zaddr, &zbytes, &zrev, &zgen)) {
        uint32_t c2prev = 0u;
#if CV_C2
        c2prev = cv_c2_prev;
#endif
        zread = 1;
        zuse = !cold && !c2prev && cv_zok_seq && cv_zok_seq + 1u == seq && cv_zok_gen == zgen;
        make_v(t + CV_BUFFER_BASE / 4u + CV_DEPTH_B_INDEX * 4u, cv_addr(zslot), CV_DEPTH_BYTES);
        make_v(t + CV_BUFFER_BASE / 4u + CV_DEPTH_A_INDEX * 4u,
               cv_addr(cv_zpar ? CV_DEPTH_A_OFFSET : CV_DEPTH_B_OFFSET), CV_DEPTH_BYTES);
        zf[0] = 1u; zf[1] = cv_gov_tier ? 0u : zuse; zf[2] = (uint32_t)(zrev != 0);
#if defined(GV_HAS_SCAN)
        if (!gv_zfg_mbs()) zf[1] = 0u;   /* gv_scan: depth_mbs exits (the net order's frame as without depth); the gmv
                                            passes still get zuse (gf[1]) for the check of the vectors */
#endif
        if (zaddr != cv_zaddr_log || !cv_zlogged) {
            lg("CANVAS: game depth %010llx (%u bytes, %s Z) -> depth_near + depth_mbs\n", (unsigned long long)zaddr, zbytes,
               zrev ? "reversed" : "normal");
            cv_zaddr_log = zaddr; cv_zlogged = 1;
        }
        cv_zn_read++; cv_zn_used += zuse;
    }
#endif
#if CV_MV_FG
    int pcmode = 0;
    int wguard = 0;   /* pcw '0' (gw2 guard): gv_wide target -> no pcnet, the gather (decode); no vprev next frame; pc-lite: native */
    uint32_t mvmode = 0, mbytes = 0, mgen = 0;
    uint64_t maddr = 0;
    float mscale = 1.f;
    uint32_t *gf = t + CV_GTABLE / 4u;
    gf[0] = gf[1] = gf[2] = gf[3] = 0;
#ifdef CV_GFLAGS2
    {
        uint32_t *g2 = t + CV_GFLAGS2 / 4u;
        g2[0] = __atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE); g2[1] = g2[2] = g2[3] = 0;
    }
#endif
#if CV_WIDE
    cv_mv_wide = 0;
#endif
    int shadow = 0, vtgt = 0, v_id = 0;
    if (zread && gv_mvfg_target(t + (CV_GTABLE + 32u) / 4u, &maddr, &mbytes, &mgen, &mscale)) {
        vtgt = 1;
        mvmode = 1;
#if CV_TRUST
        if (mgen != cv_mv_fb_gen) { cv_mv_fb_gen = mgen; cv_mv_fb = cv_mv_fb_run = cv_mv_id_good = cv_mv_id_bad = 0u; }
        v_id = gv_mvfg_trusted(mgen);
        if (!v_id || cv_mv_fb) {   /* CHECKING, or IDENTIFIED per-frame fallback after a bad check */
            int sh_ok = g_cv_lite < 3 && (
#if CV_C2
                canvas_c2_active() ? cv_c2_shadow_build() :
#endif
                cv_shadow_build());
            if (sh_ok) shadow = 1;
            else if (!v_id) mvmode = 0;
            else t[60] = 1u;   /* pc-lite fallback: copy real B this frame while gmv_resolve checks V */
        }
#endif
    }
#if CV_TRUST
    cv_gov_vpend = vtgt && !v_id;
#endif
    int cammode = 0;
#if CV_CAMMV
    float camh[16];
    if (!vtgt && g_cv_lite < 3 && gv_cam_mv_on() && canvas_cam_ready() && gv_cam_mv_capture(seq, camh) && zread) {
        cammode = 1;
        vtgt = 1;
        mvmode = 1;
        maddr = (uint64_t)(uintptr_t)cv_cam_buf; mbytes = CV_CAM_BYTES; mgen = CV_CAM_GEN; mscale = 1.f;
        canvas_float_texture(t + (CV_GTABLE + 32u) / 4u, maddr, 480u, 270u, 480u, 5u);   /* 16_16 FLOAT */
        cv_cam_frames++;
#if CV_TRUST
        /* F1: a confirmed camera whose matrix bytes have not changed for CV_CAM_STATIC_N captures gets a shadow frame
           every 15th frame: the net's own flow is then there to tell a still camera from a stale CB */
        int probe = cv_cam_conf && gv_cam_mv_static() >= CV_CAM_STATIC_N && (seq % 15u) == 0u;
        if (!cv_cam_conf || probe) {   /* not confirmed: the shadow (net frame + check), as unconfirmed game vectors */
            int sh_ok =
#if CV_C2
                canvas_c2_active() ? cv_c2_shadow_build() :
#endif
                cv_shadow_build();
            if (!sh_ok) { cammode = 0; mvmode = 0; vtgt = 0; }
            else shadow = 1;
        }
#endif
    }
#endif
    int egomode = 0;
#if CV_EGOMO
    int vtgt_unconf = vtgt && !cammode && !v_id && (shadow || !mvmode);
    if (gv_egomo_on()) {
        /* egomo runs whenever the midpoint frame would otherwise be built on own flow (no game vectors, or game-vector
           candidate still unconfirmed / failed check) and yields only to confirmed game vectors (or active cam_mv). */
        if (!cv_ego_buf) cv_ego_sh_armed = 0u;
        uint32_t ego_why = 0u;
        if (cammode) ego_why = 2u;
        else if (vtgt && !vtgt_unconf) ego_why = 1u;
        else if (g_cv_lite >= 3) ego_why = 3u;
        else if (!zread) ego_why = 4u;
        else if (cold) ego_why = 5u;
        else if (cv_ego_drops >= CV_EGO_MAX_DROPS) ego_why = 6u;
        else if (!canvas_ego_ready()) ego_why = 7u;
        if (ego_why) {
            if (ego_why == 1u || ego_why == 2u) cv_ego_logged = 0u;
            if (ego_why != cv_ego_why_logged) {
                if (ego_why == 1u)
                    lg("CANVAS: egomo off: yielding to confirmed game vectors %010llx (seq=%u)\n",
                       (unsigned long long)maddr, seq);
                else
                    lg("CANVAS: egomo off: %s (seq=%u)\n",
                       ego_why == 2u ? "cam_mv camera vectors active" :
                       ego_why == 3u ? "pc-lite mode" :
                       ego_why == 4u ? "no depth target yet" :
                       ego_why == 5u ? "cold frame" :
                       ego_why == 6u ? "dropped 5 times this session" :
                                       "FlexibleMemory unavailable", seq);
                cv_ego_why_logged = ego_why;
            }
        } else {
            if (!cv_ego_conf && !cv_ego_sh_armed) { cv_ego_sh_seq0 = seq; cv_ego_sh_armed = 1u; }
            uint32_t sh_take = cv_gov_tier >= CV_GOV_CHEAP ? 1u : cv_gov_tier ? 2u : CV_EGO_SH_TAKE;
            int ego_take = cv_ego_conf ? 1 : (((seq - cv_ego_sh_seq0) & 31u) < sh_take);
            if (vtgt_unconf && mvmode) {
                if (!cv_ego_coex_conf) cv_ego_coex_seq0 = seq;
                if (cv_ego_coex_addr != maddr || cv_ego_coex_conf != (1u + cv_ego_conf)) {
                    lg("CANVAS: egomo active while game vectors %010llx are unconfirmed (%s)\n",
                       (unsigned long long)maddr,
                       cv_ego_conf ? "egomo builds midpoint; 32/128 shadow slices check game vectors"
                                   : "4/32 shadow slices shared with game vectors");
                    cv_ego_coex_addr = maddr;
                    cv_ego_coex_conf = 1u + cv_ego_conf;
                }
                if (cv_ego_conf) ego_take = (((seq - cv_ego_conf_seq) & 127u) < 96u);
            } else {
                cv_ego_coex_addr = 0;
                cv_ego_coex_conf = 0;
            }
            if (ego_take) {
                int ego_sh = !cv_ego_conf;
                int sh_ok = 1;
#if CV_TRUST
                if (ego_sh) {   /* not confirmed: the shadow (net frame + check), as unconfirmed game vectors */
                    sh_ok =
#if CV_C2
                        canvas_c2_active() ? cv_c2_shadow_build() :
#endif
                        cv_shadow_build();
                }
#endif
                if (!sh_ok) {
                    if (cv_ego_why_logged != 8u) {
                        lg("CANVAS: egomo off: shadow order unavailable (seq=%u)\n", seq);
                        cv_ego_why_logged = 8u;
                    }
                } else {
                    cv_ego_why_logged = 0u;
                    egomode = 1;
                    vtgt = 1;
                    mvmode = 1;
                    shadow = ego_sh;
                    maddr = (uint64_t)(uintptr_t)cv_ego_buf; mbytes = CV_EGO_VEC_BYTES; mgen = CV_EGO_GEN; mscale = 1.f;
                    canvas_float_texture(t + (CV_GTABLE + 32u) / 4u, maddr, 480u, 270u, 480u, 5u);   /* 16_16 FLOAT */
                    cv_ego_frames++;
                }
            } else {
                cv_ego_why_logged = 0u;   /* interleaved shadow check slice for unconfirmed game vectors */
            }
        }
        uint32_t ego_src = !mvmode ? 0u : egomode ? 3u : cammode ? 2u : 1u;
        if (ego_src != cv_ego_last_src) {
            if (cv_ego_last_src == 3u || ego_src == 3u) {
                canvas_ego_clear_targets();   /* GPU idle after canvas_harvest: zero 480x270 targets + pose on switch */
#if CV_PC
                if (cv_ego_last_src && ego_src) { cv_pc_vseq = 0u; cv_pc_vgen = 0u; }
#endif
                if (cv_ego_last_src != 3u && !cv_mv_prev && ego_src == 3u && !shadow)
                    t[60] = t[61] = 1u;   /* shadow / own flow -> active egomo: cold copy-B frame avoids gmv_gather step */
            }
            cv_ego_last_src = ego_src;
        }
    }
#endif
    __atomic_store_n(&cv_mvg_zread, zread, __ATOMIC_RELAXED);
    __atomic_store_n(&cv_mvg_shadow, (uint32_t)shadow, __ATOMIC_RELAXED);
    __atomic_store_n(&cv_mvg_mvmode, mvmode, __ATOMIC_RELAXED);
    __atomic_store_n(&cv_mvg_vtgt, (uint32_t)vtgt, __ATOMIC_RELAXED);
    __atomic_add_fetch(&cv_mvg_seq, 1u, __ATOMIC_RELEASE);
#if CV_WIDE
    if (mvmode) {
        float wd[4];
        if (cammode || egomode) { wd[0] = wd[1] = 1.f; wd[2] = wd[3] = 0.f; cv_mv_wide = 1u; }   /* cam_mv / egomo: v = 1 * raw + 0 */
        else cv_mv_wide = (uint32_t)(gv_mvfg_wide(wd) == 1);
        if (cv_mv_wide && !cv_passw_staged) {
            if (!cv_passw_warned) {
                cv_passw_warned = 1u;
                lg("CANVAS: gmv_splat_w code slot was not staged at startup: refusing wide dispatch (own flow)\n");
            }
            cv_mv_wide = 0u; mvmode = 0u; vtgt = 0; shadow = 0;
#if CV_CAMMV
            cammode = 0;
#endif
#if CV_EGOMO
            egomode = 0;
#endif
            __atomic_store_n(&cv_mvg_shadow, 0u, __ATOMIC_RELAXED);
            __atomic_store_n(&cv_mvg_mvmode, 0u, __ATOMIC_RELAXED);
            __atomic_store_n(&cv_mvg_vtgt, 0u, __ATOMIC_RELAXED);
        }
        if (cv_mv_wide) memcpy(t + CV_GWIDE / 4u, wd, sizeof(wd));
    }
#endif
    if (mvmode) {
        gf[0] = 1u; gf[1] = zuse; memcpy(&gf[2], &mscale, 4);
        gf[3] = g_hud_packed;   /* gmv_gather: v2.36 hud file rectangle / circle (8 px units), 0 = none */
#ifdef CV_GFLAGS2
        {
            uint32_t *g2 = t + CV_GFLAGS2 / 4u;
            g2[0] = __atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE); g2[1] = g2[2] = g2[3] = 0;
#ifdef CV_F1Q
#if CV_PC
            g2[1] = __atomic_load_n(&cv_f1q, __ATOMIC_ACQUIRE);   /* zidx already written by depth_near: keep F1q on at tier 2 */
#else
            g2[1] = cv_gov_tier >= CV_GOV_CHEAP ? 0u : __atomic_load_n(&cv_f1q, __ATOMIC_ACQUIRE);   /* F1q on / off */
#endif
#endif
        }
#endif
        make_v(t + (CV_GTABLE + 64u) / 4u, pool + CV_O(GMV_KEY), CV_GMV_KEY_BYTES);
        make_v(t + (CV_GTABLE + 80u) / 4u, pool + CV_O(GMV_VEC), CV_GMV_VEC_BYTES);
        make_v(t + (CV_GTABLE + 96u) / 4u, pool + CV_O(GMV_MASK), CV_GMV_MASK_BYTES);
        make_v(t + (CV_GTABLE + 112u) / 4u, pool + CV_O(GMV_STATS), CV_GMV_STATS_BYTES);
#if CV_PC
        {
            uint32_t fl = __atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE);
            int vok = !cold && cv_pc_vseq && cv_pc_vseq + 1u == seq && cv_pc_vgen == mgen;
#ifdef CV_PCW
            wguard = cv_mv_wide && !__atomic_load_n(&cv_pcw, __ATOMIC_ACQUIRE);
            if (!shadow && (uint32_t)wguard != cv_pcw_glogged) {   /* not for the shadow's hypothesis */
                float *wd4 = (float *)(t + CV_GWIDE / 4u);
                if (wguard)
                    lg("CANVAS: gv_wide target: pcnet off, gmv gather (decode x %.4f * raw %+.4f, y %.4f * raw %+.4f)\n",
                       (double)wd4[0], (double)wd4[2], (double)wd4[1], (double)wd4[3]);
                else
                    lg("CANVAS: pcnet allowed again (%s)\n", cv_mv_wide ? "gv_wide target, pcw not '0': pcnet with the decode"
                                                                    : "standard target");
                cv_pcw_glogged = (uint32_t)wguard;
            }
#endif
            int gov_gather = cv_gov_tier > CV_GOV_FULL && g_cv_lite < 3;
            pcmode = !shadow && !wguard && !gov_gather && (fl & 16u) && vok && zuse;
            uint32_t *pf = t + CV_PTABLE / 4u;
            pf[0] = pcmode; pf[1] = (fl >> 5) & 3u; pf[2] = pf[3] = 0;
#if CV_WIDE
            if (cv_mv_wide) {   /* F4: pcnet._vel decodes this frame: target size / display per axis (as gmv_splat_w) */
                const uint32_t t2 = t[(CV_GTABLE + 32u) / 4u + 2u];
                float sx = (float)((t2 & 16383u) + 1u) * (1.f / 1920.f), sy = (float)(((t2 >> 14) & 16383u) + 1u) * (1.f / 1080.f);
                memcpy(&pf[2], &sx, 4); memcpy(&pf[3], &sy, 4);
            }
#endif
            /* the 12 logits: three RGBA FP16 textures on the quarter grid (pc_l5 -> pc_out) */
            canvas_float_texture(t + (CV_PTABLE + 32u) / 4u, pool + CV_O(PC_LG0), 480u, 270u, 480u, 12u);
            canvas_float_texture(t + (CV_PTABLE + 64u) / 4u, pool + CV_O(PC_LG1), 480u, 270u, 480u, 12u);
            canvas_float_texture(t + (CV_PTABLE + 96u) / 4u, pool + CV_O(PC_LG2), 480u, 270u, 480u, 12u);
            for (uint32_t j = 0; j < CV_PC_NBUF; ++j) {
                const uint32_t *pb = g_cv_lite >= 3 ? cv_pc_buf_pcl[j] : cv_pc_buf[j];
                make_v(t + (CV_PTABLE + 128u) / 4u + j * 4u, pool + pb[0], pb[1]);
            }
            make_v(t + CV_PC_WB / 4u, cv_pc_wb_addr(CV_PC_WB_VQ_OFFSET), CV_PC_WB_BYTES);
            if (pcmode) cv_pcn_used++;
            else if ((fl & 16u) && !shadow && !wguard && !gov_gather) cv_pcn_noa++;
            if ((uint32_t)pcmode != cv_pc_logged && (pcmode || (fl & 16u) || cv_pc_logged == 1u)) {
                lg("CANVAS: pcnet vq %s (net flag %u, A vectors %s, depth A %s) seq=%u\n", pcmode ? "on" : "off",
                   (fl >> 4) & 1u, vok ? "valid" : "not valid", zuse ? "valid" : "not valid", seq);
                cv_pc_logged = (uint32_t)pcmode;
            }
            cv_pc_vseq = shadow || wguard ? 0u : seq; cv_pc_vgen = mgen;   /* pc_vcopy runs in both mv orders (not the shadow) */
        }
#endif
        /* the gather's mask (weight of A) comes from gmv_resolve on the quarter grid. Not in the shadow: slot 40 is the
           net's 'mask' T# (lk_mix / screen_gather read it there; review of 10a2977: GMV_MASK overlaps net buffers);
           gmv_resolve writes the gmv mask through its own V# at CV_GTABLE + 96, gmv_gather does not run */
        if (!shadow) canvas_float_texture(t + 40, pool + CV_O(GMV_MASK), 480u, 270u, 480u, 4u);
#if CV_CAMMV
        if (cammode) {
            if (cv_cam_logged != 1u + (uint32_t)shadow)
                lg(shadow ? "CANVAS: cam_mv camera vectors NOT confirmed yet: checked in the shadow, the middle frame from "
                            "the own flow\n"
                          : "CANVAS: cam_mv camera vectors -> the game-vector passes (gmv / pcnet) instead of the own flow\n");
            cv_cam_logged = 1u + (uint32_t)shadow;
            cv_mv_addr_log = maddr; cv_mv_logged = 1u + (uint32_t)shadow;
        } else
#endif
#if CV_EGOMO
        if (egomode) {
            if (cv_ego_logged != 1u + (uint32_t)shadow)
                lg(shadow ? "CANVAS: egomo vectors NOT confirmed yet: checked in the shadow, the middle frame from "
                            "the own flow\n"
                          : "CANVAS: egomo vectors -> the game-vector passes (gmv / pcnet) instead of the own flow\n");
            cv_ego_logged = 1u + (uint32_t)shadow;
            if (!vtgt_unconf) { cv_mv_addr_log = maddr; cv_mv_logged = 1u + (uint32_t)shadow; }
            else if (cv_mv_logged == 1u) cv_mv_logged = 0u;
        } else
#endif
        if (maddr != cv_mv_addr_log || cv_mv_logged != 1u + (uint32_t)(shadow && !v_id)) {
            lg((shadow && !v_id) ? "CANVAS: game vectors %010llx (%u bytes, scale %.3f) NOT confirmed yet: checked in the shadow, the "
                                   "middle frame from the own flow\n"
                                 : "CANVAS: game vectors %010llx (%u bytes, scale %.3f) -> gmv passes instead of the net\n",
               (unsigned long long)maddr, mbytes, (double)mscale);
            cv_mv_addr_log = maddr; cv_mv_logged = 1u + (uint32_t)(shadow && !v_id);
        }
#if CV_TRUST
        if (shadow) {
            if (!cammode && !egomode && !v_id) cv_mvn_shadow++;
#if CV_CAMMV
            else if (cammode) cv_cam_shadow_n++;
#endif
#if CV_EGOMO
            else if (egomode) cv_ego_shadow_n++;
#endif
            if (cv_mv_prev) t[60] = t[61] = 1u;   /* the previous frame skipped the net: one real B, as below */
        } else
#endif
        if (!cammode && !egomode) cv_mvn_used++;
#if CV_CAMMV
        else if (cammode) cv_cam_used++;
#endif
#if CV_EGOMO
        else if (egomode) cv_ego_used++;
#endif
    } else if (cv_mv_prev) {
#if CV_PC
        cv_pc_vseq = 0;
#endif
        t[60] = t[61] = 1u;   /* back to the net: one real B (zero_q evidence reset), encode_0 sees A again */
        lg("CANVAS: game vectors not available this frame (depth %u): own flow\n", zread);
    }
#endif
#if CV_PC
    if (g_cv_lite >= 3) {   /* pc-lite: the net order only */
        if (!mvmode || !(__atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE) & 16u) || wguard) {   /* no vectors, the net off, gv_wide */
            cv_mv_prev = 0;
            if (seq % CV_WINDOW == 0) lg("CANVAS: pc-lite: no game vectors this frame (depth %u): no generated frame\n", zread);
            return 0;
        }
        if (!pcmode) t[60] = t[61] = 1u;   /* cold: pc_out copies B; pc_vcopy, depth_near, retain_b set up the next frame */
    }
#endif
#if CV_C2
    int c2mode = 0, c2shadow = 0;
    {
        uint32_t mv_confirmed = 0u;
#if CV_MV_FG
        mv_confirmed = mvmode && !shadow;
        c2shadow = mvmode && shadow;
#endif
        c2mode = !mv_confirmed && g_cv_lite < 3 && canvas_c2_active();
    }
    if (c2mode) {
#if CV_DEPTH_FG
        if (c2shadow) {
            /* C2 shadow: qfp_by occupies [CV_DEPTH_A_OFFSET..CV_POOL_BYTES), so depth_near writes game depth B into
               unused zero_evidence4 (259 200 B == CV_DEPTH_BYTES) for gmv_splat(_w) and canvas_harvest; zuse is 0
               (no depth A), edge_guide4 V# size is 0 so gmv_resolve does not touch c2:key_b/key_a. */
            uint32_t zsh_off = cv_buffer[CV_C2_SH_ZBUF_INDEX].offset;
            cv_zn_used -= zuse;
            zuse = 0u; zslot = zsh_off;
            zf[1] = 0u;
            make_v(t + CV_BUFFER_BASE / 4u + CV_DEPTH_B_INDEX * 4u, cv_addr(zsh_off), CV_DEPTH_BYTES);
            make_v(t + CV_BUFFER_BASE / 4u + CV_DEPTH_A_INDEX * 4u, cv_addr(zsh_off), CV_DEPTH_BYTES);
            make_v(t + CV_BUFFER_BASE / 4u + CV_C2_SH_GUIDE_INDEX * 4u, pool, 0u);
        } else if (zread) {   /* C2 uses flat Z0=0.5 and stores persistent qfp_by in [CV_DEPTH_A_OFFSET..CV_POOL_BYTES) */
            cv_zn_read--; cv_zn_used -= zuse;
            zread = 0u; zuse = 0u;
            zf[0] = zf[1] = 0u;
        }
#endif
        uint32_t fl = 0u;
#if CV_MV_FG
        if (c2shadow) {
            gf[1] = 0u;
#ifdef CV_GFLAGS2
            fl = __atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE);
#endif
        } else {
            gf[0] = gf[1] = gf[2] = 0u; gf[3] = g_hud_packed;
#ifdef CV_GFLAGS2
            fl = __atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE);
            { uint32_t *g2 = t + CV_GFLAGS2 / 4u; g2[0] = fl; g2[1] = g2[2] = g2[3] = 0u; }
#endif
        }
#endif
        int c2_cold = t[60] || !cv_c2_warm;
        uint32_t *pf = t + CV_PTABLE / 4u;
        pf[0] = (uint32_t)c2_cold;
        pf[1] = ((fl >> 5) & 3u) | ((__atomic_load_n(&cv_c2_bic, __ATOMIC_ACQUIRE) && !cv_gov_tier) ? 4u : 0u);
        pf[2] = pf[3] = 0u;
        canvas_float_texture(t + (CV_PTABLE + 32u) / 4u, pool + cv_pc_buf_c2[10][0], 480u, 270u, 480u, 12u);
        canvas_float_texture(t + (CV_PTABLE + 64u) / 4u, pool + cv_pc_buf_c2[11][0], 480u, 270u, 480u, 12u);
        canvas_float_texture(t + (CV_PTABLE + 96u) / 4u, pool + cv_pc_buf_c2[12][0], 480u, 270u, 480u, 12u);
        for (uint32_t j = 0; j < CV_PC_NBUF; ++j)
            make_v(t + (CV_PTABLE + 128u) / 4u + j * 4u, pool + cv_pc_buf_c2[j][0], cv_pc_buf_c2[j][1]);
        make_v(t + CV_PC_WB / 4u, cv_pc_wb_addr(CV_PC_WB_C2_OFFSET), CV_PC_WB_BYTES);
        for (uint32_t j = 0; j < CV_C2_NVBUF; ++j)
            make_v(t + CV_CTABLE / 4u + j * 4u, cv_addr(cv_c2_vbuf[j][0]), cv_c2_vbuf[j][1]);
        cv_c2_used++;
        if (c2_cold) cv_c2_cold_n++;
        if (cv_c2_logged != 1u) {
            lg("CANVAS: c2_nonvec order active (out=%s) seq=%u\n", (pf[1] & 4u) ? "bicubic" : "bilinear", seq);
            cv_c2_logged = 1u;
        }
    } else if (cv_c2_prev) {
        t[60] = t[61] = 1u;
        if (cv_c2_logged == 1u) {
            lg("CANVAS: c2_nonvec paused seq=%u\n", seq);
            cv_c2_logged = 0u;
        }
    }
#endif
#if CV_MV_FG
    if (cv_mv_prev && (!mvmode || shadow) && g_cv_lite < 3
#if CV_C2
        && !c2mode
#endif
        )
        cv_gov_route(0u);
#endif
#if CV_C236
    /* the 2.36 tier: a frame without game vectors (no target, no cam_mv / egomo frame, no shadow check), no c2, and the
       budget governor on its top tier (tier 0; tier 1 = own-flow LITE) */
    int c236 = 0, c236_cold = 0, c236_rep = 0, c236_fresh = 0, c236_exc = 0, c236_ladder = 0, c236_shx = 0;
    uint32_t c236_zd = 0u;
    uint32_t c236_par = 0u;
    {
        uint32_t vec = 0u, c2 = 0u;
#if CV_MV_FG
        vec = mvmode ? (shadow ? 2u : 1u) : 0u;
#endif
#if CV_C2
        c2 = (uint32_t)c2mode;
#endif
        int ok = cv_c236_frame_ok();
        c236_ladder = ok && cv_gov_tier == CV_GOV_FULL;
        c236 = !vec && !c2 && c236_ladder;
        c236_shx = vec == 2u && !c2 && c236_ladder;   /* a shadow check on the tier's ladder */
        int cont = (cv_c236_prev || cv_c236_keep) && cv_c236_pseq + 1u == seq;   /* seq - 1 wrote the 2.36 pyramid */
        c236_exc = c236_shx && cont && !t[61] && cv_c236_keep < CV_C236_KEEP_MAX;
        if (c236) {
            c236_cold = t[61] != 0u;   /* no valid history: P = B */
            c236_fresh = c236_cold || !cont;   /* a real entry: the field history of an older episode is cleared */
            c236_rep = c236_fresh || dt_us > 66667u;   /* the classic repeat guard; a warm return after an excursion is not one */
        }
        if (c236 && c236_fresh) {   /* every real switch, with its frame number (excursions are counted, not logged).
                                       GOVBUSY: a cold re-entry right after a busy skip (a strict alternation re-enters
                                       every second frame) is logged once per C236 window; the rest are counted in the
                                       window line (switches on) */
            static uint64_t s_on_log_t;
            uint64_t on_now = sceKernelGetProcessTime();
            cv_c236_on_n++;
            if (cv_busy_seq + 1u != seq || !s_on_log_t || on_now - s_on_log_t >= CV_C236_LOG_US) {
                if (cv_busy_seq + 1u == seq) s_on_log_t = on_now;
                lg("C236: seq %u: tier on: no game vectors, the 2.36 passes build the middle frame (budget governor tier "
                   "%u, measured; first frame repeats P, the field history cleared)\n", seq, cv_gov_tier);
            }
        } else if (!c236 && !c236_exc && (cv_c236_prev || cv_c236_keep) && ok) {
            cv_c236_off_n++;
            lg("C236: seq %u: tier off: %s\n", seq,
               vec == 1u ? "game vectors (one real B: the net starts cold)" :
               vec == 2u ? "unconfirmed game vectors / egomo for longer than an excursion (warm, A = the history)" :
               c2 ? "c2_nonvec (one real B)" :
               cv_gov_tier == CV_GOV_LITE ? "the budget governor's cheaper tier: own-flow LITE (warm, A = the history)" :
                                            "the budget governor's cheaper tier: own-flow CHEAP (warm, A = the history)");
        }
        if (c236_exc) cv_c236_exc_n++;
        if (!c236 && cv_c236_prev) {
#ifdef CV_OTABLE
            if (!vec || vec == 2u) {   /* to the own flow: warm (review canvas_live.h:2891: no copy-B before every egomo
                                          check slice); the encode of A and zero_evidence4 are refreshed in place */
                cv_own_enc_stale = cv_own_zev_stale = 1u;
                cv_own_pyr_seq = 0u;
            } else
#endif
            t[60] = t[61] = 1u;   /* to game vectors / c2: one real B, as leaving the vectors */
        }
        if (c236) {
#if CV_DEPTH_FG
            /* depth_near runs after retain_b (review canvas_live.h:2896: the plausibility check goes on); depth_mbs not */
            if (zread && cv_c236_depth_pass() >= CV_COUNT) { cv_zn_read--; zread = 0u; zf[0] = 0u; }
            c236_zd = zread ? 1u + (zuse ? 1u : 0u) : 0u;   /* ZCAM: B's depth this frame (1), A's too (2: the frame before read it) */
            cv_zn_used -= zuse; zuse = 0u; zf[1] = 0u;
#endif
        }
    }
#endif
#ifdef CV_OTABLE
    int own_active = g_cv_lite < 3
#if CV_MV_FG
                     && (!mvmode || shadow)
#endif
#if CV_C2
                     && !c2mode
#endif
#if CV_C236
                     && !c236
#endif
                     ;
    uint32_t own_tier = 0u;
    if (own_active) {
        own_tier = cv_gov_tier >= CV_GOV_CHEAP ? 2u : (cv_gov_tier == CV_GOV_LITE ? 1u : 0u);
#if CV_C236
        if (c236_shx) own_tier = 2u;   /* a shadow check on the 2.36 ladder: the cheapest own flow (its output is one frame) */
#endif
        if (!t[61]) {   /* warm frame: refresh stale history state in place without copy-B blinking */
            if (own_tier < 2u && cv_own_enc_stale) t[62] |= 1u;     /* CHEAP -> LITE/FULL: re-encode A in encode_0 */
            if (own_tier == 0u && cv_own_zev_stale) t[62] |= 2u;    /* LITE/CHEAP -> FULL: ignore stale zero_evidence4 */
        }
        if (own_tier > 0u) {
            uint32_t prev_valid = (!t[60] && cv_own_pyr_seq && cv_own_pyr_seq + 1u == seq) ? 1u : 0u;
            uint32_t *of = t + CV_OTABLE / 4u;
            of[0] = own_tier; of[1] = prev_valid; of[2] = of[3] = 0u;
            for (uint32_t j = 0; j < CV_TR_NVBUF; ++j)
                make_v(t + (CV_OTABLE + 16u) / 4u + j * 4u, cv_addr(cv_tr_vbuf[j][0]), cv_tr_vbuf[j][1]);
        } else {
            memset(t + CV_OTABLE / 4u, 0, 128u);
        }
        if (1u + own_tier != cv_own_logged) {
            static const char *tnames[3] = { "FULL (RIFE 5-block + 2xLK + JBU)", "LITE (RIFE b0..1 + pyr_lk + 1xLK + gather_fast)",
                                             "CHEAP (pure pyr_lk + gather_fast)" };
            lg("CANVAS: own-flow synthesis tier %u: %s (shadow=%d, seq=%u)\n", own_tier, tnames[own_tier],
#if CV_MV_FG
               shadow,
#else
               0,
#endif
               seq);
            cv_own_logged = 1u + own_tier;
        }
    } else {
        cv_own_enc_stale = cv_own_zev_stale = cv_own_pyr_seq = 0u;
        memset(t + CV_OTABLE / 4u, 0, 128u);
    }
#endif

    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint64_t label = (uint64_t)(uintptr_t)(slotb + 0x900u);
    uint64_t ts = (uint64_t)(uintptr_t)(page + CV_STAMPS);
    uint32_t *start = (uint32_t *)(page + CV_DCB);
    uint32_t *p = start;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x2Eu;
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x407u;
    p = canvas_stamp(p, label + 8u, 0, seq);
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13u; *p++ = (uint32_t)(label + 8u);
    *p++ = (uint32_t)((label + 8u) >> 32); *p++ = seq; *p++ = 0xffffffffu; *p++ = 0x0au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x82003fc0u; *p++ = pitch * 1088u * 4u >> 8; *p++ = 0;
    *p++ = (uint32_t)(B >> 8); *p++ = (uint32_t)(B >> 40); *p++ = 0x0au;
#if CV_DEPTH_FG
    if (zread) {   /* the game's depth: flush the DB metadata (HTILE) and DB caches over the target (gv emit_capture) */
        *p++ = PKT3(0x46, 1, 0); *p++ = 0x2Cu;
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x86007FC0u; *p++ = (zbytes + 255u) >> 8; *p++ = 0;
        *p++ = (uint32_t)(zaddr >> 8); *p++ = (uint32_t)(zaddr >> 40); *p++ = 0x0au;
    }
#endif
#if CV_MV_FG
    if (mvmode && !cammode && !egomode) {  /* the game's velocity target: CB actions over it (CB_META was flushed at the top) */
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x86007FC0u; *p++ = (mbytes + 255u) >> 8; *p++ = 0;
        *p++ = (uint32_t)(maddr >> 8); *p++ = (uint32_t)(maddr >> 40); *p++ = 0x0au;
    }
#endif
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80c40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    int shot_entered = 0, shot_active = 0;
    ShotFrameInfo shot_fi;
    uint32_t *shot_dcb_end = (uint32_t *)(page + CV_SLOT_BYTES) - 88u;
    {
        memset(&shot_fi, 0, sizeof(shot_fi));
        uint32_t scan_bytes = (tile == 8u) ? (pitch * 1080u * 4u) : (pitch * 1088u * 4u);
        shot_fi.seq = seq;
        shot_fi.format = sfmt ? sfmt : g_attr.format;
        shot_fi.dfmt = dfmt;
        shot_fi.width = g_bw; shot_fi.height = g_bh; shot_fi.pitch = pitch;
        shot_fi.tiling_mode = g_attr.tilingMode; shot_fi.tile_idx = tile;
        shot_fi.neo = g_is_neo > 0 ? 1u : 0u;
        if (g_cv_lite == 3) {
            shot_fi.a_addr = history;
            shot_fi.a_w = 1920u; shot_fi.a_h = 1080u; shot_fi.a_pitch = 1920u;
            shot_fi.a_tiling = 1u; shot_fi.a_tile_idx = 8u; shot_fi.a_layout = 1u;
            shot_fi.a_bytes = CV_PCL_HIST_BYTES;
        } else if (cold || ringm) {
            shot_fi.a_addr = cold ? B : g_buf[ring_a < 0 ? 0 : ring_a];
            shot_fi.a_w = 1920u; shot_fi.a_h = 1080u; shot_fi.a_pitch = pitch;
            shot_fi.a_tiling = g_attr.tilingMode; shot_fi.a_tile_idx = tile; shot_fi.a_layout = 0u;
            shot_fi.a_bytes = scan_bytes;
        } else {
            shot_fi.a_addr = history;
            shot_fi.a_w = 1920u; shot_fi.a_h = 1080u; shot_fi.a_pitch = 1920u;
            shot_fi.a_tiling = 1u; shot_fi.a_tile_idx = 8u; shot_fi.a_layout = 0u;
            shot_fi.a_bytes = 1920u * 1080u * 4u;
        }
        shot_fi.g_addr = mid;
        if (g_cv_720) {
            shot_fi.g_w = 1280u; shot_fi.g_h = 720u; shot_fi.g_pitch = 1280u;
            shot_fi.g_tiling = 1u; shot_fi.g_tile_idx = 8u; shot_fi.g_bytes = 1280u * 720u * 4u;
        } else if (mid >= g_scan_lin_lo && mid < g_scan_lin_hi) {   /* main.c scan_lin: our linear Neo scanout */
            shot_fi.g_w = 1920u; shot_fi.g_h = 1080u; shot_fi.g_pitch = pitch;
            shot_fi.g_tiling = 1u; shot_fi.g_tile_idx = 8u; shot_fi.g_bytes = pitch * 1080u * 4u;
        } else {
            shot_fi.g_w = 1920u; shot_fi.g_h = 1080u; shot_fi.g_pitch = pitch;
            shot_fi.g_tiling = g_attr.tilingMode; shot_fi.g_tile_idx = tile; shot_fi.g_bytes = scan_bytes;
        }
        shot_fi.b_addr = B;
        shot_fi.b_w = 1920u; shot_fi.b_h = 1080u; shot_fi.b_pitch = pitch;
        shot_fi.b_tiling = g_attr.tilingMode; shot_fi.b_tile_idx = tile; shot_fi.b_bytes = scan_bytes;
        shot_fi.gov_tier = cv_gov_tier;
        shot_fi.lite_level = g_cv_lite;
        shot_fi.cv_720 = g_cv_720;
#if CV_MV_FG
        shot_fi.pcmode = (uint32_t)pcmode;
        shot_fi.mvmode = mvmode;
        shot_fi.shadow = (uint32_t)shadow;
#endif
#if CV_C2
        shot_fi.c2mode = (uint32_t)c2mode;
#endif
#if CV_CAMMV
        shot_fi.cammode = (uint32_t)cammode;
#endif
#if CV_EGOMO
        shot_fi.egomode = (uint32_t)egomode;
#endif
        shot_fi.cold = t[61];
        shot_fi.hitch_or_cold = t[60];
#if CV_MV_FG && defined(CV_GFLAGS2)
        shot_fi.gmv_flags = __atomic_load_n(&cv_gmv_flags, __ATOMIC_ACQUIRE);
#endif
        shot_fi.flip_period_us = dt_us;
        shot_fi.route = route;
        shot_fi.out_pass = "unknown";
        p = shot_emit_pre(p, shot_dcb_end, &shot_fi, &shot_entered);
        shot_active = shot_entered;
    }
#endif
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
#if CV_CAMMV && CV_MV_FG
    if (cammode) {   /* xcam8: the camera vectors of this frame (its own table; the canvas table is set right after) */
        uint32_t *ct = (uint32_t *)(page + CV_CAM_TAB);
        memcpy(ct, t + CV_ZTEX / 4u, 32u);                 /* T# of the game's depth (gv_zfg_target) */
        make_v(ct + 8, maddr, CV_CAM_BYTES);
        ct[12] = (uint32_t)(zrev != 0); ct[13] = ct[14] = ct[15] = 0;
        memcpy(ct + 16, camh, sizeof(camh));
        uint64_t ctab = (uint64_t)(uintptr_t)ct, cpg = (uint64_t)(uintptr_t)(g_gpu + g_xcam_off);
        uint64_t cts = (uint64_t)(uintptr_t)(page + CV_CAM_STAMP);
        p = canvas_stamp(p, cts, 1, 0);
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)ctab; *p++ = (uint32_t)(ctab >> 32);
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(cpg >> 8); *p++ = (uint32_t)(cpg >> 40);
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = XCAM8_RSRC1; *p++ = XCAM8_RSRC2;
        *p++ = PKT3(0x15, 4, 1); *p++ = 60u; *p++ = 34u; *p++ = 1; *p++ = 1;
        PASS_BARRIER();
        p = canvas_stamp(p, cts + 8u, 1, 0);
    }
#endif
#if CV_EGOMO && CV_MV_FG
    if (egomode) {   /* egomo: 5 GCN passes (pyr -> bm -> solve -> vec -> ref) write maddr (480x270 16_16 FLOAT) */
        uint32_t *et = (uint32_t *)(page + CV_EGO_TAB);
        uint64_t ebase = (uint64_t)(uintptr_t)cv_ego_buf;
        float efx = 1.303225f, efy = 2.316845f;
        gv_egomo_fx_fy(&efx, &efy);
        memcpy(et + 0,  t + 0, 32u);                                                      /* +0x00 T# A */
        memcpy(et + 8,  t + 8, 32u);                                                      /* +0x20 T# B */
        memcpy(et + 16, t + CV_ZTEX / 4u, 32u);                                           /* +0x40 T# Z */
        memcpy(et + 24, t + 56, 16u);                                                     /* +0x60 S# normalized */
        _Static_assert(0x0C8000u <= CV_HUD_OFFSET && 0x0C8000u <= CV_A4_OFFSET && 0x0C8000u <= CV_GMV_VEC_OFFSET, "egomo garlic scratch");
        int ego_garlic = pool && !(g_cv_np & CV_NP_SCRATCH);                              /* transient pyramids & raw vectors in WB_GARLIC scratch (0 B extra DM) */
        uint64_t esrc = ego_garlic ? pool : ebase + 0x080000u;                            /* flex fallback: the arena's own +0x080000.. (never aliases ego_vec_out at +0) */
        uint32_t ego_lite = (cv_gov_tier || shadow) ? 2u : 0u;
        uint32_t ego_warm = (!cold && cv_ego_pseq != 0u && seq == cv_ego_pseq + 1u) ? 0u : 4u;
        et[28] = (uint32_t)(zrev != 0) | ego_lite | ego_warm; et[29] = seq;
        memcpy(&et[30], &efx, 4u); memcpy(&et[31], &efy, 4u);                             /* +0x70 {flags, seq, fx, fy} */
        make_v(et + 32, esrc + 0x080000u, 480u * 270u);                                   /* +0x80 V# A4_y */
        make_v(et + 36, esrc + 0x0A0000u, 480u * 270u);                                   /* +0x90 V# B4_y */
        make_v(et + 40, esrc + 0x0C0000u, 0x3100u);                                       /* +0xA0 V# A16_y */
        make_v(et + 44, esrc + 0x0C4000u, 0x3100u);                                       /* +0xB0 V# B16_y */
        make_v(et + 48, ebase + (cv_ego_spar ? 0x158000u : 0x148000u), CV_EGO_SAMP_BYTES);/* +0xC0 V# ego_samp */
        make_v(et + 52, ebase + 0x168000u, 0x2800u);                                      /* +0xD0 V# ego_pose (+10 KB scratch) */
        make_v(et + 56, esrc + 0x000000u, CV_EGO_VEC_BYTES);                              /* +0xE0 V# ego_vec_raw */
        make_v(et + 60, maddr, CV_EGO_VEC_BYTES);                                         /* +0xF0 V# ego_vec_out */
        static const struct { uint8_t sh; uint32_t r1, r2, gx, gy; } ep[6] = {
            { 0u, EGOMO_PYR_RSRC1,   EGOMO_PYR_RSRC2,   30u, 34u },
            { 1u, EGOMO_BM_RSRC1,    EGOMO_BM_RSRC2,    40u, 23u },
            { 2u, EGOMO_SOLVE_RSRC1, EGOMO_SOLVE_RSRC2, 17u,  1u },
            { 2u, EGOMO_SOLVE_RSRC1, EGOMO_SOLVE_RSRC2,  1u,  2u },
            { 3u, EGOMO_VEC_RSRC1,   EGOMO_VEC_RSRC2,   60u, 34u },
            { 4u, EGOMO_REF_RSRC1,   EGOMO_REF_RSRC2,   60u, 34u },
        };
        uint64_t etab = (uint64_t)(uintptr_t)et, ets = (uint64_t)(uintptr_t)(page + CV_EGO_STAMP);
        uint32_t eprobe = (uint32_t)((cv_ego_frames & CV_EGO_PROBE_MASK) == 1u);
        memset(page + CV_EGO_STAMP, 0, CV_EGO_NSTAMPS * 8u);
        p = canvas_stamp(p, ets, 1, 0);
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)etab; *p++ = (uint32_t)(etab >> 32);
        for (uint32_t ei = 0; ei < 6u; ++ei) {
            uint64_t epg = ebase + cv_ego_off[ep[ei].sh];
            uint32_t egx = (ei == 2u && ego_lite) ? 9u : ep[ei].gx;
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(epg >> 8); *p++ = (uint32_t)(epg >> 40);
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = ep[ei].r1; *p++ = ep[ei].r2;
            *p++ = PKT3(0x15, 4, 1); *p++ = egx; *p++ = ep[ei].gy; *p++ = 1; *p++ = 1;
            if (eprobe) p = canvas_stamp(p, ets + (2u + 2u * ei) * 8u, 1, 0);
            if (ei < 5u) {
                PASS_BARRIER();   /* post-egomo_ref barrier omitted: maddr is read only after box8..gmv_clear barriers */
                if (eprobe) p = canvas_stamp(p, ets + (3u + 2u * ei) * 8u, 1, 0);
            }
        }
        p = canvas_stamp(p, ets + 8u, 1, 0);
        cv_ego_pprobe = eprobe;
    }
#endif
    uint64_t table = (uint64_t)(uintptr_t)t;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)table; *p++ = (uint32_t)(table >> 32);
    p = canvas_stamp(p, ts, 1, 0);
    uint64_t gb = cv_addr(CV_CODE_OFFSET);  /* SET_PASS adds the compiled code offset. */
    const uint8_t *order = NULL;
    uint32_t count = CV_COUNT, wait = CV_WAIT_PASS;
#if CV_MV_FG
    count = CV_BASE_COUNT;   /* the gmv passes only in mv mode */
#endif
#ifdef CV_OTABLE
    if (own_active && own_tier == 1u) { order = cv_lite_order; count = CV_LITE_COUNT; wait = CV_LITE_WAIT; }
    else if (own_active && own_tier == 2u) { order = cv_cheap_order; count = CV_CHEAP_COUNT; wait = CV_CHEAP_WAIT; }
#endif
#if CV_MV_FG
    if (mvmode) { order = cv_mv_order; count = CV_MV_COUNT; wait = CV_MV_WAIT; }
#if CV_PC
    if (mvmode && !shadow && (pcmode || g_cv_lite >= 3)) { order = cv_pc_order; count = CV_PC_COUNT; wait = CV_PC_WAIT; }
#endif
#if CV_TRUST
    if (shadow) {
#ifdef CV_OTABLE
        if (own_tier == 1u) { order = cv_sh_lite_order; count = cv_sh_lite_count; wait = CV_LITE_WAIT; }
        else if (own_tier == 2u) { order = cv_sh_cheap_order; count = cv_sh_cheap_count; wait = CV_CHEAP_WAIT; }
        else
#endif
        { order = cv_sh_order; count = cv_sh_count; wait = CV_WAIT_PASS; }
    }
#endif
#endif
#if CV_C2
    if (c2mode) {
        order = cv_c2_order; count = CV_C2_COUNT; wait = CV_C2_WAIT;
#if CV_MV_FG && CV_TRUST
        if (c2shadow) { order = cv_c2_sh_order; count = cv_c2_sh_count; wait = cv_c2_sh_wait; }
#endif
    }
#endif
    if (ringm) {   /* retain_b (last in every order) copies B into the history: none in ring mode (2, 4) */
        if ((order ? order[count - 1u] : count - 1u) != CV_RETAIN_PASS) {
            lg("CANVAS: lite ring: the last pass is not retain_b, native only\n");
            __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
            shot_on_build_abort(&shot_entered);
#endif
            return 0;
        }
        count--;
    }
#if CV_WIDE
    uint32_t wof = mvmode && cv_mv_wide ? cv_passw[0].of : 0xffffffffu;   /* gmv_splat -> gmv_splat_w */
#endif
#if CV_C236
    if (c236) {   /* the 2.36 passes (their own table and code in g_gpu), then retain_b on the canvas table */
        int32_t wst = 0;
        cv_c236_zc_t zc = { (uint32_t *)(page + CV_EGO_TAB), 0u, 0u, 0u, 0u };
#if CV_DEPTH_FG
        zc.mode = c236_zd ? __atomic_load_n(&cv_c236_zc, __ATOMIC_ACQUIRE) : 0u;
        if (zc.mode) {   /* ZCAM: depth_near of B first (the canvas table is current), so the camera fit and zc8 see it */
            uint32_t zp = cv_c236_depth_pass();
            zc.depth = c236_zd;
            zc.zb = cv_addr(zslot);
            zc.za = cv_addr(zslot == CV_DEPTH_B_OFFSET ? CV_DEPTH_A_OFFSET : CV_DEPTH_B_OFFSET);
            SET_PASS(cv_pass[zp].offset, cv_pass[zp].r1, cv_pass[zp].r2);
            *p++ = PKT3(0x15, 4, 1); *p++ = cv_pass[zp].gx; *p++ = cv_pass[zp].gy; *p++ = 1; *p++ = 1;
            PASS_BARRIER();
        }
#endif
#if CV_CAMCAP
        cv_c236_cv_zt = zread ? t + CV_ZTEX / 4u : NULL;   /* CAMVEC (dev): the game depth T# of this build */
        cv_c236_cv_zrev = (uint32_t)(zrev != 0);
        cv_c236_cv_page = page;   /* R7b: the cv8 table + counters live in the canvas page (0xF00..0xFC0) */
#endif
        uint32_t *q = cv_c236_emit(p, ts, B, history, mid, pitch, tile, dfmt, slot, seq, handle, mid_index, c236_cold,
                                   c236_rep, c236_fresh, &c236_par, &wst, &zc);
        if (!q) {
            lg("CANVAS: WaitFlipDone rejected 0x%08x, native only\n", (unsigned)wst);
            __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
            shot_on_build_abort(&shot_entered);
#endif
            return 0;
        }
        p = q;
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)table; *p++ = (uint32_t)(table >> 32);
        SET_PASS(cv_pass[CV_RETAIN_PASS].offset, cv_pass[CV_RETAIN_PASS].r1, cv_pass[CV_RETAIN_PASS].r2);
        *p++ = PKT3(0x15, 4, 1); *p++ = cv_pass[CV_RETAIN_PASS].gx; *p++ = cv_pass[CV_RETAIN_PASS].gy; *p++ = 1; *p++ = 1;
        PASS_BARRIER();
#if CV_DEPTH_FG
        if (zread && !zc.mode) {   /* the game's depth into depth B for the plausibility check in canvas_harvest (and A of the next frame) */
            uint32_t zp = cv_c236_depth_pass();
            SET_PASS(cv_pass[zp].offset, cv_pass[zp].r1, cv_pass[zp].r2);
            *p++ = PKT3(0x15, 4, 1); *p++ = cv_pass[zp].gx; *p++ = cv_pass[zp].gy; *p++ = 1; *p++ = 1;
            PASS_BARRIER();
        }
#endif
        p = canvas_stamp(p, ts + CV_C236_N * 8u, 1, 0);
        order = NULL; count = CV_C236_N; wait = CV_C236_WAIT;
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
        shot_fi.out_pass = "c236 warp8";
#endif
    }
    for (uint32_t k = 0; !c236 && k < count; ++k) {
#else
    for (uint32_t k = 0; k < count; ++k) {
#endif
        uint32_t i = order ? order[k] : k;
        if (k == wait || (k == 0u && g_cv_fence0)) {   /* cv_fence0: also before the first pass (stamp rewritten at wait) */
            int32_t status = insert_wait_flip_done(p, 7, handle, mid_index);
            if (status != 0) {
                lg("CANVAS: WaitFlipDone rejected 0x%08x, native only\n", (unsigned)status);
                __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
                shot_on_build_abort(&shot_entered);
#endif
                return 0;
            }
            p += 7;
            p = canvas_stamp(p, ts + (CV_COUNT + 1u) * 8u, 1, 0);
        }
        uint32_t v = CV_720_COUNT, y = CV_HY_COUNT;
        if (g_cv_lite == 3) {   /* pc-lite Y + CoCg history: every pass that touches A runs its _y variant; with 720p the
                                   _720_y one where there is one (pc_out writes mid), else the 1080p _y one */
            for (y = g_cv_720 ? 0u : CV_HY_COUNT; y < CV_HY_COUNT && !(cv_passy[y].of == i && cv_passy[y].m720); ++y) {}
            if (y >= CV_HY_COUNT)
                for (y = 0; y < CV_HY_COUNT && !(cv_passy[y].of == i && !cv_passy[y].m720); ++y) {}
        }
        if (g_cv_720 && y == CV_HY_COUNT)
            for (v = 0; v < CV_720_COUNT && cv_720_of[v] != i; ++v) {}
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
        if (k == wait) {
            shot_fi.out_pass = (y < CV_HY_COUNT) ? cv_passy[y].name :
                               (v < CV_720_COUNT) ? cv_pass720[v].name : cv_pass[i].name;
        }
#endif
#if CV_WIDE
        if (i == wof) {
            SET_PASS(cv_passw[0].offset, cv_passw[0].r1, cv_passw[0].r2);
            *p++ = PKT3(0x15, 4, 1); *p++ = cv_passw[0].gx; *p++ = cv_passw[0].gy; *p++ = 1; *p++ = 1;
        } else
#endif
        if (y < CV_HY_COUNT) {
            SET_PASS(cv_passy[y].offset, cv_passy[y].r1, cv_passy[y].r2);
            *p++ = PKT3(0x15, 4, 1); *p++ = cv_passy[y].gx; *p++ = cv_passy[y].gy; *p++ = 1; *p++ = 1;
        } else if (v < CV_720_COUNT) {   /* the 720p variant of a pass that writes the middle frame (stamps stay under i) */
            SET_PASS(cv_pass720[v].offset, cv_pass720[v].r1, cv_pass720[v].r2);
            *p++ = PKT3(0x15, 4, 1); *p++ = cv_pass720[v].gx; *p++ = cv_pass720[v].gy; *p++ = 1; *p++ = 1;
        } else {
            SET_PASS(cv_pass[i].offset, cv_pass[i].r1, cv_pass[i].r2);
            *p++ = PKT3(0x15, 4, 1); *p++ = cv_pass[i].gx; *p++ = cv_pass[i].gy; *p++ = 1; *p++ = 1;
        }
        PASS_BARRIER();
        p = canvas_stamp(p, ts + (k + 1u) * 8u, 1, 0);
    }
#if CV_C236
    if (c236_exc) p = cv_c236_keep_emit(p, B, history, mid, pitch, tile, dfmt, slot, seq, mid_index, &c236_par);
#endif
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    if (shot_active) p = shot_emit_post(p, shot_dcb_end, &shot_fi, &shot_active);
#endif
    p = canvas_stamp(p, label, 0, seq);
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13u; *p++ = (uint32_t)label; *p++ = (uint32_t)(label >> 32);
    *p++ = seq; *p++ = 0xffffffffu; *p++ = 0x0au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80c40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
    for (uint32_t i = 0; i < 64u; ++i) *p++ = tail[i];
    memset(page + CV_STAMPS, 0, (CV_COUNT + 2u) * 8u);
    *(volatile uint64_t *)(slotb + 0x900u) = 0;
    *(volatile uint64_t *)(slotb + 0x908u) = 0;
    CV_SFENCE();
    cv_label = (volatile uint32_t *)(uintptr_t)label;
    cv_pending_slot = slot;
    cv_pending_mid = mid_index;
    cv_last_seq = seq;
    cv_last_route = route;
    cv_last_handle = (uint32_t)handle;
    cv_last_dfmt = dfmt;
    cv_last_dt = dt_us;
    cv_pending_dt = dt_us;
    cv_gov_pend_cold = t[61];
    cv_pend_order = order; cv_pend_count = count; cv_pend_wait = wait;
#if CV_C236
    cv_pend_c236 = c236 ? (c236_rep ? 2u : 1u) : 0u;
    cv_pend_c236x = (uint32_t)c236_shx;
    if (c236 || c236_exc) { cv_c236_pseq = seq; cv_c236_par = c236_par; }
    cv_c236_keep = c236_exc ? cv_c236_keep + 1u : 0u;
    cv_c236_prev = (uint32_t)c236;
#endif
#ifdef CV_OTABLE
    cv_own_pend_active = (uint32_t)own_active;
    cv_own_pend_tier = own_tier;
#endif
#if CV_MV_FG
    cv_mv_pend = mvmode; cv_mv_prev = mvmode && !shadow;
#if CV_TRUST
    cv_mv_spend = (uint32_t)(shadow && !v_id); cv_mv_pid = (uint32_t)v_id; cv_mv_pgen = mgen;
#endif
#if CV_CAMMV
    cv_cam_pend = (uint32_t)cammode;
    cv_cam_spend = (uint32_t)(cammode && shadow);
#endif
#if CV_EGOMO
    cv_ego_pend = (uint32_t)egomode;
    cv_ego_spend = (uint32_t)(egomode && shadow);
    if (egomode) { cv_ego_pseq = seq; cv_ego_spar ^= 1u; }
    else cv_ego_pprobe = 0u;
#endif
#if CV_WIDE
    cv_mv_wpend = mvmode && cv_mv_wide && !cammode && !egomode;   /* cam_mv / egomo: no gv_wide calibration / fit */
    cv_mv_wpgen = mgen;
#if defined(GV_HAS_FIT)
    cv_mv_wpstrict = cv_mv_wpend && gv_mvfg_wide_strict();
#endif
#endif
#endif
#if CV_DEPTH_FG
    cv_zpend_read = zread; cv_zpend_slot = zslot; cv_zpend_gen = zgen;
#if CV_C2
    if (zread && !c2mode) cv_zpar ^= 1u;
#else
    if (zread) cv_zpar ^= 1u;   /* this frame's B depth is the next frame's A */
#endif
#endif
#if CV_C2
    cv_c2_pend = (uint32_t)c2mode; cv_c2_prev = (uint32_t)c2mode;
    if (!c2mode) cv_c2_warm = 0u;
#endif
    cv_cpu = sceKernelGetProcessTime();
    __atomic_store_n(&cv_lp_sub_t, cv_cpu, __ATOMIC_RELAXED);
    __atomic_store_n(&cv_lp_sub_seq, seq, __ATOMIC_RELEASE);
    __atomic_store_n(&cv_pending_seq, seq, __ATOMIC_RELEASE);
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    if (shot_entered) shot_on_submit(seq, cv_label, shot_active);
#endif
    *out = start;
    return (uint32_t)(p - start);
}

static uint32_t canvas_build(uint32_t **out, uint64_t B, uint64_t mid, uint32_t pitch, uint32_t tile,
                             uint32_t slot, uint32_t seq, uint32_t dt_us, uint32_t route,
                             int32_t handle, uint32_t mid_index, const uint32_t *tail)
{
    if (__atomic_exchange_n(&cv_busy, 1, __ATOMIC_SEQ_CST)) return 0;
    uint32_t n = canvas_build_locked(out, B, mid, pitch, tile, slot, seq, dt_us, route, handle, mid_index, tail);
    __atomic_store_n(&cv_busy, 0, __ATOMIC_SEQ_CST);
    return n;
}

static void canvas_submit_error(int32_t status)
{
    static uint32_t errs;
    errs++;
    /* An ambiguous API failure can leave work in the ring. Keep its allocation. A retry (canvas_retry_check) only
       after the failed canvas frame finished on the GPU, at most CV_RETRY_MAX times per session. */
    int fcur = __atomic_load_n(&cv_fault, __ATOMIC_RELAXED);
    if (fcur == 1) {   /* already native for the session: the log at most every 300 failures */
        if (errs % 300u == 1u) lg("CANVAS: submit failed 0x%08x, native only (%u failures)\n", (unsigned)status, errs);
    } else if (fcur == 2) {   /* another failure while the retry waits: wait again, quietly */
        cv_fault_t = sceKernelGetProcessTime();
    } else if (cv_retries < CV_RETRY_MAX) {
        lg("CANVAS: submit failed 0x%08x, native until a retry in %u s (if the canvas frame finishes on the GPU)\n",
           (unsigned)status, (unsigned)(2u << cv_retries));
        cv_fault_t = sceKernelGetProcessTime();
        __atomic_store_n(&cv_fault, 2, __ATOMIC_RELEASE);
    } else {
        lg("CANVAS: submit failed 0x%08x, native only\n", (unsigned)status);
        lg("CANVAS: no retry after the submit failure (%u retries used): native only for this session\n", cv_retries);
        __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
    }
    canvas_invalidate();
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    shot_on_submit_error();
#endif
}

static int canvas_wait_screen(uint32_t slot, uint32_t seq)
{
    volatile uint32_t *label = (volatile uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + 0x900u);
    uint64_t deadline = sceKernelGetProcessTime() + 16683u;
    while (*label != seq && sceKernelGetProcessTime() < deadline) sceKernelUsleep(50);
    if (*label == seq) return 1;
    canvas_invalidate();
    if (seq % CV_WINDOW == 0) lg("CANVAS: missed screen deadline, showing real B\n");
    return 0;
}
