// Camera constant-buffer (CB / SRT) observation, ViewProj detection, double-precision homography reprojection,
// sparse-grid photometric trust evaluation, and gvcache 'cam' entry formatting/parsing.
// Pure C (7-bit ASCII, no Orbis SDK dependencies) so host tests compile it directly alongside the plugin build.
// License: MIT / project own code.
#pragma once
#include <stdint.h>
#include <stddef.h>

enum {
    CAM_MODE_OFF    = 0,
    CAM_MODE_SHADOW = 1,   // Stage 1: observation only, displayed image is NEVER modified
};

// camsplit: a per-object constant buffer (CUSA00411: World +0x0, WorldView +0x40, WorldViewProj +0x80, column-major)
// has no ViewProj, but ViewProj = WorldViewProj * World^-1. A split layout byte: CAM_LAYOUT_SPLIT | column-major bit |
// k (signed 6 bits): the WorldViewProj at off_dw, the affine World at off_dw + 4 k dwords, both in the same layout.
#define CAM_LAYOUT_SPLIT     0x80u
#define CAM_LAYOUT_SPLIT_COL 0x40u
#define CAM_SPLIT_K(l)       ((int)((l) & 0x3Fu) - (((l) & 0x20u) ? 64 : 0))
enum {
    CAM_LAYOUT_ROW = 0,    // M[r][c] stored at words[off + 4*r + c]
    CAM_LAYOUT_COL = 1,    // M[r][c] stored transposed at words[off + 4*c + r]
};

enum {
    CAM_Z_STD     = 0,     // standard [0, 1] depth: near -> 0, far -> 1 (A > 0.5, B < 0)
    CAM_Z_REV     = 1,     // finite reversed [1, 0] depth: near -> 1, far -> 0 (|A| > 1e-4, A < 0.5, B > 0)
    CAM_Z_INF_REV = 2,     // infinite reversed [1, 0] depth: z_hw = B / w (|z_row[:3]| <= 1e-4, B > 0)
};

enum {
    CAM_KIND_VSHARP = 0,   // 4-dword V# buffer descriptor (64..4096 B)
    CAM_KIND_SRT    = 1,   // 2-dword user-SGPR shader resource / constant table pointer (64..2048 B)
};

enum {
    CAM_STAGE_VS = 0,
    CAM_STAGE_PS = 1,
    CAM_STAGE_CS = 2,
};

enum {
    CAM_HOM_OK  = 1,
    CAM_HOM_BAD = 0,
    CAM_HOM_CUT = -1,      // camera cut / FOV jump / singular matrix: skip frame cleanly
};

#define CAM_TRUST_TARGET 30u
#define CAM_BAD_RESET    15u
#define CAM_MAX_HITS     16

typedef int (*cam_same_title_fn)(const char *tok, uint32_t tok_len, const char *title);

typedef struct {
    uint32_t off_dw;       // dword offset of this 4x4 matrix inside the CB
    int32_t  prev_dw;      // dword offset of paired matrix in the same CB (-1 if none)
    uint8_t  layout;       // CAM_LAYOUT_ROW or CAM_LAYOUT_COL
    uint8_t  zmode;        // CAM_Z_STD, CAM_Z_REV, CAM_Z_INF_REV
    uint8_t  cam_rel;      // 1 if translation column of M[:,3] (except z near) is ~0 (camera-relative ViewProj)
    uint8_t  has_cpos;     // 1 if a plausible world camera position vector was found in the same CB
    uint32_t cpos_dw;      // dword offset of 3-float (-C_world or C_world) candidate when has_cpos == 1
    double   m_raw[16];    // mathematical row-major M (c = M * X)
    double   m_unjit[16];  // subpixel TAA jitter removed from full rows 0 and 1
    double   fx, fy;       // focal scales (hfov = 2 * atan(1 / fx))
    double   aspect;       // fy / fx
    double   jx, jy;       // NDC subpixel jitter removed from rows 0 and 1
    double   za, zb;       // z_hw = za + zb / w_clip
    double   fwd[3];       // unit camera forward vector in world space
    double   yaw_deg;      // atan2(fwd[0], fwd[2]) in degrees
    double   pitch_deg;    // asin(fwd[1]) in degrees
} cam_vp_t;

typedef struct {
    double  h[16];         // 4x4 clip-space homography H = M_prev_unjit * inv(M_curr_unjit)
    double  ang_deg;       // 3D rotation angle between prev and curr forward/up basis (degrees)
    double  trans_norm;    // world camera translation magnitude (0 when CamRel without world pos)
    int     status;        // CAM_HOM_OK, CAM_HOM_BAD, or CAM_HOM_CUT
} cam_hom_t;

