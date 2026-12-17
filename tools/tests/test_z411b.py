#!/usr/bin/env python3
"""Z411b: prevent false PM4RT_ZCOPY on CS-derived R32_FLOAT surfaces (REVIEW_Z411_CARBON.md:16).

Verifies:
  T1. Clean Z_main DB 1920x1080 (tile=0, HTILE+DECOMP+SAMPLED, score=80) read by CS via V# and written to an
      equal-size/pitch R32_FLOAT 1920x1080 surface (colour Thin_2dThin tile=14), later sampled via T# (both late
      and early in the frame, whole walk + multi-piece pm4_merge / pm4_merge_add): Z_main wins, R32_FLOAT gets
      neither PM4RT_ZCOPY nor Z_main's zfunc.
  T2. Unsampled Z_main DB 1920x1080 (tile=0, HTILE+DECOMP, read only as V# in CS -> score=70, normal-Z LEQUAL)
      vs early-sampled CS-derived R32_FLOAT (colour tile=13/14): Z_main (70, zrev=0) wins cleanly.
  T3. Typed FLOAT V# output (RW_DataBuffer<float>, nfmt=7) is not treated as a raw depth copy even at tile=0.
  T4. Genuine raw CS depth copy with matching DB depth micro-tiling (dst->d.tile == src->d.tile < 8) still gets
      PM4RT_ZCOPY (score=85) and inherits Z polarity when Z_main is HTILE_DIRTY (score=65).
"""
import importlib.util
import json
import pathlib
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
OUT = ROOT / "build" / "tests" / "z411b"


def load_mod(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


DIAG = load_mod("test_gv_prod", HERE / "test_gv_prod.py")


def run_host_c(name: str, body: str) -> str:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    llvm = pathlib.Path(cfg["llvm_bin"])
    OUT.mkdir(parents=True, exist_ok=True)
    for k, v in DIAG.INC.items():
        (OUT / k).write_text(v, encoding="utf-8")
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run(
        [str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
         "-I", str(OUT), "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)],
        check=True,
    )
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-8000:], end="")
        if r.stderr:
            print(r.stderr[-3000:], end="")
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


SYNTH_C = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "pm4scan.c"

extern void exit(int);
extern void *calloc(size_t, size_t);

#define CHECK(c, msg) do { \
    if (!(c)) { \
        printf("FAIL line %d (%s): %s\n", __LINE__, msg, #c); \
        exit(1); \
    } \
} while (0)

#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))

static uint64_t g_clk = 1000;
static struct { const char *p; size_t n; } g_rd[16];
static int g_nrd = 0;
static pm4_frame_t *g_cf = 0;

static void rd_reset(void) { g_nrd = 0; }
static void rd_add(const void *p, size_t n) { g_rd[g_nrd].p = (const char *)p; g_rd[g_nrd].n = n; g_nrd++; }

static int host_readable(const void *p, size_t n, void *u)
{
    (void)u;
    g_clk += 10;
    const char *c = (const char *)p;
    for (int i = 0; i < g_nrd; i++)
        if (c >= g_rd[i].p && c + n <= g_rd[i].p + g_rd[i].n) return 1;
    return 0;
}

static uint64_t host_clock(void *u)
{
    (void)u;
    return g_clk++ + (g_cf ? g_cf->dwords / 2u : 0u);
}

#define MAX_CMD (1 << 17)
static uint32_t cmd[MAX_CMD];
static uint32_t ncmd = 0;
static uint32_t cstart[32], clen[32];
static int ncall = 0;
static uint32_t tbl_pool[256 * 128];
static uint32_t ntbl = 0;

static void stream_reset(void)
{
    ncmd = 0;
    ncall = 0;
    ntbl = 0;
    memset(tbl_pool, 0, sizeof(tbl_pool));
}

static void call_open(void) { cstart[ncall] = ncmd; }
static void call_close(void) { clen[ncall] = ncmd - cstart[ncall]; ncall++; }

static void set_ctx(uint32_t off, uint32_t v)
{
    cmd[ncmd++] = PKT3(0x69, 1);
    cmd[ncmd++] = off;
    cmd[ncmd++] = v;
}

