#!/usr/bin/env python3
"""BETAFIX3 (main.c "fg60 core", late60_can_start, vnotify.c), compiled on the host.

1. fg60: FG set up at frame 120 on a title whose own rate is 60 (run auto-20261127-164653-CUSA20499: frame 120 in a
   24-36 fps boot, "LADDER step 2 ... 60fps=0", then 59.9). Windows are tick's ~0.5 s game-submit rates x10.
   - 164653 pattern: FG paced (24 fps) until a window without generation shows 59.9 -> HOLD, 10 windows >= 53 ->
     LEAVE (native 60), exactly once.
   - raw window rates through tick's smoothing (sm = (prev + cur) / 2; START judges sm, KEEP the raw rate): 60 after
     paced 30 -> HOLD then native; a raw 56 fps game after a HOLD started at 48.0 -> native (sm 52 would RESUME
     forever); the CUSA00411 field sequence (raw 46-52) -> FG kept, never native.
   - 30 fps control (also its windows without FG at 30) and 40 fps control: never.
   - 45-52 fps title (beta18 CUSA00411: HOLD at 51.8, then 46-49): HOLD from >= 48, never LEAVE (KEEP 53, was 45:
     native ~46 fps judder with "already 60 fps"); the first window under 53 -> RESUME (FG on); a game that keeps
     >= 53 for 5 s leaves; no flapping after a LEAVE: the way back needs 8 s at 12..40 fps (static check of tick).
   - not set up (FG off, late start running, hibernation): nothing; a HOLD ends with RESUME.
2. N5: tick and the frame-120 text use one predicate (late60_can_start).
3. N4: VN_NONE_CACHE waits for the FG decision (dropped on a launch without FG); a once-kind purged before it was
   said can be said again.
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "betafix3"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")

PROG = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#define VN_HOST 1
#include "vnotify.c"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uint64_t now_us = 1000000;
uint64_t vn_now(void) { return now_us; }
void vn_host_send(const char *t) { (void)t; }
int vn_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
#define __attribute__(x)
@CORE@
static int seq[512], ns;
static void put(int n, unsigned f) { for (int i = 0; i < n; i++) seq[ns++] = (int)f; }
typedef struct { int hold_at, leave_at, resume_n, leave_n, held; } res_t;
static int smooth;   /* 1: seq holds raw window rates, run() smooths them like tick; 0: seq is both sm and raw */
static res_t run(int setup_from, int setup_to)
{
    fg60_t s; memset(&s, 0, sizeof(s));
    res_t r = { -1, -1, 0, 0, 0 };
    uint32_t prev = 0;
    for (int i = 0; i < ns; i++) {
        uint32_t cur = (uint32_t)seq[i], sm = smooth ? (prev ? (prev + cur) / 2u : cur) : cur;
        prev = sm;
        int a = fg60_step(&s, i >= setup_from && i < setup_to && !r.leave_n, sm, cur);   /* LEAVE: g_detected_60fps, no set-up */
        if (a == FG60_HOLD) { r.held++; if (r.hold_at < 0) r.hold_at = i; }
        if (a == FG60_RESUME) r.resume_n++;
        if (a == FG60_LEAVE) { r.leave_n++; if (r.leave_at < 0) r.leave_at = i; }
    }
    return r;
}
int main(void)
{
    /* 164653: boot 36 / 11 fps, frame 120, FG paced at 24, the governor's window without FG: the game at 59.9 */
    ns = 0; put(4, 360); put(2, 109); put(20, 240); put(30, 599);
    res_t r = run(6, 1000);
    ASSERT(r.hold_at == 26 && r.leave_at == 26 + FG60_WINS - 1 && r.leave_n == 1 && r.resume_n == 0);
    printf("1a 164653 pattern: HOLD at the first 59.9 window, LEAVE after %d windows (5 s), once\n", FG60_WINS);
    /* raw window rates through tick's sm_rfps = (prev + cur) / 2 (START on sm, KEEP on raw) */
    smooth = 1;
    /* real 60 after paced 30: raw 60 reads 45, then 52.5 -> HOLD; raw 60 keeps -> native */
    ns = 0; put(10, 300); put(12, 600);
    r = run(0, 1000); ASSERT(r.hold_at == 11 && r.leave_at == 11 + FG60_WINS - 1 && r.leave_n == 1 && r.resume_n == 0);
    /* a raw 56 fps game, HOLD started at 48.0 (raw 60 -> 45, raw 51 -> 48.0): sm then reads 52.0, 54.0 ... (the old
       KEEP on sm resumed FG here, HOLD/RESUME forever); KEEP on the raw 56 -> native */
    ns = 0; put(10, 300); put(1, 600); put(1, 510); put(12, 560);
    r = run(0, 1000); ASSERT(r.hold_at == 11 && r.leave_at == 11 + FG60_WINS - 1 && r.leave_n == 1 && r.resume_n == 0);
    /* beta18 CUSA00411 field sequence (raw 46-52), after paced 30 and after a long 46.5 stretch (sm near the raw
       rate, so 51.8 starts a HOLD): FG kept, every HOLD resumes at the next window, never native */
    { unsigned v[] = { 396, 465, 518, 492, 468, 469, 465, 464, 464, 464, 464, 464 };
      ns = 0; put(10, 300); for (int k = 0; k < 2; k++) for (int i = 0; i < 12; i++) seq[ns++] = (int)v[i];
      r = run(0, 1000); ASSERT(r.leave_n == 0);
      ns = 0; put(10, 300); put(20, 465); for (int k = 0; k < 3; k++) { for (int i = 0; i < 12; i++) seq[ns++] = (int)v[i]; put(10, 465); }
      r = run(0, 1000); ASSERT(r.hold_at >= 0 && r.leave_n == 0 && r.resume_n == r.held && r.resume_n >= 1); }
    smooth = 0;
    printf("1a' raw rates (tick smoothing): 60 after 30 -> HOLD, native; raw 56 -> native; CUSA00411 raw 46-52 -> FG kept\n");
    /* 30 fps control: FG paced 30, windows without FG at 30.0 (and real+generated 60 is never counted by tick) */
    ns = 0; put(40, 300); put(4, 299); put(40, 300); r = run(0, 1000);
    ASSERT(r.hold_at < 0 && r.leave_n == 0);
    /* 40 fps control */
    ns = 0; put(40, 300); put(6, 400); put(4, 410); put(40, 300); r = run(0, 1000);
    ASSERT(r.hold_at < 0 && r.leave_n == 0);
    printf("1b 30 fps and 40 fps controls: never held\n");
    /* 45-50 fps title: 49 starts, 45..50 never keeps (was: LEAVE at KEEP 45): each HOLD resumes FG at the next window */
    ns = 0; put(10, 300); seq[ns++] = 490; { unsigned v[] = { 470, 455, 500, 460, 450, 480, 465, 452, 470 }; for (int i = 0; i < 9; i++) seq[ns++] = (int)v[i]; }
    r = run(0, 1000); ASSERT(r.hold_at == 10 && r.leave_n == 0 && r.resume_n == 3);   /* 49, 50, 48 start; each resumes */
    /* beta18 CUSA00411 (5a3948ad 182009): 39.6, 46.5, HOLD at 51.8, 49.2, 46.8 ... 46.4 fps; with KEEP 45 it left for
       native 60 at 346.83 and stayed at ~46 fps; now the window after the HOLD resumes FG, every time */
    ns = 0; put(10, 300); { unsigned v[] = { 396, 465, 518, 492, 468, 469, 465, 464, 464, 464, 464, 464, 415, 465, 518, 492, 468, 469, 465, 464, 464, 464, 464, 464 };
        for (int i = 0; i < 24; i++) seq[ns++] = (int)v[i]; }
    r = run(0, 1000); ASSERT(r.hold_at == 12 && r.leave_n == 0 && r.resume_n == 2 && r.held == 2);
    /* a game that keeps 53..56 for 5 s still leaves */
    ns = 0; put(10, 300); seq[ns++] = 490; { unsigned v[] = { 540, 535, 560, 545, 530, 550, 540, 533, 555 }; for (int i = 0; i < 9; i++) seq[ns++] = (int)v[i]; }
    r = run(0, 1000); ASSERT(r.hold_at == 10 && r.leave_at == 19 && r.resume_n == 0);
    ns = 0; put(10, 300); put(3, 470); r = run(0, 1000); ASSERT(r.hold_at < 0);   /* 47 never starts a hold */
    printf("1c 45-52 fps (CUSA00411): HOLD at >= 48, RESUME under 53, never native; >= 53 for 5 s -> native; 47 never\n");
    /* not set up: nothing; a hold that loses the set-up ends with RESUME; a loading spin is no rate */
    ns = 0; put(30, 599); r = run(1000, 1000); ASSERT(r.hold_at < 0 && r.resume_n == 0);
    ns = 0; put(5, 599); put(5, 599); r = run(0, 5); ASSERT(r.hold_at == 0 && r.resume_n == 1 && r.leave_n == 0);
    ns = 0; put(20, 1500); r = run(0, 1000); ASSERT(r.hold_at < 0);
    printf("1d not set up / late start / hibernation: nothing; a hold that loses the set-up resumes; 150 fps spin ignored\n");

    /* N4 */
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_state = 0; g_vn_fg = 0; g_vn_pend = 0;
    vn_fg_hold(); vn_event(VN_NONE_CACHE, 0, 0); ASSERT(g_vn.head == g_vn.tail);   /* held */
    vn_fg_decide(0); ASSERT(g_vn.head == g_vn.tail);                                /* FG not live: dropped */
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_fg = 0; g_vn_pend = 0;
    vn_fg_hold(); vn_event(VN_SEARCH, 0, 0); vn_fg_decide(1); ASSERT(g_vn.head - g_vn.tail == 1);
    vn_fg_decide(0); ASSERT(g_vn.head == g_vn.tail);                                /* purged before it was said */
    vn_fg_decide(1); vn_event(VN_SEARCH, 0, 0); ASSERT(g_vn.head - g_vn.tail == 1); /* may be said again */
    printf("3 N4: VN_NONE_CACHE held and dropped without FG; a purged once-kind can come again\n");
    return 0;
}
"""


