#!/usr/bin/env python3
"""Read an evidence pack (classic/source/evpack.h): /data/bb_probe/evpack-<CUSA>-<ver>-a.bin / -b.bin.

  python tools/evpack_read.py PACK.bin [--out DIR] [--text]

Writes into DIR (default: PACK.bin without the extension + '_evpack'):
  summary.json            OPEN / END lines, the decision snapshot (SNAP lines by key), rounds (frames, chunks, SAME
                          records resolved), preview pairs (every capture with statistics), camera buffers (ViewProj found
                          by tools/camfind.py per frame and per round), sizes
  pair<i>_<cap>_<kind>_<f>.png   previews of the pair (f 0 = frame T-1, 1 = frame T): colour / TAA history (RGB),
                          depth (min / max of the cell, normalised over both frames), velocity (flow colour: hue = direction,
                          brightness = length, normalised over the capture)
  pair<i>_<cap>_<kind>.npy       the decoded cell values (float32: velocity [2, gh, gw, 2], depth [2, gh, gw, 2])
  rounds.prof.bin         the PM4 rounds as a profile v2 file (SAME records expanded): tools/profile_read.py --replay R
                          [--taa] / --camera work on it unchanged
The pack holds game addresses and command buffers: keep it private.
"""
import argparse
import json
import pathlib
import struct
import sys
import zlib

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import camfind  # noqa: E402
import mvfit  # noqa: E402

MAGIC = b"VCFGEVP1"
R_TEXT, R_SUBMITS, R_CHUNK, R_END, R_PAIR, R_SAME, R_CAMCB = 1, 2, 3, 4, 5, 7, 8
K_COLOUR, K_DEPTH, K_VXY, K_VZW, K_V32, K_RGBA = 0, 1, 2, 3, 4, 5
KIND_NAME = {K_COLOUR: "colour", K_DEPTH: "depth", K_VXY: "vel_xy", K_VZW: "vel_zw", K_V32: "vel_bf16", K_RGBA: "rgba"}
FMT = {1: "8", 2: "16", 3: "8_8", 4: "32", 5: "16_16", 6: "10_11_11", 7: "11_11_10", 8: "10_10_10_2", 9: "2_10_10_10",
       10: "8_8_8_8", 11: "32_32", 12: "16_16_16_16", 14: "32_32_32_32"}
ZFMT = {1: "Z16", 2: "Z24", 3: "Z32F"}


def fnv(words: bytes) -> int:
    """FNV-1a over 32-bit words (profile.c prof_i_hash)"""
    a = np.frombuffer(words, np.uint32)
    h = 2166136261
    for i in range(0, len(a), 1):
        h = ((h ^ int(a[i])) * 16777619) & 0xFFFFFFFF
    return h


