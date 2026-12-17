#!/usr/bin/env python3
"""TAA resolve pass detector (stage 1, shadow by default): pm4scan.c pm4_taa_* + gv.c taa_scan / gv_taa flag.

A. pm4scan.c on the host, synthetic PM4 frames (G-buffer + depth, a 16_16 FLOAT velocity pass, post-process passes):
   A1 PS TAA: the pass reads current colour + history (written later = copy for the next frame) + Z32 + 16_16 FLOAT,
      writes one colour target -> confirmed, vel = the velocity target
   A2 PS ping-pong TAA (the history is never written this frame, the pass writes the same format elsewhere) -> confirmed
   A3 CS TAA (dispatch binds current colour, a not-yet-written in/out pair, depth, velocity) -> confirmed
   A4 look-alike DoF: 16_16 FLOAT (linearZ, CoC) + depth + colour + a 10_11_11 texture nobody writes -> candidate only
   A5 look-alike DoF without a history (one colour) -> nothing; A6 G-buffer draw (3 MRT + depth write) whose material
      table holds the same textures -> nothing
   A7 the TAA pass's table was read earlier in the frame (tbl_seen) / the scanner's table set is full (300 tables
      before it) -> still confirmed (detector's own table summary)
   A8 pieces: a record of an earlier piece survives pm4_merge_add / pm4_merge
   A9 taa_on = 0: walk output bit-identical to the base pm4scan.c (3217df0) on every frame above (rows, counters, model
      clock); taa_on = 1: the same target table; cost of the detector on a 1500-draw frame (memory checks, tables)
B. gv.c on the host (test_searchmode's driver: in-memory files, simulated memory), built from this tree and from the
   base tree (git archive 3217df0):
   B1 flag off, TAA title: 'GV TAA pass: ... vel=<VEL> ... | shadow'; the log without 'GV TAA' lines and every decision
      (V, candidates and scores, scans, give-up) equal to the base
   B2 flag off, look-alike title: 'GV TAA none after 24 frames ... | shadow' once; log / decisions equal to the base
   B3 gv_taa present: the TAA velocity (+900) goes before a higher-scoring decoy 16_16 (base / flag off: the decoy)
   B4 gv_taa 'skip', look-alike title: after 24 complete game scans the velocity search ends (give-up -> g_mv_done)
   B5 gv_taa 'skip', TAA title: no skip; B6 LOCKED: taa_on 0 (no detector work), SEARCH: taa_on 1
taa2 (opus-taa2): boost is ON without a gv_taa file ('off' token = shadow; B1-B3off run with 'off' and must equal the
   base 3217df0 without a file); B3 default (no file): the TAA velocity wins; B4 'skip' waits while a target is in the
   check (V.ok) or pinned, then ends the search (review T2); B7 the TAA velocity composed by one draw from a geometry
   velocity: the geometry one goes first (CUSA13801 wave5b), fails on 2bf78a3 (the composed one first)
"""
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
BASE = "3217df0"
NIGHT = "2bf78a3"   # taa2: the tests B3 (no file) and B7 fail on it
TAA2 = "52676e5"    # taa2-b: B4 (no scan after the check) and B8 (off) fail on it
OUT = ROOT / "build" / "tests" / "taa"
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(cfg["llvm_bin"])


def tree_at(rev: str) -> pathlib.Path:
    """git archive of rev (classic/source, overlay) under OUT/tree_<rev>"""
    d = OUT / f"tree_{rev}"
    if (d / "classic" / "source" / "gv.c").exists():
        return d
    d.mkdir(parents=True, exist_ok=True)
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", rev, "classic/source", "overlay"], capture_output=True,
                         check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        try:
            t.extractall(d, filter="data")
        except TypeError:   # Python < 3.12
            t.extractall(d)
    return d


def base_tree() -> pathlib.Path:
    d = OUT / "base"
    if (d / "classic" / "source" / "gv.c").exists():
        return d
    d.mkdir(parents=True, exist_ok=True)
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", BASE, "classic/source", "overlay"], capture_output=True,
                         check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        try:
            t.extractall(d, filter="data")
        except TypeError:   # Python < 3.12
            t.extractall(d)
    return d


