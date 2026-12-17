"""Contact sheets for the classic-vs-canvas A/B on a benchmark clip.

Usage: python -I tools/bench/sheet.py <clip_dir> [--classic DIR] [--canvas DIR] [--out DIR] [--tiles 4] [--tile 256]
  clip_dir: NNNN_a.png, NNNN_gt.png, NNNN_b.png; method dirs hold NNNN_mid.png (default <clip>/classic, <clip>/canvas)
  out:      <clip>/sheet by default

Per triplet (NNNN_tiles.png): the --tiles tiles of --tile px where classic, canvas and the (A+B)/2 cross-fade disagree
most (largest mean pairwise |difference|, non-overlapping), one row each:
    GT | classic | canvas | crossfade | |canvas - GT| heatmap (x4 gain, black -> red -> yellow -> white)
Per scene (scene.png): GT | classic | canvas of the middle triplet at 1/3 size, plus the full-frame |canvas - GT| map.
"""
import argparse
import pathlib
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from metrics import triplets
from pngio import load_rgb

LABEL_H = 18


def u8(x):
    return (np.clip(x, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def heat(err, gain=4.0):
    """per-pixel max-channel error -> black/red/yellow/white"""
    e = np.clip(err * gain, 0.0, 1.0)
    return np.stack([np.clip(e * 3, 0, 1), np.clip(e * 3 - 1, 0, 1), np.clip(e * 3 - 2, 0, 1)], -1)


def disagreement(ms):
    d = np.zeros(ms[0].shape[:2])
    for i in range(len(ms)):
        for j in range(i + 1, len(ms)):
            d += np.abs(ms[i] - ms[j]).mean(-1)
    return d


def pick_tiles(score, n, size):
    """top-n tiles on a size/2 grid by the mean score, never overlapping each other"""
    h, w = score.shape
    size = min(size, h, w)
    c = np.pad(score, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    step = max(1, size // 2)
    ys = sorted(set(list(range(0, h - size + 1, step)) + [h - size]))
    xs = sorted(set(list(range(0, w - size + 1, step)) + [w - size]))
    cand = []
    for y in ys:
        for x in xs:
            s = c[y + size, x + size] - c[y, x + size] - c[y + size, x] + c[y, x]
            cand.append((s, y, x))
    cand.sort(reverse=True)
    out = []
    for s, y, x in cand:
        if all(abs(y - oy) >= size or abs(x - ox) >= size for _, oy, ox in out):
            out.append((s / (size * size), y, x))
            if len(out) == n:
                break
    return out, size


def labelled(img, text):
    im = Image.fromarray(img)
    canvas = Image.new('RGB', (im.width, im.height + LABEL_H), (24, 24, 24))
    canvas.paste(im, (0, LABEL_H))
    ImageDraw.Draw(canvas).text((4, 3), text, fill=(235, 235, 235))
    return np.asarray(canvas)


def row(tiles):
    return np.concatenate(tiles, 1)


def triplet_sheet(gt, cl, cv, cf, n, size, name):
    score = disagreement([cl, cv, cf])
    picks, size = pick_tiles(score, n, size)
    err = np.abs(cv - gt).max(-1)
    rows = []
    for k, (s, y, x) in enumerate(picks):
        sl = (slice(y, y + size), slice(x, x + size))
        e = err[sl]
        cells = [(gt, 'GT'), (cl, 'classic'), (cv, 'canvas'), (cf, 'crossfade')]
        tl = [labelled(u8(im[sl]), f'{t} {name} @({x},{y})' if i == 0 else t) for i, (im, t) in enumerate(cells)]
        tl.append(labelled(u8(heat(e)), f'|cv-GT| x4 mean {e.mean() * 255:.1f}/255'))
        rows.append(row(tl))
    return np.concatenate(rows, 0)


def down(x, f):
    h, w = (x.shape[0] // f) * f, (x.shape[1] // f) * f
    return x[:h, :w].reshape(h // f, f, w // f, f, -1).mean((1, 3))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('clip', type=pathlib.Path)
    ap.add_argument('--classic', type=pathlib.Path)
    ap.add_argument('--canvas', type=pathlib.Path)
    ap.add_argument('--out', type=pathlib.Path)
    ap.add_argument('--tiles', type=int, default=4)
    ap.add_argument('--tile', type=int, default=256)
    ap.add_argument('--scale', type=int, default=3, help='scene 3-up downscale factor')
    args = ap.parse_args()
    cl_dir = args.classic or args.clip / 'classic'
    cv_dir = args.canvas or args.clip / 'canvas'
    out = args.out or args.clip / 'sheet'
    out.mkdir(parents=True, exist_ok=True)
    names = []
    for name, pa, pg, pb in triplets(args.clip):
        a, gt, b = load_rgb(pa), load_rgb(pg), load_rgb(pb)
        cl, cv = load_rgb(cl_dir / f'{name}_mid.png'), load_rgb(cv_dir / f'{name}_mid.png')
        if not (a.shape == gt.shape == b.shape == cl.shape == cv.shape):
            raise ValueError(f'geometry mismatch in triplet {name}')
        sheet = triplet_sheet(gt, cl, cv, (a + b) / 2.0, args.tiles, args.tile, name)
        Image.fromarray(sheet).save(out / f'{name}_tiles.png')
        names.append(name)
        print(f'{name}: {out / f"{name}_tiles.png"}', flush=True)
    if not names:
        raise SystemExit(f'no triplets in {args.clip}')
    name = names[len(names) // 2]
    gt = load_rgb(args.clip / f'{name}_gt.png')
    cl, cv = load_rgb(cl_dir / f'{name}_mid.png'), load_rgb(cv_dir / f'{name}_mid.png')
    f = max(1, args.scale)
    err = heat(np.abs(cv - gt).max(-1, keepdims=True)[..., 0])
    tl = [labelled(u8(down(x, f)), t) for x, t in ((gt, f'GT {name}'), (cl, 'classic'), (cv, 'canvas'), (err, '|canvas-GT| x4'))]
    Image.fromarray(np.concatenate([row(tl[:2]), row(tl[2:])], 0)).save(out / 'scene.png')
    print(f'scene: {out / "scene.png"}')


if __name__ == '__main__':
    main()
