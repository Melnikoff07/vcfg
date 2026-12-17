#!/usr/bin/env python3
"""CAMVEC (CAMCAP round 7): the camera candidate of the 2.36 tier's me3 / me1 has the right sign, scale and reference frame.

 A. cv8.ll's camvec is xcam8.ll's, byte for byte (bit-exact with the function test_cammv runs on the host); me3c / me1c
    convert display px with x 0.125 (L3) / x 0.5 (L1) and @rnd, as me3's temporal predictor and me1's L1 candidates do;
    me3c adds lane 2 to phase A, me1c changes slot 9 only; the 2.36 table offsets +0x300 / +0x310 / +0x320 agree with
    c236tier.h; the CPU path is the one gv_camvec_pair takes (cam_homography + cam_hom_zfix_n, scaled).
 B. A known pan rendered at L3 (240x135) and L1 (960x540): frame A (T-1) at yaw 0, frame B (T) at yaw +2.4 deg + pitch
    0.6 deg (a sky dome texture, so the motion is the exact homography). The camera vector of the real cv8 function at each
    block centre, converted like me3c / me1c, must hit the SAD minimum of the shaders' own SAD conventions:
      me3 (cur grid): cur block at X, prev block at X + d (me3.ll:257);
      me1 (mid grid, bilateral): prev at m + ceil(d/2), cur at m - floor(d/2) (me3.ll:257-258, @bsad);
    within 1 level px on >= 90 % of the textured blocks, and the opposite sign (or the swapped pair: B as the reference)
    must be clearly worse on >= 90 % of them. A wrong sign / scale / reference therefore fails this test.
 C. RULE RW (round 8, me3r.ll): the bound is phase B's own half range (read from me3.ll), and a model of me3r's phase A /
    phase B (keys, bias, lanes and constants read from the IR; the SAD itself is a plain 8x8 model) on a pan inside the
    window (camera NOT offered: the result is me3's, bit for bit, on every block), a pan beyond it with the temporal
    centre lost (offered, the camera wins, finds the pan; me3 misses it) and with the temporal centre tracking (not offered).
"""
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_cammv as T  # noqa: E402

ROOT = T.ROOT
SH = ROOT / 'classic' / 'shaders'
SRC = ROOT / 'classic' / 'source'


