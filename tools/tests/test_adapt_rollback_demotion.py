#!/usr/bin/env python3
"""Regression tests: adaptive rollback loop, unsupported launcher titles, false classic demotion.

1. debug_hooks.h crash SELF-ADAPT:
   - CUSA13323 crashes at f:0 under shave_mode=0 (alloc_fail>0, BatchMap shave-straddle rf=0x80020016): the
     "never roll back to shave_mode=0" branch covers it through the CUSA11456 family (overlay/title_families.h).
   - CUSA10237 crashed 7 starts in a row oscillating shave 2 -> 0 -> 2: a shave_mode=2 start that failed with
     ENOMEM (g_dbg_alloc_fail > 0) keeps shave_mode=2 / reg_mode=2 (no shave2_failed), counts early_crashes and
     writes framegen = 0 at 2 consecutive failures. A non-ENOMEM shave-2 failure still rolls back.
   - ENOMEM-class only (reviewer item 4): a GAME OOM, or a crash within 10 s of a refused AllocDM stamped after the
     first flip (CUSA10237 20261206_123802: SIGILL 3.3 s after the refusal at f:242, flips=426). A refusal 20 s before
     the crash or before the first flip -> base rollback 2 -> 0/0, shave2_failed = 1. Every crash writer keeps the
     loaded early_crashes and framegen = 0 at >= 2 (as save_adapt_ini), the write clamped to abuf.
   Behavioural part: the real crash body + parse_ini_file_ex / load_adapt_ini compiled with the host C compiler
   (gcc / cc / clang on PATH; skipped with a message when none).
2. launcher/src/main.c k_sup: CUSA10237 and CUSA19035 carry testing = 1 (no plugin line, FG forced off); docs say so.
3. main.c plugin_load SS_DROP_CLASSIC: without crash-<title>.txt from the previous start (a user quit looks the
   same: CUSA02299 12-04) only scanout-<title>.early is dropped; classic_memo_write / np_strike_write only with it.
   A crash file older than the previous start's safe-<title>.boot marker is stale and is no evidence.
   A late ENOMEM crash under shave 2 keeps 2/2 and leaves early_crashes unchanged (no framegen = 0).
   scanout-<title>.miss (reviewer item 3): the first silent end of a reserved start drops .early and writes .miss; a
   second one in a row demotes (classic memo + .nopool) and removes .miss; also with safe state 2 (passive, m = 0).
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN_C = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
KV_H = (ROOT / "classic" / "source" / "ini_kv.h").read_text(encoding="utf-8")
HOOKS_H = (ROOT / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8")
LAUNCHER_C = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, f"start marker not found: {a}"
    e = src.find(b, s + len(a))
    assert e > s, f"end marker not found: {b}"
    return src[s:e]


def c_function(text: str, name: str) -> str:
    m = re.search(r"^static [^\n]+\b" + re.escape(name) + r"\([^\n]*\)\r?\n\{", text, re.M)
    assert m, f"function {name} not found"
    pos = text.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[m.start():end]


# ---------------------------------------------------------------- 1. static
def check_fix1_static() -> None:
    body = between(HOOKS_H, 'snprintf(apath, sizeof(apath), LOG_DIR "/adapt-%s.ini", g_title_id);',
                   '"=== END CRASH REPORT ===\\n"')
    first = body[:body.find("{")]
    assert 'vcfg_in_family(g_title_id, "CUSA11456")' in first, \
        "the CUSA11456 family (incl. CUSA13323) must take the never-roll-back-to-shave0 branch"
    gen = between(body, "int rollback_shave2 = 0;", "crash_write_both(")
    enomem = gen.find("g_cfg.shave_mode == 2 && g_dbg_alloc_fail > 0")
    rollback = gen.find("rollback_shave2 = 1;")
    assert 0 < enomem < rollback, "ENOMEM shave-2 case must be decided before the 2->0 rollback"
    blk = between(gen, "g_cfg.shave_mode == 2 && g_dbg_alloc_fail > 0", "} else if (g_cfg.shave_mode == 2)")
    assert "next_shave = 0" not in blk and "rollback_shave2 = 1" not in blk and "g_adapt_shave2_failed = 1" not in blk
    assert '"framegen = 0\\n"' in gen and "ec >= 2" in gen, "framegen = 0 after 2 consecutive ENOMEM failures"
    assert '"early_crashes = %d\\n' in gen, "consecutive-failure counter persisted (adapt file key early_crashes)"
    cond = between(gen, "g_cfg.shave_mode == 2 && g_dbg_alloc_fail > 0", ") {")
    assert "g_crash_game_oom ||" in cond and "GAME_OOM_KEEP2_WINDOW_US" in cond and "g_game_oom_flips > 0" in cond, \
        "keep-2 only for an ENOMEM-class crash"
    assert "g_game_oom_flips = " in between(HOOKS_H, "static inline void game_oom_stamp(", "\n}\n"), "refusal flips stamped"
    assert "char apath[64], abuf[384];" in HOOKS_H and body.count("if (an >= (int)sizeof(abuf)) an = (int)sizeof(abuf) - 1;") >= 2
    assert gen.count("adapt_ver = 234") == 1, "adapt file format unchanged"
    print("fix1 static: passed")


# ---------------------------------------------------------------- 1. behavioural
HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include "menu_combo.h"
#include "title_families.h"
#define LOG_DIR "/data/bb_probe"
#define INJECT_AFTER_FLIPS 120
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\nadapt=[%s]\n", __LINE__, #c, vfs_adapt); exit(1); } } while (0)
__STRUCT__
static char g_title_id[16] = "CUSA10237";
static fg_config_t g_cfg;
static int g_tile_override = -1, g_tile_sweep = 0, g_t6_bit_override = -1, g_ngame = 3, g_last_pace_pre = 0;
static volatile int g_adapt_shave2_failed = 0, g_adapt_early_crashes = 0, g_gv_cal_winner = -1, g_adapt_audio_fix_off = 0, g_adapt_oom_adapt = 0;
static volatile int g_adapt_oom_fg_off = 0, g_adapt_oom_safe_prev = 0;
static int g_safe_st_boot = 0;               /* safe state of this start (plugin_load) */
__HELPERS__
static size_t g_af_preshave_len = 0;
static uint64_t g_af_preshave_us = 0;
static uint32_t g_flips = 0, g_vo_submit_flips = 0, g_dbg_alloc_fail = 0;
static int g_crash_game_oom = 0;   /* debug_hooks.h GAME OOM classification (set before the block) */
#define GAME_OOM_KEEP2_WINDOW_US 10000000ull
static uint64_t us = 0, g_game_oom_us = 0;   /* crash time / last refusal to the game (sceKernelGetProcessTime) */
static uint32_t g_game_oom_flips = 0;        /* flips at that refusal */
static size_t g_game_oom_len = 0;
static int g_oom_adapt_on = 0;               /* OOMADAPT flag (/data/bb_probe/oom_adapt) */
static uint64_t g_oom_big_us = 0;            /* last refusal of 16 MB or more */
static volatile uint32_t g_oom_big_fail = 0; /* refusals of 16 MB or more this boot */
#define OOM_ADAPT_WINDOW_US 30000000ull
#define OOM_ADAPT_MIN_BIG_FAILS 8u
#define GAME_OOM_MIN_LEN 0x1000000u
static int g_safe_never = 0;                 /* safe state 2 (passive): refusals do not count for OOMADAPT */
static long g_shave_last_probe_s = -1, g_shave_last_probe_e = -1;   /* shave path probe record (AllocDM hook) */
static size_t g_shave_last_probe_len = 0;
static int g_shave_last_probe_tid = -1;
static int g_sig = 11;                       /* the crash signal sim_crash reports */
static uint64_t g_now_us = 0;
static uint64_t sceKernelGetProcessTime(void) { return g_now_us; }
/* save_adapt_ini (main.c) inputs */
static uint32_t g_last_adapt_sig = 0, g_mem_hibernate_count = 0, g_injects = 0;
static int g_game_idx_hi = 0, g_vout_fg_inited = 0, g_gv_cal_locked = 0;
static int sceKernelMkdir(const char *p, int m) { (void)p; (void)m; return 0; }
#define STAGE(...) ((void)0)
static void lg(const char *f, ...) { (void)f; }
/* CUSA10237 20261206_123802: last refused AllocDM 10.871 s at f:242, SIGILL at 14.175 s flips=426 */
static void cusa10237(void) { g_game_oom_us = 10871000; g_game_oom_flips = 242; us = 14175000; g_crash_game_oom = 0; }
static char vfs_adapt[1024], vfs_state[16];
static int sceKernelOpen(const char *p, int flags, int mode) {
    (void)mode;
    if (strstr(p, "adapt-")) { if (flags) vfs_adapt[0] = 0; else if (!vfs_adapt[0]) return -1; return 10; }
    if (strstr(p, ".state")) { if (flags) vfs_state[0] = 0; else if (!vfs_state[0]) return -1; return 13; }
    return -1;
}
static long sceKernelRead(int fd, void *b, size_t n) {
    const char *s = fd == 10 ? vfs_adapt : ""; size_t l = strlen(s); if (l > n) l = n; memcpy(b, s, l); return (long)l;
}
static long sceKernelWrite(int fd, const void *b, size_t n) {
    char *d = fd == 10 ? vfs_adapt : (fd == 13 ? vfs_state : NULL);
    size_t cap = fd == 10 ? sizeof(vfs_adapt) : sizeof(vfs_state);
    if (!d) return -1; if (n >= cap) n = cap - 1; memcpy(d, b, n); d[n] = 0; return (long)n;
}
static int sceKernelClose(int fd) { (void)fd; return 0; }
static int sceKernelUnlink(const char *p) { if (strstr(p, ".state")) vfs_state[0] = 0; return 0; }
static void crash_write_both(int a, int b, const char *f, ...) { (void)a; (void)b; (void)f; }
static int crash_resolve_third_party_mod(uintptr_t a, char *o, size_t n) { (void)a; (void)o; (void)n; return 0; }
__FUNCS__
__STAMP__
__SIGNAME__
__EXPIRE__
static void sim_crash(void) {
    int fd_c = -1, fd_b = -1, sig = g_sig; const void *uctx = NULL; uintptr_t si_addr = 0; (void)sig;
    __CRASH__
}
/* next start: load the adapt file into a default config (shave/reg 0, FG on) */
static void boot(void) {
    memset(&g_cfg, 0, sizeof(g_cfg)); g_cfg.framegen = 1; g_cfg.mode = 8; g_cfg.gv_conv = -1;
    g_adapt_shave2_failed = 0; g_adapt_early_crashes = 0; g_adapt_oom_adapt = 0; g_last_adapt_sig = 0;
    g_adapt_oom_fg_off = 0; g_adapt_oom_safe_prev = 0; g_oom_fg_off_expired = 0;
    load_adapt_ini(&g_cfg, NULL);
}
int main(void) {
    /* CUSA10237: shave 2 / reg 2, ENOMEM before frame 120 -> keep 2/2, no rollback, count 1 */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); ASSERT(g_cfg.shave_mode == 2 && g_cfg.reg_mode == 2 && g_cfg.framegen);
    cusa10237(); g_flips = 426; g_dbg_alloc_fail = 17; sim_crash();
    ASSERT(!strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "early_crashes = 1\n") && !strstr(vfs_adapt, "framegen"));
    boot(); ASSERT(g_cfg.shave_mode == 2 && g_cfg.reg_mode == 2 && g_cfg.framegen && !g_adapt_shave2_failed);
    /* late ENOMEM (healthy session, far past frame INJECT_AFTER_FLIPS + 600): keep 2/2, early_crashes unchanged */
    g_game_oom_us = 99000000; g_game_oom_flips = 4990; us = 100000000;
    g_flips = 5000; g_vo_submit_flips = 0; g_dbg_alloc_fail = 1; sim_crash();
    ASSERT(!strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n") && strstr(vfs_adapt, "reg_mode = 2\n"));
    ASSERT(strstr(vfs_adapt, "early_crashes = 1\n") && !strstr(vfs_adapt, "framegen") && g_adapt_early_crashes == 1);
    boot(); ASSERT(g_cfg.shave_mode == 2 && g_cfg.reg_mode == 2 && g_cfg.framegen && g_adapt_early_crashes == 1);
    /* a second late one does not reach framegen = 0 either */
    sim_crash(); ASSERT(strstr(vfs_adapt, "early_crashes = 1\n") && !strstr(vfs_adapt, "framegen"));
    boot(); ASSERT(g_cfg.framegen && g_adapt_early_crashes == 1);
    /* second ENOMEM in a row -> still 2/2, framegen = 0 */
    cusa10237(); g_flips = 426; g_dbg_alloc_fail = 17; sim_crash();
    ASSERT(!strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "early_crashes = 2\n") && strstr(vfs_adapt, "framegen = 0\n"));
    boot(); ASSERT(g_cfg.shave_mode == 2 && g_cfg.reg_mode == 2 && !g_cfg.framegen && g_adapt_early_crashes == 2);
    /* the third one does not oscillate either */
    sim_crash(); ASSERT(strstr(vfs_adapt, "early_crashes = 3\n")); boot(); ASSERT(g_cfg.shave_mode == 2 && !g_cfg.framegen);
    /* a late ENOMEM with early_crashes = 2 loaded keeps framegen = 0 (was dropped by the O_TRUNC rewrite) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nearly_crashes = 2\nframegen = 0\nshave_mode = 2\nreg_mode = 2\n");
    boot(); ASSERT(g_adapt_early_crashes == 2 && !g_cfg.framegen);
    g_game_oom_us = 99000000; g_game_oom_flips = 4990; us = 100000000; g_flips = 5000; sim_crash();
    ASSERT(strstr(vfs_adapt, "early_crashes = 2\n") && !strstr(vfs_adapt, "early_crashes = 3\n"));   /* late: unchanged */
    ASSERT(strstr(vfs_adapt, "framegen = 0\n")); boot(); ASSERT(!g_cfg.framegen);
    /* GAME OOM (crash handler classification) keeps 2/2 whatever the stamp */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_game_oom_us = 0; g_game_oom_flips = 0; us = 5000000; g_crash_game_oom = 1; g_flips = 300; g_dbg_alloc_fail = 1;
    sim_crash(); g_crash_game_oom = 0;
    ASSERT(!strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n") && strstr(vfs_adapt, "early_crashes = 1\n"));
    /* refusals not ENOMEM-class -> base rollback 2 -> 0/0, shave2_failed = 1, the loaded early_crashes kept */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nearly_crashes = 1\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_game_oom_us = 10000000; g_game_oom_flips = 242; us = 30000000; g_flips = 600; g_dbg_alloc_fail = 4;
    sim_crash();   /* the last refusal 20 s before the crash */
    ASSERT(strstr(vfs_adapt, "shave2_failed = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n") && strstr(vfs_adapt, "reg_mode = 0\n"));
    ASSERT(strstr(vfs_adapt, "early_crashes = 1\n") && !strstr(vfs_adapt, "framegen"));
    boot(); ASSERT(g_cfg.shave_mode == 0 && g_adapt_shave2_failed && g_adapt_early_crashes == 1);
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nearly_crashes = 2\nframegen = 0\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_game_oom_us = 1000000; g_game_oom_flips = 0; us = 3000000; g_flips = 50; g_dbg_alloc_fail = 2;
    sim_crash();   /* refused only during boot, before the first flip, 2 s before the crash */
    ASSERT(strstr(vfs_adapt, "shave2_failed = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    ASSERT(strstr(vfs_adapt, "early_crashes = 2\n") && strstr(vfs_adapt, "framegen = 0\n"));
    boot(); ASSERT(g_cfg.shave_mode == 0 && !g_cfg.framegen && g_adapt_early_crashes == 2);
    /* early FG crash (pace writer, shave 0, no refusal) keeps early_crashes / framegen = 0 */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nearly_crashes = 2\nframegen = 0\nshave2_failed = 1\n");
    boot(); g_flips = 200; g_dbg_alloc_fail = 0; g_cfg.gv_conv = 3; g_cfg.vout_path = 1; g_cfg.two_buffer = 1; sim_crash();
    ASSERT(strstr(vfs_adapt, "early FG crash") && strstr(vfs_adapt, "early_crashes = 2\n") && strstr(vfs_adapt, "framegen = 0\n"));
    ASSERT(strstr(vfs_adapt, "gv_conv = 3\n") && strstr(vfs_adapt, "pace_order = "));
    boot(); ASSERT(!g_cfg.framegen && g_adapt_early_crashes == 2 && g_adapt_shave2_failed);
    /* non-ENOMEM shave-2 failure before frame 120: rollback kept (shave2_failed = 1 -> shave 0) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_flips = 10; g_dbg_alloc_fail = 0; sim_crash();
    ASSERT(strstr(vfs_adapt, "shave2_failed = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    boot(); ASSERT(g_cfg.shave_mode == 0 && g_adapt_shave2_failed);
    /* OOMADAPT cases on a title without its own rule (CUSA10237 keeps the ENOMEM keep-2 rule, below) */
    snprintf(g_title_id, sizeof(g_title_id), "CUSA01967");
    /* OOMADAPT flag: a SIGSEGV 15 s after a 16 MB+ refusal (late, under shave 2) -> shave 0 (shave2_failed = 1) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 1; g_oom_big_us = 10000000; g_game_oom_us = 10000000; g_game_oom_flips = 2900;
    us = 25000000; g_flips = 3000; g_dbg_alloc_fail = 3; g_cfg.gv_conv = 2; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt") && strstr(vfs_adapt, "shave2_failed = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    ASSERT(!strstr(vfs_adapt, "framegen") && strstr(vfs_adapt, "gv_conv = 2\n"));
    boot(); ASSERT(g_cfg.shave_mode == 0 && g_cfg.framegen && g_adapt_shave2_failed);
    /* a second one on that rollback -> FG off as well, under oom_fg_off (early_crashes unchanged) */
    sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_fg_off = 1\noom_safe_prev = 0\n") && strstr(vfs_adapt, "framegen = 0\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    ASSERT(!strstr(vfs_adapt, "early_crashes") && strcmp(vfs_state, "2\n") == 0);
    boot(); ASSERT(g_cfg.shave_mode == 0 && !g_cfg.framegen && g_adapt_shave2_failed && g_adapt_oom_fg_off);
    /* a non-OOM rollback already set shave2_failed = 1 (no oom_adapt key): the first OOMADAPT crash is NOT the second */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave2_failed = 1\nshave_mode = 0\nreg_mode = 0\n");
    boot(); g_oom_adapt_on = 1; g_oom_big_us = 10000000; g_game_oom_us = 10000000; g_game_oom_flips = 2900;
    us = 25000000; g_flips = 3000; g_dbg_alloc_fail = 3; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && !strstr(vfs_adapt, "framegen") && !strstr(vfs_adapt, "early_crashes = 2"));
    boot(); ASSERT(g_adapt_oom_adapt == 1 && g_cfg.framegen);
    sim_crash();   /* the second OOMADAPT crash: FG off, oom_adapt kept */
    ASSERT(strstr(vfs_adapt, "framegen = 0\n") && strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "oom_fg_off = 1\n"));
    /* refusals below 16 MB never arm OOMADAPT (game_oom_stamp leaves g_oom_big_us 0) */
    g_oom_big_us = 0; g_now_us = 5000000;
    game_oom_stamp(0x800000u, 0);
    ASSERT(g_oom_big_us == 0 && g_game_oom_us == 5000000);
    game_oom_stamp(0x1000000u, 0);
    ASSERT(g_oom_big_us == 5000000);
    g_oom_big_us = 0;
    /* refusal 40 s before the crash: outside the window, the base rules decide */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_big_us = 10000000; us = 50000000; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt"));
    /* flag off: unchanged (late ENOMEM under shave 2 keeps 2/2) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 0; g_oom_big_us = 10000000; g_game_oom_us = 20000000; us = 25000000; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n"));
    /* beta19 field (default on): SIGILL 0.6 s after a 128 MB refusal (CUSA01967 2.36, alloc_fail=433 under shave 2) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 1; g_sig = 4; g_oom_big_us = 108700000; g_game_oom_us = 108700000; g_game_oom_flips = 3000;
    us = 109300000; g_flips = 3100; g_dbg_alloc_fail = 433; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave2_failed = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    boot(); ASSERT(g_cfg.shave_mode == 0 && g_cfg.framegen && g_adapt_oom_adapt == 1);
    /* SIGSEGV 17 min after the last big refusal, alloc_fail=577 of which 12 were 16 MB+ (CUSA01967): the big count
       arms it -> 2nd: FG off */
    g_sig = 11; us = 1007800000; g_dbg_alloc_fail = 577; g_oom_big_fail = 12; sim_crash();
    ASSERT(strstr(vfs_adapt, "framegen = 0\n") && strstr(vfs_adapt, "oom_fg_off = 1\n") && strcmp(vfs_state, "2\n") == 0);
    g_oom_big_fail = 0;
    /* SIGSEGV with no big refusal at all, alloc_fail=29 (CUSA10211 2.33, shave 0, never failed on 2): the base 0 -> 2
       step first (OOMADAPT would keep 0 and turn FG off on the next crash), OOMADAPT on the next OOM crash under 2 */
    snprintf(g_title_id, sizeof(g_title_id), "CUSA10211");
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\n");
    boot(); g_oom_big_us = 0; g_game_oom_us = 13000000; us = 13980000; g_flips = 300; g_dbg_alloc_fail = 29; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n"));
    ASSERT(!strstr(vfs_adapt, "framegen"));
    boot(); ASSERT(g_cfg.shave_mode == 2 && g_cfg.framegen && !g_adapt_shave2_failed && !g_adapt_oom_adapt);
    g_game_oom_us = 0; g_oom_big_fail = 8; sim_crash();   /* 8 refusals of 16 MB+, no ENOMEM-class stamp: OOMADAPT 2 -> 0 */
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave2_failed = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    ASSERT(!strstr(vfs_adapt, "framegen"));
    boot(); sim_crash();   /* the second OOMADAPT crash on that rollback: FG off */
    ASSERT(strstr(vfs_adapt, "framegen = 0\n") && strstr(vfs_adapt, "oom_adapt = 1\n"));
    /* shave 0 after a failed shave-2 start (no oom_adapt key): OOMADAPT still applies */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave2_failed = 1\n");
    boot(); g_game_oom_us = 13000000; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n") && !strstr(vfs_adapt, "framegen"));
    snprintf(g_title_id, sizeof(g_title_id), "CUSA01967");
    /* SIGBUS after 8 refusals of 16 MB+ (no window); 7 big ones: not OOMADAPT */
    g_oom_big_fail = 0;
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_sig = 10; g_dbg_alloc_fail = 8; g_oom_big_fail = 8; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n"));
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_dbg_alloc_fail = 7; g_oom_big_fail = 7; g_game_oom_us = 99000000; g_game_oom_flips = 4990; us = 100000000; g_flips = 5000; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && strstr(vfs_adapt, "shave_mode = 2\n"));   /* late ENOMEM keep-2 as before */
    /* SIGABRT (or SIGFPE) after 8+ refusals or in the window: never OOMADAPT */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_sig = 6; g_dbg_alloc_fail = 50; g_oom_big_fail = 50; g_oom_big_us = 95000000; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt"));
    /* flag file "0": SIGILL after 433 refusals -> the base rules (late ENOMEM under shave 2 keeps 2/2) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 0; g_sig = 4; g_dbg_alloc_fail = 433; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n"));
    /* a healthy session (600 flips past injection) drops oom_adapt from the file, as early_crashes; this boot keeps it */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave2_failed = 1\noom_adapt = 1\n");
    boot(); g_oom_adapt_on = 1; g_sig = 11; g_oom_big_us = 0; g_game_oom_us = 0;
    ASSERT(g_adapt_oom_adapt == 1);
    g_flips = 500; g_vo_submit_flips = 0; save_adapt_ini();   /* not yet healthy: kept */
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave2_failed = 1\n"));
    g_flips = 720; save_adapt_ini();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && strstr(vfs_adapt, "shave2_failed = 1\n") && g_adapt_oom_adapt == 1);
    /* the io thread reloads the config after each save (cfg_reload_from_disk -> apply_adapt_ini) and the next save
       reads the file again: the file has no key now, the boot latch stays */
    { fg_config_t rc; memset(&rc, 0, sizeof(rc)); rc.gv_conv = -1; apply_adapt_ini(&rc, NULL); }
    g_flips = 800; save_adapt_ini();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && g_adapt_oom_adapt == 1);
    /* a crash in that healthy session that is not an OOMADAPT one (flag off, late ENOMEM keep-2) rewrites the file:
       oom_adapt stays out of it, as save_adapt_ini left it; the latch is kept for this boot */
    {
        int on0 = g_oom_adapt_on, ec0 = g_adapt_early_crashes, s2f0 = g_adapt_shave2_failed;
        int sm0 = g_cfg.shave_mode, rm0 = g_cfg.reg_mode;
        uint32_t af0 = g_dbg_alloc_fail;
        g_cfg.shave_mode = 2; g_cfg.reg_mode = 2;
        g_oom_adapt_on = 0; g_game_oom_us = 900000000; g_game_oom_flips = 790; us = 901000000; g_dbg_alloc_fail = 1;
        vfs_adapt[0] = 0; sim_crash();
        ASSERT(strstr(vfs_adapt, "auto-generated") && !strstr(vfs_adapt, "oom_adapt") && g_adapt_oom_adapt == 1);
        g_cfg.shave_mode = sm0; g_cfg.reg_mode = rm0;
        g_oom_adapt_on = on0; g_adapt_early_crashes = ec0; g_adapt_shave2_failed = s2f0; g_dbg_alloc_fail = af0;
        g_game_oom_us = 0; g_game_oom_flips = 0;
    }
    /* an OOM crash later in that same session (CUSA01967: 17 min) is still the second one */
    us = 1007800000; g_flips = 30000; g_dbg_alloc_fail = 577; g_oom_big_fail = 12; sim_crash();
    ASSERT(strstr(vfs_adapt, "framegen = 0\n") && strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "oom_fg_off = 1\n"));
    /* healthy sessions in between: the next OOM crash is a first one again (shave 0, FG kept) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave2_failed = 1\noom_adapt = 1\n");
    boot(); g_flips = 720; save_adapt_ini();
    boot(); ASSERT(!g_adapt_oom_adapt && g_adapt_shave2_failed && g_cfg.framegen);
    g_flips = 30000; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave_mode = 0\n") && !strstr(vfs_adapt, "framegen"));
    /* size probes: 500 refusals below 16 MB, none of 16 MB+, then a SIGSEGV 5 s after the last one under shave 2:
       no OOMADAPT rollback (the ENOMEM keep-2 rule keeps 2/2) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 1; g_sig = 11; g_oom_big_us = 0; g_oom_big_fail = 0; g_flips = 900; g_now_us = 95000000;
    for (int i = 0; i < 500; i++) game_oom_stamp(0x10000u + (size_t)i * 0x1000u, 0);
    g_dbg_alloc_fail = 500; us = 100000000;
    ASSERT(g_oom_big_fail == 0 && g_oom_big_us == 0);
    sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n"));
    ASSERT(!strstr(vfs_adapt, "framegen"));
    game_oom_stamp(0x1000000u, 0); ASSERT(g_oom_big_fail == 1);
    /* 8 descending-size probes of 16 MB+ refused on purpose by the shave path (is_desc_probe), then a SIGSEGV 5 s after
       the last one under shave 2: not OOMADAPT refusals, no rollback (the ENOMEM keep-2 rule keeps 2/2) */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 1; g_sig = 11; g_oom_big_us = 0; g_oom_big_fail = 0; g_flips = 900; g_now_us = 95000000;
    for (int i = 0; i < 8; i++) game_oom_stamp(0x8000000u - (size_t)i * 0x800000u, 1);
    g_dbg_alloc_fail = 8; us = 100000000;
    ASSERT(g_oom_big_fail == 0 && g_oom_big_us == 0 && g_game_oom_len == 0x4800000u && g_game_oom_us == 95000000);
    sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n"));
    ASSERT(!strstr(vfs_adapt, "framegen"));
    /* passive start (safe state 2, as the FG-off start right after step 2): an 8-rung probe ladder of 16 MB+ refused
       to the game (the shave path does not run, desc_probe 0), then a SIGSEGV: no rollback */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 1; g_sig = 11; g_oom_big_us = 0; g_oom_big_fail = 0; g_flips = 900; g_now_us = 95000000;
    g_safe_never = 1;
    for (int i = 0; i < 8; i++) game_oom_stamp(0x8000000u - (size_t)i * 0x800000u, 0);
    g_safe_never = 0;
    g_dbg_alloc_fail = 8; us = 100000000;   /* 5 s after the last rung: inside the 30 s window, if it counted */
    ASSERT(g_oom_big_fail == 0 && g_oom_big_us == 0 && g_game_oom_len == 0x4800000u && g_game_oom_us == 95000000);
    sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && !strstr(vfs_adapt, "framegen"));
    /* the same with the oom_adapt key loaded (a 2nd OOMADAPT crash would turn FG off): still no rollback */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave2_failed = 1\nshave_mode = 0\nreg_mode = 0\noom_adapt = 1\n");
    boot(); g_oom_big_us = 0; g_oom_big_fail = 0; g_now_us = 95000000; g_safe_never = 1;
    for (int i = 0; i < 8; i++) game_oom_stamp(0x8000000u - (size_t)i * 0x800000u, 0);
    g_safe_never = 0; us = 400000000; sim_crash();
    ASSERT(g_oom_big_fail == 0 && !strstr(vfs_adapt, "framegen") && !strstr(vfs_adapt, "oom_fg_off"));
    /* own_alloc branch: the same 8-rung ladder refused while another thread holds g_own_alloc (oom_own_desc_probe), then
       a SIGSEGV minutes later: only the first rung counts, no OOMADAPT rollback */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_big_us = 0; g_oom_big_fail = 0; g_flips = 900; g_now_us = 95000000;
    g_oom_own_probe_tid = -1; g_oom_own_probe_len = 0; g_shave_last_probe_tid = -1; g_shave_last_probe_len = 0;
    for (int i = 0; i < 8; i++) {
        size_t l = 0x8000000u - (size_t)i * 0x800000u;
        game_oom_stamp(l, oom_own_desc_probe(77, 0, 0x120000000L, l));
    }
    g_dbg_alloc_fail = 8; us = 400000000; g_flips = 20000;   /* minutes later, outside the first rung's 30 s window */
    ASSERT(g_oom_big_fail == 1 && g_oom_big_us == 95000000 && g_game_oom_len == 0x4800000u);
    sim_crash();   /* only the generic shave-2 rollback (not ENOMEM-class), no OOMADAPT */
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "framegen") && strstr(vfs_adapt, "on boot/alloc crash"));
    /* own_alloc branch: a rung below the shave path's last refused probe is a probe too; another thread or range is not */
    g_oom_own_probe_tid = -1; g_shave_last_probe_tid = 5; g_shave_last_probe_s = 0; g_shave_last_probe_e = 0x120000000L;
    g_shave_last_probe_len = 0x8000000u;
    ASSERT(oom_own_desc_probe(5, 0, 0x120000000L, 0x4000000u) == 1);
    ASSERT(oom_own_desc_probe(6, 0, 0x120000000L, 0x2000000u) == 0);
    ASSERT(oom_own_desc_probe(6, 0, 0x100000000L, 0x1000000u) == 0);
    ASSERT(oom_own_desc_probe(6, 0, 0x100000000L, 0x2000000u) == 0);   /* larger: a new request, not a probe */
    g_oom_own_probe_tid = -1; g_oom_own_probe_len = 0; g_shave_last_probe_tid = -1; g_shave_last_probe_len = 0;
    /* step 2 expires: crash, crash, a clean start (720 flips, FG off), then FG is offered again */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n"); vfs_state[0] = 0;
    boot(); g_safe_st_boot = 1; g_oom_big_us = 10000000; g_oom_big_fail = 1; g_dbg_alloc_fail = 3; us = 25000000; g_flips = 3000;
    sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && !strstr(vfs_adapt, "oom_fg_off") && !strstr(vfs_adapt, "framegen") && !vfs_state[0]);
    boot(); ASSERT(g_cfg.shave_mode == 0 && g_cfg.framegen);
    sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_fg_off = 1\noom_safe_prev = 1\n") && strstr(vfs_adapt, "framegen = 0\n") && strcmp(vfs_state, "2\n") == 0);
    boot(); ASSERT(!g_cfg.framegen && g_adapt_oom_fg_off && g_adapt_oom_safe_prev == 1);
    g_safe_st_boot = 2;
    /* an early crash on the FG-off start (another writer) keeps the keys */
    g_oom_adapt_on = 0; g_oom_big_us = 0; g_oom_big_fail = 0; g_dbg_alloc_fail = 0; g_flips = 200; sim_crash();
    ASSERT(strstr(vfs_adapt, "early FG crash") && strstr(vfs_adapt, "oom_fg_off = 1\noom_safe_prev = 1\n"));
    boot(); ASSERT(!g_cfg.framegen && g_adapt_oom_fg_off);
    g_oom_adapt_on = 1;
    /* the clean start: nothing before 720 flips, then the verdict expires (with FG off, no save_adapt_ini) */
    oom_adapt_flip(INJECT_AFTER_FLIPS + 599);
    ASSERT(strstr(vfs_adapt, "oom_fg_off = 1\n") && g_adapt_oom_fg_off);
    oom_adapt_flip(INJECT_AFTER_FLIPS + 600);
    ASSERT(!strstr(vfs_adapt, "oom_fg_off") && !strstr(vfs_adapt, "oom_safe_prev") && !strstr(vfs_adapt, "framegen"));
    ASSERT(strstr(vfs_adapt, "oom_adapt = 1\n") && strstr(vfs_adapt, "shave2_failed = 1\n") && !g_adapt_oom_fg_off);
    ASSERT(strcmp(vfs_state, "1") == 0);   /* the safe state of the start that crashed */
    oom_adapt_flip(INJECT_AFTER_FLIPS + 600);   /* the other counter: once per boot */
    boot(); ASSERT(g_cfg.framegen && g_cfg.mode == 8 && !g_adapt_oom_fg_off && g_adapt_oom_adapt && g_cfg.shave_mode == 0);
    /* oom_adapt kept: the next OOM crash with FG on turns FG off again after one crash */
    g_safe_st_boot = 0; g_oom_big_us = 10000000; us = 25000000; g_flips = 3000; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_fg_off = 1\noom_safe_prev = 0\n") && strcmp(vfs_state, "2\n") == 0);
    boot(); oom_adapt_flip(INJECT_AFTER_FLIPS + 600);
    ASSERT(!vfs_state[0] && !strstr(vfs_adapt, "framegen"));   /* safe state 0: the file is removed */
    /* early_crashes >= 2 from another rule keeps its framegen = 0 through the expiry */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nearly_crashes = 2\nframegen = 0\nshave2_failed = 1\noom_adapt = 1\noom_fg_off = 1\noom_safe_prev = 0\n");
    boot(); oom_adapt_flip(INJECT_AFTER_FLIPS + 600);
    ASSERT(strstr(vfs_adapt, "framegen = 0\n") && strstr(vfs_adapt, "early_crashes = 2\n") && !strstr(vfs_adapt, "oom_fg_off"));
    boot(); ASSERT(!g_cfg.framegen);
    /* expiry, then a 2nd OOM crash in the same session (no boot in between): oom_safe_prev is the state the expiry put
       back, not 2, so the next expiry offers FG again */
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave2_failed = 1\nshave_mode = 0\nreg_mode = 0\noom_adapt = 1\nframegen = 0\noom_fg_off = 1\noom_safe_prev = 1\n");
    snprintf(vfs_state, sizeof(vfs_state), "2\n");
    boot(); g_safe_st_boot = 2; ASSERT(!g_cfg.framegen && g_adapt_oom_fg_off && g_adapt_oom_safe_prev == 1);
    oom_adapt_flip(INJECT_AFTER_FLIPS + 600);
    ASSERT(g_safe_st_boot == 1 && strcmp(vfs_state, "1") == 0 && !strstr(vfs_adapt, "oom_fg_off") && !strstr(vfs_adapt, "framegen"));
    g_oom_big_us = 10000000; us = 25000000; g_flips = 30000; sim_crash();
    ASSERT(strstr(vfs_adapt, "oom_fg_off = 1\noom_safe_prev = 1\n") && strstr(vfs_adapt, "framegen = 0\n") && strcmp(vfs_state, "2\n") == 0);
    boot(); g_safe_st_boot = 2; ASSERT(!g_cfg.framegen && g_adapt_oom_safe_prev == 1);
    oom_adapt_flip(INJECT_AFTER_FLIPS + 600);
    ASSERT(strcmp(vfs_state, "1") == 0 && !strstr(vfs_adapt, "oom_fg_off"));
    boot(); ASSERT(g_cfg.framegen);
    g_oom_big_us = 0; g_oom_big_fail = 0;
    /* CUSA10237 (testing = 1 in the launcher) with the default: SIGILL, alloc_fail=17 -> keep-2, not OOMADAPT (a rollback
       to 0 re-adds the 32 MB g_pre_mem: the 2->0->2 oscillation) */
    snprintf(g_title_id, sizeof(g_title_id), "CUSA10237");
    snprintf(vfs_adapt, sizeof(vfs_adapt), "adapt_ver = 234\nshave_mode = 2\nreg_mode = 2\n");
    boot(); g_oom_adapt_on = 1; g_sig = 4; cusa10237(); g_oom_big_us = 0; g_flips = 426; g_dbg_alloc_fail = 17; sim_crash();
    ASSERT(!strstr(vfs_adapt, "oom_adapt") && !strstr(vfs_adapt, "shave2_failed") && strstr(vfs_adapt, "shave_mode = 2\n"));
    ASSERT(strstr(vfs_adapt, "early_crashes = 1\n"));
    g_oom_adapt_on = 0; g_sig = 11;
    g_oom_big_us = 0; g_game_oom_us = 0; g_game_oom_flips = 0; g_cfg.gv_conv = -1;
    /* CUSA13323 at f:0 with alloc_fail > 0 under shave 0: next start shave 2 / reg 2 */
    snprintf(g_title_id, sizeof(g_title_id), "CUSA13323"); vfs_adapt[0] = 0;
    boot(); ASSERT(g_cfg.shave_mode == 0);
    g_flips = 0; g_dbg_alloc_fail = 2; sim_crash();
    boot(); ASSERT(g_cfg.shave_mode == 2 && g_cfg.reg_mode == 2 && !g_adapt_shave2_failed);
    printf("fix1 behaviour: passed\n");
    return 0;
}
"""


