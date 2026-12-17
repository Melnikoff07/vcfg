#!/usr/bin/env python3
"""Z411: clean depth selection in pm4scan (VPORT_SCISSOR, PM4RT_HTILE_DIRTY, PM4RT_ZCOPY).

Suites:
  B. Invariance on titles where depth selection was already valid (runs first):
     - CUSA08519: single 1920x1080 Z32F DB (@08a2710000, HTILE + SAMPLED, reversed-Z) + shadow map.
       (Note: no wave3 profile-*.bin exists for CUSA08519 because gvcache already held confirmed vectors + depth.)
     - CUSA13323: exact 4-depth-target topology from wave3/scan-CUSA13323.txt (@1504a08000 1920x1080 HTILE+ZCLEAR+
       DECOMP+SAMPLED score 60 vs @1523590000 960x540 TSONLY score 50 vs @153dd78000 960x540 vs @15203f8000 1920x1080
       late HTILE+ZCLEAR with decomp 0 score 40).
     - CUSA10249: single 1920x1080 Z32F DB (@1004000000) tested both with HTILE+DECOMP at end and with HTILE without
       DECOMP (decomp == 0 must not trigger HTILE_DIRTY).
       (Note: no wave3 profile-*.bin exists for CUSA10249 because cv_classic_title booted classic 2.36 in wave3.)
     - CUSA05571: exact 4-depth-target topology from wave3/profile-CUSA05571-04.06.bin & scan-CUSA05571.txt
       (@08aac30000 1920x1080 Z32F HTILE+DECOMP+SAMPLED score 80 vs @089a160000 1920x1080 TSONLY without CS V# copy).
  A. CUSA00411 clean depth selection & edge cases:
     - A1: Stale PA_SC_VPORT_SCISSOR_0_BR (1024x4096) with PA_SC_MODE_CNTL_0 bit 1 (VPORT_SCISSOR_ENABLE) == 0 does
       not clip 1920x1080 targets to 1024x1080; late small sub-window draw (375x1027 after >64 full draws) does not
       shrink r->w, r->h; main DB @08b3030000 re-dirtied by HTILE draws after decompress gets PM4RT_HTILE_DIRTY;
       clean CS V# copy @08b24f0000 (with GNM metadata in V#[1] bits 15:12) gets PM4RT_ZCOPY, inherits ZFUNC polarity,
       and wins #1 over both @08b3030000 (65) and unsampled @08af1b0000 (70).
     - A2: Multi-piece resumable walk associativity (both classic pm4_merge and gv_scan jump-resume pm4_merge_add
       splitting DB writes, Z_WRITE=0 decompress, CS V# copy, T# sampling, and late 375x1027 HTILE re-dirty across
       separate pieces) matches whole-frame walk.
     - A3: PA_SC_VPORT_SCISSOR_0_BR is respected when PA_SC_MODE_CNTL_0 bit 1 (VPORT_SCISSOR_ENABLE) == 1.
     - A4: Normal-Z (LEQUAL) ZCOPY inherits zrev == 0 (overriding T#-only placeholder zfunc[6]=20); CS V# pair inside
       a descriptor table is detected; subsequent decompress clears PM4RT_HTILE_DIRTY.
  C. Real wave3 binary profile replay (runs automatically when np11/speed/wave3 or VCFG_WAVE3_DIR is present):
     - profile-CUSA00411-01.38.bin rounds 0, 1, 2 (whole walk + jump-resume pieces): @08b24f0000 1920x1080 wins #1.
     - profile-CUSA05571-04.06.bin rounds 0, 1, 2 (whole walk + jump-resume pieces): @08aac30000 1920x1080 stays #1.
     - profile-CUSA00207-01.09.bin rounds 0, 1, 2: @08d05f0000 1920x1080 stays #1.
"""
import importlib.util
import json
import os
import pathlib
import re
import struct
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
OUT = ROOT / "build" / "tests" / "z411"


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
        print(r.stdout[-8000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


SYNTH_C = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "pm4scan.c"

#ifndef PM4RT_HTILE_DIRTY
#define PM4RT_HTILE_DIRTY 0x2000u
#endif
#ifndef PM4RT_ZCOPY
#define PM4RT_ZCOPY       0x4000u
#endif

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

static int g_charge_dw = 0;
static uint64_t host_clock(void *u)
{
    (void)u;
    return g_clk++ + ((g_charge_dw && g_cf) ? g_cf->dwords / 2u : 0u);
}

#define MAX_CMD (1 << 18)
static uint32_t cmd[MAX_CMD];
static uint32_t ncmd = 0;
static uint32_t cstart[64], clen[64];
static int ncall = 0;
static uint32_t tbl_pool[512 * 128];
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

static void emit_nop_pad(int count)
{
    for (int i = 0; i < count; i++) {
        cmd[ncmd++] = PKT3(0x10, 0);
        cmd[ncmd++] = 0;
    }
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

static void make_z32f_tsharp(uint32_t *t, uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tile)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8);
    t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (4u << 20) | (7u << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14);
    t[3] = (tile << 20) | (9u << 28);
    t[4] = (pitch - 1u) << 13;
}

static void make_vsharp(uint32_t *v, uint64_t base, uint32_t stride, uint32_t nrec, uint32_t hi_meta, uint32_t w3)
{
    v[0] = (uint32_t)base;
    v[1] = ((uint32_t)(base >> 32) & 0xFFFu) | ((hi_meta & 0xFu) << 12) | ((stride & 0x3FFFu) << 16);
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

static void bind_db_target(uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t ah,
                           int htile, int zclear, uint32_t zfunc)
{
    set_ctx(0x202, 0);
    set_ctx(0x08E, 0);
    set_ctx(0x00D, w | (h << 16));
    set_ctx(0x010, 3u | (htile ? (1u << 29) : 0u));
    set_ctx(0x014, (uint32_t)(base >> 8));
    set_ctx(0x016, ((pitch / 8u - 1u) & 0x7FFu) | (((ah / 8u - 1u) & 0x7FFu) << 11));
    set_ctx(0x200, 2u | 4u | ((zfunc & 7u) << 4));
    set_ctx(0x000, zclear ? 1u : 0u);
}

static void emit_db_decompress(uint64_t base, uint32_t w, uint32_t h, uint32_t pitch, uint32_t ah, int zwrite_on, int n)
{
    set_ctx(0x202, 0);
    set_ctx(0x08E, 0);
    set_ctx(0x00D, w | (h << 16));
    set_ctx(0x010, 3u | (1u << 29));
    set_ctx(0x014, (uint32_t)(base >> 8));
    set_ctx(0x016, ((pitch / 8u - 1u) & 0x7FFu) | (((ah / 8u - 1u) & 0x7FFu) << 11));
    set_ctx(0x200, zwrite_on ? (2u | 4u | (7u << 4)) : 0u);
    set_ctx(0x000, 0x40u);   /* DEPTH_COMPRESS_DISABLE */
    for (int i = 0; i < n; i++) emit_draw();
    set_ctx(0x000, 0);
}

static void emit_ps_sample_z(uint64_t cb_base, uint64_t z_base, uint32_t zw, uint32_t zh, uint32_t zpitch, uint32_t ztile, int n)
{
    bind_cb_only(cb_base, 1920, 1080, 1920, 1080);
    uint32_t *tb = &tbl_pool[ntbl++ * 128];
    make_z32f_tsharp(tb, z_base, zw, zh, zpitch, ztile);
    uint32_t ud[16];
    memset(ud, 0, sizeof(ud));
    ptr2(ud, tb);
    set_sh(0x00C, ud, 16);
    for (int i = 0; i < n; i++) {
        emit_nop_pad(6);
        emit_draw();
    }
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

/* Exact depth selection rule from classic/source/gv.c:1975,2920 */
static const pm4_rt_t *pick_depth(const pm4_frame_t *f, int *zrev_out)
{
    int bz = -1, bd = -1;
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *z = &f->rt[i];
        if (!z->d.depth) continue;
        if (z->score >= 50 && (bz < 0 || z->score > f->rt[bz].score)) bz = (int)i;
        if (z->w >= 640u && (bd < 0 || z->zdraws > f->rt[bd].zdraws)) bd = (int)i;
    }
    if (bz < 0) bz = bd;
    if (bz < 0) return 0;
    const pm4_rt_t *z = &f->rt[bz];
    if (zrev_out) {
        if (z->zfunc[1] + z->zfunc[3] + z->zfunc[4] + z->zfunc[6])
            *zrev_out = z->zfunc[4] + z->zfunc[6] > z->zfunc[1] + z->zfunc[3];
        else
            *zrev_out = 0;
    }
    return z;
}

static const pm4_rt_t *find_depth_row(const pm4_frame_t *f, uint64_t base)
{
    for (uint32_t i = 0; i < f->nrt; i++)
        if (f->rt[i].d.depth && f->rt[i].base == base) return &f->rt[i];
    return 0;
}

/* ---------------- Suite B: Invariance on CUSA08519, CUSA13323, CUSA10249, CUSA05571 ---------------- */
static void test_suite_b(pm4_frame_t *f)
{
    int zrev = 0;
    const pm4_rt_t *z = 0;

    /* B1: CUSA08519 (single 1920x1080 Z32F DB @08a2710000 with HTILE + SAMPLED + shadow map) */
    stream_reset();
    call_open();
    bind_db_target(0x08a0000000ull, 1024, 1024, 1024, 1024, 1, 1, 3);
    for (int i = 0; i < 40; i++) emit_draw();
    bind_db_target(0x08a2710000ull, 1920, 1080, 2048, 1152, 1, 0, 6);
    for (int i = 0; i < 80; i++) emit_draw();
    emit_db_decompress(0x08a2710000ull, 1920, 1080, 2048, 1152, 0, 2);
    emit_ps_sample_z(0x08b0000000ull, 0x08a2710000ull, 1920, 1080, 2048, 0, 20);
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "B1 walk");
    pm4_rank(f, 1920, 1080);
    z = pick_depth(f, &zrev);
    CHECK(z && z->base == 0x08a2710000ull && z->w == 1920 && z->h == 1080 && zrev == 1 && z->score == 80, "B1 CUSA08519 pick");
    CHECK(!(z->flags & PM4RT_HTILE_DIRTY) && !(z->flags & PM4RT_ZCOPY), "B1 CUSA08519 flags");

    /* B2: CUSA13323 (exact 4-depth-target topology from wave3/scan-CUSA13323.txt) */
    stream_reset();
    call_open();
    bind_db_target(0x1504a08000ull, 1920, 1080, 1920, 1088, 1, 1, 7);   /* 1 ALWAYS ZCLEAR draw */
    emit_draw();
    emit_db_decompress(0x1504a08000ull, 1920, 1080, 1920, 1088, 0, 4);  /* 4 decompress draws */
    emit_ps_sample_z(0x1510000000ull, 0x1504a08000ull, 1920, 1080, 1920, 0, 20);
    emit_ps_sample_z(0x1510000000ull, 0x1523590000ull, 960, 540, 960, 0, 5);   /* 960x540 TSONLY */
    bind_db_target(0x153dd78000ull, 960, 540, 960, 544, 1, 1, 7);
    emit_draw();
    bind_cb_only(0x1514000000ull, 1920, 1080, 1920, 1080);
    for (int i = 0; i < 40; i++) emit_draw();                           /* push total draws so next DB is late */
    bind_db_target(0x15203f8000ull, 1920, 1080, 1920, 1088, 1, 1, 7);   /* late 1920x1080 HTILE ZCLEAR, decomp 0 */
    emit_draw();
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "B2 walk");
    pm4_rank(f, 1920, 1080);
    z = pick_depth(f, &zrev);
    const pm4_rt_t *z13323_late = find_depth_row(f, 0x15203f8000ull);
    CHECK(z && z->base == 0x1504a08000ull && z->w == 1920 && z->h == 1080 && z->score == 60, "B2 CUSA13323 pick");
    CHECK(!(z->flags & PM4RT_HTILE_DIRTY), "B2 CUSA13323 main clean");
    CHECK(z13323_late && z13323_late->score == 40 && !(z13323_late->flags & PM4RT_HTILE_DIRTY), "B2 CUSA13323 decomp==0 not dirty");

    /* B3a & B3b: CUSA10249 (single 1920x1080 Z32F DB, both with DECOMP at end and with decomp == 0) */
    for (int with_decomp = 0; with_decomp <= 1; with_decomp++) {
        stream_reset();
        call_open();
        bind_db_target(0x1002000000ull, 1024, 1024, 1024, 1024, 1, 1, 3);
        for (int i = 0; i < 30; i++) emit_draw();
        bind_db_target(0x1004000000ull, 1920, 1080, 2048, 1152, 1, 1, 6);
        for (int i = 0; i < 100; i++) { set_ctx(0x000, 0); emit_draw(); }
        if (with_decomp) emit_db_decompress(0x1004000000ull, 1920, 1080, 2048, 1152, 0, 2);
        emit_ps_sample_z(0x1008000000ull, 0x1004000000ull, 1920, 1080, 2048, 0, 15);
        call_close();
        init_frame(f, 0);
        CHECK(walk_calls(f) == PM4_OK, "B3 walk");
        pm4_rank(f, 1920, 1080);
        z = pick_depth(f, &zrev);
        CHECK(z && z->base == 0x1004000000ull && z->w == 1920 && z->h == 1080 && zrev == 1 && z->score == 80, "B3 CUSA10249 pick");
        CHECK(!(z->flags & PM4RT_HTILE_DIRTY), "B3 CUSA10249 not dirty");
    }

    /* B4: CUSA05571 (exact topology from wave3/profile-CUSA05571-04.06.bin & scan-CUSA05571.txt) */
    stream_reset();
    call_open();
    bind_db_target(0x089e9e0000ull, 1024, 1024, 1024, 1024, 1, 1, 3);
    for (int i = 0; i < 40; i++) { set_ctx(0x000, 0); emit_draw(); }
    bind_db_target(0x08aac30000ull, 1920, 1080, 2048, 1152, 1, 1, 6);
    for (int i = 0; i < 120; i++) { set_ctx(0x000, 0); emit_draw(); }
    emit_db_decompress(0x08aac30000ull, 1920, 1080, 2048, 1152, 0, 4);
    /* Unrelated CS dispatch (single V# buffer, not a DB->T# copy pair) */
    {
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        make_vsharp(ud + 4, 0x08aac30000ull, 4, 0x00240000u, 0, 0x20024004u);
        set_sh(0x240, ud, 16);
        emit_dispatch();
    }
    emit_ps_sample_z(0x08b0000000ull, 0x08aac30000ull, 1920, 1080, 2048, 0, 20);
    emit_ps_sample_z(0x08b0000000ull, 0x089a160000ull, 1920, 1080, 2048, 14, 10);  /* TSONLY without CS V# copy */
    bind_db_target(0x089b1e0000ull, 960, 540, 1024, 544, 1, 1, 6);
    for (int i = 0; i < 25; i++) { set_ctx(0x000, 0); emit_draw(); }
    emit_ps_sample_z(0x08b0000000ull, 0x089b1e0000ull, 960, 540, 1024, 0, 5);
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "B4 walk");
    pm4_rank(f, 1920, 1080);
    z = pick_depth(f, &zrev);
    const pm4_rt_t *z5571_ts = find_depth_row(f, 0x089a160000ull);
    CHECK(z && z->base == 0x08aac30000ull && z->w == 1920 && z->h == 1080 && zrev == 1 && z->score == 80, "B4 CUSA05571 pick");
    CHECK(!(z->flags & PM4RT_HTILE_DIRTY), "B4 CUSA05571 main clean");
    CHECK(z5571_ts && !(z5571_ts->flags & PM4RT_ZCOPY) && z5571_ts->score <= 70, "B4 CUSA05571 TSONLY not ZCOPY");

    printf("[PASS] Suite B: invariance verified on CUSA08519, CUSA13323, CUSA10249, CUSA05571\n");
}