static void set_sh(uint32_t off, const uint32_t *v, uint32_t n)
{
    cmd[ncmd++] = PKT3(0x76, n);
    cmd[ncmd++] = off;
    for (uint32_t i = 0; i < n; i++) cmd[ncmd++] = v[i];
}

static void emit_draw(void)
{
    cmd[ncmd++] = PKT3(0x2D, 1);
    cmd[ncmd++] = 3;
    cmd[ncmd++] = 2;
}

static void emit_dispatch(void)
{
    cmd[ncmd++] = PKT3(0x15, 3);
    cmd[ncmd++] = 240;
    cmd[ncmd++] = 135;
    cmd[ncmd++] = 1;
    cmd[ncmd++] = 1;
}

static void ptr2(uint32_t *ud, const void *p)
{
    uint64_t a = (uint64_t)(uintptr_t)p;
    ud[0] = (uint32_t)a;
    ud[1] = (uint32_t)(a >> 32);
}

static void make_32f_tsharp(uint32_t *t, uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tile, uint32_t dsel)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8);
    t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (4u << 20) | (7u << 26);   /* dfmt=4 (32), nfmt=7 (FLOAT) */
    t[2] = (w - 1u) | ((h - 1u) << 14);
    t[3] = (dsel & 0xFFFu) | ((tile & 0x1Fu) << 20) | (9u << 28);
    t[4] = (pitch - 1u) << 13;
}

static void make_vsharp(uint32_t *v, uint64_t base, uint32_t stride, uint32_t nrec, uint32_t w3)
{
    v[0] = (uint32_t)base;
    v[1] = ((uint32_t)(base >> 32) & 0xFFFu) | ((stride & 0x3FFFu) << 16);
    v[2] = nrec;
    v[3] = w3;
}

static void bind_cb_only(uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t ah)
{
    set_ctx(0x010, 0);
    set_ctx(0x200, 0);
    set_ctx(0x000, 0);
    set_ctx(0x00D, w | (h << 16));
    set_ctx(0x202, 1u << 4);
    set_ctx(0x08E, 0xFu);
    set_ctx(0x318, (uint32_t)(base >> 8));
    set_ctx(0x319, pitch / 8u - 1u);
    set_ctx(0x31A, pitch * ah / 64u - 1u);
    set_ctx(0x31C, (10u << 2) | (0u << 8));
    set_ctx(0x31D, 14u);
}

static void bind_db_target_tile(uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t ah,
                                uint32_t tile, int htile, uint32_t zfunc)
{
    set_ctx(0x202, 0);
    set_ctx(0x08E, 0);
    set_ctx(0x00D, w | (h << 16));
    set_ctx(0x010, 3u | ((tile & 7u) << 20) | (htile ? (1u << 29) : 0u));
    set_ctx(0x014, (uint32_t)(base >> 8));
    set_ctx(0x016, ((pitch / 8u - 1u) & 0x7FFu) | (((ah / 8u - 1u) & 0x7FFu) << 11));
    set_ctx(0x200, 2u | 4u | ((zfunc & 7u) << 4));
    set_ctx(0x000, 0u);
}

static void emit_db_decompress_tile(uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t ah, uint32_t tile, int n)
{
    set_ctx(0x202, 0);
    set_ctx(0x08E, 0);
    set_ctx(0x00D, w | (h << 16));
    set_ctx(0x010, 3u | ((tile & 7u) << 20) | (1u << 29));
    set_ctx(0x014, (uint32_t)(base >> 8));
    set_ctx(0x016, ((pitch / 8u - 1u) & 0x7FFu) | (((ah / 8u - 1u) & 0x7FFu) << 11));
    set_ctx(0x200, 0u);
    set_ctx(0x000, 0x40u);
    for (int i = 0; i < n; i++) emit_draw();
    set_ctx(0x000, 0u);
}

static void emit_ps_sample_32f(uint64_t cb_base, uint64_t tex_base, uint32_t w, uint32_t h,
                               uint32_t pitch, uint32_t tile, uint32_t dsel, int n)
{
    bind_cb_only(cb_base, 1920, 1080, 1920, 1080);
    uint32_t *tb = &tbl_pool[ntbl++ * 128];
    make_32f_tsharp(tb, tex_base, w, h, pitch, tile, dsel);
    uint32_t ud[16];
    memset(ud, 0, sizeof(ud));
    ptr2(ud, tb);
    set_sh(0x00C, ud, 16);
    for (int i = 0; i < n; i++) emit_draw();
    memset(ud, 0, sizeof(ud));
    set_sh(0x00C, ud, 16);
}

