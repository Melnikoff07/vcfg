#!/usr/bin/env python3
"""Small Python model of the PS4 DirectMemory pool and of the plugin's DM decisions (pipeline level L1).

Not a test by itself (run.sh L1 runs tools/tests/dm_model_*.py). Used by dm_model_calibrate.py (replays every field
trace and compares with what the console did) and dm_model_rules_test.py (layout rules as tests).

Model, as the C trace sim in test_real_traces.py has it:
  * kernel: first fit, the lowest aligned address in [s, e) (raw_sceKernelAllocateDirectMemory);
  * plugin_load: pre-occupied low block, 32 MB display reserve at the top of the pool (8 MB for the CUSA10249 audio
    fix, none with shave_mode 2), a 128 KB GPU block and the 1.6 MB work block next to it (setup_plugin_load_early);
  * game allocation: kernel, then the valve steps of sceKernelAllocateDirectMemory_hook (yield GPU/work, relocate,
    shrink 32 -> 8 MB, arena shave, release the display reserve) and the shave_mode 2 late 8 MB claim;
  * RegisterBuffers: display buffers top first (alloc_mbufs) or the reserve trimmed to them, and the CUSA11456
    family deferral (reg_early_must_defer, FAMILY_POST_REG_DM).
Simplified: FlexibleMemory is unlimited, no pcopy second buffer, no audio_fix pre-shave, no late (frame 120) path.
"""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field

ENOMEM = 0x80020023
MB2 = 0x200000
ROOT = pathlib.Path(__file__).resolve().parents[2]
FAMILY_POST_REG_DM = 0x54000000
GPU_SZ = 0x20000
WORK_SZ = 0x190000


def _au(x: int, a: int) -> int:
    return (x + a - 1) & ~(a - 1)


def _load_families() -> tuple[dict[str, str], set[str]]:
    p = ROOT / "overlay" / "title_families.h"
    try:
        src = p.read_text(encoding="utf-8")
    except OSError:
        return {}, set()
    alias = dict(re.findall(r'\{\s*"(CUSA\d{5})"\s*,\s*"(CUSA\d{5})"\s*\}', src))
    m = re.search(r"vcfg_is_verified_family.*?k_ver\[\]\s*=\s*\{(.*?)\};", src, re.S)
    ver = set(re.findall(r'"(CUSA\d{5})"', m.group(1))) if m else set()
    return alias, ver


FAMILY, VERIFIED = _load_families()


def family(tid: str) -> str:
    return FAMILY.get(tid, tid)


# ---------------------------------------------------------------- pool
@dataclass
class Block:
    start: int
    len: int
    owner: str   # "game:<id>", "pre_occ", "pre_mem", "pre_gpu", "pre_work"

    @property
    def end(self) -> int:
        return self.start + self.len