def compile_run(text: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "bf3.c"
    src.write_text(text, encoding="utf-8")
    bc = OUT / "bf3.bc"
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        print(out[-4000:]); print(r.stderr.decode("utf-8", "replace")[-2000:])
        raise SystemExit(f"test_betafix3: exit {r.returncode}")
    return out


def static_checks() -> None:
    m = MAIN_C
    tick = m[m.index("static void tick(uint32_t n, uint32_t handle, uint32_t index, uint32_t mode)"):]
    tick = tick[:tick.index("\n}\n")]
    assert "fg60_step(&f60, setup, sm_rfps, cur_rfps)" in tick and "g_inject_on == 8" in tick
    assert "g_fg60_left && g_late60_30_wins < LATE60_MIN_30_WINS" in tick, "the way back: 8 s at 12..40 fps"
    assert tick.index("g_fg60_left && g_late60_30_wins < LATE60_MIN_30_WINS") < tick.index("FrameGen auto-enabled")
    assert "if (g_ladder_native60 && late60_can_start()) {" in tick, "N5: tick uses the shared predicate"
    lad = m[m.index("static void ladder_finish_frame120(uint32_t handle)"):]
    lad = lad[:lad.index("\n}\n")]
    assert "int late_on = late60_can_start() &&" in lad, "N5: the frame-120 text uses the shared predicate"
    assert m.count("!__atomic_load_n(&g_fg60_hold, __ATOMIC_ACQUIRE);   // fg60: watching the game's own rate") == 2,         "the hold: no generated frame on the gnm and the VideoOut paths (want_fg)"
    # tick counts the game's own flips: one call per game SubmitAndFlip / SubmitFlip, never for our generated flips
    assert re.search(r"g_fps_win_n\+\+|\+\+g_fps_win_n", m), "the window counter"
    # C2: START 48 (the frame-120 auto-detect's 60 class, and the short window without generation), KEEP 53
    assert re.search(r"#define FG60_START_X10 480u\n#define FG60_KEEP_X10  530u\n", m), "fg60 thresholds 48 / 53"
    assert "(< 53) -> FG on again" in tick and "held >= 53 fps for 5 s" in tick, "the fg60 log lines name KEEP"
    assert "sm_rfps >= 480u && sm_rfps <= 750u && !g_detected_60fps" in tick, "frame-120 60 class unchanged (48)"
    print("2 N5 + wiring: tick and the frame-120 text share late60_can_start; fg60 in tick, hold in want_fg (gnm + VideoOut)")


def main() -> None:
    i = MAIN_C.index("/* fg60 core")
    j = MAIN_C.index("/* end fg60 core */")
    print(compile_run(PROG.replace("@CORE@", MAIN_C[i:j])), end="")
    static_checks()
    print("test_betafix3: OK")


if __name__ == "__main__":
    main()
