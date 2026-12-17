#!/usr/bin/env python3
"""gvprod: the gvwalk search (resumable walk, writer-unknown gate, decode hypotheses, shadow, gvcache decode) on the
netpool-r base 147eb9b without the gvdiag collector, the review notes N1 / N2 of gvwalk, the default search.

A. pm4scan.c on the host, the same streams through the pm4scan.c of 147eb9b and of the working tree (rs_on 0, i.e. a
   title whose vectors are not searched):
   A1 bit-equivalence: 3 frames with > 200 descriptor tables, T#-only surfaces (never written), dispatches, CB / DB
      draws: the same table, counters and scores (flags compared without the new bit 0x1000 T#-only).
   A2 the false-ALIASED fix (N2), its exact scope: 60 random frames (CB / DB writes at allocH 1080 / 1088, T#s of the
      same and of overlapping surfaces before and after the writes, dispatches). Every difference from 147eb9b is the
      ALIASED bit missing on a row that (a) entered from a T# (0x1000), (b) was never written as CB / DB in the frame
      and (c) has a written row of the same surface (base, depth, format, number type, pitch, tile; another allocH).
      Nothing else differs: rows, order, draws, w / h, samp_*, other flags, pm4_rank scores. The fuzz must hit the case.
   A3 a CUSA08519-like frame: velocity 08c2610000 16_16 FLOAT pitch 1920 allocH 1088 tile 14 written by 524 MRT draws
      with depth test, depth 08a2710000 Z32F pitch 2048 allocH 1152 (reversed Z), the velocity read later through its
      T# (allocH 1080), a TAA history surface read before it is written (the fix case). Both targets: the same rows,
      flags and scores as 147eb9b; the only difference is the history row (RGBA16F, not a 16_16 velocity candidate).
B. gv.c gv_probe_load on the host (flag files in memory): who gets the search, the default for mv_fg without a pin.
C. gv.c static: the resumable walk only with g_mvsearch (N1), set only in gv_probe_load from the search decision; no
   gvdiag collector code / .bss left; 'diag' still parsed (log-only meaning of 147eb9b).
"""
import json
import os
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "gv_prod"
BASE = "147eb9b"

# fake string.h / stdio.h for the pm4scan harness (also used by test_gv_walk)
INC = {
    "string.h": """#pragma once
#include <stddef.h>
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int memcmp(const void *, const void *, size_t);
extern char *strstr(const char *, const char *);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern size_t strlen(const char *);
""",
    "stdio.h": """#pragma once
#include <stddef.h>
#include <stdarg.h>
extern int _snprintf(char *, size_t, const char *, ...);
extern int _vsnprintf(char *, size_t, const char *, va_list);
#define snprintf _snprintf
extern int printf(const char *, ...);
extern int strcmp(const char *, const char *);
extern char *strcpy(char *, const char *);
typedef struct { char name[128]; char data[1 << 17]; size_t n; int used; } FILE;
static FILE mem_files[4];
static unsigned fopen_calls = 0;
static FILE *fopen(const char *p, const char *m)   /* 4 in-memory files, the oldest reused */
{
    (void)m;
    FILE *f = &mem_files[fopen_calls++ % 4u];
    f->used = 1; strcpy(f->name, p); f->n = 0; f->data[0] = 0;
    return f;
}
static int fprintf(FILE *f, const char *fmt, ...)
{
    va_list a; va_start(a, fmt);
    int k = _vsnprintf(f->data + f->n, sizeof(f->data) - 1 - f->n, fmt, a);
    va_end(a);
    if (k > 0) { f->n += (size_t)k; f->data[f->n] = 0; }
    return k;
}
static int fclose(FILE *f) { (void)f; return 0; }
static const char *mem_file(const char *p)
{
    for (int i = 0; i < 4; i++) if (mem_files[i].used && !strcmp(mem_files[i].name, p)) return mem_files[i].data;
    return 0;
}
""",
}

