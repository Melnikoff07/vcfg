#!/usr/bin/env python3
"""LOOP line (classic/source/loop_probe.h, SLOW13323): which wait sets a game's frame period while FG is on.

1. loop_probe.h compiled on the host and fed three synthetic double-buffered games (60 Hz, canvas 6 ms):
   a) the game's GPU work waits (GPU-side) until our generated frame frees its old buffer, then ~26 ms of work:
      the game submits before the release, 'game GPU done after mid shown' is constant (sd ~0), the period is
      quantized to 2/3 vblanks;
   b) the game waits on the CPU for that release, then 25 ms of CPU + 5..11 ms GPU: never submits before the release,
      'submit after mid shown' has the smallest spread;
   c) the game waits for its own GPU work of the previous frame: 'submit after own GPU done' has the smallest spread.
2. main.c / canvas_live.h wiring: the submit time is published with its seq before cv_pending_seq, the monitor
   polls the canvas label and the mid on screen, the line goes out through lgd in the CADENCE window.
"""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_pace_policy import MAIN_C, ROOT, compile_and_run, rows

LP_H = ROOT / "classic" / "source" / "loop_probe.h"
CANVAS = (ROOT / "classic" / "source" / "canvas_live.h").read_text(encoding="utf-8", errors="replace")

SIM = r"""
#include <stdio.h>
#include "loop_probe.h"
static const double VB = 16683.0;
static uint64_t next_vb(double t) { double k = (double)(uint64_t)(t / VB) + 1.0; return (uint64_t)(k * VB); }
static void run(int model, const char *tag)
{
    lp_t p = { 0 };
    double S = 100000.0, Mprev = 100000.0, Gprev = 95000.0;
    unsigned seed = 7;
    for (int k = 0; k < 120; k++) {
        seed = seed * 1103515245u + 12345u; double a = (double)((seed >> 16) % 1000);   /* noise on the true wait */
        seed = seed * 1103515245u + 12345u; double b = (double)((seed >> 16) % 6000);   /* noise elsewhere */
        double G;
        if (model == 0) { S = Mprev - 10000.0 + b; G = Mprev + 25500.0 + a; }   /* GPU-side wait on the buffer */
        else if (model == 1) { S = Mprev + 25000.0 + a; G = S + 5000.0 + b; }   /* CPU wait on the buffer */
        else { S = Gprev + 20000.0 + a; G = S + 10000.0 + b; }                  /* CPU wait on own GPU work */
        double E = G + 6000.0;
        double M = (double)next_vb(E);
        if (M < Mprev + 2 * VB) M = Mprev + 2 * VB;   /* mid 1 + real >= 1 vblank */
        lp_on_done(&p, (uint64_t)S, (uint64_t)E + 300u, 6000u);   /* the monitor sees it a little late */
        lp_on_mid(&p, (uint64_t)M);
        Mprev = M; Gprev = G;
    }
    printf("%s %u %u %.2f %.2f %.2f %.2f %.2f %.2f %.1f\n", tag, p.frames, p.before, lp_sd_ms(&p.sm), lp_sd_ms(&p.gm),
           lp_sd_ms(&p.sg), lp_avg_ms(&p.gm), lp_avg_ms(&p.em), lp_avg_ms(&p.per), lp_avg_ms(&p.sm));
    char b[384];
    int n = lp_format(b, sizeof(b), &p, 6000u);
    printf("%s_len %d\n", tag, n);
}
int main(void) { run(0, "gpuwait"); run(1, "cpuwait"); run(2, "ownwait"); return 0; }
"""


class LoopProbe(unittest.TestCase):
    def setUp(self):
        self.assertTrue(LP_H.exists(), "classic/source/loop_probe.h missing")

    def test_models(self):
        r = {k: [float(x) for x in v.split()] for k, v in rows(compile_and_run(SIM)).items()}
        fr, before, sd_sm, sd_gm, sd_sg, gm, em, per, sm = r["gpuwait"]
        self.assertGreaterEqual(fr, 110)
        self.assertEqual(before, fr, "GPU-side wait: every submit comes before the buffer is freed")
        self.assertLess(sd_gm, min(sd_sm, sd_sg) + 0.01)
        self.assertAlmostEqual(gm, 26.3, delta=0.3)   # 25.5 + noise 0.5 + monitor lag 0.3
        self.assertGreater(per, 33.0)
        fr, before, sd_sm, sd_gm, sd_sg, *_ = r["cpuwait"]
        self.assertEqual(before, 0)
        self.assertLess(sd_sm, min(sd_gm, sd_sg))
        fr, before, sd_sm, sd_gm, sd_sg, *_ = r["ownwait"]
        self.assertLess(sd_sg, min(sd_sm, sd_gm))
        for k in ("gpuwait_len", "cpuwait_len", "ownwait_len"):
            self.assertLess(r[k][0], 383, "LOOP line must fit the 384-byte log buffer")

    def test_wiring(self):
        self.assertIn('#include "loop_probe.h"', MAIN_C)
        i_sub = CANVAS.find("__atomic_store_n(&cv_lp_sub_seq, seq")
        i_pend = CANVAS.find("__atomic_store_n(&cv_pending_seq, seq, __ATOMIC_RELEASE);", i_sub)
        self.assertTrue(0 <= i_sub < i_pend, "submit time published before cv_pending_seq")
        self.assertIn("cv_lp_canvas_us", CANVAS)
        mon = MAIN_C[MAIN_C.find("static void *mon_thread"):]
        self.assertRegex(mon, r"lp_on_done\(&g_lp")
        self.assertRegex(mon, r"lp_on_mid\(&g_lp, fs\.processTime\)")
        self.assertRegex(mon, r'lp_format\(lpb[^;]*;\s*lgd\("%s", lpb\)')
        # the game's thread gets nothing new: lp_* only in the monitor thread
        flip = MAIN_C[MAIN_C.find("int32_t sceGnmSubmitAndFlipCommandBuffers_hook"):]
        flip = flip[:flip.find("\n}\n")]
        self.assertNotIn("lp_on", flip)


if __name__ == "__main__":
    unittest.main()
