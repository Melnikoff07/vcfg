#!/usr/bin/env python3
"""FORCEFG (main.c "forcefg core", force_fg in config-<CUSA>.ini, the "Force FG" menu row), compiled on the host.

force_fg = 1: frame generation also on a game that runs a stable native 60. The game is paced to 30 by the player's
fps_lock = 30 path and FG generates up to 60; the native-60 decisions leave FG on; the safety exits still win.

1. parse / save: the real cfg_defaults + parse_ini_file_ex (default 0, 0/1, title over global), and the save line of
   cfg_save_game_ini read back by the parser.
2. fg60: a native 60 fps game with FG set up LEAVEs without force_fg; with it fg60 never HOLDs or LEAVEs; with FG
   turned off by a safety exit (fg_off) the override is gone and fg60 LEAVEs again.
3. safety: early_crashes >= 2 in adapt-<CUSA>.ini (framegen = 0) ends the override and leaves the lock alone.
4. lock: force_fg maps the lock to 30 (auto / 30 / 60) and keeps 20; nothing without FG.
5. menu: the Force FG row only with framegen on (classic and canvas); status texts say FG is forced.
6. blocks (review M3 / L3), run on main.c's own fg_forced / forcefg_sync / menu_adjust_row, the frame-120 auto-detect
   block of tick and its want_fg / nothing-injected pace_hz(30) condition: with NO MBUF, an INERT reason (CANVAS LOWMEM),
   the governor's OFF verdict, pro_try_tripped or framegen 0 force_fg behaves as if off (native 60 stays 60, no 30
   pacing); a block that appears after the lock was set gives the player's lock and route back and takes the native 60;
   Force FG Off in the menu does the same, and the save writes the player's lock.
   Review fixes: the governor's OFF verdict is latched (no 30+FG / native 60 / 30+FG flapping when canvas_live.h clears
   it), until force_fg is turned off; a native 60 fg60 saw while forced is taken as fg60's LEAVE when the force ends;
   a block that ends the force with the menu open gives the menu the lock back; a 30 the player sets by hand while
   forced (menu, config) survives the end; the tick never waits for g_ff_spin (the next window syncs).
   Round 3: the native 60 fg60 saw while forced is a shadow of fg60's own state machine (START 48 smoothed, 10 raw
   windows >= 53, > 75 fps no rate), read only while the force is applied; the tick does not write the menu copy.
7. static: each native-60 site of tick is gated (the late60 strike-write failure is not), the ladder's native_60fps
   steps still need g_detected_60fps, the safety lines of cfg_apply_live come first, plugin_load takes the player's
   lock path, the FORCEFG log line, the menu row, the launcher keeps force_fg = 1.
"""
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "forcefg"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
LMAIN = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
fails = []


def check(cond, what):
    if not cond:
        fails.append(what)
        print("FAIL:", what)


def function(name):
    start = re.search(r"^static [^\n]+\b" + name + r"\([^\n]*\)\n\{", MAIN_C, re.M).start()
    end, depth = MAIN_C.index("{", start) + 1, 1
    while depth:
        depth += (MAIN_C[end] == "{") - (MAIN_C[end] == "}")
        end += 1
    return MAIN_C[start:end]


def between(a, b):
    i = MAIN_C.index(a)
    return MAIN_C[i:MAIN_C.index(b, i) + len(b)]


def save_line():
    """cfg_save_game_ini's force_fg line, writing into a buffer instead of the file."""
    m = re.search(r'^\s*fprintf\(f, ("force_fg = %d\\n"), c\.force_fg\);$', function("cfg_save_game_ini"), re.M)
    check(m is not None, "save: cfg_save_game_ini writes force_fg = %d")
    fmt = m.group(1) if m else '"?"'
    return f"static void save_force_fg(char *b, size_t cap, fg_config_t c) {{ size_t k = strlen(b); snprintf(b + k, cap - k, {fmt}, c.force_fg); }}\n"


STRUCT = re.search(r"typedef struct \{.*?\} fg_config_t;", MAIN_C, re.S)[0]
FAMILIES = (ROOT / "overlay" / "title_families.h").read_text(encoding="utf-8").replace("#pragma once", "")