def parse(path: pathlib.Path) -> dict:
    b = path.read_bytes()
    if b[:8] != MAGIC:
        raise SystemExit(f"{path}: not an evidence pack (magic {b[:8]!r})")
    out = {"file": path.name, "bytes": len(b), "text": [], "submits": [], "chunks": [], "same": 0, "same_unresolved": 0,
           "pairs": [], "bad_pairs": 0, "camcb": [], "end": None, "truncated": False}
    known = {}   # (addr, ndw, hash) -> data of the CHUNK written in full
    p, rec = 8, -1
    while p + 8 <= len(b):
        typ, ln = struct.unpack_from("<II", b, p)
        rec += 1
        if p + 8 + ln > len(b):
            out["truncated"] = True
            break
        pay = b[p + 8:p + 8 + ln]
        p += 8 + ln
        if typ in (R_TEXT, R_END):
            t = struct.unpack_from("<Q", pay)[0]
            s = pay[8:].rstrip(b"\0").decode("utf-8", "replace")
            if typ == R_TEXT:
                out["text"].append((t, s))
            else:
                out["end"] = (t, s)
        elif typ == R_SUBMITS:
            rnd, fr, n, cut = struct.unpack_from("<IIII", pay)
            ents = [struct.unpack_from("<QIHH", pay, 16 + 16 * i) for i in range(n)]
            out["submits"].append({"round": rnd, "frame": fr, "cut": cut, "entries": ents})
        elif typ in (R_CHUNK, R_SAME):
            a, kind, fr, rnd, call, entry, ndw = struct.unpack_from("<QIIIHHI", pay)
            same = typ == R_SAME
            if same:
                h, flags = struct.unpack_from("<II", pay, 28)
                data = known.get((a, ndw, h))
                out["same"] += 1
                if data is None:
                    out["same_unresolved"] += 1
                    data = b"\0" * (ndw * 4)
            else:
                data = pay[28:28 + ndw * 4]
                flags = struct.unpack_from("<I", pay, 28 + ndw * 4)[0]
                known[(a, ndw, fnv(data))] = data
            out["chunks"].append({"addr": a, "kind": kind, "frame": fr, "round": rnd, "call": call, "entry": entry,
                                  "ndw": ndw, "data": data, "flags": flags, "same": same, "rec": rec})
        elif typ == R_PAIR:
            try:
                out["pairs"].append(mvfit.parse_pair(pay))
            except (struct.error, ValueError):
                out["bad_pairs"] += 1
        elif typ == R_CAMCB:
            s, w, va, nb, fr, how, _ = struct.unpack_from("<IIQIIII", pay)
            out["camcb"].append({"slot": s, "watch": w, "va": va, "bytes": nb, "frame": fr,
                                 "how": "cpu" if how == 1 else "gpu", "data": pay[32:32 + nb]})
    return out


# ---- PNG (8-bit grey / RGB, no dependencies)
def write_png(path: pathlib.Path, a: np.ndarray) -> None:
    a = np.ascontiguousarray(a, np.uint8)
    h, w = a.shape[:2]
    ct = 2 if a.ndim == 3 else 0
    raw = b"".join(b"\0" + a[y].tobytes() for y in range(h))

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ct, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def rgba_img(c: np.ndarray) -> np.ndarray:
    return np.stack([(c & 0xFF), (c >> 8) & 0xFF, (c >> 16) & 0xFF], -1).astype(np.uint8)


def norm01(a: np.ndarray, lo=None, hi=None) -> np.ndarray:
    f = np.where(np.isfinite(a), a, np.nan)
    lo = np.nanmin(f) if lo is None else lo
    hi = np.nanmax(f) if hi is None else hi
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        return np.zeros(a.shape, np.float32)
    return np.clip((np.nan_to_num(f, nan=lo) - lo) / (hi - lo), 0, 1).astype(np.float32)


def flow_img(fx: np.ndarray, fy: np.ndarray, scale: float) -> np.ndarray:
    mag = np.hypot(fx, fy)
    ang = (np.arctan2(fy, fx) + np.pi) / (2 * np.pi)
    v = np.clip(np.nan_to_num(mag / scale if scale > 0 else mag * 0), 0, 1)
    h6 = (ang * 6.0) % 6.0
    i = np.floor(h6).astype(int)
    f = h6 - i
    p, q, t = np.zeros_like(v), v * (1 - f), v * f
    r = np.choose(i % 6, [v, q, p, p, t, v])
    g = np.choose(i % 6, [t, v, v, q, p, p])
    bl = np.choose(i % 6, [p, p, t, v, v, q])
    return (np.stack([r, g, bl], -1) * 255).astype(np.uint8)


def bf16(u: np.ndarray) -> np.ndarray:
    return (u.astype(np.uint32) << 16).view(np.float32)


