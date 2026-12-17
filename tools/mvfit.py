#!/usr/bin/env python3
"""Fit the decode of game velocity candidates from profile v2 motion pairs (REPORT_PAIRS.txt). numpy only.

A pair = two consecutive frames (T-1, T) on a common grid (160 x 90 or 240 x 135 cells): colour (RGBA8), depth
(min / max f32) and the raw 16-bit channels of each velocity candidate at T-1 and at T. Per candidate:

  1. reference flow from the luma pair: F(p) = displacement current (T) -> previous (T-1), display px, so that
     Y_T(p) ~ Y_{T-1}(p + F(p)): block matching of 7 x 7-cell zero-mean patches over +-6 cells, parabolic sub-cell
     refinement, valid only where the patch is textured and the minimum is unique;
  2. decode family: lag 0 (raw captured after T) / lag 1 (raw captured after T-1: a target updated one frame late),
     the candidate's channels .xy or .zw (separate captures), swap_xy, number format of the target (FLOAT half,
     UNORM / SNORM normalised, UINT / SINT raw), per axis F = a * value + b fitted with RANSAC over the cells of ALL
     pairs together (one pan gives one flow value; several pairs and the parallax inside a pair make the fit well
     posed); b = 0 is kept when it is as good (Occam); a is snapped to a canonical unit when within 3 %
     (px, target px, uv, ndc);
  3. verification by photo-warp on the grid: E(dec) = mean |Y_{T-1}(p + F_dec(p)) - Y_T(p)| against E(0) (no motion)
     and E(ref); gain = (E0 - Edec) / (E0 - Eref); a decode is accepted when inliers >= 50 %, R^2 >= 0.85 on both axes,
     gain >= 0.5, and the values vary (zero / constant buffers are rejected).

The suggested lines: gv_wide 'dec=ax:ay:bx:by' (flow = a * T#-value + b, display px current -> previous, the gv
convention) with mv=<address> for mv_fg / gv_wide, and the gvcache 'mv ... dec ...' line. Lag 1, swap or .zw are not
expressible in today's gv_wide (16_16 .xy only): the tool says so.
"""
import struct

import numpy as np

K_COLOUR, K_DEPTH, K_VXY, K_VZW = 0, 1, 2, 3
NUM_NAME = {0: "unorm", 1: "snorm", 4: "uint", 5: "sint", 6: "srgb", 7: "float"}
SEARCH = 6
PATCH = 3   # half size: 7 x 7 cells
LK_IT = 5


def luma(rgba: np.ndarray) -> np.ndarray:
    """RGBA8 cells (uint32, R in the low byte) -> luma 0..255 like profile_pairs.c pp_luma."""
    r = (rgba & 0xFF).astype(np.uint32)
    g = ((rgba >> 8) & 0xFF).astype(np.uint32)
    b = ((rgba >> 16) & 0xFF).astype(np.uint32)
    return ((54 * r + 183 * g + 19 * b + 128) >> 8).astype(np.float32)


def raw_values(raw: np.ndarray, num: int) -> tuple[np.ndarray, np.ndarray]:
    """raw16x2 cells (uint32: channel x bits 0..15, y 16..31) -> the values a T# of that number format returns."""
    lo = (raw & 0xFFFF).astype(np.uint16)
    hi = (raw >> 16).astype(np.uint16)

    def conv(u: np.ndarray) -> np.ndarray:
        if num == 7:
            return u.view(np.float16).astype(np.float32)
        if num == 0:
            return u.astype(np.float32) / 65535.0
        if num == 1:
            return np.maximum(u.view(np.int16).astype(np.float32) / 32767.0, -1.0)
        if num == 5:
            return u.view(np.int16).astype(np.float32)
        return u.astype(np.float32)
    return conv(lo), conv(hi)


def _box(a: np.ndarray, r: int) -> np.ndarray:
    """sum over a (2r+1)^2 window, same size (zero padded)."""
    p = np.pad(a, r + 1, mode="constant")
    c = p.cumsum(0).cumsum(1)
    n = 2 * r + 1
    return (c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n])[: a.shape[0], : a.shape[1]]


