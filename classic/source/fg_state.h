// FGSTATE: whether generated frames really reach the screen, and why not. No console API here: compiled into main.c
// (flip hooks note the reason, the monitor thread judges each 2 s LATENCY window) and, unchanged, into
// tools/tests/test_fg_state.py.
//
// Issue #13 (CUSA04841, Slim): generation stopped at ~209 s (CADENCE "mid 0", pending max 1) while the LATENCY line
// kept printing "FG on preset 1": that token came from the settings and the frame-120 set-up, not from the frames
// generated. Now "on" means generated frames were on screen in the window; otherwise "paused (<reason>)", with one
// "FGSTATE" line per change between the two.
#pragma once
#include <stdint.h>
#include <stdio.h>

// Why a real frame went out without a generated frame. The flip hooks keep the latest one (FGW_NONE: generated).
enum {
    FGW_NONE = 0,
    FGW_HIBERNATION,    // loading hibernation gate: the work memory is given back, native flips
    FGW_SAFE_MODE,      // g_inert_reason "INERT: SAFE ..." (safe mode refused at frame 120)
    FGW_INERT,          // any other g_inert_reason
    FGW_CONFIG_OFF,     // framegen = 0 in the settings
    FGW_FG_OFF,         // g_fg_off with framegen = 1 (switched off at run time)
    FGW_GAME_60FPS,     // the game runs 60 fps by itself
    FGW_FG60_HOLD,      // fg60 hold: the game's own rate is being watched
    FGW_NOT_MODE8,      // g_inject_on != 8
    FGW_NO_WORK,        // no work memory
    FGW_SHADER,         // the mode-8 shaders did not load
    FGW_FORMAT,         // scanout format not supported
    FGW_RESOLUTION,     // scanout size not supported
    FGW_BUFFER_INDEX,   // the previous flip was not a game buffer
    FGW_MID_BUFFERS,    // the generated-frame buffers are not ready
    FGW_GOV_BUSY,       // canvas: the budget governor is on OFF (GPU busy rule)
    FGW_CANVAS_FAULT,   // canvas: submit failure, native for now or for the session
    FGW_CANVAS_STOP,    // canvas: scanout changed / pool not ready (cv_stop_why)
    FGW_CANVAS_SKIP,    // canvas: built nothing this frame for another reason (previous frame still on the GPU, ...)
    FGW_NATIVE_PATH,    // real frames flipped but none reached the FG decision (pass-through: DCB checks, gpu_init)
    FGW_NO_FLIPS,       // the game did not flip in the window
    FGW_NOT_SHOWN,      // the hooks generated, but no generated frame was seen on screen
    FGW_N
};

static inline const char *fgs_why_name(uint32_t w)
{
    static const char *const k[FGW_N] = {
        "none", "hibernation", "safe_mode", "inert", "config_off", "fg_off", "game_60fps", "fg60_hold", "not_mode8",
        "no_work", "shader", "format", "resolution", "buffer_index", "mid_buffers", "gov_busy", "canvas_fault",
        "canvas_stop", "canvas_skip", "native_path", "no_flips", "not_shown" };
    return w < FGW_N ? k[w] : "?";
}

// The first false term of the flip hooks' want_fg, then can_fg8 (main.c), as one reason. inert: 0 none, 1 inert,
// 2 safe mode. fg_off_kept: g_fg_off && !(A/B 'x' outside the canvas), i.e. the term that makes want_fg false.
typedef struct {
    int inert, fg_off_kept, framegen, det60_kept, fg60_hold;
    int mode8, work, sh8, fmt, res, idx, mbufs;
} FgsGate;
static inline uint32_t fgs_gate_why(const FgsGate *g)
{
    if (g->inert == 2) return FGW_SAFE_MODE;
    if (g->inert) return FGW_INERT;
    if (g->fg_off_kept) return g->framegen ? FGW_FG_OFF : FGW_CONFIG_OFF;
    if (g->det60_kept) return FGW_GAME_60FPS;
    if (g->fg60_hold) return FGW_FG60_HOLD;
    if (!g->mode8) return FGW_NOT_MODE8;
    if (!g->work) return FGW_NO_WORK;
    if (!g->sh8) return FGW_SHADER;
    if (!g->fmt) return FGW_FORMAT;
    if (!g->res) return FGW_RESOLUTION;
    if (!g->idx) return FGW_BUFFER_INDEX;
    if (!g->mbufs) return FGW_MID_BUFFERS;
    return FGW_NONE;
}

// canvas_build returned 0 although the gate allowed generation
static inline uint32_t fgs_canvas_why(int hibernating, int fault, int gov_off, uint32_t stop_why)
{
    return hibernating ? FGW_HIBERNATION : fault ? FGW_CANVAS_FAULT : gov_off ? FGW_GOV_BUSY
         : stop_why ? FGW_CANVAS_STOP : FGW_CANVAS_SKIP;
}

// The reason for a window without generated frames on screen. noted: the hooks noted a decision in the window.
static inline uint32_t fgs_window_why(uint32_t last_why, int flips_moved, int noted)
{
    if (!flips_moved) return FGW_NO_FLIPS;
    if (!noted) return FGW_NATIVE_PATH;
    return last_why ? last_why : FGW_NOT_SHOWN;
}

// The LATENCY "FG" token: "on" with generated frames on screen; "off" when FG is not set up (the old test: framegen,
// not g_fg_off, format, buffers, no inert reason); set up but nothing shown: "paused (<reason>)".
static inline const char *fgs_status(char *b, size_t n, int set_up, uint32_t mids_shown, uint32_t why)
{
    if (mids_shown) return "on";
    if (!set_up) return "off";
    snprintf(b, n, "paused (%s)", fgs_why_name(why));
    return b;
}

// One step per window: 1 when a FGSTATE line is due (generating <-> not generating). The first line comes with the
// first window that generates, so a session that never generates writes none (its inert / refusal lines say why).
typedef struct { int on, seen_on; uint32_t n; } FgsTrack;
static inline int fgs_step(FgsTrack *t, int on)
{
    if (on == t->on || (!on && !t->seen_on)) return 0;
    t->on = on;
    if (on) t->seen_on = 1;
    t->n++;
    return 1;
}