def part_a():
    x8 = (SH / 'xcam8.ll').read_text(encoding='utf-8')
    c8 = (SH / 'cv8.ll').read_text(encoding='utf-8')
    f = lambda s: s[s.index('; ---- camvec begin'):s.index('; ---- camvec end')]  # noqa: E731
    assert f(x8) == f(c8), 'cv8 camvec differs from xcam8 camvec'
    m3 = (SH / 'me3c.ll').read_text(encoding='utf-8')
    m1 = (SH / 'me1c.ll').read_text(encoding='utf-8')
    assert '%cvxq = fmul float %cvx, 0.125' in m3 and '%tvxq = fmul float %tvx, 0.125' in m3, 'me3c: L3 scale as the temporal'
    assert '%ax = select i1 %is2, i32 %cdx, i32 %ax1' in m3 and '%vala = icmp ult i32 %tid, %nlan' in m3
    assert 'getelementptr i8, ptr addrspace(4) %tbl, i64 672' in m3 and 'i64 720' in m3        # +0x2A0, +0x2D0
    assert '%cvxh = fmul float %cvx, 0.5' in m1 and '%cx9 = select i1 %is9, i32 %s9x, i32 %cx0' in m1
    assert 'getelementptr i8, ptr addrspace(4) %tbl, i64 688' in m1 and 'i64 720' in m1        # +0x2B0, +0x2D0
    # R7b counters: me3c dword 0 (camera won, > 1 L3 px from zero and temporal), 1 (blocks with a camera vector),
    # 5 (camera won); me1c dword 2 (slot 9 won, > 1 L1 px from gm8), 3 (blocks with a camera vector), 4 (sum |cam - gm8|)
    for a, b in (('%cvoldd', 'i32 0, i32 0, i32 0'), ('%cvold', 'i32 4, i32 0, i32 0'), ('%cvoldw', 'i32 20, i32 0, i32 0')):
        assert a + ' = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32 1, <4 x i32> %cvvst, ' + b in m3, a
    assert '%cvd = and i1 %cvz, %cvq' in m3 and '%cvcnt = and i1 %cvt0, %cok' in m3
    for a, b in (('%cvold1', 'i32 1, <4 x i32> %cvvst, i32 8,'), ('%cvold2', 'i32 1, <4 x i32> %cvvst, i32 12,'),
                 ('%cvold4', 'i32 %cvgs, <4 x i32> %cvvst, i32 16,')):
        assert a + ' = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(' + b in m1, a
    assert '%cvwon = and i1 %cvwon0, %cvgd' in m1
    # me3c / me1c are me3 / me1 plus the CAMVEC lines only
    for base, var in (('me3.ll', 'me3c.ll'), ('me1.ll', 'me1c.ll')):
        a = (SH / base).read_text(encoding='utf-8').splitlines()
        b = (SH / var).read_text(encoding='utf-8').splitlines()
        sa = set(a)
        removed = [l for l in a if l not in set(b)]
        assert len(removed) <= 12, (var, removed)
    ct = (SRC / 'c236tier.h').read_text(encoding='utf-8')
    for s in ('make_v(tb + 168, cvb + CV_C236_CVB_CAM3', 'make_v(tb + 172, cvb + CV_C236_CVB_CAM1', 'make_v(tb + 180,',   # R11: own block
              'cv_c236_cv_page + CV_C236_CVT_OFF', 'C236_DISPATCH(15u, 12u)'):
        assert s in ct, s
    assert 'CV_C236_CVS_OFF 0xFA0u' in ct and 'CV_C236_CVT_OFF 0xF00u' in ct
    # R8 flag modes: 1 = RW me3 (me3r) + me1c, 5 = me3c (round 7) + me1c, 2 = me1c, 3 = me3r; me3r code in the A3 tail
    # R11: the mode -> shader bits moved to camcb.c cam_cv_route (gv_cv_route); the code in gv_camvec_block
    cb = (SRC / 'camcb.c').read_text(encoding='utf-8')
    assert '*pend = cvm == 1u ? 3u : cvm == 5u ? 7u : cvm == 3u ? 1u : cvm == 2u ? 2u : 0u;' in cb
    for s in ("*q == '5' ? 5u", 'gv_cv_route(cvpr, cvm, &pend, &vote);',
              'if (cv_c236_cv_pend & 4u) { C236_SET_ABS((uint64_t)(uintptr_t)cv_c236_cvb + CV_C236_CVB_ME3C, ME3C_RSRC1, ME3C_RSRC2);',
              'else if (cv_c236_cv_pend & 1u) { C236_SET_ABS((uint64_t)(uintptr_t)cv_c236_cvb + CV_C236_CVB_ME3R, ME3R_RSRC1, ME3R_RSRC2);',
              'memcpy(cv_c236_cvb + CV_C236_CVB_ME3R, me3r_code, ME3R_NWORDS * 4u);',
              '_Static_assert(CV_C236_CVB_ME3R + ME3R_NWORDS * 4u <= GV_CAMVEC_BLOCK_BYTES'):
        assert s in ct, s
    mc =(SRC / 'main.c').read_text(encoding='utf-8')
    assert 'g_gpu + SLOT0 + slot * SLOT_SZ + 0xE00' in mc, 'the flip tail of the slot page (the R7 collision)'
    offs = [int(x) for x in re.findall(r'make_v\(tb \+ (\d+)', ct)]
    assert max(offs) * 4 + 16 <= 0x300, ('a 2.36 table entry reaches the slot page tail at 0xE00', max(offs))
    for x in ('tb + 192', 'tb + 196', 'tb + 200', 'tb + 208', 'tb + 248'):
        assert x not in ct, x
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    assert 'cam_hom_zfix_n(&hom, &CF.vp, zrev, camcap_target_near(&CF.vp, zrev));' in cc
    print('A cv8 camvec == xcam8 camvec (bit-exact); me3c lane 2 / x0.125, me1c slot 9 / x0.5; table +0x2A0/+0x2B0/+0x2D0 (below the slot page flip tail at 0xE00); '
          'CPU H = cam_homography + zfix')