COMMON = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "@PM4@"
extern void exit(int);
extern void *calloc(size_t, size_t);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t clk = 1000;
static struct { const char *p; size_t n; } rd[16]; static int nrd = 0;
static void RD(const void *p, size_t n) { rd[nrd].p = (const char *)p; rd[nrd].n = n; nrd++; }
static int host_readable(const void *p, size_t n, void *u)
{
    (void)u;
    const char *c = (const char *)p;
    for (int i = 0; i < nrd; i++) if (c >= rd[i].p && c + n <= rd[i].p + rd[i].n) return 1;
    return 0;
}
static uint64_t host_clock(void *u) { (void)u; return clk += 1; }
static void frame(pm4_frame_t *f)
{
    memset(f, 0, sizeof(*f));   /* rs_on 0: a title whose vectors are not searched */
    f->mode = PM4_FULL; f->trk_on = 0;
    f->readable = host_readable; f->clock = host_clock; f->budget_us = 0; f->max_dwords = 1u << 24;
    pm4_frame_begin(f);
}
static uint32_t cmd[1 << 18]; static uint32_t ncmd;
static void sh(uint32_t off, const uint32_t *v, uint32_t n)
{
    cmd[ncmd++] = PKT3(0x76, n); cmd[ncmd++] = off;
    for (uint32_t i = 0; i < n; i++) cmd[ncmd++] = v[i];
}
static void ctx(uint32_t off, uint32_t v) { cmd[ncmd++] = PKT3(0x69, 1); cmd[ncmd++] = off; cmd[ncmd++] = v; }
static void draw(void) { cmd[ncmd++] = PKT3(0x2D, 1); cmd[ncmd++] = 3; cmd[ncmd++] = 2; }
static void dispatch(uint32_t x, uint32_t y, uint32_t z, uint32_t init)
{
    cmd[ncmd++] = PKT3(0x15, 3); cmd[ncmd++] = x; cmd[ncmd++] = y; cmd[ncmd++] = z; cmd[ncmd++] = init;
}
static void ptr2(uint32_t *ud, const void *p) { uint64_t a = (uint64_t)(uintptr_t)p; ud[0] = (uint32_t)a; ud[1] = (uint32_t)(a >> 32); }
/* a 2D T# (type 9, one mip) with its own pitch */
static void tshp(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tile)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8); t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14); t[3] = (tile << 20) | (9u << 28); t[4] = (pitch - 1u) << 13;
}
static void tsh(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h, uint32_t tile)
{
    tshp(t, base, dfmt, nfmt, w, h, w, tile);
}
/* colour target in slot s (pitch, allocation height, tile index) */
static void cb_slot(int s, uint64_t base, uint32_t fmt, uint32_t num, uint32_t pitch, uint32_t alloch, uint32_t tile)
{
    uint32_t o = 0x318u + 15u * (uint32_t)s;
    ctx(o, (uint32_t)(base >> 8)); ctx(o + 1u, pitch / 8u - 1u); ctx(o + 2u, pitch * alloch / 64u - 1u);
    ctx(o + 4u, (fmt << 2) | (num << 8)); ctx(o + 5u, tile);
}
static void bind_cb(uint64_t base, uint32_t fmt, uint32_t num)
{
    ctx(0x202, 1u << 4); ctx(0x08E, 0xFu);
    cb_slot(0, base, fmt, num, 1920u, 1080u, 13u);
}
/* depth: Z32F (zf 3), size pitch x alloch, tile index (3 bits), on = depth test + write GEQUAL */
static void db_full(uint64_t base, int on, uint32_t pitch, uint32_t alloch, uint32_t tile)
{
    ctx(0x010, on ? (3u | (tile << 20)) : 0u); ctx(0x014, (uint32_t)(base >> 8));
    ctx(0x016, (pitch / 8u - 1u) | ((alloch / 8u - 1u) << 11));
    ctx(0x200, on ? (2u | 4u | (6u << 4)) : 0u);
}
static void bind_db(uint64_t base, int on) { db_full(base, on, 1920u, 1080u, 0u); }
static int walk(pm4_frame_t *f)
{
    pm4_call_begin(f);
    return pm4_walk_entry(f, cmd, ncmd, 0);
}
static void dump(pm4_frame_t *f)
{
    pm4_rank(f, 1920, 1080);
    printf("F %u %u %u %u %u %u %u %u\n", f->draws, f->dispatches, f->passes, f->tsharp_hits, f->tables_read, f->nrt,
           f->rt_overflow, f->dwords);
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *r = &f->rt[i];
        printf("R %llx %u %u %u %u %u %u | %u %u | %u %u %u %u | %x %u %u %u | %d %u %u %u\n", (unsigned long long)r->base,
               r->d.depth, r->d.fmt, r->d.num, r->d.pitch, r->d.alloc_h, r->d.tile, r->w, r->h, r->draws, r->zdraws,
               r->first_draw, r->last_draw, r->flags & 0x0FFFu, r->samp_draw, r->samp_ps, r->samp_cs, r->score,
               r->ordinal, r->zfunc[6], r->slot_mask);
#ifdef NEWSCAN
        printf("X %u %u %u %u\n", (r->flags & PM4RT_TSONLY) ? 1u : 0u, r->wdraws, r->wzdraws, r->samp_last);
#endif
    }
}
"""

# A1: the A6 stream of gvdiag (T#-only surfaces never written: no alias-fix case)
EQ_MAIN = r"""
static uint32_t tbls[1100 * 16 + 256];
static uint32_t tab[256];
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    RD(cmd, sizeof(cmd)); RD(tbls, sizeof(tbls)); RD(tab, sizeof(tab));
    const uint64_t COL = 0x1522020000ull, Z = 0x1504a08000ull;
    for (int round = 0; round < 3; round++) {
        ncmd = 0;
        bind_db(Z, 1); bind_cb(COL + ((uint64_t)round << 28), 12, 7);
        for (int i = 0; i < 600 + 200 * round; i++) {
            uint32_t ud[2]; ptr2(ud, &tbls[(i * 7 + round) % 1100 * 16]); sh(0x00C, ud, 2); draw();
            if (i % 50 == 0) {
                uint32_t cu[16] = { 0 };
                tsh(cu, 0x1530000000ull + ((uint64_t)i << 20), 5, 7, 1920, 1080, 13);
                tsh(tab + (i % 16) * 8, 0x1700000000ull + ((uint64_t)i << 20), 5, 7, 1920, 1080, 13);
                ptr2(cu + 8, tab); sh(0x240, cu, 16); dispatch(240, 135, 1, 1);
            }
        }
        bind_db(Z, 0);
        { uint32_t ud[16] = { 0 }; tsh(ud, Z, 4, 7, 1920, 1080, 13); tsh(ud + 8, COL, 12, 7, 1920, 1080, 13); sh(0x00C, ud, 16); }
        draw();
        frame(f);
        if (walk(f) != PM4_OK) { printf("walk abort %d\n", f->abort); exit(1); }
        dump(f);
    }
    return 0;
}
"""

# A2: random frames. Surfaces: 16_16 FLOAT / RGBA16F colour and Z32F depth, some inside another one's memory
FUZZ_MAIN = r"""
static uint32_t st = 12345u;
static uint32_t rnd(void) { st = st * 1103515245u + 12345u; return (st >> 8) & 0xFFFFFFu; }
typedef struct { uint64_t base; uint32_t depth, fmt, num, pitch, tile; } surf_t;
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    RD(cmd, sizeof(cmd));
    surf_t s[8] = {
        { 0x1524c80000ull, 0, 5, 7, 1920, 14 },   /* velocity-like 16_16 FLOAT */
        { 0x1526510000ull, 0, 5, 7, 1920, 14 },
        { 0x1522020000ull, 0, 12, 7, 1920, 13 },  /* RGBA16F */
        { 0x1524c80000ull + 0x200000ull, 0, 12, 7, 1920, 13 },   /* inside surface 0's memory: a real alias */
        { 0x1504a08000ull, 1, 3, 7, 2048, 5 },    /* Z32F */
        { 0x1504a08000ull + 0x400000ull, 0, 5, 7, 1920, 14 },    /* colour over the depth's memory */
        { 0x1530000000ull, 0, 5, 1, 1920, 14 },   /* SNORM */
        { 0x1540000000ull, 1, 3, 7, 1920, 5 },
    };
    for (int fr = 0; fr < 60; fr++) {
        st = 1000u + (uint32_t)fr * 7919u;
        ncmd = 0;
        ctx(0x202, 1u << 4); ctx(0x08E, 0xFu);
        int nops = 40 + (int)(rnd() % 160u);
        for (int k = 0; k < nops; k++) {
            const surf_t *x = &s[rnd() % 8u];
            uint32_t ah = (rnd() & 1u) ? 1088u : 1080u;
            uint32_t op = rnd() % 6u;
            if (op <= 1) {             /* write it (CB or DB) and draw */
                if (x->depth) { db_full(x->base, 1, x->pitch, ah, x->tile); ctx(0x08E, 0u); }
                else { db_full(0, 0, 1920u, 1080u, 0u); ctx(0x08E, 0xFu); cb_slot(0, x->base, x->fmt, x->num, x->pitch, ah, x->tile); }
                draw();
            } else if (op <= 3) {      /* read it through a T# in the PS user data, then a draw into a fixed CB */
                uint32_t ud[16] = { 0 };
                uint32_t dfmt = x->depth ? 4u : x->fmt, nfmt = x->depth ? 7u : x->num;
                tshp(ud, x->base, dfmt, nfmt, 1920, (rnd() & 1u) ? 1080u : 1088u, x->pitch, x->depth ? (rnd() & 1u ? 5u : 14u) : x->tile);
                sh(0x00C, ud, 16);
                db_full(0, 0, 1920u, 1080u, 0u); ctx(0x08E, 0xFu); cb_slot(0, 0x1600000000ull, 10, 0, 1920u, 1080u, 13u);
                draw();
            } else if (op == 4) {      /* read it through a T# in compute */
                uint32_t cu[16] = { 0 };
                tshp(cu, x->base, x->depth ? 4u : x->fmt, x->depth ? 7u : x->num, 1920, 1080, x->pitch, x->depth ? 5u : x->tile);
                sh(0x240, cu, 16); dispatch(240, 135, 1, 1);
            } else {                   /* an MRT draw: two colour targets */
                const surf_t *y = &s[rnd() % 8u];
                if (x->depth || y->depth || x == y) continue;
                db_full(0, 0, 1920u, 1080u, 0u); ctx(0x08E, 0xFFu);
                cb_slot(0, x->base, x->fmt, x->num, x->pitch, ah, x->tile);
                cb_slot(1, y->base, y->fmt, y->num, y->pitch, 1088u, y->tile);
                draw();
            }
        }
        frame(f);
        if (walk(f) != PM4_OK) { printf("walk abort %d\n", f->abort); exit(1); }
        dump(f);
    }
    return 0;
}
"""

# A3: CUSA08519-like (the targets of its gvcache / console scans)
F08519_MAIN = r"""
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    RD(cmd, sizeof(cmd));
    const uint64_t VEL = 0x08c2610000ull, Z = 0x08a2710000ull, ALB = 0x08b0000000ull, HIST = 0x08d0000000ull;
    const uint64_t OUTC = 0x08e0000000ull;
    for (int round = 0; round < 2; round++) {
        ncmd = 0;
        /* TAA history of the previous frame read first (T#, allocH 1080), written at the end (allocH 1088) */
        { uint32_t ud[16] = { 0 }; tshp(ud, HIST, 12, 7, 1920, 1080, 1920, 13); sh(0x00C, ud, 16); }
        ctx(0x202, 1u << 4); ctx(0x08E, 0xFu); cb_slot(0, OUTC, 10, 0, 1920u, 1080u, 13u); draw();
        /* G-buffer: 524 MRT draws, albedo + velocity, depth test GEQUAL into Z32F 2048 x 1152 */
        db_full(Z, 1, 2048u, 1152u, 0u);
        ctx(0x08E, 0xFFu);
        cb_slot(0, ALB, 10, 0, 1920u, 1088u, 13u);
        cb_slot(1, VEL, 5, 7, 1920u, 1088u, 14u);
        for (int i = 0; i < 524; i++) draw();
        /* post: TAA reads depth, velocity (its T# says 1080 rows) and the history, writes the new history */
        db_full(0, 0, 1920u, 1080u, 0u);
        ctx(0x08E, 0xFu);
        { uint32_t ud[16] = { 0 }; tshp(ud, VEL, 5, 7, 1920, 1080, 1920, 14); tshp(ud + 8, Z, 4, 7, 1920, 1080, 2048, 0); sh(0x00C, ud, 16); }
        cb_slot(0, HIST, 12, 7, 1920u, 1088u, 13u);
        draw();
        frame(f);
        if (walk(f) != PM4_OK) { printf("walk abort %d\n", f->abort); exit(1); }
        dump(f);
    }
    return 0;
}
"""


def run(name: str, body: str, inc_dir: pathlib.Path = SRC, defines=()) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    for k, v in INC.items():
        (OUT / k).write_text(v, encoding="utf-8")
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    *[f"-D{d}" for d in defines], "-I", str(OUT), "-I", str(inc_dir), "-emit-llvm", "-c", str(src),
                    "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-6000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


def git_show(path: str) -> str:
    repo = os.environ.get("VCFG_GIT_DIR", str(ROOT))
    r = subprocess.run(["git", "-C", repo, "show", f"{BASE}:{path}"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, f"git show {BASE}:{path} in {repo} failed (an export? set VCFG_GIT_DIR): {r.stderr.strip()}"
    return r.stdout


def old_new(name: str, main: str):
    old_dir = OUT / "old"
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "pm4scan.c").write_text(git_show("classic/source/pm4scan.c"), encoding="utf-8")
    (old_dir / "pm4scan.h").write_text(git_show("classic/source/pm4scan.h"), encoding="utf-8")
    old = run(name + "_old", COMMON.replace("@PM4@", str(old_dir / "pm4scan.c").replace("\\", "/")) + main, old_dir)
    new = run(name + "_new", COMMON.replace("@PM4@", "pm4scan.c") + main, defines=("NEWSCAN",))
    return old, new


def frames(out: str):
    """[(F line, [(R fields, X fields or None)])]"""
    res = []
    for line in out.splitlines():
        if line.startswith("F "):
            res.append((line, []))
        elif line.startswith("R "):
            res[-1][1].append([line, None])
        elif line.startswith("X "):
            res[-1][1][-1][1] = [int(v) for v in line.split()[1:]]
    return res


def rfields(r: str) -> list:
    return r.replace("|", " ").split()[1:]


def part_a1() -> None:
    old, new = old_new("eq", EQ_MAIN)
    nx = [x for x in new.splitlines() if not x.startswith("X ")]
    assert old.splitlines() == nx, "rs off: the walk differs from 147eb9b"
    fo = frames(new)
    nr = sum(len(r) for _, r in fo)
    tables = [int(f.split()[5]) for f, _ in fo]
    tso = sum(1 for _, rows in fo for _, x in rows if x[0])
    assert len(fo) == 3 and nr > 6 and max(tables) >= 200 and tso > 0, new[:2000]
    print(f"A1 rs off = {BASE}: {len(fo)} frames, {nr} target rows ({tso} T#-only), tables read {tables} - identical "
          f"(flags without 0x1000), scores identical")


def same_surface(a: list, b: list) -> bool:
    # R fields: base depth fmt num pitch alloch tile ...
    return a[0] == b[0] and a[1] == b[1] and a[2] == b[2] and a[3] == b[3] and a[4] == b[4] and a[6] == b[6]


def part_a2() -> None:
    old, new = old_new("fuzz", FUZZ_MAIN)
    fo, fn_ = frames(old), frames(new)
    assert len(fo) == len(fn_) == 60
    diffs = rows = tso_rows = 0
    for (fl_o, ro), (fl_n, rn) in zip(fo, fn_):
        assert fl_o == fl_n, (fl_o, fl_n)
        assert len(ro) == len(rn)
        for (a, _), (b, x) in zip(ro, rn):
            rows += 1
            tso_rows += x[0]
            fa, fb = rfields(a), rfields(b)
            if fa == fb:
                continue
            # the only allowed difference: the flags field (index 13) without 0x20, everything else equal
            ia = fa[:13] + fa[14:]
            ib = fb[:13] + fb[14:]
            assert ia == ib, f"not only flags differ:\n{a}\n{b}"
            ga, gb = int(fa[13], 16), int(fb[13], 16)
            assert ga == gb | 0x20 and not (gb & 0x20), f"flags {ga:x} -> {gb:x}"
            assert x[0] == 1 and x[1] == 0 and x[2] == 0, f"a row with writes / not T#-only lost ALIASED: {b} {x}"
            writer = [r for r, xx in rn if r != b and same_surface(rfields(r), fb) and (xx[1] + xx[2]) > 0]
            assert writer, f"no written row of the same surface for {b}"
            assert fb[5] != rfields(writer[0])[5], "the writer differs only in the allocation height"
            diffs += 1
    assert diffs >= 3, f"the fuzz did not hit the fixed case ({diffs})"
    print(f"A2 alias fix scope: 60 random frames, {rows} rows ({tso_rows} T#-only): {diffs} rows differ from {BASE}, each "
          f"only by ALIASED missing on a never-written T#-only row whose own surface (another allocH) was written; "
          f"rows, counters, other flags and pm4_rank scores identical")


def part_a3() -> None:
    old, new = old_new("f08519", F08519_MAIN)
    fo, fn_ = frames(old), frames(new)
    seen = {}
    for (fl_o, ro), (fl_n, rn) in zip(fo, fn_):
        assert fl_o == fl_n
        for (a, _), (b, x) in zip(ro, rn):
            base = rfields(a)[0]
            if base in ("8c2610000", "8a2710000"):
                assert a == b and x[0] == 0, f"CUSA08519 target changed:\n{a}\n{b}"
                seen[base] = rfields(b)
            elif a != b:
                assert base == "8d0000000" and int(rfields(a)[13], 16) & 0x20 and not int(rfields(b)[13], 16) & 0x20, (a, b)
                seen["hist"] = 1
    v, z = seen["8c2610000"], seen["8a2710000"]
    assert v[2] == "5" and v[3] == "7" and v[5] == "1088" and v[9] == "524" and v[9 + 1] == "524", v
    assert z[1] == "1" and z[4] == "2048" and z[5] == "1152", z
    assert "hist" in seen
    print(f"A3 CUSA08519-like frame: velocity 08c2610000 (16_16 FLOAT allocH 1088, {v[9]} draws, flags {v[13]}, score "
          f"{v[17]}) and depth 08a2710000 (Z32F 2048x1152, score {z[17]}) identical to {BASE}; only the TAA history "
          f"RGBA16F row (read before its write) loses the false ALIASED - not a 16_16 velocity candidate")


# ---------------------------------------------------------------------------------------------------------- B
def fn(name: str) -> str:
    m = re.search(r"^(?:static\s+)?[^\n(]+\b" + name + r"\([^)]*\)\n\{", GV, re.M)
    assert m, f"{name} not in gv.c"
    pos = GV.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (GV[end] == "{") - (GV[end] == "}")
        end += 1
    return GV[m.start():end] + "\n"


FLAGS_HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
extern int printf(const char *, ...);
extern int _snprintf(char *, size_t, const char *, ...);
#define snprintf _snprintf
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern char *strstr(const char *, const char *);
extern char *strcpy(char *, const char *);
extern size_t strlen(const char *);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#include "gvwide.h"
#define GV_DIR "/data/bb_probe"
#define GV_PROF_DIR GV_DIR "/profiles"
#define MV_MAX 2
#define klog printf
typedef struct { int dummy; } FILE;
static FILE *fopen(const char *p, const char *m) { (void)p; (void)m; return 0; }
static size_t fread(void *b, size_t a, size_t n, FILE *f) { (void)b; (void)a; (void)n; (void)f; return 0; }
static int fclose(FILE *f) { (void)f; return 0; }
static char g_title[16] = "CUSA13323", g_appver[8] = "02.19";
static uint64_t g_mv_pin[MV_MAX]; static int g_mv_npin = 0;
static int g_mv_pin_hint = 0;
static int g_probe_diag, g_mvfg, g_zfg, g_gvwide, g_gvwide_fg, g_mvsearch;
static int g_gvscan, g_scan_mbs = 1; static uint32_t g_scan_min = 8u, g_scan_cpu_ms = 3000u;   /* gv_scan (work-scan) */
static gvw_cfg_t g_gvwc;
/* in-memory flag files */
static const char *fl_name[5]; static const char *fl_text[5];   /* [4]: gv_scan (work-scan) */
static int sceKernelOpen(const char *p, int a, int b)
{
    (void)a; (void)b;
    for (int i = 0; i < 5; i++) if (fl_name[i] && !strcmp(fl_name[i], p)) return 10 + i;
    return -1;
}
static long sceKernelRead(int fd, void *b, size_t n)
{
    const char *t = fl_text[fd - 10];
    size_t k = strlen(t);
    if (k > n) k = n;
    memcpy(b, t, k);
    return (long)k;
}
static int sceKernelClose(int fd) { (void)fd; return 0; }
static void gv_read_title(void) {}
static int gv_same_title(const char *a, const char *b)   /* a regional family: CUSA13323 ~ CUSA13324 */
{
    if (!strcmp(a, b)) return 1;
    return (!strcmp(a, "CUSA13323") && !strcmp(b, "CUSA13324")) || (!strcmp(a, "CUSA13324") && !strcmp(b, "CUSA13323"));
}
#include "gvwide.c"
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
"""