def cap_values(c: dict) -> np.ndarray | None:
    """decoded cells [2 frames, gh, gw, 2] (velocity / depth min-max), None for colour."""
    k = c["kind"]
    if k in (K_COLOUR, K_RGBA):
        return None
    out = []
    for d in c["data"]:
        if k == K_DEPTH:
            out.append(d.astype(np.float32))
        elif k == K_V32 and c["num"] in (4, 5):   # 32_32 UINT / SINT: only the high 16 bits of each channel (x 65536)
            lo, hi = (d & 0xFFFF).astype(np.uint16), (d >> 16).astype(np.uint16)
            if c["num"] == 5:
                lo, hi = lo.view(np.int16), hi.view(np.int16)
            out.append(np.stack([lo.astype(np.float32) * 65536.0, hi.astype(np.float32) * 65536.0], -1))
        elif k == K_V32:   # 32_32 FLOAT: bfloat16 of each channel
            out.append(np.stack([bf16(d & 0xFFFF), bf16(d >> 16)], -1))
        else:
            x, y = mvfit.raw_values(d, c["num"])
            out.append(np.stack([x, y], -1))
    return np.stack(out, 0)


def cap_stats(c: dict, v: np.ndarray | None) -> dict:
    s = {"kind": KIND_NAME.get(c["kind"], str(c["kind"])), "addr": f"{c['addr']:010x}", "w": c["w"], "h": c["h"],
         "fmt": (ZFMT if c["kind"] == K_DEPTH else FMT).get(c["fmt"], str(c["fmt"])), "num": c["num"],
         "score": c["score"], "emitted": c["emitted"], "nonzero_cells": list(c["nz"])}
    if c["kind"] == K_DEPTH:
        s["chosen"] = c["score"] != -1
        s["zrev"] = c["zrev"]
    if c["kind"] == K_RGBA:
        s["taa"] = "history" if c["score"] == 7001 else "velocity (colour view)"
    if c["kind"] in (K_VXY, K_VZW, K_V32) and c["score"] in (7000, 7001):
        s["taa"] = "velocity"
    if v is None:
        d = c["data"][1]
        s["mean_rgb"] = [float(x) for x in rgba_img(d).reshape(-1, 3).mean(0)]
        s["changed_cells"] = float(np.mean(c["data"][0] != c["data"][1]))
        return s
    fin = np.isfinite(v)
    s["finite"] = float(fin.mean())
    vv = np.where(fin, v, 0)
    if c["kind"] == K_DEPTH:
        s["min"] = float(vv[..., 0].min()); s["max"] = float(vv[..., 1].max())
        s["flat"] = bool(np.nanstd(vv[1, ..., 1]) < 1e-7)
    else:
        mag = np.hypot(vv[1, ..., 0], vv[1, ..., 1])
        s["nonzero"] = float(np.mean(mag > 1e-6))
        s["mag_p50"] = float(np.percentile(mag, 50)); s["mag_p95"] = float(np.percentile(mag, 95))
        s["mean_xy"] = [float(vv[1, ..., 0].mean()), float(vv[1, ..., 1].mean())]
    return s


def fit_pair(pr: dict) -> list[dict]:
    """mvfit.fit_all over one pair; 32_32 (bf16) captures go in as raw half floats (K_VXY, FLOAT)."""
    q = dict(pr)
    q["caps"] = []
    for c in pr["caps"]:
        if c["kind"] == K_V32:
            c2 = dict(c)
            h = []
            for d in c["data"]:
                x = bf16(d & 0xFFFF).astype(np.float16).view(np.uint16).astype(np.uint32)
                y = bf16(d >> 16).astype(np.float16).view(np.uint16).astype(np.uint32)
                h.append(x | (y << 16))
            c2.update(kind=K_VXY, num=7, data=h, addr=c["addr"] | (1 << 60))   # marked: a 32_32 target
            q["caps"].append(c2)
        else:
            q["caps"].append(c)
    _, fits = mvfit.fit_all({"pairs": [q]})
    out = []
    for f in fits:
        b = f["best"]
        a = f["key"][0]
        out.append({"addr": f"{a & ((1 << 60) - 1):010x}", "kind": KIND_NAME.get(K_V32 if a >> 60 else f["key"][1]),
                    "ok": bool(b["ok"]), "r2x": float(b["r2x"]), "r2y": float(b["r2y"]), "gain": float(b["gain"]),
                    "inliers": float(b["inliers"]), "lag": int(b["lag"]), "swap": int(b["swap"]),
                    "decode": f"{b['name_x']} / {b['name_y']}", "ax": float(b["ax"]), "ay": float(b["ay"])})
    return out


