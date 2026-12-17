"""Synthetic 1920x1080 benchmark clip for the classic-vs-canvas tooling smoke test.

Usage: python -I tools/bench/synth_clip.py <out_dir> [--triplets 3] [--pan 4] [--obj 10] [--size 1920x1080]
Writes NNNN_a.png / NNNN_gt.png / NNNN_b.png (RGB16) + hud_mask.png: a smooth multi-scale texture panning --pan px per
60 fps frame (sub-pixel exact: rendered from the continuous function, not resampled), a textured box moving --obj px
per frame the other way, and a static HUD bar. GT is the true middle frame (t + 1 of the a = t, b = t + 2 steps).
"""
import argparse
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from pngio import save16


def texture(x, y, seed):
    rng = np.random.default_rng(seed)
    v = np.zeros(np.broadcast(x, y).shape + (3,))
    for k in range(10):
        f = 2 * np.pi / rng.uniform(12, 240)
        th = rng.uniform(0, np.pi)
        ph = rng.uniform(0, 2 * np.pi, 3)
        amp = rng.uniform(0.3, 1.0, 3) / (k + 1) ** 0.5
        arg = f * (x * np.cos(th) + y * np.sin(th))
        v += amp * np.sin(arg[..., None] + ph)
    return 0.5 + 0.18 * v / np.abs(v).max()


def frame(t, w, h, pan, obj):
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    img = texture(x + pan * t, y + 0.25 * pan * t, 1)
    bx, by, bw, bh = int(0.6 * w - obj * t), int(0.35 * h), w // 6, h // 4
    x0, x1 = max(bx, 0), min(bx + bw, w)
    if x1 > x0:
        sl = (slice(by, by + bh), slice(x0, x1))
        img[sl] = 0.25 + 0.6 * texture(x[sl] - bx, y[sl] - by, 2)
    hy, hx = int(0.9 * h), int(0.03 * w)
    img[hy:hy + h // 30, hx:hx + w // 5] = [0.92, 0.92, 0.85]
    return np.clip(img, 0, 1), (hy, hx)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('out', type=pathlib.Path)
    ap.add_argument('--triplets', type=int, default=3)
    ap.add_argument('--pan', type=float, default=4.0)
    ap.add_argument('--obj', type=float, default=10.0)
    ap.add_argument('--size', default='1920x1080')
    args = ap.parse_args()
    w, h = (int(v) for v in args.size.split('x'))
    args.out.mkdir(parents=True, exist_ok=True)
    q = lambda x: np.rint(x * 65535).astype(np.uint16)
    for i in range(args.triplets):
        for part, dt in (('a', 0), ('gt', 1), ('b', 2)):
            img, (hy, hx) = frame(2 * i + dt, w, h, args.pan, args.obj)
            save16(args.out / f'{i:04d}_{part}.png', q(img))
    hud = np.zeros((h, w, 3), np.uint16)
    hud[hy:hy + h // 30, hx:hx + w // 5] = 65535
    save16(args.out / 'hud_mask.png', hud)
    print(f'{args.triplets} triplets {w}x{h} -> {args.out}')


if __name__ == '__main__':
    main()