FLAGS_MAIN = r"""
static void files(const char *mvfg, const char *wide, const char *zfg, const char *probe)
{
    fl_name[0] = mvfg ? GV_DIR "/mv_fg" : 0; fl_text[0] = mvfg;
    fl_name[1] = wide ? GV_DIR "/gv_wide" : 0; fl_text[1] = wide;
    fl_name[2] = zfg ? GV_DIR "/depth_fg" : 0; fl_text[2] = zfg;
    fl_name[3] = probe ? GV_DIR "/depth_probe" : 0; fl_text[3] = probe;
    fl_name[4] = 0; fl_text[4] = 0;
    g_mv_npin = 0; g_mv_pin_hint = 0;
    g_probe_diag = g_mvfg = g_zfg = g_gvwide = g_gvwide_fg = g_mvsearch = 0;
    memset(&g_gvwc, 0, sizeof(g_gvwc));
}
static void expect(const char *what, const char *title, int armed, int mvfg, int wide, int wide_fg, int search)
{
    strcpy(g_title, title);
    int a = probe_decide();
    printf("  %-44s %s: armed %d mv_fg %d gv_wide %d wide_fg %d search %d pins %d%s\n", what, title, a, g_mvfg, g_gvwide,
           g_gvwide_fg, g_mvsearch, g_mv_npin, g_mv_pin_hint ? " (hint)" : "");
    ASSERT(a == armed && g_mvfg == mvfg && g_gvwide == wide && g_gvwide_fg == wide_fg && g_mvsearch == search);
    ASSERT(g_mvsearch == g_gvwide);
}
int main(void)
{
    const char *REL = "CUSA08519 mv=08c2610000\nCUSA13323\nCUSA10249\n";   /* the console mv_fg of the netpool runs */
    files(REL, 0, REL, 0);
    expect("release mv_fg (pin on 08519's line)", "CUSA08519", 1, 1, 0, 0, 0);
    files(REL, 0, REL, 0);
    expect("release mv_fg", "CUSA13323", 1, 1, 1, 1, 1);
    files(REL, 0, REL, 0);
    expect("release mv_fg", "CUSA10249", 1, 1, 1, 1, 1);
    files(REL, 0, REL, 0);
    expect("release mv_fg, family member (13324 of 13323)", "CUSA13324", 1, 1, 1, 1, 1);
    files("CUSA13323 mv=1524c80000\n", 0, 0, 0);
    expect("own pin on the title's line", "CUSA13323", 1, 1, 0, 0, 0);
    files("CUSA13323\nmv=1524c80000\n", 0, 0, 0);
    expect("pin on a line without a title", "CUSA13323", 1, 1, 0, 0, 0);
    files("CUSA13324 mv=1524c80000\n", 0, 0, 0);
    expect("pin of a family member only (hint)", "CUSA13323", 1, 1, 1, 1, 1);
    files("CUSA13323 mv=zz\n", 0, 0, 0);
    expect("broken mv= is no pin", "CUSA13323", 1, 1, 1, 1, 1);
    files("CUSA13323 mv=0\n", 0, 0, 0);
    expect("mv=0 is no pin", "CUSA13323", 1, 1, 1, 1, 1);
    files("*\n", 0, 0, 0);
    expect("'*' without pin", "CUSA05571", 1, 1, 1, 1, 1);
    files("* mv=1524c80000\n", 0, 0, 0);
    expect("'*' with a pin", "CUSA05571", 1, 1, 0, 0, 0);
    files("CUSA08519 mv=08c2610000\n", "CUSA08519\n", 0, 0);
    expect("pinned, but listed in gv_wide", "CUSA08519", 1, 1, 1, 1, 1);
    files("CUSA13323\n", "CUSA13323 diag\n", 0, 0);
    expect("gv_wide 'diag': log only (147eb9b meaning)", "CUSA13323", 1, 1, 1, 0, 1);
    files("CUSA13323\n", "CUSA05571 diag walk=20\nCUSA13323\n", 0, 0);
    expect("gv_wide per-line tokens (NP10 file)", "CUSA13323", 1, 1, 1, 1, 1);
    files(0, "CUSA13323\n", 0, 0);
    expect("gv_wide only (as before)", "CUSA13323", 1, 1, 1, 1, 1);
    files(0, 0, "CUSA05571\n", 0);
    expect("depth_fg only: no search", "CUSA05571", 1, 0, 0, 0, 0);
    files(0, 0, 0, "CUSA05571\n");
    expect("depth_probe only: no search", "CUSA05571", 1, 0, 0, 0, 0);
    files("CUSA13323\n", 0, 0, 0);
    expect("mv_fg of another title", "CUSA05571", 0, 0, 0, 0, 0);
    files(0, 0, 0, 0);
    expect("no files", "CUSA13323", 0, 0, 0, 0, 0);
    printf("B ok\n");
    return 0;
}
"""


