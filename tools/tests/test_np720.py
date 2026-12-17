#!/usr/bin/env python3
"""Source tests for np720 (/data/bb_probe/np720): the 1280x720 generated frame as a netpool rung (no toolchain needed).

Memory diet S1: with the netpool the game pays only the scanout (8 MB linear 1080p). A 720p scanout is 3.5 MB (4 MB
rounded). With the flag, canvas_np_choose takes the 720p scanout for canvas_720, and retries once with it when the
1080p scanout does not fit beside the pool (NP_FIT_NONE), setting g_cv_720. Without the flag nothing changes: canvas_720
keeps its own lite layout (canvas_np_choose(0)). The full layout's code group then gets the 720p passes too.
"""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"


def between(s: str, a: str, b: str) -> str:
    i = s.index(a)
    return s[i:s.index(b, i)]


class TestNp720(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
        cls.live = (SRC / "canvas_live.h").read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_flag_once_per_launch(self) -> None:
        fn = between(self.main, "static int np_720_flag(void)\n{", "\n}\n")
        self.assertIn('sceKernelOpen(LOG_DIR "/np720", 0, 0)', fn)
        self.assertIn("static int on = -1;", fn)
        # inside the netpool build only
        i = self.main.index("static int np_720_flag(void)")
        stack = []
        for ln in self.main[:i].splitlines():
            t = ln.strip()
            if t.startswith("#if"):
                stack.append(t)
            elif t.startswith("#endif") and stack:
                stack.pop()
        self.assertIn("#ifdef VCFG_NETPOOL", stack)

    def test_call_site(self) -> None:
        act = between(self.main, "static void safe_try_activate(uint32_t handle)", "static uint64_t g_pace_next")
        self.assertIn("canvas_np_choose(force_pcl || (g_cv_720 && !np_720_flag()) ? 0 : one_cv)", act)
        self.assertIn("size_t one_cv = g_cv_720 ? CV_720_SURFACE : scan_surface_stride();", act)
        # the fallbacks that reset g_cv_720 stay
        self.assertGreaterEqual(act.count("g_cv_720 = 0;"), 4)
        # scan_lin is decided after the canvas decision, so a 720 rung keeps it off
        self.assertLess(act.index("canvas_np_choose("), act.index("g_scan_lin = scan_lin_want();"))
        self.assertLess(act.index("g_scan_lin = scan_lin_want();"), act.index("if (g_cv_720) one = CV_720_SURFACE;"))
        self.assertIn("g_cv_720 ? \"late_canvas720\"", act)
        self.assertIn("if (g_cv_720) { g_attr.width = 1280u; g_attr.height = 720u; g_attr.pitchInPixel = 1280u; "
                      "g_attr.tilingMode = 1u; }", act)
        lin = between(self.main, "static int scan_lin_want(void)", "\n}\n")
        self.assertIn("|| g_cv_720) return 0;", lin)

    def test_rung(self) -> None:
        ch = between(self.main, "static int canvas_np_choose(size_t one)", "// Once per launch, after the activation")
        blk = between(ch, "if (np_720_flag() && (one == CV_720_SURFACE || form == NP_FIT_NONE)) {",
                      "np_logf(\"NETPOOL canvas decision")
        # after np_fit and poolbig: only where both said no
        self.assertLess(ch.index("form = np_fit(pl, &in);"), ch.index(blk))
        self.assertLess(ch.index("np_fit_scan("), ch.index(blk))
        self.assertIn("in.scan = ((uint64_t)CV_720_SURFACE + 0x1FFFFFu) & ~(uint64_t)0x1FFFFFu;", blk)
        self.assertIn("in.have_reserve = g_pre_mem && g_pre_size >= CV_720_SURFACE;", blk)
        self.assertIn("if (form != NP_FIT_NONE) g_cv_720 = 1;", blk)
        self.assertEqual(blk.count("np_fit(pl, &in)"), 1, "one retry")
        self.assertIn("NETPOOL 720 rung at frame %u", blk)
        self.assertIn("dm_big 0x%llx dm_64k 0x%llx", blk)
        self.assertEqual(self.main.count("canvas_np_choose("), 2)

    def test_code_group(self) -> None:
        self.assertIn('_Static_assert(CV_CODE_ALL_BYTES <= CV_DEPTH_A_OFFSET - CV_CODE_OFFSET, "np720', self.live)
        init = between(self.live, "if (__atomic_load_n(&cv_initialized_pool, __ATOMIC_ACQUIRE) != g_work) {",
                       "__atomic_store_n(&cv_initialized_pool, g_work, __ATOMIC_RELEASE);")
        blk = between(init, "if (g_cv_720 && !g_cv_lite)", "cv_pass720[i].bytes);")
        self.assertIn("memcpy(cv_ptr(CV_CODE_OFFSET) + cv_pass720[i].offset", blk)
        # the lite staging is unchanged
        self.assertIn("if (g_cv_lite)   /* the 720p passes", init)

    def test_code_group_writeback(self) -> None:
        # the code group in the pool is a non-coherent view: the 720p passes written after the netpool stage are
        # written back from the CPU cache (as netpool.h does with o->cache_flush after its own stage)
        init = between(self.live, "if (__atomic_load_n(&cv_initialized_pool, __ATOMIC_ACQUIRE) != g_work) {",
                       "__atomic_store_n(&cv_initialized_pool, g_work, __ATOMIC_RELEASE);")
        blk = between(init, "if (g_cv_720 && !g_cv_lite)", "CV_SFENCE();")
        self.assertIn("if (g_cv_np & CV_NP_CODE)", blk)
        self.assertIn("cv_np_writeback(cv_ptr(CV_CODE_OFFSET) + cv_pass720[i].offset, cv_pass720[i].bytes);", blk)
        self.assertLess(blk.index("memcpy(cv_ptr(CV_CODE_OFFSET) + cv_pass720"), blk.index("cv_np_writeback("))
        wb = between(self.live, "static inline void cv_np_writeback(", "\n}\n")
        self.assertEqual(wb.count('"mfence"'), 2)
        self.assertIn('"clflush (%0)"', wb)
        self.assertIn("a += 64u", wb)
        # canvas_np_stage no longer claims the 720p variants are never in the pool
        st = between(self.main, "// netpool thread, once, before the pool is published", "static void canvas_np_stage(")
        self.assertNotIn("720p and Y + CoCg variants live only", st)
        self.assertIn("cv_np_writeback", st)

    def test_sizes(self) -> None:
        surf = (1280 * 720 * 4 + 0x7FFF) & ~0x7FFF
        self.assertEqual(surf, 0x388000)
        self.assertEqual((surf + 0x1FFFFF) & ~0x1FFFFF, 0x400000)


if __name__ == "__main__":
    unittest.main()
