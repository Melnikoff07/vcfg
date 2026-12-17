// gv: game motion vectors for the mode 8 frame generator (inject letter 'v'). Scanner (pm4scan) -> capture
// (gvc8.ll, spliced into the game's command stream or at the end of the frame) -> calibrator (gvcal, IO thread)
// -> hybrid (gv8.ll on the block field, warp8g.ll per pixel). Everything is off unless 'v' was in
// /data/bb_probe/inject at plugin load; then the optical-flow path is unchanged until a candidate is calibrated, and
// any failure (no candidate, unreadable memory, time budget, bad statistics) falls back to it silently.
// Design and test plan: docs/VELOCITY_RU.md.
#pragma once
#include <stdint.h>
#include "evpack.h"

#define GV_MAXE 24          // DCB entries we hand to the driver per submit call (game's + ours)

// letters of /data/bb_probe/inject that gv reads (bit mask for gv_set_letters)
#define GVL_ON      0x01u   // 'v' velocity subsystem on (needed at load for the memory)
#define GVL_NOAPPLY 0x02u   // 'n' shadow mode: everything runs, the field / frame are not changed (A/B)
#define GVL_SCAN    0x04u   // 's' scan a frame now (one shot per appearance)
#define GVL_DUMP    0x08u   // 'V' dump the captured buffers + snapshot to /data/bb_probe/gv_*.bin (one shot)
#define GVL_RECAL   0x10u   // 'r' ignore the stored profile (calibrate again)
#define GVL_SPLIT   0x20u   // 'w' allow cutting INSIDE a DCB entry (packet boundary); default: entry boundaries only
#define GVL_NOSPLICE 0x40u  // 'q' never insert anything into the game's submits: end-of-frame copies in our DCB only
// merged build (v1.14)
#define GVL_ANCHOR  0x80u   // 'a' experiment: anchor (silhouette) penalty in warp8g, also without game vectors (off by default)
#define GVL_WIDE    0x200u  // 'W' calibration mode: walk budget 15 ms per frame and no CPU watchdog (CUSA03041: a frame is ~100k dwords = 6 ms)
#define GVL_VIZ     0x100u  // 'z' debug view: 4 panels (game buffer, our flow, agreement, depth) on generated frames