static void init_frame(pm4_frame_t *f, uint32_t budget)
{
    memset(f, 0, sizeof(*f));
    f->mode = PM4_FULL;
    f->readable = host_readable;
    f->clock = host_clock;
    f->budget_us = budget;
    f->max_dwords = 1u << 24;
    f->budget_fine = 1;
    g_cf = f;
}

static int walk_calls(pm4_frame_t *f)
{
    pm4_frame_begin(f);
    for (int c = 0; c < ncall && !f->abort; c++) {
        pm4_call_begin(f);
        pm4_walk_entry(f, cmd + cstart[c], clen[c], 0);
    }
    return f->abort;
}

static const pm4_rt_t *pick_depth(const pm4_frame_t *f, int *zrev_out)
{
    int bz = -1, bd = -1;
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *z = &f->rt[i];
        if (!z->d.depth) continue;
        if (z->score >= 50 && (bz < 0 || z->score > f->rt[bz].score)) bz = (int)i;
        if (z->w >= 640 && (bd < 0 || z->zdraws > f->rt[bd].zdraws)) bd = (int)i;
    }
    if (bz < 0) bz = bd;
    if (bz < 0) return 0;
    const pm4_rt_t *z = &f->rt[bz];
    int zrev = 0;
    if (z->zfunc[1] + z->zfunc[3] + z->zfunc[4] + z->zfunc[6])
        zrev = z->zfunc[4] + z->zfunc[6] > z->zfunc[1] + z->zfunc[3];
    if (zrev_out) *zrev_out = zrev;
    return z;
}

static const pm4_rt_t *find_depth_row(const pm4_frame_t *f, uint64_t base)
{
    for (uint32_t i = 0; i < f->nrt; i++)
        if (f->rt[i].d.depth && f->rt[i].base == base) return &f->rt[i];
    return 0;
}

static void build_t1_frame(void)
{
    stream_reset();

    /* Call 0: Z_main DB 1920x1080 with HTILE (tile=0, LEQUAL normal-Z so zfunc inheritance is observable) */
    call_open();
    bind_db_target_tile(0x08a0000000ull, 1920, 1080, 2048, 1152, 0u, 1, 3u);
    for (int i = 0; i < 80; i++) emit_draw();
    emit_db_decompress_tile(0x08a0000000ull, 1920, 1080, 2048, 1152, 0u, 4);
    emit_ps_sample_32f(0x08c0000000ull, 0x08a0000000ull, 1920, 1080, 2048, 0u, 0x924u, 10);
    call_close();

    /* Call 1: CS reads Z_main (@08a0000000) via V# and writes linear-Z R32_FLOAT (@08b0000000) via V# */
    call_open();
    {
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        make_vsharp(ud + 4, 0x08a0000000ull, 4u, 2048u * 1152u, 0x20024004u);
        make_vsharp(ud + 8, 0x08b0000000ull, 4u, 2048u * 1152u, 0x18024004u);
        set_sh(0x240, ud, 16);
        emit_dispatch();
    }
    call_close();

    /* Call 2: AO / post pass samples R32_FLOAT (@08b0000000, colour Thin_2dThin tile=14, X001 swizzle) via T# */
    call_open();
    emit_ps_sample_32f(0x08c4000000ull, 0x08b0000000ull, 1920, 1080, 2048, 14u, 0x204u, 40);
    call_close();
}