def check_fix1_behaviour() -> int:
    cc = next((c for c in ("gcc", "cc", "clang") if shutil.which(c)), None)
    if not cc:
        print("fix1 behaviour: SKIPPED (no host C compiler on PATH)")
        return 0
    sm = re.search(r"typedef struct \{.*?\} fg_config_t;", MAIN_C, re.S)
    assert sm, "fg_config_t not found"
    struct = sm.group(0)
    funcs = "\n".join(c_function(KV_H if n == "ini_parse_kv_int" else MAIN_C, n) for n in ("fnv1a_bytes", "ini_parse_kv_int", "parse_ini_file_ex", "load_adapt_ini", "apply_adapt_ini", "save_adapt_ini"))
    cm = re.search(r"(char tp_mod\[64\] = \"\";.*?)\n    crash_write_both\(fd_c, fd_b, \"=== END CRASH REPORT ===\\n\"\);",
                   HOOKS_H, re.S)
    assert cm, "crash SELF-ADAPT body not found"
    crash = cm.group(1)
    stamp = c_function(HOOKS_H, "game_oom_stamp")
    oa = HOOKS_H.index("static long g_oom_own_probe_s = -1")
    stamp += "\n" + HOOKS_H[oa:HOOKS_H.index("\n", HOOKS_H.index("static int g_oom_own_probe_tid = -1;"))] + "\n" + \
        c_function(HOOKS_H, "oom_own_desc_probe")
    exp_a = MAIN_C.index("static void safe_path(char *buf, size_t n, const char *ext)")
    exp_b = MAIN_C.index("static void safe_refuse(const char *why)")
    expire = MAIN_C[exp_a:exp_b]
    expire = re.sub(r"^static int safe_marker\(int op\).*?^}\n", "", expire, flags=re.S | re.M)
    km = re.search(r"^#define ADAPT_OOM_FG_OFF_KEYS [^\n]+", MAIN_C, re.M)
    assert km, "ADAPT_OOM_FG_OFF_KEYS not found"
    helpers = km.group(0) + "\n" + c_function(MAIN_C, "adapt_fg_forced_off")
    src = HARNESS.replace("__SIGNAME__", c_function(HOOKS_H, "sig_name_str")).replace("__STAMP__", stamp).replace("__STRUCT__", struct).replace("__FUNCS__", funcs).replace("__CRASH__", crash).replace("__EXPIRE__", expire).replace("__HELPERS__", helpers)
    out = pathlib.Path(tempfile.mkdtemp(prefix="adapt_rollback_"))
    (out / "t.c").write_text(src, encoding="utf-8")
    subprocess.run([cc, "-std=gnu11", "-O0", "-w", "-I", str(ROOT / "overlay"), str(out / "t.c"), "-o", str(out / "t")],
                   check=True)
    r = subprocess.run([str(out / "t")], capture_output=True, text=True)
    print(r.stdout, end="")
    return r.returncode