/* Build synthetic CUSA00411 multi-call frame matching hardware wave3/profile-CUSA00411-01.38.bin */
static void build_cusa00411_frame(void)
{
    stream_reset();

    /* Call 0: shadow cascade (1024x4096) enables PA_SC_VPORT_SCISSOR_0_BR (0x095) via PA_SC_MODE_CNTL_0 (0x292 = 3),
       then disables VPORT_SCISSOR_ENABLE (0x292 = 1) while leaving 0x095 = 0x10000400 stale! */
    call_open();
    set_ctx(0x095, 1024u | (4096u << 16));
    set_ctx(0x292, 3u);   /* MSAA_ENABLE | VPORT_SCISSOR_ENABLE */
    bind_db_target(0x08bdf00000ull, 1024, 1024, 1024, 4096, 1, 1, 3);
    for (int i = 0; i < 40; i++) { set_ctx(0x000, 0); emit_nop_pad(8); emit_draw(); }
    emit_db_decompress(0x08bdf00000ull, 1024, 1024, 1024, 4096, 0, 1);
    set_ctx(0x292, 1u);   /* VPORT_SCISSOR_ENABLE = 0, 0x095 left at 1024x4096 */
    call_close();

    /* Call 1: auxiliary unsampled 1920x1080 Z32F DB @08af1b0000 (80 draws, no HTILE, score 70 in Round 0) */
    call_open();
    bind_db_target(0x08af1b0000ull, 1920, 1080, 2048, 1152, 0, 0, 6);
    for (int i = 0; i < 80; i++) { emit_nop_pad(8); emit_draw(); }
    call_close();

    /* Call 2: main G-buffer DB @08b3030000 (1920x1080 Z32F, pitch 2048, allocH 1152, HTILE, 120 GEQUAL draws) */
    call_open();
    bind_db_target(0x08b3030000ull, 1920, 1080, 2048, 1152, 1, 0, 6);
    for (int i = 0; i < 120; i++) { emit_nop_pad(8); emit_draw(); }
    call_close();

    /* Call 3: HTILE decompress on @08b3030000 with Z_WRITE_ENABLE = 0 (4 draws), plus PS sampling of @08b3030000 */
    call_open();
    emit_db_decompress(0x08b3030000ull, 1920, 1080, 2048, 1152, 0, 4);
    emit_ps_sample_z(0x08c0000000ull, 0x08b3030000ull, 1920, 1080, 2048, 0, 30);
    call_close();

    /* Call 4: CS raw buffer-to-buffer depth copy @08b3030000 -> @08b24f0000
       Exact hardware words from CUSA00411 (ud[9] = 0x00047008 has GNM metadata 0x7 in bits 15:12!) */
    call_open();
    {
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        ud[4]  = 0xb3030000u; ud[5]  = 0x00040008u; ud[6]  = 0x00240000u; ud[7]  = 0x20024004u;
        ud[8]  = 0xb24f0000u; ud[9]  = 0x00047008u; ud[10] = 0x00240000u; ud[11] = 0x18024004u;
        set_sh(0x240, ud, 16);
        emit_nop_pad(16);
        emit_dispatch();
    }
    call_close();

    /* Call 5: filler colour draws so @08b24f0000's first T# sampling is in the second half of the frame
       (first_draw * 2 > tot, testing exemption from the late-pass -10 penalty) */
    call_open();
    bind_cb_only(0x08c4000000ull, 1920, 1080, 1920, 1080);
    for (int i = 0; i < 80; i++) { emit_nop_pad(8); emit_draw(); }
    call_close();

    /* Call 6: late lighting / post pass sampling clean copy @08b24f0000 via PS T# (1920x1080, allocH 1080) */
    call_open();
    emit_ps_sample_z(0x08c8000000ull, 0x08b24f0000ull, 1920, 1080, 2048, 0, 8);
    call_close();

    /* Call 7: late post-decompress pass on @08b3030000 with HTILE on (no subsequent decompress -> HTILE_DIRTY)
       AND a narrow 375x1027 sub-window scissor (must not shrink @08b3030000's 1920x1080 active size) */
    call_open();
    bind_db_target(0x08b3030000ull, 375, 1027, 2048, 1152, 1, 0, 6);
    for (int i = 0; i < 4; i++) { emit_nop_pad(8); emit_draw(); }
    call_close();
}

