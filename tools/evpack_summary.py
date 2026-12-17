#!/usr/bin/env python3
"""Per title 'what we know / what to do next' from evidence packs (classic/source/evpack.h, tools/evpack_read.py).

  python tools/evpack_summary.py DIR_OR_ZIP_OR_FILES... [--json] [--out DIR]

DIR / .zip: a /data/bb_probe upload (evpack-<CUSA>-<ver>-a.bin / -b.bin are picked out); files: packs directly.
Short and deterministic (one block per title, like tools/diag_one.py). Private: the packs hold game addresses.
"""
import argparse
import json
import pathlib
import re
import sys
import tempfile
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evpack_read as ER  # noqa: E402

NAME = re.compile(r"evpack-(CUSA\d{5})-([^-]+)-([ab])\.bin$")


def _kv(s: str, key: str, pat: str = r"(\S+)"):
    m = re.search(r"\b" + re.escape(key) + r" " + pat, s or "")
    return m.group(1) if m else None


def _snap(sm: dict, key: str) -> str:
    v = sm["snap"].get(key)
    return v[-1] if v else ""


def collect(paths: list) -> dict:
    """title -> {'ver', 'a': summary, 'b': summary} (newest version per title)"""
    files = []
    for p in map(pathlib.Path, paths):
        if p.is_dir():
            files += [x for x in p.iterdir() if NAME.search(x.name)]
        elif p.suffix == ".zip":
            td = pathlib.Path(tempfile.mkdtemp(prefix="evpack_"))
            with zipfile.ZipFile(p) as z:
                for n in z.namelist():
                    if NAME.search(n):
                        files.append(pathlib.Path(z.extract(n, td)))
        elif NAME.search(p.name):
            files.append(p)
    out = {}
    for f in sorted(files):
        m = NAME.search(f.name)
        t = out.setdefault(m.group(1), {"ver": m.group(2)})
        t["ver"] = max(t["ver"], m.group(2))
        try:
            t[m.group(3)] = ER.read_pack(f, None, images=False) if not hasattr(collect, "out") else \
                ER.read_pack(f, collect.out / f.stem, images=True)
        except SystemExit as e:
            t[m.group(3) + "_error"] = str(e)
    return out


def _caps(sm: dict):
    for p in sm.get("pairs", []):
        for c in p["caps"]:
            yield p, c


