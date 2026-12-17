"""Read an mv-probe dump (depth_probe file with the 'mv' token, /data/bb_probe/depth_dump/) and check whether the game's
2-channel 16-bit targets are its motion vectors: decode them, draw them next to the colour frame and fit them against
the real motion between consecutive dumped colour frames (brute-force block search on the 480 x 270 colour grid).

Usage: python tools/mv_view.py DUMP_DIR [--title CUSA08519] [--run N] [--rgb] [--out DIR] [--radius 48]
       python tools/mv_view.py --selftest

Files of one frame (480 x 270 cells of 4x4 display pixels, row-major):
  *_f<i>_mvA_480x270_raw16x2.bin  candidate A, one uint32 per cell: bits 0-15 channel x, 16-31 channel y (raw bits of
                                  the centre sample (2,2) of the cell; decode from the meta line 'mv A ... decode X')
  *_f<i>_mvB_480x270_raw16x2.bin  candidate B (same layout), if the dump had a second candidate
  *_f<i>_color_480x270_rgba8.bin  centre sample of each cell, RGBA8 (default shown as B, G, R; --rgb for R, G, B)
decode: half = IEEE binary16, unorm16 = v / 65535, snorm16 = max(int16 / 32767, -1), uint16 / sint16 = integers.

Writes into OUT (default DUMP_DIR/mv_view):
  <title>_r<run>_f<i>.png  colour | A colour wheel | B colour wheel | measured motion (block search) colour wheel
                           (wheel: hue = direction, saturation = length, white = 0; every panel uses the same px scale)
  <title>_r<run>_f<i>_arrows.png  colour with A arrows (green) and measured block motion (red), 2x size
  and prints, per candidate and per axis, the robust fit  motion_px = a * value + b  over all frame pairs, for the
  frame lag that fits best, with R^2. Interpretation (motion = backward flow, display pixels, current -> previous):
    a ~ +1 / -1        value is in display pixels (+: current -> previous, -: previous -> current)
    a ~ +-960 / +-540  value is NDC (x W/2, y H/2); opposite signs of a_x and a_y = NDC Y up
    a ~ +-1920 / +-1080 value is UV (0..1 of the screen)
    a_x and a_y swapped better (R^2 of the cross fit) -> channels swapped
  R^2 < 0.5 on both axes with enough moving blocks: not a velocity buffer (or captured after the game reused it).
The colour of frame i is the frame flipped at the end of game frame i; the candidates of frame i are read at the start
of game frame i+1 (next-frame) or before their overwrite inside frame i (splice): lag 0 = same game frame.
"""
import argparse
import re
import sys
from pathlib import Path

import numpy as np

W, H = 480, 270
CELL = 4          # display pixels per cell
BLK = 8           # cells per block side for the search (32 x 32 display pixels)


# ---------------------------------------------------------------------------------------------------------------
def parse_meta(path):
    meta = {"cands": {}, "frames": {}}
    for line in path.read_text(errors="replace").splitlines():
        m = re.match(r"mv ([AB]) addr (\w+) fmt (\S+) num (\S+) decode (\S+)", line)
        if m:
            meta["cands"][m.group(1)] = {"addr": m.group(2), "fmt": m.group(3), "num": m.group(4), "decode": m.group(5),
                                         "line": line}
        m = re.match(r"frame (\d+) gvframe (\d+) mvA (\S+) (\S+) addr (\w+).*?\| mvB (\S+) addr (\w+) \| colour (\S+)", line)
        if m:
            meta["frames"][int(m.group(1))] = {"gvframe": int(m.group(2)), "how": m.group(3), "A": m.group(4),
                                               "B": m.group(6), "colour": m.group(8), "line": line}
    return meta


def decode(raw, how):
    x = (raw & 0xFFFF).astype(np.uint16)
    y = (raw >> 16).astype(np.uint16)
    if how == "half":
        f = lambda v: v.view(np.float16).astype(np.float32)
    elif how == "unorm16":
        f = lambda v: v.astype(np.float32) / 65535.0
    elif how == "snorm16":
        f = lambda v: np.maximum(v.view(np.int16).astype(np.float32) / 32767.0, -1.0)
    elif how == "sint16":
        f = lambda v: v.view(np.int16).astype(np.float32)
    else:
        f = lambda v: v.astype(np.float32)
    return np.stack([f(x), f(y)], -1).reshape(H, W, 2)