typedef struct {
    uint32_t n_tex;        // interior textured cells evaluated
    uint32_t n_mov;        // cells with |v_cam| >= 0.75 px (or |v_ref| >= 0.75 px)
    uint32_t n_match;      // moving cells where v_cam matches/beats pixel flow in warp error
    float    s0;           // mean zero-motion |I1(x) - I0(x)| on moving textured cells (0..255 luma)
    float    sv;           // mean camera-warped |I1(x) - I0(x + v_cam)| on moving textured cells
    float    sref;         // mean pixel-flow |I1(x) - I0(x + v_ref)| on moving textured cells
    float    sv_s0;        // sv / max(s0, 1e-3)
    float    match_frac;   // n_match / max(n_mov, 1)
    float    mean_mag;     // mean |v_cam| in display pixels over moving cells
    int      informative;  // 1 if enough textured motion to judge camera trust
} cam_eval_t;

typedef struct {
    uint32_t good;         // 0..CAM_TRUST_TARGET (30)
    uint32_t bad;          // consecutive bad checks (15 resets good -> 0)
    uint32_t bad_total;    // cumulative bad checks since last reset (must stay <= 20% of good+bad_total)
    uint32_t neutral;      // non-informative / static checks
    uint32_t checks;       // total checks run on this candidate
    uint8_t  trusted;      // 1 once good reached CAM_TRUST_TARGET
    uint8_t  notified;     // 1 once VN_CAM notification was queued
} cam_trust_t;

typedef struct {
    int      ok;
    uint64_t addr;         // last observed GPU VA (hint for static CBs)
    uint32_t bytes;        // CB size in bytes (64..4096)
    uint8_t  stage;        // CAM_STAGE_VS / PS / CS
    uint8_t  ud_slot;      // user-SGPR index 0..14
    uint16_t tbl_dw;       // dword offset inside EUD table, or 0xFFFF for inline V# / direct SRT
    uint8_t  kind;         // CAM_KIND_VSHARP or CAM_KIND_SRT
    uint8_t  layout;       // CAM_LAYOUT_ROW or CAM_LAYOUT_COL
    uint8_t  zmode;        // CAM_Z_STD / CAM_Z_REV / CAM_Z_INF_REV
    uint32_t off_dw;       // Curr matrix dword offset
    int32_t  prev_dw;      // Prev matrix dword offset in same CB, or -1 if 2-frame (T-1, T)
    int32_t  score;        // scanner ranking score
} cam_cache_ent_t;

// Decide Stage-1 mode from /data/bb_probe/cam_cb contents (NULL = absent -> CAM_MODE_OFF).
// Recognises "* shadow", "*", "1", "all", or per-title "CUSAxxxxx [shadow]"; "0" / "off" -> CAM_MODE_OFF.
// Stage 1 never activates image modification: any "active" token is clamped to CAM_MODE_SHADOW.
int cam_flag_decide(const char *text, const char *title, cam_same_title_fn same_fn);

// 4-dword GCN V# constant buffer check (64..4096 B). Rejects ADD_TID_ENABLE (bit 23 of w[3]) ONLY;
// does NOT filter bit 29 (MTYPE, set in e.g. 0x20077fac by GNM).
int cam_vsharp_cb(const uint32_t w[4], uint64_t *base_out, uint32_t *bytes_out, uint32_t *copy_out);

// Scan a constant buffer / SRT (ndw 32-bit words) for perspective ViewProj matrices at 4-byte steps.
// Returns total valid matrices written to out[0 .. max_out-1].
int cam_detect_vp(const uint32_t *words, uint32_t ndw, cam_vp_t *out, int max_out);

// Resolve intra-CB (Curr, Prev) order using two consecutive frame snapshots words_t0 (T-1) and words_t1 (T):
// sets *curr_dw_out and *prev_dw_out if an adjacent matrix at T equals Curr at T-1; returns 1 if paired in one CB.
int cam_resolve_pair_order(const uint32_t *words_t0, uint32_t ndw0,
                           const uint32_t *words_t1, uint32_t ndw1,
                           uint32_t hit_dw, uint8_t layout,
                           uint32_t *curr_dw_out, int32_t *prev_dw_out);

// Extract a single ViewProj at a known dword offset and layout; returns 1 if valid perspective ViewProj.
int cam_extract_vp_at(const uint32_t *words, uint32_t ndw, uint32_t off_dw, uint8_t layout, cam_vp_t *out);

// Build double-precision unjittered clip homography H = M_prev_unjit * inv(M_curr_unjit).
// Rejects singular matrices, FOV jumps (> 5%), layout/zmode changes, or camera cuts (> 35 deg) with CAM_HOM_CUT/BAD.
int cam_homography(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, cam_hom_t *out);

