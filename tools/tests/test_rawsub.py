#!/usr/bin/env python3
"""Freeze diagnostics of the classic engine (classic/source/rawsub_stat.h, wired in classic/source/main.c).

1. rawsub_stat.h compiled on the host: bucket edges, max, window take/reset, the stall counter sequence.
2. main.c call sites (static checks): every raw submit is wrapped, the io thread logs RAWSUB, the scan-only stall
   detector runs when the monitor is off, mon_thread goes through stall_step, no allocation in the new code.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN_C = ROOT / "classic" / "source" / "main.c"
SRC = ROOT / "classic" / "source"
HDR = SRC / "rawsub_stat.h"

HARNESS = r"""
#include <stdio.h>
#include "rawsub_stat.h"
int main(void)
{
    const uint64_t F = 1000000ull;   /* 1 tick = 1 us */
    static const uint32_t us[] = { 0, 249, 250, 999, 1000, 1999, 2000, 3999, 4000, 7999, 8000, 15999, 16000, 49999, 50000, 900000 };
    for (unsigned i = 0; i < sizeof(us) / sizeof(us[0]); i++) printf("B %u %u\n", us[i], rawsub_bucket(us[i]));
    rawsub_t r = {0}, o = {0};
    rawsub_note(&r, 100, F); rawsub_note(&r, 5000, F); rawsub_note(&r, 600000, F); rawsub_note(&r, 300, F);
    printf("N %u max %u h", r.n, r.max_t);
    for (int i = 0; i < 8; i++) printf(" %u", r.hist[i]);
    printf("\n");
    rawsub_take(&r, &o);
    printf("T %u max %u after %u %u %u\n", o.n, o.max_t, r.n, r.max_t, r.hist[2]);
    printf("TICKS %u\n", rawsub_us(2500, 2500000ull));   /* 1000 us at 2.5 MHz */
    stall_t s = {0, 0}; uint32_t w = 9; int ev;
    uint32_t seq[] = { 0, 5, 5, 5, 5, 5, 5, 5, 6, 6, 7 };
    for (unsigned i = 0; i < sizeof(seq) / sizeof(seq[0]); i++) { ev = stall_tick(&s, seq[i], &w); printf("S %u %d %u\n", seq[i], ev, w); }
    return 0;
}
"""


def run_harness():
    cc = shutil.which("clang") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler")
    with tempfile.TemporaryDirectory() as td:
        src = pathlib.Path(td) / "h.c"
        src.write_text(HARNESS, encoding="utf-8")
        exe = pathlib.Path(td) / "h"
        subprocess.run([cc, "-O0", "-Wall", "-Werror", "-I" + str(SRC), str(src), "-o", str(exe)], check=True)
        return subprocess.run([str(exe)], check=True, capture_output=True).stdout.decode()


class RawsubHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run_harness().splitlines()

    def test_bucket_edges(self):
        got = {int(l.split()[1]): int(l.split()[2]) for l in self.out if l.startswith("B ")}
        want = {0: 0, 249: 0, 250: 1, 999: 1, 1000: 2, 1999: 2, 2000: 3, 3999: 3, 4000: 4, 7999: 4, 8000: 5,
                15999: 5, 16000: 6, 49999: 6, 50000: 7, 900000: 7}
        self.assertEqual(got, want)

    def test_count_and_max(self):
        line = next(l for l in self.out if l.startswith("N "))
        self.assertEqual(line, "N 4 max 600000 h 1 1 0 0 1 0 0 1")

    def test_window_reset(self):
        line = next(l for l in self.out if l.startswith("T "))
        self.assertEqual(line, "T 4 max 600000 after 0 0 0")

    def test_tick_conversion(self):
        self.assertIn("TICKS 1000", self.out)

    def test_stall_sequence(self):
        rows = [l.split()[1:] for l in self.out if l.startswith("S ")]
        # flips 0 never stalls; 5 repeats -> windows 1,2(SNAP),3,4,5(SNAP),6; the move to 6 recovers after 6
        ev = [int(r[1]) for r in rows]
        win = [int(r[2]) for r in rows]
        self.assertEqual(ev, [0, 0, 0, 1, 0, 0, 1, 0, 2, 0, 0])
        self.assertEqual(win, [0, 0, 1, 2, 3, 4, 5, 6, 6, 1, 1])


class MainCallSites(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = MAIN_C.read_text(encoding="utf-8", errors="replace")

    def test_no_bare_raw_vo_calls(self):
        calls = re.findall(r"HOOK_CONTINUE\(sceVideoOutSubmitFlip,", self.src)
        self.assertEqual(len(calls), 2, "vo_submit_flip_raw and the nested pass-through call the raw entry")
        self.assertEqual(len(re.findall(r"vo_submit_flip_raw\(", self.src)), 8)

    def test_nested_pass_through_not_double_counted(self):
        # Inside a gnm hook the raw time is already counted there: the nested VideoOut flip must not go
        # through vo_submit_flip_raw (it would overwrite g_raw_enter_t and add to g_raw_acc_t twice).
        i = self.src.index("int32_t sceVideoOutSubmitFlip_hook(")
        j = self.src.index("gv_note_submit(4, 0, NULL);", i)
        body = self.src[i:j]
        self.assertRegex(body, r"int32_t vr = vcfg_in_submit_get\(\)\s*\?\s*HOOK_CONTINUE\(sceVideoOutSubmitFlip,"
                               r"[^;]*:\s*vo_submit_flip_raw\(handle, index, mode, arg\);")
        raw = self.src.index("static int32_t vo_submit_flip_raw(")
        raw_end = self.src.index("}", raw)
        self.assertIn("HOOK_CONTINUE(sceVideoOutSubmitFlip,", self.src[raw:raw_end])

    def test_gnm_raw_wrapped(self):
        self.assertIn("rs_raw_end(&g_rs_gnm, 1u, t0)", self.src)
        self.assertIn("rs_raw_end(&g_rs_vo, 2u, t0)", self.src)

    def test_io_logs_rawsub(self):
        self.assertIn("RAWSUB 10s gnm", self.src)
        self.assertIn("RAWSUB SLOW", self.src)
        self.assertRegex(self.src, r"if \(!g_mon_on && io_now - st_t >= 2000000ull\)")
        self.assertIn('stall_step(&st_io, g_flips + g_vo_submit_flips, &fs2, "io")', self.src)

    def test_mon_uses_stall_step(self):
        self.assertIn('stall_step(&stall_mon, g_flips + g_vo_submit_flips, &fs, "mon")', self.src)
        self.assertNotIn("stall_win_cnt", self.src)
        self.assertIn("where=%s", self.src)

    def test_no_allocation(self):
        i = self.src.index("static void stall_step(")
        j = self.src.index("static void *io_thread(", i)
        for tok in ("malloc", "calloc", "realloc", "mmap", "sceKernelAllocate"):
            self.assertNotIn(tok, self.src[i:j])
        h = HDR.read_text(encoding="utf-8")
        for tok in ("malloc", "usleep", "pthread"):
            self.assertNotIn(tok, h)


if __name__ == "__main__":
    unittest.main()