class Pool:
    """DirectMemory pool of `size` bytes. Blocks are kept sorted by start."""

    def __init__(self, size: int):
        self.size = size
        self.blocks: list[Block] = []

    def gaps(self, s: int = 0, e: int | None = None):
        e = self.size if e is None else min(e, self.size)
        cur = max(s, 0)
        for b in self.blocks:
            if b.end <= cur:
                continue
            if b.start >= e:
                break
            if b.start > cur:
                yield cur, b.start
            cur = max(cur, b.end)
        if cur < e:
            yield cur, e

    def alloc(self, s: int, e: int, length: int, align: int, owner: str) -> int | None:
        """Kernel first fit: the lowest `align`-aligned address in [s, e). None = ENOMEM."""
        align = align or 0x4000
        e = min(e, self.size)
        if length <= 0 or e <= s or e - s < length:
            return None
        for gs, ge in self.gaps(s, e):
            cand = _au(gs, align)
            if cand + length <= ge:
                self._insert(Block(cand, length, owner))
                return cand
        return None

    def alloc_top(self, length: int, align: int, owner: str) -> int | None:
        """alloc_mbufs: the top `length` bytes of the pool first, else first fit anywhere."""
        top_e = self.size & ~(MB2 - 1)
        top_s = top_e - length
        p = self.alloc(top_s, top_e, length, align, owner) if top_s > 0 else None
        return p if p is not None else self.alloc(0, self.size, length, align, owner)

    def _insert(self, b: Block) -> None:
        self.blocks.append(b)
        self.blocks.sort(key=lambda x: x.start)

    def release(self, phys: int, length: int) -> None:
        """Release [phys, phys + length): whole blocks, or a prefix / suffix / middle of one."""
        end = phys + length
        out = []
        for b in self.blocks:
            if b.end <= phys or b.start >= end:
                out.append(b)
                continue
            if b.start < phys:
                out.append(Block(b.start, phys - b.start, b.owner))
            if b.end > end:
                out.append(Block(end, b.end - end, b.owner))
        self.blocks = sorted(out, key=lambda x: x.start)

    def avail(self, s: int = 0, e: int | None = None, align: int = MB2) -> tuple[int, int]:
        """Largest free aligned span in [s, e) as (start, size), like dm_avail_range."""
        align = align or 0x4000
        best = (0, 0)
        for gs, ge in self.gaps(s, e):
            st = _au(gs, align)
            span = (ge - st) & ~(align - 1) if ge > st else 0
            if span > best[1]:
                best = (st, span)
        return best

    def owners_in(self, s: int, e: int) -> list[str]:
        return sorted({b.owner for b in self.blocks if b.start < e and b.end > s})

    def place(self, phys: int, length: int, owner: str) -> None:
        """Calibration re-sync: put a block exactly where the field had it, trimming whatever the model held there."""
        self.release(phys, length)
        self._insert(Block(phys, length, owner))

    def small_free_blocks(self, below: int = 0x400000) -> list[tuple[int, int]]:
        """Free holes smaller than `below` bytes (the leftovers a shave or a trim leaves behind)."""
        return [(gs, ge - gs) for gs, ge in self.gaps() if ge - gs < below]


