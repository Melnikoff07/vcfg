#!/usr/bin/env python3
"""Source tests for ring_auto (/data/bb_probe/ring_auto): the ring modes without the canvas_ring list (no toolchain).

Memory diet S3: the lite ring (2) and the pc-lite ring (4) read frame A from the game's previous buffer instead of an
8 MB history. They were only for titles listed in canvas_ring. With the flag they are also open to any title on a
2/3/4-buffer ring when neither the full nor the lite-with-history pool fits; LOG_DIR/ring_deny-<CUSA> keeps a title off.
canvas_ring stays a force (3/4-buffer rings only). Without the flag nothing changes.

A 2-buffer ring (g_ngame 2 or g_runtime_2buf) is safe: the canvas DCB ends with EOP + WAIT_REG_MEM, so the game's next
frame cannot write A before the canvas reads finish. canvas_ring_a (host-compiled below) takes n = 2 there, only with
ring_auto. ring_prefer (/data/bb_probe/ring_prefer, a second flag) tries the ring layout before the lite history, so the
game keeps the 8 MB of the history. In ring mode B is the next A: the canvas overlay is drawn on mid only.
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"


def between(s: str, a: str, b: str) -> str:
    i = s.index(a)
    return s[i:s.index(b, i)]


class TestRingAuto(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_flag_and_deny(self) -> None:
        fn = between(self.main, "static int canvas_ring_auto(void)\n{", "\n}\n")
        self.assertIn('sceKernelOpen(LOG_DIR "/ring_auto", 0, 0)', fn)
        self.assertIn('LOG_DIR "/ring_deny-%s", g_title_id', fn)
        self.assertIn("static int on = -1;", fn)
        self.assertIn("canvas ring_auto: %s", fn)
        # the deny file is read only when the flag is on, and turns it off
        self.assertLess(fn.index('"/ring_auto"'), fn.index('"/ring_deny-%s"'))
        self.assertIn("on = 0;", fn)

    def test_ring_ok(self) -> None:
        fn = between(self.main, "static int canvas_ring_ok(void)\n{", "\n}\n")
        # canvas_ring as before: 3/4-buffer rings that are not 2-buffer ones
        self.assertIn("if (g_ngame >= 3 && g_ngame <= 4 && !g_runtime_2buf && canvas_ring_listed()) return 1;", fn)
        # ring_auto: 2/3/4 game buffers, a 2-buffer ring too
        self.assertIn("return g_ngame >= 2 && g_ngame <= 4 && canvas_ring_auto();", fn)
        # the list is asked first: a listed title never reads ring_auto (a force)
        self.assertLess(fn.index("canvas_ring_listed()"), fn.index("canvas_ring_auto()"))
        auto = between(self.main, "static int canvas_ring_auto(void)\n{", "\n}\n")
        self.assertIn("g_cv_ring_auto = on;", auto)
        self.assertIn("on a 2/3/4-buffer ring", auto)

    def test_ring_prefer(self) -> None:
        fn = between(self.main, "static int canvas_ring_prefer(void)\n{", "\n}\n")
        self.assertIn('sceKernelOpen(LOG_DIR "/ring_prefer", 0, 0)', fn)
        self.assertIn("static int on = -1;", fn)
        self.assertIn("canvas ring_prefer: on", fn)
        lite = between(self.main, "static int canvas_lite_choose(size_t one, int force_pcl)", "\n}\n")
        self.assertIn("int prefer = ring_ok && canvas_ring_prefer();", lite)
        # with ring_prefer the ring before the history; without it, as before (history, then ring)
        self.assertLess(lite.index("if (prefer && canvas_dm_fits(one, CV_LITE_POOL_RING)) mode = 2;"),
                        lite.index("else if (canvas_dm_fits(one, CV_LITE_POOL_HIST)) mode = 1;"))
        self.assertLess(lite.index("(prefer && canvas_dm_fits(one, CV_PCL_POOL_RING)) ? 4 : canvas_dm_fits(one, CV_PCL_POOL_HY) ? 3"),
                        lite.index("(ring_ok && canvas_dm_fits(one, CV_PCL_POOL_RING)) ? 4 : 0"))

    def test_osd_mid_only_in_ring(self) -> None:
        fn = between(self.main, "static uint32_t cv_osd_splice_canvas_dcb(", "\n}\n")
        self.assertIn("(g_cv_lite == 2 || g_cv_lite == 4) ? 1u /*mid*/ : 3u /*mid + B*/", fn)

    def test_ring_a_two_buffers(self) -> None:
        live = (SRC / "canvas_live.h").read_text(encoding="utf-8")
        fn = between(live, "static int canvas_ring_a(uint32_t b_index)\n{", "\n}\n") + "\n}\n"
        self.assertIn("if (!g_cv_ring_auto) return -1;", fn)
        cc = next((shutil.which(c) for c in ("clang", "cc", "gcc") if shutil.which(c)), None)
        if not cc:
            self.skipTest("no host C compiler")
        src = (
            "#include <stdint.h>\n#include <stdio.h>\n"
            "static int g_ngame, g_runtime_2buf, g_cv_ring_auto, g_mbase = 16;\n"
            "static uint32_t g_flip_ring_cnt, g_flip_ring_hist[8];\n" + fn +
            "static int run(int ng, int r2, int ra, const uint32_t *h, uint32_t c, uint32_t b) {\n"
            "    g_ngame = ng; g_runtime_2buf = r2; g_cv_ring_auto = ra; g_flip_ring_cnt = c;\n"
            "    for (uint32_t i = 0; i < c; ++i) g_flip_ring_hist[i & 7u] = h[i];\n"
            "    return canvas_ring_a(b);\n}\n"
            "int main(void) {\n"
            "    static const uint32_t r2[] = {0, 1, 0, 1}, r3[] = {0, 1, 2, 0, 1, 2}, bad[] = {0, 1, 1, 1};\n"
            "    printf(\"%d %d %d %d %d %d %d %d\\n\",\n"
            "           run(2, 0, 0, r2, 4, 1),\n"   # 2 buffers, ring_auto off: no A
            "           run(2, 0, 1, r2, 4, 1),\n"   # 2 buffers, ring_auto: A = 0
            "           run(3, 1, 1, r2, 4, 1),\n"   # 3 registered, 2-buffer ring at runtime, ring_auto: A = 0
            "           run(3, 1, 0, r2, 4, 1),\n"   # the same without ring_auto (canvas_ring): no A, as before
            "           run(2, 0, 1, r2, 3, 0),\n"   # fewer than 4 flips: no A
            "           run(2, 0, 1, bad, 4, 1),\n"  # not in turn: no A
            "           run(3, 0, 0, r3, 6, 2),\n"   # 3-buffer ring as before: A = 1
            "           run(3, 0, 1, r3, 6, 2));\n"
            "    return 0;\n}\n"
        )
        with tempfile.TemporaryDirectory() as d:
            c = pathlib.Path(d) / "ring_a.c"
            c.write_text(src, encoding="utf-8")
            exe = pathlib.Path(d) / "ring_a"
            r = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(c), "-o", str(exe)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout.split()
        self.assertEqual(out, ["-1", "0", "0", "-1", "-1", "-1", "1", "1"])

    def test_users(self) -> None:
        lite = between(self.main, "static int canvas_lite_choose(size_t one, int force_pcl)", "\n}\n")
        self.assertIn("int ring_ok = canvas_ring_ok(), mode = 0;", lite)
        # the ring only after the history form did not fit
        self.assertLess(lite.index("if (canvas_dm_fits(one, CV_LITE_POOL_HIST)) mode = 1;"),
                        lite.index("else if (ring_ok && canvas_dm_fits(one, CV_LITE_POOL_RING)) mode = 2;"))
        self.assertIn("(ring_ok && canvas_dm_fits(one, CV_PCL_POOL_RING)) ? 4", lite)
        short = between(self.main, "static void ladder_record_cv_shortfall(size_t one, const char *why)", "\n}\n")
        self.assertIn("int ring_ok = flex_ok && canvas_ring_ok();", short)
        # canvas_lite_choose runs only where the full pool does not fit
        act = between(self.main, "static void safe_try_activate(uint32_t handle)", "static uint64_t g_pace_next")
        self.assertIn("!one_cv || !canvas_dm_fits(one_cv, CV_POOL_BYTES)) {\n            g_cv_lite = canvas_lite_choose(", act)
        self.assertEqual(self.main.count("canvas_ring_listed()"), 1)


if __name__ == "__main__":
    unittest.main()