def load_raw(p):
    return np.fromfile(p, dtype="<u4").reshape(H, W) if p and p.exists() else None


def load_colour(p, rgb):
    if not p or not p.exists():
        return None
    c = np.fromfile(p, dtype=np.uint8).reshape(H, W, 4)[..., :3]
    return c if rgb else c[..., ::-1]


def luma(c):
    return (0.299 * c[..., 0] + 0.587 * c[..., 1] + 0.114 * c[..., 2]).astype(np.float32)


# ---------------------------------------------------------------------------------------------------------------
def _parabola(a, b, c):
    den = a - 2 * b + c
    return np.clip(np.where(den > 1e-6, 0.5 * (a - c) / np.maximum(den, 1e-6), 0.0), -0.5, 0.5)


def block_search(prev, cur, radius):
    """Backward flow of each BLK x BLK block of `cur`: d with prev(p + d) ~ cur(p), plus a confidence mask.
    Two levels: full search on the half-size grid (+-radius cells), then +-2 cells around it on the full grid.
    Returns flow (by, bx, 2) in DISPLAY pixels (x, y), ok mask, block centres (cells)."""
    by, bx = H // BLK, W // BLK
    hh, ww = by * BLK, bx * BLK
    c = cur[:hh, :ww]
    # level 1: half size, blocks of BLK/2, offsets +-r1 (half cells)
    h2 = lambda im: im[:hh, :ww].reshape(hh // 2, 2, ww // 2, 2).mean(axis=(1, 3))
    p1, c1 = h2(prev), h2(cur)
    b1 = BLK // 2
    r1 = (radius + 1) // 2
    pad = np.pad(p1, r1, mode="edge")
    n = 2 * r1 + 1
    sad = np.empty((n * n, by, bx), np.float32)
    for iy in range(n):
        for ix in range(n):
            q = pad[iy:iy + hh // 2, ix:ix + ww // 2]
            sad[iy * n + ix] = np.abs(q - c1).reshape(by, b1, bx, b1).mean(axis=(1, 3))
    k = sad.argmin(0)
    iy1, ix1 = np.divmod(k, n)
    best1 = sad.min(0)
    # distinct minimum: best outside +-1 (half cells) of the winner must be clearly worse
    yy, xx = np.divmod(np.arange(n * n), n)
    far = (np.abs(yy[:, None, None] - iy1[None]) > 1) | (np.abs(xx[:, None, None] - ix1[None]) > 1)
    second = np.where(far, sad, np.inf).min(0)
    d1y, d1x = 2 * (iy1 - r1), 2 * (ix1 - r1)                   # full-grid cells
    border = (np.abs(iy1 - r1) >= r1) | (np.abs(ix1 - r1) >= r1)
    # level 0: +-2 cells around 2 * d1 on the full grid, per block
    R0 = 2
    m = 2 * R0 + 1
    P = np.pad(prev, radius + R0 + 2, mode="edge")
    o = radius + R0 + 2
    gy = (np.arange(by) * BLK)[:, None, None, None] + np.arange(BLK)[None, None, :, None]
    gx = (np.arange(bx) * BLK)[None, :, None, None] + np.arange(BLK)[None, None, None, :]
    cb = c.reshape(by, BLK, bx, BLK).transpose(0, 2, 1, 3)
    s0 = np.empty((m, m, by, bx), np.float32)
    for jy in range(m):
        for jx in range(m):
            ry = gy + (d1y + jy - R0)[:, :, None, None] + o
            rx = gx + (d1x + jx - R0)[:, :, None, None] + o
            s0[jy, jx] = np.abs(P[ry, rx] - cb).mean(axis=(2, 3))
    f0 = s0.reshape(m * m, by, bx)
    k0 = f0.argmin(0)
    jy0, jx0 = np.divmod(k0, m)
    Y, X = np.meshgrid(np.arange(by), np.arange(bx), indexing="ij")
    inner = (jy0 > 0) & (jy0 < m - 1) & (jx0 > 0) & (jx0 < m - 1)
    sy = np.where(inner, _parabola(s0[np.clip(jy0 - 1, 0, m - 1), jx0, Y, X], s0[jy0, jx0, Y, X],
                                   s0[np.clip(jy0 + 1, 0, m - 1), jx0, Y, X]), 0.0)
    sx = np.where(inner, _parabola(s0[jy0, np.clip(jx0 - 1, 0, m - 1), Y, X], s0[jy0, jx0, Y, X],
                                   s0[jy0, np.clip(jx0 + 1, 0, m - 1), Y, X]), 0.0)
    fy = d1y + jy0 - R0 + sy
    fx = d1x + jx0 - R0 + sx
    tex = c1.reshape(by, b1, bx, b1).std(axis=(1, 3))
    ok = (tex > 4.0) & (best1 < 0.6 * second) & ~border & inner
    flow = np.stack([fx, fy], -1).astype(np.float32) * CELL
    cy, cx = np.meshgrid(np.arange(by) * BLK + BLK // 2, np.arange(bx) * BLK + BLK // 2, indexing="ij")
    return flow, ok, (cy, cx)


def block_median(v):
    by, bx = H // BLK, W // BLK
    return np.median(v[:by * BLK, :bx * BLK].reshape(by, BLK, bx, BLK, 2).transpose(0, 2, 1, 3, 4).reshape(by, bx, -1, 2), 2)


def robust_fit(x, y):
    """y = a x + b, two rounds of 2.5 MAD trimming. Returns a, b, R^2, n."""
    m = np.isfinite(x) & np.isfinite(y)
    x, y = x[m], y[m]
    if x.size < 12 or np.ptp(x) < 1e-9:
        return 0.0, 0.0, 0.0, int(x.size)
    for _ in range(3):
        A = np.stack([x, np.ones_like(x)], 1)
        (a, b), *_ = np.linalg.lstsq(A, y, rcond=None)
        r = y - (a * x + b)
        s = 1.4826 * np.median(np.abs(r - np.median(r))) + 1e-6
        keep = np.abs(r) < 2.5 * s + 0.5
        if keep.all() or keep.sum() < 12:
            break
        x, y = x[keep], y[keep]
    ss = ((y - y.mean()) ** 2).sum()
    r2 = 1.0 - ((y - (a * x + b)) ** 2).sum() / ss if ss > 0 else 0.0
    return float(a), float(b), float(r2), int(x.size)


def units(a, ext):
    v = abs(a)
    for name, ref in (("display px", 1.0), ("NDC (x size/2)", ext / 2.0), ("UV (x size)", float(ext)),
                      ("cell px (x4)", 4.0)):
        if ref * 0.8 <= v <= ref * 1.25:
            return name
    return "unknown scale"


# ---------------------------------------------------------------------------------------------------------------
def wheel(f, scale):
    """flow (h, w, 2) display px -> RGB: hue = direction, saturation = |f| / scale, white = still."""
    fx, fy = f[..., 0], f[..., 1]
    mag = np.clip(np.hypot(fx, fy) / max(scale, 1e-6), 0, 1)
    ang = np.nan_to_num((np.arctan2(fy, fx) / (2 * np.pi)) % 1.0)
    h6 = ang * 6
    i = np.floor(h6).astype(int) % 6
    fr = h6 - np.floor(h6)
    q, t = 1 - fr, fr
    rgb = np.zeros(f.shape[:2] + (3,), np.float32)
    tab = [(1, t, 0), (q, 1, 0), (0, 1, t), (0, q, 1), (t, 0, 1), (1, 0, q)]
    for k, (r, g, b) in enumerate(tab):
        m = i == k
        for ch, v in enumerate((r, g, b)):
            rgb[..., ch][m] = (v if np.isscalar(v) else v[m])
    out = 1 - mag[..., None] * (1 - rgb)
    bad = ~np.isfinite(fx) | ~np.isfinite(fy)
    out[bad] = (0.0, 0.0, 0.0)
    return (out * 255 + 0.5).astype(np.uint8)


def draw_line(img, x0, y0, x1, y1, col):
    n = int(max(abs(x1 - x0), abs(y1 - y0), 1))
    xs = np.linspace(x0, x1, n + 1).round().astype(int)
    ys = np.linspace(y0, y1, n + 1).round().astype(int)
    m = (xs >= 0) & (xs < img.shape[1]) & (ys >= 0) & (ys < img.shape[0])
    img[ys[m], xs[m]] = col


# ---------------------------------------------------------------------------------------------------------------
def analyse(dump, title, run, rgb, out, radius, quiet=False):
    from PIL import Image
    meta_p = dump / f"{title}_r{run}_meta.txt"
    meta = parse_meta(meta_p)
    if not meta["cands"]:
        sys.exit(f"{meta_p}: no 'mv A' line (not an mv-mode dump?)")
    out.mkdir(parents=True, exist_ok=True)
    frames = sorted(meta["frames"])
    col, vel = {}, {"A": {}, "B": {}}
    for i in frames:
        fr = meta["frames"][i]
        col[i] = load_colour(dump / fr["colour"] if fr["colour"] != "-" else None, rgb)
        for k in ("A", "B"):
            if k in meta["cands"] and fr[k] != "-":
                raw = load_raw(dump / fr[k])
                if raw is not None:
                    vel[k][i] = decode(raw, meta["cands"][k]["decode"])
    report = []
    say = (lambda *a: None) if quiet else print
    for k, c in meta["cands"].items():
        say(f"candidate {k}: {c['line']}")
        vs = [vel[k][i] for i in vel[k]]
        if vs:
            v = np.stack(vs)
            fin = np.isfinite(v)
            say(f"  raw stats over {len(vs)} frames: x min {np.nanmin(v[..., 0]):.4g} max {np.nanmax(v[..., 0]):.4g} "
                f"median {np.nanmedian(v[..., 0]):.4g} | y min {np.nanmin(v[..., 1]):.4g} max {np.nanmax(v[..., 1]):.4g} "
                f"median {np.nanmedian(v[..., 1]):.4g} | non-finite {(~fin).sum()} | exact zero cells "
                f"{(v == 0).all(-1).mean() * 100:.1f}%")
    # measured motion for consecutive game frames
    pairs = [(i, j) for i, j in zip(frames, frames[1:])
             if meta["frames"][j]["gvframe"] == meta["frames"][i]["gvframe"] + 1 and col[i] is not None and col[j] is not None]
    meas = {}
    for i, j in pairs:
        meas[j] = block_search(luma(col[i]), luma(col[j]), radius)
        f, ok, _ = meas[j]
        say(f"pair f{i}->f{j}: {ok.sum()} of {ok.size} blocks trusted, median |motion| "
            f"{np.median(np.hypot(f[ok][:, 0], f[ok][:, 1])) if ok.any() else 0:.1f} px")
    if not pairs:
        say("no consecutive colour frames: no fit (scale / sign not determined)")
    # fits per candidate, lag (candidate frame = j + lag), axis, swapped
    for k in meta["cands"]:
        best = None
        for lag in (0, -1, 1):
            xs, ys = [[], []], [[], []]
            for i, j in pairs:
                if (j + lag) not in vel[k]:
                    continue
                f, ok, _ = meas[j]
                vb = block_median(vel[k][j + lag])
                for ax in (0, 1):
                    xs[ax].append(vb[..., ax][ok]); ys[ax].append(f[..., ax][ok])
            if not xs[0]:
                continue
            X = [np.concatenate(xs[0]), np.concatenate(xs[1])]
            Y = [np.concatenate(ys[0]), np.concatenate(ys[1])]
            fx = robust_fit(X[0], Y[0]); fy = robust_fit(X[1], Y[1])
            sx = robust_fit(X[1], Y[0]); sy = robust_fit(X[0], Y[1])
            score = fx[2] + fy[2]
            say(f"  {k} lag {lag:+d}: x a {fx[0]:+.4g} b {fx[1]:+.3g} R2 {fx[2]:.3f} (n {fx[3]}) | y a {fy[0]:+.4g} "
                f"b {fy[1]:+.3g} R2 {fy[2]:.3f} (n {fy[3]}) | swapped R2 {sx[2]:.3f} / {sy[2]:.3f}")
            if best is None or score > best[0]:
                best = (score, lag, fx, fy, sx, sy)
        if best:
            _, lag, fx, fy, sx, sy = best
            ok = fx[2] >= 0.5 and fy[2] >= 0.5
            yup = fx[0] * fy[0] < 0
            verdict = (f"{k}: best lag {lag:+d}: x {units(fx[0], 1920)} a {fx[0]:+.4g} (R2 {fx[2]:.2f}), "
                       f"y {units(fy[0], 1080)} a {fy[0]:+.4g} (R2 {fy[2]:.2f}); "
                       f"direction {'current->previous' if fx[0] > 0 else 'previous->current'} in x"
                       f"{', Y up (signs differ)' if yup else ''}"
                       f"{'; channels look SWAPPED' if sx[2] + sy[2] > fx[2] + fy[2] + 0.2 else ''}"
                       f" -> {'VELOCITY (fits the picture)' if ok else 'does NOT fit the picture'}")
            report.append({"cand": k, "lag": lag, "ax": fx[0], "bx": fx[1], "r2x": fx[2], "ay": fy[0], "by": fy[1],
                           "r2y": fy[2], "ok": ok})
            say("VERDICT " + verdict)
    # pictures: candidate values mapped to display px with the fitted a (raw if not fitted)
    fitted = {r["cand"]: r for r in report}
    for i in frames:
        if col[i] is None:
            continue
        panels = [col[i]]
        scale = 24.0
        for k in ("A", "B"):
            if i in vel[k]:
                v = vel[k][i].copy()
                if k in fitted:
                    v[..., 0] = fitted[k]["ax"] * v[..., 0] + fitted[k]["bx"]
                    v[..., 1] = fitted[k]["ay"] * v[..., 1] + fitted[k]["by"]
                    s = scale
                else:
                    s = float(np.nanpercentile(np.abs(v), 95)) or 1.0
                panels.append(wheel(v, s))
        if i in meas:
            f, ok, _ = meas[i]
            g = np.repeat(np.repeat(f, BLK, 0), BLK, 1)
            g = np.pad(g, ((0, H - g.shape[0]), (0, W - g.shape[1]), (0, 0)))
            m = np.repeat(np.repeat(ok, BLK, 0), BLK, 1)
            m = np.pad(m, ((0, H - m.shape[0]), (0, W - m.shape[1])))
            g[~m] = np.nan
            panels.append(wheel(g, scale))
        Image.fromarray(np.concatenate(panels, 1)).save(out / f"{title}_r{run}_f{i}.png")
        # arrows: A (fitted, green) and measured (red), every block, 2x picture
        big = np.repeat(np.repeat(col[i], 2, 0), 2, 1).copy()
        cy, cx = np.meshgrid(np.arange(H // BLK) * BLK + BLK // 2, np.arange(W // BLK) * BLK + BLK // 2, indexing="ij")
        if "A" in fitted and i in vel["A"]:
            vb = block_median(vel["A"][i])
            for yy, xx, vx, vy in zip(cy.ravel(), cx.ravel(), vb[..., 0].ravel(), vb[..., 1].ravel()):
                dx = fitted["A"]["ax"] * vx + fitted["A"]["bx"]; dy = fitted["A"]["ay"] * vy + fitted["A"]["by"]
                if np.isfinite(dx) and np.isfinite(dy):
                    draw_line(big, 2 * xx, 2 * yy, 2 * xx + dx / 2, 2 * yy + dy / 2, (0, 255, 0))
        if i in meas:
            f, ok, _ = meas[i]
            for yy, xx, (dx, dy), o in zip(cy.ravel(), cx.ravel(), f.reshape(-1, 2), ok.ravel()):
                if o:
                    draw_line(big, 2 * xx + 1, 2 * yy + 1, 2 * xx + 1 + dx / 2, 2 * yy + 1 + dy / 2, (255, 0, 0))
        Image.fromarray(big).save(out / f"{title}_r{run}_f{i}_arrows.png")
    say(f"pictures in {out}")
    return report


# ---------------------------------------------------------------------------------------------------------------
def selftest():
    """Synthetic dump: a textured frame panned by a known motion; A = NDC Y-up current-previous half floats,
    B = noise. The fit must recover a_x = -960 (NDC, previous->current... see below), a_y = +540 and reject B."""
    import tempfile
    rng = np.random.default_rng(1)
    big = rng.integers(0, 255, (H + 64, W + 64)).astype(np.float32)
    k = np.ones(5) / 5
    for ax in (0, 1):
        big = np.apply_along_axis(lambda r: np.convolve(r, k, "same"), ax, big)
    big = (big - big.min()) / (np.ptp(big) + 1e-6) * 255
    d = Path(tempfile.mkdtemp(prefix="mvview_"))
    title, run = "CUSA00000", 1
    lines = ["probe 1 title CUSA00000 ver 01.00 run 1 grid 480x270 cell 4x4 of 1920x1080",
             "mv A addr 0000001000 fmt 16_16 num FLOAT decode half pitch 1920 allocH 1088 tile 14",
             "mv B addr 0000002000 fmt 16_16 num UNORM decode unorm16 pitch 1920 allocH 1088 tile 14"]
    pos = [(0, 0), (3, 1), (6, 2), (8, 4), (9, 7)]      # camera pan in cells, frame by frame
    for i, (px, py) in enumerate(pos):
        img = big[32 + py:32 + py + H, 32 + px:32 + px + W]
        rgba = np.stack([img, img, img, np.full_like(img, 255)], -1).astype(np.uint8)
        rgba.tofile(d / f"{title}_r{run}_f{i}_color_480x270_rgba8.bin")
        # content moves by -(dpx) cells on screen; game velocity = screen motion (current - previous) in NDC, Y up
        dpx = (px - pos[i - 1][0]) if i else 0
        dpy = (py - pos[i - 1][1]) if i else 0
        mx, my = -dpx * CELL, -dpy * CELL                     # screen motion, display px (prev -> cur)
        vx = np.full((H, W), mx / 960.0, np.float16)
        vy = np.full((H, W), -my / 540.0, np.float16)
        raw = vx.view(np.uint16).astype(np.uint32) | (vy.view(np.uint16).astype(np.uint32) << 16)
        raw.astype("<u4").tofile(d / f"{title}_r{run}_f{i}_mvA_480x270_raw16x2.bin")
        rng.integers(0, 2 ** 32, (H, W), dtype=np.uint64).astype("<u4").tofile(d / f"{title}_r{run}_f{i}_mvB_480x270_raw16x2.bin")
        lines.append(f"frame {i} gvframe {100 + i} mvA next-frame {title}_r{run}_f{i}_mvA_480x270_raw16x2.bin addr 0000001000 "
                     f"1920x1080 ord_seen 1 rewritten 0 | mvB {title}_r{run}_f{i}_mvB_480x270_raw16x2.bin addr 0000002000 | "
                     f"colour {title}_r{run}_f{i}_color_480x270_rgba8.bin idx 0 addr 0 | walk_us 0 dw 0 calls 1 draws 1 | "
                     f"gpu_ms a 0 b 0 colour 0")
    (d / f"{title}_r{run}_meta.txt").write_text("\n".join(lines) + "\n")
    rep = {r["cand"]: r for r in analyse(d, title, run, True, d / "out", 24, quiet=True)}
    a = rep.get("A")
    # backward flow (cur -> prev) = -(screen motion) = -960 * vx, and = +540 * vy (Y up flips the sign again)
    assert a and a["lag"] == 0 and abs(a["ax"] + 960) < 30 and abs(a["ay"] - 540) < 20 and a["ok"], a
    b = rep.get("B")
    assert b is None or not b["ok"], b
    print(f"selftest ok: A a_x {a['ax']:.1f} a_y {a['ay']:.1f} R2 {a['r2x']:.2f}/{a['r2y']:.2f}, B rejected")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump", type=Path, nargs="?")
    ap.add_argument("--title", default=None)
    ap.add_argument("--run", type=int, default=None, help="run number (default: the newest mv run)")
    ap.add_argument("--rgb", action="store_true", help="colour bytes are R, G, B (default B, G, R)")
    ap.add_argument("--radius", type=int, default=48, help="block search radius in cells (x4 display px)")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not a.dump:
        ap.error("DUMP_DIR needed")
    metas = []
    for p in a.dump.glob(f"{a.title or '*'}_r*_meta.txt"):
        if "\nmv A " in "\n" + p.read_text(errors="replace"):
            m = re.match(r"(CUSA\d+)_r(\d+)_meta\.txt", p.name)
            if m:
                metas.append((m.group(1), int(m.group(2))))
    if a.run is not None:
        metas = [m for m in metas if m[1] == a.run]
    if not metas:
        sys.exit("no mv-mode meta file found")
    title, run = max(metas, key=lambda m: m[1])
    analyse(a.dump, title, run, a.rgb, a.out or a.dump / "mv_view", a.radius)


if __name__ == "__main__":
    main()
