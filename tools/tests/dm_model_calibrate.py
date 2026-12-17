#!/usr/bin/env python3
"""L1: calibrate dm_model.py against the field traces (real_traces.json + real_traces_open_bugs.json).

Each trace's game allocations are replayed through the model and compared with what the console did:
  result   success / ENOMEM of every alloc, free run (the model keeps its own layout);
  address  the physical address of every successful alloc, one-step prediction (after each step the model is put
           back on the field layout, so one early shift does not count against every later block);
  boot     the address match of the boot-phase allocs (flips == 0) in the free run: the layout-shift check.
Must-succeed allocs of the open-bug traces are not calibration data (the field ENOMEM is the bug); they are listed
as open bugs.

Every mismatch carries a reason. The accepted ones are in dm_model_known_mismatches.json. The test fails on a
result mismatch that is not listed there, or when a trace has more address mismatches than listed; fewer is
reported as IMPROVED. `--update` rewrites the file from the current model (review the diff before keeping it).
"""
from __future__ import annotations

import collections
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dm_model as m  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
KNOWN = HERE / "dm_model_known_mismatches.json"
TRACE_FILES = ("real_traces.json", "real_traces_open_bugs.json")


def collect() -> dict:
    res_n = res_ok = adr_n = adr_ok = boot_n = boot_ok = 0
    result: dict[str, str] = {}
    address: dict[str, dict] = {}
    reasons: collections.Counter = collections.Counter()
    open_bugs: list[str] = []
    tails: list[str] = []
    for fname in TRACE_FILES:
        for tr in json.loads((HERE / fname).read_text(encoding="utf-8")):
            key = tr["trace_key"]
            free = m.replay(tr)
            for a in free.allocs:
                if a.must_succeed:
                    open_bugs.append(f"{key}#{a.step} len=0x{a.len:x}: field ENOMEM, model "
                                     + ("ok" if a.model_ok else "ENOMEM"))
                    continue
                res_n += 1
                if a.model_ok == a.field_ok:
                    res_ok += 1
                else:
                    result[f"{key}#{a.step}"] = a.reason
                if a.flips == 0 and a.field_phys is not None:
                    boot_n += 1
                    boot_ok += a.match
            for p, real, orig in free.plugin.shaves:
                if real:
                    near = [(s, n) for s, n in free.plugin.pool.small_free_blocks(m.MB2)
                            if s + n == p or s == p + real]
                    for s, n in near:
                        tails.append(f"{key}: shave 0x{orig:x} -> 0x{real:x} at 0x{p:x} leaves 0x{n:x} free at 0x{s:x}")
            sync = m.replay(tr, sync=True)
            bad = collections.Counter()
            for a in sync.allocs:
                if a.must_succeed or not a.field_ok or a.field_phys is None:
                    continue
                adr_n += 1
                if a.model_phys == a.field_phys:
                    adr_ok += 1
                else:
                    bad[a.reason] += 1
                    reasons[a.reason] += 1
            if bad:
                address[key] = {"count": sum(bad.values()), "reasons": dict(bad.most_common())}
    return dict(res=(res_ok, res_n), adr=(adr_ok, adr_n), boot=(boot_ok, boot_n), result=result,
                address=address, reasons=reasons, open_bugs=open_bugs, tails=tails)


def pct(ok_n: tuple[int, int]) -> str:
    ok, n = ok_n
    return f"{ok}/{n} ({100.0 * ok / max(n, 1):.1f}%)"


def main() -> int:
    c = collect()
    print(f"match rate: result {pct(c['res'])}, address (one-step) {pct(c['adr'])}, boot layout (free run) {pct(c['boot'])}")
    if "--update" in sys.argv:
        KNOWN.write_text(json.dumps({"result": c["result"],
                                     "address": {k: v["count"] for k, v in sorted(c["address"].items())}},
                                    indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {KNOWN.name}")
        return 0
    known = json.loads(KNOWN.read_text(encoding="utf-8"))
    print(f"\nresult mismatches ({len(c['result'])}):")
    for k, why in sorted(c["result"].items()):
        print(f"  {k}: {why}")
    print("\naddress mismatches by reason (one-step):")
    for why, n in c["reasons"].most_common():
        print(f"  {n:4d}  {why}")
    print(f"\naddress mismatches by trace ({len(c['address'])} traces):")
    for k, v in sorted(c["address"].items(), key=lambda kv: -kv[1]["count"]):
        top = ", ".join(f"{n} {why}" for why, n in v["reasons"].items())
        print(f"  {k}: {v['count']} ({top})")
    print(f"\nshave tails (sub-2MB free block next to a real shave, model): {len(c['tails'])}")
    for t in c["tails"]:
        print(f"  {t}")
    print(f"\nopen-bug allocs (not calibration data): {len(c['open_bugs'])}")
    for t in c["open_bugs"]:
        print(f"  {t}")

    fails, better = [], []
    for k, why in c["result"].items():
        if k not in known["result"]:
            fails.append(f"new result mismatch {k}: {why}")
    for k in known["result"]:
        if k not in c["result"]:
            better.append(f"result mismatch gone: {k}")
    for k, v in c["address"].items():
        was = known["address"].get(k, 0)
        if v["count"] > was:
            fails.append(f"{k}: {v['count']} address mismatches, known {was}")
        elif v["count"] < was:
            better.append(f"{k}: {v['count']} address mismatches, known {was}")
    for k, was in known["address"].items():
        if k not in c["address"]:
            better.append(f"{k}: 0 address mismatches, known {was}")
    print()
    for b in better:
        print(f"IMPROVED {b} (run --update)")
    for f in fails:
        print(f"MISMATCH {f}")
    print("dm_model calibration: " + ("FAIL" if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
