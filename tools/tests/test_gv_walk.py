#!/usr/bin/env python3
"""gvwalk: resumable scan walk, writer-unknown eligibility of the gv_wide gate, '+ndc' decode, gvcache with the decode,
per-line tokens of the gv_wide flag file (NP10 CUSA13323: the flip walk stopped at its budget after ~400 of ~2000 draws,
the velocity target was seen only through a T#, its writer never; see REPORT_GVWALK.txt).

A. pm4scan.c on the host (synthetic frame: 8 passes x 20 draws, one descriptor table per draw, the velocity target
   written in pass 3 and read late, a T#-only full-res 16_16 FLOAT surface read late):
   A1 budget hit: the first piece stops with PM4_ABORT_TIME, the cursor is kept (pm4_resume_step 0)
   A2 resume: later pieces walk 'writes only' up to the cursor (no tables read there), then normally; pieces are
      contiguous (next first event = last event + 1), each piece within ~ its budget; the end of the frame = DONE,
      coverage = all draws; the merged table equals one unlimited walk (rows, flags, draws, samp_* counts, T#-only rows)
   A3 a pass at the cursor with fewer draws in a later frame: resumed at the next pass (no restart)
   A4 structure change (another target set at the cursor's pass): restart (scan starts over), at most PM4_RS_RESTARTS,
      then the partial result is published (CHANGED); a frame that ends before the cursor counts as a change
   A5 no progress (the budget spent before the cursor): STUCK, the partial result is published
   A6 alias fix: a T#-only row written by its own surface under another allocation height (1080 / 1088) is not
      ALIASED; another surface over its memory still makes it ALIASED
B. gvwide.c: gvw_unknown_ok, '+ndc' (x * .5W, -y * .5H), gvw_tokens per line (NP10 flag file)
C. gv.c glue on the host (mv_collect, mvfg_pick, the gv_wide block, the gvcache block, as in test_gvcache):
   C1 writer unknown + sampled late + display size -> canvas check (decode hypotheses) when no known writer >= 90
   C2 not late / not display size -> refused; a candidate seen only in a menu-size frame (< GVW_GAME_DRAWS draws) is
      not picked; C3 rate limit (30 s between new addresses, 4 per session)
   C4 a known writer >= 90 wins; C5 the writer found later: scored normally (known writer)
   C7 gv_wide: ALIASED is the latest game-size scan's, not sticky; a small frame does not set it
   C6 gvcache round trip of the decode: confirmed decode stored ('dec ... dn ...'), next launch seeded with it, kept by
      later scans, seeded failure counted (2 in a row drop the file); without gv_wide the decode entry is not seeded
R. round 2 (NP11) measurements: R1 the same resumable scan of a frame whose early pass count changes every other frame,
   with the pm4scan.c of round 1 (strict pass number: restarts, partial) and now (tolerant resync: complete, the
   velocity writer found); R2 mem_ok of round 1 and now on a model frame (garbage user-data pointers): system queries.
S. round 2 canvas (canvas_live.h, test_canvas_runtime harness): an unconfirmed target runs in the shadow (net order +
   gmv_clear / gmv_splat(_w) / gmv_resolve + retain_b (no second box8, f4x), no gather), the check still runs; 120 moving frames
   without a good check fail the decode (quiet frames do not reset); a trusted one uses the mv order as before.
C8-C11 round 2: give-up after the last decode + gvcache 'vfails', notes for gvw-<CUSA>.txt; gv_mvfg_trusted; 'late'
   / writer from complete game scans only; gvcache depth 'fails' reset on a confirmation without a seed.
D. gv.c static glue: resume only on scan-only frames of a title whose vectors are searched (g_mvsearch, gvprod),
   published with g_scan_rs,
   walk lines in probe_scan.
"""
import importlib.util
import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "gv_walk"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


DIAG = load("test_gv_prod")      # fake string.h / stdio.h for the pm4scan harness
GVC = load("test_gvcache")       # gv.c host harness with the in-memory file system


def run(name: str, body: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    for k, v in DIAG.INC.items():
        (OUT / k).write_text(v, encoding="utf-8")
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    inc = ["-I", str(OUT)] if name.startswith("pm4") else []
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", *inc,
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-8000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


# ---------------------------------------------------------------------------------------------------------------
PM4 = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "pm4scan.c"
extern void exit(int);
extern void *calloc(size_t, size_t);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t clk = 1000;
static uint32_t cost = 10;        /* a readable() check costs 10 us (memory queries dominate the real walk) */
static uint32_t nread = 0;
static struct { const char *p; size_t n; } rd[16]; static int nrd = 0;
static void RD(const void *p, size_t n) { rd[nrd].p = (const char *)p; rd[nrd].n = n; nrd++; }
static int host_readable(const void *p, size_t n, void *u)
{
    (void)u; clk += cost; nread++;
    const char *c = (const char *)p;
    for (int i = 0; i < nrd; i++) if (c >= rd[i].p && c + n <= rd[i].p + rd[i].n) return 1;
    return 0;
}
static uint64_t host_clock(void *u) { (void)u; return clk++; }
static uint32_t cmd[1 << 16]; static uint32_t ncmd;
static void sh(uint32_t off, const uint32_t *v, uint32_t n)
{
    cmd[ncmd++] = PKT3(0x76, n); cmd[ncmd++] = off;
    for (uint32_t i = 0; i < n; i++) cmd[ncmd++] = v[i];
}
static void ctx(uint32_t off, uint32_t v) { cmd[ncmd++] = PKT3(0x69, 1); cmd[ncmd++] = off; cmd[ncmd++] = v; }
static void draw(void) { cmd[ncmd++] = PKT3(0x2D, 1); cmd[ncmd++] = 3; cmd[ncmd++] = 2; }
static void nop(void) { cmd[ncmd++] = PKT3(0x10, 0); cmd[ncmd++] = 0; }
static void ptr2(uint32_t *ud, const void *p) { uint64_t a = (uint64_t)(uintptr_t)p; ud[0] = (uint32_t)a; ud[1] = (uint32_t)(a >> 32); }
static void tsh(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h, uint32_t tile)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8); t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14); t[3] = (tile << 20) | (9u << 28); t[4] = (w - 1u) << 13;
}
static void bind_cb(uint64_t base, uint32_t fmt, uint32_t num, uint32_t ah)
{
    ctx(0x202, 1u << 4); ctx(0x08E, 0xFu);
    ctx(0x318, (uint32_t)(base >> 8)); ctx(0x319, 1920u / 8u - 1u); ctx(0x31A, 1920u * ah / 64u - 1u);
    ctx(0x31C, (fmt << 2) | (num << 8)); ctx(0x31D, 14u);
}
static void bind_db(uint64_t base, int on)
{
    ctx(0x010, on ? 3u : 0u); ctx(0x014, (uint32_t)(base >> 8)); ctx(0x016, (1920u / 8u - 1u) | ((1080u / 8u - 1u) << 11));
    ctx(0x200, on ? (2u | 4u | (6u << 4)) : 0u);
}
static const uint64_t VEL = 0x1524c80000ull, XS = 0x1526510000ull, Z = 0x1504a08000ull;
#define NP 8
#define ND 20
static uint32_t tbls[NP * ND * 16];
/* variant 0: the frame. short_pass / short_n: that pass has short_n draws. other_pass: passes from it on bind other
   targets (another scene). npass: passes in the frame (a shorter frame = menu) */
