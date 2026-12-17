#!/usr/bin/env python3
"""Tests for the dev-only frame thumbnail (classic/source/thumb_live.h + THUMB in main.c).

The sampler and motion metric are compiled in a C harness (gcc / cc / clang on PATH; skipped when none); the main.c
wiring is checked from source (dev gate, every 60 flips, no THUMB symbol outside the gate).
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
DEV = "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE"

HARNESS = r"""
#define VCFG_DEV_REMOTE 1
#include <stdio.h>
#include <stdlib.h>
#include "thumb_live.h"

static uint32_t *mk(uint32_t pitch, uint32_t h, uint32_t px)
{
    uint32_t *b = malloc((size_t)pitch * h * 4u);
    for (size_t i = 0; i < (size_t)pitch * h; i++) b[i] = px;
    return b;
}

int main(void)
{
    uint8_t a[THUMB_N], b[THUMB_N], guard[THUMB_N];
    /* constant frame: same luma everywhere, motion 0 against itself */
    uint32_t *f1 = mk(1920, 1080, 0x00808080u);
    if (!thumb_sample(f1, 1920, 1080, 1920, a) || !thumb_sample(f1, 1920, 1080, 1920, b)) return 1;
    if (thumb_motion_x100(a, b) != 0 || thumb_mean(a) != 128) return 2;
    /* changed frame */
    uint32_t *f2 = mk(1920, 1080, 0x00FFFFFFu);
    if (!thumb_sample(f2, 1920, 1080, 1920, b)) return 3;
    if (thumb_motion_x100(a, b) != (127u * 100u) || thumb_mean(b) != 255) return 4;
    /* luma weights: pure red / green / blue */
    uint32_t px[3] = { 0xFF0000u, 0x00FF00u, 0x0000FFu };
    uint32_t want[3] = { (255u * 77u) >> 8, (255u * 150u) >> 8, (255u * 29u) >> 8 };
    for (int i = 0; i < 3; i++) {
        uint32_t *f = mk(64, 36, px[i]);
        if (!thumb_sample(f, 64, 36, 64, a) || a[0] != want[i] || a[THUMB_N - 1] != want[i]) return 5;
        free(f);
    }
    /* odd W/H, pitch > W: sample reads stay inside pitch*h (a guard pixel row past h must not be read) */
    uint32_t W = 1001, H = 563, P = 1024;
    uint32_t *f3 = mk(P, H + 1, 0x00202020u);
    for (size_t i = (size_t)P * H; i < (size_t)P * (H + 1); i++) f3[i] = 0x00FFFFFFu;     /* past the surface */
    for (uint32_t y = 0; y < H; y++) for (uint32_t x = W; x < P; x++) f3[(size_t)y * P + x] = 0x00FFFFFFu; /* pitch pad */
    if (!thumb_sample(f3, W, H, P, a)) return 6;
    for (uint32_t i = 0; i < THUMB_N; i++) if (a[i] != (0x20u * 256u) / 256u) return 7;
    /* tiny surface (smaller than the grid) */
    uint32_t *f4 = mk(7, 5, 0x00404040u);
    if (!thumb_sample(f4, 7, 5, 7, a) || thumb_mean(a) != 0x40) return 8;
    /* null buffer / zero size / pitch < w: returns 0 and leaves the output alone */
    for (uint32_t i = 0; i < THUMB_N; i++) guard[i] = 0xA5;
    if (thumb_sample(NULL, 1920, 1080, 1920, guard)) return 9;
    if (thumb_sample(f1, 0, 1080, 1920, guard)) return 10;
    if (thumb_sample(f1, 1920, 0, 1920, guard)) return 11;
    if (thumb_sample(f1, 1920, 1080, 1000, guard)) return 12;
    for (uint32_t i = 0; i < THUMB_N; i++) if (guard[i] != 0xA5) return 13;
    puts("ok");
    return 0;
}
"""


class TestThumb(unittest.TestCase):
    def test_c_harness(self) -> None:
        cc = next((shutil.which(c) for c in ("gcc", "cc", "clang") if shutil.which(c)), None)
        if not cc:
            self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory() as d:
            c, exe = pathlib.Path(d) / "h.c", pathlib.Path(d) / "h"
            c.write_text(HARNESS)
            subprocess.run([cc, "-Wall", "-Wextra", "-Werror", "-I", str(SRC), "-o", str(exe), str(c)], check=True)
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)

    def test_main_wiring(self) -> None:
        main = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
        hdr = (SRC / "thumb_live.h").read_text(encoding="utf-8").replace("\r\n", "\n")
        i = main.index("static void thumb_note(")
        self.assertTrue(main.startswith(DEV, main.rindex("#if", 0, i)))
        self.assertIn("#define THUMB_EVERY 60u", main)
        self.assertIn("#define THUMB_PGM_EVERY 5u", main)
        self.assertIn("#define THUMB_NOTE(idx, src) ((void)0)", main)
        self.assertEqual(main.count('THUMB_NOTE(index, "game");'), 1)
        self.assertIn("sceKernelVirtualQuery", main[i:main.index("\n}\n", i)])
        self.assertTrue(hdr.startswith("/*") and DEV in hdr)
        # every THUMB / thumb_ use in main.c sits inside the dev gate (or is the release no-op macro)
        gate_lo = main.rindex("#if", 0, i)
        gate_hi = main.index("#else", i)
        for j in [k for k in range(len(main)) if main.startswith("THUMB", k) or main.startswith("thumb_", k)]:
            if gate_lo <= j < gate_hi:
                continue
            line = main[main.rfind("\n", 0, j) + 1:main.index("\n", j)]
            self.assertTrue("THUMB_NOTE" in line or "thumb_live.h" in line, line)

    def test_crlf(self) -> None:
        self.assertIn(b"\r\n", (SRC / "thumb_live.h").read_bytes())


if __name__ == "__main__":
    unittest.main()