def run_c(name: str, body: str, incs: list[str], defs: list[str] | None = None, args: list[str] | None = None) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    inc = []
    for i in incs:
        inc += ["-I", i]
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                    *(defs or []), *inc, "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True, timeout=120)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc), *(args or [])], capture_output=True,
                       text=True, timeout=300)
    if r.returncode != 0:
        print(r.stdout[-6000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


# ---------------------------------------------------------------------------------------------------------------------
# A. pm4scan.c
PM4 = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "pm4scan.c"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t clk = 1000;
static uint32_t nread = 0;
static char *rd_lo, *rd_hi;
static uint32_t cmd[1 << 18];
static int host_readable(const void *p, size_t n, void *u)
{
    (void)u; clk += 2; nread++;
    const char *c = (const char *)p;
    return (c >= rd_lo && c + n <= rd_hi) || (c >= (const char *)cmd && c + n <= (const char *)(cmd + (1 << 18)));
}
static uint64_t host_clock(void *u) { (void)u; return clk++; }
static uint32_t ncmd;
static uint32_t tbl[1 << 16]; static uint32_t ntbl;
static void sh(uint32_t off, const uint32_t *v, uint32_t n)
{
    cmd[ncmd++] = PKT3(0x76, n); cmd[ncmd++] = off;
    for (uint32_t i = 0; i < n; i++) cmd[ncmd++] = v[i];
}
static void ctx(uint32_t off, uint32_t v) { cmd[ncmd++] = PKT3(0x69, 1); cmd[ncmd++] = off; cmd[ncmd++] = v; }
static void draw(void) { cmd[ncmd++] = PKT3(0x2D, 1); cmd[ncmd++] = 3; cmd[ncmd++] = 2; }
static void dispatch(void) { cmd[ncmd++] = PKT3(0x15, 3); cmd[ncmd++] = 240; cmd[ncmd++] = 135; cmd[ncmd++] = 1; cmd[ncmd++] = 1; }
static void tsh(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8); t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14); t[3] = (14u << 20) | (9u << 28); t[4] = (w - 1u) << 13;
}
/* a table of T#s (8 dwords each, 16 dwords apart: a resource table with samplers between) */
typedef struct { uint64_t b; uint32_t f, n, w, h; } tx_t;
static uint32_t *table(const tx_t *x, int k)
{
    uint32_t *t = &tbl[ntbl];
    memset(t, 0, 16u * 4u * (uint32_t)(k + 1));
    for (int i = 0; i < k; i++) tsh(t + 16 * i, x[i].b, x[i].f, x[i].n, x[i].w, x[i].h);
    ntbl += 16u * (uint32_t)(k + 1);
    return t;
}
static void ud_ptr(uint32_t off, const void *p) { uint64_t a = (uint64_t)(uintptr_t)p; uint32_t v[2] = { (uint32_t)a, (uint32_t)(a >> 32) }; sh(off, v, 2); }
static void bind_cb(int slot, uint64_t base, uint32_t fmt, uint32_t num)
{
    uint32_t o = 0x318u + 15u * (uint32_t)slot;
    ctx(o, (uint32_t)(base >> 8)); ctx(o + 1, 1920u / 8u - 1u); ctx(o + 2, 1920u * 1088u / 64u - 1u);
    ctx(o + 4, (fmt << 2) | (num << 8)); ctx(o + 5, 14u);
}
static void cbs(uint32_t mask) { ctx(0x202, 1u << 4); ctx(0x08E, mask); }
static void db(uint64_t base, int write)
{
    ctx(0x010, write ? 3u : 0u); ctx(0x014, (uint32_t)(base >> 8)); ctx(0x016, (1920u / 8u - 1u) | ((1088u / 8u - 1u) << 11));
    ctx(0x200, write ? (2u | 4u | (6u << 4)) : 0u);
}
#define COL  0x1520000000ull
#define NRM  0x1521000000ull
#define ALB  0x1522000000ull
#define Z    0x1504000000ull
#define VEL  0x1524000000ull
#define OUT  0x1526000000ull
#define HIST 0x1527000000ull
#define HIST2 0x1528000000ull
#define BOK  0x1529000000ull
#define COC  0x152a000000ull
#define MAT  0x2000000000ull
/* kinds: 1 PS TAA + copy, 2 PS ping-pong, 3 CS TAA, 4 DoF look-alike, 5 DoF without history, 6 material tables only,
   7 = 1 with the TAA table bound before by a G-buffer draw, 8 = 1 after 300 other tables (scanner table set full) */
