#!/usr/bin/env python3
"""Source tests for classic_lean (/data/bb_probe/classic_lean): one classic mid and an 8 MB early reserve (no toolchain).

Memory diet S6 (the reverted experiments E1 + E2 behind a flag): classic takes at most one mid buffer at
RegisterBuffers (8 MB at 1080p instead of 2-6) and plugin_load starts the early display reserve at 8 MB instead of
32 MB (the stream_3buf / CUSA10249 / CUSA06782 size). L1 model: plugin DirectMemory mean 20.5 -> 9.0 MB, arena shave
281 -> 197 MB over 113 traces. Without the flag nothing changes.
"""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"


def between(s: str, a: str, b: str) -> str:
    i = s.index(a)
    return s[i:s.index(b, i)]


class TestClassicLean(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_flag(self) -> None:
        fn = between(self.main, "static int classic_lean_read(void)\n{", "\n}\n")
        self.assertIn('sceKernelOpen(LOG_DIR "/classic_lean", 0, 0)', fn)
        self.assertIn("static int g_classic_lean = 0;", self.main)
        # defined before both users
        self.assertLess(self.main.index("static int classic_lean_read(void)"),
                        self.main.index("int32_t sceVideoOutRegisterBuffers_hook("))

    def test_early_reserve(self) -> None:
        load = self.main[self.main.index("plugin_load(s32 argc"):]
        rd = load.index("g_classic_lean = classic_lean_read();")
        blk = load.index("if ((m == 4 || m >= 6) && !g_bench_enabled && !late_alloc) {")
        self.assertLess(rd, blk, "read before the early reserve, also when it is skipped (cap at RegisterBuffers)")
        self.assertIn('STAGE("classic_lean: " LOG_DIR "/classic_lean present', load[rd:blk])
        self.assertIn("const size_t try_sz[3] = { 0x2000000u, 0x1000000u, 0x800000u };", load)
        # the 8 MB start only where the scanout fits it: a Pro scanout can exceed 8 MB (hi_res, Neo tiled), the
        # reserve would be released at RegisterBuffers -> the 32 MB start stays there
        self.assertIn("int lean_early = g_classic_lean && g_is_neo <= 0;", load[rd:blk])
        self.assertLess(load.index("g_is_neo = sceKernelIsNeoMode() ? 1 : 0;"), rd, "g_is_neo known before")
        self.assertIn("int start_ti = (lean_early || stream_3buf_early || cusa10249_audio_fix() || is_cusa06782()) "
                      "? 2 : 0;", load)
        self.assertNotIn("(g_classic_lean || stream_3buf_early", load)
        self.assertEqual(self.main.count("g_classic_lean = "), 2, "declaration + the one plugin_load write")

    def test_mid_cap(self) -> None:
        hook = between(self.main, "int32_t sceVideoOutRegisterBuffers_hook(", "\n}\n")
        cap = hook.index("if (max_extra > cap_extra) max_extra = cap_extra;")
        lean = hook.index("if (g_classic_lean && !want_pcopy && max_extra > 1) {")
        self.assertLess(hook.index("int want_pcopy = "), lean)
        self.assertNotIn("if (g_classic_lean && max_extra > 1)", hook, "present copy keeps its mids")
        self.assertLess(cap, lean)
        self.assertLess(lean, hook.index("size_t rd_total = (one * (size_t)(mem_tight ? 1 : max_extra)"))
        self.assertIn('lg("classic_lean: mid buffers capped at 1 (was %d)\\n", max_extra);', hook)
        self.assertIn("max_extra = 1;", hook[lean:lean + 300])

    def test_late_cap(self) -> None:
        act = between(self.main, "static void safe_try_activate(uint32_t handle)", "static uint64_t g_pace_next")
        want = act.index("int want = g_canvas_mode ? 1 : (want_pcopy ? (hi_res ? 4 : 6)")
        lean = act.index("if (g_classic_lean && !want_pcopy && want > 1) {")
        self.assertLess(want, lean)
        self.assertLess(lean, act.index("if (want > avail_idx) want = avail_idx;"))
        self.assertIn('lg("classic_lean: late mid buffers capped at 1 (was %d)\\n", want);', act)
        self.assertIn("want = 1;", act[lean:lean + 200])


if __name__ == "__main__":
    unittest.main()