static void assert_t1(const pm4_frame_t *f, const char *tag)
{
    int zrev = -1;
    const pm4_rt_t *win = pick_depth(f, &zrev);
    const pm4_rt_t *zmain = find_depth_row(f, 0x08a0000000ull);
    const pm4_rt_t *r32f  = find_depth_row(f, 0x08b0000000ull);
    CHECK(zmain != 0 && r32f != 0, tag);
    if (!win || win->base != 0x08a0000000ull || (r32f->flags & PM4RT_ZCOPY)) {
        printf("DIAG [%s]: picked=%010llx (tile=%u flags=%04x score=%d zrev=%d) | "
               "Z_main=%010llx (tile=%u flags=%04x score=%d) | R32F=%010llx (tile=%u flags=%04x score=%d zf3=%u)\n",
               tag, win ? (unsigned long long)win->base : 0ull, win ? win->d.tile : 99u,
               win ? win->flags : 0u, win ? win->score : -999, zrev,
               (unsigned long long)zmain->base, zmain->d.tile, zmain->flags, zmain->score,
               (unsigned long long)r32f->base, r32f->d.tile, r32f->flags, r32f->score, r32f->zfunc[3]);
    }
    CHECK(win && win->base == 0x08a0000000ull && zrev == 0, tag);
    CHECK(zmain->score == 80 && !(zmain->flags & PM4RT_HTILE_DIRTY), tag);
    CHECK(!(r32f->flags & PM4RT_ZCOPY) && r32f->zfunc[3] == 0u && r32f->score <= 70, tag);
}

