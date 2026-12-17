#!/usr/bin/env python3
"""Collect the game-vector search results of many titles (gv_scan, work-scan).

usage: scan_collect.py FOLDER [-v] [--csv OUT.csv]

FOLDER (searched recursively) holds what was downloaded from /data/bb_probe and the log folder of the console:
  gvw-<CUSA>.txt / gvw-<CUSA>.old.txt  the search journal (one '---- session' block per game start; SUMMARY lines
                                       from work-scan prx on, TRY / FAIL / DONE / TRUSTED / CONFIRMED / GIVE UP before)
  gvcache-<CUSA>.txt                   the confirmed targets (mv ... dec ... dn <decode>, z ..., fails, vfails)
  trace-<CUSA>.txt / boot-<CUSA>.txt   the plugin log (a ring: only used for arming / gating / depth lines)
Prints one row per CUSA: found or not, target and decode, time to TRUSTED, candidates and decodes tried, failures by
reason (checks = 15 failed checks, moving = moving frames without evidence, zero = zero vectors on a moving picture),
why the search gave up, walk CPU. -v adds one line per session. Reads text only; never writes into FOLDER.
"""
import argparse
import csv
import pathlib
import re
import sys
from collections import defaultdict

T = r"\s*(?P<t>\d+\.\d+)\s+"
RX = {
    "session": re.compile(r"^---- session: title (?P<cusa>CUSA\d{5}) ver (?P<ver>\S+)"),
    "walk": re.compile(T + r"walk scan (?P<n>\d+): (?P<pieces>\d+) pieces, coverage (?P<cov>\d+)/(?P<tot>\d+) draws, "
                           r"(?P<res>[^,]+), .* (?P<us>\d+) us total, (?P<max>\d+) us max"),
    "try": re.compile(T + r"TRY (?P<a>[0-9a-f]{10}) 16_16 (?P<num>\S+) (?P<wh>\d+x\d+) decode (?P<i>\d+)/(?P<n>\d+) "
                          r"'(?P<dec>[^']*)'.*score (?P<score>-?\d+), writer (?P<wr>\w+)"),
    "fail": re.compile(T + r"FAIL (?P<a>[0-9a-f]{10}) decode (?P<i>\d+)/(?P<n>\d+) '(?P<dec>[^']*)'"),
    "done": re.compile(T + r"DONE (?P<a>[0-9a-f]{10}): all (?P<n>\d+) decodes failed"),
    "trusted": re.compile(T + r"TRUSTED (?P<a>[0-9a-f]{10}) after"),
    "confirmed": re.compile(T + r"CONFIRMED velocity (?P<a>[0-9a-f]{10})(?: decode '(?P<dec>[^']*)')?"),
    "giveup": re.compile(T + r"GIVE UP (?P<rest>.*)"),
    "window": re.compile(T + r"window (?P<a>[0-9a-f]{10}) '(?P<dec>[^']*)' shadow (?P<sh>\d+) good (?P<g>\d+) .* "
                             r"none (?P<none>\d+) bad (?P<bad>\d+) quiet (?P<q>\d+)/"),
    "sum_found": re.compile(T + r"SUMMARY (?P<cusa>CUSA\d{5}) ver (?P<ver>\S+) FOUND (?P<a>[0-9a-f]{10}) '(?P<dec>[^']*)' "
                                r"(?P<how>.*?) \(at (?P<at>[\d.]+) s\)"),
    "sum_none": re.compile(T + r"SUMMARY (?P<cusa>CUSA\d{5}) ver (?P<ver>\S+) NONE: (?P<why>.*)$"),
    "sum_cost": re.compile(T + r"SUMMARY cost: search (?P<search>[\d.]+) s, walk CPU (?P<cpu>[\d.]+) s \((?P<ucpu>[\d.]+) s "
                               r"untrusted\), scans (?P<scans>\d+) \(game (?P<game>\d+)\), depth (?P<depth>\w+), 16_16 seen "
                               r"(?P<seen>\d+), tried (?P<tried>\d+)"),
    "sum_cand": re.compile(T + r"SUMMARY cand (?P<a>[0-9a-f]{10}) 16_16 (?P<num>\S+) (?P<wh>\d+x\d+) (?P<sc>.*?), writer "
                               r"(?P<wr>\w+): decodes tried (?P<tried>\d+) of (?P<nh>\d+), failed (?P<f>\d+) \(checks "
                               r"(?P<c>\d+), moving (?P<m>\d+), zero (?P<z>\d+), other (?P<o>\d+)\)"),
    "status": re.compile(T + r"SCAN status: search (?P<search>[\d.]+) s"),
}
TRACE = {
    "scan_armed": re.compile(r"gv_scan: title (CUSA\d{5}) searched"),
    "default": re.compile(r"gv_wide: title (CUSA\d{5}) searched by default"),
    "not_listed": re.compile(r"gv_scan file present, title (CUSA\d{5}) not listed"),
    "over": re.compile(r"GVS gv_scan: the search is over \((?P<why>.*)\)"),
    "gated": re.compile(r"GVS scans gated"),
    "depth": re.compile(r"GVZ depth target (?:cached|confirmed): (?P<a>[0-9a-f]{10})"),
    "nodepth": re.compile(r"GVP: no depth target in this frame"),
    "classic": re.compile(r"stays on classic frame generation"),
    "armed": re.compile(r"\[bb_probe\] gv: depth probe armed"),
    "mv_not": re.compile(r"mv_fg file present, title CUSA\d{5} not listed"),
    "canvas_vec": re.compile(r"CANVAS: game vectors (?P<a>[0-9a-f]{10}) .*-> gmv passes"),
}