# ---------------------------------------------------------------- 2. launcher
def check_fix2() -> None:
    rows = dict(re.findall(r'\{ "(CUSA\d{5})", "[^"]+", ENGINE_\w+, (\d) \}', between(LAUNCHER_C, "k_sup[] = {", "};")))
    for t in ("CUSA10237", "CUSA19035"):
        assert rows.get(t) == "1", f"{t} must be in k_sup with testing = 1 (no plugin line, FG off)"
    bm = between(LAUNCHER_C, "static void build_map(const App *a)", "/* ini state core */")
    assert bm.count("testing ||") >= 2 and "!g->testing" in bm, "testing titles get no plugin line"
    for doc in ("README.md", "README_RU.md", "docs/COMPATIBILITY.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert "CUSA10237" in text and "CUSA19035" in text, f"{doc} must list CUSA10237 and CUSA19035 as unsupported"
    assert re.search(r"^\| CUSA19035 \| \*\*UNSUPPORTED\*\*", (ROOT / "docs/COMPATIBILITY.md").read_text(encoding="utf-8"), re.M)
    print("fix2 launcher: passed")


# ---------------------------------------------------------------- 3. demotion
def check_fix3() -> None:
    rd = c_function(MAIN_C, "ss_prev_crash_read")
    assert 'LOG_DIR "/crash-%s.txt"' in rd, "evidence = the crash report crash_sig_handler writes"
    assert 'LOG_DIR "/crash-%s.txt", g_title_id' in HOOKS_H.split("static void crash_sig_handler", 1)[1][:1200]
    pl = MAIN_C[MAIN_C.find("plugin_load(s32 argc"):]
    blk = between(pl, "int st = ss_boot_step(g_ss_enabled, memo, g_ss_prev_fail);", "} else if (st == SS_TAKE) {")
    assert "int ss_crash = st == SS_DROP_CLASSIC ? ss_prev_crash_read() : 0;" in blk
    assert "int ss_miss = st == SS_DROP_CLASSIC && !ss_crash ? ss_miss_read() : 0;" in blk
    no_ev = between(blk, "if (st == SS_DROP_CLASSIC && !ss_boot_demote(ss_crash, ss_miss)) {", "} else if (st == SS_DROP_CLASSIC) {")
    assert "ss_memo_drop();" in no_ev and "STAGE(" in no_ev, "no evidence: the early reserve is still dropped and logged"
    assert "ss_miss_write();" in no_ev, "the first silent end is remembered in scanout-<title>.miss"
    assert "classic_memo_write" not in no_ev and "np_strike_write" not in no_ev, "no evidence: no classic / netpool strike"
    ev = blk[blk.find("} else if (st == SS_DROP_CLASSIC) {"):]
    assert "ss_memo_drop();" in ev and "classic_memo_write(g_cv_fail_tag, 0);" in ev and 'np_strike_write("SCANOUT_SHARE BOOT FAIL")' in ev
    assert "ss_miss_drop();" in ev
    # safe state 2 forces m = 0: the demotion file steps still run, no reserve
    gate = between(pl, "int ss_passive = ", "int st = ss_boot_step(g_ss_enabled, memo, g_ss_prev_fail);")
    assert "m != 8 && m_cfg == 8 && g_safe_never;" in gate and "if ((m == 8 || ss_passive) && !g_bench_enabled) {" in gate
    assert pl.find("const int m_cfg = m;") < pl.find("m = 0;") < pl.find("int ss_passive = ")
    pas = between(pl, "if (ss_passive) {", "int ss_crash = ")
    assert "g_ss_enabled = 0;" in pas and "if (st == SS_TAKE) st = SS_NONE;" in pas
    # .miss is removed when any start reaches frame 120 (not the one that wrote it) or a reserved one is refused there
    f120 = between(MAIN_C, "if (!g_late60_active && g_safe_early) {\n        safe_marker(2);", "int rot = boot_rotate_prev(")
    assert "if (!g_ss_miss_new) ss_miss_drop();" in f120 and "g_ss_memo_boot" not in f120
    assert "ss_miss_write();\n                g_ss_miss_new = 1;" in no_ev
    assert "ss_miss_drop();" in between(c_function(MAIN_C, "ss_on_refuse"), "if (st == SS_DROP) {", "} else if")
    # the crash report survives to the next plugin_load unless the early start reached frame 120
    assert MAIN_C.count('LOG_DIR "/crash-%s.txt"') == 2
    # stale-file rule: the boot marker mtime is taken before safe_marker(2) deletes it, before the SS decision
    mark = between(pl, "if (safe_marker(0)) {", "safe_marker(2);")
    assert 'safe_path(bp, sizeof(bp), "boot");' in mark and "g_ss_prev_boot_sec = " in mark
    assert pl.find("g_ss_prev_boot_sec = ") < pl.find("ss_prev_crash_read()")
    assert "ss_crash_is_fresh(" in rd and "sceKernelStat(p, &st)" in rd
    print("fix3 demotion: passed")


STALE_HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define LOG_DIR "/data/bb_probe"
typedef struct { int64_t tv_sec; int64_t tv_nsec; } ts_t;
typedef struct { ts_t st_mtim; } OrbisKernelStat;
static char g_title_id[16] = "CUSA02299";
static int64_t g_ss_prev_boot_sec = -1, g_ss_prev_boot_nsec = 0;
static int crash_exists = 0; static ts_t crash_mt;
static int sceKernelStat(const char *p, OrbisKernelStat *st) {
    if (!strstr(p, "/crash-CUSA02299.txt") || !crash_exists) return -1;
    st->st_mtim = crash_mt; return 0;
}
__FUNCS__
#define CASE(ex, cs, cn, bs, bn, want) do { crash_exists = ex; crash_mt.tv_sec = cs; crash_mt.tv_nsec = cn; \
    g_ss_prev_boot_sec = bs; g_ss_prev_boot_nsec = bn; \
    if (ss_prev_crash_read() != (want)) { printf("ASSERT FAILED line %d\n", __LINE__); return 1; } } while (0)
