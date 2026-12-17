#!/usr/bin/env python3
"""camsplit gate (CAMSPLIT_OPUS.md): a camera with no single ViewProj in its buffers.

CUSA00411 binds per-draw constant buffers {World +0x0, WorldView +0x40, WorldViewProj +0x80} (column-major); its only
'ViewProj' (1035933100+0x80) is a projection with an identity view. ViewProj = WorldViewProj * World^-1.
 A. Real CUSA00411 buffers of 3 objects (profile wave6, round 1): cam_detect_vp_split gives the same camera for all 3
    (fx 1.206, 16:9, infinite reversed Z), not camera-relative; the plain detector reads them as 3 different 'cameras'.
 B. Real single-ViewProj buffers of CUSA00207 / 05571 / 10249 / 13323 (test_camfix): 0 split hits (no change).
 C. Synthetic: scaled + rotated Worlds, row and column layouts, standard and reversed Z: the derived matrix equals P * V;
    a View next to a ViewProj gives no hit; split layouts read back through cam_extract_vp_at; gvcache refuses them.
 D. Static: the derived camera is off in gvcam.h unless gv.c turns it on with cam_mv (GVCAM_SPLIT_ON).
"""
import importlib.util
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("test_camfix", HERE / "test_camfix.py")
CF = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CF)
T = CF.T
SRC = T.SRC

TRIPLETS_00411 = [
    "705a463fe0d6213f0000000000000000e0d621bf705a463f000000000000000000000000000000000000803f00000000868322435c881442b77394420000803ff3813fbfb85940bed3ef223f000000001ee2293f3db954be0ffa373f000000000de135bb34c1753fa8638f3e00000000d4522bbff0c01a40c3ae95c20000803f460367bf9b3fcebe14642037d3ef22bf7bed4c3ff617e4be271a35370ffa37bfe7655bbb73c1034019268d36a8638fbe40aa4ebf66efa5408173183ec3ae9542",
    "a38e3cbe5d9f7b3f00000000000000005d9f7bbfa38e3cbe000000000000000000000000000000000000803f0000000077d92243f5b91942121695420000803f2fea653e2b6c8bbe90866f3f000000007b76793fb718863d87f05bbe000000000de135bb34c1753fa8638f3e0000000078b473bfd8af1640f3fc92c20000803fe0ab8a3e0d7f15bf76c86b3790866fbf2e76963f15c90f3ec58058b687f05b3ee7655bbb73c1034019268d36a8638fbe24fd92bf1593a140cf78183ef3fc9242",
    "fc1caf3ebf8f703f0000000000000000bf8f70bffc1caf3e000000000000000000000000000000000000803f00000000b443f942896a3b42f5259b420000803fdc1d9bbe691089be38256a3f00000000b6f7733f5091a8bd054a953e000000000de135bb34c1753fa8638f3e000000005549164234e75c40ab1984c20000803f6a1dbbbeabf712bfa37c663738256abfb325933f4abf34beddf49236054a95bee7655bbb73c1034019268d36a8638fbecf49354239ddec401e96183eab198442",
]

MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static double dabs(double x) { return x < 0 ? -x : x; }
static double sn(double x) { double t = x, s = x; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i) * (2 * i + 1)); s += t; } return s; }
static double cs(double x) { return sn(x + 1.5707963267948966); }
static void mul(const double a[16], const double b[16], double o[16])
{
    for (int r = 0; r < 4; r++) for (int c = 0; c < 4; c++) { double s = 0; for (int k = 0; k < 4; k++) s += a[r*4+k] * b[k*4+c]; o[r*4+c] = s; }
}
static void put(uint32_t *w, uint32_t off, const double m[16], int col)
{
    for (int r = 0; r < 4; r++) for (int c = 0; c < 4; c++) { float f = (float)m[r*4+c]; memcpy(&w[off + (col ? c*4+r : r*4+c)], &f, 4); }
}
static void rot_y(double a, double s, const double t[3], double o[16])   /* scaled rotation about y + translation */
{
    double m[16] = { s*cs(a), 0, s*sn(a), t[0],  0, s, 0, t[1],  -s*sn(a), 0, s*cs(a), t[2],  0, 0, 0, 1 };
    memcpy(o, m, sizeof(m));
}
int main(void)
{
    /* A: real CUSA00411 per-object buffers */
    const uint32_t *tri[3] = { t0, t1, t2 };
    cam_vp_t vs[3];
    double yaw_plain[3] = { 999, 999, 999 };
    for (int i = 0; i < 3; i++) {
        cam_vp_t h[CAM_MAX_HITS];
        int n = cam_detect_vp_split(tri[i], 48, h, CAM_MAX_HITS);
        ASSERT(n >= 1);
        vs[i] = h[0];
        ASSERT(!vs[i].cam_rel && vs[i].zmode == CAM_Z_INF_REV && dabs(vs[i].fx - 1.2063) < 0.002 && dabs(vs[i].aspect - 16.0 / 9.0) < 0.01);
        ASSERT((vs[i].layout & CAM_LAYOUT_SPLIT) && (vs[i].layout & CAM_LAYOUT_SPLIT_COL) && vs[i].off_dw == 32u && CAM_SPLIT_K(vs[i].layout) == -8);
        cam_vp_t back;
        ASSERT(cam_extract_vp_at(tri[i], 48, vs[i].off_dw, vs[i].layout, &back) && dabs(back.yaw_deg - vs[i].yaw_deg) < 1e-9);
        int np = cam_detect_vp(tri[i], 48, h, CAM_MAX_HITS);
        if (np > 0) yaw_plain[i] = h[0].yaw_deg;
    }
    double dmax = 0;
    for (int i = 1; i < 3; i++) for (int k = 0; k < 16; k++) { double d = dabs(vs[i].m_unjit[k] - vs[0].m_unjit[k]); if (d > dmax) dmax = d; }
    ASSERT(dmax < 1e-3);
    printf("A CUSA00411: 3 objects -> one camera (max diff %.2e), yaw %.2f pitch %.2f fx %.4f inf-rev; plain detector yaw %.1f / %.1f / %.1f\n",
           dmax, vs[0].yaw_deg, vs[0].pitch_deg, vs[0].fx, yaw_plain[0], yaw_plain[1], yaw_plain[2]);
    /* B: single-ViewProj buffers: nothing derived */
    cam_vp_t h[CAM_MAX_HITS];
    ASSERT(cam_detect_vp_split(cb00207, sizeof(cb00207) / 4, h, CAM_MAX_HITS) == 0);
    ASSERT(cam_detect_vp_split(cb05571, sizeof(cb05571) / 4, h, CAM_MAX_HITS) == 0);
    ASSERT(cam_detect_vp_split(cb10249, sizeof(cb10249) / 4, h, CAM_MAX_HITS) == 0);
    ASSERT(cam_detect_vp_split(cb13323, sizeof(cb13323) / 4, h, CAM_MAX_HITS) == 0);
    printf("B real single-ViewProj buffers (00207, 05571, 10249, 13323): 0 split hits\n");
    /* C: synthetic */
    for (int col = 0; col <= 1; col++)
        for (int z = 0; z <= 1; z++) {
            double V[16], P[16] = { 1.4, 0, 0, 0,  0, 2.48889, 0, 0,  0, 0, z ? 0 : 1.00002, z ? 0.1 : -0.05,  0, 0, 1, 0 };
            double cpos[3] = { 1520.0, -33.0, 8800.0 }, tw[3] = { 1490.0, -30.0, 8850.0 };
            rot_y(0.7, 1.0, cpos, V);
            double VP[16]; mul(P, V, VP);
            for (int obj = 0; obj < 4; obj++) {
                double W[16], WV[16], WVP[16];
                tw[0] += 3.5 * obj;
                rot_y(0.3 + obj, 0.5 + 0.7 * obj, tw, W);
                mul(V, W, WV); mul(P, WV, WVP);
                static uint32_t buf[64];
                memset(buf, 0, sizeof(buf));
                put(buf, 0, W, col); put(buf, 16, WV, col); put(buf, 32, WVP, col);
                int n = cam_detect_vp_split(buf, 64, h, CAM_MAX_HITS);
                ASSERT(n >= 1);
                double e = 0;
                for (int k = 0; k < 16; k++) { double d = dabs(h[0].m_raw[k] - VP[k]) / (1.0 + dabs(VP[k])); if (d > e) e = d; }
                ASSERT(e < 2e-3);
                cam_cache_ent_t ce; memset(&ce, 0, sizeof(ce));
                ce.ok = 1; ce.addr = 0x1000000ull; ce.bytes = 256; ce.layout = h[0].layout; ce.off_dw = h[0].off_dw; ce.prev_dw = -1;
                char line[200];
                ASSERT(!cam_cache_format(&ce, line, sizeof(line)));
            }
            static uint32_t pv[48];   /* a per-view buffer: View, then ViewProj */
            memset(pv, 0, sizeof(pv));
            put(pv, 0, V, col); put(pv, 16, VP, col);
            ASSERT(cam_detect_vp_split(pv, 48, h, CAM_MAX_HITS) == 0);
            ASSERT(cam_detect_vp(pv, 48, h, CAM_MAX_HITS) >= 1);
        }
    cam_vp_t o;
    ASSERT(!cam_extract_vp_at(t0, 48, 32u, (uint8_t)(CAM_LAYOUT_SPLIT | CAM_LAYOUT_SPLIT_COL | 20u), &o));   /* World past the end */
    printf("C synthetic: scaled / rotated Worlds, row + column, standard + reversed Z -> P * V; View + ViewProj buffer: no split hit; gvcache refuses split\n");
    {   /* CAMSPLIT-b */
        double V[16], P[16] = { 1.4, 0, 0, 0,  0, 2.48889, 0, 0,  0, 0, 0, 0.1,  0, 0, 1, 0 }, VP[16];
        double cpos[3] = { 1520.0, -33.0, 8800.0 };
        rot_y(0.7, 1.0, cpos, V); mul(P, V, VP);
        static uint32_t buf[64];
        /* S1: an unrotated object (World R = I, t != 0) and a tiny-scale World are Worlds, not 'identity' */
        double tw[3] = { 1500.0, -30.0, 8840.0 }, W[16], WV[16], WVP[16];
        rot_y(0.0, 1.0, tw, W); mul(V, W, WV); mul(P, WV, WVP);
        memset(buf, 0, sizeof(buf)); put(buf, 0, W, 1); put(buf, 16, WV, 1); put(buf, 32, WVP, 1);
        ASSERT(cam_detect_vp_split(buf, 64, h, CAM_MAX_HITS) >= 1);
        rot_y(0.4, 1e-3, tw, W); mul(V, W, WV); mul(P, WV, WVP);
        memset(buf, 0, sizeof(buf)); put(buf, 0, W, 1); put(buf, 16, WV, 1); put(buf, 32, WVP, 1);
        ASSERT(cam_detect_vp_split(buf, 64, h, CAM_MAX_HITS) >= 1);
        /* R1: a global buffer {ViewProj, InvView}: the split product ViewProj * InvView^-1 = P * V^2 passes the checks,
           but a buffer with a plain world ViewProj keeps it unless it is per-draw */
        double IV[16], cneg[3] = { 0, 0, 0 };
        rot_y(-0.7, 1.0, cneg, IV);                    /* the rotation part of V^-1 */
        { double t[3] = { 0, 0, 0 }; for (int r = 0; r < 3; r++) for (int k = 0; k < 3; k++) t[r] -= IV[r * 4 + k] * V[k * 4 + 3]; for (int r = 0; r < 3; r++) IV[r * 4 + 3] = t[r]; }
        double chk[16]; mul(V, IV, chk);
        ASSERT(dabs(chk[0] - 1) < 1e-9 && dabs(chk[3]) < 1e-6 && dabs(chk[11]) < 1e-6);
        memset(buf, 0, sizeof(buf)); put(buf, 0, VP, 0); put(buf, 16, IV, 0);
        cam_vp_t ph[CAM_MAX_HITS];
        int np = cam_detect_vp(buf, 64, ph, CAM_MAX_HITS);
        int ns = cam_detect_vp_split(buf, 64, h, CAM_MAX_HITS);
        ASSERT(np >= 1 && !ph[0].cam_rel && ns >= 1);   /* the false P * V^2 is there ... */
        ASSERT(!cam_split_prefer(0, ph, np));          /* ... a global buffer keeps its plain ViewProj */
        ASSERT(cam_split_prefer(1, ph, np));           /* a per-draw buffer takes the derived camera */
        ASSERT(cam_split_prefer(0, ph, 0));            /* no plain hit at all */
        printf("C CAMSPLIT-b: unrotated and tiny-scale Worlds derive; {ViewProj, InvView} keeps the plain ViewProj unless per-draw\n");
    }
    printf("DRIVER OK\n");
    return 0;
}
"""


def main() -> None:
    drv = CF.INC + '#include "camcb.c"\n'
    for i, h in enumerate(TRIPLETS_00411):
        drv += CF.c_hex(f"t{i}", h)
    drv += CF.c_hex("cb00207", CF.HEX_CUSA00207) + CF.c_hex("cb05571", CF.HEX_CUSA05571)
    drv += CF.c_hex("cb10249", CF.HEX_CUSA10249) + CF.c_hex("cb13323", CF.HEX_CUSA13323)
    out = T.run_c("camsplit", drv + MAIN)
    for x in out.splitlines():
        if x[:2] in ("A ", "B ", "C "):
            print(x)
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    assert "#ifndef GVCAM_SPLIT_ON\n#define GVCAM_SPLIT_ON() 0\n#endif" in g
    assert "#define GVCAM_SPLIT_ON() (g_cammv)" in gv and gv.index("#define GVCAM_SPLIT_ON()") < gv.index('#include "gvcam.h"')
    assert "if (GVCAM_SPLIT_ON()) {" in g and "!(c->layout & CAM_LAYOUT_SPLIT) &&" in g
    assert "cam_split_prefer(per_draw, hits" in g and "uint8_t slay = pl->layout[w];" in g, "R1 / S2 wiring"
    assert "uint8_t layout = pl.layout[w];" in (SRC / "camfollow.h").read_text(encoding="utf-8"), "S2 camfollow"
    print("D static: the derived camera runs only with cam_mv (GVCAM_SPLIT_ON), never refound as a plain matrix")
    print("test_camsplit: OK")


if __name__ == "__main__":
    main()
