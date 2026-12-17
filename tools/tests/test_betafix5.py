#!/usr/bin/env python3
"""BETAFIX5: classic 2.36 reached by AUTO (a memo or the classic list) treats a 60 fps game like the canvas path does.

Console (dev beta16 4eeac93): auto-20261129-173437-CUSA05952 (classic by memo) and auto-20261129-174159-CUSA01113
(fg_path CLASSIC). Classic printed "already 60 fps - FG not needed" and then ran 30.0 + FG: want_fg was
`!g_detected_60fps || fps_lock == 30`, and fps_lock = 30 is the config default, so FG paced every 60 fps game to 30.
The tick glue below copies main.c's decisions; the cores (late60_win, fg60_step, fg60_probe_step) are main.c's own.
1. memo classic, game at 60: inert (no FG, no lock) the whole time.
2. it drops to the 30 class: FG on only after the late start's 8 s (16 windows); a loading stall does not arm it.
3. back to 60 while FG runs: FG STAYS ON for the session, no window without FG is ever inserted (lead's decision after
   BETAFIX5_REPORT.md Round 2: classic's own CPU time cannot tell a GPU-bound 30 fps game from a 60 fps one, so no
   probe until classic has a game-GPU-done marker; 2.36 kept FG on there too).
4. fg_path CLASSIC (or manual config) with fps_lock 30: FG on the 60 fps game at once (today's behaviour).
5. a 30 fps classic title (never seen at 60, CUSA10249): FG all the time, nothing changes.
6. main.c wiring (static).
"""
import json
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")


def define(name):
    m = re.search(r"^#define " + name + r"\s+\S+", MAIN_C, re.M)
    assert m, name
    return m.group(0) + "\n"


PROG = r"""
#include <stdint.h>
#include <string.h>
#include <stdio.h>
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define __attribute__(x)
@DEFS@
@LATE@
@FG60@
typedef struct { int det60, fgon_t, leave_t, probes, fg_frames, locked; } out_t;
/* one session: own[i] = the game's own rate x10 in window i (0.5 s); classic AUTO (auto_route) or not */
static out_t run(const unsigned *own, int n, int auto_route, int fps_lock, int det60_at_120)
{
    out_t o = { 0, -1, -1, 0, 0, 0 };
    int det60 = det60_at_120, wins30 = 0, low = 0, cls_auto = auto_route;
    for (int i = 0; i < n; i++) {
        int want_fg = (!det60 || (fps_lock == 30 && !auto_route));   /* classic: no fg60 hold, no probe */
        unsigned seen = want_fg && own[i] > 300u ? 300u : own[i];       /* FG paces the game to 30 */
        int cls = (seen >= 480u && seen <= 750u) ? 60 : (seen >= 120u && seen < 400u ? 30 : 0);
        if (cls == 30) low++; else if (cls == 60) low = 0;
        wins30 = late60_win(wins30, cls, seen / 10.0);
        /* tick: the way back from native 60 (classic AUTO: the late start's 8 s; otherwise 2 windows) */
        if (det60 && low >= 2 && fps_lock != 60) {
            if (!(cls_auto && wins30 < LATE60_MIN_30_WINS)) { det60 = 0; if (o.fgon_t < 0) o.fgon_t = i; }
        }
        if (want_fg) o.fg_frames++; else if (o.fgon_t >= 0 && i > o.fgon_t && !det60) o.probes++;   /* an off-window inside FG */
        if (want_fg && own[i] > 450u) o.locked++;   /* FG ran while the game could do 45+ by itself */
        o.det60 = det60;
    }
    return o;
}
static unsigned w[1200]; static int nw;
static void put(int n, unsigned f) { for (int i = 0; i < n; i++) w[nw++] = f; }
int main(void)
{
    nw = 0; put(600, 599); out_t o = run(w, nw, 1, 30, 1);
    ASSERT(o.fg_frames == 0 && o.locked == 0 && o.det60 && o.probes == 0);
    printf("1 memo classic at 60 for 300 s: inert, no lock (FG windows %d)\n", o.fg_frames);
    nw = 0; put(20, 599); put(40, 300); o = run(w, nw, 1, 30, 1);
    ASSERT(o.fgon_t == 20 + LATE60_MIN_30_WINS - 1);
    nw = 0; put(20, 599); put(6, 150); put(200, 599); o = run(w, nw, 1, 30, 1);
    ASSERT(o.fgon_t < 0 && o.fg_frames == 0);
    printf("2 drop to 30: FG on after %d windows (8 s); a 3 s loading stall at 15 fps: never\n", LATE60_MIN_30_WINS);
    nw = 0; put(20, 599); put(60, 300); put(200, 599); o = run(w, nw, 1, 30, 1);
    /* lead's decision (BETAFIX5_REPORT.md Round 2): no probe until classic has a game-GPU-done marker; once on, FG
       stays on for the session (2.36's behaviour there), and no window without FG is ever inserted */
    ASSERT(o.fgon_t == 20 + LATE60_MIN_30_WINS - 1 && o.leave_t < 0 && !o.det60 && o.probes == 0);
    ASSERT(o.fg_frames == nw - o.fgon_t - 1);   /* every window after the one that switched FG on */
    printf("3 back to 60 under FG: FG stays on (%d windows), no window without FG inserted\n", o.fg_frames);
    nw = 0; put(200, 599); o = run(w, nw, 0, 30, 1);
    ASSERT(o.fg_frames == 200 && o.locked == 200);
    printf("4 fg_path CLASSIC / manual with fps_lock 30: FG on the 60 fps game at once (today's behaviour)\n");
    nw = 0; put(600, 300); o = run(w, nw, 1, 30, 0);
    ASSERT(o.probes == 0 && o.fg_frames == 600 && o.leave_t < 0);
    printf("5 a 30 fps classic title (never at 60): FG all the time\n");
    return 0;
}
"""