PROG = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "menu_combo.h"
#include "ini_kv.h"
#include "opt_status.h"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
""" + FAMILIES + r"""
static int g_known_game = 1, g_detected_60fps, g_tile_override = -1, g_tile_sweep, g_t6_bit_override = -1, g_adapt_early_crashes, g_adapt_audio_fix_off, g_adapt_oom_adapt, g_adapt_oom_fg_off, g_adapt_oom_safe_prev;
static int adapt_fg_forced_off(void) { return g_adapt_early_crashes >= 2 || g_adapt_oom_fg_off; }   /* main.c */
static int g_is_neo = 0;
static char g_title_id[16] = "CUSA00265";
static char g_family_id[16] = "CUSA00265";
static void tile_load(int idx) { (void)idx; }
static const char *input;
static int sceKernelOpen(const char *p, int f, int m) { (void)p; (void)f; (void)m; return input ? 1 : -1; }
static long sceKernelRead(int fd, void *p, size_t n) { (void)fd; size_t k = strlen(input); if (k > n) k = n; memcpy(p, input, k); return (long)k; }
static int sceKernelClose(int fd) { (void)fd; return 0; }
@STRUCT@
@FUNCS@
@SAVE@
@FG60@
@STUBS@
@FORCEFG@
static forcefg_t g_ff;
static char g_ff_spin;
@F60DECL@
@FFRT@
/* tick's 0.5 s window: forcefg_sync, then the frame-120 auto-detect block of tick (main.c text) */
static int frame120(double rfps, uint32_t n)
{
    uint32_t sm_rfps = (uint32_t)(rfps * 10.0 + 0.5);
    forcefg_sync();
@DETECT@
    return g_detected_60fps;
}
/* the nothing-injected path of the flip hook: want_fg and its 30 fps pacing condition (main.c text) */
static int paced30(void)
{
    @WANT@
    return @PACE@;
}
/* cfg_apply_live's tail (static check below) */
static void apply(fg_config_t c) { g_cfg = c; g_fg_off = !c.framegen; forcefg_sync_ex(c.fps_lock, -1, 1); }
/* the pad menu: an edit copy with the player's lock (menu open and after each apply), a row changed, applied */
static fg_config_t menu_open(void) { fg_config_t e = g_cfg; e.fps_lock = forcefg_player_lock(); return e; }
/* tick's fg60 shadow call for k windows at the same rates; returns g_forcefg_seen */
static uint32_t fg60_seen_run(int base, uint32_t sm10, uint32_t raw10, int k)
{
    for (int i = 0; i < k; i++) forcefg_fg60_seen(base, sm10, raw10, sm10 / 10.0, 300u + (uint32_t)i);
    return g_forcefg_seen;
}
static void menu_row(fg_config_t *e, int row) { menu_adjust_row(e, row, 1); apply(*e); e->fps_lock = forcefg_player_lock(); }
static int saved_lock(void) { fg_config_t c = g_cfg; @SAVELOCK@ return c.fps_lock; }
/* a boot with force_fg = 1, FG on, the player's lock and route, mbuf state and inert reason at the config read */
static void boot(int lock, int route, int mbuf, const char *inert)
{
    memset(&g_ff, 0, sizeof(g_ff)); g_forcefg_seen = 0; g_detected_60fps = 0; g_fg_off = 0; g_mbuf_state = mbuf;
    g_fg60_left = 0; g_late60_30_wins = 3; g_fg60_hold = 0; g_menu_open = 0; g_ff_spin = 0; memset(&g_ff_f60, 0, sizeof(g_ff_f60));
    strcpy(g_inert_reason, inert); cv_gov_off_all = 0; g_pro_try_tripped = 0; g_is_neo = 0; g_auto_route = route;
    fg_config_t c; cfg_defaults(&c); c.framegen = 1; c.force_fg = 1; c.fps_lock = lock;
    apply(c);
}
/* tick's fg60 call for one window sequence: returns the first LEAVE window (-1 none), counts HOLDs */
static int fg60_run(const uint32_t *w, int n, int force_fg, int fg_off, int *holds)
{
    fg60_t s; memset(&s, 0, sizeof(s));
    *holds = 0;
    for (int i = 0; i < n; i++) {
        int setup = forcefg_fg60_setup(1, forcefg_active(force_fg, fg_off));   /* FG set up on the canvas */
        int a = fg60_step(&s, setup, w[i], w[i]);
        if (a == FG60_HOLD) (*holds)++;
        if (a == FG60_LEAVE) return i;
    }
    return -1;
}
static void fg_on(OptState *s) { memset(s, 0, sizeof(*s)); s->framegen = 1; s->fps_lock = 30; s->started = 1; s->fg_path = 1; s->mode8 = 1; }
int main(void)
{
    fg_config_t c;
    /* 1. parse / save */
    cfg_defaults(&c); ASSERT(c.force_fg == 0);
    input = "[bb_probe]\nframegen = 1\nforce_fg = 1\n"; ASSERT(parse_ini_file("title", &c, 0)); ASSERT(c.force_fg == 1);
    input = "force_fg=0\n"; parse_ini_file("title", &c, 0); ASSERT(c.force_fg == 0);
    input = "force_fg=7\r\n"; parse_ini_file("title", &c, 0); ASSERT(c.force_fg == 1);
    input = "preset=0\n"; parse_ini_file("title", &c, 0); ASSERT(c.force_fg == 1);   /* a file without the key keeps it */
    for (int v = 0; v < 2; v++) {
        fg_config_t w; cfg_defaults(&w); w.force_fg = v;
        char buf[256] = "[bb_probe]\n; per-game profile for CUSA00265 (saved from L3+R3 menu)\nframegen = 1\n";
        save_force_fg(buf, sizeof(buf), w);
        fg_config_t r; cfg_defaults(&r); r.force_fg = !v;
        input = buf; parse_ini_file("title", &r, 0);
        ASSERT(r.force_fg == v);
    }
    printf("1 parse/save: default 0, force_fg = 0/1 read, kept without the key, the save line reads back\n");

    /* 2. fg60 on a native 60 fps game with FG set up: 59.9 fps windows */
    uint32_t w60[40]; for (int i = 0; i < 40; i++) w60[i] = 599u;
    int holds;
    ASSERT(fg60_run(w60, 40, 0, 0, &holds) == FG60_WINS - 1 && holds > 0);
    ASSERT(fg60_run(w60, 40, 1, 0, &holds) == -1 && holds == 0);
    ASSERT(fg60_run(w60, 40, 1, 1, &holds) == FG60_WINS - 1);   /* FG off by a safety exit: no override */
    printf("2 fg60: native 60 LEAVEs without force_fg; with it no HOLD, no LEAVE; FG off -> LEAVE again\n");

    /* 3. safety: early_crashes >= 2 (adapt file) turns FG off and so the override */
    cfg_defaults(&c);
    input = "framegen=1\nforce_fg=1\nfps_lock=60\n"; parse_ini_file("title", &c, 0);
    ASSERT(forcefg_active(c.force_fg, !c.framegen) && forcefg_lock(c.force_fg, c.framegen, c.fps_lock) == 30);
    input = "adapt_ver=237\nearly_crashes=2\n"; parse_ini_file_ex("adapt", &c, 0, 1);
    ASSERT(c.framegen == 0 && g_adapt_early_crashes == 2 && c.force_fg == 1);
    ASSERT(!forcefg_active(c.force_fg, !c.framegen) && forcefg_lock(c.force_fg, c.framegen, c.fps_lock) == 60);
    cfg_defaults(&c); input = "framegen=1\nforce_fg=1\n"; parse_ini_file("title", &c, 0);
    input = "adapt_ver=237\nearly_crashes=1\n"; parse_ini_file_ex("adapt", &c, 0, 1);
    ASSERT(c.framegen == 1 && forcefg_active(c.force_fg, !c.framegen));
    printf("3 safety: early_crashes=2 -> framegen 0, override off, lock untouched; early_crashes=1 keeps it\n");

    /* 4. lock */
    ASSERT(forcefg_lock(1, 1, 0) == 30 && forcefg_lock(1, 1, 30) == 30 && forcefg_lock(1, 1, 60) == 30);
    ASSERT(forcefg_lock(1, 1, 20) == 20 && forcefg_lock(0, 1, 60) == 60 && forcefg_lock(0, 1, 0) == 0 && forcefg_lock(1, 0, 60) == 60);
    printf("4 lock: auto/30/60 -> 30, 20 stays, nothing without force_fg or FG\n");

    /* 5. menu */
    int ids[OPT_ROW_N];
    ASSERT(opt_row_visible(OPT_ROW_FORCE, 1, 0, 30) && !opt_row_visible(OPT_ROW_FORCE, 0, 0, 30));
    ASSERT(opt_menu_index_of(ids, opt_menu_rows(1, 0, 30, ids), OPT_ROW_FORCE) == OPT_ROW_FORCE);
    ASSERT(opt_menu_index_of(ids, opt_menu_rows(0, 0, 30, ids), OPT_ROW_FORCE) < 0);
    ASSERT(opt_menu_index_of(ids, opt_menu_rows_cv(1, 0, 30, 1, ids), OPT_ROW_FORCE) >= 0);
    ASSERT(opt_menu_index_of(ids, opt_menu_rows_cv(0, 0, 30, 1, ids), OPT_ROW_FORCE) < 0);
    ASSERT(opt_menu_index_of(ids, opt_menu_rows(1, 0, 20, ids), OPT_ROW_FORCE) >= 0);
    OptState s; char d[64], line[400];
    fg_on(&s); ASSERT(opt_force(&s).st == OPT_OFF && strcmp(opt_fg(&s).why, "") == 0);
    opt_format(line, sizeof(line), &s); ASSERT(!strstr(line, "force_fg"));
    fg_on(&s); s.force_fg = 1; ASSERT(opt_force(&s).st == OPT_ACTIVE && strcmp(opt_force(&s).why, "fg forced") == 0);
    s.forced60 = 1;
    ASSERT(opt_force(&s).st == OPT_ACTIVE && strcmp(opt_force(&s).why, "60 fps game: fg forced") == 0);
    ASSERT(opt_fg(&s).st == OPT_ACTIVE && strcmp(opt_fg(&s).why, "forced on 60 fps game") == 0);
    ASSERT(opt_row_detail(d, sizeof(d), OPT_ROW_FORCE, opt_row_stat(&s, OPT_ROW_FORCE)) && strcmp(d, "FORCE FG: 60 fps game: fg forced") == 0 && strlen(d) <= 38);
    ASSERT(opt_row_detail(d, sizeof(d), OPT_ROW_FG, opt_row_stat(&s, OPT_ROW_FG)) && strcmp(d, "FG: forced on 60 fps game") == 0);
    opt_format(line, sizeof(line), &s);
    ASSERT(strstr(line, "framegen=on(active: forced on 60 fps game)") && strstr(line, "force_fg=on(active: 60 fps game: fg forced)"));
    s.framegen = 0; ASSERT(opt_force(&s).st == OPT_INERT && strcmp(opt_force(&s).why, "fg off") == 0);
    fg_on(&s); s.force_fg = 1; s.started = 0; ASSERT(opt_force(&s).st == OPT_READY);
    OptState a, b; fg_on(&a); a.force_fg = 1; b = a; b.framegen = 0; ASSERT(opt_changes(line, sizeof(line), &a, &b) && strstr(line, "force_fg active->inert"));
    printf("5 menu: Force FG row only with FG on (classic, canvas); \"%s\"; status says forced\n", d);

    /* 6. blocks. M3: NO MBUF from the start: no force, the native 60 is detected, no 30 fps pacing */
    boot(0, 1, -1, "");
    ASSERT(!g_ff.on && g_cfg.fps_lock == 0 && g_auto_route == 1 && !fg_forced());
    ASSERT(frame120(59.9, 100) == 1 && strcmp(g_inert_reason, "60FPS NATIVE (FG OFF)") == 0 && !paced30());
    boot(0, 1, 0, "INERT: NO MBUF (2)");
    ASSERT(!g_ff.on && g_cfg.fps_lock == 0 && frame120(59.9, 100) == 1 && !paced30());
    /* without a block: forced, the native 60 overridden, FG paced to 30 (the feature itself) */
    boot(0, 1, 0, "");
    ASSERT(g_ff.on && g_cfg.fps_lock == 30 && g_auto_route == 0 && frame120(59.9, 100) == 0 && g_forcefg_seen == 1u && paced30());
    /* M3: CANVAS LOWMEM at frame 120, after the lock was set: lock and route back, the native 60 taken, no 30 pacing */
    strcpy(g_inert_reason, "INERT: SAFE CANVAS LOWMEM");
    ASSERT(frame120(59.9, 140) == 1 && !g_ff.on && g_cfg.fps_lock == 0 && g_auto_route == 1 && !paced30());
    ASSERT(strcmp(g_inert_reason, "INERT: SAFE CANVAS LOWMEM") == 0 && g_forcefg_seen == 0u && saved_lock() == 0);
    /* NO MBUF later (mbuf -1), the governor's OFF verdict, pro_try_tripped, crash counter (framegen 0) */
    for (int k = 0; k < 4; k++) {
        boot(60, 0, 0, ""); ASSERT(g_ff.on && g_cfg.fps_lock == 30 && frame120(60.0, 110) == 0 && paced30());
        if (k == 0) g_mbuf_state = -1;
        if (k == 1) cv_gov_off_all = 1u;
        if (k == 2) { g_is_neo = 1; g_pro_try_tripped = 1; }
        if (k == 3) { fg_config_t c = menu_open(); c.framegen = 0; apply(c); }   /* a config: the player's lock */
        frame120(60.0, 400);
        ASSERT(!g_ff.on && g_cfg.fps_lock == 60 && g_auto_route == 0 && g_detected_60fps == 1 && !paced30());
    }
    /* a block that clears (hibernation gave the buffers back): the force comes back on the player's lock */
    boot(0, 1, -1, ""); ASSERT(!g_ff.on); g_mbuf_state = 1; frame120(30.0, 500);
    ASSERT(g_ff.on && g_cfg.fps_lock == 30 && g_ff.lock == 0 && g_ff.route == 1);
    boot(20, 1, 1, ""); ASSERT(g_ff.on && g_cfg.fps_lock == 20);   /* 20 stays 20 */
    printf("6a blocks: NO MBUF / INERT / governor OFF / pro_try / framegen 0 -> force off, native 60 stays 60, lock and route back\n");

    /* L3: Force FG Off in the menu gives the lock and route back and takes the native 60; the save keeps the player's */
    boot(0, 1, 0, ""); ASSERT(frame120(59.9, 100) == 0 && paced30() && saved_lock() == 0);
    fg_config_t e = menu_open(); ASSERT(g_cfg.fps_lock == 30 && e.fps_lock == 0);   /* the menu shows the player's lock */
    menu_adjust_row(&e, OPT_ROW_FORCE, 1); ASSERT(e.force_fg == 0 && e.fps_lock == 0);
    apply(e); e.fps_lock = forcefg_player_lock();
    ASSERT(!g_ff.on && g_cfg.fps_lock == 0 && e.fps_lock == 0 && g_auto_route == 1 && g_detected_60fps == 1 && !paced30() && saved_lock() == 0);
    menu_row(&e, OPT_ROW_FORCE);   /* on again: the 30 lock path */
    ASSERT(g_ff.on && g_cfg.fps_lock == 30 && e.fps_lock == 0 && g_auto_route == 0 && g_ff.lock == 0 && saved_lock() == 0);
    e.fps_lock = 60; apply(e); e.fps_lock = forcefg_player_lock();   /* the lock row while forced: the player's 60 under it */
    ASSERT(g_cfg.fps_lock == 30 && g_ff.lock == 60 && e.fps_lock == 60 && saved_lock() == 60);
    fg_config_t h; cfg_defaults(&h); h.framegen = 1; h.force_fg = 1; h.fps_lock = 0; apply(h);   /* hot-reload */
    ASSERT(g_cfg.fps_lock == 30 && g_ff.lock == 0);
    e = menu_open(); menu_adjust_row(&e, OPT_ROW_FORCE, 1); apply(e);
    ASSERT(!g_ff.on && g_cfg.fps_lock == 0 && g_auto_route == 1);
    printf("6b menu: Force FG Off -> lock and route back, native 60 taken, the save writes the player's lock\n");

    /* 7. review fix 1: the governor's OFF verdict ends the force for the session. canvas_live.h clears cv_gov_off_all
       when the game's rate class flips; the force must not come back (30+FG / native 60 / 30+FG flapping) */
    boot(60, 0, 0, ""); ASSERT(g_ff.on && frame120(60.0, 110) == 0);
    cv_gov_off_all = 1u; frame120(60.0, 400);
    ASSERT(!g_ff.on && g_ff.gov_end && g_cfg.fps_lock == 60 && g_detected_60fps == 1);
    cv_gov_off_all = 0u;
    for (int k = 0; k < 4; k++) { frame120(k & 1 ? 30.0 : 60.0, 500 + k); ASSERT(!g_ff.on && !fg_forced() && g_cfg.fps_lock == 60 && !paced30()); }
    fg_config_t h2 = g_cfg; apply(h2); ASSERT(!g_ff.on && g_ff.gov_end);   /* a hot-reload with force_fg = 1 keeps it */
    e = menu_open(); menu_row(&e, OPT_ROW_FORCE); ASSERT(!g_ff.on && !g_ff.gov_end && e.force_fg == 0);   /* Force FG Off */
    menu_row(&e, OPT_ROW_FORCE); ASSERT(g_ff.on && g_cfg.fps_lock == 30 && g_ff.lock == 60);   /* explicit re-enable */
    boot(60, 0, 0, ""); cv_gov_off_all = 1u; frame120(60.0, 400); memset(&g_ff, 0, sizeof(g_ff)); cv_gov_off_all = 0u;
    frame120(30.0, 500); ASSERT(g_ff.on && g_cfg.fps_lock == 30);   /* plugin loaded again: a new session */
    printf("7 governor OFF: force off for the session, cleared verdict does not re-arm it; Force FG Off/On or a reload does\n");

    /* 8. review fix 2: fg60 would have left FG for native 60 while forced: recorded, taken as fg60's LEAVE at the end.
       Round 3 (L1): a shadow of fg60's own state machine decides, not one window: START at 48 smoothed, then 10 raw
       windows >= 53; > 75 fps is no frame rate (fg60_step) */
    boot(60, 0, 1, ""); ASSERT(g_ff.on);
    ASSERT(fg60_seen_run(0, 599u, 599u, 20) == 0u);   /* fg60 not set up (no canvas, ...) */
    ASSERT(fg60_seen_run(1, 300u, 300u, 20) == 0u);   /* paced to 30: nothing seen */
    ASSERT(fg60_seen_run(1, 599u, 599u, 1) == 0u);    /* one 60 window: fg60 only HOLDs, no LEAVE */
    ASSERT(fg60_seen_run(1, 599u, 599u, 8) == 0u);    /* 9 windows: still HOLD */
    ASSERT(fg60_seen_run(1, 599u, 599u, 1) == 4u);    /* the 10th: fg60's LEAVE */
    g_fg60_hold = 1; e = menu_open(); menu_row(&e, OPT_ROW_FORCE);
    ASSERT(!g_ff.on && g_cfg.fps_lock == 60 && g_detected_60fps == 1 && g_fg60_left == 1 && g_late60_30_wins == 0 && g_fg60_hold == 0);
    ASSERT(strcmp(g_inert_reason, "60FPS NATIVE (FG OFF)") == 0 && g_forcefg_seen == 0u);
    boot(30, 0, 1, ""); ASSERT(fg60_seen_run(1, 599u, 599u, 12) == 0u);   /* the player's own 30 lock path: fg60 is off anyway */
    e = menu_open(); menu_row(&e, OPT_ROW_FORCE); ASSERT(g_detected_60fps == 0 && g_fg60_left == 0 && g_cfg.fps_lock == 30);
    /* a 30 fps game with an uncapped loading spin (754 fps): no frame rate, no native 60, FG back on Force FG Off */
    boot(60, 0, 1, ""); ASSERT(fg60_seen_run(1, 300u, 300u, 4) == 0u && fg60_seen_run(1, 754u, 754u, 12) == 0u);
    ASSERT(fg60_seen_run(1, 300u, 300u, 4) == 0u);
    e = menu_open(); menu_row(&e, OPT_ROW_FORCE); ASSERT(!g_ff.on && g_detected_60fps == 0 && g_cfg.fps_lock == 60);
    /* a 41-52 fps game: fg60 START (48 smoothed) then RESUME on a raw window < 53, never LEAVE: no ~46 fps without FG */
    boot(60, 0, 1, ""); ASSERT(fg60_seen_run(1, 500u, 500u, 20) == 0u && fg60_seen_run(1, 520u, 460u, 20) == 0u);
    e = menu_open(); menu_row(&e, OPT_ROW_FORCE); ASSERT(g_detected_60fps == 0);
    /* a dip under 53 restarts the 10 windows */
    boot(60, 0, 1, ""); ASSERT(fg60_seen_run(1, 599u, 599u, 9) == 0u && fg60_seen_run(1, 599u, 500u, 1) == 0u);
    ASSERT(fg60_seen_run(1, 599u, 599u, 9) == 0u && fg60_seen_run(1, 599u, 599u, 1) == 4u);
    /* the force not applied (g_ff.on 0, a stale player lock 60 / route in g_ff): nothing read, nothing seen */
    boot(60, 0, 1, ""); e = menu_open(); menu_row(&e, OPT_ROW_FORCE); ASSERT(!g_ff.on && g_ff.lock == 60);
    g_forcefg_seen = 0; ASSERT(fg60_seen_run(1, 599u, 599u, 12) == 0u);
    /* not forced in between (base 0): the shadow starts over */
    boot(60, 0, 1, ""); ASSERT(fg60_seen_run(1, 599u, 599u, 9) == 0u && fg60_seen_run(0, 599u, 599u, 1) == 0u);
    ASSERT(fg60_seen_run(1, 599u, 599u, 9) == 0u && fg60_seen_run(1, 599u, 599u, 1) == 4u);
    printf("8 fg60: a native 60 seen while forced -> fg60 LEAVE state when Force FG goes off (FG back after 8 s at 30)\n");

    /* 9. review fix 3: a block ends the force with the menu open: the menu's lock is the player's, so is the save.
       Round 3 (L2): the menu copy already has the player's lock (menu_open); the tick does not write it, so a Lock row
       the player pressed in the same moment is not overwritten */
    boot(0, 1, 0, ""); e = menu_open(); g_menu_edit = e; g_menu_open = 1; ASSERT(g_menu_edit.fps_lock == 0);
    strcpy(g_inert_reason, "INERT: SAFE CANVAS LOWMEM"); frame120(30.0, 300);
    ASSERT(!g_ff.on && g_cfg.fps_lock == 0 && g_menu_edit.fps_lock == 0);
    menu_adjust_row(&g_menu_edit, OPT_ROW_GV, 1); apply(g_menu_edit); ASSERT(g_cfg.fps_lock == 0 && saved_lock() == 0);
    boot(0, 1, 0, ""); e = menu_open(); g_menu_edit = e; g_menu_open = 1;
    menu_adjust_row(&g_menu_edit, OPT_ROW_LOCK, 1); ASSERT(g_menu_edit.fps_lock == 20);   /* Lock row pressed, not applied yet */
    strcpy(g_inert_reason, "INERT: SAFE CANVAS LOWMEM"); frame120(30.0, 300);
    ASSERT(!g_ff.on && g_cfg.fps_lock == 0 && g_menu_edit.fps_lock == 20);   /* the press survives the tick */
    apply(g_menu_edit); ASSERT(g_cfg.fps_lock == 20 && saved_lock() == 20);
    printf("9 menu open: a block ends the force -> the menu's lock is the player's, the tick leaves it, apply and save keep it\n");

    /* 10. review fix 4: a 30 the player sets by hand while forced survives the end (menu row, hot-reload) */
    boot(60, 0, 0, ""); e = menu_open(); ASSERT(e.fps_lock == 60);
    menu_row(&e, OPT_ROW_LOCK); ASSERT(e.fps_lock == 0 && g_ff.lock == 0 && g_cfg.fps_lock == 30);   /* 60 -> Auto */
    menu_row(&e, OPT_ROW_LOCK); menu_row(&e, OPT_ROW_LOCK); ASSERT(e.fps_lock == 30 && g_ff.lock == 30 && saved_lock() == 30);
    menu_row(&e, OPT_ROW_FORCE); ASSERT(!g_ff.on && g_cfg.fps_lock == 30 && e.fps_lock == 30 && saved_lock() == 30);
    boot(60, 0, 0, ""); fg_config_t h3 = g_cfg; h3.fps_lock = 30; apply(h3);   /* the file now says 30 */
    ASSERT(g_ff.on && g_ff.lock == 30); g_mbuf_state = -1; frame120(30.0, 300); ASSERT(!g_ff.on && g_cfg.fps_lock == 30);
    printf("10 lock: a 30 set by hand while forced (menu, config) is the player's after the force\n");

    /* 11. review fix 5: g_ff_spin held by another thread: the tick does not wait, the next window syncs */
    boot(60, 0, 0, ""); g_mbuf_state = -1; g_ff_spin = 1; forcefg_sync(); ASSERT(g_ff.on && g_cfg.fps_lock == 30);
    g_ff_spin = 0; forcefg_sync(); ASSERT(!g_ff.on && g_cfg.fps_lock == 60 && g_ff_spin == 0);
    printf("11 lock: the tick skips a held g_ff_spin, the next window ends the force\n");
    return 0;
}
"""


def compile_run(text: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "forcefg.c", OUT / "forcefg.bc"
    src.write_text(text, encoding="utf-8", newline="\n")
    r = subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                        "-I", str(SRC), "-I", str(ROOT / "overlay"), "-emit-llvm", "-c", str(src), "-o", str(bc)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-3000:])
        fails.append("compile failed")
        return ""
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        fails.append(f"host program exit {r.returncode}")
    return out


def static_checks() -> None:
    tick = function("tick")
    check(MAIN_C.count("g_detected_60fps = 1;") == 6, "static: 6 native-60 sites (a new one needs its force_fg decision)")
    check(MAIN_C.count("forcefg_sync_core(") == 2 and "&g_cfg.fps_lock, &g_auto_route);" in function("forcefg_sync_do"),
          "static: forcefg_sync_core only from forcefg_sync_do (under g_ff_spin)")
    # plugin_load must not reach lg() (stdio faults there): the sync itself logs nothing, the boot caller uses STAGE
    check("lg(" not in function("forcefg_sync_do") and "lg(" not in function("forcefg_sync_boot") and
          "STAGE(FORCEFG_ON_FMT" in function("forcefg_sync_boot") and "lg(FORCEFG_ON_FMT" in function("forcefg_sync_ex"),
          "static: forcefg_sync_do logs nothing; forcefg_sync_boot logs through STAGE, forcefg_sync_ex through lg")
    check(len(re.findall(r"\bg_ff\.(?:on|lock|route|applied|gov_end)\s*=[^=]", MAIN_C)) == 0, "static: g_ff written only by the core / atomics")
    check('if (fg_forced()) forcefg_note(1u, "frame-120 auto-detect", rfps, n);\n            else {\n                g_detected_60fps = 1;' in tick,
          "static: frame-120 auto-detect gated")
    check('if (fg_forced()) forcefg_note(2u, "late60 at 60 class", rfps, n);\n                else {\n                    g_detected_60fps = 1;' in tick,
          "static: late60 60-class gated")
    check("forcefg_fg60_seen(forced ? base : 0, sm_rfps, cur_rfps, rfps, n);" in tick,
          "static: fg60's shadow runs every window (reset when not forced), START smoothed, KEEP raw")
    check(tick.index("forcefg_fg60_seen(forced ? base : 0,") < tick.index("setup = forcefg_fg60_setup(setup, forced);"),
          "static: the shadow sees the set-up before forcefg_fg60_setup clears it")
    check("g_menu_edit" not in function("forcefg_sync_ex") and "g_menu_edit" not in function("forcefg_sync_do"), "static: the tick does not write the menu copy (round 3 L2)")
    seen = function("forcefg_fg60_seen")
    check("fg60_step(&g_ff_f60," in seen and "FG60_LEAVE" in seen and "FG60_START_X10" not in seen,
          "static: forcefg_fg60_seen is fg60_step's LEAVE, not one window over START")
    i, j = tick.find("setup = forcefg_fg60_setup(setup, forced);"), tick.find("fg60_step(&f60, setup, sm_rfps, cur_rfps)")
    check(0 <= i < j and MAIN_C.count("fg60_step(&f60,") == 1, "static: fg60 set-up gated before its only call (no LEAVE)")
    check("g_late60_test && n >= 60 && n <= INJECT_AFTER_FLIPS && !g_detected_60fps && !fg_forced()" in tick, "static: dev late60_test gated")
    sw = MAIN_C[MAIN_C.index("if (!late60_strike_write()) {"):]
    sw = sw[:sw.index("g_detected_60fps = 1;")]
    check("fg_forced" not in sw, "static: the late60 strike-write failure (safety) stays ungated")
    lad = function("ladder_finish_frame120")
    check("} else if (g_ladder_canvas_boot && g_adapt_early_crashes < 2 && g_detected_60fps &&" in lad and
          "} else if (g_detected_60fps) {" in lad, "static: the ladder's native_60fps steps need g_detected_60fps")
    live = function("cfg_apply_live")
    k = live.find("    g_cfg = *c;\n    g_fg_off = !c->framegen;\n    forcefg_sync_ex(c->fps_lock, -1, 1);")
    check(0 < k and live.rfind("slim.framegen = 0;") < k and "forcefg_lock" not in live,
          "static: cfg_apply_live syncs the force after the safety lines (the apply() of the host program)")
    check("force_fg=%d\\n" in live and "c->shallow_queue, c->force_fg);" in live, "static: config log line has force_fg")
    early = function("load_early_adapt_cfg")
    check("g_cfg.force_fg     = c.force_fg;" in early and early.rstrip().endswith("g_fg_off           = !c.framegen;\n    forcefg_sync_boot(c.fps_lock, -1);\n}"),
          "static: early copy syncs the force")
    check("c->force_fg       = 0;" in function("cfg_defaults"), "static: cfg_defaults")
    pl = MAIN_C[MAIN_C.index("g_auto_route = fp == FGP_AUTO && !g_cfg.manual_mode;"):][:300]
    check("forcefg_sync_boot(-1, g_auto_route);" in pl,
          "static: plugin_load keeps the player's route under the force")
    w = tick.index("forcefg_sync();")
    check(0 <= w < tick.index('forcefg_note(1u, "frame-120 auto-detect"'), "static: tick syncs the force before the frame-120 decision")
    pm = function("pad_menu_real")
    check(pm.count("cfg_apply_live(&g_menu_edit,") == 4 and
          pm.count("g_menu_edit.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30") == 5,
          "static: menu open and every menu apply give the menu the player's lock")
    check('lg("FORCEFG: native 60 seen (%s, %.1f fps, flip %u), FG kept on (force_fg=1)\\n", what, rfps, n);' in MAIN_C,
          "static: FORCEFG log line")
    check("#define MENU_NROWS 12" in MAIN_C, "static: MENU_NROWS")
    m = function("menu_adjust_row")
    check("case OPT_ROW_FORCE:" in m and "c->force_fg = !c->force_fg;" in m and not re.search(r"case \d+:", m), "static: menu row by enum")
    check('if (VIS(OPT_ROW_FORCE)) vov_row(&m, "Force FG", VOV_TOGGLE, c.force_fg, 0, "");' in MAIN_C, "static: menu draws the row")
    ss = LMAIN[LMAIN.index("static void save_settings(App *a)"):]
    ss = ss[:ss.index("\n}\n")]
    check('ff = ini_int((const char *)cb, "force_fg", 0) != 0;' in ss and '"force_fg=1\\n"' in ss, "static: launcher save keeps force_fg = 1")


STUBS = r"""
#define lg(...) ((void)0)
#define INJECT_AFTER_FLIPS 120
static int g_game_flip_rate;
static fg_config_t g_cfg;
static int g_fg_off, g_mbuf_state, g_auto_route, g_canvas_mode, g_ab_x_flag, g_fg60_hold, g_pro_try_tripped;
static uint32_t cv_gov_off_all, g_forcefg_seen;
static int g_menu_open, g_fg60_left, g_late60_30_wins;
static fg_config_t g_menu_edit;
static char g_inert_reason[32];
"""


def detect_block() -> str:
    """tick's frame-120 auto-detect decision, as in main.c"""
    tick = function("tick")
    i = tick.index("        if (n >= 60 && n <= INJECT_AFTER_FLIPS && sm_rfps >= 480u && sm_rfps <= 750u && !g_detected_60fps")
    j = tick.index('if (fg_forced()) forcefg_note(1u, "frame-120 auto-detect", rfps, n);', i)
    return tick[i:tick.index("\n        }\n", j) + 10]