int main(void) {
    CASE(0, 0, 0, 1000, 0, 0);        /* no crash file: no evidence */
    CASE(1, 900, 0, 1000, 0, 0);      /* crash file from an older start: stale, no evidence */
    CASE(1, 1000, 5, 1000, 9, 0);     /* same second, older nsec: stale */
    CASE(1, 1000, 9, 1000, 9, 1);     /* same instant: counts */
    CASE(1, 1010, 0, 1000, 0, 1);     /* the previous start crashed after its boot marker: evidence */
    CASE(1, 5, 0, -1, 0, 1);          /* marker mtime unknown: presence alone, as before */
    printf("fix3 stale crash file: passed\n");
    return 0;
}
"""


MISS_HARNESS = r"""
#include <stdio.h>
__CORE__
/* files of one title: early = scanout-<t>.early, miss = scanout-<t>.miss, classic / nopool = the demotion */
static int early, miss, classic, nopool, state, last_reached = 1, last_crashed, memo_boot, passive, miss_new;
static void reset(void) { early = miss = classic = nopool = state = last_crashed = memo_boot = passive = 0; last_reached = 1; }
/* plugin_load (safe state + scanout_share block), then the start's outcome */
static void launch(int reached, int crashed, int refused_scan) {
    int prev = !last_reached;
    if (prev) state = state < 2 ? state + 1 : 2;
    passive = state == 2; memo_boot = 0; miss_new = 0;
    int st = ss_boot_step(1, early, prev);
    if (passive && st == SS_TAKE) st = SS_NONE;
    int cr = st == SS_DROP_CLASSIC ? last_crashed : 0, mi = st == SS_DROP_CLASSIC && !cr ? miss : 0;
    if (st == SS_DROP_CLASSIC && !ss_boot_demote(cr, mi)) { early = 0; miss = 1; miss_new = 1; }
    else if (st == SS_DROP_CLASSIC) { early = 0; miss = 0; classic = 1; nopool = 1; }
    else if (st == SS_TAKE) memo_boot = 1;
    last_reached = reached; last_crashed = crashed;
    if (reached && !passive && !miss_new) miss = 0;   /* vout_fg_ctx_init: any (early) start reached frame 120 */
    if (reached && refused_scan && !passive) {
        int r = ss_refuse_step(1, 1, memo_boot, 1, 1);
        if (r == SS_DROP) { early = 0; miss = 0; classic = 1; nopool = 1; }
        if (r == SS_WRITE_EARLY) early = 1;
    }
}
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s (early=%d miss=%d classic=%d nopool=%d state=%d)\n", \
    __LINE__, #c, early, miss, classic, nopool, state); return 1; } } while (0)