def run() -> str:
    i, j = MAIN_C.index("/* fg60 core"), MAIN_C.index("/* end fg60 core */")
    a, b = MAIN_C.index("/* late60 core"), MAIN_C.index("/* end late60 core */")
    prog = (PROG.replace("@DEFS@", define("LATE60_MIN_30_WINS")).replace("@LATE@", MAIN_C[a:b])
            .replace("@FG60@", MAIN_C[i:j]))
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    llvm = pathlib.Path(cfg["llvm_bin"])
    out = pathlib.Path(tempfile.mkdtemp(prefix="betafix5_"))
    (out / "t.c").write_text(prog, encoding="utf-8")
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-w", "-fno-builtin", "-emit-llvm",
                    "-c", str(out / "t.c"), "-o", str(out / "t.bc")], check=True)
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(out / "t.bc")], capture_output=True)
    if r.returncode != 0:
        print(r.stdout.decode("utf-8", "replace"))
        raise SystemExit(f"test_betafix5: exit {r.returncode}")
    return r.stdout.decode("utf-8", "replace")


def static_checks() -> None:
    m = MAIN_C
    assert m.count("(!g_detected_60fps || (g_cfg.fps_lock == 30 && !g_auto_route)) &&") == 2, "both want_fg sites"
    assert "g_auto_route = fp == FGP_AUTO && !g_cfg.manual_mode;" in m and "g_cls_auto = g_auto_route;" in m
    tick = m[m.index("static void tick(uint32_t n, uint32_t handle, uint32_t index, uint32_t mode)"):]
    tick = tick[:tick.index("\n}\n")]
    assert "int base = g_inject_on == 8 && g_canvas_mode && g_mbuf_state == 1 && !g_detected_60fps &&" in tick,         "fg60 on the canvas only (classic has no window without FG)"
    assert "fg60_probe" not in m and "g_cls_was60" not in m, "no probe (Round 2 decision)"
    assert "(g_cls_auto && g_late60_30_wins < LATE60_MIN_30_WINS)" in tick
    lad = m[m.index("static void ladder_finish_frame120(uint32_t handle)"):]
    lad = lad[:lad.index("\n}\n")]
    i = lad.index('why = "classic boot saw ~60 fps -> native";')
    seg = lad[i:i + 600]
    assert seg.index("if (g_cfg.fps_lock == 30 && !g_auto_route)") < seg.index("vn_event(VN_LADDER_NATIVE_60"), \
        "the 'not needed' text only where FG really stays off"
    assert "if (c->framegen && g_detected_60fps) g_auto_route = 0;" in m, "FG on at 60 from the game menu = the player's choice"
    print("6 main.c: both want_fg sites, AUTO route, no probe, fg60 canvas-only, the 8 s way back, the classic 60 text")


def main() -> None:
    print(run(), end="")
    static_checks()
    print("test_betafix5: OK")


if __name__ == "__main__":
    main()
