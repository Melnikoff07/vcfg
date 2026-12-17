// fgpath.h - ENGSEL (2026-11-29): the player's choice of the frame-generation path (launcher 06 BETA, R2), read once
// in plugin_load from config-<CUSA>.ini key fg_path (0 AUTO, 1 NEW, 2 CLASSIC). Pure helpers, no console API:
// compiled into main.c (plugin_load, the IO thread) and, unchanged, into tools/tests/test_engsel.py.
//
// AUTO    today's start decision, byte for byte: classic-<title>.auto (canvas failures: LOWMEM, GPU BUSY ...),
//         netpool-<title>.nopool and the cv_classic_title list decide.
// NEW     the canvas path on every start: classic-<title>.auto is not read, .nopool does not stop the forced pool of a
//         listed title, a listed title starts on the canvas also without a pool; the busy rule writes no memo. The
//         frame-120 checks still decide: a CANVAS LOWMEM refusal ends native + scan-only for that start (its memo is
//         written as before - AUTO reads it later - but NEW never does).
// CLASSIC classic 2.36 from plugin_load, as a memo start: no canvas, no netpool, no late60. Classic still refuses
//         at frame 120 what it always refused (60 fps native, memory, format): then the game runs native.
// Not honoured (fgp_effective -> AUTO, one log line): the bench build, a start without the mode 8 pipeline
// (framegen off, mode != 8, safe state 2, two early crashes in adapt-<title>.ini).
// PS4 Pro (PROPATH, owner 2026-11-29: "the new mode is the default on Pro; if it does not work it rolls back to 2.36
// by itself"): fgp_pro_start below. AUTO = the canvas try first (prodiag.h pro_gate, 1080p SDR), classic 2.36 when
// the canvas could not serve the title before (its strike pro_try-<title>.strike, or classic-<title>.auto written by
// a canvas refusal / the busy or late LOWMEM rules), FG off when classic failed too (pro_cls-<title>.strike).
// NEW = the canvas try only (a struck title is refused, paused). CLASSIC = classic 2.36 (FG off after its strike).
#pragma once

enum { FGP_AUTO = 0, FGP_NEW = 1, FGP_CLASSIC = 2 };

static inline const char *fgp_name(int v)
{
    return v == FGP_NEW ? "NEW" : v == FGP_CLASSIC ? "CLASSIC" : "AUTO";
}

// the value this start uses; *why = the reason it is not the one asked for (NULL when honoured / AUTO asked)
static inline int fgp_effective(int want, int neo, int m, int bench, const char **why)
{
    const char *w = 0;
    (void)neo;   // PROPATH: honoured on a Pro too (fgp_pro_start)
    if (want != FGP_NEW && want != FGP_CLASSIC) want = FGP_AUTO;
    else if (bench) w = "bench";
    else if (m != 8) w = "no FG pipeline this start";
    if (why) *why = w;
    return w ? FGP_AUTO : want;
}

// PS4 Pro, title pinned to classic 2.36 (cv_pro_classic_pin_title): a launcher NEW would start the canvas the title never
// ran on; the start asks CLASSIC instead. *why set only when NEW was dropped.
static inline int fgp_pin_classic(int want, int neo, int pinned, const char **why)
{
    int drop = want == FGP_NEW && neo > 0 && pinned;
    if (why) *why = drop ? "title pinned to classic" : 0;
    return drop ? FGP_CLASSIC : want;
}

// Base PS4, title listed by cv_base_classic_title: AUTO starts as FG PATH CLASSIC (classic 2.36 from plugin_load, no
// canvas, no netpool). An explicit launcher NEW / CLASSIC is kept, a PS4 Pro is unchanged. *why set only when AUTO
// was turned into CLASSIC.
static inline int fgp_base_classic(int want, int neo, int listed, const char **why)
{
    int take = want == FGP_AUTO && neo <= 0 && listed;
    if (why) *why = take ? "title defaults to classic 2.36 on a base PS4" : 0;
    return take ? FGP_CLASSIC : want;
}

// plugin_load, in its order. AUTO gives the expressions of 2983c40 (test_engsel.py proves it on every input).
static inline int fgp_np_install_ok(int m, int bench, int fp) { return m == 8 && !bench && fp != FGP_CLASSIC; }
static inline int fgp_canvas_mode(int m, int bench, int cls_title, int np_canvas, int fp)
{
    return m == 8 && !bench && fp != FGP_CLASSIC && (!cls_title || np_canvas || fp == FGP_NEW);
}
static inline int fgp_force_pool(int neo, int m, int bench, int np_canvas, int auto_canvas, int cls_title,
                                 int pool_present, int nopool, int fp)
{
    return fp != FGP_CLASSIC && neo <= 0 && m == 8 && !bench && !np_canvas && auto_canvas && cls_title &&
           pool_present && (fp == FGP_NEW || !nopool);
}
static inline int fgp_memo_boots(int base_boots, int fp) { return fp == FGP_AUTO && base_boots; }

// PROPATH: a Pro start with the mode 8 pipeline. cv_struck / cls_struck: pro_try- / pro_cls-<title>.strike on the disk,
// memo: classic-<title>.auto. *why: the reason this start is not the canvas (NULL for the canvas try).
enum { FGP_PRO_CANVAS = 1, FGP_PRO_CLASSIC = 2, FGP_PRO_OFF = 3 };
static inline int fgp_pro_start(int fp, int cv_struck, int cls_struck, int memo, const char **why)
{
    const char *w = 0;
    int r;
    if (fp == FGP_NEW) r = FGP_PRO_CANVAS;   // a struck canvas is refused at frame 120 (PRO TRY STRIKE, paused)
    else if (cls_struck) { r = FGP_PRO_OFF; w = "classic failed here before"; }
    else if (fp == FGP_CLASSIC) { r = FGP_PRO_CLASSIC; w = "FG PATH CLASSIC 2.36"; }
    else if (cv_struck) { r = FGP_PRO_CLASSIC; w = "the new mode did not reach 600 generated frames"; }
    else if (memo) { r = FGP_PRO_CLASSIC; w = "the new mode could not serve this game (classic-.auto)"; }
    else r = FGP_PRO_CANVAS;
    if (why) *why = w;
    return r;
}