class Session:
    def __init__(self, cusa, ver, src):
        self.cusa, self.ver, self.src = cusa, ver, src
        self.cands = {}          # addr -> dict(num, wh, score, writer, tried:set, failed:set, done)
        self.walk_us = 0
        self.walks = 0
        self.t_first_walk = self.t_first_try = self.t_trusted = None
        self.trusted = self.confirmed = None
        self.dec = None
        self.giveup = None
        self.sum = {}            # SUMMARY lines (prx of work-scan)
        self.sum_cands = []
        self.cur_dec = {}        # addr -> last TRY decode
        self.windows = defaultdict(lambda: [0, 0, 0, 0])   # addr'dec -> shadow, good, none, bad

    def cand(self, a):
        return self.cands.setdefault(a, {"num": "?", "wh": "?", "score": "?", "writer": "?", "tried": [],
                                         "failed": [], "done": False})

    @property
    def found(self):
        return bool(self.confirmed or self.trusted or "found" in self.sum)

    @property
    def result(self):
        if "found" in self.sum or self.confirmed:
            return "FOUND"
        if "none" in self.sum or self.giveup:
            return "NONE"
        if self.trusted:
            return "TRUSTED"
        return "open" if (self.cands or self.walks) else "no scan"

    def time_to_trusted(self):
        if "found" in self.sum:
            how = self.sum["found"]["how"]
            m = re.search(r"trusted ([\d.]+) s after the first game scan", how)
            if m:
                return float(m.group(1))
            if "gvcache" in how:
                return 0.0
        t0 = self.t_first_walk if self.t_first_walk is not None else self.t_first_try
        if self.t_trusted is not None and t0 is not None:
            return max(0.0, self.t_trusted - t0)
        return None


