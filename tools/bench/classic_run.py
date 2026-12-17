"""Classic mode 8 (NumPy port, vcfg_ref.run) over a benchmark clip.

Usage: python -I tools/bench/classic_run.py <clip_dir> [--out <dir>] [--sharpness 40] [--enhance 1] [--qmax 1023]
                                            [--capture-build]
  clip_dir: NNNN_a.png, NNNN_gt.png, NNNN_b.png (metrics.py layout)
  out:      <clip_dir>/classic by default; writes NNNN_mid.png (RGB16)

Every triplet runs cold (no field history, prevF None); the fade detector gets the real luma sum of A
(prev_luma_sum None, normal play), unless --capture-build (prev_luma_sum 0, the capture build's view).
"""
import argparse
import pathlib
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import vcfg_ref
from metrics import triplets
from pngio import load_rgb, save16


def to16(x):
    return np.rint(np.clip(x, 0.0, 1.0) * 65535.0).astype(np.uint16)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('clip', type=pathlib.Path)
    ap.add_argument('--out', type=pathlib.Path)
    ap.add_argument('--sharpness', type=int, default=vcfg_ref.PARAMS['sharpness'])
    ap.add_argument('--enhance', type=int, default=vcfg_ref.PARAMS['enhance'], choices=(0, 1, 2))
    ap.add_argument('--qmax', type=float, default=vcfg_ref.PARAMS['qmax'], help='scanout code range (1023 / 255)')
    ap.add_argument('--capture-build', action='store_true', help='prev_luma_sum 0 instead of the luma sum of A')
    ap.add_argument('--only', help='comma-separated triplet names (NNNN)')
    args = ap.parse_args()
    out = args.out or args.clip / 'classic'
    out.mkdir(parents=True, exist_ok=True)
    params = dict(sharpness=args.sharpness, enhance=args.enhance, qmax=args.qmax,
                  prev_luma_sum=0 if args.capture_build else None, prevF=None)
    only = set(args.only.split(',')) if args.only else None
    n = 0
    for name, pa, _, pb in triplets(args.clip):
        if only and name not in only:
            continue
        t0 = time.time()
        a = load_rgb(pa).astype(np.float32)
        b = load_rgb(pb).astype(np.float32)
        mid = vcfg_ref.run(a, b, params)
        save16(out / f'{name}_mid.png', to16(mid))
        n += 1
        print(f'{name}: {time.time() - t0:.1f} s', flush=True)
    if not n:
        raise SystemExit(f'no triplets in {args.clip}')
    print(f'{n} frames -> {out}')


if __name__ == '__main__':
    main()
