// gvwide: the wider game-vector gate of the canvas (mv_fg) for the titles /data/bb_probe/gv_wide lists (default off).
// Pure C (no PS4 calls): runs in gv.c (IO thread) and on a PC in tools/tests/test_gv_wide.py.
// The standard gate takes only a FLOAT 16_16 target of exactly the display size, value = display px current ->
// previous. gv_wide also takes 16_16 UNORM / SNORM / FLOAT targets of half to twice the display size and decodes them
// per axis like gvcal (flow = a * raw + b, display px, current -> previous): the decode comes from a 'dec=' token of
// the flag file, else from the classic calibration profile of the title (/data/bb_probe/profiles/<title>.ini, state
// accepted, same format), else from a short list of usual encodings tried one after another (the canvas photometric
// check drops a wrong one after 15 frames).
#pragma once
#include <stdint.h>

#define GVW_MAXH      9       // decode hypotheses per candidate (profile + 2 half-res px + 6 FLOAT encodings)
#define GVW_MIN_SCORE 40      // mv_score of a candidate (the standard gate: 90)

typedef struct { float ax, ay, bx, by; char name[12]; } gvw_dec_t;

typedef struct {
    int forced; gvw_dec_t force;                               // 'dec=ax:ay:bx:by' token
    int prof; uint32_t pfmt, pnum, ppitch; gvw_dec_t pdec;     // accepted classic profile (16_16, no swap / swizzle)
    uint32_t walk_ms;                                          // 'walk=<ms>' token: scan budget (0 = default), 10..40
    int diag;                                                  // 'diag' token: the log only, no wide target in the frame
} gvw_cfg_t;

enum { GVW_OK = 0, GVW_DEPTH, GVW_FMT, GVW_NUM, GVW_SMALL, GVW_BIG, GVW_SCORE, GVW_FLAGS, GVW_WRITER };

// why the wide gate takes (GVW_OK) or refuses a colour target (flags: PM4RT_* bits; 0x20 ALIASED, 0x80 MSAA,
// 0x200 display: an aliased target holds other data when the canvas reads it after the frame)
int gvw_eligible(uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t flags, int score,
                 uint32_t dw, uint32_t dh);
const char *gvw_reason(int r);
// a candidate whose writer no scan saw (T#-only: the walk met it only through a T#, no CB/DB write; a compute-written
// buffer, or a writer past the walked part of the frame). GVW_OK when it may still go to the canvas check (the real
// judge): 16_16 UNORM / SNORM / FLOAT of exactly the display size, sampled (bit 0x100), last sampled in the second half
// of the frame (late: TAA / motion blur read the velocity there), not aliased / MSAA / display. Else GVW_WRITER (or the
// gvw_eligible reason). The caller takes such a candidate only when no candidate with a known writer scores >= 90, at
// most one new one per GVW_UNK_GAP_US and GVW_UNK_MAX per session; the failure accounting is the usual one.
#define GVW_UNK_GAP_US 30000000u
#define GVW_UNK_MAX    4u
// a wide target is picked only from candidates seen in a scan of at least this many draws (a game frame): in a menu
// (NP10 CUSA13323: 36 draws) the canvas check would use up decode hypotheses and the session's drops on a buffer the
// game does not fill there
#define GVW_GAME_DRAWS 128u
int gvw_unknown_ok(uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t flags, int late, uint32_t dw, uint32_t dh);
// why the STANDARD gate (mvfg_pick) refuses it: diagnostics only ("" = it would take it)
const char *gvw_std_reason(uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, int score,
                           uint32_t dw, uint32_t dh, int min_score);
// decode hypotheses for a candidate, best first; returns how many (1..max). The profile is used only for its
// format, number type and CB pitch (pitch = the candidate's CB pitch; 0 = any)
int gvw_hyps(const gvw_cfg_t *c, uint32_t fmt, uint32_t num, uint32_t pitch, uint32_t dw, uint32_t dh,
             gvw_dec_t *out, int max);
// mv32: the same for a target of tw x th: a FLOAT target that is not display size first tries pixels of its own grid
// ('px*s' / '-px*s': display / target per axis, e.g. x2 at half resolution); UV / NDC need no scale (as gvw_hyps)
int gvw_hyps_sz(const gvw_cfg_t *c, uint32_t fmt, uint32_t num, uint32_t pitch, uint32_t tw, uint32_t th, uint32_t dw,
                uint32_t dh, gvw_dec_t *out, int max);
// mv32: the bytes per pixel of a wide target format (16_16: 4, 32_32 FLOAT: 8; 0 = not one)
uint32_t gvw_bpp(uint32_t fmt, uint32_t num);
// one token of the flag file (not NUL terminated): 1 = understood ('dec=...', 'walk=...', 'diag'), 0 = not ours
int gvw_token(gvw_cfg_t *c, const char *tok, uint32_t len);
// the whole flag file: tokens of a line apply only when the line names this title (match(tok, len, u) = 1: the exact
// id, a CUSA of its family, '*'), or names no title at all (a line of tokens alone applies to every listed title).
// NP10: "CUSA05571 diag walk=20\nCUSA13323\n" gave CUSA13323 'diag' and 'walk=20' too. Returns the tokens applied.
int gvw_tokens(gvw_cfg_t *c, const char *text, int (*match)(const char *tok, uint32_t len, void *u), void *u);
// text of a classic profile: 1 = accepted 16_16 profile stored in c (pfmt / pnum / ppitch / pdec)
int gvw_profile(gvw_cfg_t *c, const char *text);
// the T# the canvas may read for a wide target: 16_16 UNORM / SNORM / FLOAT colour, 1/2 .. 2 x display, sane size
int gvw_target_ok(uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t pitch, uint32_t alloc_h,
                  uint32_t dw, uint32_t dh);
// zero-vector test of a wide target on the 64 photometric cells of gmv_stats ({|A(x+fA)-B(x+fB)|, |A-B|, |v|, mask}
// x 64): 1 = fewer than 8 cells move while at least 40 of the 64 cells differ by more than 0.05 between A and B (the
// whole picture moves, the vectors say it does not). The canvas counts it only while the target has no 30 good
// checks yet and drops the target after 45 such frames in a row (a fade or a flash on a proven target never does).
int gvw_check(const float *st);
// the picture moves on the check grid: at least GVW_MOVE_CELLS of the 64 cells with mean |A - B| > GVW_MOVE_E0 (the same
// 0.02 canvas_mv_check needs on average, 1/4 of the grid). A frame where a right decode should give evidence
// (gvwalk round 2: moving frames without one good check fail an unconfirmed decode, gv.h GV_MV_QUIET_MAX)
#define GVW_MOVE_CELLS 16u
#define GVW_MOVE_E0    .02f
int gvw_moving(const float *st);
#ifndef GV_MV_QUIET_MAX
#define GV_MV_QUIET_MAX 120u   // (gv.h) moving frames without one good check that fail an unconfirmed decode
#endif
