#!/usr/bin/env python3
"""Find camera ViewProj matrices in the copied tables / constant buffers of a profile (profile_read.py --camera).

A 4 x 4 float window (any dword offset, read row-major and transposed) is a perspective ViewProj when (CAMCB_CARBON.md):
  w row (M[3, :3]) is a unit view direction f (|f| = 1 +- 0.015);
  x, y rows (M[0, :3], M[1, :3]) with their small component along f removed (sub-pixel jitter) are orthogonal to each
  other (|cos| < 0.015) and f_y / f_x is a display aspect (16:9, 16:10, 4:3, 21:9, +- 1.5 %), 0.3 <= f_x <= 6;
  z row (M[2, :3]) is collinear with f (standard / reversed Z) or ~0 (infinite reversed Z), with a non-zero offset.
Yaw = atan2(f_x, f_z), pitch = asin(f_y) of the view direction, horizontal FOV = 2 atan(1 / f_x).
"""
import math

import numpy as np

ASPECTS = (16 / 9, 16 / 10, 4 / 3, 21 / 9)


def detect(words: np.ndarray):
    """words: uint32 array. Returns [(dword offset, layout 'row' / 'col', M (4x4 row-major view), info)]."""
    f = words.view(np.float32).astype(np.float64)
    n = len(f)
    if n < 16:
        return []
    win = np.lib.stride_tricks.sliding_window_view(f, 16)
    out = []
    for layout in ("row", "col"):
        M = win.reshape(-1, 4, 4)
        if layout == "col":
            M = M.transpose(0, 2, 1)
        with np.errstate(all="ignore"):
            fv = M[:, 3, :3]
            nf = np.linalg.norm(fv, axis=1)
            cand = np.nonzero(np.isfinite(nf) & (np.abs(nf - 1.0) < 0.015))[0]
            for i in cand:
                m = M[i]
                if not np.isfinite(m).all():
                    continue
                fh = m[3, :3] / np.linalg.norm(m[3, :3])
                x, y, z = m[0, :3], m[1, :3], m[2, :3]
                jx, jy = x @ fh, y @ fh
                xp, yp = x - jx * fh, y - jy * fh
                fx, fy = np.linalg.norm(xp), np.linalg.norm(yp)
                if not (0.3 <= fx <= 6 and 0.3 <= fy <= 10):
                    continue
                if abs(jx) > 0.05 * fx or abs(jy) > 0.05 * fy:
                    continue
                if abs(xp @ yp) / (fx * fy) > 0.015:
                    continue
                r = fy / fx
                if not any(abs(r - a) <= 0.015 * a for a in ASPECTS):
                    continue
                nz = np.linalg.norm(z)
                if nz > 1e-4:
                    if np.linalg.norm(np.cross(z / nz, fh)) > 0.01:
                        continue
                    a_ = z @ fh
                    b_ = m[2, 3] - a_ * m[3, 3]
                else:
                    a_, b_ = 0.0, m[2, 3]
                if abs(b_) < 1e-9:
                    continue
                info = {"fx": fx, "fy": fy, "aspect": r, "hfov": math.degrees(2 * math.atan(1 / fx)),
                        "yaw": math.degrees(math.atan2(fh[0], fh[2])), "pitch": math.degrees(math.asin(max(-1, min(1, fh[1])))),
                        "zkind": "infinite reversed-Z" if nz <= 1e-4 else ("reversed-Z" if a_ < 0.5 else "standard-Z"),
                        "jitter": (jx, jy)}
                out.append((int(i), layout, m, info))
    return out


def find(pr: dict) -> dict:
    """round -> list of hits {rec, foff, addr, off, frame, layout, M, info} over the TABLE chunks of that round"""
    by = {}
    for c in pr["chunks"]:
        if c["kind"] != 2:
            continue
        w = np.frombuffer(c["data"], np.uint32)
        for off, layout, m, info in detect(w):
            by.setdefault(c["round"], []).append({"rec": c.get("rec"), "foff": c.get("foff"), "addr": c["addr"], "off": off * 4,
                                                  "frame": c["frame"], "layout": layout, "M": m, "info": info,
                                                  "ndw": c["ndw"], "depth3": c["ndw"] != 128})
    return by


def report(pr: dict) -> list[str]:
    lines = []
    by = find(pr)
    if not by:
        return ["camera: no ViewProj in the copied tables / constant buffers"]
    prev = None
    for rnd in sorted(by):
        hits = by[rnd]
        groups = {}
        for h in hits:
            key = tuple(np.round(h["M"].ravel(), 4))
            groups.setdefault(key, []).append(h)
        ranked = sorted(groups.values(), key=len, reverse=True)
        main = ranked[0][0]
        i = main["info"]
        d = "" if prev is None else f", d yaw {i['yaw'] - prev['yaw']:+.3f} d pitch {i['pitch'] - prev['pitch']:+.3f} vs previous round"
        lines.append(f"camera round {rnd}: {len(hits)} hits, {len(groups)} distinct; main x{len(ranked[0])}: yaw {i['yaw']:+.3f} "
                     f"pitch {i['pitch']:+.3f} hfov {i['hfov']:.2f} f {i['fx']:.5f}/{i['fy']:.5f} ({i['aspect']:.4f}) "
                     f"{main['layout']}-major {i['zkind']} | rec {main['rec']} file 0x{(main['foff'] or 0):x} "
                     f"{main['addr']:010x}+0x{main['off']:x} frame {main['frame']}{d}")
        for g in ranked[1:6]:
            j = g[0]["info"]
            lines.append(f"    other x{len(g)}: yaw {j['yaw']:+.3f} pitch {j['pitch']:+.3f} hfov {j['hfov']:.2f} rec {g[0]['rec']} "
                         f"{g[0]['addr']:010x}+0x{g[0]['off']:x}")
        prev = i
    return lines