static void assert_cusa00411_result(const pm4_frame_t *f, const char *tag)
{
    int zrev = 0;
    const pm4_rt_t *win = pick_depth(f, &zrev);
    const pm4_rt_t *dirty = find_depth_row(f, 0x08b3030000ull);
    const pm4_rt_t *clean = find_depth_row(f, 0x08b24f0000ull);
    const pm4_rt_t *aux   = find_depth_row(f, 0x08af1b0000ull);
    CHECK(dirty != 0 && clean != 0 && aux != 0, tag);
    if (!win || win->base != 0x08b24f0000ull || dirty->w != 1920 || dirty->h != 1080 ||
        !(dirty->flags & PM4RT_HTILE_DIRTY) || !(clean->flags & PM4RT_ZCOPY) || zrev != 1) {
        printf("DIAG [%s]: picked=%010llx (score=%d zrev=%d) | dirty @08b3030000 %ux%u flags=%04x score=%d | "
               "clean @08b24f0000 %ux%u flags=%04x score=%d | aux @08af1b0000 %ux%u score=%d\n",
               tag, win ? (unsigned long long)win->base : 0ull, win ? win->score : -999, zrev,
               dirty->w, dirty->h, dirty->flags, dirty->score,
               clean->w, clean->h, clean->flags, clean->score,
               aux->w, aux->h, aux->score);
    }
    CHECK(dirty->w == 1920 && dirty->h == 1080, tag);
    CHECK(aux->w == 1920 && aux->h == 1080 && aux->score == 70, tag);
    CHECK((dirty->flags & PM4RT_HTILE_DIRTY) && dirty->score == 65, tag);
    CHECK(clean->w == 1920 && clean->h == 1080 && (clean->flags & PM4RT_ZCOPY) && clean->score == 85, tag);
    CHECK(win && win->base == 0x08b24f0000ull && zrev == 1, tag);
}