// Reproject one pixel center (px, py) in [0, disp_w) x [0, disp_h) with hardware depth z_hw in [0, 1]
// from current frame T to previous frame T-1: *vx_out = px_prev - px, *vy_out = py_prev - py.
// Returns 1 if w_prev > 1e-6 and finite, 0 otherwise.
int cam_reproj_px(const cam_hom_t *hom, double px, double py, double z_hw,
                  uint32_t disp_w, uint32_t disp_h, float *vx_out, float *vy_out);

// Evaluate v_cam on a sparse luma + depth grid (gw x gh covering disp_w x disp_h):
//   y0, y1: gw * gh luma in [0..255] (frame T-1 and frame T)
//   depth2: gw * gh * 2 floats {d0, d1} per cell from gvc8 mode 1 (d0 = min_z, d1 = max_z), or gw * gh * 1 if depth_stride == 1
//   z_rev:  1 if reversed-Z (foreground depth is max = d1), 0 if standard-Z (foreground depth is min = d0)
//   ref_vx, ref_vy: optional external pixel flow (in display px, B -> A) of length gw * gh; NULL computes local patch flow on CPU.
void cam_eval_grid(const cam_hom_t *hom,
                   const float *y0, const float *y1,
                   const float *depth, uint32_t depth_stride, int z_rev,
                   uint32_t gw, uint32_t gh, uint32_t disp_w, uint32_t disp_h,
                   const float *ref_vx, const float *ref_vy,
                   cam_eval_t *ev);

// Advance shadow -> good N/30 state machine from one evaluation; returns:
//   1 = good check, 0 = neutral/uninformative, -1 = bad check, -2 = 15 consecutive bad checks (candidate reset/drop).
int cam_trust_step(cam_trust_t *tr, const cam_eval_t *ev);

// gvcache 'cam ...' line helpers (1 = valid line parsed / formatted, 0 = invalid).
int cam_cache_parse(const char *line, cam_cache_ent_t *out);
int cam_cache_format(const cam_cache_ent_t *e, char *buf, size_t cap);

const char *cam_zmode_name(uint8_t zmode);
const char *cam_layout_name(uint8_t layout);
const char *cam_stage_name(uint8_t stage);
const char *cam_kind_name(uint8_t kind);

// ---- cam_mv (camnet): camera-derived motion for the canvas vector path -----------------------------------------------
// Flag /data/bb_probe/cam_mv (needs cam_cb armed as well): no file / "0" / "off" -> 0 (bit-identical: no memory, no
// pass, no log); "*" / "1" / "all" / "on" -> every title; otherwise the CUSA ids listed (spaces, commas, new lines).
int cam_mv_flag_decide(const char *text, const char *title, cam_same_title_fn same_fn);

enum {
    CAM_MV_OK     = 0,
    CAM_MV_BAD    = 1,     // singular / missing matrix
    CAM_MV_CUT    = 2,     // camera cut, FOV jump, layout / Z mode change, > 35 deg rotation, teleport
    CAM_MV_CAMREL = 3,     // camera-relative ViewProj (no world translation): not supported (fallback)
};

// The 16 floats xcam8 reads (row-major H, clip_A ~ H * [x_ndc, y_ndc, z_hw, 1] of a frame-B pixel): cam_homography
// (double, TAA jitter removed from both matrices) scaled by 1 / max|h| before the rounding to float (the scale of a
// homogeneous map is free). Returns CAM_MV_*; ang_deg (optional) = rotation between the two frames.
int cam_mv_table(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, float h[16], double *ang_deg);