static void build(int kind, int ngb)
{
    ncmd = 0; ntbl = 0;
    memset(tbl, 0, sizeof(tbl));   /* the scanner reads up to 128 dwords of a table: no stale T#s after it */
    tx_t mat[2] = { { MAT, 10, 0, 1024, 1024 }, { MAT + 0x400000, 10, 0, 1024, 1024 } };
    tx_t taa[4] = { { COL, 12, 7, 1920, 1080 }, { HIST, 12, 7, 1920, 1080 }, { Z, 4, 7, 1920, 1080 }, { VEL, 5, 7, 1920, 1080 } };
    uint32_t *taat = table(taa, 4);
    /* G-buffer: 3 MRT + depth, material tables (one per 8 draws) */
    cbs(0xFFFu); bind_cb(0, COL, 12, 7); bind_cb(1, NRM, 10, 0); bind_cb(2, ALB, 10, 0); db(Z, 1);
    for (int d = 0; d < ngb; d++) {
        if (kind == 8) { mat[0].b = MAT + ((uint64_t)d << 22); ud_ptr(0x00C, table(mat, 2)); }
        else if (!(d & 7)) ud_ptr(0x00C, kind == 6 || (kind == 7 && d == 8) ? taat : table(mat, 2));
        draw();
    }
    /* velocity pass: 16_16 FLOAT, depth test on (dynamic objects) */
    cbs(0xFu); bind_cb(0, VEL, 5, 7); db(Z, 1);
    uint32_t z0[2] = { 0, 0 };
    sh(0x00C, z0, 2);
    for (int d = 0; d < 20; d++) draw();
    db(Z, 0);
    if (kind == 1 || kind == 7 || kind == 8) {
        cbs(0xFu); bind_cb(0, OUT, 12, 7); ud_ptr(0x00C, taat); draw();             /* resolve */
        tx_t c[1] = { { OUT, 12, 7, 1920, 1080 } };
        cbs(0xFu); bind_cb(0, HIST, 12, 7); ud_ptr(0x00C, table(c, 1)); draw();     /* copy for the next frame */
    } else if (kind == 2) {
        cbs(0xFu); bind_cb(0, HIST2, 12, 7); ud_ptr(0x00C, taat); draw();           /* writes the other buffer */
    } else if (kind == 3) {
        tx_t cs[5] = { { COL, 12, 7, 1920, 1080 }, { HIST, 12, 7, 1920, 1080 }, { HIST2, 12, 7, 1920, 1080 },
                       { Z, 4, 7, 1920, 1080 }, { VEL, 5, 7, 1920, 1080 } };
        ud_ptr(0x240, table(cs, 5)); dispatch();
    } else if (kind == 4) {
        tx_t cocw[1] = { { Z, 4, 7, 1920, 1080 } };
        cbs(0xFu); bind_cb(0, COC, 5, 7); ud_ptr(0x00C, table(cocw, 1)); draw();     /* CoC: linear Z + radius */
        tx_t dof[4] = { { COL, 12, 7, 1920, 1080 }, { BOK, 6, 7, 1920, 1080 }, { Z, 4, 7, 1920, 1080 }, { COC, 5, 7, 1920, 1080 } };
        cbs(0xFu); bind_cb(0, OUT, 10, 0); ud_ptr(0x00C, table(dof, 4)); draw();
    } else if (kind == 5) {
        tx_t dof[3] = { { COL, 12, 7, 1920, 1080 }, { Z, 4, 7, 1920, 1080 }, { VEL, 5, 7, 1920, 1080 } };
        cbs(0xFu); bind_cb(0, OUT, 10, 0); ud_ptr(0x00C, table(dof, 3)); draw();
    }
}
static pm4_frame_t F, A2;
static void walk(pm4_frame_t *f, int taa)
{
    f->mode = PM4_FULL; f->readable = host_readable; f->clock = host_clock; f->budget_us = 0; f->max_dwords = 1u << 24;
    f->budget_fine = 1;
#ifdef TAA_NEW
    f->taa_on = (uint32_t)taa; f->taa_sw = 1920; f->taa_sh = 1080;
#else
    (void)taa;
#endif
    memset(f->ctx, 0, sizeof(f->ctx)); memset(f->sh, 0, sizeof(f->sh));
    rd_lo = (char *)tbl; rd_hi = (char *)(tbl + (1 << 16));
    pm4_frame_begin(f); pm4_call_begin(f);
    pm4_walk_entry(f, cmd, ncmd, 0);
    pm4_rank(f, 1920, 1080);
}
static void dump(const pm4_frame_t *f)
{
    printf("frame draws %u disp %u passes %u nrt %u tables %u hits %u dw %u us %u tus %u abort %d\n", f->draws,
           f->dispatches, f->passes, f->nrt, f->tables_read, f->tsharp_hits, f->dwords, f->us, f->tables_us, f->abort);
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *r = &f->rt[i];
        printf("  %010llx %u %u %u %ux%u d %u w %u z %u fl %04x sp %u sc %u sd %u sl %u fd %u ld %u sc %d\n",
               (unsigned long long)r->base, r->d.depth, r->d.fmt, r->d.num, r->w, r->h, r->draws, r->wdraws, r->zdraws,
               r->flags, r->samp_ps, r->samp_cs, r->samp_draw, r->samp_last, r->first_draw, r->last_draw, r->score);
    }
}
#ifdef TAA_NEW
static int taa_result(pm4_frame_t *f, const char *name)
{
    int b = pm4_taa_finalize(f);
    printf("%s: records %u, best %d", name, f->ntaa, b);
    if (b >= 0) printf(" vel %010llx hist %010llx how %u %s", (unsigned long long)f->taa[b].vel,
                       (unsigned long long)f->taa[b].hist[f->taa[b].ok - 1], f->taa[b].how[f->taa[b].ok - 1], f->taa[b].cs ? "CS" : "PS");
    printf("\n");
    return b;
}
#endif
int main(int argc, char **argv)
{
    int mode = argc > 1 ? argv[1][0] - '0' : 0;   /* 0: identity dump with taa_on 0; 1: detector checks */
    static const int kinds[] = { 1, 2, 3, 4, 5, 6, 7, 8 };
    if (mode == 0) {
        for (int k = 0; k < 8; k++) { build(kinds[k], k == 7 ? 320 : 130); printf("kind %d\n", kinds[k]); walk(&F, 0); dump(&F); }
        return 0;
    }
#ifdef TAA_NEW
    int b;
    build(1, 130); walk(&F, 1); b = taa_result(&F, "A1 PS TAA + copy");
    ASSERT(b >= 0 && F.taa[b].vel == VEL && F.taa[b].hist[F.taa[b].ok - 1] == HIST && !F.taa[b].cs);
    build(2, 130); walk(&F, 1); b = taa_result(&F, "A2 PS ping-pong");
    ASSERT(b >= 0 && F.taa[b].vel == VEL && F.taa[b].how[F.taa[b].ok - 1] == 2);
    build(3, 130); walk(&F, 1); b = taa_result(&F, "A3 CS TAA");
    ASSERT(b >= 0 && F.taa[b].vel == VEL && F.taa[b].cs && F.taa[b].how[F.taa[b].ok - 1] == 3);
    build(4, 130); walk(&F, 1); b = taa_result(&F, "A4 DoF look-alike");
    ASSERT(b < 0 && F.ntaa == 1 && F.taa[0].vel == COC && !F.taa[0].ok);
    build(5, 130); walk(&F, 1); b = taa_result(&F, "A5 DoF without history");
    ASSERT(b < 0 && F.ntaa == 0);
    build(6, 130); walk(&F, 1); b = taa_result(&F, "A6 G-buffer draws with the textures in their tables");
    ASSERT(b < 0 && F.ntaa == 0);
    build(7, 130); walk(&F, 1); b = taa_result(&F, "A7 TAA table read before by a G-buffer draw");
    ASSERT(b >= 0 && F.taa[b].vel == VEL);
    build(8, 320); walk(&F, 1); b = taa_result(&F, "A7b scanner table set full before the TAA pass");
    printf("    (scanner read %u tables of 320+)\n", F.tables_read);
    ASSERT(F.tables_read < 300u && b >= 0 && F.taa[b].vel == VEL);
    /* A8 pieces */
    build(1, 130); walk(&A2, 1);
    build(5, 130); walk(&F, 1);
    ASSERT(F.ntaa == 0 && A2.ntaa >= 1);
    pm4_merge_add(&F, &A2);
    ASSERT(F.ntaa == A2.ntaa);
    walk(&F, 1); pm4_merge(&F, &A2); ASSERT(F.ntaa == A2.ntaa);
    printf("A8 pieces: %u record(s) of an earlier piece kept by pm4_merge_add / pm4_merge\n", F.ntaa);
    /* A9 taa_on 1: same target table as taa_on 0; cost */
    for (int k = 0; k < 8; k++) {
        static pm4_frame_t X, Y;
        build(kinds[k], k == 7 ? 320 : 130);
        walk(&X, 0); walk(&Y, 1);
        ASSERT(X.nrt == Y.nrt && X.tables_read == Y.tables_read && X.tsharp_hits == Y.tsharp_hits && X.draws == Y.draws);
        ASSERT(memcmp(X.rt, Y.rt, sizeof(X.rt[0]) * X.nrt) == 0);
    }
    {
        static pm4_frame_t X, Y;
        build(1, 1500);
        uint32_t r0 = nread; uint64_t c0 = clk; walk(&X, 0); uint32_t r1 = nread; uint64_t c1 = clk;
        walk(&Y, 1); uint32_t r2 = nread; uint64_t c2 = clk;
        printf("A9 cost, 1500-draw frame: memory checks %u -> %u (+%u), model clock %llu -> %llu, tables %u, walk dw %u\n",
               r1 - r0, r2 - r1, (r2 - r1) - (r1 - r0), (unsigned long long)(c1 - c0), (unsigned long long)(c2 - c1),
               X.tables_read, X.dwords);
        ASSERT((r2 - r1) - (r1 - r0) <= 32u);   /* the post-process events' tables only, once per frame */
    }
    printf("A9 taa_on 1: target tables identical to taa_on 0 on all 8 frames\n");
    {   /* A10 taa2-b: a compose draw (one 16_16 FLOAT out) binding two 2-channel FLOAT inputs, one of them not written in
           this walk (Z2: its writer may be in an earlier piece), records both links (Z3); nested tables count (Z1) */
        ncmd = 0; ntbl = 0; memset(tbl, 0, sizeof(tbl));
        cbs(0xFu); bind_cb(0, VEL, 5, 7); db(Z, 1);
        uint32_t z0[2] = { 0, 0 }; sh(0x00C, z0, 2);
        for (int d = 0; d < 20; d++) draw();
        db(Z, 0);
        tx_t in[3] = { { COC, 5, 7, 1920, 1080 }, { VEL, 5, 7, 1920, 1080 }, { Z, 4, 7, 1920, 1080 } };
        uint32_t *ti = table(in, 3);
        uint32_t *nest = &tbl[ntbl]; ntbl += 64;   /* a table of 16 pointers to the input table */
        for (int k = 0; k < 16; k++) { uint64_t a = (uint64_t)(uintptr_t)ti; nest[2 * k] = (uint32_t)a; nest[2 * k + 1] = (uint32_t)(a >> 32); }
        cbs(0xFu); bind_cb(0, OUT, 5, 7); ud_ptr(0x00C, nest); draw();
        walk(&F, 1);
        printf("A10 compose draw: %u producer links (%010llx <- %010llx, %010llx), detector tables read %u\n", F.ntaa_src,
               (unsigned long long)F.taa_src[0][0], (unsigned long long)F.taa_src[0][1],
               (unsigned long long)(F.ntaa_src > 1 ? F.taa_src[1][1] : 0ull), F.taa_tbl_miss);
        ASSERT(F.ntaa_src == 2 && F.taa_src[0][0] == OUT && F.taa_src[1][0] == OUT);
        ASSERT((F.taa_src[0][1] == COC && F.taa_src[1][1] == VEL) || (F.taa_src[0][1] == VEL && F.taa_src[1][1] == COC));
        ASSERT(F.taa_tbl_miss >= 2u);
    }
#endif
    return 0;
}
"""


def part_a() -> None:
    base = base_tree()
    new = run_c("pm4_new", PM4, [str(SRC)], ["-DTAA_NEW"], ["0"])
    old = run_c("pm4_base", PM4, [str(base / "classic" / "source")], None, ["0"])
    assert new == old, "taa_on 0: walk output differs from the base pm4scan.c"
    print(f"A9 taa_on 0: walk output bit-identical to {BASE} pm4scan.c on 8 frames ({len(new.splitlines())} lines)")
    out = run_c("pm4_det", PM4, [str(SRC)], ["-DTAA_NEW"], ["1"])
    print(out, end="")


# ---------------------------------------------------------------------------------------------------------------------
# B. gv.c (test_searchmode's driver preamble: in-memory files, simulated memory, reset_runtime)
def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


GV_MAIN = r"""
#define T_COL   (SIM_GPU_BASE + (40ull << 20))
#define T_DEC   (SIM_GPU_BASE + (57ull << 19))
#define T_OUT   (SIM_GPU_BASE + (76ull << 20))
#define T_HIST  (SIM_GPU_BASE + (85ull << 20))
static void tsh8(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt)
{
    memset(t, 0, 64);
    t[0] = (uint32_t)(base >> 8); t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (1920u - 1u) | ((1080u - 1u) << 14); t[3] = (14u << 20) | (9u << 28); t[4] = (1920u - 1u) << 13;
}
static void emit_ud_ptr(uint32_t *dcb, uint32_t *n, const void *p)
{
    uint64_t a = (uint64_t)(uintptr_t)p;
    dcb[(*n)++] = PKT3_RAW(0x76, 2); dcb[(*n)++] = 0x00Cu; dcb[(*n)++] = (uint32_t)a; dcb[(*n)++] = (uint32_t)(a >> 32);
}
/* taa 1: G-buffer + Z, velocity pass, resolve (colour, history, Z, velocity) + copy into the history;
   taa 0: the same with a DoF-like pass (colour, 10_11_11 texture nobody writes, Z, 16_16 FLOAT) and no copy;
   decoy: a 16_16 FLOAT target with more draws (higher mv_score) before the velocity pass */
