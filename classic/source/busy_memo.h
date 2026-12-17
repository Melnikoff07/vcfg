// GOVBUSY3: when the canvas cannot generate on a title, the next start takes the classic 2.36 path.
// No console API here: compiled into main.c (IO thread) and, unchanged, into tools/tests/test_busy_memo.py.
//
// The budget governor's busy-skip rule (canvas_live.h, cv_gov_busy_off_n) switches generation off when even the
// cheapest tier cannot finish before the game's next flip. The first time can be a loading screen; the probe up comes
// only after 15 s of the game on time (canvas_live.h probe rule), so a second busy OFF in the same session means the
// cheapest tier failed the same way in play (console 2026-11-28 CUSA10249, auto-20261128-002820: OFF at line 697, the
// 15 s probe back to OFF 24 lines later at 30.0 flips/s, then 30 / 60 / 120 s alike). Then the IO thread writes the
// persistent fallback the CANVAS LOWMEM refusal writes (classic-<title>.auto, netpool-<title>.nopool when the pool was
// armed), once per session, only where the next start would honour it and classic can start.
#pragma once
#include <stdint.h>

enum { GBM_NONE = 0, GBM_WRITE = 1, GBM_SKIP = 2 };
#define GBM_WHY "CANVAS GPU BUSY"
#define GBM_OFFS 2u   // busy OFFs in one session: the first one plus a failed probe up

// GBM_SKIP names why the memo is not written (once, for the log); the reasons are the cases where the next start
// would ignore the memo or classic cannot run there:
//   neo        a PS4 Pro never boots classic from a memo (main.c plugin_load: default Pro policy, has_memo = 0)
//   bench      the bench mode has no classic choice (classic_memo_boots: !bench)
//   late60     a late60 start: its memory refusal writes the fallback itself (gbm_late_decide, BETAFIX4)
//   60fps      a 60 fps title: classic refuses it at frame 120 (safe_refuse "60FPS NATIVE")
//   no_auto    auto_canvas off: plugin_load does not read the memo (classic_memo_boots, the cv_classic_title branch)
//   no_canvas  not a canvas session (nothing to fall back from)
static inline int gbm_decide(uint32_t off_n, int done, int neo, int bench, int late60, int is60, int auto_canvas,
                             int canvas_mode, const char **skip_why)
{
    if (done || off_n < GBM_OFFS) return GBM_NONE;
    const char *w = neo > 0 ? "neo" : bench ? "bench" : late60 ? "late60" : is60 ? "60fps" : !auto_canvas ? "no_auto"
                  : !canvas_mode ? "no_canvas" : 0;
    if (skip_why) *skip_why = w;
    return w ? GBM_SKIP : GBM_WRITE;
}

// BETAFIX4 A: a late60 start (native 60 at frame 120, then 8 s at 30) refused for memory (CANVAS LOWMEM) wrote no
// fallback, so every launch ended native + scan-only (console 2026-11-27 CUSA05952: late60 failed, short 21.1 MB).
// It now writes the frame-120 fallback (classic-<title>.auto, plus netpool-<title>.nopool when the pool is armed)
// where the next start can boot classic: not on a PS4 Pro (plugin_load never boots classic from a memo there), not in
// the bench mode, only with auto_canvas, only for a memory refusal (format / resolution refusals are static and the
// late start's scope never reaches them by default). Classic 2.36 at 60 fps is inert (no refusal, no generated frame
// while g_detected_60fps) and generates when the game holds the 30 fps class, as 2.36 did.
#define GBM_LATE_WHY "LATE60 LOWMEM"
static inline int gbm_late_decide(int neo, int bench, int auto_canvas, int late60, int lowmem)
{
    return late60 && lowmem && neo <= 0 && !bench && auto_canvas;
}
// plugin_load: the pool flag (the launcher kit lists '*') arms the pool for every title, and an armed pool makes
// plugin_load ignore classic-<title>.auto (classic_memo_boots). A title off the classic list with both a memo and a
// .nopool (only the late LOWMEM fallback writes both for such a title) skips the pool, so the memo boots classic.
static inline int gbm_pool_yields(int memo, int nopool, int cls_title)
{
    return memo && nopool && !cls_title;
}

// GOVBUSY6: the busy memo writes netpool-<title>.nopool whenever the pool is on in this session (np_on = g_np.on),
// as BETAFIX4's late60 writer does. Without it a pool armed by the kit's flag for an unlisted title (np_install:
// g_np.on = 1, g_np.forced = 0, no auto step 2) arms again at the next start, classic_memo_boots ignores the .auto and
// the canvas starts again (console 2026-11-29 CUSA16799 auto-20261129-194953 -> -200403). With both files the next
// start yields the pool (gbm_pool_yields) and boots classic from the .auto; a listed title boots classic because the
// .nopool stops its forced pool. test_engsel feeds these files into the start model
static inline int gbm_busy_nopool(int np_on) { return np_on != 0; }

// a netpool-<title>.nopool written by this rule (and only that one) expires with a new plugin version, as
// classic-<title>.auto does; a .nopool of a memory refusal stays until it is deleted by hand (unchanged)
static inline int gbm_nopool_expires(const char *content)
{
    const char *w = GBM_WHY;
    if (!content) return 0;
    while (*w && *content == *w) { w++; content++; }
    return *w == 0;
}