def _shift(a: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """out[y, x] = a[y + dy, x + dx] (NaN outside)."""
    h, w = a.shape
    o = np.full_like(a, np.nan)
    ys, ye = max(0, -dy), min(h, h - dy)
    xs, xe = max(0, -dx), min(w, w - dx)
    if ys < ye and xs < xe:
        o[ys:ye, xs:xe] = a[ys + dy:ye + dy, xs + dx:xe + dx]
    return o


def ref_flow(y0: np.ndarray, y1: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Flow in CELLS on the grid of frame T: y1(p) ~ y0(p + f). Returns fx, fy, valid."""
    h, w = y1.shape
    n = (2 * PATCH + 1) ** 2
    m1 = _box(y1, PATCH) / n
    z1 = y1 - m1
    tex = _box(z1 * z1, PATCH) / n
    ds = [(dx, dy) for dy in range(-SEARCH, SEARCH + 1) for dx in range(-SEARCH, SEARCH + 1)]
    cost = np.empty((len(ds), h, w), np.float32)
    for i, (dx, dy) in enumerate(ds):
        s = _shift(y0, dx, dy)
        bad = np.isnan(s)
        s = np.where(bad, 0, s)
        ms = _box(s, PATCH) / n
        d = (y1 - m1) - (s - ms)
        c = _box(d * d, PATCH) / n
        c[_box(bad.astype(np.float32), PATCH) > 0] = np.inf
        cost[i] = c
    best = np.argmin(cost, 0)
    cb = np.take_along_axis(cost, best[None], 0)[0]
    bdx = np.array([d[0] for d in ds])[best]
    bdy = np.array([d[1] for d in ds])[best]
    # second best outside the 3 x 3 neighbourhood of the best
    dxa = np.array([d[0] for d in ds])[:, None, None]
    dya = np.array([d[1] for d in ds])[:, None, None]
    far = (np.abs(dxa - bdx[None]) > 1) | (np.abs(dya - bdy[None]) > 1)
    c2 = np.where(far, cost, np.inf).min(0)

    def at(ddx: int, ddy: int) -> np.ndarray:
        tx, ty = bdx + ddx, bdy + ddy
        ok = (np.abs(tx) <= SEARCH) & (np.abs(ty) <= SEARCH)
        idx = (np.clip(ty, -SEARCH, SEARCH) + SEARCH) * (2 * SEARCH + 1) + np.clip(tx, -SEARCH, SEARCH) + SEARCH
        v = np.take_along_axis(cost, idx[None], 0)[0]
        return np.where(ok, v, np.inf)
    cl, cr, cu, cd = at(-1, 0), at(1, 0), at(0, -1), at(0, 1)

    def para(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
        den = a - 2 * b + c
        with np.errstate(invalid="ignore", divide="ignore"):
            o = np.where(np.isfinite(den) & (den > 1e-6), 0.5 * (a - c) / den, 0.0)
        return np.clip(o, -0.5, 0.5)
    fx = (bdx + para(cl, cb, cr)).astype(np.float64)
    fy = (bdy + para(cu, cb, cd)).astype(np.float64)
    # Lucas-Kanade refinement of each cell's own flow over its 7 x 7 patch (constant flow in the patch; the patch of y0
    # is sampled bilinearly at p + o + f, its central-difference gradient there), LK_IT Gauss-Newton steps
    gy, gx = np.mgrid[0:h, 0:w].astype(np.float64)
    offs = [(ox, oy) for oy in range(-PATCH, PATCH + 1) for ox in range(-PATCH, PATCH + 1)]
    y1s = {o: _shift(y1.astype(np.float64), o[0], o[1]) for o in offs}
    for _ in range(LK_IT):
        a11 = np.zeros((h, w)); a12 = np.zeros((h, w)); a22 = np.zeros((h, w)); b1 = np.zeros((h, w)); b2 = np.zeros((h, w))
        for o in offs:
            X, Y = gx + o[0] + fx, gy + o[1] + fy
            w0 = sample(y0, X, Y)
            ix = 0.5 * (sample(y0, X + 1, Y) - sample(y0, X - 1, Y))
            iy = 0.5 * (sample(y0, X, Y + 1) - sample(y0, X, Y - 1))
            e = y1s[o] - w0
            ok = np.isfinite(ix) & np.isfinite(iy) & np.isfinite(e)
            ix, iy, e = np.where(ok, ix, 0.0), np.where(ok, iy, 0.0), np.where(ok, e, 0.0)
            a11 += ix * ix; a12 += ix * iy; a22 += iy * iy; b1 += ix * e; b2 += iy * e
        det = a11 * a22 - a12 * a12
        good = det > 1e-3 * (a11 + a22) ** 2 + 1e-9
        with np.errstate(invalid="ignore", divide="ignore"):
            dx = np.where(good, (a22 * b1 - a12 * b2) / det, 0.0)
            dy = np.where(good, (a11 * b2 - a12 * b1) / det, 0.0)
        fx += np.clip(dx, -0.5, 0.5)
        fy += np.clip(dy, -0.5, 0.5)
    valid = np.isfinite(cb) & (tex > 16.0) & (cb < 0.35 * tex) & (cb < 0.6 * c2)
    valid &= (np.abs(bdx) < SEARCH) & (np.abs(bdy) < SEARCH)
    return fx.astype(np.float32), fy.astype(np.float32), valid


def sample(a: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """bilinear a at (x, y) in cells, NaN outside."""
    h, w = a.shape
    x0 = np.floor(x).astype(int)
    y0 = np.floor(y).astype(int)
    tx, ty = x - x0, y - y0
    ok = (x0 >= 0) & (y0 >= 0) & (x0 + 1 < w) & (y0 + 1 < h)
    x0c, y0c = np.clip(x0, 0, w - 2), np.clip(y0, 0, h - 2)
    v = (a[y0c, x0c] * (1 - tx) * (1 - ty) + a[y0c, x0c + 1] * tx * (1 - ty) + a[y0c + 1, x0c] * (1 - tx) * ty +
         a[y0c + 1, x0c + 1] * tx * ty)
    return np.where(ok, v, np.nan)


def warp_err(y0: np.ndarray, y1: np.ndarray, fx: np.ndarray, fy: np.ndarray, mask: np.ndarray) -> float:
    h, w = y1.shape
    gy, gx = np.mgrid[0:h, 0:w].astype(np.float32)
    p = sample(y0, gx + fx, gy + fy)
    e = np.abs(p - y1)
    m = mask & np.isfinite(e)
    return float(e[m].mean()) if m.any() else float("nan")


def ransac_line(u: np.ndarray, f: np.ndarray, rng: np.random.Generator, through0: bool) -> tuple[float, float, np.ndarray]:
    """f ~ a u + b; returns a, b, inlier mask."""
    n = len(u)
    if n < 8 or float(np.ptp(u)) <= 1e-9 * (1.0 + float(np.abs(u).max())):
        return 0.0, 0.0, np.zeros(n, bool)
    tol = np.maximum(1.5, 0.15 * np.abs(f))
    best, bin_ = -1, None
    for _ in range(200):
        if through0:
            i = rng.integers(n)
            if abs(u[i]) < 1e-12:
                continue
            a, b = f[i] / u[i], 0.0
        else:
            i, j = rng.integers(n, size=2)
            if abs(u[i] - u[j]) < 1e-12:
                continue
            a = (f[i] - f[j]) / (u[i] - u[j])
            b = f[i] - a * u[i]
        inl = np.abs(a * u + b - f) < tol
        c = int(inl.sum())
        if c > best:
            best, bin_ = c, inl
    if bin_ is None or best < 2:
        return 0.0, 0.0, np.zeros(n, bool)
    uu, ff = u[bin_], f[bin_]
    if through0:
        den = float((uu * uu).sum())
        a, b = (float((uu * ff).sum()) / den if den > 0 else 0.0), 0.0
    else:
        A = np.stack([uu, np.ones_like(uu)], 1)
        (a, b), *_ = np.linalg.lstsq(A, ff, rcond=None)
    inl = np.abs(a * u + b - f) < tol
    return float(a), float(b), inl


def r2(u: np.ndarray, f: np.ndarray, a: float, b: float) -> float:
    if len(f) < 2:
        return 0.0
    ss = float(((f - f.mean()) ** 2).sum())
    if ss <= 1e-9:
        return 1.0 if float(((a * u + b - f) ** 2).mean()) < 0.25 else 0.0
    return 1.0 - float(((a * u + b - f) ** 2).sum()) / ss


def canon(a: float, disp: int, tgt: int, axis: str) -> str:
    units = [("px", 1.0), ("target-px", disp / max(tgt, 1)), ("uv", float(disp)), ("ndc", disp / 2.0)]
    for name, s in units:
        for sg in (1, -1):
            if s > 0 and abs(a - sg * s) <= 0.03 * s:
                return f"{'-' if sg < 0 else '+'}{name}"
    return f"{a:.4g}"


def scene_luma_grid(sc: dict, i: int, gw: int, gh: int) -> np.ndarray:
    """box mean of a full-resolution scene's Y plane over each grid cell (no aliasing, unlike the point-sampled grid)"""
    w, h = sc["w"], sc["h"]
    y = np.frombuffer(sc["planes"][i][0], np.uint8).reshape(h, w).astype(np.float32)
    cw, ch = w // gw, h // gh
    return y[:gh * ch, :gw * cw].reshape(gh, ch, gw, cw).mean((1, 3))


def pair_grids(pr: dict, scenes: list | None = None) -> list[dict]:
    """Per pair: luma, reference flow (display px), cell size. scenes (pairs_full, same frames): the reference flow comes
    from the box-averaged full-resolution luma instead of the point-sampled colour grid (fine textures alias there)."""
    out = []
    by = {s["frames"]: s for s in (scenes or [])}
    for p in pr["pairs"]:
        col = next((c for c in p["caps"] if c["kind"] == K_COLOUR and c["emitted"] == 3), None)
        if col is None:
            continue
        y0, y1 = luma(col["data"][0]), luma(col["data"][1])
        sc = by.get((p["frame0"], p["frame1"]))
        if sc is not None and sc["w"] == p["disp_w"] and sc["h"] == p["disp_h"]:
            fx, fy, valid = ref_flow(scene_luma_grid(sc, 0, p["gw"], p["gh"]), scene_luma_grid(sc, 1, p["gw"], p["gh"]))
        else:
            fx, fy, valid = ref_flow(y0, y1)
        sx, sy = p["disp_w"] / p["gw"], p["disp_h"] / p["gh"]
        out.append({"pair": p, "y0": y0, "y1": y1, "fx": fx * sx, "fy": fy * sy, "valid": valid, "sx": sx, "sy": sy})
    return out


def fit_candidate(grids: list[dict], key, seed: int = 1) -> list[dict]:
    """All decodes of one candidate (key = (addr, kind)) over every pair; best first."""
    rng = np.random.default_rng(seed)
    res = []
    for lag in (0, 1):
        for swap in (0, 1):
            us, vs, fxs, fys, sel = [], [], [], [], []
            meta = None
            for g in grids:
                c = next((c for c in g["pair"]["caps"] if (c["addr"], c["kind"]) == key), None)
                if c is None or not (c["emitted"] >> (1 - lag)) & 1:
                    continue
                meta = c
                u, v = raw_values(c["data"][1 - lag], c["num"])
                if swap:
                    u, v = v, u
                m = g["valid"] & np.isfinite(u) & np.isfinite(v)
                us.append(u[m]); vs.append(v[m]); fxs.append(g["fx"][m]); fys.append(g["fy"][m]); sel.append(m)
            if meta is None or not us:
                continue
            u, v, fx, fy = (np.concatenate(x).astype(np.float64) for x in (us, vs, fxs, fys))
            if len(u) < 32:
                continue
            best = None
            for through0 in (True, False):
                ax, bx, ix = ransac_line(u, fx, rng, through0)
                ay, by, iy = ransac_line(v, fy, rng, through0)
                inl = float((ix & iy).mean()) if len(ix) else 0.0
                cand = (inl, ax, bx, ay, by, ix, iy, through0)
                # prefer b = 0 unless free b is clearly better (more inliers by 5 points)
                if best is None or (not through0 and inl > best[0] + 0.05):
                    best = cand
            inl, ax, bx, ay, by, ix, iy, through0 = best
            m = ix & iy
            r2x = r2(u[m], fx[m], ax, bx) if m.any() else 0.0
            r2y = r2(v[m], fy[m], ay, by) if m.any() else 0.0
            # photo-warp check per pair (the same decode)
            e0 = ed = er = 0.0
            for g in grids:
                c = next((c for c in g["pair"]["caps"] if (c["addr"], c["kind"]) == key), None)
                if c is None or not (c["emitted"] >> (1 - lag)) & 1:
                    continue
                uu, vv = raw_values(c["data"][1 - lag], c["num"])
                if swap:
                    uu, vv = vv, uu
                dfx = (ax * uu + bx) / g["sx"]
                dfy = (ay * vv + by) / g["sy"]
                mask = np.ones_like(g["valid"])
                mask[:PATCH, :] = mask[-PATCH:, :] = False
                mask[:, :PATCH] = mask[:, -PATCH:] = False
                z = np.zeros_like(g["y0"])
                e0 += warp_err(g["y0"], g["y1"], z, z, mask)
                ed += warp_err(g["y0"], g["y1"], np.nan_to_num(dfx), np.nan_to_num(dfy), mask)
                er += warp_err(g["y0"], g["y1"], g["fx"] / g["sx"], g["fy"] / g["sy"], mask)
            gain = (e0 - ed) / (e0 - er) if e0 - er > 1e-6 else 0.0
            varies = float(np.ptp(u)) > 1e-6 and float(np.ptp(v)) > 1e-6 and abs(ax) + abs(ay) > 0
            ok = varies and inl >= 0.5 and r2x >= 0.85 and r2y >= 0.85 and gain >= 0.5
            p0 = grids[0]["pair"]
            res.append({"lag": lag, "swap": swap, "ax": ax, "bx": bx, "ay": ay, "by": by, "inliers": inl, "r2x": r2x,
                        "r2y": r2y, "gain": gain, "e0": e0, "edec": ed, "eref": er, "cells": len(u), "ok": ok,
                        "through0": through0, "meta": meta,
                        "name_x": canon(ax, p0["disp_w"], meta["w"], "x"), "name_y": canon(ay, p0["disp_h"], meta["h"], "y")})
    q = lambda r: r["gain"] * min(r["r2x"], r["r2y"]) * r["inliers"]   # noqa: E731
    res.sort(key=lambda r: (r["ok"], q(r)), reverse=True)
    # lag 1 only when it is clearly better: under a smooth camera move both lags fit (the previous frame moved alike)
    if res and res[0]["lag"] == 1 and res[0]["ok"]:
        l0 = next((r for r in res if r["lag"] == 0 and r["swap"] == res[0]["swap"] and r["ok"]), None)
        if l0 is not None and q(l0) >= 0.95 * q(res[0]):
            res.remove(l0)
            res.insert(0, l0)
            l0["lag_note"] = "lag 0 and 1 both fit (smooth motion): lag 0 kept"
    return res


def fit_all(pr: dict, scenes: list | None = None) -> tuple[list[dict], list[tuple]]:
    grids = pair_grids(pr, scenes)
    keys = []
    for p in pr["pairs"]:
        for c in p["caps"]:
            k = (c["addr"], c["kind"])
            if c["kind"] in (K_VXY, K_VZW) and k not in keys:
                keys.append(k)
    out = []
    for k in keys:
        r = fit_candidate(grids, k)
        if r:
            out.append({"key": k, "best": r[0], "all": r})
    return grids, out


def suggest(title: str, r: dict) -> list[str]:
    b, m = r["best"], r["best"]["meta"]
    dec = f"{b['ax']:.6g}:{b['ay']:.6g}:{b['bx']:.6g}:{b['by']:.6g}"
    lines = []
    plain = b["lag"] == 0 and b["swap"] == 0 and m["kind"] == K_VXY and m["fmt"] == 5 and m["num"] in (0, 1, 7)
    if plain:
        lines.append(f"gv_wide: {title} dec={dec}        (mv_fg pin: {title} mv={m['addr']:010x})")
        lines.append(f"gvcache: mv {m['addr']:010x} fmt {m['fmt']} num {m['num']} w {m['w']} h {m['h']} pitch {m['pitch']} "
                     f"alloch {m['alloc_h']} tile {m['tile']} score {m['score']} src CB dec {dec} dn fit")
    else:
        why = [w for w, c in (("lag 1", b["lag"] == 1), ("swap_xy", b["swap"] == 1), (".zw", m["kind"] == K_VZW),
                               ("16_16_16_16", m["fmt"] == 12), (f"num {m['num']}", m["num"] not in (0, 1, 7))) if c]
        lines.append(f"decode {dec} needs {', '.join(why)}: not expressible as gv_wide dec= today (16_16 .xy only)")
    return lines


def parse_pair(pay: bytes) -> dict:
    """PROF_R_PAIR payload (profile_pairs.h pp_pair_hdr_t, pp_cap_hdr_t, cells)."""
    (idx, gw, gh, k, f0, f1, flags, ncap, t0, t1, mad, moving, ys0, ys1, g0, g1, dw, dh) = struct.unpack_from(
        "<8I2Q6f2I", pay, 0)
    p = {"index": idx, "gw": gw, "gh": gh, "k": k, "frame0": f0, "frame1": f1, "flags": flags, "t0": t0, "t1": t1,
         "mad": mad, "moving": moving, "ystd0": ys0, "ystd1": ys1, "gpu_ms0": g0, "gpu_ms1": g1, "disp_w": dw,
         "disp_h": dh, "caps": []}
    o = 80
    for _ in range(ncap):
        (kind, bpc, fmt, num, w, h, pitch, tile, alloch, addr, rtf, score, zrev, em, nz0, nz1) = struct.unpack_from(
            "<2H7IQIiIIII", pay, o)
        p["caps"].append({"kind": kind, "bpc": bpc, "fmt": fmt, "num": num, "w": w, "h": h, "pitch": pitch, "tile": tile,
                          "alloc_h": alloch, "addr": addr, "rtflags": rtf, "score": score, "zrev": zrev, "emitted": em,
                          "nz": (nz0, nz1)})
        o += 64
    n = gw * gh
    for c in p["caps"]:
        dt = np.uint32 if c["bpc"] == 4 else np.float32
        shape = (gh, gw) if c["bpc"] == 4 else (gh, gw, 2)
        d = []
        for _ in range(2):
            d.append(np.frombuffer(pay, dt, n * c["bpc"] // 4, o).reshape(shape).copy())
            o += n * c["bpc"]
        c["data"] = d
    return p


def build_pair(index: int, gw: int, gh: int, k: int, caps: list[dict], disp=(1920, 1080), frames=(100, 101),
               mad=10.0, moving=0.5) -> bytes:
    """Inverse of parse_pair (host tests): caps[i] = kind, bpc, fmt, num, w, h, addr, data = (frame T-1, frame T)."""
    b = struct.pack("<8I2Q6f2I", index, gw, gh, k, frames[0], frames[1], 0, len(caps), 1000, 34333, mad, moving, 40.0,
                    40.0, 0.01, 0.01, disp[0], disp[1])
    for c in caps:
        b += struct.pack("<2H7IQIiIIII", c["kind"], c["bpc"], c.get("fmt", 0), c.get("num", 0), c["w"], c["h"],
                         c.get("pitch", c["w"]), c.get("tile", 14), c.get("alloc_h", c["h"]), c.get("addr", 0),
                         c.get("rtflags", 0), c.get("score", 0), c.get("zrev", 0), c.get("emitted", 3), 0, 0)
    for c in caps:
        for d in c["data"]:
            b += np.ascontiguousarray(d).tobytes()
    return b