static uint32_t build_frame(uint32_t *dcb, uint32_t *tb, int taa, int decoy)
{
    uint32_t n = 0;
    emit_depth(dcb, &n, SIM_Z_ADDR);
    emit_cb0(dcb, &n, T_COL, 1920u, 1080u, 10u, 0u);
    emit_draws(dcb, &n, 130);
    if (decoy) { emit_cb0(dcb, &n, T_DEC, 1920u, 1080u, 5u, 7u); emit_draws(dcb, &n, 80); }
    emit_cb0(dcb, &n, SIM_VEL_ADDR, 1920u, 1080u, 5u, 7u);
    emit_draws(dcb, &n, 20);
    emit_ctx(dcb, &n, 0x010u, 0u); emit_ctx(dcb, &n, 0x200u, 0u);   /* no depth */
    memset(tb, 0, 512);
    tsh8(tb, T_COL, 10u, 0u);
    tsh8(tb + 16, T_HIST, taa ? 10u : 6u, taa ? 0u : 7u);
    tsh8(tb + 32, SIM_Z_ADDR, 4u, 7u);
    tsh8(tb + 48, SIM_VEL_ADDR, 5u, 7u);
    emit_cb0(dcb, &n, T_OUT, 1920u, 1080u, 10u, 0u);
    emit_ud_ptr(dcb, &n, tb);
    emit_draws(dcb, &n, 1);
    if (taa) {
        tsh8(tb + 80, T_OUT, 10u, 0u);
        emit_cb0(dcb, &n, T_HIST, 1920u, 1080u, 10u, 0u);
        emit_ud_ptr(dcb, &n, tb + 80);
        emit_draws(dcb, &n, 1);
    }
    uint64_t z = 0;
    dcb[n++] = PKT3_RAW(0x76, 2); dcb[n++] = 0x00Cu; dcb[n++] = (uint32_t)z; dcb[n++] = (uint32_t)(z >> 32);
    return n;
}
/* taa2 B7 (CUSA13801 wave5b shape): geometry velocity SIM_VEL_ADDR (20 depth-tested draws), one draw composes T_DEC
   (16_16 FLOAT) from it + depth, the TAA resolve reads the composed one (+ colour, history, depth), copy to history */