// ---- camtrust (CAMTRUST_OPUS.md): keep the live camera search moving -------------------------------------------------
// The 8-entry gvcam candidate pool is refilled by every scan (16 ranked bindings): a binding whose watched copies never
// hold a ViewProj was evicted before its 4 empty checks and came back fresh, so it held a watch slot forever while the
// binding with the camera waited outside the top 4. The ban list counts empty checks per binding key across evictions.
#define CAM_BAN_MAX   32
#define CAM_BAN_EMPTY 4u
#define CAM_BAN_AGE   40u      // CAMTRUST-b T2: a ban expires after 40 game scans without a new empty check (~100 s)
typedef struct {
    uint32_t key[CAM_BAN_MAX];
    uint8_t  empty[CAM_BAN_MAX];
    uint32_t at[CAM_BAN_MAX];        // game-scan stamp of the last empty check (cam_ban_tick)
    uint32_t n, clears, now, expired;
} cam_ban_t;
// binding key: stage (2 bits), kind (1), user-data slot (4), table dword (16 = 0xFFFF inline), size / 64 (6)
uint32_t cam_bind_key(uint8_t stage, uint8_t kind, uint8_t ud_slot, uint16_t tbl_dw, uint32_t bytes);
// add empty checks of a binding; returns its total (saturates at 255; the oldest key is reused when full)
uint32_t cam_ban_add(cam_ban_t *b, uint32_t key, uint32_t add);
int      cam_ban_is(const cam_ban_t *b, uint32_t key);          // total >= CAM_BAN_EMPTY
void     cam_ban_forget(cam_ban_t *b, uint32_t key);            // the binding held a ViewProj after all
void     cam_ban_clear(cam_ban_t *b);
// one game scan: advance the stamp, drop bans older than CAM_BAN_AGE scans (a camera binding banned in menus / loading
// gets its chance in gameplay again); returns how many expired
uint32_t cam_ban_tick(cam_ban_t *b);
// the hit of one copy gvcam takes: Z mode as the scene's depth +100, in-buffer previous matrix +40, a camera-relative
// matrix (no world translation: rotation only, useless for cam_mv) -60, earlier in the buffer first
int      cam_pick_hit(const cam_vp_t *hits, int n, int z_rev);
// the matrix moved inside a per-draw / per-shader buffer (CUSA00207: +0x0 in one dispatch, +0x1b0 in the next): a
// ViewProj with the same intrinsics (fx, fy +- 2 %) and Z mode at one offset of BOTH copies (frames T-1 and T), not
// camera-relative when a world one exists. 1 + *off_dw / *layout, else 0.
int      cam_refind(const uint32_t *w0, uint32_t ndw0, const uint32_t *w1, uint32_t ndw1, double fx, double fy,
                    uint8_t zmode, uint32_t *off_dw, uint8_t *layout);

// ---- camsplit (CAMSPLIT_OPUS.md) --------------------------------------------------------------------------------------
// ViewProj hits derived as WorldViewProj * World^-1 inside one buffer (layout = CAM_LAYOUT_SPLIT | ...): a projective
// matrix with an affine, non-identity World within +-31 x 4 dwords whose product passes every ViewProj check and is not
// camera-relative. A rigid object's WorldViewProj also passes cam_detect_vp (as an object-relative 'camera': the
// CUSA00411 trap), so gvcam prefers these hits when there are any. A per-view buffer (View next to ViewProj) gives
// the projection alone (camera-relative): refused, so single-ViewProj buffers give 0 hits. cam_extract_vp_at reads
// split layouts too. Returns the number of hits (0..max_out).
int cam_detect_vp_split(const uint32_t *words, uint32_t ndw, cam_vp_t *out, int max_out);
// CAMSPLIT-b R1: whether split hits replace the plain ones of a buffer. A per-draw / ring buffer (a fresh address per
// draw: per-object constants) -> yes, its plain 'ViewProj' is an object's WorldViewProj. A global buffer with a plain,
// not camera-relative ViewProj keeps it: next to a rigid InvView / PrevView / LightView the product WVP * W^-1 is a
// false P * V^2 that passes every check. Otherwise (no plain world ViewProj) -> yes.
int cam_split_prefer(int per_draw, const cam_vp_t *plain, int np);
// CAMLIVE: cam_refind with an offset per copy. A per-dispatch table (CUSA00207 cs:2 ring SRT) holds the camera at
// +72 / +104 / +108 dw depending on the shader the watch met first: frame T-1 and T may give different offsets. The
// best hit (same intrinsics +-2 %, same Z mode, a world matrix before a camera-relative one) in each copy, same layout.
int cam_refind2(const uint32_t *w0, uint32_t ndw0, const uint32_t *w1, uint32_t ndw1, double fx, double fy,
                uint8_t zmode, uint32_t *off1, uint32_t *off0, uint8_t *layout);
// CAMLIVE: locate the camera in one SRT copy (same intrinsics +-2 %, same Z mode, world matrix before camera-relative)
// for cam_mv live capture when the draw the watch met on frame T puts ViewProj at another offset than the published one.
int cam_refind_at(const uint32_t *w, uint32_t ndw, double fx, double fy, uint8_t zmode, uint32_t *off_dw,
                  uint8_t *layout);

// ---- camcap (CAMCAP_REPORT.md): exercise the camera capture on a title that has game vectors -------------------------
// Flag /data/bb_probe/camcap (dev only, read once at plugin load, needs cam_cb armed): the same tokens as cam_mv.
int cam_cap_flag_decide(const char *text, const char *title, cam_same_title_fn same_fn);