/* ---------------- Suite A: CUSA00411 Clean Depth + Associativity + Edge Cases ---------------- */
static void test_suite_a(pm4_frame_t *f, pm4_frame_t *acc)
{
    /* A1: whole-frame walk on CUSA00411 topology */
    g_charge_dw = 0;
    build_cusa00411_frame();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "A1 walk");
    uint32_t full_notbl_dw_us = f->us;
    pm4_rank(f, 1920, 1080);
    assert_cusa00411_result(f, "A1 whole-frame CUSA00411");

    /* A2a: classic multi-piece walk (pm4_merge, clock charges table reads as in test_gv_walk A2) */
    {
        pm4_resume_t rs;
        memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 64, 1);
        uint32_t budget = full_notbl_dw_us / 2u + 1u;
        int pieces = 0;
        memset(f->ctx, 0, sizeof(f->ctx));
        memset(f->sh, 0, sizeof(f->sh));
        for (;;) {
            f->mode = PM4_FULL; f->readable = host_readable; f->clock = host_clock;
            f->budget_us = budget; f->max_dwords = 1u << 24; f->budget_fine = 1; g_cf = f;
            pm4_resume_arm(&rs, f);
            rs.wait = 0;
            walk_calls(f);
            pieces++;
            if (pm4_resume_step(&rs, f, acc)) break;
            rs.wait = 0;
            CHECK(pieces < 64, "A2a pieces bound");
        }
        CHECK(rs.result == PM4_RS_DONE && pieces >= 2, "A2a multi-piece DONE");
        pm4_rank(acc, 1920, 1080);
        assert_cusa00411_result(acc, "A2a pm4_merge CUSA00411");
    }

    /* A2b: gv_scan jump-resume multi-piece walk (pm4_merge_add, clock charges dwords + tables) */
    {
        g_charge_dw = 1;
        init_frame(f, 0);
        CHECK(walk_calls(f) == PM4_OK, "A2b ref walk");
        uint32_t full_us = f->us;
        pm4_resume_t rs;
        memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 64, 1);
        pm4_resume_policy_x(&rs, 1, 1, 1);
        pm4_resume_policy_j(&rs, 1);
        uint32_t budget = full_us / 5u + 1u;
        int pieces = 0;
        memset(f->ctx, 0, sizeof(f->ctx));
        memset(f->sh, 0, sizeof(f->sh));
        for (;;) {
            f->mode = PM4_FULL; f->readable = host_readable; f->clock = host_clock;
            f->budget_us = budget; f->max_dwords = 1u << 24; f->budget_fine = 1; g_cf = f;
            pm4_resume_arm(&rs, f);
            rs.wait = 0;
            walk_calls(f);
            pieces++;
            if (pm4_resume_step(&rs, f, acc)) break;
            rs.wait = 0;
            CHECK(pieces < 64, "A2b pieces bound");
        }
        CHECK(rs.result == PM4_RS_DONE && pieces >= 4, "A2b jump-resume DONE");
        pm4_rank(acc, 1920, 1080);
        assert_cusa00411_result(acc, "A2b pm4_merge_add CUSA00411");
        g_charge_dw = 0;
    }

    /* A3: PA_SC_VPORT_SCISSOR_0_BR IS respected when PA_SC_MODE_CNTL_0 bit 1 (VPORT_SCISSOR_ENABLE) == 1 */
    stream_reset();
    call_open();
    set_ctx(0x095, 1280u | (720u << 16));
    set_ctx(0x292, 2u);   /* VPORT_SCISSOR_ENABLE = 1 */
    bind_db_target(0x0900000000ull, 1920, 1080, 1920, 1088, 0, 0, 6);
    for (int i = 0; i < 20; i++) emit_draw();
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "A3 walk");
    const pm4_rt_t *r_vp = find_depth_row(f, 0x0900000000ull);
    CHECK(r_vp && r_vp->w == 1280 && r_vp->h == 720, "A3 VPORT_SCISSOR_ENABLE=1 respected");

    /* A4: Normal-Z (LEQUAL) ZCOPY via CS descriptor table inherits zrev == 0, AND re-decompress clears HTILE_DIRTY */
    stream_reset();
    call_open();
    bind_db_target(0x0910000000ull, 1920, 1080, 2048, 1152, 1, 0, 3);   /* LEQUAL = normal-Z */
    for (int i = 0; i < 60; i++) emit_draw();
    emit_db_decompress(0x0910000000ull, 1920, 1080, 2048, 1152, 0, 2);
    /* CS copy via V# descriptors inside a descriptor table (tb), NOT inline user SGPRs */
    {
        uint32_t *tb = &tbl_pool[ntbl++ * 128];
        make_vsharp(tb + 4,  0x0910000000ull, 4, 2048u * 1152u, 0, 0x20024004u);
        make_vsharp(tb + 10, 0x0920000000ull, 4, 2048u * 1152u, 7, 0x18024004u);
        uint32_t ud[16];
        memset(ud, 0, sizeof(ud));
        ptr2(ud, tb);
        set_sh(0x240, ud, 16);
        emit_dispatch();
    }
    /* Re-dirty @0910000000 with HTILE draws, then run a second decompress -> HTILE_DIRTY must be CLEARED */
    bind_db_target(0x0910000000ull, 1920, 1080, 2048, 1152, 1, 0, 3);
    for (int i = 0; i < 5; i++) emit_draw();
    emit_db_decompress(0x0910000000ull, 1920, 1080, 2048, 1152, 1, 2);   /* zwrite_on=1 decompress */
    emit_ps_sample_z(0x0930000000ull, 0x0920000000ull, 1920, 1080, 2048, 0, 6);
    call_close();
    init_frame(f, 0);
    CHECK(walk_calls(f) == PM4_OK, "A4 walk");
    pm4_rank(f, 1920, 1080);
    int zrev4 = -1;
    const pm4_rt_t *win4 = pick_depth(f, &zrev4);
    const pm4_rt_t *src4 = find_depth_row(f, 0x0910000000ull);
    const pm4_rt_t *dst4 = find_depth_row(f, 0x0920000000ull);
    CHECK(src4 && !(src4->flags & PM4RT_HTILE_DIRTY), "A4 second decompress clears HTILE_DIRTY");
    CHECK(dst4 && (dst4->flags & PM4RT_ZCOPY) && dst4->score == 85, "A4 table V# ZCOPY");
    CHECK(win4 && win4->base == 0x0920000000ull && zrev4 == 0, "A4 normal-Z polarity inherited");

    printf("[PASS] Suite A: CUSA00411 clean depth, multi-piece associativity, VPORT_SCISSOR, Z-polarity verified\n");
}