static int g_extra = 0;   /* round 2: an extra early pass (CUSA13323 NP11: passes 5-7 vs 5-5 between frames) */
static void build(int short_pass, uint32_t short_n, int other_pass, int npass)
{
    ncmd = 0;
    memset(tbls, 0, sizeof(tbls));
    uint32_t ti = 0;
    for (int p = 0; p < npass; p++) {
        if (p == 1 && g_extra) {               /* 3 draws into a target of its own, no tables */
            bind_db(Z, 0); bind_cb(0x1680000000ull, 12, 7, 1080);
            for (int d = 0; d < 3; d++) { uint32_t ud[2] = { 0, 0 }; sh(0x00C, ud, 2); draw(); }
        }
        uint64_t tgt = 0x1600000000ull + ((uint64_t)p << 26);
        if (other_pass >= 0 && p >= other_pass) tgt += 0x0100000000ull;
        if (p == 3) { bind_db(Z, 1); bind_cb(VEL, 5, 7, 1088); }            /* the velocity target, depth test on */
        else { bind_db(Z, p == 0); bind_cb(tgt, 12, 7, 1080); }
        uint32_t nd = p == short_pass ? short_n : ND;
        for (uint32_t d = 0; d < nd; d++) {
            uint32_t *t = &tbls[ti++ * 16];
            if (p >= 5) {                       /* late readers: the velocity and a surface nobody writes (T#-only) */
                tsh(t, (d & 1) ? VEL : XS, 5, 7, 1920, 1080, 14);
            } else if (p > 0) tsh(t, 0x1600000000ull + ((uint64_t)(p - 1) << 26), 12, 7, 1920, 1080, 14);
            uint32_t ud[2]; ptr2(ud, t); sh(0x00C, ud, 2);
            for (int k = 0; k < 9; k++) nop();
            draw();
        }
    }
}
static void frame(pm4_frame_t *f, uint32_t budget)
{
    f->mode = PM4_FULL; f->trk_on = 0; f->rs_on = 0;
    f->readable = host_readable; f->clock = host_clock; f->budget_us = budget; f->max_dwords = 1u << 24;
}
static int walk(pm4_frame_t *f)
{
    pm4_frame_begin(f);
    pm4_call_begin(f);
    return pm4_walk_entry(f, cmd, ncmd, 0);
}
static const pm4_rt_t *row(const pm4_frame_t *f, uint64_t base, uint32_t fmt)
{
    for (uint32_t i = 0; i < f->nrt; i++) if (f->rt[i].base == base && f->rt[i].d.fmt == fmt) return &f->rt[i];
    return 0;
}
static void same_table(const pm4_frame_t *a, const pm4_frame_t *b)
{
    ASSERT(a->nrt == b->nrt && a->draws == b->draws && a->dispatches == b->dispatches && a->passes == b->passes);
    for (uint32_t i = 0; i < a->nrt; i++) {
        const pm4_rt_t *x = &a->rt[i], *y = 0;
        for (uint32_t j = 0; j < b->nrt; j++)
            if (b->rt[j].base == x->base && pm4_desc_eq(&b->rt[j].d, &x->d)) y = &b->rt[j];
        if (!y) { printf("row %llx missing\n", (unsigned long long)x->base); exit(1); }
        if (x->draws != y->draws || x->zdraws != y->zdraws || x->wdraws != y->wdraws || x->flags != y->flags ||
            x->samp_ps != y->samp_ps || x->samp_cs != y->samp_cs || x->samp_draw != y->samp_draw ||
            x->samp_last != y->samp_last || x->first_draw != y->first_draw || x->last_draw != y->last_draw ||
            x->w != y->w || x->h != y->h) {
            printf("row %llx: draws %u/%u zdraws %u/%u wdraws %u/%u flags %x/%x samp ps %u/%u cs %u/%u first@ %u/%u "
                   "last@ %u/%u first %u/%u last %u/%u %ux%u/%ux%u\n", (unsigned long long)x->base, x->draws, y->draws,
                   x->zdraws, y->zdraws, x->wdraws, y->wdraws, x->flags, y->flags, x->samp_ps, y->samp_ps, x->samp_cs,
                   y->samp_cs, x->samp_draw, y->samp_draw, x->samp_last, y->samp_last, x->first_draw, y->first_draw,
                   x->last_draw, y->last_draw, x->w, x->h, y->w, y->h);
            exit(1);
        }
    }
}
/* a resumable scan as gv.c runs it: frames skipped while rs.wait; the frame each piece walks comes from mk(k) */
typedef void (*mk_fn)(int piece);
static int scan(pm4_resume_t *rs, pm4_frame_t *f, pm4_frame_t *acc, uint32_t budget, mk_fn mk, int max_frames)
{
    int piece = 0;
    for (int fr = 0; fr < max_frames; fr++) {
        if (rs->wait) { rs->wait--; continue; }
        mk(piece++);
        frame(f, budget);
        pm4_resume_arm(rs, f);
        walk(f);
        if (pm4_resume_step(rs, f, acc)) return piece;
    }
    return -1;
}
static void mk_same(int k) { (void)k; build(-1, 0, -1, NP); }
static uint32_t g_short_pass = 0;
static void mk_short(int k) { if (k == 0) build(-1, 0, -1, NP); else build((int)g_short_pass, 2, -1, NP); }
static int g_change = 0;
/* odd pieces up to g_change: another scene from pass 1 on (every resume after it finds another target set) */
static void mk_change(int k) { if ((k & 1) && k <= g_change) build(-1, 0, 1, NP); else build(-1, 0, -1, NP); }
static void mk_menu(int k) { if (k == 0) build(-1, 0, -1, NP); else build(-1, 0, -1, 2); }
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *ref = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *acc = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_resume_t rs;
    RD(cmd, sizeof(cmd)); RD(tbls, sizeof(tbls));

    /* the reference: one walk of the whole frame without a budget */
    build(-1, 0, -1, NP);
    frame(ref, 0);
    ASSERT(walk(ref) == PM4_OK && ref->draws == NP * ND && ref->tables_read == NP * ND);
    const pm4_rt_t *v = row(ref, VEL, 5), *x = row(ref, XS, 5);
    ASSERT(v && (v->flags & PM4RT_SAMPLED) && !(v->flags & PM4RT_TSONLY) && v->wdraws == ND && v->samp_last * 2u > ref->draws);
    ASSERT(x && (x->flags & PM4RT_TSONLY) && x->wdraws == 0 && x->draws == 20 && x->samp_last * 2u > ref->draws);
    uint32_t full_us = ref->us, budget = full_us / 4u;

    /* A1 + A2: budget hit, resume, coverage complete, merged = the whole-frame walk */
    memset(&rs, 0, sizeof(rs));
    build(-1, 0, -1, NP);
    frame(f, budget); pm4_resume_arm(&rs, f);
    ASSERT(f->rs_on == 0);
    ASSERT(walk(f) == PM4_ABORT_TIME && f->draws < ref->draws);
    uint32_t d1 = f->draws;
    ASSERT(pm4_resume_step(&rs, f, acc) == 0 && rs.active && rs.pieces == 1 && rs.wait == PM4_RS_GAP);
    printf("A1 budget hit: %u of %u draws in %u us (budget %u of %u us for the frame): kept, cursor pass %u + %u events\n",
           d1, ref->draws, f->us, budget, full_us, rs.pass, rs.off);
    int frames = 1, pieces = 1;
    while (1) {
        frames++;
        if (rs.wait) { rs.wait--; continue; }
        build(-1, 0, -1, NP);
        frame(f, budget); pm4_resume_arm(&rs, f);
        ASSERT(f->rs_on == 1);
        uint32_t r0 = nread;
        walk(f);
        pieces++;
        ASSERT(!f->rs_skip && !f->rs_mismatch);
        /* writes only before the cursor: the tables read are exactly those of the fully walked draws */
        ASSERT(f->tables_read == f->draws - f->rs_d0);
        ASSERT(nread - r0 <= 2u * (f->draws - f->rs_d0) + 2u);
        ASSERT(f->us < 2u * budget);
        int done = pm4_resume_step(&rs, f, acc);
        const pm4_piece_t *k = &rs.piece[rs.npiece - 1u], *k0 = &rs.piece[rs.npiece - 2u];
        ASSERT(k->ev0 == k0->ev1 + 1u && k->d0 == k0->d1);
        if (done) break;
        ASSERT(frames < 60);
    }
    ASSERT(rs.result == PM4_RS_DONE && !rs.active && rs.covered == ref->draws && rs.total == ref->draws && rs.npiece == (uint32_t)pieces);
    ASSERT(acc->abort == 0 && acc->tables_read == ref->tables_read && pieces >= 3);
    same_table(ref, acc);
    printf("A2 resumed: %d pieces over %d frames (gap %u), contiguous, coverage %u/%u draws, merged table == whole-frame walk "
           "(%u rows: T#-only row, sampled-late velocity, samp counts)\n", pieces, frames, PM4_RS_GAP, rs.covered,
           ref->draws, acc->nrt);

    /* A3: the cursor's pass has fewer draws in a later frame: resumed at the next pass */
    memset(&rs, 0, sizeof(rs));
    build(-1, 0, -1, NP);
    frame(f, budget); pm4_resume_arm(&rs, f); walk(f);
    ASSERT(pm4_resume_step(&rs, f, acc) == 0);
    g_short_pass = rs.pass - 1u;                 /* f->passes counts from 1: pass index p = passes - 1 */
    ASSERT(rs.pass >= 1u && rs.off > 1u && rs.off < ND);
    rs.wait = 0;
    build((int)g_short_pass, 1, -1, NP);
    frame(f, budget); pm4_resume_arm(&rs, f); walk(f);
    ASSERT(!f->rs_mismatch && !f->rs_skip && f->rs_ev0 == f->rs_d0 + 1u);
    ASSERT(f->rt[0].base != 0);
    {   /* resumed at the first draw of the next pass: event = draws before it + 1 (no dispatches) */
        uint32_t first_of_next = 0;
        for (uint32_t p = 0; p <= g_short_pass; p++) first_of_next += p == g_short_pass ? 1u : ND;
        ASSERT(f->rs_d0 == first_of_next);
    }
    printf("A3 the cursor's pass %u had 1 draw in the next frame (cursor at +%u): resumed at the next pass, no restart\n",
           rs.pass, rs.off);

    /* A4: structure change -> restart (start over), after PM4_RS_RESTARTS the partial result (CHANGED) */
    memset(&rs, 0, sizeof(rs));
    g_change = 1;
    int n = scan(&rs, f, acc, budget, mk_change, 200);
    ASSERT(n > 0 && rs.result == PM4_RS_DONE && rs.restarts == 1 && rs.covered == ref->draws);
    same_table(ref, acc);
    printf("A4a one changed frame: restart 1, then complete from the frame start (%d pieces), table == whole-frame walk\n", n);
    memset(&rs, 0, sizeof(rs));
    g_change = 1000;
    n = scan(&rs, f, acc, budget, mk_change, 200);
    ASSERT(n == 2 * ((int)PM4_RS_RESTARTS + 1) && rs.result == PM4_RS_CHANGED && rs.restarts == PM4_RS_RESTARTS);
    ASSERT(acc->abort == PM4_ABORT_TIME && acc->draws < ref->draws);   /* the first piece of the last start */
    printf("A4b changed at every resume: %u restarts, then the partial result (CHANGED, abort 1, %d pieces)\n", rs.restarts, n);
    memset(&rs, 0, sizeof(rs));
    n = scan(&rs, f, acc, budget, mk_menu, 200);
    ASSERT(n == 3 && rs.result == PM4_RS_ONE && rs.restarts == 1 && acc->abort == 0 && acc->draws == 2u * ND);
    printf("A4c a frame that ends before the cursor (menu): a change, restart, the menu frame walked whole (ONE)\n");
    /* new scan after a published one: restarts start at 0 */
    n = scan(&rs, f, acc, budget, mk_same, 200);
    ASSERT(rs.result == PM4_RS_DONE && rs.restarts == 0);

    /* A5: no progress: the budget is spent before the cursor */
    memset(&rs, 0, sizeof(rs));
    build(-1, 0, -1, NP);
    frame(f, budget); pm4_resume_arm(&rs, f); walk(f);
    ASSERT(pm4_resume_step(&rs, f, acc) == 0);
    frame(f, budget); pm4_resume_arm(&rs, f); walk(f);
    ASSERT(pm4_resume_step(&rs, f, acc) == 0);                                   /* the cursor is past packet 512 */
    ASSERT(rs.active && rs.npiece == 2);
    rs.wait = 0;
    frame(f, 1); pm4_resume_arm(&rs, f);
    ASSERT(walk(f) == PM4_ABORT_TIME && f->rs_skip && f->packets == 512u);
    ASSERT(pm4_resume_step(&rs, f, acc) == 1 && rs.result == PM4_RS_STUCK && !rs.active);
    ASSERT(acc->abort == PM4_ABORT_TIME && acc->draws < ref->draws && acc->draws > d1);   /* the 2 pieces merged */
    printf("A5 budget spent before the cursor: STUCK, the merged partial result of the earlier pieces is published\n");

    /* A6: alias fix */
    ncmd = 0;
    {
        static uint32_t t1[16];
        RD(t1, sizeof(t1));
        const uint64_t Y = 0x1700000000ull;
        bind_db(Z, 1); bind_cb(0x1600000000ull, 12, 7, 1080);
        tsh(t1, Y, 5, 7, 1920, 1080, 14);
        { uint32_t ud[2]; ptr2(ud, t1); sh(0x00C, ud, 2); draw(); }     /* Y seen through a T#: T#-only row (allocH 1080) */
        { uint32_t ud[2] = { 0, 0 }; sh(0x00C, ud, 2); }
        bind_cb(Y, 5, 7, 1088); draw();                                    /* its writer, allocH 1088 */
        frame(f, 0); walk(f);
        const pm4_rt_t *ty = 0;
        for (uint32_t i = 0; i < f->nrt; i++) if (f->rt[i].base == Y && (f->rt[i].flags & PM4RT_TSONLY)) ty = &f->rt[i];
        ASSERT(ty && !(ty->flags & PM4RT_ALIASED) && ty->samp_last == 2u);
        bind_cb(Y + 0x10000ull, 12, 7, 1080); draw();                      /* another surface over its memory */
        frame(f, 0); walk(f);
        ty = 0;
        for (uint32_t i = 0; i < f->nrt; i++) if (f->rt[i].base == Y && (f->rt[i].flags & PM4RT_TSONLY)) ty = &f->rt[i];
        ASSERT(ty && (ty->flags & PM4RT_ALIASED));
    }
    printf("A6 alias: a T#-only row written as the same surface (allocH 1080 vs 1088) is not ALIASED; another surface over "
           "it is\n");
    return 0;
}
"""

# ---------------------------------------------------------------------------------------------------------------
UNIT = r"""
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void exit(int);
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern size_t strlen(const char *);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#include "gvwide.c"
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
static int near(float a, float b) { float d = a - b; return d < 1e-3f && d > -1e-3f; }
static const char *me = "CUSA13323";
static int match(const char *t, uint32_t len, void *u)
{
    (void)u;
    if (len == 1 && t[0] == '*') return 1;
    if (len == 9 && !strncmp(t, me, 9)) return 1;
    return len == 9 && !strncmp(t, "CUSA99998", 9);    /* a member of the family */
}
int main(void)
{
    /* writer unknown */
    ASSERT(gvw_unknown_ok(5, 7, 1920, 1080, 0x1100u, 1, 1920, 1080) == GVW_OK);
    ASSERT(gvw_unknown_ok(5, 0, 1920, 1080, 0x1100u, 1, 1920, 1080) == GVW_OK);        /* UNORM: decodable */
    ASSERT(gvw_unknown_ok(5, 1, 1920, 1080, 0x1100u, 1, 1920, 1080) == GVW_OK);        /* SNORM */
    ASSERT(gvw_unknown_ok(5, 7, 1920, 1080, 0x1100u, 0, 1920, 1080) == GVW_WRITER);    /* not sampled late */
    ASSERT(gvw_unknown_ok(5, 7, 1920, 1080, 0x1000u, 1, 1920, 1080) == GVW_WRITER);    /* not sampled */
    ASSERT(gvw_unknown_ok(5, 7, 960, 540, 0x1100u, 1, 1920, 1080) == GVW_WRITER);      /* not display size */
    ASSERT(gvw_unknown_ok(5, 7, 1920, 1080, 0x1120u, 1, 1920, 1080) == GVW_FLAGS);     /* aliased */
    ASSERT(gvw_unknown_ok(5, 4, 1920, 1080, 0x1100u, 1, 1920, 1080) == GVW_NUM);       /* UINT */
    ASSERT(gvw_unknown_ok(12, 7, 1920, 1080, 0x1100u, 1, 1920, 1080) == GVW_FMT);
    ASSERT(!strncmp(gvw_reason(GVW_WRITER), "writer unknown", 14));
    /* +ndc */
    gvw_cfg_t c; memset(&c, 0, sizeof(c));
    gvw_dec_t h[GVW_MAXH];
    int n = gvw_hyps(&c, 5, 7, 1920, 1920, 1080, h, GVW_MAXH);
    ASSERT(n == 6 && !strcmp(h[4].name, "-ndc") && near(h[4].ax, -960) && near(h[4].ay, -540));
    ASSERT(!strcmp(h[5].name, "+ndc") && near(h[5].ax, 960) && near(h[5].ay, -540) && h[5].bx == 0 && h[5].by == 0);
    /* a raw NDC velocity (+0.01, -0.02) with y up: +ndc -> +9.6 px right, +10.8 px down (display px) */
    ASSERT(near(h[5].ax * .01f + h[5].bx, 9.6f) && near(h[5].ay * -.02f + h[5].by, 10.8f));
    /* tokens per line: NP10 file */
    const char *np10 = "CUSA05571 diag walk=20\nCUSA13323\n";
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, np10, match, 0) == 0 && !c.diag && !c.walk_ms);
    me = "CUSA05571";
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, np10, match, 0) == 2 && c.diag && c.walk_ms == 20);
    me = "CUSA13323";
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, "CUSA13323 diag walk=150\r\n", match, 0) == 2 && c.diag && c.walk_ms == 40);   /* walk=150: 40 ms (no diag budget) */
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, "CUSA05571,CUSA13323 walk=30", match, 0) == 1 && c.walk_ms == 30);   /* a line of both */
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, "diag\nCUSA13323\n", match, 0) == 1 && c.diag);                   /* a line without a title */
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, "* walk=25\n", match, 0) == 1 && c.walk_ms == 25);
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, "CUSA99998 dec=960:-540:0:0\n", match, 0) == 1 && c.forced && near(c.force.ay, -540));
    memset(&c, 0, sizeof(c));
    ASSERT(gvw_tokens(&c, "CUSA00001 diag\nCUSA00002 walk=40\n", match, 0) == 0 && !c.diag && !c.walk_ms);
    printf("B gvwide: writer-unknown rule (display size, sampled late, 16_16 UNORM / SNORM / FLOAT), '+ndc' (.5W, -.5H), "
           "flag-file tokens per line (NP10 file: CUSA05571's 'diag walk=20' no longer reach CUSA13323)\n");
    return 0;
}
"""

# ---------------------------------------------------------------------------------------------------------------
GLUE = r"""
#define F13323 "/data/bb_probe/gvcache-CUSA13323.txt"
static const uint64_t AX = 0x1524c80000ull, AY = 0x1526510000ull, AH = 0x1524a40000ull;
/* a scan with rows: draws + dispatches of the frame = 1000 (late = sampled at event >= 500) */
static pm4_rt_t tso(uint64_t base, uint32_t num, uint32_t w, uint32_t h, uint32_t last)
{
    pm4_rt_t r; memset(&r, 0, sizeof(r));
    r.base = base; r.d.fmt = 5; r.d.num = num; r.d.pitch = w; r.d.alloc_h = h; r.d.tile = 14; r.w = w; r.h = h;
    r.draws = 20; r.zdraws = 20; r.flags = PM4RT_TSONLY | PM4RT_SAMPLED; r.slot_mask = 1; r.samp_ps = 9; r.samp_cs = 4;
    r.samp_draw = last > 100 ? last - 100 : 1; r.samp_last = last;
    return r;
}
static pm4_rt_t cbrow(uint64_t base, uint32_t w, uint32_t h, uint32_t draws, uint32_t zdraws)
{
    pm4_rt_t r; memset(&r, 0, sizeof(r));
    r.base = base; r.d.fmt = 5; r.d.num = 7; r.d.pitch = w; r.d.alloc_h = (h + 7u) & ~7u; r.d.tile = 14; r.w = w; r.h = h;
    r.draws = draws; r.zdraws = zdraws; r.wdraws = draws; r.wzdraws = zdraws; r.flags = PM4RT_SAMPLED; r.slot_mask = 1;
    r.samp_draw = 900; r.samp_last = 960; r.first_draw = 300;
    return r;
}
static void scan_rows(const pm4_rt_t *rt, uint32_t n)
{
    pm4_frame_t *f = &g_scan;
    memset(f, 0, sizeof(*f));
    for (uint32_t i = 0; i < n; i++) f->rt[i] = rt[i];
    f->nrt = n; f->draws = 700; f->dispatches = 300;
    mv_collect(f);
    mvfg_pick();
}
static void session13323(int wide)
{
    memset((void *)&V, 0, sizeof(V)); memset((void *)&Z, 0, sizeof(Z)); memset(&GC, 0, sizeof(GC));
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0;
    memset(g_mvw, 0, sizeof(g_mvw)); g_mvw_next_req = 0;
    g_mvw_unk_next = 0; g_mvw_unk_addr = 0; g_mvw_unk_n = 0; g_mvw_route_said = 0; g_mvw_gaveup = 0;
    g_tr_gen = 0xffffffffu; g_tr_good0 = 0; g_tr_ok = 0; g_gvwn.head = g_gvwn.tail = g_gvwn.lost = 0; g_mvw_ndead = 0;
    g_gvc_req = 0; g_gvc_vgood = g_gvc_zgood = 0; g_gvc_vscore = g_gvc_vtok = 0;
    memset(&g_gvwc, 0, sizeof(g_gvwc));
    strcpy(g_title, "CUSA13323"); strcpy(g_appver, "02.19");
    g_mvfg = 1; g_zfg = 1; g_gvwide = 1; g_gvwide_fg = wide; g_probe_idle = 0; sim_unmapped = 0;
    sim_now += 1000000u;
    log_clear();
}
static void tick(void) { gvc_tick(sim_now); g_gvc_game_n++; sim_now += 10000u; }
static void goods(int nv) { for (int i = 0; i < nv; i++) gv_mvfg_good(); }
int main(void)
{
    uint32_t t[8], b, gen; uint64_t a; float sc;
    fs_reset();
    /* C1: writer unknown, display size, sampled late -> to the canvas check when no known writer >= 90 */
    session13323(1);
    pm4_rt_t r1[2] = { tso(AX, 7, 1920, 1080, 960), cbrow(AH, 960, 540, 2, 0) };
    scan_rows(r1, 2);
    ASSERT(g_mvc[0].wdraws == 0 && g_mvc[0].late == 1 && g_mvc[1].wdraws == 2);
    ASSERT(V.ok && V.wide && V.addr == AX && V.hyp == 0 && !strcmp(V.dec.name, "px") && V.nhyp == 6);
    ASSERT(seen("GVM title CUSA13323 has no measured velocity decode"));
    ASSERT(seen("GVW writer unknown (T#-only, sampled late) 1524c80000 16_16 FLOAT 1920x1080, score 80: to the canvas check "
                "(trial 1 of 4"));
    ASSERT(gv_mvfg_target(t, &a, &b, &gen, &sc) == 1 && a == AX);
    /* each failed check: the next decode of the same address, no new trial */
    const char *want[6] = { "px", "uv", "-px", "-uv", "-ndc", "+ndc" };
    for (int k = 1; k < 6; k++) {
        gv_mvfg_invalid();
        sim_now += 2000000u;
        scan_rows(r1, 2);
        ASSERT(V.ok && V.wide && V.addr == AX && V.hyp == k && !strcmp(V.dec.name, want[k]) && g_mvw_unk_n == 1);
        ASSERT(seen("GVW decode"));
    }
    ASSERT(seen("GVW decode 5/6 '-ndc' of 1524c80000 failed the canvas check: the next decode now"));
    printf("C1 writer unknown + late + 1920x1080: canvas check with the decodes px, uv, -px, -uv, -ndc, +ndc (one trial)\n");

    /* C2: not late / half size -> refused (the known-writer half-size candidate is taken instead) */
    session13323(1);
    pm4_rt_t r2[2] = { tso(AX, 7, 1920, 1080, 200), tso(AY, 7, 960, 540, 960) };
    scan_rows(r2, 2);
    ASSERT(!V.ok && seen("GVW no gv_wide target either"));
    session13323(1);
    pm4_rt_t r2b[2] = { tso(AX, 7, 1920, 1080, 200), cbrow(AH, 960, 540, 2, 0) };
    scan_rows(r2b, 2);
    ASSERT(V.ok && V.addr == AH && !seen("GVW writer unknown"));
    /* a menu frame (36 draws, NP10 scans 1-2): nothing picked, its decodes are not used up there */
    session13323(1);
    {
        pm4_frame_t *mf = &g_scan;
        memset(mf, 0, sizeof(*mf));
        mf->rt[0] = tso(AX, 7, 1920, 1080, 30); mf->rt[1] = cbrow(AX, 1920, 1080, 1, 0);
        mf->rt[1].d.alloc_h = 1088; mf->rt[1].samp_last = 30;
        mf->nrt = 2; mf->draws = 36; mf->dispatches = 49;
        mv_collect(mf); mvfg_pick();
        /* round 2: a menu frame no longer makes the writer 'known' (only complete game-size scans set it) */
        ASSERT(!V.ok && g_mvc[0].wdraws == 0 && g_mvc[0].late == 0 && g_mvc[0].fdraws == 36);
    }
    scan_rows(r1, 2);                                                    /* the game frame: picked */
    ASSERT(V.ok && V.addr == AX && V.hyp == 0);
    printf("C2 writer unknown but read early / not display size: refused; a menu frame (36 draws): nothing picked\n");

    /* C3: rate limit: a new address 30 s after the last one, 4 per session */
    session13323(1);
    pm4_rt_t r3[1] = { tso(AX, 7, 1920, 1080, 960) };
    scan_rows(r3, 1);
    ASSERT(V.ok && V.addr == AX && g_mvw_unk_n == 1);
    mvw_ban(AX, sim_now); V.ok = 0;                               /* AX out of the way (banned) */
    pm4_rt_t r3b[1] = { tso(AY, 0, 1920, 1080, 960) };          /* another unknown writer (UNORM) 1 s later */
    log_clear();
    scan_rows(r3b, 1);
    ASSERT(!V.ok && seen("GVW writer unknown 1526510000: no canvas check now (next trial after the pause)"));
    sim_now += GVW_UNK_GAP_US;
    scan_rows(r3b, 1);
    ASSERT(V.ok && V.addr == AY && V.nhyp == 2 && g_mvw_unk_n == 2);
    mvw_ban(AY, sim_now); V.ok = 0;
    g_mvw_unk_n = GVW_UNK_MAX; sim_now += GVW_UNK_GAP_US;
    pm4_rt_t r3c[1] = { tso(0x1527500000ull, 7, 1920, 1080, 960) };
    log_clear();
    scan_rows(r3c, 1);
    ASSERT(!V.ok && seen("trials of this session used up"));
    printf("C3 rate limit: a new writer-unknown address at most every %u s, %u per session\n", GVW_UNK_GAP_US / 1000000u,
           GVW_UNK_MAX);

    /* C4: a known writer >= 90 (the velocity written by the full-screen pass + 113 z draws) wins */
    session13323(1);
    pm4_rt_t r4[2] = { tso(AY, 7, 1920, 1080, 960), cbrow(AX, 1920, 1080, 114, 113) };
    scan_rows(r4, 2);
    ASSERT(V.ok && V.wide && V.addr == AX && g_mvc[1].score >= MVFG_MIN_SCORE && !seen("GVW writer unknown"));
    printf("C4 a known writer with score %d wins over the writer-unknown one (no trial used)\n", g_mvc[1].score);

    /* C5: the writer found later (resumed walk): the same address scored normally */
    session13323(1);
    scan_rows(r3, 1);
    ASSERT(V.ok && V.addr == AX && g_mvc[0].score < MVFG_MIN_SCORE && !g_mvc[0].wdraws);
    pm4_rt_t r5[1] = { cbrow(AX, 1920, 1080, 114, 113) };
    scan_rows(r5, 1);
    ASSERT(g_mvc[0].wdraws == 114 && g_mvc[0].score >= MVFG_MIN_SCORE && V.ok && V.addr == AX);
    printf("C5 the writer found by a later scan: known writer, score %d\n", g_mvc[0].score);

    /* C7: ALIASED is the latest game-size scan's (gv_wide): a clean later scan clears it, a small frame does not set it */
    session13323(1);
    pm4_rt_t r7 = cbrow(AX, 1920, 1080, 114, 113);
    r7.flags |= PM4RT_ALIASED;
    P.scans++; scan_rows(&r7, 1);
    ASSERT(!V.ok && (g_mvc[0].flags & PM4RT_ALIASED));
    r7.flags &= ~PM4RT_ALIASED;
    P.scans++; scan_rows(&r7, 1);
    ASSERT(V.ok && V.addr == AX && !(g_mvc[0].flags & PM4RT_ALIASED));
    {
        pm4_frame_t *mf = &g_scan;
        memset(mf, 0, sizeof(*mf));
        mf->rt[0] = r7; mf->rt[0].flags |= PM4RT_ALIASED; mf->nrt = 1; mf->draws = 40; mf->dispatches = 10;
        P.scans++; mv_collect(mf); mvfg_pick();
        ASSERT(V.ok && !(g_mvc[0].flags & PM4RT_ALIASED));
    }
    printf("C7 ALIASED from the latest game-size scan only (a clean scan clears it, a 40-draw frame does not set it)\n");

    /* C8 (round 2): every decode fails -> no game vectors for the rest of the session, 'vfails' counted in gvcache;
       GVC_FAIL_MAX sessions -> the search is off for the version; a confirmation resets the count */
    fs_reset();
    for (int sess = 1; sess <= 2; sess++) {
        session13323(1);
        tick();
        pm4_rt_t r8[1] = { cbrow(AX, 1920, 1080, 114, 113) };
        scan_rows(r8, 1);
        ASSERT(V.ok && V.hyp == 0);
        for (int k = 1; k <= 6; k++) { gv_mvfg_invalid(); scan_rows(r8, 1); }
        ASSERT(!V.ok && g_mvw_gaveup && seen("no game vectors for the rest of this session"));
        scan_rows(r8, 1);
        ASSERT(!V.ok);
        tick();
        char want8[32]; _snprintf(want8, sizeof(want8), "vfails %d\n", sess);
        ASSERT(fs_get(F13323) && strstr(fs_get(F13323), want8));
        /* the notes for gvw-<CUSA>.txt: TRY / FAIL / GIVE UP queued */
        int tries = 0, fails = 0, gave = 0;
        for (uint32_t q = g_gvwn.tail; q != g_gvwn.head; q++) {
            const char *l = g_gvwn.line[q % GVW_NOTE_N];
            tries += strstr(l, " TRY 1524c80000") != 0; fails += strstr(l, " FAIL 1524c80000") != 0;
            gave += strstr(l, " GIVE UP 1524c80000") != 0;
        }
        ASSERT(tries == 6 && fails == 6 && gave == 1);
    }
    session13323(1);
    tick();
    ASSERT(g_mvw_gaveup && seen("the velocity search gave up in 2 sessions"));
    pm4_rt_t r8b[1] = { cbrow(AX, 1920, 1080, 114, 113) };
    scan_rows(r8b, 1);
    ASSERT(!V.ok);
    fs_put(F13323, "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 0\nz 1504a08000 fmt 3 num 7 w 1920 h 1080 pitch 2048 "
                   "alloch 1152 tile 0 zrev 1\nvfails 1\n");
    session13323(1);
    tick();
    ASSERT(!g_mvw_gaveup && GC.vfails == 1);
    scan_rows(r8b, 1);
    tick(); goods(30); tick();
    ASSERT(strstr(fs_get(F13323), " dn px\n") && !strstr(fs_get(F13323), "vfails"));
    printf("C8 all decodes failed: own flow for the session, 'vfails' in gvcache, 2 sessions -> search off, a confirmation "
           "resets it; TRY / FAIL / GIVE UP notes for gvw-<CUSA>.txt\n");

    /* C12 (review of 10a2977): a candidate whose decodes all failed -> the next eligible candidate first, the session
       gives up only when none is left */
    fs_reset();
    session13323(1);
    {
        pm4_rt_t two[2] = { cbrow(AX, 1920, 1080, 114, 113), cbrow(AY, 1920, 1080, 90, 80) };
        scan_rows(two, 2);
        ASSERT(V.ok && V.addr == AX && V.hyp == 0);
        for (int k = 1; k <= 6; k++) { gv_mvfg_invalid(); scan_rows(two, 2); }
        ASSERT(V.ok && V.addr == AY && V.hyp == 0 && !g_mvw_gaveup && seen("1524c80000: all 6 decodes failed the canvas check: the next candidate"));
        for (int k = 1; k <= 6; k++) { gv_mvfg_invalid(); scan_rows(two, 2); }
        ASSERT(!V.ok && g_mvw_gaveup && seen("(2 candidates tried): no game vectors for the rest of this session"));
    }
    printf("C12 every decode of a candidate failed: the next eligible candidate, give-up after the last one\n");

    /* C9 (round 2): gv_mvfg_trusted - a new target is not trusted before GV_TRUST_GOOD good checks of its generation */
    session13323(1);
    scan_rows(r8b, 1);
    uint32_t g9 = V.gen;
    ASSERT(!gv_mvfg_trusted(g9));
    goods(29); ASSERT(!gv_mvfg_trusted(g9));
    goods(1);  ASSERT(gv_mvfg_trusted(g9) && seen("confirmed in the shadow (30 good checks)"));
    ASSERT(!gv_mvfg_trusted(g9 + 2u));                                  /* another target / decode: starts over */
    strcpy(g_title, "CUSA08519");                                      /* a measured profile: trusted at once */
    ASSERT(gv_mvfg_trusted(g9 + 4u));
    strcpy(g_title, "CUSA13323");
    V.seeded = 1; ASSERT(gv_mvfg_trusted(g9 + 6u)); V.seeded = 0;      /* confirmed in an earlier session */
    gv_mvfg_window(90, 0, 90, 0, 37);
    ASSERT(seen("GVW check window 1524c80000 decode 1/6 'px': shadow 90 frames, good 0 (") && seen("moving without evidence 37/120"));
    printf("C9 trust: 30 good checks of the same generation (profile / gvcache seed at once); check window line\n");

    /* C10 (round 2): 'late' and the writer only from a complete game scan (a partial merged walk does not tell) */
    session13323(1);
    {
        pm4_frame_t *pf = &g_scan;
        memset(pf, 0, sizeof(*pf));
        pf->rt[0] = tso(AX, 7, 1920, 1080, 492); pf->nrt = 1; pf->draws = 472; pf->dispatches = 59; pf->abort = 1;
        mv_collect(pf);
        ASSERT(g_mvc[0].late == 0 && g_mvc[0].wdraws == 0);         /* NP11 scan 13: event 492 of 531 walked */
        memset(pf, 0, sizeof(*pf));
        pf->rt[0] = tso(AX, 7, 1920, 1080, 492); pf->nrt = 1; pf->draws = 2000; pf->dispatches = 350;
        P.scans++; mv_collect(pf);
        ASSERT(g_mvc[0].late == 0);                                  /* the whole frame: the first fifth */
        pf->rt[0].samp_last = 2000; P.scans++; mv_collect(pf);
        ASSERT(g_mvc[0].late == 1);
    }
    printf("C10 'sampled late' / writer: only from complete game-size scans\n");

    /* C11 (round 2): a depth target confirmed again by the scanner (not seeded) resets the cached failure count */
    fs_put(F13323, "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 1\nz 1504a08000 fmt 3 num 7 w 1920 h 1080 pitch 2048 "
                   "alloch 1152 tile 0 zrev 1\n");
    session13323(1);
    tick();
    ASSERT(Z.ok && Z.seeded && GC.fails == 1);
    Z.gen++; Z.seeded = 0; Z.gen++;                                      /* the scanner cached the same address */
    tick(); for (int i = 0; i < 30; i++) gv_zfg_good(); tick();
    ASSERT(GC.fails == 0 && strstr(fs_get(F13323), "fails 0\n"));
    printf("C11 gvcache: the cached depth confirmed again (not seeded) resets 'fails'\n");

    /* C6: gvcache round trip of the decode */
    fs_reset();
    session13323(1);
    tick();
    ASSERT(seen("gvcache: no " F13323));
    scan_rows(r5, 1);                                                      /* 'px' */
    gv_mvfg_invalid(); sim_now += 2000000u; scan_rows(r5, 1);              /* 'uv' */
    ASSERT(V.ok && V.wide && !strcmp(V.dec.name, "uv"));
    tick(); goods(30); tick();
    const char *f = fs_get(F13323);
    ASSERT(f && strstr(f, "mv 1524c80000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1080 tile 14 score ") &&
           strstr(f, " dec 1920:1080:0:0 dn uv\n"));
    ASSERT(seen("GVW decode 2/6 'uv' of 1524c80000 confirmed by the canvas (30 good checks)") &&
           seen("gvcache stored " F13323) && seen("decode 'uv'"));
    /* next launch: seeded with the stored decode, kept by later scans */
    session13323(1);
    tick();
    ASSERT(seen("gvcache loaded " F13323 ": title CUSA13323 ver 02.19, velocity yes (gv_wide decode 'uv')"));
    ASSERT(V.ok && V.seeded && V.wide && V.addr == AX && near_(V.dec.ax, 1920.f) && near_(V.dec.ay, 1080.f) &&
           !strcmp(V.dec.name, "uv"));
    ASSERT(seen("GVM target seeded from gvcache: velocity 1524c80000 16_16 FLOAT 1920x1080 pitch 1920 allocH 1080 tile 14"));
    ASSERT(gv_mvfg_target(t, &a, &b, &gen, &sc) == 1 && a == AX && g_mvw_cur == 1 && near_(g_mvw_dec[0], 1920.f));
    scan_rows(r1, 2);
    ASSERT(V.ok && V.seeded && !strcmp(V.dec.name, "uv"));
    goods(30); tick();
    ASSERT(seen("gvcache: seeded velocity target 1524c80000 confirmed"));
    /* seeded failure: counted by gvcache (ban + fails), 2 in a row drop the file */
    gv_mvfg_invalid(); tick();
    ASSERT(!V.ok && GC.fails == 1 && strstr(fs_get(F13323), "fails 1\n") && strstr(fs_get(F13323), " dn uv\n"));
    sim_now += 61000000u; tick();
    ASSERT(V.ok && V.seeded && V.wide);
    gv_mvfg_invalid(); tick();
    ASSERT(!fs_get(F13323) && seen("gvcache dropped " F13323));
    /* without gv_wide (or with 'diag'): an entry with a decode is not seeded, the file is kept */
    fs_put(F13323, "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 0\nmv 1524c80000 fmt 5 num 7 w 1920 h 1080 pitch 1920 "
                   "alloch 1080 tile 14 score 80 src game dec 960:-540:0:0 dn +ndc\n");
    session13323(0);
    tick(); tick();
    ASSERT(!V.ok && seen("has a gv_wide decode '+ndc': not seeded") && fs_get(F13323));
    /* a file without a decode (CUSA08519 format) still seeds the standard target */
    fs_put(F13323, "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 0\nmv 1524c80000 fmt 5 num 7 w 1920 h 1080 pitch 1920 "
                   "alloch 1088 tile 14 score 100 src CB\n");
    session13323(1);
    tick();
    ASSERT(V.ok && V.seeded && !V.wide);
    /* garbage decode: not usable */
    fs_put(F13323, "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 0\nmv 1524c80000 fmt 5 num 7 w 1920 h 1080 pitch 1920 "
                   "alloch 1080 tile 14 score 80 src game dec 0:x:0:0 dn bad\n");
    session13323(1);
    tick();
    ASSERT(!V.ok);
    printf("C6 gvcache: the confirmed decode stored ('dec 1920:1080:0:0 dn uv'), seeded with it next launch and kept by "
           "scans, seeded failures counted (2 drop the file); without gv_wide not seeded; old format unchanged\n");
    return 0;
}
"""


# ---------------------------------------------------------------------------------------------------------------
# round 2, coverage: the same resumable scan of a frame whose early pass count changes from frame to frame (an extra
# pass every other frame), with the pm4scan.c of round 1 (fc008d6, strict pass number) and the working tree
DRIFT_MAIN = r'''
static void mk_drift(int k) { g_extra = k & 1; build(-1, 0, -1, NP); }
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *acc = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_resume_t rs;
    RD(cmd, sizeof(cmd)); RD(tbls, sizeof(tbls));
    g_extra = 0; build(-1, 0, -1, NP);
    frame(f, 0); walk(f);
    uint32_t budget = f->us / 4u, total = f->draws;
    memset(&rs, 0, sizeof(rs));
    int n = scan(&rs, f, acc, budget, mk_drift, 200);
    const pm4_rt_t *v = row(acc, VEL, 5);
    uint32_t vw = v ? v->wdraws : 0;
    printf("DRIFT %d %u %d %u %u %u %u\n", rs.result, rs.restarts, n, rs.covered, total, vw, acc->abort);
    return 0;
}
'''

# round 2, walk cost: mem_ok of round 1 (64 entries, unmapped = 4-byte negative entries) and of the working tree
# (VQ_FIND_NEXT gaps, 128 entries) on one frame's checks: table pointers into a few mapped regions and the garbage
# pointer pairs of user data spread over unmapped space (the scan cost NP11 showed: ~280 ns per dword)
MEM_MAIN = r'''
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void *memset(void *, int, size_t);
extern int strncmp(const char *, const char *, size_t);
extern char *strcpy(char *, const char *);
typedef struct { void *unk01; void *unk02; uint64_t offset; int32_t unk04; unsigned isFlexibleMemory : 1;
                 unsigned isDirectMemory : 1; int32_t isCommitted; char name[32]; } OrbisKernelVirtualQueryInfo;
#define NR 300
static uintptr_t rs_[NR], re_[NR];
static uint32_t queries = 0;
static uint64_t sceKernelGetProcessTime(void) { return 0; }
static int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t n)
{
    (void)n; queries++;
    uintptr_t a = (uintptr_t)addr; int nx = -1;
    for (int i = 0; i < NR; i++) {
        if (a >= rs_[i] && a < re_[i]) nx = i;
        else if ((flags & 1) && rs_[i] > a && (nx < 0 || (rs_[nx] > a && rs_[i] < rs_[nx]))) nx = i;
    }
    if (nx < 0 || (!(flags & 1) && !(a >= rs_[nx] && a < re_[nx]))) return -1;
    memset(info, 0, sizeof(*info));
    info->unk01 = (void *)rs_[nx]; info->unk02 = (void *)re_[nx]; info->unk04 = 0x33; info->isCommitted = 1;
    info->isDirectMemory = 1;
    return 0;
}
static int32_t sceKernelQueryMemoryProtection(void *addr, void **s, void **e, int32_t *prot)
{
    queries++; uintptr_t a = (uintptr_t)addr;
    for (int i = 0; i < NR; i++) if (a >= rs_[i] && a < re_[i]) { *s = (void *)rs_[i]; *e = (void *)re_[i]; *prot = 0x33; return 0; }
    return -1;
}
#define PROT_CPU_READ 0x01
#define PROT_GPU_READ 0x10
@DECLS@
@MEMOK@
static uint32_t rng = 7u;
static uint32_t rnd(void) { rng = rng * 1664525u + 1013904223u; return rng >> 8; }
int main(void)
{
    for (int i = 0; i < NR; i++) { rs_[i] = 0x1000000000ull + (uintptr_t)i * 0x4000000ull; re_[i] = rs_[i] + 0x200000ull; }
    for (int i = NR - 4; i < NR; i++) { rs_[i] = 0x7EF000000000ull + (uintptr_t)(i - NR + 4) * 0x100000000ull; re_[i] = rs_[i] + 0x1000000ull; }   /* system mappings high up, as in a game process */
    uint32_t q0 = queries, ok = 0;
    for (int frame = 0; frame < 4; frame++) {
        g_mcn = 0;
        for (int k = 0; k < 3000; k++) {
            uintptr_t a;
            if (rnd() % 10u < 3u) a = rs_[rnd() % 40u] + (rnd() % 0x1000u) * 64u;               /* tables: 40 heaps */
            else a = ((uintptr_t)(rnd() % 0x20u) << 32) | ((uintptr_t)rnd() << 8 & 0xFFFFFFFCu);   /* garbage pairs */
            if (a < 0x100000u) continue;
            ok += mem_ok(a, 512, PROT_CPU_READ);
        }
    }
    printf("MEM %u %u\n", (queries - q0) / 4u, ok);
    return 0;
}
'''


def mem_body(gv_text: str, mc: int) -> str:
    m0 = gv_text.index("typedef struct { uintptr_t s, e; int32_t prot; } mrange_t;")
    m1 = gv_text.index("static int mem_ok(", m0)
    decls = f"#define GV_MC_MAX {mc}u\n#define GV_VQ_FIND_NEXT 1\n" + gv_text[m0:m1].replace("#define GV_MC_MAX     128u", "")
    if "g_mc_calls" not in decls:
        decls += "static uint32_t g_mc_calls = 0, g_mq_gap = 0; static uint64_t g_mq_us = 0;\n"
    if "mcache_t" in decls:
        decls += "#define g_mcn g_mcw.n\n"
    e = gv_text.index("static int pm4_readable(", m1)
    return MEM_MAIN.replace("@DECLS@", decls).replace("@MEMOK@", gv_text[m1:e])


# review of ea0e445 (blocking): the walk (submit thread, g_lock) and the canvas target checks (no g_lock) each have their
# own cache now. Two threads hammer mem_ok / mem_ok_canvas with resets interleaved; every answer must match the map.
THREAD_MAIN = r'''
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void *memset(void *, int, size_t);
extern int strncmp(const char *, const char *, size_t);
extern uintptr_t _beginthreadex(void *, unsigned, unsigned (__stdcall *)(void *), void *, unsigned, unsigned *);
extern unsigned long __stdcall WaitForSingleObject(void *, unsigned long);
typedef struct { void *unk01; void *unk02; uint64_t offset; int32_t unk04; unsigned isFlexibleMemory : 1;
                 unsigned isDirectMemory : 1; int32_t isCommitted; char name[32]; } OrbisKernelVirtualQueryInfo;
#define NR 200
static uintptr_t rs_[NR], re_[NR];
static uint64_t sceKernelGetProcessTime(void) { return 0; }
static int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t n)
{
    (void)n;
    uintptr_t a = (uintptr_t)addr; int nx = -1;
    for (int i = 0; i < NR; i++) {
        if (a >= rs_[i] && a < re_[i]) nx = i;
        else if ((flags & 1) && rs_[i] > a && (nx < 0 || (rs_[nx] > a && rs_[i] < rs_[nx]))) nx = i;
    }
    if (nx < 0 || (!(flags & 1) && !(a >= rs_[nx] && a < re_[nx]))) return -1;
    memset(info, 0, sizeof(*info));
    info->unk01 = (void *)rs_[nx]; info->unk02 = (void *)re_[nx]; info->unk04 = 0x33; info->isCommitted = 1;
    info->isDirectMemory = 1;
    return 0;
}
static int32_t sceKernelQueryMemoryProtection(void *addr, void **s, void **e, int32_t *prot)
{
    uintptr_t a = (uintptr_t)addr;
    for (int i = 0; i < NR; i++) if (a >= rs_[i] && a < re_[i]) { *s = (void *)rs_[i]; *e = (void *)re_[i]; *prot = 0x33; return 0; }
    return -1;
}
#define PROT_CPU_READ 0x01
#define PROT_GPU_READ 0x10
@MEM@
static int truth(uintptr_t a, size_t n)
{
    if (a < 0x100000u || a + n > (1ull << 47)) return 0;
    for (int i = 0; i < NR; i++) if (a >= rs_[i] && a + n <= re_[i]) return 1;
    return 0;
}
static volatile uint32_t bad[2], done[2];
static uintptr_t pick(uint32_t *r)
{
    *r = *r * 1664525u + 1013904223u; uint32_t v = *r >> 8;
    *r = *r * 1664525u + 1013904223u; uint32_t w = *r >> 8;
    if (v % 3u == 0u) return rs_[w % NR] + (uintptr_t)(v % 0x1F0000u);                 /* inside a mapping */
    if (v % 3u == 1u) return re_[w % NR] + (uintptr_t)(v % 0x1000000u);                /* just past one (gap) */
    return ((uintptr_t)(w % 0x40u) << 32) | ((uintptr_t)v << 8);                       /* garbage */
}
static unsigned __stdcall walk_thread(void *u)
{
    (void)u; uint32_t r = 1u;
    for (uint32_t k = 0; k < 300000u; k++) {
        if (k % 64u == 0u) g_mcw.n = 0;                                                  /* frame_begin */
        uintptr_t a = pick(&r);
        if (mem_ok(a, 512, PROT_CPU_READ) != truth(a, 512)) bad[0]++;
    }
    done[0] = 1; return 0;
}
static unsigned __stdcall canvas_thread(void *u)
{
    (void)u; uint32_t r = 2u;
    for (uint32_t k = 0; k < 300000u; k++) {
        uintptr_t a = pick(&r);
        if (mem_ok_canvas(a, 4096, PROT_GPU_READ) != truth(a, 4096)) bad[1]++;
    }
    done[1] = 1; return 0;
}
int main(void)
{
    for (int i = 0; i < NR; i++) { rs_[i] = 0x1000000000ull + (uintptr_t)i * 0x8000000ull; re_[i] = rs_[i] + 0x200000ull; }
    uintptr_t h0 = _beginthreadex(0, 0, walk_thread, 0, 0, 0), h1 = _beginthreadex(0, 0, canvas_thread, 0, 0, 0);
    if (!h0 || !h1) { printf("THREADS none\n"); return 1; }
    WaitForSingleObject((void *)h0, 0xFFFFFFFFu); WaitForSingleObject((void *)h1, 0xFFFFFFFFu);
    printf("THREADS %u %u %u %u\n", bad[0], bad[1], done[0], done[1]);
    return 0;
}
'''


def part_mem_threads() -> None:
    m0 = GV.index("#define GV_MC_MAX")
    e = GV.index("static int pm4_readable(", m0)
    out = run_inc("mem_threads", THREAD_MAIN.replace("@MEM@", GV[m0:e]), SRC)
    v = [int(x) for x in [l for l in out.splitlines() if l.startswith("THREADS ")][0].split()[1:]]
    assert v == [0, 0, 1, 1], v
    # static: who touches which cache
    users_w = [l for l in GV.splitlines() if "g_mcw" in l and not l.lstrip().startswith("//")]
    users_c = [l for l in GV.splitlines() if "g_mcc" in l and not l.lstrip().startswith("//")]
    assert "g_mcn" not in GV and "g_mc[" not in GV, "the shared cache is gone"
    assert len(users_w) == 3 and any("g_mcw.n = 0;" in l for l in users_w), users_w        # decl, mem_ok, frame_begin
    assert len(users_c) == 2, users_c                                                         # decl, mem_ok_canvas
    fb = GV[GV.index("static void frame_begin(void)"):GV.index("static void cs_now(")]
    assert "g_mcw.n = 0;" in fb
    for name in ("int gv_zfg_target(", "static int mvw_target(", "int gv_mvfg_target("):
        body = GV[GV.index(name):]
        body = body[:body.index("\n}\n")]
        assert "mem_ok(" not in body and "mem_ok_canvas(" in body, name
    assert "(uintptr_t)(1ull << 47)" not in GV[GV.index("static int mem_okc("):GV.index("static int pm4_readable(")]
    print("T mem_ok caches: walk thread (resets every 64 checks) + canvas thread, 300000 checks each: 0 wrong answers; "
          "static: g_mcw only in mem_ok / frame_begin, g_mcc only in mem_ok_canvas, the target checks use mem_ok_canvas, "
          "no gap up to 2^47")


def git_show(rev: str, path: str) -> str:
    import os
    repo = os.environ.get("VCFG_GIT_DIR", str(ROOT))
    r = subprocess.run(["git", "-C", repo, "show", f"{rev}:{path}"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, f"git show {rev}:{path}: {r.stderr.strip()}"
    return r.stdout


def run_inc(name: str, body: str, inc: pathlib.Path) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    for k, v in DIAG.INC.items():
        (OUT / k).write_text(v, encoding="utf-8")
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-I", str(inc),
                    "-I", str(OUT), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    assert r.returncode == 0, (name, r.stdout[-3000:], r.stderr[-2000:])
    return r.stdout


ROUND1 = "fc008d6"


def part_round2_measure() -> None:
    old_dir = OUT / "round1"
    old_dir.mkdir(parents=True, exist_ok=True)
    for f in ("pm4scan.c", "pm4scan.h"):
        (old_dir / f).write_text(git_show(ROUND1, f"classic/source/{f}"), encoding="utf-8")
    helpers = PM4[:PM4.index("int main(void)")]
    res = {}
    for tag, inc in (("round1", old_dir), ("now", SRC)):
        out = run_inc(f"pm4_drift_{tag}", helpers + DRIFT_MAIN, inc)
        line = [x for x in out.splitlines() if x.startswith("DRIFT ")][0].split()
        res[tag] = [int(v) for v in line[1:]]
    o, n = res["round1"], res["now"]
    names = {0: "one frame", 1: "complete", 2: "piece limit", 3: "no progress", 4: "structure changed", 5: "other"}
    print(f"R1 pass count changing every other frame: round 1 (strict pass number) -> {names[o[0]]}, restarts {o[1]}, "
          f"coverage {o[3]}/{o[4]}, velocity writes {o[5]}; now (tolerant resync) -> {names[n[0]]}, restarts {n[1]}, "
          f"{n[2]} pieces, coverage {n[3]}/{n[4]}, velocity writes {n[5]}")
    assert n[0] == 1 and n[1] == 0 and n[5] > 0 and n[6] == 0, n
    assert o[0] != 1 or o[1] > 0, o
    q = {}
    for tag, text in (("round1", git_show(ROUND1, "classic/source/gv.c")), ("now", GV)):
        out = run_inc(f"mem_{tag}", mem_body(text, 64 if tag == "round1" else 128), SRC)
        q[tag] = [int(v) for v in [x for x in out.splitlines() if x.startswith("MEM ")][0].split()[1:]]
    print(f"R2 mem_ok model (3000 checks per frame, 30 % table pointers into 40 of 300 mappings + 4 high system mappings, 70 % garbage pairs): "
          f"system queries per frame round 1 {q['round1'][0]}, now {q['now'][0]} "
          f"({q['round1'][0] / max(1, q['now'][0]):.1f} x fewer), same answers: {q['round1'][1] == q['now'][1]}")
    assert q["round1"][1] == q["now"][1] and q["now"][0] * 3 <= q["round1"][0], q


# round 2, safety: the canvas with an unconfirmed target (the shadow) and the hypothesis verdict on prolonged
# 'no evidence' (canvas_live.h with the test_canvas_runtime harness, as test_gv_wide part D)
SHADOW_MAIN = r'''
#define GV_HAS_WIDE 1
static int wide_on = 1, wide_tgt = 0, wide_notes = 0;
static float wide_dec[4] = { 1920.f, 1080.f, 0.f, 0.f };
static int gv_wide_on(void) { return wide_on; }
static int gv_mvfg_wide(float d[4]) { if (!wide_on || !wide_tgt || !mvfg_mode) return 0; memcpy(d, wide_dec, 16); return 1; }
static uint32_t gv_mvfg_drop_limit(void) { return wide_on ? 10u : 3u; }
static int gv_mvfg_check_wide(const float *st) {
    uint32_t m = 0, d = 0;
    for (uint32_t j = 0; j < 64u; j++) { d += st[4u * j + 1u] > .05f; m += st[4u * j + 2u] >= .5f; }
    return m < 8u && d >= 40u;
}
static void gv_mvfg_wide_note(uint32_t g, uint32_t n, uint32_t b) { (void)g; (void)n; (void)b; wide_notes++; }
#define GV_HAS_TRUST 1
#define GV_MV_QUIET_MAX 120u
static int trusted = 0, windows = 0; static uint32_t win_shadow = 0, win_quiet = 0;
static int gv_mvfg_trusted(uint32_t g) { (void)g; return trusted; }
static int gv_mvfg_moving(const float *st) { uint32_t d = 0; for (uint32_t j = 0; j < 64u; j++) d += st[4u * j + 1u] > .02f; return d >= 16u; }
static void gv_mvfg_window(uint32_t sh, uint32_t g, uint32_t n, uint32_t b, uint32_t q) { (void)g; (void)n; (void)b; windows++; win_shadow = sh; win_quiet = q; }
#include "canvas_live.h"
#define CHECK(x) do { if (!(x)) { printf("shadow check line %d failed\n",__LINE__); return __LINE__; } } while (0)
static size_t cv_pool_need(void) { return CV_POOL_BYTES; }
static int code_at(const uint32_t *d, uint32_t n, uint32_t k, uint64_t *a) {
    uint32_t off=0, j=0;
    while (off<n-64u) {
        uint32_t header=d[off], op=(header>>8)&255u;
        if (op==0x76u && d[off+1]==0x20Cu) { if (j==k) { *a=((uint64_t)d[off+3]<<40)|((uint64_t)d[off+2]<<8); return 1; } j++; }
        off+=((header>>16)&0x3fffu)+2u;
    }
    return 0;
}
static uint32_t n_code(const uint32_t *d, uint32_t n) { uint64_t a; uint32_t k = 0; while (code_at(d, n, k, &a)) k++; return k; }
static void finish(uint32_t seq, float reset) {
    volatile uint64_t *t=(volatile uint64_t *)(cv_ctl+cv_pending_slot*CV_SLOT_BYTES+CV_STAMPS);
    for (unsigned i=0;i<=CV_COUNT;i++) t[i]=1000u+100u*i;
    t[CV_COUNT+1u]=t[CV_WAIT_PASS]+10u;
    *(float *)(g_work+CV_RESET_OFFSET)=reset;
    *cv_label=seq;
}
static float *st_(void) { return (float *)(g_work+CV_GMV_STATS_OFFSET); }
static void stats(float ev, float e0, float mag) {
    float *st = st_();
    for (unsigned j=0;j<64u;j++) { st[4*j]=ev; st[4*j+1]=e0; st[4*j+2]=mag; st[4*j+3]=.5f; }
}
int main(void) {
    uint32_t tail[64]={PKT3(0x10,63,0)},*d=0;
    uint64_t b=0x123400000ull, mid=0x125000000ull, pool=(uint64_t)(uintptr_t)g_work, code=pool+CV_CODE_OFFSET, a=0;
    uint32_t n=canvas_build(&d,b,mid,1920,8,0,1,33333,1,1,15,tail);
    CHECK(n);
    finish(1,3.f);
    uint32_t seq=2;
    /* S0 (review of 10a2977): the descriptor table the net order reads (bytes 0 .. CV_GTABLE: slots, buffer V#s, depth)
       is the same in a shadow frame as in a frame without vectors, the 'mask' T# at slot 40 above all; the mv path
       may write only CV_GTABLE and later (gmv / gv_wide / pcnet tables) and t[60] / t[61] (one real B after a frame that
       skipped the net, not the case here) */
    static uint32_t net_tab[CV_GTABLE / 4u];
    zfg_mode=1; mvfg_mode=0; trusted=0;
    CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
    memcpy(net_tab, ctl+(seq%4u)*CV_SLOT_BYTES, sizeof(net_tab));
    finish(seq,0.f); seq++;
    CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;
    CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;
    CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;   /* same slot again */
    /* S1: unconfirmed target: the net order, then gmv_clear / splat / resolve, then retain_b; no gather, no second box8 */
    mvfg_mode=1; stats(.05f, .1f, 2.f);
    n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
    uint32_t *t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
    {
        uint32_t diff = 0;
        for (uint32_t w = 0; w < CV_GTABLE / 4u; w++)
            if (t[w] != net_tab[w]) { printf("  table word %u (byte %u) net %08x shadow %08x\n", w, w * 4u, net_tab[w], t[w]); diff++; }
        CHECK(diff == 0);
        for (uint32_t w = 40; w < 48u; w++) CHECK(t[w] == net_tab[w]);
    }
    CHECK(n && cv_sh_ok == 1 && cv_mvn_shadow == 1 && cv_mvn_used == 0 && cv_mv_spend == 1 && t[CV_PTABLE/4u] == 0);
    CHECK(n_code(d, n) == cv_sh_count && cv_sh_count == CV_BASE_COUNT + 3u);
    for (uint32_t k = 0; k < cv_sh_count; k++) { CHECK(code_at(d,n,k,&a) && a==code+cv_pass[cv_sh_order[k]].offset); }
    CHECK(!strcmp(cv_pass[cv_sh_order[CV_BASE_COUNT-2u]].name, "screen_gather") &&
          !strcmp(cv_pass[cv_sh_order[CV_BASE_COUNT-1u]].name, "gmv_clear") &&
          !strcmp(cv_pass[cv_sh_order[CV_BASE_COUNT]].name, "gmv_splat") &&
          !strcmp(cv_pass[cv_sh_order[CV_BASE_COUNT+1u]].name, "gmv_resolve") &&
          cv_sh_order[CV_BASE_COUNT+2u] == CV_RETAIN_PASS && cv_sh_order[CV_WAIT_PASS] == CV_WAIT_PASS);
    for (uint32_t k = CV_BASE_COUNT - 1u; k < cv_sh_count; k++) CHECK(strcmp(cv_pass[cv_sh_order[k]].name, "box8"));
    for (uint32_t k = 0; k < cv_sh_count; k++) CHECK(strcmp(cv_pass[cv_sh_order[k]].name, "gmv_gather") &&
                                                      strcmp(cv_pass[cv_sh_order[k]].name, "gmv_post"));
    finish(seq,0.f); seq++;
    /* S2: prolonged 'no evidence' on a moving picture: 2 moving frames + 1 quiet one, the quiet ones do not reset;
       the decode fails at the 120th moving frame, not before */
    int inv0 = mvfg_invalid_calls;
    for (unsigned f = 0; f < 180u; f++, seq++) {
        if (f % 3u == 2u) stats(0.f, 0.f, 0.f); else stats(.1f, .1f, 0.f);    /* moving, still vectors: r = 0 */
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
        if (f < 178u) CHECK(mvfg_invalid_calls == inv0);   /* stats set here judge the previous frame */
        finish(seq,0.f);
    }
    CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;
    CHECK(mvfg_invalid_calls == inv0 + 1);
    /* a good check resets the count */
    mvfg_mode = 1;
    for (unsigned f = 0; f < 230u; f++, seq++) {
        if (f == 100u) stats(.02f, .1f, 2.f); else stats(.1f, .1f, 0.f);
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
        if (f < 220u) CHECK(mvfg_invalid_calls == inv0 + 1);
        finish(seq,0.f);
    }
    CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;
    CHECK(mvfg_invalid_calls == inv0 + 2);
    /* S3: a still picture never fails it */
    mvfg_mode = 1;
    for (unsigned f = 0; f < 400u; f++, seq++) {
        stats(0.f, .01f, 0.f);
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
        finish(seq,0.f);
    }
    CHECK(mvfg_invalid_calls == inv0 + 2);
    /* S4: a wide target in the shadow: gmv_splat_w at gmv_splat's place */
    wide_tgt = 1;
    n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
    CHECK(n && code_at(d,n,CV_BASE_COUNT,&a) && a==code+cv_passw[0].offset);   /* f4x: no box8 before it */
    finish(seq,0.f); seq++;
    /* S5: trusted: the mv / pcnet order as before (no net, gmv_gather) */
    trusted = 1; wide_tgt = 0;
    uint32_t used0 = cv_mvn_used;
    for (unsigned f = 0; f < 3u; f++, seq++) {
        stats(.02f, .1f, 2.f);
        n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
        t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
        uint32_t cnt = t[CV_PTABLE/4u] ? CV_PC_COUNT : CV_MV_COUNT;
        CHECK(n && n_code(d, n) == cnt && cv_mv_spend == 0);
        finish(seq,0.f);
    }
    CHECK(cv_mvn_used == used0 + 3u);
    printf("S canvas: unconfirmed target -> net order + gmv_clear / gmv_splat / gmv_resolve + retain_b (%u passes, "
           "no gather), check still runs; 120 moving frames without a good check fail the decode (quiet frames do not "
           "reset, a good one does, a still picture never); wide splat in the shadow; trusted -> mv order\n", cv_sh_count);
    return 0;
}
'''


def part_shadow() -> None:
    import test_canvas_runtime as tcr
    text = (HERE / "test_canvas_runtime.py").read_text(encoding="utf-8")
    s0 = text.index("pre=r'''") + len("pre=r'''")
    pre = text[s0:text.index("'''\n    checks=", s0)]
    code = tcr.macro('PKT3') + pre + tcr.DESC[tcr.DESC.index('static inline void make_t_ex'):
                                               tcr.DESC.index('static inline void fill_pcopy8_table')]
    code += tcr.macro('PASS_BARRIER') + tcr.macro('SET_PASS') + SHADOW_MAIN
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "canvas_shadow.c", OUT / "canvas_shadow.bc"
    src.write_text(code, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout[-4000:], r.stderr[-2000:])
    print(r.stdout.strip().splitlines()[-1])


def glue_body() -> str:
    decls = GVC.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = GVC.between("#define PD_DIR", "static const char *pdz_name")
    wide = GVC.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    block = GVC.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    funcs = (GVC.fn("mk_t_target") + GVC.fn("mv_score") + GVC.fn("mv_collect") + wide + GVC.fn("mvfg_pick") +
             GVC.fn("mvw_target") + GVC.fn("gv_mvfg_target") + GVC.fn("gv_zfg_target") + GVC.fn("gv_mvfg_invalid") +
             GVC.fn("gv_zfg_invalid") + GVC.one_line("gv_mvfg_good") + GVC.one_line("gv_zfg_good") +
             GVC.one_line("gv_mvfg_seeded"))
    tr = GV[GV.index("static uint32_t g_tr_gen"):GV.index("int gv_mvfg_trusted(")]
    funcs += tr + GVC.fn("gv_mvfg_trusted") + GVC.fn("gv_mvfg_window")
    harness = GVC.HARNESS.replace('#include "gvwide.c"', '#include "gvwide.c"\n'
                                  'extern char *strcpy(char *, const char *);\n'
                                  'static int near_(float a, float b) { float d = a - b; return d < 1e-3f && d > -1e-3f; }')
    return harness + decls + pstruct + funcs + block + GLUE


def part_d() -> None:
    fb = GV[GV.index("static void frame_begin(void)"):GV.index("static void cs_now(")]
    assert "if (scan && R.rs.wait) { R.rs.wait--; scan = 0; }" in fb
    assert "if (scan && R.rs.active && track) scan = 0;" in fb
    arm = "if (R.mode == PM4_FULL && g_probe && g_mvsearch) pm4_resume_arm(&R.rs, &R.pf);"
    assert "R.pf.rs_on = 0;" in fb and arm in fb and fb.index(arm) < fb.index("pm4_frame_begin(&R.pf);")
    fe = GV[GV.index("void gv_frame_end(void)"):GV.index("\nvoid gv_slot_stats(")]
    assert "if (R.mode == PM4_FULL && g_probe && g_mvsearch) publish = pm4_resume_step(&R.rs, &R.pf, &g_scan);" in fe
    assert "g_scan_rs = R.rs;" in fe and fe.index("g_scan_rs = R.rs;") < fe.index("__atomic_store_n(&g_scan_state, 2")
    ps = GV[GV.index("static void probe_scan(void)"):]
    assert ps.index("walk_log(&g_scan_rs);") < ps.index("if (f->draws < 16u && P.retries < 4u)")
    wl = GV[GV.index("static void walk_log("):GV.index("static void probe_scan(void)")]
    assert "GVP walk resumed at #%u (pass %u), coverage %u/%u draws over %u frames" in wl
    assert "GVP walk of scan %u: %u frames (%u pieces), coverage %u/%u draws, %s" in wl
    assert "gvw_tokens(&g_gvwc, b, mvw_title_match, NULL);" in GV
    # round 2
    pt = GV[GV.index("static void probe_tick(void)"):]
    pt = pt[:pt.index("\n}\n")]
    assert "if (g_gvwide_fg && g_scan_state != 2 && __atomic_load_n(&g_mvw_next_req, __ATOMIC_ACQUIRE)) mvfg_pick();" in pt
    assert "(!Z.ok || (g_mvfg && !V.ok && !g_mvw_gaveup))" in pt
    ps = GV[GV.index("static void probe_scan(void)"):]
    ps = ps[:ps.index("\n}\n")]
    assert "if (f->draws >= GVW_GAME_DRAWS) g_gvc_game_n++;" in ps
    assert "S.zrev = z_rev_of(z);" in ps   # depthfix: decided per address (ZR, Z, ZC, ZP, gvcache), not from ALWAYS-only
    zr = GV[GV.index("static int z_rev_of(const pm4_rt_t *z)\n{"):]
    assert "if (Z.ok && Z.addr == a) return Z.zrev;" in zr[:zr.index("\n}\n")]
    assert 'lg("GVP scan %u cost: walk %u us, %u memory checks, %u system queries' in ps
    assert "gvw_flush();" in GV[GV.index("void gv_io_tick(void)"):]
    cl = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    assert "if (gen != cv_zbad_gen) { cv_zbad_gen = gen; cv_zbad = 0; cv_zgood_gen = 0; }" in cl
    print("D gv.c glue: resume only on scan-only frames of a searched title (g_mvsearch), gap / dump frames skipped, "
          "result published with g_scan_rs, walk lines before the retry; gv_wide tokens per line; round 2: next decode "
          "without a scan, no velocity scans after a give-up, game scan >= 128 draws, Z direction kept when not seen, "
          "scan cost line, notes flushed by the IO thread, depth bad count per target generation")


def main() -> None:
    print(run("pm4_walk", PM4).strip())
    print(run("gvwide_walk", UNIT).strip())
    part_round2_measure()
    part_mem_threads()
    sys.path.insert(0, str(HERE))
    part_shadow()
    out = run("gv_walk_glue", glue_body())
    print("\n".join(x for x in out.splitlines() if not x.startswith("  lg:")))
    part_d()
    print("test_gv_walk: all checks passed")


if __name__ == "__main__":
    main()