B_MAIN = r'''
#include <string.h>
#include "camcb.c"
extern void camvec_host(const float *h, float px, float py, float z, float *out);
static double red(double x) { double k = (double)(long long)(x / 6.283185307179586); x -= k * 6.283185307179586; if (x > 3.141592653589793) x -= 6.283185307179586; if (x < -3.141592653589793) x += 6.283185307179586; return x; }
static double dsin(double x) { x = red(x); double t = x, s = x; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i) * (2 * i + 1)); s += t; } return s; }
static double dcos(double x) { x = red(x); double t = 1, s = 1; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i - 1) * (2 * i)); s += t; } return s; }
static double dsq(double x) { double r = x > 1 ? x : 1; for (int i = 0; i < 40; i++) r = .5 * (r + x / r); return r; }
static const double FX = 1.172, FY = 1.172 * 16.0 / 9.0;
static void make_vp(double yaw, double pitch, double M[16])
{
    double cy = dcos(yaw), sy = dsin(yaw), cp = dcos(pitch), sp = dsin(pitch);
    double f[3] = { sy * cp, sp, cy * cp }, r[3] = { cy, 0, -sy }, u[3] = { -sy * sp, cp, -cy * sp };
    double V[16] = { r[0], r[1], r[2], 0, u[0], u[1], u[2], 0, f[0], f[1], f[2], 0, 0, 0, 0, 1 };
    double P[16] = { FX, 0, 0, 0, 0, FY, 0, 0, 0, 0, 0, 0.05, 0, 0, 1, 0 };
    for (int i = 0; i < 4; i++) for (int j = 0; j < 4; j++) { double s = 0; for (int k = 0; k < 4; k++) s += P[i*4+k] * V[k*4+j]; M[i*4+j] = s; }
}
/* the sky dome's texture at the world direction of display pixel (px, py) of a camera (yaw, pitch) */
static double tex_k(double yaw, double pitch, double px, double py, double k)
{
    double xn = px / 960.0 - 1.0, yn = 1.0 - py / 540.0;
    double rx = xn / FX, ry = yn / FY, rz = 1.0;
    double cy = dcos(yaw), sy = dsin(yaw), cp = dcos(pitch), sp = dsin(pitch);
    double f[3] = { sy * cp, sp, cy * cp }, r[3] = { cy, 0, -sy }, u[3] = { -sy * sp, cp, -cy * sp };
    double w[3]; for (int i = 0; i < 3; i++) w[i] = r[i] * rx + u[i] * ry + f[i] * rz;
    double n = dsq(w[0] * w[0] + w[1] * w[1] + w[2] * w[2]);
    double a = w[0] / n, b = w[1] / n, c = w[2] / n;
    return 128 + 50 * dsin(k * (23 * a + 7 * b)) * dcos(k * (19 * b - 5 * c)) + 35 * dsin(k * (41 * c + 13 * a)) +
           25 * dcos(k * (57 * a - 31 * b + 11 * c));
}
/* L3 the coarse texture; L1 a 5x finer one (an L1 block needs texture at its own scale for a sharp SAD minimum) */
static double tex(double yaw, double pitch, double px, double py) { return tex_k(yaw, pitch, px, py, 1.0); }
static double tex1(double yaw, double pitch, double px, double py) { return tex_k(yaw, pitch, px, py, 5.0); }
static float A3[135][240], B3[135][240];
static float A1[540][960], B1[540][960];
static float atA3(int y, int x) { if (x < 0) x = 0; if (x > 239) x = 239; if (y < 0) y = 0; if (y > 134) y = 134; return A3[y][x]; }
static float atA1(int y, int x) { if (x < 0) x = 0; if (x > 959) x = 959; if (y < 0) y = 0; if (y > 539) y = 539; return A1[y][x]; }
static float atB1(int y, int x) { if (x < 0) x = 0; if (x > 959) x = 959; if (y < 0) y = 0; if (y > 539) y = 539; return B1[y][x]; }
static int rnd(float f) { float a = f + 0.5f; int i = (int)a; if ((float)i > a) i--; return i; }   /* floor(f + 0.5) like @rnd */
static double sad3(int X, int Y, int dx, int dy)
{ double s = 0; for (int oy = 0; oy < 8; oy++) for (int ox = 0; ox < 8; ox++) s += fabs((double)atA3(Y + oy + dy, X + ox + dx) - B3[Y + oy][X + ox]); return s; }
static double sad1(int X, int Y, int dx, int dy)
{   /* bilateral on the mid grid: prev (A) at X + ceil(d/2), cur (B) at X - floor(d/2) */
    int fx = dx >> 1, fy = dy >> 1, cx = dx - fx, cyy = dy - fy;
    double s = 0; for (int oy = 0; oy < 8; oy++) for (int ox = 0; ox < 8; ox++)
        s += fabs((double)atA1(Y + oy + cyy, X + ox + cx) - atB1(Y + oy - fy, X + ox - fx)); return s; }
static double fabs_(double x) { return x < 0 ? -x : x; }
#define fabs fabs_
int main(void)
{
    const double yA = 0.0, pA = 0.0, yB = 0.0419, pB = 0.0105;   /* +2.4 deg yaw, +0.6 deg pitch from A to B */
    double MA[16], MB[16];
    make_vp(yA, pA, MA); make_vp(yB, pB, MB);
    uint32_t wa[16], wb[16];
    for (int i = 0; i < 16; i++) { float a = (float)MA[i], b = (float)MB[i]; memcpy(&wa[i], &a, 4); memcpy(&wb[i], &b, 4); }
    cam_vp_t va, vb;
    ASSERT(cam_extract_vp_at(wa, 16, 0, CAM_LAYOUT_ROW, &va) && cam_extract_vp_at(wb, 16, 0, CAM_LAYOUT_ROW, &vb));
    for (int swap = 0; swap < 2; swap++) {
        cam_hom_t hom;   /* gv_camvec_pair: H = M_{T-1} M_T^-1 (prev = A, curr = B); swap = the wrong reference */
        ASSERT(cam_homography(swap ? &vb : &va, swap ? &va : &vb, &hom) == CAM_HOM_OK);
        cam_hom_zfix_n(&hom, &vb, 1, 0.0);
        double mx = 0; for (int i = 0; i < 16; i++) { double a = fabs(hom.h[i]); if (a > mx) mx = a; }
        float h[16]; for (int i = 0; i < 16; i++) h[i] = (float)(hom.h[i] / mx);
        static int init = 0;
        if (!init) {
            init = 1;
            for (int y = 0; y < 135; y++) for (int x = 0; x < 240; x++) {
                A3[y][x] = (float)tex(yA, pA, x * 8 + 4, y * 8 + 4); B3[y][x] = (float)tex(yB, pB, x * 8 + 4, y * 8 + 4); }
            for (int y = 0; y < 540; y++) for (int x = 0; x < 960; x++) {
                A1[y][x] = (float)tex1(yA, pA, x * 2 + 1, y * 2 + 1); B1[y][x] = (float)tex1(yB, pB, x * 2 + 1, y * 2 + 1); }
        }
        /* me3: L3 blocks (8x8 at L3 = 64 px), the candidate at the block centre (64 bx + 32, 64 by + 32), sky z = 0 */
        int n3 = 0, ok3 = 0, flip3 = 0, n1 = 0, ok1 = 0, ok1b = 0, flip1 = 0;
        double sum_dx = 0;
        for (int by = 1; by < 16; by++) for (int bx = 1; bx < 29; bx++) {
            float v[2];
            camvec_host(h, (float)(64 * bx + 32), (float)(64 * by + 32), 0.0f, v);
            int dx = rnd(v[0] * 0.125f), dy = rnd(v[1] * 0.125f);
            int bdx = 0, bdy = 0; double best = 1e30;
            for (int ey = -7; ey <= 7; ey++) for (int ex = -14; ex <= 14; ex++) {
                double c = sad3(8 * bx, 8 * by, ex, ey); if (c < best) { best = c; bdx = ex; bdy = ey; } }
            n3++;
            if (abs(dx - bdx) <= 1 && abs(dy - bdy) <= 1) ok3++;
            if (sad3(8 * bx, 8 * by, -dx, -dy) > 2.0 * sad3(8 * bx, 8 * by, dx, dy) + 32) flip3++;
            sum_dx += v[0];
        }
        /* me1: L1 blocks (8x8 at L1 = 16 px), centre (16 bx + 8, 16 by + 8), candidate x 0.5 */
        for (int by = 4; by < 64; by += 3) for (int bx = 4; bx < 116; bx += 3) {
            float v[2];
            camvec_host(h, (float)(16 * bx + 8), (float)(16 * by + 8), 0.0f, v);   /* cv8: the MID-grid step */
            camvec_host(h, (float)(16 * bx + 8) - 0.5f * v[0], (float)(16 * by + 8) - 0.5f * v[1], 0.0f, v);
            int dx = rnd(v[0] * 0.5f), dy = rnd(v[1] * 0.5f);
            int bdx = 0, bdy = 0; double best = 1e30;
            for (int ey = dy - 6; ey <= dy + 6; ey++) for (int ex = dx - 6; ex <= dx + 6; ex++) {
                double c = sad1(8 * bx, 8 * by, ex, ey); if (c < best) { best = c; bdx = ex; bdy = ey; } }
            n1++;
            if (abs(dx - bdx) <= 1 && abs(dy - bdy) <= 1) ok1++;
            if (abs(dx - bdx) <= 2 && abs(dy - bdy) <= 2) ok1b++;
            if (sad1(8 * bx, 8 * by, -dx, -dy) > 2.0 * sad1(8 * bx, 8 * by, dx, dy) + 32) flip1++;
        }
        printf("B %s: mean camera dx %.1f display px | me3 (cur grid): %d/%d blocks at the SAD minimum (+-1 L3 px), opposite "
               "sign worse on %d | me1 (mid grid, bilateral): %d/%d at the minimum (+-1 L1 px), %d within +-2, opposite sign worse on %d\n",
               swap ? "SWAPPED pair (B as the reference)" : "right pair (A = T-1 reference)", sum_dx / n3, ok3, n3, flip3,
               ok1, n1, ok1b, flip1);
        if (!swap) {
            ASSERT(ok3 * 10 >= n3 * 9 && flip3 * 10 >= n3 * 9);
            ASSERT(ok1 * 10 >= n1 * 9 && flip1 * 10 >= n1 * 9);
            ASSERT(fabs(sum_dx / n3) > 10.0);   /* a real pan (about 45 display px) */
        } else {
            ASSERT(ok3 * 10 < n3 * 2 && ok1b * 10 < n1 * 2);   /* the wrong reference misses */
        }
    }
    printf("B sign / scale / reference: right pair hits the shaders' SAD minimum, the swapped pair misses\n");
    return 0;
}
'''