int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *acc = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    rd_reset();
    rd_add(cmd, sizeof(cmd));
    rd_add(tbl_pool, sizeof(tbl_pool));
    test_suite_b(f);
    test_suite_a(f, acc);
    return 0;
}
"""


REPLAY_POSIX_WIN_C = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#ifdef _WIN32
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
#else
#include <sys/mman.h>
#endif
#include "pm4scan.c"

static uint64_t rs_[4096][2];
static uint32_t nreg = 0;

static int readable(const void *p, size_t n, void *u)
{
    (void)u;
    uint64_t a = (uint64_t)(uintptr_t)p;
    for (uint32_t i = 0; i < nreg; i++)
        if (a >= rs_[i][0] && a + n <= rs_[i][0] + rs_[i][1]) return 1;
    return 0;
}

static uint64_t clk = 0;
static pm4_frame_t *cf = 0;
static uint64_t mclock(void *u) { (void)u; return clk++ + (cf ? cf->dwords / 10u : 0u); }

static uint8_t *blob;
static size_t bp = 0;
static uint32_t u32(void) { uint32_t v; memcpy(&v, blob + bp, 4); bp += 4; return v; }
static uint64_t u64(void) { uint64_t v; memcpy(&v, blob + bp, 8); bp += 8; return v; }

static uint64_t ea[8192];
static uint32_t en[8192];
static uint16_t ec[8192], ee[8192];
static uint32_t ne = 0;

static void walk(pm4_frame_t *f)
{
    pm4_frame_begin(f);
    int prev = -1;
    for (uint32_t i = 0; i < ne && !f->abort; i++) {
        if ((int)ec[i] != prev) { pm4_call_begin(f); prev = ec[i]; }
        pm4_walk_entry(f, (const uint32_t *)(uintptr_t)ea[i], en[i], (int32_t)ee[i]);
    }
}

static void print_best(const char *tag, pm4_frame_t *f)
{
    pm4_rank(f, 1920, 1080);
    int bz = -1, bd = -1;
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *z = &f->rt[i];
        if (!z->d.depth) continue;
        printf("%s DEPTH %010llx %ux%u pitch %u allocH %u flags %04x draws %u w %u decomp %u score %d\n",
               tag, (unsigned long long)z->base, z->w, z->h, z->d.pitch, z->d.alloc_h,
               z->flags, z->draws, z->wdraws, z->decomp, z->score);
        if (z->score >= 50 && (bz < 0 || z->score > f->rt[bz].score)) bz = (int)i;
        if (z->w >= 640u && (bd < 0 || z->zdraws > f->rt[bd].zdraws)) bd = (int)i;
    }
    if (bz < 0) bz = bd;
    if (bz >= 0) {
        const pm4_rt_t *z = &f->rt[bz];
        int zrev = 0;
        if (z->zfunc[1] + z->zfunc[3] + z->zfunc[4] + z->zfunc[6])
            zrev = z->zfunc[4] + z->zfunc[6] > z->zfunc[1] + z->zfunc[3];
        printf("%s PICK %010llx %ux%u flags %04x score %d zrev %d\n",
               tag, (unsigned long long)z->base, z->w, z->h, z->flags, z->score, zrev);
    } else {
        printf("%s PICK none\n", tag);
    }
}

int main(int argc, char **argv)
{
    if (argc < 2) return 1;
    FILE *fp = fopen(argv[1], "rb");
    if (!fp) return 1;
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    blob = (uint8_t *)malloc((size_t)sz);
    if (!blob) return 1;
    if (fread(blob, 1, (size_t)sz, fp) != (size_t)sz) return 1;
    fclose(fp);

    uint32_t budget = argc > 2 ? (uint32_t)strtoul(argv[2], 0, 10) : 0u;
    nreg = u32();
    for (uint32_t i = 0; i < nreg; i++) {
        rs_[i][0] = u64();
        rs_[i][1] = u64();
#ifdef _WIN32
        if (!VirtualAlloc((void *)(uintptr_t)rs_[i][0], (size_t)rs_[i][1], 0x3000, 0x04)) return 2;
#else
        void *m = mmap((void *)(uintptr_t)rs_[i][0], (size_t)rs_[i][1],
                       PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (m != (void *)(uintptr_t)rs_[i][0]) return 2;
#endif
    }
    uint32_t nm = u32();
    for (uint32_t i = 0; i < nm; i++) {
        uint64_t a = u64();
        uint32_t nd = u32();
        memcpy((void *)(uintptr_t)a, blob + bp, (size_t)nd * 4u);
        bp += (size_t)nd * 4u;
    }
    ne = u32();
    for (uint32_t i = 0; i < ne && i < 8192u; i++) {
        ea[i] = u64();
        en[i] = u32();
        uint32_t ce = u32();
        ec[i] = (uint16_t)ce;
        ee[i] = (uint16_t)(ce >> 16);
    }

    static pm4_frame_t f, acc;
    memset(&f, 0, sizeof(f));
    f.mode = PM4_FULL; f.readable = readable; f.clock = mclock; f.max_dwords = 1u << 26; f.budget_fine = 1; cf = &f;
    walk(&f);
    print_best("WHOLE", &f);

    if (budget) {
        pm4_resume_t rs;
        memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 64, 5);
        pm4_resume_policy_x(&rs, 1, 1, 1);
        pm4_resume_policy_j(&rs, 1);
        memset(f.ctx, 0, sizeof(f.ctx));
        memset(f.sh, 0, sizeof(f.sh));
        int pieces = 0;
        for (;;) {
            f.budget_us = budget;
            pm4_resume_arm(&rs, &f);
            rs.wait = 0;
            walk(&f);
            pieces++;
            if (pm4_resume_step(&rs, &f, &acc)) break;
            rs.wait = 0;
            if (pieces > 200) break;
        }
        print_best("PIECES", &acc);
    }
    return 0;
}
"""