/* taa2-b B8: TAA resolve reads colour, history, depth and a 16_16 FLOAT 960x540 nobody writes as a target */
static uint32_t build_half(uint32_t *dcb, uint32_t *tb)
{
    uint32_t n = 0;
    emit_depth(dcb, &n, SIM_Z_ADDR);
    emit_cb0(dcb, &n, T_COL, 1920u, 1080u, 10u, 0u);
    emit_draws(dcb, &n, 130);
    emit_ctx(dcb, &n, 0x010u, 0u); emit_ctx(dcb, &n, 0x200u, 0u);
    memset(tb, 0, 1024);
    tsh8(tb, T_COL, 10u, 0u);
    tsh8(tb + 16, T_HIST, 10u, 0u);
    tsh8(tb + 32, SIM_Z_ADDR, 4u, 7u);
    tsh8(tb + 48, SIM_VEL_ADDR, 5u, 7u);
    tb[48 + 2] = (960u - 1u) | ((540u - 1u) << 14); tb[48 + 4] = (1024u - 1u) << 13;
    emit_cb0(dcb, &n, T_OUT, 1920u, 1080u, 10u, 0u);
    emit_ud_ptr(dcb, &n, tb);
    emit_draws(dcb, &n, 1);
    tsh8(tb + 80, T_OUT, 10u, 0u);
    emit_cb0(dcb, &n, T_HIST, 1920u, 1080u, 10u, 0u);
    emit_ud_ptr(dcb, &n, tb + 80);
    emit_draws(dcb, &n, 1);
    uint64_t z = 0;
    dcb[n++] = PKT3_RAW(0x76, 2); dcb[n++] = 0x00Cu; dcb[n++] = (uint32_t)z; dcb[n++] = (uint32_t)(z >> 32);
    return n;
}
static uint32_t build_prod(uint32_t *dcb, uint32_t *tb)
{
    uint32_t n = 0;
    emit_depth(dcb, &n, SIM_Z_ADDR);
    emit_cb0(dcb, &n, T_COL, 1920u, 1080u, 10u, 0u);
    emit_draws(dcb, &n, 130);
    emit_cb0(dcb, &n, SIM_VEL_ADDR, 1920u, 1080u, 5u, 7u);
    emit_draws(dcb, &n, 20);
    emit_ctx(dcb, &n, 0x010u, 0u); emit_ctx(dcb, &n, 0x200u, 0u);
    memset(tb, 0, 1024);
    tsh8(tb + 128, SIM_VEL_ADDR, 5u, 7u);
    tsh8(tb + 144, SIM_Z_ADDR, 4u, 7u);
    emit_cb0(dcb, &n, T_DEC, 1920u, 1080u, 5u, 7u);
    emit_ud_ptr(dcb, &n, tb + 128);
    emit_draws(dcb, &n, 1);
    tsh8(tb, T_COL, 10u, 0u);
    tsh8(tb + 16, T_HIST, 10u, 0u);
    tsh8(tb + 32, SIM_Z_ADDR, 4u, 7u);
    tsh8(tb + 48, T_DEC, 5u, 7u);
    emit_cb0(dcb, &n, T_OUT, 1920u, 1080u, 10u, 0u);
    emit_ud_ptr(dcb, &n, tb);
    emit_draws(dcb, &n, 1);
    tsh8(tb + 80, T_OUT, 10u, 0u);
    emit_cb0(dcb, &n, T_HIST, 1920u, 1080u, 10u, 0u);
    emit_ud_ptr(dcb, &n, tb + 80);
    emit_draws(dcb, &n, 1);
    uint64_t z = 0;
    dcb[n++] = PKT3_RAW(0x76, 2); dcb[n++] = 0x00Cu; dcb[n++] = (uint32_t)z; dcb[n++] = (uint32_t)(z >> 32);
    return n;
}
static void scans(uint32_t *dcb, uint32_t ndw, int k)
{
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    for (int s = 0; s < k; s++) {
        if (__atomic_load_n(&g_mv_done, __ATOMIC_RELAXED) || gv_search_locked()) break;
        g_scan_state = 1;
        for (int fr = 0; fr < 20 && g_scan_state == 1; fr++) {
            void *dcbs[1] = { dcb };
            uint32_t szs[1] = { ndw * 4u };
            gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
            gv_frame_end();
        }
        g_now += 10000u;
        gv_io_tick();
        g_now += 500000u;
        gv_io_tick();
    }
}
static void decisions(const char *name)
{
    printf("DECIDE %s: scans %u V.ok %d V.addr %010llx mv_done %d locked %d ncand %d", name, P.scans, (int)V.ok,
           (unsigned long long)V.addr, (int)g_mv_done, gv_search_locked(), g_mvc_n);
    for (int k = 0; k < g_mvc_n; k++) printf(" [%010llx %d]", (unsigned long long)g_mvc[k].base, g_mvc[k].score);
    printf("\n");
}
static void dump_log(const char *name)
{
    printf("LOG-BEGIN %s\n%s\nLOG-END %s\n", name, g_log, name);
}
int main(int argc, char **argv) {
    if (argc > 1) snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argv[1]);
    const char *only = argc > 2 ? argv[2] : "";
    size_t pool_words = 64u * 1024u;
    uint32_t *pool = (uint32_t *)calloc(pool_words, sizeof(uint32_t));
    ASSERT(pool != NULL);
    g_host_lo1 = (uintptr_t)pool; g_host_hi1 = g_host_lo1 + pool_words * sizeof(uint32_t);
    uint32_t *dcb = pool, *tb = pool + 32768u;
    uint32_t nd_taa = build_frame(dcb, tb, 1, 0);
    uint32_t *dcb2 = pool + 8192u, *tb2 = pool + 33024u;
    uint32_t nd_dof = build_frame(dcb2, tb2, 0, 0);
    uint32_t *dcb3 = pool + 16384u, *tb3 = pool + 33280u;
    uint32_t nd_dec = build_frame(dcb3, tb3, 1, 1);
    uint32_t *dcb4 = pool + 24576u, *tb4 = pool + 33536u;
    uint32_t nd_prod = build_prod(dcb4, tb4);
    uint32_t *dcb5 = pool + 28672u, *tb5 = pool + 33792u;
    uint32_t nd_half = build_half(dcb5, tb5);

    if (!strcmp(only, "B1")) {
#ifdef TAA_NEW
        g_taa_txt = "off\n";   /* taa2: shadow only (boost is on without a file) */
#endif   /* flag off, TAA title */
        reset_runtime("CUSA13323", "02.19", "* min=30\n", NULL, NULL);
        scans(dcb, nd_taa, 3);
        decisions("B1"); dump_log("B1");
    } else if (!strcmp(only, "B2")) {
#ifdef TAA_NEW
        g_taa_txt = "off\n";   /* taa2: shadow only (boost is on without a file) */
#endif   /* flag off, look-alike title */
        reset_runtime("CUSA00411", "01.38", "* min=30\n", NULL, NULL);
        scans(dcb2, nd_dof, 26);
        decisions("B2"); dump_log("B2");
    } else if (!strcmp(only, "B3off")) {
#ifdef TAA_NEW
        g_taa_txt = "off\n";   /* taa2: shadow only (boost is on without a file) */
#endif   /* decoy, flag off */
        reset_runtime("CUSA13323", "02.19", "* min=30\n", NULL, NULL);
        scans(dcb3, nd_dec, 2);
        decisions("B3off"); dump_log("B3off");
    } else if (!strcmp(only, "B3on")) {   /* decoy, no gv_taa file: taa2 boost on by default */
        reset_runtime("CUSA13323", "02.19", "* min=30\n", NULL, NULL);
        scans(dcb3, nd_dec, 2);
        decisions("B3on"); dump_log("B3on");
    } else if (!strcmp(only, "B4")) {   /* gv_taa skip, look-alike title */
        g_taa_txt = "skip\n";
        reset_runtime("CUSA00411", "01.38", "* min=30\n", NULL, NULL);
        scans(dcb2, nd_dof, 30);
#ifdef TAA_NEW
        int done_check = (int)g_mv_done;   /* taa2 (T2): a target in the check is never dropped by skip */
        __atomic_store_n(&V.ok, 0, __ATOMIC_RELEASE);
        g_mv_npin = 1; g_now += 100000u; gv_io_tick();
        int done_pin = (int)g_mv_done;     /* pinned: no skip */
        g_mv_npin = 0; g_now += 100000u; gv_io_tick();
        int done_noscan = (int)g_mv_done;  /* taa2-b: no scan (no pick of a next candidate) since the check ended */
        P.scans++; g_now += 100000u; gv_io_tick();
        printf("B4 skip: with a target in the check mv_done %d, pinned %d, before the next scan %d, then mv_done %d\n",
               done_check, done_pin, done_noscan, (int)g_mv_done);
        ASSERT(done_check == 0 && done_pin == 0 && done_noscan == 0 && g_mv_done == 1);
#endif
        decisions("B4"); dump_log("B4");
    } else if (!strcmp(only, "B5")) {   /* gv_taa skip, TAA title */
        g_taa_txt = "skip\n";
        reset_runtime("CUSA13323", "02.19", "* min=30\n", NULL, NULL);
        scans(dcb, nd_taa, 30);
        decisions("B5"); dump_log("B5");
    } else if (!strcmp(only, "B8")) {   /* taa2-b R1: 'off', a half-res TAA velocity seen only through a T# */
        g_taa_txt = "off\n";
        reset_runtime("CUSA13323", "02.19", "* min=30\n", NULL, NULL);
        scans(dcb5, nd_half, 2);
        decisions("B8"); dump_log("B8");
    } else if (!strcmp(only, "B7")) {   /* TAA velocity composed from a geometry velocity (both trees, gv_taa '1') */
        g_taa_txt = "1\n";
        reset_runtime("CUSA13801", "01.06", "* min=30\n", NULL, NULL);
        scans(dcb4, nd_prod, 2);
        decisions("B7"); dump_log("B7");
    } else if (!strcmp(only, "B6")) {   /* taa_on only in SEARCH scan walks */
#ifdef TAA_NEW
        reset_runtime("CUSA13323", "02.19", "* min=30\n", NULL, NULL);
        g_scan_state = 1; frame_begin();
        int on_search = (int)R.pf.taa_on;
        R.begun = 0; pm4_resume_abort(&R.rs);
        g_search_locked = 1; g_scan_state = 1; R.begun = 0; frame_begin();
        int on_locked = (int)R.pf.taa_on;
        R.begun = 0; pm4_resume_abort(&R.rs); g_search_locked = 0;
        g_mv_done = 1; g_scan_state = 1; frame_begin();
        int on_done = (int)R.pf.taa_on;
        printf("B6 taa_on: SEARCH %d, LOCKED %d, after the vector search %d\n", on_search, on_locked, on_done);
        ASSERT(on_search == 1 && on_locked == 0 && on_done == 0);
#endif
    }
    free(pool);
    return 0;
}
"""


def gv_driver(tree: pathlib.Path, new: bool, sm, name: str | None = None) -> tuple:
    drv = sm.DRIVER_C
    cut = drv.index("static void run_t5_r1(")
    pre = drv[:cut]
    hook = 'fs_set(GV_DIR "/profile", "*\\n");'
    assert pre.count(hook) == 1
    pre = pre.replace(hook, hook + '\n    if (g_taa_txt) fs_set(GV_DIR "/gv_taa", g_taa_txt);\n    g_taa_txt = NULL;')
    pre = pre.replace("static void reset_runtime(", "static const char *g_taa_txt = NULL;\nstatic void reset_runtime(", 1)
    body = pre + GV_MAIN
    name = name or ("gv_new" if new else "gv_base")
    d = OUT / name
    inc = d / "inc"
    inc.mkdir(parents=True, exist_ok=True)
    (inc / "Common.h").write_text(sm.COMMON_H, encoding="utf-8")
    src, bc = d / "driver.c", d / "driver.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w", "-DGV_FIT=1",
                    *(["-DTAA_NEW"] if new else []), "-I", str(inc), "-I", str(tree / "classic" / "source"),
                    "-I", str(tree / "overlay"), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True, timeout=300)
    return d, bc


def gv_run(built, sub: str) -> str:
    d, bc = built
    bb = d / f"bb_{sub}"
    shutil.rmtree(bb, ignore_errors=True)
    bb.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc), str(bb), sub], capture_output=True,
                       text=True, timeout=300)
    if r.returncode != 0:
        print(r.stdout[-6000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"gv driver {d.name} {sub}: exit {r.returncode}")
    return r.stdout


def split(out: str, sub: str) -> tuple[str, list[str]]:
    dec = [ln for ln in out.splitlines() if ln.startswith(f"DECIDE {sub}:")]
    m = re.search(rf"LOG-BEGIN {sub}\n(.*)\nLOG-END {sub}", out, re.S)
    return (dec[0] if dec else ""), (m.group(1).splitlines() if m else [])


def part_b() -> None:
    sm = load("test_searchmode")
    new = gv_driver(ROOT, True, sm)
    base = gv_driver(base_tree(), False, sm)
    for sub in ("B1", "B2", "B3off"):
        dn, ln = split(gv_run(new, sub), sub)
        db, lb = split(gv_run(base, sub), sub)
        taa = [x for x in ln if "GV TAA" in x]
        rest = [x for x in ln if "GV TAA" not in x]
        # the detector's own cost (shadow, SEARCH only) shows in the per-scan cost line: compared apart
        mc = re.compile(r"(\d+) memory checks")
        cn = [int(mc.search(x).group(1)) for x in rest if mc.search(x)]
        cb = [int(mc.search(x).group(1)) for x in lb if mc.search(x)]
        rest = [mc.sub("N memory checks", x) for x in rest]
        lbn = [mc.sub("N memory checks", x) for x in lb]
        # CRASH2: the fresh readable check before a descriptor-table read adds system queries per scan: a cost
        # counter like the memory checks, not a scanner result
        sq = re.compile(r"(\d+) system queries")
        rest = [sq.sub("N system queries", x) for x in rest]
        lbn = [sq.sub("N system queries", x) for x in lbn]
        assert dn.split(":", 1)[1] == db.split(":", 1)[1], f"{sub}: decisions differ\n new  {dn}\n base {db}"
        assert rest == lbn, f"{sub}: log differs from the base beyond the GV TAA lines"
        extra = [a - b for a, b in zip(cn, cb)]
        print(f"{sub} flag off: decisions and {len(lb)} log lines identical to {BASE} (+{len(taa)} GV TAA lines; "
              f"memory checks per scan +{min(extra) if extra else 0}..+{max(extra) if extra else 0}) | {dn}")
        for x in taa[:2]:
            print("    " + x)
        if sub == "B1":
            assert any("GV TAA pass:" in x and "vel=1101400000" in x and "| shadow" in x for x in taa)
        if sub == "B2":
            assert sum("GV TAA none after 24 frames" in x for x in taa) == 1 and all("| shadow" in x for x in taa)
            assert not any("GV TAA pass:" in x for x in taa)
        if sub == "B3off":
            assert "V.addr 1101c80000" in dn, dn   # the decoy (higher score) is picked
    dn, ln = split(gv_run(new, "B3on"), "B3on")
    print(f"B3 no gv_taa file (taa2: boost on by default): {dn}")
    assert "V.addr 1101400000" in dn, "the TAA velocity was not picked first"
    assert any("TAA velocity" in x for x in ln)
    dn, ln = split(gv_run(new, "B4"), "B4")
    print(f"B4 gv_taa skip, look-alike title: {dn}")
    assert "mv_done 1" in dn and any("no TAA resolve pass in 24 complete game scans (gv_taa skip)" in x for x in ln)
    print("    " + [x for x in gv_run(new, "B4").splitlines() if x.startswith("B4 skip:")][0])
    assert any("GV TAA none after 24 frames" in x and "skip: velocity search ends" in x for x in ln)
    for x in ln:
        if "GV TAA none" in x or "velocity search ended" in x:
            print("    " + x)
    dn, ln = split(gv_run(new, "B5"), "B5")
    print(f"B5 gv_taa skip, TAA title: {dn}")
    assert "mv_done 0" in dn and not any("GV TAA none" in x for x in ln)
    print(gv_run(new, "B6").strip())
    dn, ln = split(gv_run(new, "B7"), "B7")
    night = gv_driver(tree_at(NIGHT), True, sm, "gv_night")   # the console build before taa2
    db, _ = split(gv_run(night, "B7"), "B7")
    print(f"B7 composed TAA velocity: {dn}")
    print(f"B7 on {NIGHT}: {db}")
    assert "V.addr 1101400000" in dn and any("GV TAA velocity source: 1101400000" in x for x in ln), dn
    assert any("TAA velocity source" in x for x in ln)
    assert "V.addr 1101c80000" in db, db   # before taa2: the composed one (boosted) first
    d3, _ = split(gv_run(night, "B3on"), "B3on")
    print(f"B3 no gv_taa file on {NIGHT}: {d3}")
    assert "V.addr 1101c80000" in d3, d3   # before taa2: no file = shadow, the decoy
    t2 = gv_driver(tree_at(TAA2), True, sm, "gv_taa2")    # taa2-b remarks (52676e5)
    d8, l8 = split(gv_run(new, "B8"), "B8")
    o8, _ = split(gv_run(t2, "B8"), "B8")
    print(f"B8 'off', half-res TAA velocity seen only through a T#: {d8}")
    print(f"B8 on {TAA2}: {o8}")
    assert "V.ok 0" in d8 and "V.ok 1" in o8, (d8, o8)
    assert not any("depth choice" in x for x in l8)
    try:
        gv_run(t2, "B4")
        raise AssertionError(f"B4 passes on {TAA2}: the skip should fire there before the next scan")
    except SystemExit:
        print(f"B4 on {TAA2}: fails as required (the skip fires before the next scan)")


def main() -> None:
    part_a()
    part_b()
    for fn in ("gv.c", "pm4scan.c", "pm4scan.h"):
        b = (SRC / fn).read_bytes()
        assert all(x < 128 for x in b), f"{fn}: non-ASCII"
    print("test_taa: OK")


if __name__ == "__main__":
    main()