int main(void) {
    ASSERT(ss_boot_demote(0, 0) == 0 && ss_boot_demote(1, 0) == 1 && ss_boot_demote(0, 1) == 1);
    /* the reviewer loop: scanout refusal -> .early -> reserved start ends silently -> again -> safe state 2 */
    reset();
    launch(1, 0, 1); ASSERT(early && !miss && !classic);            /* learns .early */
    launch(0, 0, 0); ASSERT(early && !classic);                      /* reserved start, silent death */
    launch(1, 0, 1); ASSERT(early && miss && !classic && state == 1); /* .early dropped, .miss, refused again -> .early */
    launch(0, 0, 0); ASSERT(early && miss && !classic);              /* reserved start, silent death again */
    launch(1, 0, 0); ASSERT(state == 2 && passive && !early && !miss && classic && nopool);   /* demoted in passive */
    /* one silent end (a user quit), then a reserved start that works: .miss cleared, no demotion */
    reset();
    launch(1, 0, 1); launch(0, 0, 0);
    launch(1, 0, 1); ASSERT(miss && early && !classic);
    launch(1, 0, 0); ASSERT(!miss && early && !classic);             /* the reserved start reached frame 120 */
    launch(0, 0, 0); launch(1, 0, 0); ASSERT(miss && !early && !classic);   /* a later silent end counts as the first */
    /* not consecutive: silent end -> .miss, a later NON-reserved start reaches frame 120 -> .miss gone, the next
       silent end of a reserved start only drops .early again (no demotion) */
    reset();
    launch(1, 0, 1); launch(0, 0, 0);
    launch(1, 0, 0); ASSERT(miss && !early && !classic);             /* the writer start reaches frame 120: kept */
    launch(1, 0, 0); ASSERT(!miss && !early && !classic);            /* non-reserved start reached frame 120 */
    launch(1, 0, 1); ASSERT(early && !miss);                          /* learns .early again */
    launch(0, 0, 0); launch(1, 0, 0); ASSERT(miss && !early && !classic && !nopool);
    /* a crash report demotes at once, .miss or not */
    reset();
    launch(1, 0, 1); launch(0, 1, 0);
    launch(1, 0, 0); ASSERT(!early && !miss && classic && nopool);
    /* the reserved start refused at frame 120 (SS_DROP) clears .miss */
    reset();
    launch(1, 0, 1); launch(0, 0, 0); launch(1, 0, 1); ASSERT(miss && early);
    launch(1, 0, 1); ASSERT(!miss && !early && classic);
    printf("fix3 scanout .miss lifecycle: passed\n");
    return 0;
}
"""


def check_fix3_miss() -> int:
    cc = next((c for c in ("gcc", "cc", "clang") if shutil.which(c)), None)
    if not cc:
        print("fix3 scanout .miss lifecycle: SKIPPED (no host C compiler on PATH)")
        return 0
    core = between(MAIN_C, "/* scanout_share core */", "/* end scanout_share core */")
    core = core[core.find("#define SS_MEMO_STEPS"):]
    out = pathlib.Path(tempfile.mkdtemp(prefix="ss_miss_"))
    (out / "m.c").write_text(MISS_HARNESS.replace("__CORE__", core), encoding="utf-8")
    subprocess.run([cc, "-std=gnu11", "-O0", "-Wall", "-Werror", "-Wno-unused-function", str(out / "m.c"), "-o", str(out / "m")],
                   check=True)
    r = subprocess.run([str(out / "m")], capture_output=True, text=True)
    print(r.stdout, end="")
    return r.returncode


def check_fix3_stale() -> int:
    cc = next((c for c in ("gcc", "cc", "clang") if shutil.which(c)), None)
    if not cc:
        print("fix3 stale crash file: SKIPPED (no host C compiler on PATH)")
        return 0
    funcs = "\n".join(c_function(MAIN_C, n) for n in ("ss_crash_is_fresh", "ss_prev_crash_read"))
    out = pathlib.Path(tempfile.mkdtemp(prefix="ss_stale_"))
    (out / "s.c").write_text(STALE_HARNESS.replace("__FUNCS__", funcs), encoding="utf-8")
    subprocess.run([cc, "-std=gnu11", "-O0", "-w", str(out / "s.c"), "-o", str(out / "s")], check=True)
    r = subprocess.run([str(out / "s")], capture_output=True, text=True)
    print(r.stdout, end="")
    return r.returncode


def main() -> int:
    check_fix1_static()
    check_fix2()
    check_fix3()
    rc = check_fix1_behaviour()
    rc = check_fix3_stale() or rc
    rc = check_fix3_miss() or rc
    print("adapt rollback / demotion: " + ("FAILED" if rc else "passed"))
    return rc


if __name__ == "__main__":
    sys.exit(main())