def title_lines(title: str, t: dict) -> list:
    a, b = t.get("a"), t.get("b")
    L = [f"=== {title} ver {t['ver']} (evidence pack: part A {'yes' if a else 'no'}, part B {'yes' if b else 'no'})"]
    know, todo, gaps = [], [], []
    last = b or a
    if not last:
        return L + ["  no readable pack: " + "; ".join(v for k, v in t.items() if k.endswith("_error"))]
    st = _snap(last, "state")
    if st:
        know.append("ladder: canvas %s netpool %s framegen %s inert '%s' display fmt %s, flexible free %s" % (
            _kv(st, "canvas"), _kv(st, "netpool"), _kv(st, "framegen"), (re.search(r"inert '([^']*)'", st) or [None, "?"])[1],
            _kv(st, "fmt"), _kv(st, "free")))
    memo = _snap(last, "memo files")
    if memo and not memo.startswith("none"):
        know.append("memo: " + memo)
    # outcome
    why = next((k for k in (b or {}).get("snap", {}) if k.startswith("B at") or k.startswith("B after")), None)
    srch = _snap(last, "search")
    V, Z, TAA = _snap(last, "V"), _snap(last, "Z"), _snap(last, "TAA")
    vok, vaddr = _kv(V, "ok"), _kv(V, "addr")
    dec = (re.search(r"decode '([^']*)'", V) or [None, "?"])[1]
    if why:
        know.append(f"outcome: {why} (search: {srch.split('|')[0].strip()})")
    else:
        gaps.append("part B (the outcome) missing: the session ended before LOCK / give-up / 10 min of gameplay")
        todo.append("play >= 2 min of gameplay with camera movement in one session (part B is written at LOCK / give-up)")
    if vok == "1":
        vf = re.search(r"addr [0-9a-f]+ (\S+ \S+ \S+)", V)
        know.append(f"vectors: {vaddr} {vf.group(1) if vf else ''} decode '{dec}'")
    zaddr, zp = _kv(Z, "addr"), re.search(r"proven (\d) ([0-9a-f]{10})", Z)
    if Z:
        know.append(f"depth: {zaddr} ok {_kv(Z, 'ok')}, proven {zp.group(1) if zp else '?'}")
    tv, th, td = _kv(TAA, "vel"), _kv(TAA, "hist"), _kv(TAA, "depth")
    if TAA and _kv(TAA, "found") not in (None, "0"):
        know.append(f"TAA pass: vel {tv} hist {th} depth {td}")
        if vok == "1" and tv and tv != vaddr:
            todo.append(f"TAA pass reads velocity {tv}, the decided vectors are {vaddr}: compare both captures in the "
                        f"preview (fit / flow PNG); the binding is not proof that it is sampled")
        if td and zaddr and td not in (zaddr, "0000000000"):
            todo.append(f"TAA pass reads depth {td}, chosen depth is {zaddr}: compare the two depth previews")
    # rounds
    if a:
        rr = a["rounds"]
        if a["open"] and "no memory for the rounds" in a["open"]:
            gaps.append("PM4 rounds skipped (FlexibleMemory < tables + 4 MB)")
        elif rr:
            know.append(f"PM4 rounds: {len(rr)} (frames {rr[0]['frame']}..{rr[-1]['frame']}), {sum(r['chunks'] for r in rr)} "
                        f"chunks ({a['same_records']} SAME)")
            todo.append("replay the TAA detector on the rounds: profile_read.py <out>/rounds.prof.bin --replay 0 --taa")
        else:
            gaps.append("PM4 rounds: none (the frame never published while part A ran)")
    # previews
    pairs = [p for s in (a, b) if s for p in s["pairs"]]
    if not pairs:
        gaps.append("no preview pair (FG path not running, scanout not 8 / 10-bit, or no game frame in time)")
    for s, tag in ((a, "A"), (b, "B")):
        if not s:
            continue
        for p in s["pairs"]:
            vel = [c for c in p["caps"] if c["kind"].startswith("vel")]
            dz = [c for c in p["caps"] if c["kind"] == "depth"]
            fits = {f["addr"]: f for f in p.get("fit", [])}
            know.append(f"preview {tag}: frames {p['frames']} {'still' if p['still'] else 'moving'} mad {p['mad']:.1f}, "
                        f"{len(vel)} velocity, {len(dz)} depth" + (", history" if any(c.get('taa') == 'history' for c in p['caps']) else ""))
            for c in vel:
                if c.get("nonzero", 0) < 0.01 and not p["still"]:
                    todo.append(f"velocity {c['addr']} {c['fmt']} {c['w']}x{c['h']} is ~0 while the camera moves: not a motion "
                                f"target (or cleared before the end of the frame)")
                if c["kind"] == "vel_bf16" and c.get("nonzero", 0) > 0.2:
                    f32 = fits.get(c["addr"])
                    if f32 and f32["ok"]:
                        todo.append(f"32_32 {c['addr']} {c['w']}x{c['h']} fits the colour motion (decode {f32['decode']}): "
                                    f"a real vector target, allow it in the candidate format filter")
                    else:
                        todo.append(f"32_32 {c['addr']} {c['w']}x{c['h']} is non-zero (p95 {c.get('mag_p95', 0):.3g}) but "
                                    f"no decode fits the colour motion: likely not vectors (a Hi-Z depth pyramid looks "
                                    f"like this); compare its PNG with the depth previews")
            if len(dz) >= 2:
                ch = [c for c in dz if c.get("chosen")]
                ot = [c for c in dz if not c.get("chosen")]
                if ch and ot and ch[0].get("flat") and not ot[0].get("flat"):
                    todo.append(f"chosen depth {ch[0]['addr']} is flat, {ot[0]['addr']} has structure: depth pick wrong")
            for ad, f in fits.items():
                know.append(f"decode fit {ad} ({f['kind']}): {'OK' if f['ok'] else 'no'} r2 {f['r2x']:.2f}/{f['r2y']:.2f} "
                            f"gain {f['gain']:.2f} inliers {f['inliers']:.2f} decode {f['decode']}")
                if f["ok"] and vok == "1" and ad != vaddr:
                    todo.append(f"{ad} ({f['kind']}) fits the colour motion but the decided vectors are {vaddr}: check the pick")
    cams = [c for s in (a, b) if s for c in s["camera"]["cb"]]
    vp = [c for c in cams if c["viewproj"]]
    if vp:
        ys = [(c["frame"], round(c["viewproj"][0]["yaw"], 3), round(c["viewproj"][0]["pitch"], 3)) for c in vp]
        know.append(f"camera CB pairs: {len(vp)} buffers with ViewProj (frame, yaw, pitch) {ys[:4]}")
        todo.append("check camera motion offline: reproject preview colour T-1 -> T with the two ViewProj + chosen depth")
    elif cams:
        gaps.append("camera buffers copied but no ViewProj found in them")
    else:
        rounds_cam = [h for s in (a, b) if s for v in s["camera"]["rounds"].values() for h in v]
        if rounds_cam:
            know.append(f"camera ViewProj in the rounds' constant buffers: {len(rounds_cam)} hits (not frame-matched)")
        gaps.append("no frame-matched camera buffers (cam_cb off or no watched CB): add cam_cb for this title")
    L += ["  know: " + x for x in know] + ["  next: " + x for x in todo] + ["  missing: " + x for x in gaps]
    return L


def summarize(paths: list) -> list:
    out = []
    for title, t in sorted(collect(paths).items()):
        out += title_lines(title, t)
    return out or ["no evidence packs (evpack-<CUSA>-<ver>-a.bin / -b.bin) found"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", type=pathlib.Path, help="also unpack every pack (PNG / npy / JSON) under this directory")
    a = ap.parse_args()
    if a.out:
        collect.out = a.out
    if a.json:
        print(json.dumps({k: {p: v[p] for p in ("ver",)} | {"lines": title_lines(k, v)} for k, v in collect(a.paths).items()},
                         indent=1, default=str))
    else:
        print("\n".join(summarize(a.paths)))


if __name__ == "__main__":
    main()