def part_b():
    out = T.run_c('camvec_b', T.PRE + 'extern double fabs(double);\nextern int abs(int);\n' + B_MAIN,
                  T.camvec_module())   # == cv8's camvec (part A)
    print(out, end='')


def rw_consts():
    """RULE RW in me3r.ll: the bound and the phase-A / phase-B constants, read from the shaders themselves."""
    m3 = (SH / 'me3.ll').read_text(encoding='utf-8')
    mc = (SH / 'me3c.ll').read_text(encoding='utf-8')
    mr = (SH / 'me3r.ll').read_text(encoding='utf-8')
    rx = int(re.search(r'%ox = sub i32 %oxu, (\d+)', m3).group(1))
    ry = int(re.search(r'%oy = sub i32 %oyu, (\d+)', m3).group(1))
    w = 2 * rx + 1
    assert f'%oxu = urem i32 %kc, {w}' in m3 and f'%kv = icmp ult i32 %gk, {w * (2 * ry + 1)}' in m3
    lam = 1 << int(re.search(r'%pen = shl i32 %a, (\d+)', m3).group(1))
    bias = int(re.search(r'%ba = select i1 %is12, i32 (\d+), i32 0', mr).group(1))
    # the bound is phase B's half range, not a constant of its own: 2|d| > RX (x) or 2|d| > RY (y), for zero AND temporal
    for v, c in (('%rwz0 = icmp sgt i32 %rwzx', rx), ('%rwz1 = icmp sgt i32 %rwzy', ry),
                 ('%rwt0 = icmp sgt i32 %rwtx', rx), ('%rwt1 = icmp sgt i32 %rwty', ry)):
        assert f'{v}, {c}\n' in mr, v
    for l in ('%rwzx = shl i32 %rwzx0, 1', '%rwtx1 = sub i32 %cdx, %tdx', '%rwf = and i1 %rwz, %rwt',
              '%rwcx = select i1 %rwf, i32 %cdx, i32 %tdx', '%ax = select i1 %is2, i32 %rwcx, i32 %ax1',
              '%cvoldo = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32 %rwfi, <4 x i32> %cvvst, i32 24, i32 0, i32 0)'):
        assert l in mr, l
    # me3r = me3c + the RW lines (one select pair replaced), nothing else
    a, b = mc.splitlines(), mr.splitlines()
    gone = [l for l in a if l not in set(b)]
    assert [l for l in gone if not l.startswith(';')] == ['  %ax = select i1 %is2, i32 %cdx, i32 %ax1',
                                                         '  %ay = select i1 %is2, i32 %cdy, i32 %ay1'], gone
    new = [l for l in b if l not in set(a)]
    assert all(l.strip().startswith(';') or '%rw' in l or '%cvoldo' in l for l in new), [l for l in new if '%rw' not in l and not l.strip().startswith(';')][:4]
    # the phase-A key and phase-B cost the model below implements
    assert '%ca0 = add i32 %sa, 256' in mr and '%ca = sub i32 %ca0, %ba' in mr and '%kah = shl i32 %ca, 8' in mr
    assert '%ka = or i32 %kah, %tid' in mr and '%nlan = select i1 %cok, i32 3, i32 2' in mr
    assert '%c0 = add i32 %s, 256' in m3 and '%kh = shl i32 %c, 9' in m3 and '%key = or i32 %kh, %kc' in m3
    return rx, ry, lam, bias