int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *acc = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    rd_reset();
    rd_add(cmd, sizeof(cmd));
    rd_add(tbl_pool, sizeof(tbl_pool));

    /* T1a: Whole-frame walk -- clean Z_main DB 1920x1080 + HTILE vs CS-written R32_FLOAT (tile=14) */
    build_t1_frame();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "T1a walk");
    pm4_rank(f, 1920, 1080);
    assert_t1(f, "T1a whole-frame Z_main vs CS R32F");

    /* T1b: Multi-piece jump-resume walk (pm4_merge_add) across the same frame */
    {
        pm4_resume_t rs;
        memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 32, 1);
        pm4_resume_policy_x(&rs, 1, 1, 1);
        pm4_resume_policy_j(&rs, 1);
        init_frame(f, 400);
        memset(acc, 0, sizeof(*acc));
        int pieces = 0;
        for (;;) {
            f->budget_us = 400;
            pm4_resume_arm(&rs, f);
            rs.wait = 0;
            walk_calls(f);
            pieces++;
            if (pm4_resume_step(&rs, f, acc)) break;
            rs.wait = 0;
            CHECK(pieces < 32, "T1b pieces bound");
        }
        CHECK(rs.result == PM4_RS_DONE && pieces >= 2, "T1b multi-piece completed");
        pm4_rank(acc, 1920, 1080);
        assert_t1(acc, "T1b jump-resume Z_main vs CS R32F");
    }

    /* T2: Z_main read ONLY as V# in CS (not sampled via T#, score=70) vs early-sampled R32_FLOAT (tile=13) */
    stream_reset();
    call_open();
    bind_db_target_tile(0x08a0000000ull, 1920, 1080, 2048, 1152, 0u, 1, 3u);
    for (int i = 0; i < 60; i++) emit_draw();
    emit_db_decompress_tile(0x08a0000000ull, 1920, 1080, 2048, 1152, 0u, 2);
    {
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        make_vsharp(ud + 4, 0x08a0000000ull, 4u, 2048u * 1152u, 0x20024004u);
        make_vsharp(ud + 8, 0x08b0000000ull, 4u, 2048u * 1152u, 0x18024004u);
        set_sh(0x240, ud, 16);
        emit_dispatch();
    }
    emit_ps_sample_32f(0x08c4000000ull, 0x08b0000000ull, 1920, 1080, 2048, 13u, 0x204u, 80);
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "T2 walk");
    pm4_rank(f, 1920, 1080);
    {
        int zrev = -1;
        const pm4_rt_t *win = pick_depth(f, &zrev);
        const pm4_rt_t *r32f = find_depth_row(f, 0x08b0000000ull);
        CHECK(win && win->base == 0x08a0000000ull && win->score == 70 && zrev == 0, "T2 unsampled Z_main wins");
        CHECK(r32f && !(r32f->flags & PM4RT_ZCOPY) && r32f->zfunc[3] == 0u && r32f->score <= 70, "T2 early R32F rejected");
    }

    /* T3: Typed FLOAT V# (RW_DataBuffer<float>, nfmt=7) does not grant PM4RT_ZCOPY even if T# has tile=0 */
    stream_reset();
    call_open();
    bind_db_target_tile(0x08a0000000ull, 1920, 1080, 2048, 1152, 0u, 1, 6u);
    for (int i = 0; i < 60; i++) emit_draw();
    emit_db_decompress_tile(0x08a0000000ull, 1920, 1080, 2048, 1152, 0u, 2);
    emit_ps_sample_32f(0x08c0000000ull, 0x08a0000000ull, 1920, 1080, 2048, 0u, 0x924u, 5);
    {
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        make_vsharp(ud + 4, 0x08a0000000ull, 4u, 2048u * 1152u, 0x20024004u);
        make_vsharp(ud + 8, 0x08c8000000ull, 4u, 2048u * 1152u, 0x18027004u);   /* nfmt=7 (FLOAT) */
        set_sh(0x240, ud, 16);
        emit_dispatch();
    }
    emit_ps_sample_32f(0x08cc000000ull, 0x08c8000000ull, 1920, 1080, 2048, 0u, 0x204u, 10);
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "T3 walk");
    pm4_rank(f, 1920, 1080);
    {
        int zrev = -1;
        const pm4_rt_t *win = pick_depth(f, &zrev);
        const pm4_rt_t *flt = find_depth_row(f, 0x08c8000000ull);
        CHECK(win && win->base == 0x08a0000000ull && zrev == 1, "T3 Z_main beats typed FLOAT V#");
        CHECK(flt && !(flt->flags & PM4RT_ZCOPY), "T3 typed FLOAT V# no ZCOPY");
    }

    /* T4: Positive check -- true raw depth copy with matching DB depth tile (tile=2 == src->d.tile < 8) still wins
       over HTILE_DIRTY src, whereas mismatched depth tile (tile=0 != 2) does not get ZCOPY */
    stream_reset();
    call_open();
    bind_db_target_tile(0x08d0000000ull, 1920, 1080, 2048, 1152, 2u, 1, 3u);
    for (int i = 0; i < 60; i++) emit_draw();
    emit_db_decompress_tile(0x08d0000000ull, 1920, 1080, 2048, 1152, 2u, 2);
    emit_ps_sample_32f(0x08c0000000ull, 0x08d0000000ull, 1920, 1080, 2048, 2u, 0x924u, 5);
    {
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        make_vsharp(ud + 0, 0x08d0000000ull, 4u, 2048u * 1152u, 0x20024004u);
        make_vsharp(ud + 4, 0x08e0000000ull, 4u, 2048u * 1152u, 0x18024004u);
        make_vsharp(ud + 8, 0x08f0000000ull, 4u, 2048u * 1152u, 0x18024004u);
        set_sh(0x240, ud, 16);
        emit_dispatch();
    }
    bind_db_target_tile(0x08d0000000ull, 1920, 1080, 2048, 1152, 2u, 1, 3u);
    for (int i = 0; i < 4; i++) emit_draw();   /* re-dirty HTILE on @08d0000000 */
    emit_ps_sample_32f(0x08c4000000ull, 0x08e0000000ull, 1920, 1080, 2048, 2u, 0x924u, 5);
    emit_ps_sample_32f(0x08c8000000ull, 0x08f0000000ull, 1920, 1080, 2048, 0u, 0x924u, 5);
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "T4 walk");
    pm4_rank(f, 1920, 1080);
    {
        int zrev = -1;
        const pm4_rt_t *win = pick_depth(f, &zrev);
        const pm4_rt_t *ok_cp  = find_depth_row(f, 0x08e0000000ull);
        const pm4_rt_t *bad_cp = find_depth_row(f, 0x08f0000000ull);
        CHECK(win && win->base == 0x08e0000000ull && win->score == 85 && zrev == 0, "T4 matching depth tile=2 ZCOPY wins");
        CHECK(ok_cp && (ok_cp->flags & PM4RT_ZCOPY), "T4 ok_cp ZCOPY");
        CHECK(bad_cp && !(bad_cp->flags & PM4RT_ZCOPY), "T4 mismatched tile=0!=2 no ZCOPY");
    }

    printf("[PASS] Z411b: CS-derived R32_FLOAT rejected (T1..T4), clean DB depth preserved\n");
    return 0;
}
"""


def main() -> None:
    out = run_host_c("pm4_z411b", SYNTH_C)
    print(out, end="")
    print("ALL Z411B TESTS PASSED")


if __name__ == "__main__":
    main()