// plugin_load: allocate the memory (only if 'v'), read title id. Returns 1 if the subsystem is armed.
int  gv_load(void *(*alloc)(size_t len, size_t align, int type));
// gpu_init: where the three shaders were copied (offsets from gpu base) and their RSRC words
void gv_set_shaders(uint8_t *gpu, uint32_t off_gv8, uint32_t off_gvc8, uint32_t off_warp8g, uint32_t off_gvz8);
// io thread start: the evidence pack's writer (evr_ops(), evpack_rounds.c) and main's state line (ladder, memory,
// display, flags) for its snapshots; without it the pack is off (gvevpack.h)
void gv_evpack_bind(const evp_ops_t *ops, size_t (*state)(char *out, size_t cap));
// gpu_init: pcopy8 (same gpu base) for the motion pairs' full-resolution scenes (gvpairs.h, pairs_full)
void gv_pairs_set_pcopy(uint32_t off, uint32_t rsrc1, uint32_t rsrc2);
// main.c IO thread, once the netpool is READY: its free tail (after the canvas groups) for the pairs' grids
void gv_pairs_set_pool(void *va, uint64_t bytes);
void gv_set_display(const uint64_t *bufs, int n, uint32_t w, uint32_t h);
// mode 8 became active (flip 120): starts working. 0 = never.
void gv_start(int mode8);
void gv_set_letters(uint32_t l);
int  gv_armed(void);
// canvas build, diagnostics: depth probe (scanner table + submit paths in the log, depth / colour dumps on the trigger
// file /data/bb_probe/depth_dump_now). Armed only if /data/bb_probe/depth_probe lists this title or '*'; never
// changes the generated frame. Returns 1 if armed (gv_armed() is then 1 too).
int  gv_probe_load(void *(*alloc)(size_t len, size_t align, int type));
// CAMPROD R9b: main.c alloc_gv_dm_only (DirectMemory with its 256 MB margin, NULL if refused), before gv_probe_load
void gv_set_dm_only(void *(*dm)(size_t len, size_t align, int type));
// cam_cb Stage 1 (/data/bb_probe/cam_cb): standalone camera constant-buffer observation (never changes the displayed frame)
int  gv_cam_load(void *(*alloc)(size_t len, size_t align, int type));
// depth_fg (canvas build): /data/bb_probe/depth_fg lists the title. gv_zfg_target fills the T# of the cached game depth
// target (1920x1080 Z32F / Z16) and returns 1, or 0 = run the frame generator without depth. gv_zfg_invalid: the
// canvas found the depth invalid: drop it and rescan.
int  gv_zfg_on(void);
int  gv_zfg_target(uint32_t t[8], uint64_t *addr, uint32_t *bytes, int *zrev, uint32_t *gen);
void gv_zfg_invalid(uint32_t gen);
void gv_zfg_stale(uint32_t gen, int on);   // DEPTHFIX-b: a proven depth implausible for 90 frames
// mv_fg (canvas build): /data/bb_probe/mv_fg lists the title (it also arms depth_fg). gv_mvfg_target fills the T# of
// the cached game velocity target (1920x1080 16_16 FLOAT) and its decode scale (value x scale = display px current ->
// previous), or returns 0 = the canvas runs its own flow. gv_mvfg_invalid: the canvas check failed, rescan.
int  gv_mvfg_on(void);
int  gv_mvfg_target(uint32_t t[8], uint64_t *addr, uint32_t *bytes, uint32_t *gen, float *scale);
void gv_mvfg_invalid(void);
// gvcache (/data/bb_probe/gvcache-<CUSA>.txt): the canvas reports one good check of the velocity target / one plausible
// frame of the game depth; after enough of them gv stores the target for the next start of the same CUSA + version
void gv_mvfg_good(void);
#define GV_HAS_BAD 1
void gv_mvfg_bad(void);
// 1 / 2 = the current velocity target was seeded from gvcache with fails 0 / > 0: a failed check of it does not use up
// a canvas drop; 1 = a bad streak in the shadow does not drop it (the bad-ratio and quiet rules still do)
int  gv_mvfg_seeded(void);
void gv_zfg_good(void);
// gv_wide (/data/bb_probe/gv_wide lists the title, default off): a 16_16 UNORM / SNORM / FLOAT target of 1/2 .. 2 x the
// display size when the standard gate finds none. gv_mvfg_wide: 1 = the target of the last gv_mvfg_target is such a
// one, dec = flow x = dec[0] * raw + dec[2], y = dec[1] * raw + dec[3] (display px, current -> previous) for
// gmv_splat_w; 0 = standard target (gmv_splat, scale). Without the flag or with its 'diag' token (log only):
// gv_wide_on 0, gv_mvfg_wide 0.
#define GV_HAS_WIDE 1
#define GV_HAS_WIDE_POSSIBLE 1
int  gv_wide_on(void);
int  gv_wide_possible(void);
void gv_wide_code_ready(int ready);
int  gv_mvfg_wide(float dec[4]);
int  gv_mvfg_check_wide(const float *st);
void gv_mvfg_wide_note(uint32_t good, uint32_t neutral, uint32_t bad);
// gvwalk round 2 (NP11: unconfirmed near-zero vectors made every middle frame): gv_mvfg_trusted(gen) = 1 when the
// velocity target of generation gen may make the middle frame: a measured profile (CUSA08519 path, not seeded), or
// GV_TRUST_GOOD good canvas checks of this generation with <= 20% bad over the recent GV_TRUST_WIN informative checks
// (#81: a target seeded from gvcache too, it starts in the shadow). 0 = shadow: the middle frame from the
// no-vector tier, the gmv check passes still run so the decode can be judged.
// gv_mvfg_moving(st): 1 = the picture moves on the check grid (a frame where a right decode must show evidence).
// gv_mvfg_window: one line per PASSES window while the target is unconfirmed (and to /data/bb_probe/gvw-<CUSA>.txt).
#define GV_HAS_TRUST 1
#ifndef GV_MV_QUIET_MAX
#define GV_MV_QUIET_MAX 120u   // moving frames without one good check that fail an unconfirmed decode (~4 s of motion)
#endif
int  gv_mvfg_trusted(uint32_t gen);
#define GV_HAS_VSTALE 1
void gv_mvfg_stale(uint32_t gen, int on);   // identified velocity on fallback for 90 frames -> allow background identity scan
// gvfit (REPORT_GVCAL): the canvas hands each gmv_stats frame (blocks 0-2, gvfit.h) of an unconfirmed wide target in
// the shadow to gv (target generation gen); the IO thread fits the units and may put the fitted decode next in the walk
#define GV_HAS_FIT 1
void gv_mvfg_fit(const float *st, uint32_t gen);
// the canvas check failed target generation gen (gv drops it on the IO thread, only if still current); 1 = the wide
// decode is a px scale (px*2 / px/2): the canvas check asks for sv <= 0.5 s0 instead of 0.75
void gv_mvfg_invalid_gen(uint32_t gen);
int  gv_mvfg_wide_strict(void);
int  gv_mvfg_moving(const float *st);
#define GV_HAS_NOTE_MOTION 1
void gv_mvfg_note_motion(uint32_t dt_us);
void gv_mvfg_window(uint32_t shadow, uint32_t good, uint32_t neutral, uint32_t bad, uint32_t quiet);
// canvas build, IO thread: 1 = the canvas cannot use a depth / velocity target now (FG off, canvas stopped), the
// scanner makes no frame-generator scans; 0 = scan again
void gv_probe_idle(int idle);
// IO thread diagnostic snapshot for MV_GATE (read-only; never alters gate decisions)
#define GV_HAS_MV_GATE 1
void gv_mv_gate_diag(uint32_t *zw, uint32_t *zh, uint32_t *zfmt, int *zok, uint32_t *vw, uint32_t *vh, int *vok);
// gv_scan (/data/bb_probe/gv_scan, default off: without the file nothing changes). A title the file lists (or '*', or a
// CUSA of its family) that mv_fg and gv_wide do not list is searched like an mv_fg title without a pin, with bounds:
// no new scan while FG is inert / off or the canvas is stopped (gv_scan_gate, main.c IO thread); give up after
// min=<minutes> of search without trusted vectors (default 8) or cpu=<ms> of scan-walk CPU (default 3000); after a
// give-up no scans and no depth / velocity target for the rest of the session. Until a target is trusted the middle
// frame is the one without flags: depth_mbs never gets the game's depth (gv_zfg_mbs 0) unless depth_fg lists the title.
// Every searched title gets SUMMARY lines in /data/bb_probe/gvw-<CUSA>.txt (found / not, candidates, why each failed).
// gv_mvfg_fail_why (canvas, right before gv_mvfg_invalid(_gen)): 1 failed checks, 2 moving without evidence, 3 zero
// vectors on a moving picture; | 0x100 = the canvas turned game vectors off for the session.
#define GV_HAS_SCAN 1
int  gv_zfg_mbs(void);
void gv_mvfg_fail_why(uint32_t why);
void gv_scan_gate(int blocked);
// frame-120 ladder step 5 (native <=30 fps when FG was refused): PM4 walk + profile without canvas, 0 bytes DirectMemory,
// stops after GV_SCAN_ONLY_GAMES complete game scans
void gv_scan_only_start(void);
int  gv_scan_only_on(void);
void gv_scan_only_flip(void);
void gv_scan_only_stop(void *(*alloc)(size_t len, size_t align, int type));
// #84 PROPATH: drop the canvas probe arming of plugin_load before gv_start (main.c then calls gv_load). 1 = was armed
int  gv_canvas_disarm(void);
// every non-nested submit hook (kind 0 Submit, 1 ForWorkload, 2 SubmitAndFlip, 3 SubmitAndFlipForWorkload,
// 4 VideoOutSubmitFlip): counters for the "which path does the game use" log line. No-op unless the probe is armed.
void gv_note_submit(int kind, uint32_t count, const uint32_t *dcbSz);
// flip hooks, before gv_frame_end: the flipped display index, scanout pitch / tile index / data format, GPU ticks per ms
void gv_frame_flip(uint32_t index, uint32_t pitch, uint32_t tile, uint32_t dfmt, uint32_t ticks_per_ms);
void gv_note_flip_dt(uint64_t t_now);
// both submit hooks: walk the game's entries and possibly insert our fragments. Returns the new entry count
// (arrays od/os/oc/ocs filled, max GV_MAXE) or 0 = pass the game's arrays unchanged.
uint32_t gv_rewrite(uint32_t count, void *dcb[], uint32_t *dcbSz, void *ccb[], uint32_t *ccbSz,
                    void **od, uint32_t *os, void **oc, uint32_t *ocs, int is_flip);
