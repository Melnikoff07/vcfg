#!/usr/bin/env python3
"""mv32: 2 x 32-bit FLOAT (32_32 FLOAT) and half-resolution velocity candidates, depth-pyramid look-alike.

C1 gvwide.c: 32_32 FLOAT 960x540 eligible / target_ok (8 bytes per pixel), 32_32 UINT refused, 16_16 unchanged;
   gvw_hyps_sz: a half-res FLOAT target tries 'px*s' (x2) and '-px*s' first, UV / NDC unscaled; display size = gvw_hyps
C2 pm4scan.c TAA detector: a CS binding depth + 32_32 FLOAT levels 960x540 / 480x270 (a (min, max) depth pyramid, as
   CUSA10249 wave5 ev 91) marks them; a TAA-like pass reading that 32_32 is NOT confirmed; a 32_32 FLOAT 960x540 not
   built that way is confirmed (vel_fmt 11); with 16_16 and 32_32 both read the 16_16 is the velocity
C3 gv.c (test_searchmode driver): a 32_32 FLOAT 960x540 target read by a TAA pass becomes a candidate, goes to the
   canvas check with decode 'px*s' (ax 2 = display / target), the readability check covers 8 bytes per pixel; the
   pyramid frame gives no 32_32 candidate. The same scenarios on the base tree (768fdb1): no candidate.
"""
import importlib.util
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
BASE = "768fdb1"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


TAA = load("test_taa")
TAA.BASE = BASE
TAA.OUT = ROOT / "build" / "tests" / "mv32"

GVW = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "gvwide.c"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
int main(void)
{
    ASSERT(gvw_eligible(0, 11, 7, 960, 540, 0x100, 80, 1920, 1080) == GVW_OK);
    ASSERT(gvw_eligible(0, 11, 4, 960, 540, 0x100, 80, 1920, 1080) == GVW_NUM);
    ASSERT(gvw_eligible(0, 5, 7, 960, 540, 0x100, 80, 1920, 1080) == GVW_OK);
    ASSERT(gvw_eligible(0, 12, 7, 960, 540, 0x100, 80, 1920, 1080) == GVW_FMT);
    ASSERT(gvw_target_ok(0, 11, 7, 960, 540, 1024, 544, 1920, 1080) == 1 && gvw_bpp(11, 7) == 8u && gvw_bpp(5, 7) == 4u);
    gvw_dec_t a[GVW_MAXH], b[GVW_MAXH];
    int n = gvw_hyps_sz(0, 11, 7, 1024, 960, 540, 1920, 1080, a, GVW_MAXH);
    ASSERT(n == 8 && !strcmp(a[0].name, "px*s") && a[0].ax == 2.f && a[0].ay == 2.f && !strcmp(a[1].name, "-px*s"));
    ASSERT(!strcmp(a[3].name, "uv") && a[3].ax == 1920.f && a[3].ay == 1080.f);
    int m = gvw_hyps(0, 5, 7, 1920, 1920, 1080, b, GVW_MAXH), m2 = gvw_hyps_sz(0, 5, 7, 1920, 1920, 1080, 1920, 1080, a, GVW_MAXH);
    ASSERT(m == m2 && !memcmp(a, b, sizeof(a[0]) * (size_t)m));
    printf("C1 gvwide: 32_32 FLOAT 960x540 eligible (8 B/px), UINT refused; half-res decodes 'px*s' (x2) and '-px*s' "
           "first, uv unscaled; display size = gvw_hyps (%d decodes)\n", m);
    return 0;
}
"""

PM4 = TAA.PM4.split("int main(int argc, char **argv)")[0] + r"""
#define V32  0x1530000000ull
#define V32b 0x1531000000ull
#define V32c 0x1532000000ull
#define Z32h 0x1533000000ull
/* 1: pyramid CS (depth + 32_32 960x540 / 480x270 + 32 960x540) then a TAA-like pass reading the 32_32 960x540
   2: the same TAA-like pass reading a 32_32 960x540 that no pyramid builds; 3: it reads 16_16 1920 and 32_32 960 */
