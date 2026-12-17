#!/usr/bin/env python3
"""Source tests for the PS4 Pro (Neo) tiled scanout size and the cvmap diagnostics (no toolchain needed).

On a PS4 Pro with a tiled surface (alt_tile_mode in the T#) the GPU wrote our 1080p scanout at +0x800000, +0x833000 and
+0x855000, past the 0x800000 that pitch * align64(height) * 4 gives, and faulted (CUSA04865 console run, 2026-12-10).
The scanout is now sized align256(pitch) * align128(height) * 4 (0x900000 at 1080p) on Neo + tiled, in every build.
Base PS4 and linear surfaces keep the align64 size. cvmap (the per-frame buffer map) stays dev-only.

0xa00000 once rounded to 2 MB broke every 8 MB early reserve, so the late scanout group on a Neo is now linear (scan_lin):
registered with tilingMode 1 in a group of its own, every T# into it linear (fg8_table.h make_t_ex), sized without the
Neo floor (0x800000 at 1080p). The floor stays for what is still tiled (RegisterBuffers-time mbufs, the 2-buffer history,
the late group when scan_lin is off). A reserve smaller than one scanout is released instead of staying pinned.
"""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
DEV = "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE"
FAULTS = (0x800000, 0x833000, 0x855000)


def align(v: int, a: int) -> int:
    return (v + a - 1) & ~(a - 1)


def neo_tiled_scan_bytes(neo: bool, tidx: int, pitch: int, h: int) -> int:
    """Model of main.c neo_tiled_scan_bytes()."""
    if not neo or tidx == 8 or pitch < 640 or h < 360:
        return 0
    return align(align(pitch, 256) * align(h, 128) * 4, 0x80000)


def surface_stride(neo: bool, tidx: int, pitch: int, h: int, gap: int, neo_floor: bool = True) -> int:
    """Model of main.c surface_stride_ex() for two game buffers `gap` bytes apart (no early reserve)."""
    one = gap if 0x100000 <= gap <= 0x4000000 and not gap & 0x7FFF else 0
    if pitch >= 640 and h >= 360:
        surf = align(pitch * align(h, 64) * 4, 0x80000)
        if surf >= 0x100000 and (not one or one > surf + 0x100000):
            one = surf
    neo_b = neo_tiled_scan_bytes(neo, tidx, pitch, h) if neo_floor else 0
    if one and neo_b > one:
        one = neo_b
    return 0 if one < 0x100000 or one > 0x4000000 or one & 0x7FFF else one