// Self-check of a matrix pair against the 2.36 tier's block field, without an eye: the ZCAM samples of one canvas
// frame (zs8: n x {u, v, rho, w}; sample i at the centre of cell (i % gw, i / gw) of 'cell' px in frame B = T; (u, v) =
// the field's B -> A motion of the cell in display px; rho = depth_near's key: reverse Z z_hw, normal Z 1 - z_hw;
// w = 1: one surface, textured on both sides = a strong block match) are compared with the static-world motion the
// matrices give at the same pixel and depth (cam_homography(prev = T-1, curr = T) + cam_reproj_px). 'far' = the samples
// whose depth key is at most the median key of the valid ones (the far half: the least parallax, the least chance of a
// moving object). Medians by 1/8 px bins (0..64 px, larger errors count as 64). Returns the pair's CAM_HOM_* status.
typedef struct {
    int      status;       // CAM_HOM_OK (1) / BAD (0) / CUT (-1): no samples judged unless OK
    uint32_t n_w;          // samples with w > 0.5
    uint32_t n_ok;         // of them, reprojected (point in front of camera T-1, |v| <= 1024 px)
    uint32_t n_far;        // of n_ok, the far half
    float    med_all, med_far;      // median |v_field - v_cam| in px
    float    in2_all, in2_far;      // share of samples within 2 px (0..1)
    float    med_zero_far;          // median |v_field| of the far half: the error of a 'no motion' model
    float    med_cam_far;           // median |v_cam| of the far half: how much the camera moved the far world
} cam_cap_check_t;
int cam_cap_check(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, const float *samp, uint32_t n, uint32_t gw,
                  float cell, int zrev, uint32_t disp_w, uint32_t disp_h, cam_cap_check_t *out);
// horizontal field of view in degrees of a ViewProj with focal scale fx (hfov = 2 atan(1 / fx)); 0 when fx <= 0
double cam_hfov_deg(double fx);

// camcap R2: the depth target's Z convention can differ from the matrix's. CUSA08519: the world ViewProj the scan finds
// is standard infinite Z (z = 1 - n/d, n 0.0497), the scene depth target is reversed infinite (z = n/d, n 0.05, the
// camera-relative projection of the same camera). cam_reproj_px feeds the target's z_hw into H: read as standard Z, a far
// point (z ~ 0) lands on the near plane and a 2 cm step becomes ~450 px. Fix: map the target's z into the matrix's
// convention, assuming the same near plane and an infinite target: matrix STD, target reversed -> z' = za (1 - z);
// matrix REV / INF_REV, target standard -> z' = 1 - (1 - za) z. Folded into H as a right factor (z' is linear in z), so
// every user of the homography sees it. Returns 1 when H was changed, 0 when the conventions agree.
int cam_hom_zfix(cam_hom_t *hom, const cam_vp_t *curr_vp, int target_zrev);

// camcap R3: the target's near plane need not be the matrix's (CUSA08519 run 21:08: the standard matrix had near 0.145
// at hfov 63.5 while it was 0.0497 at hfov 81; the scene's reversed projection is a separate matrix). target_near > 0:
// map through view distance with that near (reversed infinite target z = n_t / d; standard infinite target
// z = 1 - n_t / d); target_near <= 0: the same near as the matrix (cam_hom_zfix).
int cam_hom_zfix_n(cam_hom_t *hom, const cam_vp_t *curr_vp, int target_zrev, double target_near);
// near plane of a ViewProj from its z mapping (STD: -zb / za; REV: zb / (1 - za); INF_REV: zb); 0 when not positive
double cam_vp_near(const cam_vp_t *vp);
// cam_cap_check with the target's near plane (target_near <= 0: the matrix's own, as cam_cap_check)
int cam_cap_check_n(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, const float *samp, uint32_t n, uint32_t gw,
                    float cell, int zrev, double target_near, uint32_t disp_w, uint32_t disp_h, cam_cap_check_t *out);
// camcap R4: the world position of the camera of a ViewProj (rows x, y, w of M vanish there); 1 if solvable
int cam_vp_center(const cam_vp_t *vp, double c[3]);

// CAMPROD (round 9): one self-check result (cam_cap_check) as a vote: CAM_VOTE_NONE (no matrix pair, a cut, or fewer
// than CAM_VOTE_MIN_FAR far samples), CAM_VOTE_STILL (median camera and field motion of the far half both below
// CAM_VOTE_MOVE_PX: says nothing), CAM_VOTE_PASS (median far error <= CAM_VOTE_PASS_PX and at least half of the far
// samples within 2 px), else CAM_VOTE_FAIL. The rule camcap.h used since round 3, now shared.
#define CAM_VOTE_MIN_FAR  64u
#define CAM_VOTE_MOVE_PX  1.0f
#define CAM_VOTE_PASS_PX  2.0f
enum { CAM_VOTE_NONE = -1, CAM_VOTE_STILL = 0, CAM_VOTE_PASS = 1, CAM_VOTE_FAIL = 2 };
int cam_cap_vote(int status, const cam_cap_check_t *k);
// the watchdog of a followed camera on the normal path: the last CAM_WD_WIN moving votes (PASS / FAIL); it trips once
// CAM_WD_FAIL of them failed. NONE and STILL votes do not enter the window (a still camera never trips it), so a camera
// that goes wrong while moving is dropped within CAM_WD_FAIL moving checks. Returns 1 when this vote tripped it.
#define CAM_WD_WIN  6u
#define CAM_WD_FAIL 5u
typedef struct { uint32_t hist, n, pass, fail, still, none, tripped; } cam_wd_t;
int cam_wd_vote(cam_wd_t *wd, int vote);