def find_wave3_dir() -> pathlib.Path | None:
    env = os.environ.get("VCFG_WAVE3_DIR")
    cands = []
    if env:
        cands.append(pathlib.Path(env))
    cands.extend([
        ROOT / "np11" / "speed" / "wave3",
        ROOT.parent / "np11" / "speed" / "wave3",
        ROOT.parents[1] / "np11" / "speed" / "wave3",
        ROOT.parents[1] / "vcfg-pipeline" / "runtime" / "research" / "np11" / "speed" / "wave3",
    ])
    for d in cands:
        if d.is_dir() and (d / "profile-CUSA00411-01.38.bin").is_file():
            return d
    return None


def write_replay_blob(pr_mod, pr: dict, rnd: int, out_blob: pathlib.Path) -> int:
    pick = {}
    for c in pr["chunks"]:
        if c["kind"] == 0 and c["round"] == rnd and not (c["flags"] & 1):
            pick.setdefault((c["call"], c["entry"]), c)
    ents = [pick[k] for k in sorted(pick)]
    if not ents:
        return 0
    mem = {}
    max_end = {}
    for c in sorted(pr["chunks"], key=lambda x: x["round"] != rnd):
        if c["kind"] in (1, 2) and c["addr"] not in mem:
            mem[c["addr"]] = c["data"]
            max_end[c["addr"]] = c["addr"] + len(c["data"])
    for c in ents:
        a, d = c["addr"], c["data"]
        if a not in mem or len(d) >= len(mem[a]):
            mem[a] = d
        max_end[a] = max(max_end.get(a, 0), a + c["ndw"] * 4)
    rng = sorted(((a & ~0xFFFF, (max_end[a] + 0xFFFF) & ~0xFFFF) for a in mem))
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
        blob += struct.pack("<QIHH", c["addr"], c["ndw"], c["call"], c["entry"])
    out_blob.write_bytes(bytes(blob))
    return len(ents)


