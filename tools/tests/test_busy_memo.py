#!/usr/bin/env python3
"""GOVBUSY3: the IO-thread decision "the canvas cannot generate -> classic 2.36 from the next start".

Compiles the real classic/source/busy_memo.h on the PC and checks:
  1. busy OFF count 1 (a loading screen) -> nothing; count 2 (the first probe up failed the same way) -> the memo once;
     later counts -> nothing again (once per session).
  2. every case where the next start would ignore the memo or classic cannot start -> no memo, one skip reason:
     PS4 Pro, bench, late60 start, 60 fps title, auto_canvas off, not a canvas session.
  3. the .nopool expiry rule: only a .nopool written by this rule ("CANVAS GPU BUSY") expires on a new plugin version;
     a memory refusal's .nopool ("CANVAS LOWMEM", "NO GPU MEM", ...) does not.
  4. main.c wiring (source text): the decision runs in the IO thread next to the busy-off notice, busy_memo_write
     writes classic-<title>.auto via classic_memo_write, .nopool via np_strike_write only with the pool armed by auto
     step 2 or forced, after ss_on_refuse, and check_title_version_upgrade expires only the busy .nopool.
"""
from __future__ import annotations
import json, os, pathlib, re, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "busy_memo"))).resolve()

C = r"""
#include <stdio.h>
#include <string.h>
#include "busy_memo.h"
static int fails;
#define CHECK(c) do { if (!(c)) { printf("CHECK FAILED line %d: %s\n", __LINE__, #c); fails++; } } while (0)
/* the IO thread's loop: returns how many memos were written for a sequence of busy-off counts */
static int run(const unsigned *counts, int n, int neo, int bench, int late60, int is60, int autoc, int canvas,
               int *skips, const char **why)
{
    int done = 0, writes = 0; *skips = 0; *why = 0;
    for (int i = 0; i < n; i++) {
        const char *w = 0;
        int d = gbm_decide(counts[i], done, neo, bench, late60, is60, autoc, canvas, &w);
        if (d != GBM_NONE) { done = 1; if (d == GBM_WRITE) writes++; else { (*skips)++; *why = w; } }
    }
    return writes;
}
int main(void)
{
    static const unsigned one[] = { 0, 0, 1, 1, 1, 1 }, two[] = { 0, 1, 1, 2, 2, 3, 4, 5 };
    int sk; const char *w;
    CHECK(run(one, 6, 0, 0, 0, 0, 1, 1, &sk, &w) == 0 && sk == 0);           /* a loading screen: one OFF */
    CHECK(run(two, 8, 0, 0, 0, 0, 1, 1, &sk, &w) == 1 && sk == 0);           /* the probe failed: once */
    printf("count 1 -> no memo; count 2 -> memo once (later counts nothing)\n");
    struct { int neo, bench, late60, is60, autoc, canvas; const char *why; } c[] = {
        { 1, 0, 0, 0, 1, 1, "neo" }, { 0, 1, 0, 0, 1, 1, "bench" }, { 0, 0, 1, 0, 1, 1, "late60" },
        { 0, 0, 0, 1, 1, 1, "60fps" }, { 0, 0, 0, 0, 0, 1, "no_auto" }, { 0, 0, 0, 0, 1, 0, "no_canvas" } };
    for (unsigned i = 0; i < sizeof(c) / sizeof(c[0]); i++) {
        int wr = run(two, 8, c[i].neo, c[i].bench, c[i].late60, c[i].is60, c[i].autoc, c[i].canvas, &sk, &w);
        CHECK(wr == 0 && sk == 1 && w && strcmp(w, c[i].why) == 0);
        printf("not written: %s\n", c[i].why);
    }
    CHECK(gbm_nopool_expires("CANVAS GPU BUSY"));
    CHECK(gbm_nopool_expires("CANVAS GPU BUSY\n"));
    CHECK(!gbm_nopool_expires("CANVAS LOWMEM"));
    CHECK(!gbm_nopool_expires("NO GPU MEM"));
    CHECK(!gbm_nopool_expires("CANVAS GPU"));
    CHECK(!gbm_nopool_expires(""));
    CHECK(!gbm_nopool_expires(0));
    printf(".nopool expiry: only \"CANVAS GPU BUSY\"\n");
    return fails ? 1 : 0;
}
"""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    c = OUT / "busy_memo_test.c"
    c.write_text(C, encoding="utf-8")
    exe = OUT / "busy_memo_test.exe"
    subprocess.run([str(LLVM / "clang.exe"), "-O1", "-Wall", "-Werror", "-I", str(SRC), str(c), "-o", str(exe)], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    print(r.stdout, end="")
    assert r.returncode == 0, "busy_memo host checks failed"

    m = (SRC / "main.c").read_text(encoding="utf-8", errors="replace")
    assert '#include "busy_memo.h"' in m
    io = m[m.index("pacefix_io();"):]
    io = io[:io.index("\n    }\n") if "\n    }\n" in io else 4000]
    blk = m[m.index("pacefix_io();"):m.index("pacefix_io();") + 2500]
    assert "gbm_decide(" in blk and "busy_memo_write()" in blk and "VN_INERT_OTHER, \"GPU too busy\"" in blk, \
        "the decision must run in the IO thread next to the busy-off notice"
    w = m[m.index("static void busy_memo_write(void)"):]
    w = w[:w.index("\n}\n")]
    i_ss, i_auto, i_np = w.index("ss_on_refuse(GBM_WHY)"), w.index("classic_memo_write(GBM_WHY"), w.index("np_strike_write(GBM_WHY)")
    assert i_ss < i_auto < i_np, "scanout_share first, then classic-.auto, then .nopool (as the LOWMEM refusal)"
    # GOVBUSY6: .nopool whenever the pool is on in the session (was: only forced || auto step 2, "safe_refuse's
    # rule": that left an unlisted title on the kit's pool flag on the canvas, CUSA16799 2026-11-29); test_engsel
    # feeds the files into the start model
    assert re.search(r"if \(gbm_busy_nopool\(g_np\.on\)\) \{ np_strike_write\(GBM_WHY\)", w), \
           ".nopool whenever the pool is on (gbm_busy_nopool)"
    assert "safe_refuse" not in w, "the session goes on: no refusal"
    v = m[m.index("static void check_title_version_upgrade(void)"):]
    v = v[:v.index("\n}\n")]
    assert "gbm_nopool_expires(nb)" in v and 'netpool-%s.nopool' in v, "the busy .nopool expires on a new version"
    vn = (SRC / "vnotify.c").read_text(encoding="utf-8", errors="replace")
    t = re.search(r'strstr\(s, "GPU BUSY"\)\) \{[^\n]*\n\s*snprintf\(t, sizeof\(t\), "([^"]+)"\)', vn)
    assert t and len(t.group(1)) <= 80, "the notice text, at most VN_MAX_CHARS"
    print("main.c wiring: IO thread decision, LOWMEM-order writer without refusal, busy .nopool expiry; notice: %r"
          % t.group(1))
    print("test_busy_memo: all checks passed")


if __name__ == "__main__":
    main()
