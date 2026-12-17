"""Crops of one PC val triplet: truth | GMV | m2q | vq | vq weight of WA1 (x255), at the 3 places where vq differs most
from m2q (64x64 mean). Usage: look.py M2Q_RUN VQ_RUN OUT_DIR BURST K"""
import sys
from pathlib import Path
import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
import vq
import core as C
import evaluate as E


@torch.no_grad()
def main():
    m2q, vqn = E.load_net(sys.argv[1]), vq.load_net(sys.argv[2])
    out = Path(sys.argv[3]); out.mkdir(parents=True, exist_ok=True)
    b, k = sys.argv[4], int(sys.argv[5])
    g = C.to_gpu(C.load_burst(C.DUMPS / b))
    t = C.triplet(g, k)
    c, z, sc, holes = E.all_cands(t)
    o_m = E.run_net(m2q, c, t, z, sc, holes)[0]
    cc, f, hl = vq.all_inputs(t, vqn.variant)       # the net's own inputs (vq2: bilinear WA1)
    o_v, w = vqn(cc[None], f[None], hl[None])
    o_v, w = o_v[0].clamp(0, 1), w[0]
    o_g = C.gmv(t)[0]
    G = t['G']
    for n, o in (('GMV', o_g), ('m2q', o_m), ('vq', o_v)):
        print(n, 'L1x255 %.3f' % float((o - G).abs().mean() * 255))
    d = F.avg_pool2d((o_v - o_m).abs().mean(0)[None, None], 64, 32)[0, 0]
    img = lambda a: (a.clamp(0, 1).permute(1, 2, 0).cpu().numpy() * 255 + .5).astype(np.uint8)  # noqa: E731
    wa = w[4:5].expand(3, -1, -1)
    for j in range(3):
        idx = int(d.argmax()); yy, xx = divmod(idx, d.shape[1])
        d[max(0, yy - 4):yy + 5, max(0, xx - 4):xx + 5] = 0
        y0, x0 = min(yy * 32, 1080 - 192), min(xx * 32, 1920 - 192)
        tiles = [img(a[:, y0:y0 + 192, x0:x0 + 192]) for a in (G, o_g, o_m, o_v, wa)]
        im = np.concatenate(tiles, 1)
        Image.fromarray(im).resize((im.shape[1] * 2, im.shape[0] * 2), Image.NEAREST).save(out / f'{b}_k{k}_{j}.png')


if __name__ == '__main__':
    main()