// CAMPROD R9b: where a block of the camera capture / follow comes from. FlexibleMemory when the query worked and free
// >= need + margin (16 MB: today's rule); otherwise DirectMemory when the caller allows it (the normal no-vector path,
// main.c alloc_gv_dm_only then applies its own 256 MB DirectMemory margin and may still refuse); otherwise off.
enum { CAM_MEM_OFF = 0, CAM_MEM_FLEX = 1, CAM_MEM_DIRECT = 2 };
int cam_mem_pick(int flex_query_ok, size_t flex_free, size_t need, size_t margin, int direct_allowed);

// CAMTRUST (round 10): the pixel vote of a camera pair against the 2.36 tier's field F (camcb.c cam_vote_pair, the rule
// there; constants from the camraw proof, CAMCAP_REPORT.md ROUND 10) and the trust state machine of the no-vector camvec
// path: K passing moving pairs in a row (no fail between; still / none do not count) = trusted, then the same vote is the
// watchdog (cam_wd_vote); M fails before trust = the next candidate.
#define CAM_PV_W 120
#define CAM_PV_H 68
#define CAM_PV_BORDER 2
#define CAM_PV_TEX 4.0f
#define CAM_PV_COH 1.5f
#define CAM_PV_MIN_BLOCKS 200u
#define CAM_PV_MOVE 2.0f
#define CAM_PV_TOL_MIN 2.0f
#define CAM_PV_TOL_REL 0.03f
#define CAM_PV_IN_TOL 0.5f
#define CAM_PV_BEAT 0.5f
#define CAM_PV_GROSS 0.5f
#define CAM_PV_REACH 96.0f
// why (R10b): the reason of a NONE vote: too few blocks, F beyond the reach, ambiguous (between tol and 2 tol, or a
// translation explains F about as well), no input
enum { CAM_PV_WHY_NONE = 0, CAM_PV_WHY_BLOCKS = 1, CAM_PV_WHY_REACH = 2, CAM_PV_WHY_AMBIG = 3, CAM_PV_WHY_INPUT = 4,
       CAM_PV_WHY_WEAK = 5 };   // R11b: a would-be fail whose field is not confident (weak / inconsistent / not explained)
// R11b (lead's rule 1): a FAIL needs CONFIDENT evidence. Per voting block the tier field must be explained by the pixels:
// the 4 x 4 L2 texels of B against A (L2 prev) shifted by F / 4 have a mean |diff| <= CAM_PV_SAD_ABS and <=
// CAM_PV_SAD_REL x the zero-motion one. At least CAM_PV_CONF_MIN blocks and CAM_PV_CONF_SHARE of the voting blocks must be
// confident, and on them the camera must be geometrically wrong (the fail rule) AND photometrically worse than F (median
// SAD of the camera > CAM_PV_SAD_LOSE x F's). Otherwise the would-be fail is NONE (why WEAK). PASS is unchanged.
#define CAM_PV_SAD_REL 0.6f
#define CAM_PV_SAD_ABS 8.0f
#define CAM_PV_CONF_MIN 200u
#define CAM_PV_CONF_SHARE 0.5f
#define CAM_PV_SAD_LOSE 1.25f
typedef struct { int vote, why; uint32_t n, nconf; float cam_med, in2, intol, tol, zero_med, trans_med, cam_mag, tx, ty;
                 float econf, sadc, sadf; } cam_pv_t;