C_MAIN = r'''
static unsigned char P8[135][240], C8[135][240];
static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
/* SAD MODEL (cur block at X, prev at X + d, clamped samples); the selection logic around it is me3r's, constants from the IR */
static unsigned sadm(int X, int Y, int dx, int dy)
{ unsigned s = 0; for (int oy = 0; oy < 8; oy++) for (int ox = 0; ox < 8; ox++) {
    int a = P8[clampi(Y + oy + dy, 0, 134)][clampi(X + ox + dx, 0, 239)], b = C8[clampi(Y + oy, 0, 134)][clampi(X + ox, 0, 239)];
    s += (unsigned)(a > b ? a - b : b - a); } return s; }
/* mode 0 = me3 (2 lanes), 5 = me3c (camera always offered), 1 = me3r (RULE RW). Returns the phase-B vector; *won / *off */
static void me3_model(int mode, int X, int Y, int tx, int ty, int cok, int cx, int cy, int *vx, int *vy, int *won, int *off)
{
    int rwz = 2 * abs(cx) > RX || 2 * abs(cy) > RY, rwt = 2 * abs(cx - tx) > RX || 2 * abs(cy - ty) > RY, rwf = rwz && rwt;
    int lx[3] = { 0, tx, mode == 1 ? (rwf ? cx : tx) : cx }, ly[3] = { 0, ty, mode == 1 ? (rwf ? cy : ty) : cy };
    int nl = mode && cok ? 3 : 2;
    unsigned best = 0xFFFFFFFFu;
    for (int l = 0; l < nl; l++) {
        unsigned k = ((sadm(X, Y, lx[l], ly[l]) + 256u - (l ? (unsigned)BIAS : 0u)) << 8) | (unsigned)l;
        if (k < best) best = k; }
    int wa = (int)(best & 255u), ccx = wa == 1 ? tx : wa == 2 ? cx : 0, ccy = wa == 1 ? ty : wa == 2 ? cy : 0;
    unsigned bb = 0xFFFFFFFFu;
    for (int k = 0; k < (2 * RX + 1) * (2 * RY + 1); k++) {
        int ox = k % (2 * RX + 1) - RX, oy = k / (2 * RX + 1) - RY;
        unsigned c = ((sadm(X, Y, ccx + ox, ccy + oy) + 256u + (unsigned)LAM * (unsigned)(abs(ox) + abs(oy))) << 9) | (unsigned)k;
        if (c < bb) bb = c; }
    int kb = (int)(bb & 511u);
    *vx = ccx + kb % (2 * RX + 1) - RX; *vy = ccy + kb / (2 * RX + 1) - RY;
    *won = wa == 2; *off = mode == 1 ? (cok && rwf) : (mode == 5 && cok);
}
int main(void)
{
    /* three pans of the sky dome (A = T-1 at yaw 0): inside the window, beyond it with the temporal centre lost (0), and
       beyond it with the temporal centre tracking (= the camera vector) */
    const double yawB[2] = { 0.0175, 0.150 };
    for (int pan = 0; pan < 2; pan++) {
        double MA[16], MB[16];
        make_vp(0.0, 0.0, MA); make_vp(yawB[pan], 0.004, MB);
        uint32_t wa[16], wb[16];
        for (int i = 0; i < 16; i++) { float a = (float)MA[i], b = (float)MB[i]; memcpy(&wa[i], &a, 4); memcpy(&wb[i], &b, 4); }
        cam_vp_t va, vb;
        ASSERT(cam_extract_vp_at(wa, 16, 0, CAM_LAYOUT_ROW, &va) && cam_extract_vp_at(wb, 16, 0, CAM_LAYOUT_ROW, &vb));
        cam_hom_t hom;
        ASSERT(cam_homography(&va, &vb, &hom) == CAM_HOM_OK);
        cam_hom_zfix_n(&hom, &vb, 1, 0.0);
        double mx = 0; for (int i = 0; i < 16; i++) { double a = fabs(hom.h[i]); if (a > mx) mx = a; }
        float h[16]; for (int i = 0; i < 16; i++) h[i] = (float)(hom.h[i] / mx);
        for (int y = 0; y < 135; y++) for (int x = 0; x < 240; x++) {
            double a = tex(0.0, 0.0, x * 8 + 4, y * 8 + 4), b = tex(yawB[pan], 0.004, x * 8 + 4, y * 8 + 4);
            P8[y][x] = (unsigned char)clampi((int)(a + 0.5), 0, 255); C8[y][x] = (unsigned char)clampi((int)(b + 0.5), 0, 255); }
        for (int tmode = 0; tmode < 2; tmode++) {   /* temporal centre: 0 = lost (zero), 1 = tracking (= the camera vector) */
            int n = 0, same = 0, off = 0, won = 0, hit_r = 0, hit_0 = 0, hit_5 = 0, same5 = 0; double mdx = 0;
            for (int by = 2; by < 15; by++) for (int bx = 5; bx < 25; bx++) {
                float v[2];
                camvec_host(h, (float)(64 * bx + 32), (float)(64 * by + 32), 0.0f, v);
                int cx = rnd(v[0] * 0.125f), cy = rnd(v[1] * 0.125f), tx = tmode ? cx : 0, ty = tmode ? cy : 0;
                int X = 8 * bx, Y = 8 * by, ax, ay, a0x, a0y, a5x, a5y, w1, o1, w0, o0, w5, o5;
                me3_model(1, X, Y, tx, ty, 1, cx, cy, &ax, &ay, &w1, &o1);
                me3_model(0, X, Y, tx, ty, 1, cx, cy, &a0x, &a0y, &w0, &o0);
                me3_model(5, X, Y, tx, ty, 1, cx, cy, &a5x, &a5y, &w5, &o5);
                n++; off += o1; won += w1; mdx += v[0];
                if (!o1 && ax == a0x && ay == a0y) same++;
                if (o1 && ax == a5x && ay == a5y) same5++;
                hit_r += abs(ax - cx) <= 1 && abs(ay - cy) <= 1;
                hit_0 += abs(a0x - cx) <= 1 && abs(a0y - cy) <= 1;
                hit_5 += abs(a5x - cx) <= 1 && abs(a5y - cy) <= 1;
            }
            printf("C %s pan (mean camera dx %.1f display px = %.1f L3 px), temporal %s: RW offered %d/%d, camera won %d | "
                   "RW == me3 on %d of the %d not offered | RW == me3c on %d of the %d offered | at the camera vector (+-1 L3 px): "
                   "RW %d, me3 %d, me3c %d\n", pan ? "BEYOND-window" : "inside-window", mdx / n, mdx / n / 8.0,
                   tmode ? "tracking" : "lost", off, n, won, same, n - off, same5, off, hit_r, hit_0, hit_5);
            if (pan == 0 || tmode == 1) {
                ASSERT(off == 0 && won == 0 && same == n);        /* not offered: bit-identical to camvec off */
            } else {
                ASSERT(off * 10 >= n * 9 && same5 == off);        /* offered (beyond the reach of zero) = round 7's centre */
                ASSERT(hit_r * 10 >= n * 9 && hit_0 * 10 < n * 2);  /* the camera wins and finds the pan; me3 alone misses it */
                ASSERT(won * 10 >= n * 9);
            }
        }
    }
    printf("C RULE RW: inside the window (or near the temporal centre) the camera is not offered and me3r == me3; beyond it the "
           "camera is offered and wins\n");
    return 0;
}
'''


def part_c():
    rx, ry, lam, bias = rw_consts()
    print(f'C constants from the IR: phase B +-{rx} x +-{ry} L3 px (= +-{8 * rx} x +-{8 * ry} full-res px), LAM3 {lam}/px, '
          f'phase-A bias {bias}; RW bound 2|d| > {rx} / {ry} L3 px, i.e. |d| >= {rx // 2 + 1} / {ry // 2 + 1} L3 px '
          f'(> {4 * rx} / {4 * ry} full-res px)')
    pre = B_MAIN.split('int main(void)')[0]
    defs = f'#define RX {rx}\n#define RY {ry}\n#define LAM {lam}\n#define BIAS {bias}\n'
    out = T.run_c('camvec_c', T.PRE + 'extern double fabs(double);\nextern int abs(int);\n' + defs + pre + C_MAIN,
                  T.camvec_module())
    print(out, end='')


def main():
    part_a()
    part_b()
    part_c()
    print('test_camvec: all checks passed')


if __name__ == '__main__':
    main()