static void build32(int kind)
{
    ncmd = 0; ntbl = 0;
    memset(tbl, 0, sizeof(tbl));
    tx_t mat[1] = { { MAT, 10, 0, 1024, 1024 } };
    cbs(0xFFFu); bind_cb(0, COL, 12, 7); bind_cb(1, NRM, 10, 0); bind_cb(2, ALB, 10, 0); db(Z, 1);
    for (int d = 0; d < 130; d++) { if (!(d & 7)) ud_ptr(0x00C, table(mat, 1)); draw(); }
    db(Z, 0);
    if (kind == 1) {
        tx_t py[5] = { { Z, 4, 7, 1920, 1080 }, { V32, 11, 7, 960, 540 }, { Z32h, 4, 7, 960, 540 },
                       { V32b, 11, 7, 480, 270 }, { V32c, 11, 7, 240, 135 } };
        ud_ptr(0x240, table(py, 5)); dispatch();
    }
    if (kind == 3) { cbs(0xFu); bind_cb(0, VEL, 5, 7); db(Z, 1); uint32_t z0[2] = { 0, 0 }; sh(0x00C, z0, 2); draw(); db(Z, 0); }
    tx_t taa[5] = { { COL, 12, 7, 1920, 1080 }, { HIST, 12, 7, 1920, 1080 }, { Z, 4, 7, 1920, 1080 }, { V32, 11, 7, 960, 540 },
                    { VEL, 5, 7, 1920, 1080 } };
    cbs(0xFu); bind_cb(0, OUT, 12, 7); ud_ptr(0x00C, table(taa, kind == 3 ? 5 : 4)); draw();
    tx_t c[1] = { { OUT, 12, 7, 1920, 1080 } };
    cbs(0xFu); bind_cb(0, HIST, 12, 7); ud_ptr(0x00C, table(c, 1)); draw();
}
int main(void)
{
    int b;
    build32(1); walk(&F, 1); b = pm4_taa_finalize(&F);
    printf("C2 pyramid 32_32: records %u, pyramid levels %u, best %d\n", F.ntaa, F.ntaa_pyr, b);
    ASSERT(F.ntaa_pyr >= 1 && b < 0);
    build32(2); walk(&F, 1); b = pm4_taa_finalize(&F);
    printf("C2 32_32 FLOAT 960x540 velocity: best %d vel %010llx fmt %u %ux%u\n", b, b >= 0 ? (unsigned long long)F.taa[b].vel : 0ull,
           b >= 0 ? F.taa[b].vel_fmt : 0, b >= 0 ? F.taa[b].vel_w : 0, b >= 0 ? F.taa[b].vel_h : 0);
    ASSERT(b >= 0 && F.taa[b].vel == V32 && F.taa[b].vel_fmt == 11 && F.taa[b].vel_w == 960);
    build32(3); walk(&F, 1); b = pm4_taa_finalize(&F);
    ASSERT(b >= 0 && F.taa[b].vel == VEL && F.taa[b].vel_fmt == 5);
    printf("C2 16_16 and 32_32 read: velocity = the 16_16\n");
    return 0;
}
"""

GV_MAIN = r"""
#define T_COL   (SIM_GPU_BASE + (40ull << 20))
#define T_OUT   (SIM_GPU_BASE + (76ull << 20))
#define T_HIST  (SIM_GPU_BASE + (85ull << 20))
#define T_V32   SIM_VEL_ADDR
#define T_V32B  (SIM_GPU_BASE + (32ull << 20))
static void tshw(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h)
{
    memset(t, 0, 64);
    t[0] = (uint32_t)(base >> 8); t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14); t[3] = (14u << 20) | (9u << 28); t[4] = (((w + 63u) & ~63u) - 1u) << 13;
}
static void emit_ptr(uint32_t *dcb, uint32_t *n, uint32_t off, const void *p)
{
    uint64_t a = (uint64_t)(uintptr_t)p;
    dcb[(*n)++] = PKT3_RAW(0x76, 2); dcb[(*n)++] = off; dcb[(*n)++] = (uint32_t)a; dcb[(*n)++] = (uint32_t)(a >> 32);
}
/* taa 1: G-buffer + Z, 32_32 FLOAT 960x540 velocity pass (CB, depth test), TAA resolve reading it + copy to history;
   taa 0: the 32_32 is a (min, max) depth pyramid level (CS with depth + 2 levels) and only that CS binds it */