int cam_vote_pair(const float *cam, const float *F, const uint8_t *l2, const uint8_t *l2prev, cam_pv_t *o);
#define CAM_TS_K 5u
#define CAM_TS_M 4u
enum { CAM_TS_SEARCH = 0, CAM_TS_TRUSTED = 1, CAM_TS_DROPPED = 2 };
enum { CAM_TS_EV_NONE = 0, CAM_TS_EV_TRUSTED = 1, CAM_TS_EV_SWITCH = 2, CAM_TS_EV_DROPPED = 3, CAM_TS_EV_REARM = 4 };
// R11 (review 7): the K passes must include a change of motion: the median F (tx, ty) of a pass differs from the run's
// first pass by >= max(CAM_TS_DMOT_MIN, CAM_TS_DMOT_REL x |first|) - a matrix one frame late / early matches F on a steady
// pan and fails as soon as the motion changes. Until then the run goes on past K.
#define CAM_TS_DMOT_MIN 4.0f
#define CAM_TS_DMOT_REL 0.2f
// R11 (review 1): after trust every CAM_TS_WITNESS-th pair is a witness frame: cv8 runs for the vote only (me3 / me1
// without the camera, so F is the tier's own evidence) and the vote feeds the watchdog; the other frames consume
// R11b (lead's rule 4): at most 1 witness in CAM_TS_WITNESS trusted pairs, and only while the camera motion is below
// CAM_TS_WITNESS_PX (the tier's field can be trusted there; none in fast turns)
#define CAM_TS_WITNESS 30u
#define CAM_TS_WITNESS_PX 48.0f
// R11b (rule 3): a watchdog drop goes back to searching (vote only) and needs K << drops passes; CAM_TS_DROPS_MAX drops
// in a session = off
#define CAM_TS_DROPS_MAX 3u
// R12c: while searching, the fails that count against a candidate must be spread out: a fail within CAM_TS_FAIL_SPACE_US
// of the last COUNTED fail belongs to the same episode (it still breaks the pass run, but does not add to the M fails).
// Nothing in the tier tells the vote that the picture is a transition (run C: a scene change rated a confident field,
// 4 fails in 0.8 s dropped the right camera), so a candidate is failed only by CAM_TS_M episodes >= 2 s apart (>= 6 s of
// failing). The caller sets now_us before cam_ts_vote (0 = no clock: every fail counts, as before).
#define CAM_TS_FAIL_SPACE_US 2000000ull
// CAMPUB: the camvec mode of the /data/bb_probe/camvec text (NULL = no file): see camcb.c
uint32_t cam_vec_mode(const char *b);
// CAMPUB: when the IO thread sets the camera path up for a title (camcap.h campub_io_tick). decided: 0 off, 1 forced, 2
// default (main.c, plugin load); struck: the title's camvec strike was on the disk at load; owned: camcap / cam_mv / the dev
// camprod_load already run their own camera; camcb: the camera search is armed (cam_cb); novec: gvcam_no_vectors (no
// vector search, or it gave up for good); scope: FG live on the canvas (+ late60's base PS4 1080p SDR scope unless forced)
enum { CAM_PUB_OFF = 0, CAM_PUB_FORCED = 1, CAM_PUB_DEFAULT = 2 };
int cam_pub_choose(int decided, int struck, int owned, int camcb, int scan_only, int novec, int scope);
typedef struct { int state; uint32_t run, cand_fail, switches, pass, fail, still, none; cam_wd_t wd; float t0x, t0y, dmot;
                 uint32_t drops, k_need; uint64_t now_us, fail_t; uint32_t fail_burst; } cam_ts_t;