def parse_gvw(path, sessions):
    cur = None
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        m = RX["session"].match(line)
        if m:
            cur = Session(m["cusa"], m["ver"], path.name)
            sessions[m["cusa"]].append(cur)
            continue
        if cur is None:
            mt = re.search(r"gvw-(CUSA\d{5})", path.name)
            cur = Session(mt.group(1) if mt else "?", "?", path.name)
            sessions[cur.cusa].append(cur)
        for key, rx in RX.items():
            if key == "session":
                continue
            m = rx.match(line)
            if not m:
                continue
            t = float(m["t"])
            if key == "walk":
                cur.walks += 1
                cur.walk_us += int(m["us"])
                if cur.t_first_walk is None:
                    cur.t_first_walk = t
            elif key == "try":
                c = cur.cand(m["a"])
                c.update(num=m["num"], wh=m["wh"], score=m["score"], writer=m["wr"])
                c["tried"].append(m["dec"])
                cur.cur_dec[m["a"]] = m["dec"]
                if cur.t_first_try is None:
                    cur.t_first_try = t
            elif key == "fail":
                cur.cand(m["a"])["failed"].append(m["dec"])
            elif key == "done":
                cur.cand(m["a"])["done"] = True
            elif key == "trusted":
                cur.trusted, cur.t_trusted = m["a"], t
                cur.dec = cur.cur_dec.get(m["a"], cur.dec)
            elif key == "confirmed":
                cur.confirmed = m["a"]
                cur.dec = m["dec"] or cur.dec or cur.cur_dec.get(m["a"])
            elif key == "giveup":
                cur.giveup = m["rest"].strip()
            elif key == "window":
                w = cur.windows[f"{m['a']}'{m['dec']}"]
                for i, k in enumerate(("sh", "g", "none", "bad")):
                    w[i] += int(m[k])
            elif key == "sum_found":
                cur.sum["found"] = m.groupdict()
                cur.dec = m["dec"]
                cur.confirmed = cur.confirmed or m["a"]
            elif key == "sum_none":
                cur.sum["none"] = m["why"]
            elif key == "sum_cost":
                cur.sum["cost"] = m.groupdict()
            elif key == "sum_cand":   # one entry per address (a later SUMMARY block of the session replaces it)
                d = m.groupdict()
                cur.sum_cands = [c for c in cur.sum_cands if c["a"] != d["a"]] + [d]
            elif key == "status":
                cur.sum["status"] = m["search"]
            break


def parse_gvcache(path):
    d = {}
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if line.startswith("mv "):
            d["mv"] = line.split()[1]
            m = re.search(r" dn (\S+)", line)
            d["dec"] = m.group(1) if m else "px (standard)"
        elif line.startswith("z "):
            d["z"] = line.split()[1]
        elif line.startswith("fails "):
            d["fails"] = line.split()[1]
        elif line.startswith("vfails "):
            d["vfails"] = line.split()[1]
        elif line.startswith("ver "):
            d["ver"] = line.split()[1]
    return d


def parse_trace(path, info):
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        for key, rx in TRACE.items():
            m = rx.search(line)
            if not m:
                continue
            if key == "over":
                info["over"] = m["why"]
            elif key == "depth":
                info["depth"] = m["a"]
            elif key == "canvas_vec":
                info["used"] = m["a"]
            else:
                info[key] = info.get(key, 0) + 1


