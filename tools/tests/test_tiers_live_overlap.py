#!/usr/bin/env python3
"""tiers.check_tiers_layout live-interval check: a private tr: V# may not share bytes with a buffer live at the same
time along lite_order / cheap_order. The default layout passes; tr:pyr_c moved onto tr:pyr_img is rejected
(tr_box_pyr writes pyr_c while later tr_lk_pyr iterations still read pyr_img)."""
import sys
import unittest
from pathlib import Path

CANVAS = Path(__file__).resolve().parents[2] / 'classic' / 'canvas'

try:
    import numpy  # noqa: F401
    HAVE_NUMPY = True
except ImportError:
    HAVE_NUMPY = False


@unittest.skipUnless(HAVE_NUMPY, 'numpy missing')
class TiersLiveOverlap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(CANVAS))
        import build as B
        import tiers as TR
        cls.B, cls.TR = B, TR
        # the default build.py flags (--thin-mid --stationary --edge-history --depth-fg --mv-fg --pcnet)
        depth = dict(K=.45, M=.004, NW=(1.0, 0.0), win=1, step=4)
        buffers, steps = B.make_graph((64, 72, 56, 40, 24), (4, 8, 8, 8, 8), True, True, depth, True, True)
        work = B.allocate(buffers)
        gmv = B.place_gmv(buffers, steps, work, 0)
        pcb = B.place_pc(buffers, steps, work, gmv, 0)
        cls.layout = (buffers, steps, work, gmv, pcb)

    def test_default_layout_passes(self):
        self.TR.check_tiers_layout(*self.layout)

    def test_pyr_c_on_pyr_img_rejected(self):
        spec = self.TR.TR_VBUF_SPEC
        img = next(x for x in spec if x[0] == 'pyr_img')
        try:
            self.TR.TR_VBUF_SPEC = tuple((n, img[1], sz, k) if n == 'pyr_c' else (n, o, sz, k) for n, o, sz, k in spec)
            with self.assertRaises(AssertionError) as cm:
                self.TR.check_tiers_layout(*self.layout)
            self.assertIn('live overlap', cm.exception.args[0])
        finally:
            self.TR.TR_VBUF_SPEC = spec


if __name__ == '__main__':
    unittest.main()
