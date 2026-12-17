#!/usr/bin/env python3
"""Source tests for the field-log crash fixes (no toolchain needed).

1. Frame-120 safe-mode step rotates crash-<CUSA>.txt to crash-<CUSA>.prev.txt instead of deleting it.
2. PS4 Pro watchdog black_frame does not trip on a dark game scene (luma ~4/255, mid samples all zero).
3. Builds embed a short git sha (-DVCFG_GIT_SHA), falling back to "unknown".
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def rd(*p: str) -> str:
    return (ROOT.joinpath(*p)).read_text(encoding="utf-8")


class TestCrashfixFieldlogs(unittest.TestCase):
    def test_crash_report_rotated(self) -> None:
        main = rd("classic", "source", "main.c")
        i = main.index('snprintf(cpath, sizeof(cpath), LOG_DIR "/crash-%s.txt", g_title_id);')
        blk = main[i - 200:i + 900]
        self.assertIn('LOG_DIR "/crash-%s.prev.txt"', blk)
        self.assertIn("boot_rotate_prev(cpath, ppath)", blk)   # rotates only if crash-<id>.txt exists
        self.assertNotIn("sceKernelUnlink", blk)               # a healthy boot must not delete the older .prev
        bs = rd("classic", "source", "boot_stage.h")
        h = bs[bs.index("static int boot_rotate_prev("):]
        h = h[:h.index("\n}\n")]
        self.assertNotIn("sceKernelUnlink", h)
        self.assertLess(h.index("sceKernelOpen(src"), h.index("sceKernelRename(src, dst)"))
        # the rotation site and ss_prev_crash_read (PR #1: sceKernelStat only, never deletes)
        self.assertEqual(main.count('LOG_DIR "/crash-%s.txt", g_title_id'), 2)
        rd_fn = main[main.index("static int ss_prev_crash_read(void)"):]
        self.assertNotIn("sceKernelUnlink", rd_fn[:rd_fn.index("\n}\n")])

    def test_black_frame_ignores_dark_scene(self) -> None:
        h = rd("classic", "source", "prodiag.h")
        luma_min = int(re.search(r"PRO_WD_LUMA_MIN\s+(\d+)u", h).group(1))
        consec = int(re.search(r"PRO_WD_BLACK_CONSEC\s+(\d+)u", h).group(1))
        self.assertGreater(luma_min, 139180)          # field log: tripped at luma=139180 (~4/255)
        self.assertGreaterEqual(luma_min, 16 * 32400)  # >= 16/255 mean over 240x135
        self.assertGreaterEqual(consec, 30)

    def test_build_embeds_git_sha(self) -> None:
        self.assertIn("-DVCFG_GIT_SHA=$GITSHA", rd("classic", "build.sh"))


if __name__ == "__main__":
    unittest.main()
