#!/usr/bin/env python3
"""Read a one-run game profile (/data/bb_probe/profile-<CUSA>-<ver>.bin, format v1: REPORT_NOTIFY.txt, v2 = v1 + PAIR
records: REPORT_PAIRS.txt) and the full-resolution scenes of pairs_full (/data/bb_probe/pairs-<CUSA>-<ver>.bin).

  python tools/profile_read.py PROFILE.bin                 human summary (header, state, stats, rounds, chunks, targets)
  python tools/profile_read.py PROFILE.bin --text          + every TEXT line (scan log, gvw notes, notifications)
  python tools/profile_read.py PROFILE.bin --replay [R]    walk round R (default: the most complete) with the host build
                                                           of classic/source/pm4scan.c: draws, passes, ranked targets
  python tools/profile_read.py PROFILE.bin --replay R --pieces BUDGET   + a gv_scan scan in pieces (jump resume) over
                                                           that frame with a model budget (us; 0.1 us per dword read)
  python tools/profile_read.py PROFILE.bin --dump DIR      write every chunk as DIR/<kind>_<addr>.bin
  python tools/profile_read.py PROFILE.bin --pairs DIR     v2: each motion pair as DIR/pair<i>.npz + colour / depth
                                                           previews (PPM / PGM, 160 x 90 grid)
  python tools/profile_read.py PROFILE.bin --camera        camera ViewProj per round (tools/camfind.py): yaw / pitch / FOV
  python tools/profile_read.py PROFILE.bin --replay R --taa   + the TAA resolve pass detector (pm4_taa_*) over the whole
                                                           walk: every signature event, the confirmed one (IBs and tables
                                                           of round R only: ring IBs of other rounds hold other commands)
  python tools/profile_read.py PROFILE.bin --fit-mv        v2: fit the decode of every velocity candidate over the pairs
                                                           (tools/mvfit.py) and print the gv_wide / gvcache line
  python tools/profile_read.py pairs-<CUSA>-<ver>.bin [--scenes DIR]   pairs_full scenes: summary [+ DIR/scene<i>_{0,1}.ppm
                                                           (RGB from YCoCg 4:2:0), DIR/scene<i>_depth.npy (float32)]
The profile holds game command buffers: keep it private (it may hold console / account ids in the text lines).
"""
import argparse
import json
import pathlib
import struct
import subprocess
import sys

MAGIC = b"VCFGPRF1"
MAGICS = (b"VCFGPRF1", b"VCFGPRF2")
PAIRS_MAGIC = b"VCFGPRS1"
R_TEXT, R_SUBMITS, R_CHUNK, R_END, R_PAIR, R_SCENE = 1, 2, 3, 4, 5, 6
KIND = {0: "dcb", 1: "ib", 2: "table", 3: "target"}
ROOT = pathlib.Path(__file__).resolve().parents[1]


def parse(path: pathlib.Path) -> dict:
    b = path.read_bytes()
    if b[:8] not in MAGICS and b[:8] != PAIRS_MAGIC:
        raise SystemExit(f"{path}: not a profile v1 / v2 or pairs file (magic {b[:8]!r})")
    p, out = 8, {"text": [], "submits": [], "chunks": [], "end": None, "truncated": False, "pairs": [], "scenes": [],
                 "version": 2 if b[:8] == MAGICS[1] else 1, "kind": "pairs" if b[:8] == PAIRS_MAGIC else "profile"}
    rec = -1
    while p + 8 <= len(b):
        typ, ln = struct.unpack_from("<II", b, p)
        rec += 1
        foff = p
        p += 8
        if p + ln > len(b):
            out["truncated"] = True
            break
        pay = b[p:p + ln]
        p += ln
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
        elif typ == R_CHUNK:
            a, kind, fr, rnd, call, entry, ndw = struct.unpack_from("<QIIIHHI", pay)
            data = pay[28:28 + ndw * 4]
            flags = struct.unpack_from("<I", pay, 28 + ndw * 4)[0]
            out["chunks"].append({"addr": a, "kind": kind, "frame": fr, "round": rnd, "call": call, "entry": entry,
                                  "ndw": ndw, "data": data, "flags": flags, "rec": rec, "foff": foff})
        elif typ == R_PAIR:
            try:
                out["pairs"].append(mvfit().parse_pair(pay))
            except (struct.error, ValueError):
                out["bad_pairs"] = out.get("bad_pairs", 0) + 1   # short / damaged record (cap, crash)
        elif typ == R_SCENE:
            out["scenes"].append(parse_scene(pay))
    return out