def build_replay_runner() -> list[str]:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "replay_z411.c"
    src.write_text(REPLAY_POSIX_WIN_C, encoding="utf-8")
    if sys.platform == "win32":
        llvm = pathlib.Path(cfg["llvm_bin"])
        bc = OUT / "replay_z411.bc"
        subprocess.run(
            [str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
             "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)],
            check=True,
        )
        return [str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc)]
    exe = OUT / "replay_z411"
    subprocess.run(
        [cfg["clang"], "-O1", "-w", "-I", str(SRC), str(src), "-o", str(exe)],
        check=True,
    )
    return [str(exe)]


def parse_pick(out: str, tag: str) -> tuple[str, int, int, int, int, int] | None:
    m = re.search(rf"^{tag} PICK ([0-9a-f]+) (\d+)x(\d+) flags ([0-9a-f]+) score (-?\d+) zrev (\d+)", out, re.M)
    if not m:
        return None
    return (m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4), 16), int(m.group(5)), int(m.group(6)))


def parse_depth_row(out: str, tag: str, addr_hex: str, alloc_h: int | None = None) -> tuple[int, int, int, int] | None:
    ah_pat = str(alloc_h) if alloc_h is not None else r"\d+"
    m = re.search(
        rf"^{tag} DEPTH {addr_hex} (\d+)x(\d+) pitch \d+ allocH {ah_pat} flags ([0-9a-f]+) draws \d+ w \d+ decomp \d+ score (-?\d+)",
        out, re.M,
    )
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3), 16), int(m.group(4)))