def probe_decide() -> str:
    body = GV[GV.index("int gv_probe_load(void *(*alloc)(size_t, size_t, int))\n{"):]
    body = body[:body.index("\n}\n") + 3]
    s = body.index("    gv_read_title();")
    e = body.index("    g_gv_alloc = alloc;")
    return ("static int probe_decide(void)\n{\n" + body[s:e] + "    return 1;\n}\n")


def part_b() -> None:
    src = (FLAGS_HARNESS + fn("list_has_title") + fn("mvfg_own_pin") + fn("mvw_title_match") + fn("mvw_profile_load") + fn("scan_load") +
           fn("mvw_load") + probe_decide() + FLAGS_MAIN)
    out = run("flags", src)
    lines = [x for x in out.splitlines() if x.startswith("  ") and ": armed" in x]
    print("B flag files -> search:")
    print("\n".join(lines))
    assert out.strip().endswith("B ok")


# ---------------------------------------------------------------------------------------------------------- C
def part_c() -> None:
    fb = GV[GV.index("static void frame_begin(void)"):GV.index("static void cs_now(")]
    assert fb.count("pm4_resume_arm(") == 1 and "if (R.mode == PM4_FULL && g_probe && g_mvsearch) pm4_resume_arm(&R.rs, &R.pf);" in fb
    assert "R.pf.rs_on = 0;" in fb and fb.index("R.pf.rs_on = 0;") < fb.index("pm4_resume_arm(")
    assert GV.count("pm4_resume_step(") == 1
    assert "if (R.mode == PM4_FULL && g_probe && g_mvsearch) publish = pm4_resume_step(&R.rs, &R.pf, &g_scan);" in GV
    assert "else { memcpy(&g_scan, &R.pf, sizeof(g_scan)); memset(&R.rs, 0, sizeof(R.rs)); }" in GV
    # R.rs is written only by pm4_resume_step / that memset (and the memset of R): wait / active stay 0 without search
    writes = re.findall(r"R\.rs\.[a-z_]+\s*(?:=|\+\+|--|\+=|-=)(?!=)|R\.rs\.wait--", GV)
    assert writes == ["R.rs.wait--"], writes
    assert "if (scan && R.rs.wait) { R.rs.wait--; scan = 0; }" in fb
    assert len(re.findall(r"g_mvsearch\s*=[^=]", GV)) == 2 and "g_mvsearch = wide;" in GV   # the static init + the decision
    # no gvdiag collector left (code, .bss, tokens beyond 'diag' itself)
    for f in ("gv.c", "pm4scan.c", "pm4scan.h", "gvwide.c", "gvwide.h"):
        t = (SRC / f).read_text(encoding="utf-8")
        bad = re.findall(r"pm4_diag_t|pm4d_|\bdg\b|g_gvd|GVD|gvd_|walk_diag|tables_skipped|PM4_SEEN_TBL", t)
        assert not bad, (f, bad[:5])
    h = (SRC / "pm4scan.h").read_text(encoding="utf-8")
    assert "uint64_t seen_tbl[256];" in h
    gw = (SRC / "gvwide.c").read_text(encoding="utf-8")
    assert 'c->diag = 1' in gw or "c->diag" in gw, "'diag' still parsed"
    # work-notify: 511 stays the default; 63 only with budget_fine (gv_scan titles)
    assert "(f->packets & (f->budget_fine ? 63u : 511u)) == 0" in (SRC / "pm4scan.c").read_text(encoding="utf-8")
    sd = GV[GV.index("static void probe_start_dump(uint64_t now)"):]
    sd = sd[:sd.index("    sceKernelMkdir(PD_DIR, 0777);")]
    base_gv = git_show("classic/source/gv.c")
    bd = base_gv[base_gv.index("static void probe_start_dump(uint64_t now)"):]
    bd = bd[:bd.index("    sceKernelMkdir(PD_DIR, 0777);")]
    assert sd == bd, "probe_start_dump as in 147eb9b"
    print("C static: resumable walk only with g_mvsearch (arm + step), R.rs untouched otherwise (147eb9b path: one "
          "frame, memcpy), g_mvsearch = the search decision; no gvdiag collector / seen table 2048 / walk_diag / dump "
          "changes; 'diag' parsed with the 147eb9b meaning")


def main() -> None:
    part_a1()
    part_a2()
    part_a3()
    part_b()
    part_c()
    print("test_gv_prod: all checks passed")


if __name__ == "__main__":
    main()
