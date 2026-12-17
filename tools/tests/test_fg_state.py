#!/usr/bin/env python3
"""FGSTATE (#13, CUSA04841): the LATENCY "FG" token tells whether generated frames really reach the screen.

Compiles the real classic/source/fg_state.h on the PC and checks:
  1. the LATENCY token: "on" only with generated frames on screen in the window; not set up -> "off" (as before);
     set up but none shown -> "paused (<reason>)".
  2. the reason: first false term of the flip hooks' want_fg / can_fg8, canvas_build's 0, and the window fallbacks
     (no flips, native pass-through, generated but not shown).
  3. FGSTATE lines: one per change between generating and not generating, none before the first generating window.
  4. main.c wiring (source text): both flip hooks note the hibernation gate, the gate decision and an empty canvas
     build; the monitor thread prints FGSTATE and feeds the LATENCY line from fgs_status.
"""
from __future__ import annotations
import json, os, pathlib, re, subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "fg_state"))).resolve()

C = r"""
#include <stdio.h>
#include <string.h>
#include "fg_state.h"
static int fails;
#define CHECK(c) do { if (!(c)) { printf("CHECK FAILED line %d: %s\n", __LINE__, #c); fails++; } } while (0)
static FgsGate all_ok(void)
{
    FgsGate g = { 0, 0, 1, 0, 0, 1, 1, 1, 1, 1, 1, 1 };
    return g;
}
int main(void)
{
    char b[32];
    /* 1. the LATENCY token */
    CHECK(strcmp(fgs_status(b, sizeof(b), 1, 5, FGW_NONE), "on") == 0);
    CHECK(strcmp(fgs_status(b, sizeof(b), 0, 5, FGW_CONFIG_OFF), "on") == 0);     /* frames on screen win */
    CHECK(strcmp(fgs_status(b, sizeof(b), 0, 0, FGW_CONFIG_OFF), "off") == 0);
    CHECK(strcmp(fgs_status(b, sizeof(b), 1, 0, FGW_GOV_BUSY), "paused (gov_busy)") == 0);
    CHECK(strcmp(fgs_status(b, sizeof(b), 1, 0, FGW_HIBERNATION), "paused (hibernation)") == 0);
    CHECK(strcmp(fgs_status(b, sizeof(b), 1, 0, 999), "paused (?)") == 0);
    for (unsigned w = 0; w < FGW_N; w++) {
        const char *s = fgs_status(b, sizeof(b), 1, 0, w);
        CHECK(strlen(s) < sizeof(b) - 1);                                          /* no truncated name */
        for (const char *p = fgs_why_name(w); *p; p++) CHECK((*p >= 'a' && *p <= 'z') || (*p >= '0' && *p <= '9') || *p == '_');
    }
    printf("LATENCY token: on / off / paused (<reason>)\n");

    /* 2. reasons, in the order of the hooks' terms */
    FgsGate g = all_ok();
    CHECK(fgs_gate_why(&g) == FGW_NONE);
    g = all_ok(); g.inert = 2; g.mode8 = 0; CHECK(fgs_gate_why(&g) == FGW_SAFE_MODE);
    g = all_ok(); g.inert = 1; CHECK(fgs_gate_why(&g) == FGW_INERT);
    g = all_ok(); g.fg_off_kept = 1; CHECK(fgs_gate_why(&g) == FGW_FG_OFF);
    g = all_ok(); g.fg_off_kept = 1; g.framegen = 0; CHECK(fgs_gate_why(&g) == FGW_CONFIG_OFF);
    g = all_ok(); g.det60_kept = 1; CHECK(fgs_gate_why(&g) == FGW_GAME_60FPS);
    g = all_ok(); g.fg60_hold = 1; CHECK(fgs_gate_why(&g) == FGW_FG60_HOLD);
    g = all_ok(); g.mode8 = 0; CHECK(fgs_gate_why(&g) == FGW_NOT_MODE8);
    g = all_ok(); g.work = 0; CHECK(fgs_gate_why(&g) == FGW_NO_WORK);
    g = all_ok(); g.sh8 = 0; CHECK(fgs_gate_why(&g) == FGW_SHADER);
    g = all_ok(); g.fmt = 0; CHECK(fgs_gate_why(&g) == FGW_FORMAT);
    g = all_ok(); g.res = 0; CHECK(fgs_gate_why(&g) == FGW_RESOLUTION);
    g = all_ok(); g.idx = 0; CHECK(fgs_gate_why(&g) == FGW_BUFFER_INDEX);
    g = all_ok(); g.mbufs = 0; CHECK(fgs_gate_why(&g) == FGW_MID_BUFFERS);
    CHECK(fgs_canvas_why(1, 1, 1, 3) == FGW_HIBERNATION);
    CHECK(fgs_canvas_why(0, 1, 1, 3) == FGW_CANVAS_FAULT);
    CHECK(fgs_canvas_why(0, 0, 1, 3) == FGW_GOV_BUSY);
    CHECK(fgs_canvas_why(0, 0, 0, 3) == FGW_CANVAS_STOP);
    CHECK(fgs_canvas_why(0, 0, 0, 0) == FGW_CANVAS_SKIP);
    CHECK(fgs_window_why(FGW_GOV_BUSY, 0, 1) == FGW_NO_FLIPS);
    CHECK(fgs_window_why(FGW_GOV_BUSY, 1, 0) == FGW_NATIVE_PATH);
    CHECK(fgs_window_why(FGW_GOV_BUSY, 1, 1) == FGW_GOV_BUSY);
    CHECK(fgs_window_why(FGW_NONE, 1, 1) == FGW_NOT_SHOWN);
    printf("reasons: gate terms, canvas build, window fallbacks\n");

    /* 3. transitions: the #13 shape (setup, generating, stop at ~209 s, back) */
    FgsTrack t = { 0 };
    static const int win[] = { 0, 0, 1, 1, 1, 0, 0, 0, 1, 0 };
    static const int due[] = { 0, 0, 1, 0, 0, 1, 0, 0, 1, 1 };
    for (unsigned i = 0; i < sizeof(win) / sizeof(win[0]); i++) CHECK(fgs_step(&t, win[i]) == due[i]);
    CHECK(t.n == 4 && t.on == 0);
    FgsTrack never = { 0 };
    for (int i = 0; i < 50; i++) CHECK(fgs_step(&never, 0) == 0);
    printf("FGSTATE: one line per change, none before the first generating window\n");
    return fails ? 1 : 0;
}
"""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    c = OUT / "fg_state_test.c"
    c.write_text(C, encoding="utf-8")
    exe = OUT / "fg_state_test.exe"
    subprocess.run([str(LLVM / "clang.exe"), "-O1", "-Wall", "-Werror", "-I", str(SRC), str(c), "-o", str(exe)], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    print(r.stdout, end="")
    assert r.returncode == 0, "fg_state host checks failed"

    m = (SRC / "main.c").read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    assert '#include "fg_state.h"' in m
    hib = [i.end() for i in re.finditer(r"if \(on_sub_hibernation_gate\([^\n]*\) \{\n", m)]
    assert len(hib) == 2, "both flip hooks have the hibernation gate"
    for i in hib:
        assert m[i:i + 200].lstrip().startswith("fgs_note(FGW_HIBERNATION);"), "the gate notes hibernation first"
    assert m.count("fgs_note(can_fg8 && want_fg ? FGW_NONE : hib_skip ? FGW_HIBERNATION : fgs_gate_why_now());") == 2, "both hooks note the gate"
    assert m.count("} else fgs_note(fgs_canvas_why_now());") == 2, "both hooks note an empty canvas build"
    mon = m[m.index("static FgsTrack fgs_trk;"):m.index('lgd("CADENCE')]
    assert 'lg("FGSTATE on f=%u n=%u\\n"' in mon and 'lg("FGSTATE off reason=%s f=%u n=%u\\n"' in mon
    assert "fgs_status(lat_fg_b, sizeof(lat_fg_b), lat_fg_set, fgs_mids, fgs_why)" in mon
    assert re.search(r"\(unsigned long long\)g_lat_n, lat_fg, g_cfg\.preset, pend_max\);", mon), "LATENCY prints lat_fg"
    print("main.c wiring: hibernation / gate / canvas notes in both hooks; FGSTATE and LATENCY in the monitor")
    print("test_fg_state: all checks passed")


if __name__ == "__main__":
    main()
