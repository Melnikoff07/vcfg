#!/usr/bin/env python3
"""Launcher advisor must not report a crash for an inert / healthy start (source guards, launcher/src).

 1. advisor_ladder looks for the frame-120 "LADDER step" verdict in the trace file first, then the boot file
    (the boot log stops at ~5 s, the verdict is written at ~6.6 s), but ignores a trace that is the .prev fallback.
 2. app.c shows CRASH / issue only through diag_is_crash(), which excludes DIAG_INERT (and NONE / OK).
 3. the legacy fallback sets DIAG_INERT only when a log says inert.
 4. add_tail_lines keeps the LAST 64 lines, not the first.
 5. safe_state 0 is not labelled "EARLY".
"""
import os
import pathlib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "launcher" / "src"


class TestLauncherDiagCrash(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main_c = (SRC / "main.c").read_text(encoding="utf-8")
        cls.app_c = (SRC / "app.c").read_text(encoding="utf-8")
        cls.app_h = (SRC / "app.h").read_text(encoding="utf-8")

    def test_ladder_trace_first_current_boot_only(self) -> None:
        fn = self.main_c[self.main_c.index("static int advisor_ladder("):]
        fn = fn[:fn.index("int step =")]
        self.assertIn('advisor_last(ts, "LADDER step ")', fn)
        self.assertIn('advisor_last(bs, "LADDER step ")', fn)
        self.assertLess(fn.index("advisor_last(ts,"), fn.index("advisor_last(bs,"))
        self.assertIn("ts_prev ? NULL : advisor_last(ts,", fn)   # a .prev trace is another boot
        self.assertIn("ts_prev = 1;", self.main_c)
        self.assertIn("advisor_ladder(d, g->id, bs, ts, ts_prev)", self.main_c)

    def test_crash_only_through_diag_is_crash(self) -> None:
        self.assertIn("diag_is_crash", self.app_h)
        self.assertIn("k != DIAG_INERT", self.app_h)
        self.assertNotIn(">= DIAG_OOM_BOOT", self.app_c)
        self.assertGreaterEqual(self.app_c.count("diag_is_crash("), 5)

    def test_legacy_fallback_inert_only_with_log(self) -> None:
        self.assertIn("d->diag_kind = has_inert_log ? DIAG_INERT : DIAG_NONE;", self.main_c)
        self.assertNotIn("} else if (bb || tb) {\n        d->diag_kind = DIAG_INERT;", self.main_c)

    def test_tail_lines_keep_last(self) -> None:
        t = self.main_c[self.main_c.index("static void add_tail_lines("):]
        t = t[:t.index("\n}\n")]
        self.assertNotIn("while (*p && cnt < 64)", t)
        self.assertIn("memmove(lines, lines + 1", t)
        self.assertIn("memmove(lens, lens + 1", t)

    def test_safe_state_zero_not_early(self) -> None:
        self.assertNotIn('"0 (EARLY)"', self.app_c)

    def test_real_data_verdict_in_trace(self) -> None:
        logs = ROOT.parent / "logs"
        for d in sorted(logs.glob("*CUSA07412")) if logs.is_dir() else []:
            tr, bo = d / "trace-CUSA07412.txt", d / "boot-CUSA07412.txt"
            if tr.exists() and bo.exists() and "LADDER step " in tr.read_text(errors="replace"):
                self.assertNotIn("LADDER step ", bo.read_text(errors="replace"))


if __name__ == "__main__":
    unittest.main()
