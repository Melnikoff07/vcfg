#!/usr/bin/env python3
"""Source tests for the per-title canvas denylist (crashfix stopgap, no toolchain needed).

CUSA06534: the AUTO canvas try (netpool) GPU-faults ~100 ms after the first generated frame; classic 2.36 runs.
Under AUTO the title starts classic 2.36 as if the canvas had refused (base PS4 and PS4 Pro); an explicit FG PATH
(NEW / CLASSIC) is not overridden.
"""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"


class TestCvDenied(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dh = (SRC / "debug_hooks.h").read_text(encoding="utf-8")
        cls.main = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
        i = cls.main.index("int fp = fgp_effective(fg_want, g_is_neo, m, g_bench_enabled, &fgp_why);")
        cls.pl = cls.main[i:cls.main.index("g_late60_done = 0;", i)]

    def test_list(self) -> None:
        i = self.dh.index("static inline int __attribute__((unused)) cv_denied_title(void)")
        fn = self.dh[i:self.dh.index("}", i)]
        self.assertIn('return strcmp(g_title_id, "CUSA06534") == 0;', fn)

    def test_auto_only(self) -> None:
        pl = self.pl
        self.assertIn("int cv_denied = fp == FGP_AUTO && m == 8 && !g_bench_enabled && cv_denied_title();", pl)
        self.assertIn('STAGE("canvas denied for title %s (known GPU fault): AUTO starts classic 2.36", g_title_id);', pl)
        self.assertLess(pl.index("int cv_denied = "), pl.index("int fp_np = fp;"))

    def test_pro_goes_classic(self) -> None:
        pl = self.pl
        i_m, i_d, i_pp = (pl.index("int memo_now = (fp == FGP_AUTO) ? classic_memo_read(0, 0) : 0;"),
                          pl.index("if (cv_denied) memo_now = 1;"), pl.index("fgp_pro_start(fp, pro_cv_struck, pro_cls_struck, memo_now, &pw);"))
        self.assertLess(i_m, i_d)
        self.assertLess(i_d, i_pp)
        self.assertIn('if (cv_denied && pp == FGP_PRO_CLASSIC && !g_pro_try) pw = "canvas denied for title (known GPU fault)";', pl)

    def test_base_goes_classic(self) -> None:
        pl = self.pl
        self.assertLess(pl.index("if (has_memo) g_canvas_mode = 0;"), pl.index("if (cv_denied) g_canvas_mode = 0;"))
        self.assertLess(pl.index("if (cv_denied) g_canvas_mode = 0;"), pl.index("g_ladder_classic_boot = 1;"))
        self.assertIn('cv_denied ? "canvas denied for title (known GPU fault)" :', self.main)

    def test_used_only_in_plugin_load(self) -> None:
        self.assertEqual(self.main.count("cv_denied_title()"), 1)


if __name__ == "__main__":
    unittest.main()