class TestNeoTiledScanout(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")

    def block(self, start: str) -> str:
        i = self.main.index(start)
        return self.main[i:self.main.index("\n}\n", i)]

    def test_sizes(self) -> None:
        # CUSA04865: 1920x1080, pitch 1920, game buffers 0x1100000 apart (interleaved: clamped to the computed size)
        for gap in (0x1100000, 0x800000):
            self.assertEqual(surface_stride(True, 10, 1920, 1080, gap), 0x900000, hex(gap))
            self.assertEqual(surface_stride(False, 10, 1920, 1080, gap), 0x800000, hex(gap))   # base PS4: unchanged
            self.assertEqual(surface_stride(True, 8, 1920, 1080, gap), 0x800000, hex(gap))     # linear: unchanged
        # 720p: pitch 1280 is 256-aligned and align128(720) == align64(720) == 768: the same 0x400000 on Neo and base
        self.assertEqual(surface_stride(True, 10, 1280, 720, 0x1000000), 0x400000)
        self.assertEqual(surface_stride(False, 10, 1280, 720, 0x1000000), 0x400000)
        for fault in FAULTS:
            self.assertGreaterEqual(fault, 0x800000)
            self.assertLess(fault, 0x900000)

    def test_helper_all_builds(self) -> None:
        fn = self.block("static size_t neo_tiled_scan_bytes(void)\n{")
        self.assertIn("if (!g_t_is_neo || tile_idx_now() == 8u || g_pitch < 640 || g_bh < 360) return 0;", fn)
        self.assertIn("(size_t)((g_pitch + 255u) & ~255u) * (size_t)((g_bh + 127u) & ~127u) * 4u", fn)
        self.assertIn("return (raw + 0x7FFFFu) & ~(size_t)0x7FFFFu;", fn)
        i = self.main.index("static size_t neo_tiled_scan_bytes(void)")
        last_if, last_end = self.main.rfind(DEV, 0, i), self.main.rfind("#endif", 0, i)
        self.assertGreater(last_end, last_if, "neo_tiled_scan_bytes must not be dev-gated")
        self.assertNotIn("scanpad", self.main)
        self.assertNotIn("/data/bb_probe/scanpad", self.main)

    def test_floor_in_both_allocations(self) -> None:
        fn = self.block("static size_t surface_stride_ex(int neo_floor)\n{")
        i = fn.index("size_t neo = neo_floor ? neo_tiled_scan_bytes() : 0;")
        self.assertGreater(i, fn.index("one = surf_sz;"))
        self.assertIn("if (one && neo > one) one = neo;", fn)
        self.assertLess(i, fn.index("return (one < 0x100000"))
        self.assertNotIn(DEV, fn)
        # early RegisterBuffers mbufs path (classic, not g_safe): the same floor before the stride check
        j = self.main.index("size_t neo_one = neo_tiled_scan_bytes();")
        self.assertGreater(j, self.main.index('lg("mbufs: using computed surface size'))
        self.assertLess(j, self.main.index('lg("mbufs: unexpected buffer stride'))

    def test_linear_sizes(self) -> None:
        # scan_lin on a Neo tiled 1080p title: no floor, 0x800000 fits an 8 MB early reserve (2 MB rounding keeps it)
        for gap in (0x1100000, 0x800000):
            one = surface_stride(True, 10, 1920, 1080, gap, neo_floor=False)
            self.assertEqual(one, 0x800000, hex(gap))
            self.assertEqual(align(one, 0x200000), 0x800000)
            self.assertEqual(0x800000 // one, 1)
        # the tiled floor rounded to 2 MB does not fit: the reason for scan_lin and the release fallback
        self.assertEqual(align(surface_stride(True, 10, 1920, 1080, 0x1100000), 0x200000), 0xA00000)
        self.assertEqual(0x800000 // 0xA00000, 0)

    def test_stride_split(self) -> None:
        self.assertIn("static size_t safe_surface_stride(void) { return surface_stride_ex(1); }", self.main)
        self.assertIn("static size_t scan_surface_stride(void) { return surface_stride_ex(!scan_lin_want()); }", self.main)
        # still tiled: the 2-buffer history and the onegroup copy keep the floor
        self.assertIn("alloc_pbuf_history(safe_surface_stride())", self.main)
        act = self.main[self.main.index("static void safe_try_activate(uint32_t handle)"):
                        self.main.index("\nstatic uint64_t g_pace_next = 0;")]
        # the only floor in the late activation: the history g_pbuf, written tiled outside the linear range
        self.assertEqual(act.count("safe_surface_stride()"), 1)
        self.assertEqual(act.count("scan_surface_stride()"), 10)
        self.assertIn("size_t surf1 = scan_surface_stride();", self.block("static void prodiag_log_frame120(uint32_t handle)"))

    def test_scan_lin_want(self) -> None:
        fn = self.block("static int scan_lin_want(void)\n{")
        self.assertLess(fn.index("tile_idx_now()"), fn.index("g_t_is_neo"))
        self.assertIn("if (!g_t_is_neo || g_attr.tilingMode != 0 || tidx == 8u || g_inject_on != 8 || g_cv_720) return 0;", fn)
        self.assertIn('fopen("/data/bb_probe/scan_tiled", "r")', fn)
        i = self.main.index("static int scan_lin_want(void)")
        self.assertGreater(self.main.rfind("#endif", 0, i), self.main.rfind(DEV, 0, i), "scan_lin must not be dev-gated")

    def test_scan_lin_size_format_gate(self) -> None:
        fn = self.block("static int scan_lin_want(void)\n{")
        gate = "if (g_bw > 1920 || g_bh > 1080 || (g_attr.format >> 24) == 0x88u) return 0;"
        self.assertIn(gate, fn)
        self.assertGreater(fn.index(gate), fn.index("g_cv_720) return 0;"))
        self.assertLess(fn.index(gate), fn.index("fopen("))

        def want(w: int, h: int, fmt: int) -> int:   # model of the gate, Neo tiled mode 8 title
            return 0 if w > 1920 or h > 1080 or (fmt >> 24) == 0x88 else 1
        self.assertEqual(want(3200, 1800, 0x88000000), 0)   # CUSA00557: VideoOut refused linear 0x80290001
        self.assertEqual(want(1920, 1080, 0x80000000), 1)   # CUSA04865
        self.assertEqual(want(1920, 1080, 0x88000000), 0)

    def test_late_group_linear(self) -> None:
        act = self.main[self.main.index("static void safe_try_activate(uint32_t handle)"):
                        self.main.index("\nstatic uint64_t g_pace_next = 0;")]
        want = act.index("g_scan_lin = scan_lin_want();")
        one = act.index("size_t one = scan_surface_stride();")
        log = act.index('lg("SCANOUT: neo linear=%d one=0x%zx path=%s\\n"')
        self.assertLess(want, one)
        self.assertLess(one, log)
        reg = act.index("if (g_scan_lin) g_attr.tilingMode = 1u;")
        self.assertGreater(reg, act.index("g_attr.tilingMode = 1u; }"))   # after the canvas_720 attributes
        refused = act.index("if (r1 < 0 && g_scan_lin) {")
        self.assertLess(reg, refused)
        self.assertLess(refused, act.index('safe_refuse("REGISTER FAILED")'))
        rng = act.index("g_scan_lin_hi = g_scan_lin_lo + (uint64_t)nm * (uint64_t)one;")
        self.assertGreater(rng, act.index('safe_refuse("REGISTER FAILED")'))
        self.assertLess(rng, act.index("g_mbuf_state = 1;"))
        self.assertIn("if (g_scan_lin) return 0;", self.block("static int safe_one_group("))
        self.assertIn("g_scan_lin_lo = 0; g_scan_lin_hi = 0;", self.block("static inline void __attribute__((unused)) reset_mbuf_on_early_release(void)"))
        self.assertEqual(self.main.count("scan_lin_attr(&g_ext_attr);"), 2)

    def test_history_keeps_tiled_floor(self) -> None:
        # g_pbuf is not in [g_scan_lin_lo, g_scan_lin_hi): fill_pcopy8_table writes it tiled, so on a Neo its size is
        # the tiled floor (0x900000 at 1080p), never the linear 0x800000 of the late group
        act = self.main[self.main.index("static void safe_try_activate(uint32_t handle)"):
                        self.main.index("\nstatic uint64_t g_pace_next = 0;")]
        call = "on_register_buffers_2buf(g_ngame, g_scan_lin ? safe_surface_stride() : one);"
        self.assertEqual(act.count(call), 1)
        self.assertEqual(act.count("on_register_buffers_2buf("), 1)
        self.assertGreater(act.index(call), act.index("g_scan_lin_hi = g_scan_lin_lo + (uint64_t)nm * (uint64_t)one;"))
        self.assertGreater(surface_stride(True, 10, 1920, 1080, 0x1100000),
                           surface_stride(True, 10, 1920, 1080, 0x1100000, neo_floor=False))
        # every other caller passes a size that already holds the floor (RegisterBuffers path: neo_one) or none
        for c in self.main.split("on_register_buffers_2buf(")[1:]:
            arg = c[:c.index(")")]
            self.assertIn(arg, ("int count, size_t surf_sz", "g_ngame, one", "0, 0", "g_ngame, g_scan_lin ? safe_surface_stride("),
                          arg)
        hist = self.block("static void on_register_buffers_2buf(int count, size_t surf_sz)\n{")
        self.assertIn("alloc_pbuf_history(surf_sz)", hist)

    def test_linear_range_cleared(self) -> None:
        clear = "g_scan_lin_lo = 0; g_scan_lin_hi = 0;"
        # release_early_mem: cleared before the reserve is freed when the range lies in it, whatever g_mbuf_state is
        fg = self.block("static inline void __attribute__((unused)) scan_lin_forget_pre_mem(void)\n{")
        self.assertIn("if (g_pre_mem && g_scan_lin_lo < (uint64_t)(uintptr_t)g_pre_mem + g_pre_size &&", fg)
        self.assertIn("g_scan_lin_hi > (uint64_t)(uintptr_t)g_pre_mem) {", fg)
        self.assertIn(clear, fg)
        self.assertNotIn("g_mbuf_state", fg)
        self.assertIn("#ifndef VCFG_HAS_SCAN_LIN_FORGET_PRE_MEM\n"
                      "static inline void __attribute__((unused)) scan_lin_forget_pre_mem(void) {}\n#endif", self.main)
        rel = self.block("static void release_early_mem(void)\n{")
        call = rel.index("scan_lin_forget_pre_mem();")
        self.assertLess(call, rel.index('free_dm_block(&g_pre_mem, &g_pre_mem_phys, &g_pre_size, "display");'))
        self.assertLess(call, rel.index("if (g_mbuf_state == 1) reset_mbuf_on_early_release();"))
        # the overlapped_our_mbase relocation failure (g_mbuf_state 1 -> -1)
        ov = self.main.index("if (overlapped_our_mbase && g_ext_nm >= 1) {")
        fail = self.main.index("        g_mbuf_state = -1;\n", self.main.index("RegisterBuffers auto-relocated our", ov))
        self.assertTrue(self.main.startswith("        g_mbuf_state = -1;\n        " + clear, fail))
        # the onegroup re-registration failure
        og2 = self.block("static int og2_game_reregistered(")
        self.assertIn("g_mbuf_state = -1;\n        g_ext_attr_slot = -1;\n        " + clear, og2)

    def test_release_fallback(self) -> None:
        act = self.main[self.main.index("static void safe_try_activate(uint32_t handle)"):
                        self.main.index("\nstatic uint64_t g_pace_next = 0;")]
        fb = act.index("if (!m && g_t_is_neo && g_pre_mem && g_pre_size < one) {")
        self.assertGreater(fb, act.index("if (!m && g_pre_mem && g_pre_size >= one)"))
        self.assertLess(fb, act.index("for (int n = want; !m && n >= 1;"))
        self.assertLess(fb, act.index("release_early_mem();", fb))
        # RegisterBuffers mbufs path (tiled, shares the game's group): logged and the same release
        rb = self.main.index('path=regbuf')
        rel = self.main.index("if (g_t_is_neo && one && g_pre_mem && g_pre_size < one) {", rb)
        # base PS4 keeps its reserve: no ungated release on g_pre_size < one anywhere
        self.assertNotIn("if (!m && g_pre_mem && g_pre_size < one)", self.main)
        self.assertNotIn("if (one && g_pre_mem && g_pre_size < one)", self.main)
        self.assertLess(rel, self.main.index("if (one && g_pre_mem) {", rel))
        self.assertLess(self.main.index("release_early_mem();", rel), self.main.index("if (one && g_pre_mem) {", rel))

    def test_make_t_linear_range(self) -> None:
        desc = (SRC / "fg8_table.h").read_text(encoding="utf-8")
        self.assertIn("static uint64_t g_scan_lin_lo = 0, g_scan_lin_hi = 0;", desc)
        i = desc.index("static inline void make_t_ex(")
        fn = desc[i:desc.index("\n}\n", i)]
        remap = fn.index("if (a >= g_scan_lin_lo && a < g_scan_lin_hi) tidx = 8u;")
        self.assertLess(remap, fn.index("tidx != 8"))   # before alt_tile_mode and the tile index field
        canvas = (SRC / "canvas_live.h").read_text(encoding="utf-8")
        self.assertIn("} else if (mid >= g_scan_lin_lo && mid < g_scan_lin_hi) {", canvas)

    def test_prodiag_need_uses_surface(self) -> None:
        fn = self.block("static void prodiag_log_frame120(uint32_t handle)")
        self.assertIn("size_t cv_full = cv_scan + CV_POOL_BYTES", fn)
        self.assertIn("size_t need = cv_scan + CV_POOL_BYTES", fn)

    def test_cvmap_dev_gated_bounded_and_called(self) -> None:
        i = self.main.index("static void cvmap_note(")
        gate = self.main.rindex("#if", 0, i)
        self.assertTrue(self.main.startswith(DEV, gate))
        self.assertIn("#define cvmap_note(path, game_idx, mid, tidx, slot, n) ((void)0)", self.main)
        fn = self.block("static void cvmap_note(")
        self.assertIn("if (g_cvmap_n >= CVMAP_FRAMES) return;", fn)
        self.assertIn("neo_tiled=0x%zx", fn)
        self.assertIn("#define CVMAP_FRAMES 8u", self.main)
        for call in ("cvmap_note(1u, index, mid, tidx, slot, n);", "cvmap_note(2u, u_idx, mid, tidx, slot, n);"):
            self.assertEqual(self.main.count(call), 1, call)
            self.assertLess(self.main.rindex("n = canvas_build(&mine", 0, self.main.index(call)), self.main.index(call))
        self.assertIn("g_ext_one = one;", self.main)


if __name__ == "__main__":
    unittest.main()