static uint32_t build_frame(uint32_t *dcb, uint32_t *tb, int taa)
{
    uint32_t n = 0;
    emit_depth(dcb, &n, SIM_Z_ADDR);
    emit_cb0(dcb, &n, T_COL, 1920u, 1080u, 10u, 0u);
    emit_draws(dcb, &n, 130);
    memset(tb, 0, 1024);
    if (taa) {
        emit_cb0(dcb, &n, T_V32, 960u, 540u, 11u, 7u);
        emit_draws(dcb, &n, 70);
    }
    emit_ctx(dcb, &n, 0x010u, 0u); emit_ctx(dcb, &n, 0x200u, 0u);
    if (!taa) {
        tshw(tb + 128, SIM_Z_ADDR, 4u, 7u, 1920u, 1080u);
        tshw(tb + 144, T_V32, 11u, 7u, 960u, 540u);
        tshw(tb + 160, T_V32B, 11u, 7u, 480u, 270u);
        emit_ptr(dcb, &n, 0x240u, tb + 128);
        dcb[n++] = PKT3_RAW(0x15, 3); dcb[n++] = 15u; dcb[n++] = 1u; dcb[n++] = 1u; dcb[n++] = 1u;
    }
    tshw(tb, T_COL, 10u, 0u, 1920u, 1080u);
    tshw(tb + 16, T_HIST, 10u, 0u, 1920u, 1080u);
    tshw(tb + 32, SIM_Z_ADDR, 4u, 7u, 1920u, 1080u);
    tshw(tb + 48, T_V32, 11u, 7u, 960u, 540u);
    emit_cb0(dcb, &n, T_OUT, 1920u, 1080u, 10u, 0u);
    emit_ptr(dcb, &n, 0x00Cu, tb);
    emit_draws(dcb, &n, 1);
    tshw(tb + 80, T_OUT, 10u, 0u, 1920u, 1080u);
    emit_cb0(dcb, &n, T_HIST, 1920u, 1080u, 10u, 0u);
    emit_ptr(dcb, &n, 0x00Cu, tb + 80);
    emit_draws(dcb, &n, 1);
    emit_ptr(dcb, &n, 0x00Cu, NULL);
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
        g_now += 10000u; gv_io_tick(); g_now += 500000u; gv_io_tick();
    }
}
int main(int argc, char **argv) {
    if (argc > 1) snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argv[1]);
    const char *only = argc > 2 ? argv[2] : "";
    size_t pool_words = 64u * 1024u;
    uint32_t *pool = (uint32_t *)calloc(pool_words, sizeof(uint32_t));
    ASSERT(pool != NULL);
    g_host_lo1 = (uintptr_t)pool; g_host_hi1 = g_host_lo1 + pool_words * sizeof(uint32_t);
    uint32_t *dcb = pool, *tb = pool + 32768u;
    uint32_t nd = build_frame(dcb, tb, !strcmp(only, "TAA"));
    reset_runtime("CUSA10249", "01.09", "* min=30\n", NULL, NULL);
    scans(dcb, nd, 3);
    int strict = -1;
    {   /* MV32-b: a px-scale decode of the own grid gets the strict 0.5 check (gv_mvfg_wide_strict) */
        uint32_t tt[8], by = 0, gen = 0; uint64_t ad = 0; float sc = 0.f;
        if (V.ok && gv_mvfg_target(tt, &ad, &by, &gen, &sc)) strict = gv_mvfg_wide_strict();
    }
    printf("DECIDE %s: V.ok %d V.addr %010llx wide %d dec '%s' ax %.2f strict %d ncand %d", only, (int)V.ok,
           (unsigned long long)V.addr, (int)V.wide, V.dec.name, (double)V.dec.ax, strict, g_mvc_n);
    for (int k = 0; k < g_mvc_n; k++) printf(" [%010llx fmt %u %ux%u %d]", (unsigned long long)g_mvc[k].base, g_mvc[k].d.fmt,
                                             g_mvc[k].w, g_mvc[k].h, g_mvc[k].score);
    printf("\nLOG-BEGIN %s\n%s\nLOG-END %s\n", only, g_log, only);
    free(pool);
    return 0;
}
"""


def main() -> None:
    print(TAA.run_c("gvw_new", GVW, [str(SRC)]).strip())
    print(TAA.run_c("pm4_new", PM4, [str(SRC)], ["-DTAA_NEW"]).strip())
    sm = load("test_searchmode")
    TAA.GV_MAIN = GV_MAIN
    new = TAA.gv_driver(ROOT, True, sm)
    base = TAA.gv_driver(TAA.base_tree(), False, sm)
    dn, ln = TAA.split(TAA.gv_run(new, "TAA"), "TAA")
    print("C3 new, 32_32 velocity read by TAA: " + dn)
    assert "V.ok 1 V.addr 1101400000 wide 1 dec 'px*s' ax 2.00 strict 1" in dn, dn   # MV32-b: strict 0.5 check
    assert any("GVP mv cand 0: 1101400000 32_32 FLOAT 960x540" in x for x in ln)
    assert any("GV TAA pass:" in x and "32_32 FLOAT 960x540" in x for x in ln)
    dp, lp = TAA.split(TAA.gv_run(new, "PYR"), "PYR")
    print("C3 new, 32_32 depth pyramid level: " + dp)
    assert "ncand 0" in dp and not any("GV TAA pass:" in x for x in lp), dp
    db, _ = TAA.split(TAA.gv_run(base, "TAA"), "TAA")
    print(f"C3 base {BASE}, 32_32 velocity read by TAA: " + db)
    assert "V.ok 0" in db and "ncand 0" in db, "the base already takes it?"
    print("test_mv32: OK")


if __name__ == "__main__":
    main()