def fail_text(s):
    if s.sum_cands:
        parts = []
        for c in s.sum_cands:
            r = [f"{n} {c[k]}" for n, k in (("checks", "c"), ("moving", "m"), ("zero", "z"), ("other", "o")) if c[k] != "0"]
            parts.append(f"{c['a']} {c['num']} {c['wh']} {c['tried']}/{c['nh']} dec, fail {c['f']}"
                         + (f" ({', '.join(r)})" if r else ""))
        return "; ".join(parts)
    parts = []
    for a, c in s.cands.items():
        why = []
        for key, w in s.windows.items():
            if key.startswith(a) and w[0]:
                why.append(f"{key.split(chr(39))[1]}: good {w[1]}/none {w[2]}/bad {w[3]}")
        parts.append(f"{a} {c['num']} {c['wh']} tried {','.join(c['tried'])} failed {len(c['failed'])}"
                     + (" DONE" if c["done"] else "") + (f" [{'; '.join(why[:3])}]" if why else ""))
    return "; ".join(parts)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder")
    ap.add_argument("-v", action="store_true", help="one line per session")
    ap.add_argument("--csv", help="also write the table as CSV")
    a = ap.parse_args()
    root = pathlib.Path(a.folder)
    if not root.is_dir():
        sys.exit(f"not a folder: {root}")
    sessions = defaultdict(list)
    caches, traces = {}, defaultdict(dict)
    for p in sorted(root.rglob("gvw-CUSA*.txt"), key=lambda q: (".old." not in q.name, str(q))):   # .old first
        parse_gvw(p, sessions)
    for p in root.rglob("gvcache-CUSA*.txt"):
        m = re.search(r"(CUSA\d{5})", p.name)
        caches[m.group(1)] = parse_gvcache(p)
    for p in list(root.rglob("trace-CUSA*.txt")) + list(root.rglob("boot-CUSA*.txt")):
        m = re.search(r"(CUSA\d{5})", p.name)
        parse_trace(p, traces[m.group(1)])
    titles = sorted(set(sessions) | set(caches) | set(traces))
    if not titles:
        sys.exit(f"no gvw-/gvcache-/trace- files under {root}")
    rows = []
    for cusa in titles:
        ss, gc, tr = sessions.get(cusa, []), caches.get(cusa, {}), traces.get(cusa, {})
        found = [s for s in ss if s.found]
        last = ss[-1] if ss else None
        fc = [s for s in found if s.cands or s.sum_cands]
        best = fc[-1] if fc else found[-1] if found else last
        if gc.get("mv"):
            res = "FOUND"
        elif found:
            res = "FOUND (no gvcache)"
        elif last:
            res = last.result
        elif tr.get("classic"):
            res = "classic (no canvas)"
        else:
            res = ("searched, no journal" if (tr.get("scan_armed") or tr.get("default")) else
                   "armed, no search" if tr.get("armed") else "not armed")
        target = (gc.get("mv") or (best.confirmed or best.trusted if best else None) or "-")
        dec = gc.get("dec") or (best.dec if best else None) or "-"
        ttt = [s.time_to_trusted() for s in found if s.time_to_trusted() is not None and "gvcache" not in
               s.sum.get("found", {}).get("how", "")]
        tt = f"{min(ttt):.1f}" if ttt else ("cache" if found else "-")
        ncand = len({c for s in ss for c in s.cands} | {c["a"] for s in ss for c in s.sum_cands})
        ndec = sum(len(c["tried"]) for s in ss for c in s.cands.values())
        why = "-"
        if last and "none" in last.sum:
            why = last.sum["none"]
        elif last and last.giveup:
            why = "GIVE UP " + last.giveup
        elif tr.get("over"):
            why = tr["over"]
        if gc.get("vfails"):
            why += f" (gvcache vfails {gc['vfails']})"
        cpu = sum(s.walk_us for s in ss) / 1e6
        cost = last.sum.get("cost") if last else None
        if cost:
            cpu_txt = f"{cost['cpu']} s (scans {cost['scans']}, game {cost['game']}, depth {cost['depth']})"
        else:
            cpu_txt = f"{cpu:.2f} s (walk lines)" if ss else "-"
        fails = fail_text(best) if best else "-"
        rows.append({"cusa": cusa, "sessions": len(ss), "result": res, "target": target, "decode": dec,
                     "t_trusted_s": tt, "candidates": ncand, "decodes_tried": ndec, "failures": fails or "-",
                     "gave_up": why, "walk_cpu": cpu_txt, "depth": gc.get("z") or tr.get("depth") or "-",
                     "gated": tr.get("gated", 0)})
    cols = [("cusa", 9), ("sessions", 4), ("result", 20), ("target", 10), ("decode", 7), ("t_trusted_s", 7),
            ("candidates", 5), ("decodes_tried", 5)]
    print("  ".join(f"{c[:w]:<{w}}" for c, w in cols) + "  failures / why")
    for r in rows:
        print("  ".join(f"{str(r[c])[:w]:<{w}}" for c, w in cols) + f"  {r['failures']}")
        if r["gave_up"] != "-" or r["walk_cpu"] != "-":
            print(" " * 11 + f"gave up: {r['gave_up']} | walk CPU {r['walk_cpu']} | depth {r['depth']}"
                  + (f" | gated {r['gated']}x" if r["gated"] else ""))
        if a.v:
            for s in sessions.get(r["cusa"], []):
                print(" " * 11 + f"session ver {s.ver} [{s.src}]: {s.result}, walks {s.walks}, candidates "
                      f"{len(s.cands) or len(s.sum_cands)}, trusted {s.trusted or '-'} after "
                      f"{'%.1f' % s.time_to_trusted() if s.time_to_trusted() is not None else '-'} s, dec {s.dec or '-'}"
                      + (f", NONE: {s.sum['none']}" if "none" in s.sum else "")
                      + (f", GIVE UP {s.giveup}" if s.giveup else ""))
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


if __name__ == "__main__":
    main()
