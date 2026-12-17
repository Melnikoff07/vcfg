// AUTOPILOT (dev builds only, VCFG_DEV_REMOTE): drives a game from boot to gameplay for the L3 test stand by tapping
// Cross, and Options once when the game state stalls. No console API here: compiled into main.c (the IO thread calls
// ap_step twice a second) and, unchanged, into tools/tests/test_autopilot.py.
//
// Inputs: ms since the 'auto' command, the game-state class of the remote detector (0 unknown, 1 stalled < 10 fps,
// 2 about 24 fps, 3 about 30 fps, 4 about 60 fps), whether generated frames are on screen (FGSTATE on; not used by the verdict), and ms since
// the class last changed. Output: the button to tap now (the caller holds it for AP_PRESS_MS) and the state.
// Gameplay: class 3 or 4 held for AP_GAMEPLAY_HOLD_MS, whatever the FG state (a native 60 fps title runs with FG off by
// design; fg_on is kept for the caller's log); a shorter 30/60 fps stretch (a cutscene) is not. No tap after it.
#pragma once
#include <stdint.h>

#define AP_TAP_EVERY_MS     2000u
#define AP_PRESS_MS         100u
#define AP_STUCK_MS         30000u
#define AP_GAMEPLAY_HOLD_MS 20000u
#define AP_GIVEUP_MS        300000u
#define AP_PAD_CROSS        0x4000u   /* ScePadData buttons: PAD_CROSS / PAD_OPTIONS in main.c */
#define AP_PAD_OPTIONS      0x0008u

enum { AP_BTN_NONE = 0, AP_BTN_CROSS, AP_BTN_OPTIONS };
enum { AP_RUNNING = 0, AP_GAMEPLAY, AP_GIVEUP };

typedef struct { uint32_t last_tap_ms, taps; uint8_t tapped, stuck_done, state; } ApState;
typedef struct { uint32_t btn, state; } ApOut;

// Options takes the place of one Cross tap, once per stall (a class change re-arms it).
static inline ApOut ap_step(ApState *s, uint32_t el_ms, uint32_t cls, int fg_on, uint32_t since_change_ms)
{
    (void)fg_on;
    ApOut o = { AP_BTN_NONE, s->state };
    if (s->state != AP_RUNNING) return o;
    if ((cls == 3u || cls == 4u) && since_change_ms >= AP_GAMEPLAY_HOLD_MS) {
        s->state = AP_GAMEPLAY;
        o.state = s->state;
        return o;
    }
    if (el_ms >= AP_GIVEUP_MS) {
        s->state = AP_GIVEUP;
        o.state = s->state;
        return o;
    }
    if (since_change_ms < AP_STUCK_MS) s->stuck_done = 0;
    if (s->tapped && el_ms - s->last_tap_ms < AP_TAP_EVERY_MS) return o;
    if (since_change_ms >= AP_STUCK_MS && !s->stuck_done) {
        s->stuck_done = 1;
        o.btn = AP_BTN_OPTIONS;
    } else o.btn = AP_BTN_CROSS;
    s->last_tap_ms = el_ms;
    s->tapped = 1;
    s->taps++;
    return o;
}

// 'tap' lines: the first 20, then every 30th
static inline int ap_tap_logged(uint32_t taps) { return taps <= 20u || taps % 30u == 0u; }
