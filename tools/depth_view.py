"""Turn a depth-probe dump (canvas build, /data/bb_probe/depth_dump/) into PNGs.

Usage: python tools/depth_view.py DUMP_DIR [--title CUSA08519] [--run N] [--rgb] [--scale 2] [--out DIR]

DUMP_DIR is a local copy of /data/bb_probe/depth_dump. For every frame of the run it writes
  <title>_r<run>_f<i>.png : colour | near depth (heatmap, near = bright) | depth range inside each 4x4 cell (edges)
and <title>_r<run>_sheet.png with all frames stacked, plus a per-frame text summary on stdout.

Files of one frame (480 x 270 cells of 4x4 display pixels, row-major):
  *_f<i>_depth_480x270_f32x2.bin  {min, max} float32 of the 16 depth samples of each cell
  *_f<i>_color_480x270_rgba8.bin  centre sample of each cell, 4 bytes, byte 0 = channel x of the 8_8_8_8 scanout
The meta file (*_meta.txt) says whether Z is reversed (zrev 1: near = max) and how each frame was captured
(splice / split = before the game reused the memory, next-frame = start of the next frame, ALIASED / NOT-WRITTEN /
WALK-ABORTED = no depth). The scanout of the PS4 is usually B, G, R, A in memory: default shows byte 2,1,0 as RGB;
--rgb shows bytes 0,1,2 as RGB.
"""
import argparse
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image

W, H = 480, 270


def turbo(x):
    """x in [0, 1] -> uint8 RGB (polynomial fit of the turbo colour map)."""
    x = np.clip(x, 0.0, 1.0)
    r = 0.13572138 + x * (4.61539260 + x * (-42.66032258 + x * (132.13108234 + x * (-152.94239396 + x * 59.28637943))))
    g = 0.09140261 + x * (2.19418839 + x * (4.84296658 + x * (-14.18503333 + x * (4.27729857 + x * 2.82956604))))
    b = 0.10667330 + x * (12.64194608 + x * (-60.58204836 + x * (110.36276771 + x * (-89.90310912 + x * 27.34824973))))
    return (np.stack([r, g, b], -1).clip(0, 1) * 255 + 0.5).astype(np.uint8)


def parse_meta(path):
    meta = {"zrev": None, "frames": {}}
    for line in path.read_text(errors="replace").splitlines():
        m = re.search(r"\bzrev (\d)", line)
        if line.startswith("depth ") and m:
            meta["zrev"] = m.group(1) == "1"
        m = re.match(r"frame (\d+) gvframe (\d+) depth (\S+)", line)
        if m:
            meta["frames"][int(m.group(1))] = {"gvframe": int(m.group(2)), "how": m.group(3), "line": line}
    return meta


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump", type=Path)
    ap.add_argument("--title", default=None)
    ap.add_argument("--run", type=int, default=None, help="run number (default: the newest)")
    ap.add_argument("--rgb", action="store_true", help="colour bytes are R, G, B (default B, G, R)")
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()

    metas = sorted(a.dump.glob(f"{a.title or '*'}_r*_meta.txt"))
    if not metas:
        sys.exit(f"no *_meta.txt in {a.dump}")
    runs = []
    for m in metas:
        mm = re.match(r"(.+)_r(\d+)_meta\.txt$", m.name)
        if mm:
            runs.append((int(mm.group(2)), mm.group(1), m))
    if a.run is not None:
        runs = [r for r in runs if r[0] == a.run]
    if not runs:
        sys.exit("run not found")
    run, title, mpath = max(runs)
    meta = parse_meta(mpath)
    zrev = meta["zrev"]
    print(mpath.read_text(errors="replace").splitlines()[:3])
    out = a.out or a.dump / "png"
    out.mkdir(parents=True, exist_ok=True)

    frames = sorted({int(re.search(r"_f(\d+)_", p.name).group(1))
                     for p in a.dump.glob(f"{title}_r{run}_f*_*.bin")})
    depth, colour = {}, {}
    for i in frames:
        zp = a.dump / f"{title}_r{run}_f{i}_depth_480x270_f32x2.bin"
        cp = a.dump / f"{title}_r{run}_f{i}_color_480x270_rgba8.bin"
        if zp.exists() and zp.stat().st_size == W * H * 8:
            depth[i] = np.fromfile(zp, "<f4").reshape(H, W, 2)
        if cp.exists() and cp.stat().st_size == W * H * 4:
            c = np.fromfile(cp, np.uint8).reshape(H, W, 4)
            colour[i] = c[..., :3] if a.rgb else c[..., 2::-1]

    # one shared scale for the run (robust percentiles of the near value), so frames compare directly
    near_all = []
    for z in depth.values():
        n = z[..., 1] if zrev else z[..., 0]
        n = n[np.isfinite(n)]
        if n.size:
            near_all.append(n)
    if near_all:
        cat = np.concatenate(near_all)
        lo, hi = np.percentile(cat, 1), np.percentile(cat, 99)
        if hi <= lo:
            hi = lo + 1e-6
    else:
        lo, hi = 0.0, 1.0
    print(f"run {run} title {title}: {len(frames)} frames, depth {len(depth)}, colour {len(colour)}, "
          f"zrev {zrev}, near range p1 {lo:.6g} p99 {hi:.6g}")

    rows, prev = [], None
    for i in frames:
        panels = []
        c = colour.get(i)
        panels.append(c if c is not None else np.zeros((H, W, 3), np.uint8))
        z = depth.get(i)
        if z is not None:
            near = z[..., 1] if zrev else z[..., 0]
            t = (near - lo) / (hi - lo)
            if not zrev:
                t = 1.0 - t                                # bright = near either way
            bad = ~np.isfinite(near)
            img = turbo(np.nan_to_num(t))
            img[bad] = (255, 0, 255)
            rng = np.abs(z[..., 1] - z[..., 0])
            rf = rng[np.isfinite(rng)]
            r99 = np.percentile(rf, 99.5) if rf.size else 1.0
            e = (np.clip(np.nan_to_num(rng) / (r99 if r99 > 0 else 1.0), 0, 1) * 255).astype(np.uint8)
            panels += [img, np.repeat(e[..., None], 3, -1)]
            zeros = float((z == 0).all(-1).mean())
            dchg = float(np.nanmean(np.abs(near - prev))) / (hi - lo) if prev is not None else float("nan")
            prev = near
            print(f"f{i}: {meta['frames'].get(i, {}).get('how', '?'):>18} near p1..p99 "
                  f"{np.nanpercentile(near, 1):.6g}..{np.nanpercentile(near, 99):.6g} non-finite {bad.mean():.2%} "
                  f"all-zero cells {zeros:.2%} change vs prev {dchg:.3f} (of the run range)")
        else:
            panels += [np.zeros((H, W, 3), np.uint8)] * 2
            print(f"f{i}: no depth ({meta['frames'].get(i, {}).get('how', '?')})")
        row = np.concatenate(panels, 1)
        if a.scale > 1:
            row = row.repeat(a.scale, 0).repeat(a.scale, 1)
        Image.fromarray(row).save(out / f"{title}_r{run}_f{i}.png")
        rows.append(row)
    if rows:
        Image.fromarray(np.concatenate(rows, 0)).save(out / f"{title}_r{run}_sheet.png")
    print(f"PNGs in {out} (colour | near depth, bright = near, magenta = non-finite | depth range per cell)")


if __name__ == "__main__":
    main()