# ---------------------------------------------------------------- plugin
@dataclass
class Plugin:
    pool: Pool
    tid: str
    shave_mode: int = 0
    reg_mode: int = 0
    defer_enabled: bool = True   # reg_early_must_defer present (the CUSA11456 family fix)
    flips: int = 0
    pre_mem: int | None = None
    pre_size: int = 0
    pre_gpu: int | None = None
    pre_work: int | None = None
    low_sub2mb_end: int = 0
    mbuf_state: int = 0
    mem_tight: bool = False
    shaves: list[tuple[int, int, int]] = field(default_factory=list)   # (phys, real_len, orig_len)
    syn_cursor: int = 0
    deferred: bool = False
    log: list[str] = field(default_factory=list)

    # -- helpers
    def _rel_owner(self, owner: str) -> None:
        for b in [b for b in self.pool.blocks if b.owner == owner]:
            self.pool.release(b.start, b.len)

    def shaved_total(self) -> int:
        return sum(o - r for _, r, o in self.shaves)

    def release_pre_mem(self) -> None:
        if self.pre_mem is not None:
            self.pool.release(self.pre_mem, self.pre_size)
            self.log.append(f"release display 0x{self.pre_size:x} at 0x{self.pre_mem:x}")
        self.pre_mem, self.pre_size = None, 0

    def shrink_pre_mem(self, keep: int, tight: bool = True) -> None:
        """shrink_early_mem_to_ex: the low part is released, the top `keep` bytes stay."""
        if self.pre_mem is None or self.pre_size <= keep:
            return
        drop = self.pre_size - keep
        self.pool.release(self.pre_mem, drop)
        self.log.append(f"shrink display 0x{self.pre_size:x} -> 0x{keep:x}")
        self.pre_mem += drop
        self.pre_size = keep
        if tight:
            self.mem_tight = True

    # -- plugin_load
    def boot(self, pre_occ: int) -> None:
        if pre_occ > 0:
            self.pool.alloc(0, pre_occ, pre_occ, 0x4000, "pre_occ")
            if pre_occ & (MB2 - 1):
                self.low_sub2mb_end = _au(pre_occ, MB2)
        if self.shave_mode == 2:
            return
        want = 0x2000000
        top_e = self.pool.size & ~(MB2 - 1)
        p = self.pool.alloc(top_e - want, top_e, want, MB2, "pre_mem")
        if p is not None:
            self.pre_mem, self.pre_size = p, want
        if self.low_sub2mb_end:
            self.pre_gpu = self.pool.alloc(0, self.low_sub2mb_end, GPU_SZ, GPU_SZ, "pre_gpu")
        if self.pre_gpu is None and self.pre_mem is not None:
            self.pre_gpu = self.pool.alloc(self.pre_mem - MB2, self.pre_mem, GPU_SZ, GPU_SZ, "pre_gpu")
        if self.pre_gpu is not None:
            page = self.pre_gpu & ~(MB2 - 1)
            if self.pre_gpu - page >= WORK_SZ:
                self.pre_work = self.pool.alloc(page, self.pre_gpu, WORK_SZ, 0x10000, "pre_work")
            if self.pre_work is None:
                end_gpu = self.pre_gpu + GPU_SZ
                if _au(end_gpu, MB2) - end_gpu >= WORK_SZ:
                    self.pre_work = self.pool.alloc(end_gpu, _au(end_gpu, MB2), WORK_SZ, 0x10000, "pre_work")
        if self.pre_work is None and self.pre_mem is not None:
            self.pre_work = self.pool.alloc(self.pre_mem - MB2, self.pre_mem, WORK_SZ, 0x10000, "pre_work")
        if self.pre_work is None:
            self.pre_work = self.pool.alloc(0, self.pool.size, WORK_SZ, 0x10000, "pre_work")

    # -- game allocation (sceKernelAllocateDirectMemory_hook)
    def _k(self, s, e, ln, al, owner):
        return self.pool.alloc(s, e, ln, al, owner)

    def game_alloc(self, s: int, e: int, ln: int, al: int, gid: int) -> tuple[int | None, int]:
        """Returns (phys or None, real length held in DM)."""
        owner = f"game:{gid}"
        al = al or 0x4000
        boot = self.flips == 0
        if (self.pre_mem is None and self.shave_mode == 2 and self.mbuf_state <= 0 and boot and ln >= 0x400000
                and self.shaved_total() < 0x800000):
            pool_av = self.pool.avail(0, self.pool.size, MB2)[1]
            rng_av = self.pool.avail(s, e, al)[1]
            if rng_av >= ln and 0x800000 <= pool_av < ln + 0x800000:
                if (s > 0 or e < self.pool.size) and rng_av < ln + 0x800000:
                    if e < self.pool.size:
                        self._claim_late(e, self.pool.size)
                    if self.pre_mem is None and s > 0:
                        self._claim_late(0, s)
                else:
                    self._claim_late(s, e)
        p = self._k(s, e, ln, al, owner)
        if p is not None or e <= s or e - s < ln:
            return p, (ln if p is not None else 0)
        # step 1: yield GPU / work blocks in the range
        if boot and self._yield(s, e, al):
            p = self._k(s, e, ln, al, owner)
        # step 2: relocate the reserve out of a fixed range
        if p is None and self.mbuf_state <= 0 and self.pre_mem is not None and self._relocate(s, e):
            p = self._k(s, e, ln, al, owner)
        # step 3: shrink 32 -> 8 MB
        if (p is None and self.mbuf_state <= 0 and self.pre_mem is not None and self.pre_size > 0x800000 and
                (ln < 0x40000000 or self.pool.avail(s, e, al)[1] + self.pre_size - 0x800000 >= ln)):
            self.shrink_pre_mem(0x800000)
            p = self._k(s, e, ln, al, owner)
        if p is not None:
            return p, ln
        # step 4: arena shave
        r = self._shave(s, e, ln, al, gid, boot)
        if r[0] is not None:
            return r
        # step 5: valve fallback
        if boot and self.mbuf_state <= 0 and self.pre_mem is not None and self.pre_size > 0x800000:
            self.shrink_pre_mem(0x800000)
            p = self._k(s, e, ln, al, owner)
            if p is not None:
                return p, ln
            r = self._shave(s, e, ln, al, gid, boot)
            if r[0] is not None:
                return r
        # release the display reserve
        fam_big = boot and self.tid in ("CUSA11456", "CUSA13323") and ln >= 0x4000000
        if (self.pre_mem is not None and
                (self.mbuf_state <= 0 or fam_big or (not boot and self.shave_mode in (1, 3))) and
                self.shaved_total() < self.pre_size):
            cur = self.pool.avail(s, e, al)[1]
            if cur + self.pre_size >= ln or (boot and ln >= 0x4000000):
                self.release_pre_mem()
                p = self._k(s, e, ln, al, owner)
                if p is not None:
                    return p, ln
                if boot:
                    return self._shave(s, e, ln, al, gid, boot)
        return None, 0

    def _claim_late(self, s: int, e: int) -> None:
        st, sz = self.pool.avail(s, e, MB2)
        if sz < 0x800000:
            return
        top_e = (st + sz) & ~(MB2 - 1)
        p = self.pool.alloc(top_e - 0x800000, top_e, 0x800000, MB2, "pre_mem")
        if p is not None:
            self.pre_mem, self.pre_size, self.mem_tight = p, 0x800000, True
            self.log.append(f"late 8 MB claim at 0x{p:x}")

    def _yield(self, s: int, e: int, al: int) -> bool:
        any_rel = False
        for name, sz in (("pre_work", WORK_SZ), ("pre_gpu", GPU_SZ)):
            p = getattr(self, name)
            if p is not None and p > 0 and p < e and p + sz > s and not (al >= MB2 and p + sz <= self.low_sub2mb_end):
                self.pool.release(p, sz)
                setattr(self, name, None)
                any_rel = True
        return any_rel

    def _relocate(self, s: int, e: int) -> bool:
        assert self.pre_mem is not None
        pm_s, pm_e = self.pre_mem, self.pre_mem + self.pre_size
        if pm_e <= s or pm_s >= e:
            return False
        if pm_s < s:
            trim_end = s & ~(MB2 - 1)
            if trim_end > pm_s and trim_end - pm_s >= 0x800000:
                keep = max((trim_end - pm_s) & ~0x7FFFFF, 0x800000)
                if keep < self.pre_size:
                    self.pool.release(pm_s + keep, self.pre_size - keep)
                    self.pre_size = keep
                    return True
        dm_e = self.pool.size & ~(MB2 - 1)
        av_s = s & ~(MB2 - 1)
        keep = min(self.pre_size, 0x800000)
        for rs, re_ in ((_au(e, MB2), dm_e), (max(av_s - keep, 0), av_s), (0, av_s)):
            if re_ <= rs or re_ - rs < keep:
                continue
            p = self.pool.alloc(rs, re_, keep, MB2, "pre_mem_new")
            if p is not None:
                self.pool.release(self.pre_mem, self.pre_size)
                for b in self.pool.blocks:
                    if b.owner == "pre_mem_new":
                        b.owner = "pre_mem"
                self.pre_mem, self.pre_size, self.mem_tight = p, keep, True
                self.log.append(f"relocate display to 0x{p:x}")
                return True
        return False

    def _shave(self, s, e, ln, al, gid, boot) -> tuple[int | None, int]:
        large = bool(self.shaves) and self.shaves[0][2] >= 0x10000000 and self.shaves[0][1] > 0
        post_menu = (not boot and not self.shaves and ln >= 0x10000000)
        min_len = 0x4000 if (self.mbuf_state == 1 or not boot or large) else 0x400000
        if ((ln >= 0x20000000 and ln & 0xFFFFF) or self.shave_mode in (1, 3) or ln < min_len or
                not (self.pre_mem is not None or self.pre_work is not None or self.mbuf_state == 1 or not boot)):
            return None, 0
        st, av = self.pool.avail(s, e, al)
        already = self.shaved_total()
        max_tot = 0x2400000 if (ln >= 0x40000000 or post_menu) else (self.pre_size + 0x400000 if self.pre_size else 0x800000)
        if boot and 0x10000000 <= ln < 0x40000000 and av >= 0x1000000 and av <= ln and ln - av < 0x800000:
            reserve = 0x800000 - (ln - av)
            av -= reserve
            max_tot = max(max_tot, (ln - av) + already)
        if (self.mbuf_state == 1 or not boot or large) and max_tot < 0x2400000:
            max_tot = 0x2400000
        if av < ln and ln - av <= 0x2400000 and already + ln - av <= max_tot:
            holds = self.pre_mem is not None and self.pre_mem < e and self.pre_mem + self.pre_size > s
            if av >= 0x4000 and (ln >= 0x100000 or large) and (boot or post_menu or holds):
                p = self.pool.alloc(s, e, av, al, f"game:{gid}")
                if p is not None:
                    self.shaves.append((p, av, ln))
                    self.mem_tight = True
                    self.log.append(f"shave game:{gid} 0x{ln:x} -> real 0x{av:x} at 0x{p:x}")
                    return p, av
            elif av == 0 and (self.pre_mem is not None or self.mbuf_state == 1 or already) and (
                    (self.pre_mem is not None and ln <= self.pre_size and already + ln <= self.pre_size) or
                    ((self.mbuf_state == 1 or not boot or large) and ln <= 0x1000000 and already + ln <= max_tot)):
                top = _au(self.pool.size, MB2)
                cur = max(self.syn_cursor, already)
                sal = al if al > 0x4000 and al & (al - 1) == 0 else 0x4000
                p = _au(top + cur, sal)
                self.syn_cursor = p - top + ln
                self.shaves.append((p, 0, ln))
                self.mem_tight = True
                self.log.append(f"tail-only shave game:{gid} 0x{ln:x} at synthetic 0x{p:x}")
                return p, 0
        return None, 0

    # -- RegisterBuffers (replay_register_buffers, legacy allocator)
    def register_buffers(self, start: int, num: int, w: int, h: int, pitch: int, n_allocs: int) -> None:
        if start != 0 or num < 2 or num > 8 or self.reg_mode == 2:
            return
        one = _au(pitch * _au(h, 64) * 4, 0x80000)
        if not (0x100000 <= one <= 0x4000000 and 1280 <= w <= 3840 and 720 <= h <= 2160):
            return
        known = family(self.tid) in VERIFIED
        fam = family(self.tid)
        want_pcopy = num == 2
        hi_res = w > 1920 or h > 1080
        stream_3buf = not want_pcopy and ((not known and n_allocs >= 32) or fam in ("CUSA09311", "CUSA18534", "CUSA10123"))
        if want_pcopy:
            cap = 1 if fam == "CUSA11456" else (2 if (not known and n_allocs >= 32) else (4 if hi_res else 6))
        else:
            cap = 1 if stream_3buf else (2 if (hi_res or not known) else 3)
        max_extra = min(16 - num, cap)
        tight = self.shaved_total() > 0 or self.mem_tight or (self.pre_mem is not None and self.pre_size < 0x2000000)
        total = _au(one * (1 if tight else max_extra), MB2)
        if self.defer_enabled and fam == "CUSA11456":
            free = self.pool.avail(0, self.pool.size, MB2)[1]
            if free < total + FAMILY_POST_REG_DM:
                self.log.append(f"reg early defer: free 0x{free:x} < need 0x{total + FAMILY_POST_REG_DM:x}")
                self.deferred = True
                self.reg_mode, self.shave_mode = 2, 2
                self.release_pre_mem()
                for name, sz in (("pre_work", WORK_SZ), ("pre_gpu", GPU_SZ)):
                    p = getattr(self, name)
                    if p is not None:
                        self.pool.release(p, sz)
                        setattr(self, name, None)
                self.mbuf_state = 0
                return
        want = 1 if tight else max_extra
        while self.pre_mem is None and want >= 1:
            ln = _au(one * want, MB2)
            p = self.pool.alloc_top(ln, MB2, "pre_mem")
            if p is not None:
                self.pre_mem, self.pre_size = p, ln
                self.log.append(f"mbufs 0x{ln:x} at 0x{p:x}")
            want -= 1
        if self.pre_mem is None:
            self.mbuf_state = 0
            return
        nm = min(self.pre_size // one, max_extra)
        if nm >= 1:
            used = max(_au(one * nm, MB2), 0x800000)
            if used < self.pre_size:
                self.shrink_pre_mem(used, tight=False)
            self.mbuf_state = 1


# ---------------------------------------------------------------- trace replay
TITLE_DEFAULTS = {   # apply_title_defaults_sim: family -> (shave_mode, reg_mode)
    "CUSA11456": (2, 2), "CUSA08519": (1, 0), "CUSA16734": (0, 1), "CUSA09311": (0, 1), "CUSA18534": (0, 1),
    "CUSA10123": (0, 1), "CUSA28561": (2, 0), "CUSA17722": (0, 2),
}


@dataclass
class AllocResult:
    step: int
    len: int
    flips: int
    field_ok: bool        # what the console did (open-bug traces: the field ENOMEM)
    field_phys: int | None
    model_ok: bool
    model_phys: int | None
    must_succeed: bool    # open-bug traces: the field ENOMEM is the bug, the alloc must succeed
    reason: str = ""      # why the model differs from the field ("" = match)

    @property
    def match(self) -> bool:
        return not self.reason


@dataclass
class Replay:
    trace_key: str
    plugin: Plugin
    allocs: list[AllocResult]


def int0(v) -> int:
    return int(v, 16) if isinstance(v, str) else int(v)


def _reason(pl: Plugin, a: AllocResult, real: int) -> str:
    if a.model_ok != a.field_ok:
        if a.field_ok:
            return "model ENOMEM, field ok"
        if a.must_succeed:
            return "open bug: field ENOMEM, the alloc must succeed (model ok)"
        if any(sh[0] == a.model_phys for sh in pl.shaves):
            return "model valve shaves, field ENOMEM (field plugin did not shave)"
        return "model ok, field ENOMEM (field pool had untraced occupants)"
    if not a.field_ok or a.field_phys is None or a.model_phys == a.field_phys:
        return ""
    if a.model_phys is not None and a.model_phys > pl.pool.size:
        return "model tail-only shave, field real DM"
    if a.model_phys is not None and a.field_phys > a.model_phys:
        return "field skipped a hole free in the model (untraced occupant)"
    held = [o for o in pl.pool.owners_in(a.field_phys, a.field_phys + max(real, 1)) if not o.startswith("game:")]
    if held:
        return "model holds " + "+".join(held) + " where the field placed the game block"
    return "field below the model address (model game layout differs)"


def replay(tr: dict, defer: bool = True, sync: bool = False) -> Replay:
    """Replay a trace. sync=True: after each step the model is put back on the field layout (the game block goes
    where the field had it; a hole the field skipped is marked untraced), so each step is a one-step prediction."""
    dm = int0(tr["dm_size"])
    tid = tr["title_id"]
    sm, rm = TITLE_DEFAULTS.get(family(tid), (0, 0))
    sm, rm = int(tr.get("shave_mode", sm)), int(tr.get("reg_mode", rm))
    pl = Plugin(Pool(dm), tid, shave_mode=sm, reg_mode=rm, defer_enabled=defer)
    pl.boot(int0(tr["pre_occupied_low"]))
    held: dict[int, tuple[int, int]] = {}
    out: list[AllocResult] = []
    n_allocs = 0
    for i, ev in enumerate(tr["events"]):
        pl.flips = int(ev.get("flips", 0))
        op = ev["op"]
        if op == "release_id":
            rid = int(ev["id"])
            if rid in held:
                p, real = held.pop(rid)
                if real:
                    pl.pool.release(p, real)
        elif op == "reg_buffers":
            pl.register_buffers(int(ev["start"]), int(ev["num"]), int(ev["w"]), int(ev["h"]), int(ev["pitch"]), n_allocs)
        elif op == "alloc":
            n_allocs += 1
            ln = int0(ev["len"])
            gid = int(ev.get("id", 0)) or -(i + 1)
            owner = f"game:{gid}"
            p, real = pl.game_alloc(int0(ev["s"]), int0(ev["e"]), ln, int0(ev["align"]), gid)
            must = "field_ret" in ev
            field_ok = int0(ev["orig_ret"]) == 0 and not must
            fphys = int0(ev["orig_phys"]) if field_ok else None
            a = AllocResult(i, ln, pl.flips, field_ok, fphys, p is not None, p, must)
            if p is not None and real and (not field_ok or (sync and fphys != p)):
                pl.pool.release(p, real)   # the field call failed (the C sim releases it again) or re-sync moves it
            a.reason = _reason(pl, a, real or ln)
            if sync and field_ok and fphys is not None and (p is None or fphys != p):
                real = real or ln
                if p is not None and p < fphys:
                    for gs, ge in list(pl.pool.gaps(p, fphys)):
                        pl.pool.place(gs, ge - gs, "untraced")
                if pl.pre_mem is not None and pl.pre_mem < fphys + real and pl.pre_mem + pl.pre_size > fphys:
                    pl.pre_mem, pl.pre_size = None, 0   # the field had no display reserve there
                pl.pool.place(fphys, real, owner)
                p = fphys
            if p is not None and (field_ok or (must and not sync)):
                held[gid] = (p, real)
            out.append(a)
    return Replay(tr["trace_key"], pl, out)