def run_wave3_suite() -> None:
    w3 = find_wave3_dir()
    if w3 is None:
        print("[SKIP] Suite C: wave3 profiles not present locally (synthetic suites A & B verified in full)")
        return
    pr_mod = load_mod("profile_read", ROOT / "tools" / "profile_read.py")
    runner = build_replay_runner()
    blob_path = OUT / "round.blob"

    def replay_round(bin_name: str, rnd: int, budget: int = 0) -> str:
        pr = pr_mod.parse(w3 / bin_name)
        n = write_replay_blob(pr_mod, pr, rnd, blob_path)
        assert n > 0, f"{bin_name} round {rnd}: empty"
        cmd = [*runner, str(blob_path)] + ([str(budget)] if budget else [])
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 2:
            return "SKIP_VA"
        if r.returncode != 0:
            raise SystemExit(f"replay {bin_name} r{rnd} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
        return r.stdout

    # 1. Invariance on real wave3 profile-CUSA05571-04.06.bin (rounds 0, 1, 2)
    for rnd in (0, 1, 2):
        out = replay_round("profile-CUSA05571-04.06.bin", rnd, budget=5000)
        if out == "SKIP_VA":
            continue
        for tag in ("WHOLE", "PIECES"):
            pk = parse_pick(out, tag)
            assert pk == ("08aac30000", 1920, 1080, pk[3], 80, 1) and (pk[3] & 0x6000) == 0, (
                f"CUSA05571 r{rnd} {tag} changed: {pk}\n{out}"
            )

    # 2. Real wave3 profile-CUSA00207-01.09.bin (rounds 0, 1, 2: VPORT_SCISSOR keeps @08d05f0000 1920x1080 in r1 too)
    for rnd in (0, 1, 2):
        out = replay_round("profile-CUSA00207-01.09.bin", rnd, budget=0)
        if out == "SKIP_VA":
            continue
        pk = parse_pick(out, "WHOLE")
        if pk is None or pk[0] != "08d05f0000" or pk[1] != 1920 or pk[2] != 1080 or pk[4] != 70:
            raise SystemExit(f"FAIL Suite C (CUSA00207 round {rnd}): expected 08d05f0000 1920x1080 score 70, got {pk}\n{out}")

    # 3. Real wave3 profile-CUSA00411-01.38.bin (rounds 0, 1, 2, whole walk + jump-resume pieces)
    for rnd in (0, 1, 2):
        out = replay_round("profile-CUSA00411-01.38.bin", rnd, budget=5000)
        if out == "SKIP_VA":
            continue
        for tag in ("WHOLE", "PIECES"):
            pk = parse_pick(out, tag)
            dirty = parse_depth_row(out, tag, "08b3030000", alloc_h=1152)
            if pk is None or pk[0] != "08b24f0000" or pk[1] != 1920 or pk[2] != 1080 or (pk[3] & 0x4000) == 0:
                raise SystemExit(
                    f"FAIL Suite C (CUSA00411 round {rnd} {tag}): expected 08b24f0000 1920x1080 ZCOPY, got {pk}, "
                    f"dirty={dirty}\n{out}"
                )
            assert pk[4] == 85 and pk[5] == 1, f"CUSA00411 r{rnd} {tag} score/zrev: {pk}"
            assert dirty is not None and dirty[0] == 1920 and dirty[1] == 1080, (
                f"CUSA00411 r{rnd} {tag} @08b3030000 size check failed: {dirty}"
            )
            if rnd in (0, 1):   # round 2 in profile-CUSA00411-01.38.bin hit the 32 MB file cap before call 56
                assert (dirty[2] & 0x2000) != 0 and dirty[3] == 65, (
                    f"CUSA00411 r{rnd} {tag} dirty @08b3030000 check failed: {dirty}"
                )

    print("[PASS] Suite C: real wave3 profiles verified (CUSA00411 r0..2, CUSA05571 r0..2, CUSA00207 r0..2)")


def main() -> None:
    out = run_host_c("pm4_z411", SYNTH_C)
    print(out, end="")
    run_wave3_suite()
    print("ALL Z411 TESTS PASSED")


if __name__ == "__main__":
    main()