// build_dcb_flow8: end-of-frame captures (call after barrier 1, before our passes set their user data)
uint32_t *gv_emit_eof(uint32_t *p, uint32_t seq, uint32_t slot);
// build_dcb_flow8: table words 100..127 (zeros when off) and the gflags of this frame
void gv_fill_table(uint32_t *tb, uint32_t seq, uint32_t slot);
int  gv_pass_active(void);      // dispatch gv8 after mf8
int  gv_warp_active(void);      // warp8g instead of warp8 (game vectors applied, or the 'a' experiment)
int  gv_viz_active(void);       // gvz8 debug view after the warp ('z')
uint32_t *gv_emit_after_gv8(uint32_t *p, uint32_t seq, uint32_t slot);   // snapshot label, timestamps
uint32_t *gv_emit_ts(uint32_t *p, uint32_t slot, int i);                  // GPU timestamp i (0..3) of this slot
// flip hook end (every flip, injected or not): closes the walker's frame
void gv_frame_end(void);
// flip hook, 3 frames later, same slot as main.c's GPU time read-back
void gv_slot_stats(uint32_t slot);
// IO thread, every 2 ms
void gv_io_tick(void);
// work-notify: the app version read at load ('' = not known)
const char *gv_appver(void);
// main.c's measured GPU timestamp rate (ticks per second), for the GPU budget watchdog
void gv_set_gpu_rate(double ticks_per_s);
// shader code / RSRC of the new passes (from shaders.h, set by main.c)
extern uint32_t gv_rsrc_gv8[2], gv_rsrc_gvc8[2], gv_rsrc_warp8g[2];
extern uint32_t gv_off_gv8, gv_off_warp8g;
extern volatile int g_gv_cal_winner;
extern volatile int g_gv_cal_locked;

