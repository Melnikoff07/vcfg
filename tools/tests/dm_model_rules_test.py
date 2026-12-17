#!/usr/bin/env python3
"""L1: DM layout rules checked on the Python pool model (dm_model.py).

Gating rules fail the test. Open rules (known bugs the model or the plugin does not handle yet) print XFAIL while
they still fail and XPASS once they hold; neither changes the exit code. run.sh L1 reports an XPASS as FIXED.
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dm_model as m  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
TRACES = {t["trace_key"]: t for f in ("real_traces.json", "real_traces_open_bugs.json")
          for t in json.loads((HERE / f).read_text(encoding="utf-8"))}
OPEN_BUG_KEYS = [t["trace_key"] for t in json.loads((HERE / "real_traces_open_bugs.json").read_text(encoding="utf-8"))]
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    if not ok:
        FAILS.append(name)


def open_rule(name: str, holds: bool, detail: str) -> None:
    print(f"{'XPASS' if holds else 'XFAIL'} {name}: {detail}")


def alloc_at(rep: m.Replay, step: int) -> m.AllocResult:
    return next(a for a in rep.allocs if a.step == step)


def rule_cusa13323_layout_shift() -> None:
    """Field s1/r1 crash: the RegisterBuffers display buffers shift the game layout so the 64 MB alloc at step 17
    gets ENOMEM. The early-reg deferral (CUSA11456 family) must avoid it; without the deferral the model must
    reproduce the crash, or the rule proves nothing."""
    tr = TRACES["CUSA13323_0x13ca00000_cfg_s1_r1"]
    off = m.replay(tr, defer=False)
    on = m.replay(tr, defer=True)
    a_off, a_on = alloc_at(off, 17), alloc_at(on, 17)
    check("CUSA13323 s1r1 crash reproduces without the deferral", not a_off.model_ok and not off.plugin.deferred,
          f"step 17 len=0x{a_off.len:x} model {'ok' if a_off.model_ok else 'ENOMEM'}")
    p = on.plugin
    check("CUSA13323 s1r1 deferral avoids the crash",
          a_on.model_ok and p.deferred and (p.reg_mode, p.shave_mode, p.mbuf_state) == (2, 2, 0),
          f"step 17 {'ok' if a_on.model_ok else 'ENOMEM'} at 0x{a_on.model_phys or 0:x}, deferred={p.deferred} "
          f"reg_mode={p.reg_mode} shave_mode={p.shave_mode} mbuf_state={p.mbuf_state}")


def rule_pro_synth_no_defer() -> None:
    """Pro-sized pool (synthetic trace): enough DM after the display buffers, so no deferral."""
    rep = m.replay(TRACES["CUSA13323_0x164a00000_cfg_s1_r1_synth"], defer=True)
    p = rep.plugin
    check("Pro synth trace does not defer",
          not p.deferred and (p.reg_mode, p.shave_mode, p.mbuf_state) == (1, 1, 1) and p.pre_mem is not None,
          f"deferred={p.deferred} reg_mode={p.reg_mode} shave_mode={p.shave_mode} mbuf_state={p.mbuf_state} "
          f"pre_mem={'held' if p.pre_mem is not None else 'none'}")


def rule_bug4b_cusa10237_small_runtime() -> None:
    """Bug 4b: CUSA10237 runtime 0x80000 (align 0x4000) allocs get ENOMEM in the field at flips 217-218 while
    0x40000 ones still succeed, so the field pool is fragmented into holes under 512 KB. The model has one large free
    block there, i.e. it lacks the occupants that fragment the pool. Open until the model reproduces the field
    ENOMEM; after that the plugin fix can be checked against it."""
    tr = TRACES["CUSA10237_0x12aa00000"]
    rep = m.replay(tr)
    failed = [a for a in rep.allocs if not a.field_ok and a.flips > 0 and a.len == 0x80000]
    hit = [a for a in failed if not a.model_ok]
    big = max((e - s for s, e in rep.plugin.pool.gaps()), default=0)
    open_rule("bug4b CUSA10237 small runtime ENOMEM reproduced by the model", bool(failed) and len(hit) == len(failed),
              f"{len(hit)}/{len(failed)} field ENOMEMs reproduced; largest model free block 0x{big:x}. "
              "Data needed: the DM free-block map (or every untraced plugin/system DM alloc) at flips ~217")


def rule_open_bug_traces() -> None:
    """Open-bug field traces: the must-succeed alloc should succeed with the current plugin logic. Info only: the
    C sim run (test_real_traces.py --open-bugs) owns the XFAIL/XPASS for these traces."""
    for key in OPEN_BUG_KEYS:
        rep = m.replay(TRACES[key])
        must = [a for a in rep.allocs if a.must_succeed] or [rep.allocs[-1]]
        ok = all(a.model_ok for a in must)
        print(f"INFO  open-bug trace {key}: model {'succeeds (bug not reproduced)' if ok else 'ENOMEM (bug reproduced)'}"
              f" at step {','.join(str(a.step) for a in must)}")


PLUGIN_OWNERS = ("pre_mem", "pre_gpu", "pre_work")


def plugin_dm(pl: m.Plugin) -> int:
    return sum(b.len for b in pl.pool.blocks if b.owner in PLUGIN_OWNERS)


def rule_full_pool_at_plugin_load() -> None:
    """NO MBUF (#40 CUSA20133, #9 CUSA15090): the game holds (nearly) the whole pool before plugin_load.
    Full pool: the plugin must hold 0 bytes of DM (gpu/work go to FlexibleMemory on the console) and no display
    buffers. Near-full (6 MB free, #9 field log): one 1080p buffer is 8 MB, so even with the plugin's gpu/work
    blocks returned it cannot fit; a smaller-mbuf or late_dm fallback has nothing to work with."""
    base = 0x128000000
    pl = m.Plugin(pool=m.Pool(base), tid="CUSA20133")
    pl.boot(base)
    pl.register_buffers(0, 3, 1920, 1080, 1920, 10)
    check("full pool at plugin_load: plugin holds 0 DM and no mbufs", plugin_dm(pl) == 0 and pl.mbuf_state == 0,
          f"plugin DM 0x{plugin_dm(pl):x}, mbuf_state={pl.mbuf_state}, largest free 0x{pl.pool.avail()[1]:x}")
    pl = m.Plugin(pool=m.Pool(base), tid="CUSA15090")
    pl.boot(base - 0x600000)
    held = plugin_dm(pl)
    pl.register_buffers(0, 3, 1920, 1080, 1920, 10)
    one = m._au(1920 * m._au(1080, 64) * 4, 0x80000)
    largest_if_released = 0x600000
    check("near-full pool (6 MB free): no mbufs; 1 buffer does not fit even without the plugin's own blocks",
          pl.mbuf_state == 0 and m._au(one, m.MB2) > largest_if_released,
          f"plugin DM 0x{held:x} (field #9: gpu+work 0x1b0000, released at refusal), one buffer "
          f"0x{m._au(one, m.MB2):x} > free 0x{largest_if_released:x}")


TODO = [
    "bug5 shave tails: the traces hold no field free-block map after an arena shave, so a tail left by a shave "
    "cannot be checked against the field. The model check (sub-2MB free block next to a real shave) runs in "
    "dm_model_calibrate.py and finds none. Data needed: the 'arena shave #N ... OK' STAGE lines with phys/len and "
    "the free-block list (sceKernelAvailableDirectMemorySize per range) right after the shave, from a field log "
    "where the game later fails a small alloc.",
]


def main() -> int:
    rule_cusa13323_layout_shift()
    rule_pro_synth_no_defer()
    rule_bug4b_cusa10237_small_runtime()
    rule_open_bug_traces()
    rule_full_pool_at_plugin_load()
    for t in TODO:
        print(f"TODO  {t}")
    print("dm_model rules: " + (f"FAIL ({', '.join(FAILS)})" if FAILS else "PASS"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