def mvfit():
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import mvfit as m   # numpy: only needed for v2 pairs
    return m


def parse_scene(pay: bytes) -> dict:
    """pairs_full SCENE payload: pp_scene_hdr_t (80 bytes), Y0, CoCg0, Y1, CoCg1, depth of T (24 bits), pad."""
    (idx, w, h, flags, f0, f1, t0, t1, mad, moving, g0, g1, zw, zh, zfmt, cc, dc, pi) = struct.unpack_from(
        "<6I2Q4f6I", pay, 0)
    yn, cn = w * h, (w // 2) * ((h + 1) // 2) * 2
    o = 80
    planes = []
    for _ in range(2):
        planes.append((pay[o:o + yn], pay[o + yn:o + yn + cn]))
        o += yn + cn
    depth = pay[o:o + zw * zh * 3] if dc == 1 else b""
    return {"index": idx, "w": w, "h": h, "flags": flags, "frames": (f0, f1), "t": (t0, t1), "mad": mad,
            "moving": moving, "gpu_ms": (g0, g1), "zw": zw, "zh": zh, "zfmt": zfmt, "colour_codec": cc,
            "depth_codec": dc, "pair_index": pi, "planes": planes, "depth": depth}


def scene_rgb(sc: dict, i: int):
    """RGB uint8 (h, w, 3) of frame i (0 = T-1, 1 = T) of a scene: pcopy8 YCoCg decode."""
    np = __import__("numpy")
    w, h = sc["w"], sc["h"]
    y = np.frombuffer(sc["planes"][i][0], np.uint8).reshape(h, w).astype(np.float32) / 255.0
    c = np.frombuffer(sc["planes"][i][1], np.uint8).reshape((h + 1) // 2, w // 2, 2).astype(np.float32) / 255.0 - 0.5
    c = c.repeat(2, 0)[:h].repeat(2, 1)
    co, cg = c[..., 0], c[..., 1]
    m = y - cg
    rgb = np.stack([m + co, y + cg, m - co], -1)
    return (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)


def scene_depth(sc: dict):
    """float32 (zh, zw) depth of T (the low 8 mantissa bits are zero)."""
    np = __import__("numpy")
    d = np.frombuffer(sc["depth"], np.uint8).reshape(sc["zh"], sc["zw"], 3).astype(np.uint32)
    return ((d[..., 0] << 8) | (d[..., 1] << 16) | (d[..., 2] << 24)).view(np.float32)


def write_pnm(path: pathlib.Path, a) -> None:
    np = __import__("numpy")
    a = np.ascontiguousarray(np.clip(a, 0, 255), np.uint8)
    hdr = f"P{6 if a.ndim == 3 else 5}\n{a.shape[1]} {a.shape[0]}\n255\n".encode()
    path.write_bytes(hdr + a.tobytes())


def dump_pairs(pr: dict, d: pathlib.Path) -> None:
    np = __import__("numpy")
    m = mvfit()
    d.mkdir(parents=True, exist_ok=True)
    for p in pr["pairs"]:
        arrs = {}
        for j, c in enumerate(p["caps"]):
            for f in (0, 1):
                arrs[f"c{j}_k{c['kind']}_{c['addr']:010x}_f{f}"] = c["data"][f]
            if c["kind"] == m.K_COLOUR:
                for f in (0, 1):
                    rgb = np.stack([(c["data"][f] >> s) & 0xFF for s in (0, 8, 16)], -1)
                    write_pnm(d / f"pair{p['index']}_colour_{f}.ppm", rgb)
            elif c["kind"] == m.K_DEPTH:
                for f in (0, 1):
                    z = c["data"][f][..., 1 if c["zrev"] else 0]
                    lo, hi = float(np.nanmin(z)), float(np.nanmax(z))
                    write_pnm(d / f"pair{p['index']}_depth_{f}.pgm", (z - lo) / (hi - lo + 1e-30) * 255)
        np.savez_compressed(d / f"pair{p['index']}.npz", **arrs)
    print(f"{len(pr['pairs'])} pairs -> {d}")


def print_pairs(pr: dict) -> None:
    for p in pr["pairs"]:
        caps = ", ".join(f"{['colour', 'depth', 'vel.xy', 'vel.zw'][c['kind']]} fmt {c['fmt']} num {c['num']} "
                         f"{c['w']}x{c['h']} @{c['addr']:010x}{'' if c['emitted'] == 3 else ' (emitted %d)' % c['emitted']}"
                         for c in p["caps"])
        print(f"pair {p['index']}: frames {p['frame0']},{p['frame1']} dt {(p['t1'] - p['t0']) / 1000:.1f} ms, grid "
              f"{p['gw']}x{p['gh']}, mad {p['mad']:.2f} moving {p['moving']:.2f}, gpu {p['gpu_ms0']:.3f} + "
              f"{p['gpu_ms1']:.3f} ms{', full scene' if p['flags'] & 1 else ''} | {caps}")
    for s in pr["scenes"]:
        print(f"scene {s['index']}: frames {s['frames'][0]},{s['frames'][1]} dt {(s['t'][1] - s['t'][0]) / 1000:.1f} ms, "
              f"{s['w']}x{s['h']}, depth {s['zw']}x{s['zh']} fmt {s['zfmt']} flags {s['flags']}, mad {s['mad']:.2f}, "
              f"gpu {s['gpu_ms'][0]:.3f} + {s['gpu_ms'][1]:.3f} ms")


def fit_mv(pr: dict, scenes: list | None = None) -> None:
    m = mvfit()
    title = next((s.split()[4] for _, s in pr["text"] if s.startswith("OPEN profile")), "CUSA?????")
    grids, res = m.fit_all(pr, scenes)
    nv = [int(g["valid"].sum()) for g in grids]
    print(f"--- fit-mv: {len(grids)} pairs with colour, reference-flow cells per pair {nv}")
    if not res:
        print("no velocity candidate in the pairs (vectorless title, or no 16_16 / 16_16_16_16 target seen)")
    for r in res:
        b, c = r["best"], r["best"]["meta"]
        print(f"candidate {c['addr']:010x} {['', '', '.xy', '.zw'][c['kind']]} fmt {c['fmt']} num {c['num']} "
              f"{c['w']}x{c['h']}: {'DECODE' if b['ok'] else 'no decode'} lag {b['lag']} swap {b['swap']} "
              f"x = {b['ax']:.5g} * v + {b['bx']:.4g} ({b['name_x']}), y = {b['ay']:.5g} * v + {b['by']:.4g} "
              f"({b['name_y']}) | inliers {b['inliers']:.2f} R2 {b['r2x']:.3f}/{b['r2y']:.3f} warp gain {b['gain']:.2f} "
              f"(E0 {b['e0']:.2f} Edec {b['edec']:.2f} Eref {b['eref']:.2f}), {b['cells']} cells")
        if b["ok"]:
            for line in m.suggest(title, r):
                print("   ", line)


def summary(pr: dict, show_text: bool) -> None:
    for t, s in pr["text"]:
        if s.startswith(("OPEN", "HEADER", "STATE", "STATS", "ROUND", "CAPTURE", "TARGET", "PAIR", "SCENE")) or show_text:
            print(f"{t / 1e6:9.2f} {s}")
    for sb in pr["submits"]:
        calls = len({e[2] for e in sb["entries"]})
        dw = sum(e[1] for e in sb["entries"]) // 4
        print(f"round {sb['round']}: frame {sb['frame']}, {len(sb['entries'])} entries in {calls} submit calls, "
              f"{dw} dw (entries not recorded: {sb['cut']})")
    by = {}
    for c in pr["chunks"]:
        k = (c["round"], KIND.get(c["kind"], "?"))
        n, dw, ch = by.get(k, (0, 0, 0))
        by[k] = (n + 1, dw + c["ndw"], ch + (c["flags"] & 1))
    for (rnd, kind), (n, dw, ch) in sorted(by.items()):
        print(f"round {rnd} {kind:6s}: {n} chunks, {dw} dw, changed while copied {ch}")
    keys = ("dcb", "ib", "table")
    for rnd in sorted({c["round"] for c in pr["chunks"]}):
        dcb = [c for c in pr["chunks"] if c["round"] == rnd and c["kind"] == 0]
        frames = sorted({c["frame"] for c in dcb})
        if frames:
            print(f"round {rnd}: DCB entries copied from frames {frames[0]}..{frames[-1]} ({len(frames)} frames)")
    print("end:", pr["end"][1] if pr["end"] else "(no END record: the game was closed before the capture ended)",
          "| truncated file" if pr["truncated"] else "")
    _ = keys


def best_round(pr: dict) -> int:
    score = {}
    for c in pr["chunks"]:
        if c["kind"] == 0 and not (c["flags"] & 1):
            score[c["round"]] = score.get(c["round"], 0) + 1
    return max(score, key=score.get) if score else 0


def round_entries(pr: dict, rnd: int) -> list[dict]:
    """DCB entries of round rnd ordered by (call, entry) record index without collapsing shared ring VAs."""
    pick = {}
    for idx, c in enumerate(pr["chunks"]):
        if c["kind"] == 0 and c["round"] == rnd and not (c["flags"] & 1):
            key = (c["call"], c["entry"])
            if key not in pick:
                pick[key] = dict(c, chunk_index=idx)
    return [pick[k] for k in sorted(pick)]


def replay_file(pr: dict, rnd: int, out: pathlib.Path, own: bool = False) -> int:
    """chunks of round rnd (+ IB / table chunks of any round when missing) and the DCB entry order -> replay blob"""
    # DCB entries of the round, one per (call, entry) record; never stored in mem[addr] (ring VAs repeat per frame)
    ents = round_entries(pr, rnd)
    # memory: IBs / tables only (the round's own first; keep largest span if two captures share a base address)
    mem = {}
    for c in sorted(pr["chunks"], key=lambda c: c["round"] != rnd):
        if c["kind"] in (1, 2):
            a, d = c["addr"], c["data"]
            if own and c["round"] != rnd:
                continue
            if a not in mem or len(d) > len(mem[a]):
                mem[a] = d
    # 64 KB aligned regions for VirtualAlloc across both mem (IBs / tables) and all DCB entry spans
    spans = [(a & ~0xFFFF, (a + len(d) + 0xFFFF) & ~0xFFFF) for a, d in mem.items()]
    for c in ents:
        sz = max(len(c["data"]), c["ndw"] * 4)
        spans.append((c["addr"] & ~0xFFFF, (c["addr"] + sz + 0xFFFF) & ~0xFFFF))
    rng = sorted(spans)
    reg = []
    for s, e in rng:
        if reg and s <= reg[-1][1]:
            reg[-1][1] = max(reg[-1][1], e)
        else:
            reg.append([s, e])
    blob = bytearray(struct.pack("<I", len(reg)))
    for s, e in reg:
        blob += struct.pack("<QQ", s, e - s)
    blob += struct.pack("<I", len(mem))
    for a, d in mem.items():
        blob += struct.pack("<QI", a, len(d) // 4) + d
    blob += struct.pack("<I", len(ents))
    for c in ents:
        d = c["data"]
        blob += struct.pack("<QIIHH", c["addr"], c["ndw"], len(d), c["call"], c["entry"]) + d
    out.write_bytes(bytes(blob))
    return len(ents)


REPLAY_C = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "pm4scan.c"
extern void *malloc(size_t);
extern void exit(int);
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
static uint64_t rs_[4096][2]; static uint32_t nreg = 0;
static int readable(const void *p, size_t n, void *u)
{
    (void)u; uint64_t a = (uint64_t)(uintptr_t)p;
    for (uint32_t i = 0; i < nreg; i++) if (a >= rs_[i][0] && a + n <= rs_[i][0] + rs_[i][1]) return 1;
    return 0;
}
static uint64_t clk = 0; static pm4_frame_t *cf = 0;
static uint64_t mclock(void *u) { (void)u; return clk++ + (cf ? cf->dwords / 10u : 0u); }
static uint8_t *blob; static size_t bp = 0;
static uint32_t u32(void) { uint32_t v; memcpy(&v, blob + bp, 4); bp += 4; return v; }
static uint64_t u64(void) { uint64_t v; memcpy(&v, blob + bp, 8); bp += 8; return v; }
static uint64_t ea[8192]; static uint32_t en[8192], eb[8192]; static const uint8_t *ed[8192];
static uint16_t ec[8192], ee[8192]; static uint32_t ne = 0;
static void walk(pm4_frame_t *f)
{
    pm4_frame_begin(f);
    int prev = -1;
    for (uint32_t i = 0; i < ne && !f->abort; i++) {
        if ((int)ec[i] != prev) { pm4_call_begin(f); prev = ec[i]; }
        if (eb[i]) memcpy((void *)(uintptr_t)ea[i], ed[i], eb[i]);
        pm4_walk_entry(f, (const uint32_t *)(uintptr_t)ea[i], en[i], (int32_t)ee[i]);
    }
}
static void table(pm4_frame_t *f)
{
    pm4_rank(f, 1920, 1080);
    printf("frame: %u calls, %u entries, %u IBs (%u unreadable), %u draws, %u dispatches, %u passes, %u targets, %u dw, "
           "tables %u, bad packets %u, abort %d\n", f->calls, f->entries, f->ibs, f->ib_unreadable, f->draws, f->dispatches,
           f->passes, f->nrt, f->dwords, f->tables_read, f->badpkt, f->abort);
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *r = &f->rt[i];
        printf("  %010llx %-6s %-5s %4ux%-4u pitch %4u allocH %4u tile %2u | draws %4u w %4u z %4u | flags %04x | samp ps %u "
               "cs %u first %u last %u samp@%u..%u | ord %u score %d\n", (unsigned long long)r->base,
               pm4_fmt_name(r->d.depth, r->d.fmt), pm4_num_name(r->d.num), r->w, r->h, r->d.pitch, r->d.alloc_h, r->d.tile,
               r->draws, r->wdraws, r->zdraws, r->flags, r->samp_ps, r->samp_cs, r->first_draw, r->last_draw,
               r->samp_draw, r->samp_last, r->ordinal, r->score);
    }
}
int main(int argc, char **argv)
{
    FILE *fp = fopen(argv[1], "rb");
    if (!fp) { printf("no replay file\n"); return 1; }
    blob = (uint8_t *)malloc(1u << 30);
    size_t n = fread(blob, 1, 1u << 30, fp); fclose(fp); (void)n;
    uint32_t budget = argc > 2 ? (uint32_t)atoi(argv[2]) : 0u;
    nreg = u32();
    for (uint32_t i = 0; i < nreg; i++) {
        rs_[i][0] = u64(); rs_[i][1] = u64();
        if (!VirtualAlloc((void *)(uintptr_t)rs_[i][0], (size_t)rs_[i][1], 0x3000, 0x04)) {
            printf("VirtualAlloc %llx +%llx failed (address in use on this PC)\n", (unsigned long long)rs_[i][0],
                   (unsigned long long)rs_[i][1]);
            return 2;
        }
    }
    uint32_t nm = u32();
    for (uint32_t i = 0; i < nm; i++) { uint64_t a = u64(); uint32_t nd = u32(); memcpy((void *)(uintptr_t)a, blob + bp, nd * 4u); bp += nd * 4u; }
    uint32_t ne_raw = u32();
    ne = ne_raw < 8192u ? ne_raw : 8192u;
    for (uint32_t i = 0; i < ne_raw; i++) {
        uint64_t a = u64(); uint32_t nd = u32(), nb = u32(), ce = u32();
        if (i < 8192u) {
            ea[i] = a; en[i] = nd; eb[i] = nb;
            ec[i] = (uint16_t)ce; ee[i] = (uint16_t)(ce >> 16);
            ed[i] = blob + bp;
        }
        bp += nb;
    }
    static pm4_frame_t f, acc;
    f.mode = PM4_FULL; f.readable = readable; f.clock = mclock; f.max_dwords = 1u << 26; f.budget_fine = 1; cf = &f;
    walk(&f);
    printf("whole walk:\n");
    table(&f);
    if (budget) {   /* the same frame in pieces (gv_scan policy: jump resume, 64 pieces) */
        pm4_resume_t rs; memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 64, 5); pm4_resume_policy_x(&rs, 1, 1, 1); pm4_resume_policy_j(&rs, 1);
        static const char *res[] = { "ONE", "DONE", "LIMIT", "STUCK", "CHANGED", "OTHER" };
        int pieces = 0;
        memset(f.ctx, 0, sizeof(f.ctx)); memset(f.sh, 0, sizeof(f.sh));   /* as a fresh scan */
        for (;;) {
            f.budget_us = budget; pm4_resume_arm(&rs, &f); rs.wait = 0;
            walk(&f); pieces++;
            printf("  piece %d: jumped %u at dw %u (call %u entry %u), +%u draws, %u dw, %u us (model), abort %d\n", pieces,
                   f.jumped, f.jump_dw, f.rs_jcall, f.rs_jentry, f.draws - f.rs_d0, f.dwords, f.us, f.abort);
            if (pm4_resume_step(&rs, &f, &acc)) break;
            rs.wait = 0;
            if (pieces > 200) break;
        }
        printf("pieces: %s after %d pieces, coverage %u/%u draws\n", rs.result >= 0 && rs.result <= 5 ? res[rs.result] : "?",
               pieces, rs.covered, rs.total);
        table(&acc);
    }
    return 0;
}
"""


TAA_PRINT_C = r"""
static void taa_print(pm4_frame_t *f)
{
    int b = pm4_taa_finalize(f);
    printf("TAA records %u (dropped %u), confirmed best %d, depth pyramid 32_32 levels %u, detector tables read %u\n", f->ntaa, f->taa_drop, b, f->ntaa_pyr, f->taa_tbl_miss);
    for (uint32_t i = 0; i < f->ntaa_src; i++)
        printf("  velocity producer: %010llx made from %010llx\n", (unsigned long long)f->taa_src[i][0],
               (unsigned long long)f->taa_src[i][1]);
    for (uint32_t i = 0; i < f->ntaa; i++) {
        const pm4_taa_t *a = &f->taa[i];
        printf("  %s ev %u %s vel=%010llx %s %ux%u hist=%010llx/%u %010llx/%u depth=%010llx cur=%010llx hits %u\n",
               a->ok ? "TAA " : "cand", a->ev, a->cs ? "CS" : "PS", (unsigned long long)a->vel,
               a->vel_fmt == 5 ? "16_16" : "32_32", a->vel_w, a->vel_h, (unsigned long long)a->hist[0], a->how[0],
               (unsigned long long)a->hist[1], a->how[1], (unsigned long long)a->depth, (unsigned long long)a->cur, a->hits);
    }
}
"""


POSIX_REPLAY_SHIM = r"""
#include <sys/mman.h>
static void *VirtualAlloc(void *addr, size_t sz, unsigned long type, unsigned long prot)
{
    (void)type; (void)prot;
    void *p = mmap(addr, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    return p == MAP_FAILED ? 0 : p;
}
"""


def replay(pr: dict, rnd: int, budget: int, out_dir: pathlib.Path | None = None, taa: bool = False) -> str:
    import shutil
    cfg_path = ROOT / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    llvm = pathlib.Path(cfg["llvm_bin"]) if "llvm_bin" in cfg else None
    out = out_dir if out_dir is not None else (ROOT / "build" / "profile_replay")
    out.mkdir(parents=True, exist_ok=True)
    n = replay_file(pr, rnd, out / "replay.bin", own=taa)
    if not n:
        raise SystemExit(f"round {rnd}: no DCB entries")
    code = REPLAY_C if not taa else REPLAY_C.replace("    walk(&f);\n    printf(\"whole walk:\\n\");\n    table(&f);\n",
                                                     "    f.taa_on = 1;\n    walk(&f);\n    printf(\"whole walk:\\n\");\n"
                                                     "    table(&f);\n    taa_print(&f);\n    f.taa_on = 0;\n").replace(
        "int main(int argc, char **argv)", TAA_PRINT_C + "int main(int argc, char **argv)")
    code = code.replace("atoi(argv[2])", "strtoul(argv[2], 0, 10)").replace(
        "extern void exit(int);", "extern void exit(int);\nextern unsigned long strtoul(const char *, char **, int);")
    src = out / "replay.c"
    if sys.platform == "win32" and llvm is not None and (llvm / "clang.exe").exists():
        bc = out / "replay.bc"
        src.write_text(code, encoding="utf-8")
        subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                        "-I", str(ROOT / "classic" / "source"), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
        r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc),
                            str(out / "replay.bin"), str(budget)], capture_output=True, text=True)
    else:
        cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
        if not cc:
            raise SystemExit("no host C compiler found for replay")
        exe = out / ("replay.exe" if sys.platform == "win32" else "replay")
        src.write_text(code if sys.platform == "win32" else code.replace(
            "__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);",
            POSIX_REPLAY_SHIM), encoding="utf-8")
        subprocess.run([cc, "-O1", "-fno-builtin", "-w", "-I", str(ROOT / "classic" / "source"),
                        str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe), str(out / "replay.bin"), str(budget)], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"replay: exit {r.returncode}\n{r.stdout[-4000:]}\n{r.stderr[-2000:]}")
    return r.stdout


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("profile")
    ap.add_argument("--text", action="store_true")
    ap.add_argument("--replay", nargs="?", const=-1, type=int)
    ap.add_argument("--pieces", type=int, default=0)
    ap.add_argument("--dump")
    ap.add_argument("--pairs")
    ap.add_argument("--fit-mv", action="store_true")
    ap.add_argument("--with-pairs", help="pairs-<CUSA>-<ver>.bin: reference flow of --fit-mv from its full scenes")
    ap.add_argument("--scenes")
    ap.add_argument("--taa", action="store_true", help="with --replay: the TAA resolve pass detector")
    ap.add_argument("--camera", action="store_true", help="ViewProj per round from tables / constant buffers (camfind.py)")
    a = ap.parse_args()
    pr = parse(pathlib.Path(a.profile))
    summary(pr, a.text)
    print_pairs(pr)
    if a.pairs:
        dump_pairs(pr, pathlib.Path(a.pairs))
    if a.camera:
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        import camfind
        print("\n".join(camfind.report(pr)))
    if a.fit_mv:
        fit_mv(pr, parse(pathlib.Path(a.with_pairs))["scenes"] if a.with_pairs else None)
    if a.scenes:
        np = __import__("numpy")
        d = pathlib.Path(a.scenes)
        d.mkdir(parents=True, exist_ok=True)
        for s in pr["scenes"]:
            for i in (0, 1):
                write_pnm(d / f"scene{s['index']}_{i}.ppm", scene_rgb(s, i))
            if s["depth_codec"] == 1:
                np.save(d / f"scene{s['index']}_depth.npy", scene_depth(s))
        print(f"{len(pr['scenes'])} scenes -> {d}")
    if a.dump:
        d = pathlib.Path(a.dump)
        d.mkdir(parents=True, exist_ok=True)
        for idx, c in enumerate(pr["chunks"]):
            p = d / f"r{c['round']}_{KIND.get(c['kind'], '?')}_{c['addr']:010x}.bin"
            if p.exists():
                p = d / f"r{c['round']}_{KIND.get(c['kind'], '?')}_{c['addr']:010x}_{idx}.bin"
            p.write_bytes(c["data"])
    if a.replay is not None:
        rnd = best_round(pr) if a.replay < 0 else a.replay
        print(f"--- replay of round {rnd}")
        sys.stdout.write(replay(pr, rnd, a.pieces, taa=a.taa))


if __name__ == "__main__":
    main()