// camnet (cam_mv, CAMNET_OPUS.md): /data/bb_probe/cam_mv with cam_cb. gv_cam_mv_on: armed this session (0 = every
// cam_mv path of the canvas is skipped). gv_cam_mv_capture (submit thread, canvas build of frame seq): 1 and the xcam8
// table H when the trusted camera CB gave M_T and M_{T-1} (in-buffer pair or the previous capture) and they passed
// camcb.c cam_mv_table. gv_cam_mv_confirm: the canvas check verdict (good >= bad); the camera counts for SEARCH -> LOCKED
// only while it is 1.
#define GV_HAS_CAMMV 1
void gv_cam_mv_load(void);   // plugin load, after gv_probe_load / gv_cam_load
int  gv_cam_mv_on(void);
uint32_t gv_cam_mv_static(void);   // captures in a row with unchanged camera matrix bytes (F1)
void gv_cam_mv_flip(void);   // a flip without gv_frame_end (FG skipped): end of the follow's frame
int  gv_cam_mv_capture(uint32_t seq, float h[16]);
void gv_cam_mv_confirm(int on);
// camcap (dev switch /data/bb_probe/camcap, camcap.h): load after gv_egomo_load; gv_camcap_check from the 2.36 tier's
// ZCAM harvest (zs8 samples n x {u, v, rho, w} on a gw-wide grid of 'cell' px), only where main.c sets CV_CAMCAP
void gv_camcap_load(void);
int  gv_camcap_on(void);
int  gv_camvec_allowed(void);
#define GV_CAMVEC_BLOCK_BYTES 0x20000u   // R11: CAM1 + CAM3 + the camvec shaders (c236tier.h CV_C236_CVB_*)
void *gv_camvec_block(void);              // NULL: not mapped (camvec stays off)   // CAMPROD R9: camcap, or camvec on the normal path (dev)
void gv_camcap_check(const volatile float *zs, uint32_t n, uint32_t gw, float cell);
// camraw (dev switch /data/bb_probe/camraw, camraw.h): load after gv_camcap_load; the canvas pairs its seq with the
// game frame (gv_camraw_seq at the build) and hands the harvested tier data over (gv_camraw_harvest), CV_CAMCAP only
// camvec (camcap R7): the canvas build of seq asks for this frame's camera pair (followed at the build, before
// gv_frame_end) as the cv8 table H (row-major, jitter removed, the depth target's z mapped); 0 = no valid pair
int  gv_camvec_pair(uint32_t seq, int zrev, float h[16]);   // 0 none, 1 CAMPROD vote only (R10), 2 consume
uint32_t gv_camtrust_gen(void);
uint32_t gv_camvec_pair_gen(void);
uint32_t gv_camvec_mode(const char *b);   // CAMPUB: camcb.c cam_vec_mode (the tier's camvec mode of the file text, NULL = none)
// CAMPUB: the camera path for titles without game vectors in every build (camcap.h campub_io_tick). main.c at plugin load:
// decided = 0 off ('0' in /data/bb_probe/camvec, a CUSA list without the title), 1 forced ('1' / a listed CUSA), 2 default
// (no file: base PS4 1920x1080 SDR only); struck = /data/bb_probe/camvec-<CUSA>.strike was there (off for the session);
// dm = the DirectMemory-only allocator (handed to gv only when the path is chosen); scope(forced) = FG is live on the
// canvas and, unless forced, late60's scope holds; arm / drop = the strike written before the set-up / removed on a refusal
void gv_campub_set(int decided, int struck, void *(*dm)(size_t, size_t, int), int (*scope)(int forced), int (*arm)(void),
                   void (*drop)(void));
void gv_cv_route(int kind, uint32_t cvm, uint32_t *pend, int *vote);   // R11: camcb.c cam_cv_route   // R11: the candidate generation of the last pair (read at its capture)
void gv_camtrust_harvest(uint32_t gen, const volatile float *cam1, const volatile float *fc, const volatile uint8_t *l2,
                         const volatile uint8_t *l2p);   // R11b: + L2 of A
void gv_camraw_load(void);
int  gv_camraw_on(void);
void gv_camraw_seq(uint32_t seq);
void gv_camraw_harvest(uint32_t seq, const volatile uint8_t *l2, const volatile uint16_t *zb, const volatile float *fc);

// egomo (/data/bb_probe/egomo, default off): camera ego-motion from colour + Z32F depth without ViewProj search
#define GV_HAS_EGOMO 1
int  gv_egomo_load(void *(*alloc)(size_t len, size_t align, int type));
int  gv_egomo_on(void);
void gv_egomo_fx_fy(float *fx, float *fy);
void gv_egomo_submit_samples(const void *samp3600, uint32_t seq);
void gv_egomo_confirm(int on);
void gv_egomo_cpu_stats(uint32_t *us_sum, uint32_t *us_max, uint32_t *fits);