def cam_hits(words: bytes) -> list[dict]:
    w = np.frombuffer(words[:len(words) // 4 * 4], np.uint32)
    hits = []
    for off, layout, m, info in camfind.detect(w):
        hits.append({"off": off * 4, "layout": layout, "M": [[float(x) for x in r] for r in m],
                     "hfov": info["hfov"], "yaw": info["yaw"], "pitch": info["pitch"], "zkind": info["zkind"]})
    return hits


def snap_dict(text: list) -> dict:
    snaps = {}
    for _, s in text:
        if s.startswith("SNAP "):
            k, _, v = s[5:].partition(": ")
            snaps.setdefault(k, []).append(v)
    return snaps


def rounds_info(pk: dict) -> list[dict]:
    r = []
    for sb in pk["submits"]:
        ch = [c for c in pk["chunks"] if c["round"] == sb["round"]]
        r.append({"round": sb["round"], "frame": sb["frame"], "entries": len(sb["entries"]), "chunks": len(ch),
                  "same": sum(c["same"] for c in ch), "dwords": sum(c["ndw"] for c in ch),
                  "changed_during_copy": sum(1 for c in ch if c["flags"] & 1), "cut": sum(1 for c in ch if c["flags"] & 2)})
    return r


def write_profile(pk: dict, path: pathlib.Path) -> None:
    """the rounds as a profile v2 file (tools/profile_read.py): TEXT, SUBMITS, CHUNK (SAME expanded)"""
    o = bytearray(b"VCFGPRF2")

    def rec(t, pay):
        o.extend(struct.pack("<II", t, len(pay))); o.extend(pay)
    for t, s in pk["text"]:
        e = s.encode()
        e += b"\0" * ((4 - (len(e) + 8) % 4) % 4)
        rec(R_TEXT, struct.pack("<Q", t) + e)
    for sb in pk["submits"]:
        pay = struct.pack("<IIII", sb["round"], sb["frame"], len(sb["entries"]), sb["cut"])
        pay += b"".join(struct.pack("<QIHH", *e) for e in sb["entries"])
        rec(R_SUBMITS, pay)
    for c in pk["chunks"]:
        rec(R_CHUNK, struct.pack("<QIIIHHI", c["addr"], c["kind"], c["frame"], c["round"], c["call"], c["entry"], c["ndw"]) +
            c["data"] + struct.pack("<I", c["flags"]))
    path.write_bytes(bytes(o))


def read_pack(path: pathlib.Path, out: pathlib.Path | None = None, images: bool = True) -> dict:
    pk = parse(path)
    out = out or path.with_name(path.stem + "_evpack")
    out.mkdir(parents=True, exist_ok=True)
    opens = [s for _, s in pk["text"] if s.startswith("OPEN evpack")]
    sm = {"file": pk["file"], "bytes": pk["bytes"], "open": opens[0] if opens else None,
          "end": pk["end"][1] if pk["end"] else None, "truncated": pk["truncated"], "snap": snap_dict(pk["text"]),
          "lines": [s for _, s in pk["text"] if not s.startswith("SNAP ")],
          "rounds": rounds_info(pk), "same_records": pk["same"], "same_unresolved": pk["same_unresolved"],
          "pairs": [], "bad_pairs": pk["bad_pairs"], "camera": {"cb": [], "rounds": {}}}
    for i, pr in enumerate(pk["pairs"]):
        ps = {"index": i, "frames": [pr["frame0"], pr["frame1"]], "dt_ms": (pr["t1"] - pr["t0"]) / 1000.0,
              "mad": pr["mad"], "moving": pr["moving"], "still": bool(pr["flags"] & 4), "grid": [pr["gw"], pr["gh"]],
              "caps": []}
        for j, c in enumerate(pr["caps"]):
            v = cap_values(c)
            st = cap_stats(c, v)
            ps["caps"].append(st)
            if not images:
                continue
            base = f"pair{i}_{j}_{st['kind']}"
            if v is None:
                for f in range(2):
                    write_png(out / f"{base}_{f}.png", rgba_img(c["data"][f]))
                continue
            np.save(out / f"{base}.npy", v.astype(np.float32))
            if c["kind"] == K_DEPTH:
                lo, hi = np.nanmin(np.where(np.isfinite(v), v, np.nan)), np.nanmax(np.where(np.isfinite(v), v, np.nan))
                for f in range(2):
                    write_png(out / f"{base}_{f}.png", (norm01(v[f, ..., 1], lo, hi) * 255).astype(np.uint8))
            else:
                mag = np.hypot(np.nan_to_num(v[..., 0]), np.nan_to_num(v[..., 1]))
                sc = float(np.percentile(mag, 99)) if mag.size else 0.0
                for f in range(2):
                    write_png(out / f"{base}_{f}.png", flow_img(np.nan_to_num(v[f, ..., 0]), np.nan_to_num(v[f, ..., 1]), sc))
        try:   # the velocity decode fit of tools/mvfit.py over this pair (offline check of the decision)
            ps["fit"] = fit_pair(pr)
        except Exception as e:   # noqa: BLE001 - the fit is optional; a pair without colour / velocity has none
            ps["fit_error"] = str(e)[:120]
        sm["pairs"].append(ps)
    for cb in pk["camcb"]:
        sm["camera"]["cb"].append({"slot": cb["slot"], "watch": cb["watch"], "va": f"{cb['va']:010x}", "bytes": cb["bytes"],
                                   "frame": cb["frame"], "how": cb["how"], "viewproj": cam_hits(cb["data"])})
    if pk["chunks"]:
        by = camfind.find({"chunks": [c for c in pk["chunks"] if c["kind"] == 2]})
        for rnd, hits in by.items():
            sm["camera"]["rounds"][str(rnd)] = [{"addr": f"{h['addr']:010x}", "off": h["off"], "frame": h["frame"],
                                                 "hfov": h["info"]["hfov"], "yaw": h["info"]["yaw"], "pitch": h["info"]["pitch"]}
                                                for h in hits[:16]]
        write_profile(pk, out / "rounds.prof.bin")
    (out / "summary.json").write_text(json.dumps(sm, indent=1, default=str), encoding="utf-8")
    return sm


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pack", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path)
    ap.add_argument("--text", action="store_true", help="print every TEXT line")
    a = ap.parse_args()
    sm = read_pack(a.pack, a.out)
    print(f"{sm['file']}: {sm['bytes']} bytes | {sm['open']} | end: {sm['end']}{' | TRUNCATED' if sm['truncated'] else ''}")
    for r in sm["rounds"]:
        print(f"  round {r['round']}: frame {r['frame']}, {r['entries']} entries, {r['chunks']} chunks ({r['same']} same), "
              f"{r['dwords']} dw")
    for p in sm["pairs"]:
        print(f"  pair {p['index']}: frames {p['frames']} dt {p['dt_ms']:.1f} ms mad {p['mad']:.2f}{' (still)' if p['still'] else ''}")
        for c in p["caps"]:
            print("    " + ", ".join(f"{k} {v}" for k, v in c.items() if k not in ("mean_rgb",)))
    for c in sm["camera"]["cb"]:
        vp = c["viewproj"][0] if c["viewproj"] else None
        print(f"  camera CB {c['va']} frame {c['frame']} ({c['how']}): " +
              (f"ViewProj @+{vp['off']} yaw {vp['yaw']:+.3f} pitch {vp['pitch']:+.3f} hfov {vp['hfov']:.1f}" if vp else "no ViewProj"))
    if a.text:
        for _, s in parse(a.pack)["text"]:
            print("  | " + s)


if __name__ == "__main__":
    main()