int cam_ts_vote(cam_ts_t *ts, int vote, float tx, float ty);
// R12c: a searched candidate that gave no vote at all (never captured, or no verified pair) for CAM_TS_IDLE_US and
// CAM_TS_IDLE_FRAMES tier frames (the tier runs only in play) is dropped; the search goes round again with every earlier
// failed candidate, at most CAM_TS_IDLE_MAX times a session (the cost of a round is the bounded follow walks only).
#define CAM_TS_IDLE_US 20000000ull
#define CAM_TS_IDLE_FRAMES 450u
#define CAM_TS_IDLE_MAX 16u
int cam_ts_idle(uint64_t now_us, uint64_t t_act, uint32_t tier_frames, uint32_t idle_drops);
// the kind of the pair the follow gives a tier frame: 0 none (dropped), 1 the vote only (searching, or a witness frame),
// 2 consumed by me3r / me1c; *n counts the trusted pairs (the witness cadence)
int cam_ts_frame_kind(int state, uint32_t *n, float cam_px);
// c236tier.h: the frame's route from that kind and the camvec mode: *pend = the me3 / me1 shader bits (0 = me3 / me1 as
// without camvec), *vote = 1 when the harvest must hand CAM1 + F + L2 to the vote
void cam_cv_route(int kind, uint32_t cvm, uint32_t *pend, int *vote);
#define CAM_SAME_BUF_SPAN 0x4000ull
int cam_same_buffer(uint64_t base_a, uint32_t off_a, uint8_t lay_a, uint64_t base_b, uint32_t off_b, uint8_t lay_b);
// R11b (rule 2): the follow's chain of verified captures: a walk that resolved the binding starts it (1), a cheap read of
// the next frame continues it, a cheap read across a gap (a parity guess) or a miss breaks it (0). A pair may vote or be
// consumed only when this capture and the one before are in the chain (returns 1: chain >= 2).
// R12: CAM_CAP_WALK1 = a walk-proven capture right after a proven one (the chain continues; R11b restarted it)
enum { CAM_CAP_WALK = 0, CAM_CAP_CHEAP1 = 1, CAM_CAP_CHEAPGAP = 2, CAM_CAP_MISS = 3, CAM_CAP_WALK1 = 4 };
int cam_chain_step(uint32_t *chain, int capture);
// R12: which half of a double-buffered camera CB holds the matrix of THIS frame, proven by content from a proven anchor.
// The capture runs at the frame's submit; the half read for the last frame (B, its content = the anchor) and the other
// half (A) are both read now and compared with what was seen of each at the last capture. Only "A changed and B still
// holds the anchor" proves A = this frame's matrix (the game wrote exactly one new matrix since, into the other half).
// "Both changed" is either a game already writing the next frame (A right) or a CPU frame that never reached a picture
// (B right: the parity broke) - not decidable by content; "A unchanged, B changed" is a game ahead (A right) or a stale
// parity after a break (B right) - not decidable either. Those, a gap and a missing anchor are UNPROVEN: the frame gets
// no camera pair (a walk of the frame's own command buffers proves the binding instead).
enum { CAM_HALF_UNPROVEN = 0, CAM_HALF_A = 1, CAM_HALF_STILL = 2, CAM_HALF_B = 3 };
int cam_half_proof(uint32_t gap, int anchored, int a_new, int b_new, int b_is_anchor, int ab_same);
// R12b: the frame's own command stream names the half. cam_ud_first walks the frame's submitted command buffers (and
// their indirect buffers) packet header by packet header - no register shadow, no tables, no draw matching - for the
// first write of either V# base (word 0, lo0 / lo1) into the watched user-data register reg (SH register index, e.g.
// SH_USER_DATA_VS_0 + slot): CAM_UDS_0 / CAM_UDS_1 = that base was written first; CAM_UDS_NONE = the frame writes
// neither; CAM_UDS_UNSURE = a write could be hidden (an unreadable or bad buffer, a register load from memory covering
// reg, the time budget). clk (us) / budget_us 0 = no time limit.
enum { CAM_UDS_0 = 0, CAM_UDS_1 = 1, CAM_UDS_NONE = -1, CAM_UDS_UNSURE = -2 };
enum { CAM_UDS_WHY_OK = 0, CAM_UDS_WHY_BAD, CAM_UDS_WHY_UNREAD, CAM_UDS_WHY_LOAD, CAM_UDS_WHY_TIME, CAM_UDS_WHY_DEPTH };
typedef struct { uint32_t pkts, dw, ibs, other, why; } cam_uds_t;
typedef int (*cam_rd_fn)(const void *p, size_t n, void *user);
typedef uint64_t (*cam_clk_fn)(void *user);
#define CAM_UDS_DEPTH 4
int cam_ud_first(const void *const *buf, const uint32_t *bytes, uint32_t nbuf, uint32_t reg, uint32_t lo0, uint32_t lo1,
                 cam_rd_fn rd, void *user, cam_clk_fn clk, uint32_t budget_us, cam_uds_t *o);
// R12b: the half a frame's scan proves. Both halves holding the same bytes = that matrix (any binding: STILL). Else the
// half the stream binds first, if its content is not the anchor (the last frame's matrix: a pass that binds the old
// half, or a picture that never got a new camera, is not this frame's NEW matrix -> unproven). a / b = A / B side.
int cam_half_by_scan(int scan_a_or_b, int ab_same, int a_is_anchor, int b_is_anchor);
// R12b: one capture's decision (camcap.h camcap_cheap; test_camprod part G runs the same function). pr = cam_half_proof of
// the capture. A proof with no live chain (a gap, a failed walk before) restarts the chain (CAM_CAP_WALK: one proven
// capture, no pair yet) instead of being refused - the cascade of round 12: one unproven frame, a frame-end walk that
// timed out, then every frame unproven because nothing was 'anchored'. An open frame (and every re-check) asks the
// stream scan (scan(u) -> 0 = A side, 1 = B side, CAM_UDS_NONE / CAM_UDS_UNSURE); a re-check where the stream binds the
// other half than the content proof refuses the frame. *kind = the chain step, *how = CAM_HOW_*, *sc = the scan result
// (CAM_UDS_NOTRUN when not asked).
enum { CAM_HOW_CONTENT = 0, CAM_HOW_RESTART, CAM_HOW_SCAN, CAM_HOW_OPEN, CAM_HOW_ANCHOR, CAM_HOW_CONFLICT, CAM_HOW_CONF };
#define CAM_UDS_NOTRUN (-3)
typedef int (*cam_scan_fn)(void *u);
int cam_capture_decide(int pr, uint32_t gap, uint32_t vchain, int a_new, int b_new, int a_is_anchor, int b_is_anchor,
                       int ab_same, int recheck, cam_scan_fn scan, void *u, int *kind, int *how, int *sc);