def want_fg() -> str:
    m = re.search(r"int want_fg = \(!g_fg_off.*?;", MAIN_C, re.S)
    return m[0]


def pace_cond() -> str:
    m = re.search(r"else if \((g_cfg\.fps_lock == 30 && !g_detected_60fps && want_fg)\) pace_hz\(30\);", MAIN_C)
    check(m is not None, "nothing-injected pace_hz(30) condition found")
    return m[1] if m else "0"


def save_lock() -> str:
    line = "    c.fps_lock = forcefg_player_lock();   // FORCEFG: the player's lock, never the forced 30"
    check(line in function("cfg_save_game_ini"), "static: cfg_save_game_ini writes the player's lock under the force")
    return line.strip().split("//")[0]


def main() -> None:
    funcs = "\n".join(function(n) for n in ("fnv1a_bytes", "cfg_apply_title_defaults", "cfg_defaults", "parse_ini_file_ex", "parse_ini_file"))
    prog = (PROG.replace("@STRUCT@", STRUCT).replace("@FUNCS@", funcs).replace("@SAVE@", save_line())
            .replace("@FG60@", between("/* fg60 core", "/* end fg60 core */"))
            .replace("@FORCEFG@", between("/* forcefg core", "/* end forcefg core */"))
            .replace("@STUBS@", STUBS)
            .replace("@F60DECL@", next(ln for ln in MAIN_C.splitlines() if ln.startswith("static fg60_t g_ff_f60;")))
            .replace("@FFRT@", "\n".join(function(n) for n in ("fg_forced", "forcefg_note", "forcefg_sync_do", "forcefg_sync_ex", "forcefg_sync", "forcefg_player_lock", "forcefg_fg60_seen",
                                                    "menu_adjust_row")))
            .replace("@DETECT@", detect_block()).replace("@WANT@", want_fg()).replace("@PACE@", pace_cond())
            .replace("@SAVELOCK@", save_lock()))
    print(compile_run(prog), end="")
    static_checks()
    if fails:
        print("test_forcefg: FAILED:", "; ".join(fails))
        sys.exit(1)
    print("test_forcefg: OK")


if __name__ == "__main__":
    main()
