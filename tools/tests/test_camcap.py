#!/usr/bin/env python3
"""camcap (dev switch /data/bb_probe/camcap, CAMCAP_REPORT.md): the camera capture on a title with vectors + its self-check.

 A. Flag parsing (camcb.c cam_cap_flag_decide = the cam_mv tokens): absent / '0' / 'off' -> off, '*' / '1' / 'all' / 'on'
    / the title's CUSA -> on, another CUSA -> off.
 B. Self-check math (camcb.c cam_cap_check, the real cam_extract_vp_at + cam_homography + cam_reproj_px): ZCAM-like samples
    (80 x 45 cells of 24 px, {u, v, rho, w}) built from the exact static-world motion of a camera pair (+ 0.3 px noise,
    w = 0 cells, 6 % moving-object outliers, sky) -> median far error < 0.5 px and >= 90 % within 2 px, for an infinite
    reversed-Z camera (rho = z_hw) and a standard-Z one (rho = 1 - z_hw, depth_near's key); the matrices of another
    pair (one frame late) or swapped -> large errors; a still camera -> |cam| and |F| medians < 1 px (no vote).
    R2: the CUSA08519 matrix (standard infinite Z) over a reversed depth target: cam_hom_zfix maps the target's z
    (< 0.5 px); without it most samples are off by > 50 px, as on the console. R3: a target with another near plane
    (0.15 vs the matrix's 0.05): the same-near assumption errs, the target's own near (cam_cap_check_n) does not.
 C. Wiring (read in the sources): the switch is dev-only and inert without its file, the canvas never reads the camera
    under camcap (gv_cam_mv_on 0), the capture runs in gv_frame_end before the follow's list is spent, the margin macro,
    the c236 harvest hook only with CV_CAMCAP (main.c dev builds), the LOCK vote goes through gv_cam_mv_confirm.
"""
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_cammv as T   # noqa: E402  (run_c, PRE, the camera construction of part B)

SRC = T.SRC

B_MAIN = r"""
#include "camcb.c"
static double dsin(double x) { double t = x, s = x; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i) * (2 * i + 1)); s += t; } return s; }
static double dcos(double x) { double t = 1, s = 1; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i - 1) * (2 * i)); s += t; } return s; }
typedef struct { double fx, fy, za, zb; int inf; } proj_t;
static void make_vp(const proj_t *pr, double yaw, double pitch, const double c[3], double M[16])
{
    double cy = dcos(yaw), sy = dsin(yaw), cp = dcos(pitch), sp = dsin(pitch);
    double f[3] = { sy * cp, sp, cy * cp }, r[3] = { cy, 0, -sy }, u[3] = { -sy * sp, cp, -cy * sp };
    double V[16] = { r[0], r[1], r[2], 0, u[0], u[1], u[2], 0, f[0], f[1], f[2], 0, 0, 0, 0, 1 };
    for (int i = 0; i < 3; i++) V[i * 4 + 3] = -(V[i * 4] * c[0] + V[i * 4 + 1] * c[1] + V[i * 4 + 2] * c[2]);
    double P[16] = { pr->fx, 0, 0, 0, 0, pr->fy, 0, 0, 0, 0, pr->inf ? 0 : pr->za, pr->zb, 0, 0, 1, 0 };
    for (int i = 0; i < 4; i++)
        for (int j = 0; j < 4; j++) { double s = 0; for (int k = 0; k < 4; k++) s += P[i * 4 + k] * V[k * 4 + j]; M[i * 4 + j] = s; }
}
static void words_of(const double M[16], uint32_t w[16]) { for (int i = 0; i < 16; i++) { float f = (float)M[i]; memcpy(&w[i], &f, 4); } }
static void clip(const double M[16], const double X[4], double o[4]) { for (int i = 0; i < 4; i++) o[i] = M[i*4]*X[0] + M[i*4+1]*X[1] + M[i*4+2]*X[2] + M[i*4+3]*X[3]; }
static double dabs_(double x) { return x < 0 ? -x : x; }
static uint32_t rng = 777u;
static double rnd(void) { rng = rng * 1664525u + 1013904223u; return (double)(rng >> 8) / 16777216.0; }
static float samp[3600 * 4];
typedef struct { double yaw, pitch, c[3]; } pose_t;
static void vp_of(const proj_t *pr, const pose_t *p, double M[16], cam_vp_t *vp)
{
    uint32_t w[16];
    make_vp(pr, p->yaw, p->pitch, p->c, M);
    words_of(M, w);
    for (int i = 0; i < 16; i++) { float f; memcpy(&f, &w[i], 4); M[i] = f; }
    ASSERT(cam_extract_vp_at(w, 16, 0, CAM_LAYOUT_ROW, vp));
}
/* the field of the pair A (T-1) -> B (T) as zs8 would measure it on a static world: cell centre c in B, v = p_A - c */
static void make_samples(const proj_t *pr, const pose_t *A, const pose_t *B, double noise, double outl)
{
    double MA[16], MB[16];
    cam_vp_t va, vb;
    vp_of(pr, A, MA, &va); vp_of(pr, B, MB, &vb);
    for (int i = 0; i < 3600; i++) {
        float *s = samp + i * 4;
        double px = (i % 80) * 24.0 + 12.0, py = (i / 80) * 24.0 + 12.0;
        double xn = px / 960.0 - 1.0, yn = 1.0 - py / 540.0;
        int sky = (i % 7) == 0;
        double d = 2.0 + 300.0 * rnd() * rnd();
        double rB[3] = { xn / pr->fx, yn / pr->fy, 1 };
        double cyB = dcos(B->yaw), syB = dsin(B->yaw), cpB = dcos(B->pitch), spB = dsin(B->pitch);
        double f[3] = { syB * cpB, spB, cyB * cpB }, r[3] = { cyB, 0, -syB }, u[3] = { -syB * spB, cpB, -cyB * spB };
        double X[4];
        for (int k = 0; k < 3; k++) X[k] = r[k] * rB[0] + u[k] * rB[1] + f[k] * rB[2];
        if (sky) X[3] = 0; else { for (int k = 0; k < 3; k++) X[k] = B->c[k] + X[k] * d; X[3] = 1; }
        double cb[4], ca[4];
        clip(MB, X, cb); clip(MA, X, ca);
        double z = sky ? (pr->inf ? 0.0 : 1.0) : cb[2] / cb[3];
        s[0] = s[1] = 0; s[2] = (float)(pr->inf ? z : 1.0 - z); s[3] = 0;
        if (!(ca[3] > 1e-6)) continue;
        double ex = (ca[0] / ca[3] + 1) * 960.0 - px, ey = (1 - ca[1] / ca[3]) * 540.0 - py;
        if (ex > 1000 || ex < -1000 || ey > 1000 || ey < -1000) continue;
        s[0] = (float)(ex + noise * (rnd() * 2 - 1)); s[1] = (float)(ey + noise * (rnd() * 2 - 1));
        s[3] = (i % 10) == 3 ? 0.f : 1.f;                    /* 10 % weak blocks */
        if (rnd() < outl) { s[0] += 15.f; s[1] -= 9.f; }     /* a moving object */
    }
}
static void show(const char *tag, const cam_cap_check_t *k)
{
    printf("B %-44s status %d n_w %u ok %u far %u | far med %.3f in2 %.3f | all med %.3f in2 %.3f | |F| %.2f |cam| %.2f\n",
           tag, k->status, k->n_w, k->n_ok, k->n_far, k->med_far, k->in2_far, k->med_all, k->in2_all, k->med_zero_far,
           k->med_cam_far);
}
int main(void)
{
    /* A */
    ASSERT(cam_cap_flag_decide(0, "CUSA08519", 0) == 0);
    ASSERT(cam_cap_flag_decide("", "CUSA08519", 0) == 0);
    ASSERT(cam_cap_flag_decide("0", "CUSA08519", 0) == 0);
    ASSERT(cam_cap_flag_decide("off\n", "CUSA08519", 0) == 0);
    ASSERT(cam_cap_flag_decide("*", "CUSA08519", 0) == 1);
    ASSERT(cam_cap_flag_decide("CUSA08519\n", "CUSA08519", 0) == 1);
    ASSERT(cam_cap_flag_decide("CUSA00207, CUSA08519", "CUSA08519", 0) == 1);
    ASSERT(cam_cap_flag_decide("CUSA00207", "CUSA08519", 0) == 0);
    ASSERT(cam_cap_flag_decide("# CUSA08519", "CUSA08519", 0) == 0);
    ASSERT(cam_hfov_deg(1.0) > 89.99 && cam_hfov_deg(1.0) < 90.01);
    printf("A flag: absent / empty / 0 / off / comment / another title -> off; * / listed title -> on; hfov(fx 1) = 90 deg\n");

    /* B */
    proj_t inf = { 0.8552, 0.8552 * 16.0 / 9.0, 0, 0.2, 1 };          /* 91.5 deg, infinite reversed Z, near 0.2 */
    proj_t std_ = { 1.4281, 1.4281 * 16.0 / 9.0, 1.0001, -0.05, 0 };  /* 70 deg, standard Z [0, 1], near 0.05 */
    pose_t A = { 0.10, 0.02, { 10, 1.7, -4 } }, B = { 0.10 + 0.0524, 0.03, { 10.3, 1.7, -3.6 } };   /* +3 deg yaw, 0.5 m */
    /* the pair before turned the other way: under a steady pan (T-2, T-1) and (T-1, T) give the same far motion and
       the check cannot tell a one-frame lag; a change of motion can */
    pose_t A0 = { 0.10 + 0.0349, 0.02, { 10, 1.7, -4.3 } };
    double MA[16], MB[16], MA0[16];
    cam_vp_t va, vb, va0;
    cam_cap_check_t k;
    vp_of(&inf, &A, MA, &va); vp_of(&inf, &B, MB, &vb); vp_of(&inf, &A0, MA0, &va0);
    make_samples(&inf, &A, &B, 0.3, 0.06);
    ASSERT(cam_cap_check(&va, &vb, samp, 3600, 80, 24.f, 1, 1920, 1080, &k) == CAM_HOM_OK);
    show("inf-rev, right pair (T-1, T)", &k);
    ASSERT(k.n_far >= 1000 && k.n_far * 2 >= k.n_ok && k.med_far < 0.5f && k.in2_far > 0.9f && k.med_all < 0.5f);
    ASSERT(k.med_cam_far > 20.f && k.med_zero_far > 20.f);
    ASSERT(cam_cap_check(&va0, &va, samp, 3600, 80, 24.f, 1, 1920, 1080, &k) == CAM_HOM_OK);
    show("inf-rev, the pair one frame older (T-2, T-1)", &k);
    ASSERT(k.med_far > 5.f && k.in2_far < 0.3f);
    ASSERT(cam_cap_check(&vb, &va, samp, 3600, 80, 24.f, 1, 1920, 1080, &k) == CAM_HOM_OK);
    show("inf-rev, swapped (T, T-1)", &k);
    ASSERT(k.med_far > 20.f && k.in2_far < 0.1f);
    make_samples(&inf, &A, &A, 0.3, 0.0);
    ASSERT(cam_cap_check(&va, &va, samp, 3600, 80, 24.f, 1, 1920, 1080, &k) == CAM_HOM_OK);
    show("inf-rev, still camera", &k);
    ASSERT(k.med_cam_far < 1.f && k.med_zero_far < 1.f && k.med_far < 0.5f);
    vp_of(&std_, &A, MA, &va); vp_of(&std_, &B, MB, &vb);
    ASSERT(va.zmode == CAM_Z_STD && vb.zmode == CAM_Z_STD);
    make_samples(&std_, &A, &B, 0.3, 0.06);
    ASSERT(cam_cap_check(&va, &vb, samp, 3600, 80, 24.f, 0, 1920, 1080, &k) == CAM_HOM_OK);
    show("standard Z, right pair, rho = 1 - z_hw", &k);
    ASSERT(k.n_far >= 1000 && k.med_far < 0.5f && k.in2_far > 0.9f);
    ASSERT(cam_cap_check(0, &vb, samp, 3600, 80, 24.f, 0, 1920, 1080, &k) == CAM_HOM_BAD && k.n_w == 0);
    /* R2: the CUSA08519 case (console run 2026-11-26 20:55, evpack part A, frame 6944, vs:12:24 +265 dw): a world
       ViewProj in standard INFINITE Z (z = 1 - 0.0497 / d) over a REVERSED infinite depth target (z = 0.05 / d, the
       camera-relative projection of the same camera). Camera A = B moved 2 cm sideways. Without the z mapping a far point
       (z ~ 0) is read as the near plane: hundreds of px; with cam_hom_zfix the right motion. */
    {
        static const uint32_t wb[16] = { 0xbf2ac43bu, 0xbf76a7c1u, 0x00000000u, 0xc4f3ad19u, 0x3eea4574u, 0xbea23156u,
            0x40007cf6u, 0xc2a0704eu, 0x3f4ad700u, 0xbf0c6e8cu, 0xbe88b29bu, 0x42869073u, 0x3f4ad6bdu, 0xbf0c6e5eu,
            0xbe88b26eu, 0x4286a9e1u };
        double MB2[16], MA2[16];
        for (int i = 0; i < 16; i++) { float f; memcpy(&f, &wb[i], 4); MB2[i] = f; }
        double rn = 0;
        for (int c = 0; c < 3; c++) rn += MB2[c] * MB2[c];
        rn = 1.0 / __builtin_sqrt(rn);
        double dc[3] = { MB2[0] * rn * 0.02, MB2[1] * rn * 0.02, MB2[2] * rn * 0.02 };   /* 2 cm along camera right */
        for (int r = 0; r < 4; r++) {   /* M_A = M_B * Translate(dc): the camera of A sits 2 cm to the left */
            for (int c = 0; c < 3; c++) MA2[r * 4 + c] = MB2[r * 4 + c];
            MA2[r * 4 + 3] = MB2[r * 4 + 3] + MB2[r * 4] * dc[0] + MB2[r * 4 + 1] * dc[1] + MB2[r * 4 + 2] * dc[2];
        }
        uint32_t wa[16];
        for (int i = 0; i < 16; i++) { float f = (float)MA2[i]; memcpy(&wa[i], &f, 4); MA2[i] = f; }
        cam_vp_t a2, b2;
        ASSERT(cam_extract_vp_at(wa, 16, 0, CAM_LAYOUT_ROW, &a2) && cam_extract_vp_at(wb, 16, 0, CAM_LAYOUT_ROW, &b2));
        ASSERT(b2.zmode == CAM_Z_STD && b2.fx > 1.17 && b2.fx < 1.175);
        /* samples: the cell's ray in B at distance d (2.7 .. 300, 1/7 sky), the target's z = 0.05 / d, truth by M_A */
        double inv[16];
        { /* B's inverse for the rays: solve by Gauss-Jordan */
            double m[4][8];
            for (int r = 0; r < 4; r++) for (int c = 0; c < 8; c++) m[r][c] = c < 4 ? MB2[r * 4 + c] : (c - 4 == r);
            for (int c = 0; c < 4; c++) {
                int pv = c; for (int r = c + 1; r < 4; r++) if ((m[r][c] < 0 ? -m[r][c] : m[r][c]) > (m[pv][c] < 0 ? -m[pv][c] : m[pv][c])) pv = r;
                for (int k2 = 0; k2 < 8; k2++) { double t = m[c][k2]; m[c][k2] = m[pv][k2]; m[pv][k2] = t; }
                double d0 = m[c][c]; for (int k2 = 0; k2 < 8; k2++) m[c][k2] /= d0;
                for (int r = 0; r < 4; r++) if (r != c) { double f = m[r][c]; for (int k2 = 0; k2 < 8; k2++) m[r][k2] -= f * m[c][k2]; }
            }
            for (int r = 0; r < 4; r++) for (int c = 0; c < 4; c++) inv[r * 4 + c] = m[r][c + 4];
        }
        float raw_med_src[3600];
        uint32_t nraw = 0;
        cam_hom_t hraw;
        ASSERT(cam_homography(&a2, &b2, &hraw) == CAM_HOM_OK);
        for (int i = 0; i < 3600; i++) {
            float *sm = samp + i * 4;
            double px = (i % 80) * 24.0 + 12.0, py = (i / 80) * 24.0 + 12.0, xn = px / 960.0 - 1.0, yn = 1.0 - py / 540.0;
            int sky = (i % 7) == 0;
            double d = 2.7 + 300.0 * rnd() * rnd();
            double zb_std = sky ? 1.0 : 1.0 - 0.0496674 / d;            /* the matrix's own z of that point */
            double cB[4] = { xn, yn, zb_std, 1.0 }, X[4], cA[4];
            for (int r = 0; r < 4; r++) X[r] = inv[r * 4] * cB[0] + inv[r * 4 + 1] * cB[1] + inv[r * 4 + 2] * cB[2] + inv[r * 4 + 3];
            clip(MA2, X, cA);
            sm[0] = sm[1] = 0; sm[3] = 0; sm[2] = (float)(sky ? 0.0 : 0.05 / d);   /* depth_near key = reversed z_hw */
            if (!(cA[3] > 1e-9 || cA[3] < -1e-9)) continue;
            double ex = (cA[0] / cA[3] + 1) * 960.0 - px, ey = (1 - cA[1] / cA[3]) * 540.0 - py;
            sm[0] = (float)ex; sm[1] = (float)ey; sm[3] = 1.f;
            float vx, vy;
            if (cam_reproj_px(&hraw, px, py, sm[2], 1920, 1080, &vx, &vy))
                raw_med_src[nraw++] = cam_sqrtf((vx - sm[0]) * (vx - sm[0]) + (vy - sm[1]) * (vy - sm[1]));
            else raw_med_src[nraw++] = 1e9f;
        }
        uint32_t big = 0;
        for (uint32_t i = 0; i < nraw; i++) big += raw_med_src[i] > 50.f;
        ASSERT(cam_cap_check(&a2, &b2, samp, 3600, 80, 24.f, 1, 1920, 1080, &k) == CAM_HOM_OK);
        show("R2 CUSA08519 std-inf matrix, reversed target", &k);
        printf("B R2 without the z mapping: %u of %u samples off by > 50 px (round 1 behaviour)\n", big, nraw);
        ASSERT(big * 2u > nraw);
        ASSERT(k.n_far >= 1000 && k.med_far < 0.5f && k.in2_far > 0.95f && k.med_all < 0.5f);
        cam_hom_t hz = hraw;
        ASSERT(cam_hom_zfix(&hz, &b2, 1) == 1 && cam_hom_zfix(&hz, &a2, 1) == 1);   /* applies (twice = test only) */
        hz = hraw;
        ASSERT(cam_hom_zfix(&hz, &b2, 0) == 0);   /* conventions agree: H untouched */
        for (int i = 0; i < 16; i++) ASSERT(hz.h[i] == hraw.h[i]);
        /* R3: the scene's projection has another near (run 21:08: the standard matrix said 0.145 at hfov 63.5, the
           scene's reversed projection is a separate matrix): target z = 0.15 / d here. The same-near assumption scales
           the parallax by 0.05 / 0.15; the target's own near (cam_cap_check_n) restores it. */
        double nm = cam_vp_near(&b2);
        printf("nm %.6f za %.6f zb %.6f\n", nm, b2.za, b2.zb);
        ASSERT(nm > 0.0499 && nm < 0.0501);   /* cam_extract_vp_at: 0.050006 (R2 read 0.0497 off the raw rows) */
        for (int i = 0; i < 3600; i++) samp[i * 4 + 2] *= 3.0f;
        cam_cap_check_t k3, k4;
        ASSERT(cam_cap_check(&a2, &b2, samp, 3600, 80, 24.f, 1, 1920, 1080, &k3) == CAM_HOM_OK);
        show("R3 target near 0.15, same near assumed", &k3);
        ASSERT(cam_cap_check_n(&a2, &b2, samp, 3600, 80, 24.f, 1, 0.15, 1920, 1080, &k4) == CAM_HOM_OK);
        show("R3 target near 0.15 given (scene's matrix)", &k4);
        ASSERT(k4.med_all < 0.5f && k4.in2_all > 0.95f);
        ASSERT(k3.med_all > 2.f * k4.med_all + 0.3f || k3.in2_all < 0.9f);
        printf("B R3 near of the matrix %.5f; target near 0.15: same-near all med %.2f px -> scene near %.2f px\n", nm,
               k3.med_all, k4.med_all);
    }
    {   /* R4: the camera position of a ViewProj (the pair line's C / dC) */
        double cc[3];
        ASSERT(cam_vp_center(&va, cc));
        ASSERT(dabs_(cc[0] - 10.0) < 1e-3 && dabs_(cc[1] - 1.7) < 1e-3 && dabs_(cc[2] + 4.0) < 1e-3);
        printf("B R4 camera centre of pose A: (%.4f %.4f %.4f) = (10, 1.7, -4)\n", cc[0], cc[1], cc[2]);
    }
    {   /* R5: the probe metric separates a frame offset: a texture under an exact 2 deg yaw per frame, judged with the
           right pair (2 deg), the pair one frame late (2 deg of the frame before = same) and a pair whose step is 4 deg
           (two frames) or 0 deg (the same frame twice) */
        static float g0[3600], g1[3600], dz[7200];
        proj_t pr = { 1.172, 1.172 * 16.0 / 9.0, 0, 0.05, 1 };
        pose_t P0 = { 0.0, 0.0, { 0, 0, 0 } }, P1 = { 0.0349, 0.0, { 0, 0, 0 } }, P2 = { 0.0698, 0.0, { 0, 0, 0 } };
        double M0[16], M1[16], M2[16];
        cam_vp_t v0, v1, v2;
        vp_of(&pr, &P0, M0, &v0); vp_of(&pr, &P1, M1, &v1); vp_of(&pr, &P2, M2, &v2);
        for (int i = 0; i < 7200; i++) dz[i] = 0.001f;
        for (int i = 0; i < 3600; i++) {
            double px = (i % 80) * 24.0 + 12.0, py = (i / 80) * 24.0 + 12.0;
            /* frame B = pose 1: the texture is a function of the world direction (a sky dome) */
            double xn = px / 960.0 - 1.0, yn = 1.0 - py / 540.0;
            double rx = xn / pr.fx, ry = yn / pr.fy, rz = 1.0;
            for (int f = 0; f < 2; f++) {
                double yaw = f ? 0.0349 : 0.0;           /* f 0 = frame A (pose 0), f 1 = frame B (pose 1) */
                double c = dcos(yaw), sn = dsin(yaw);
                double wx = c * rx + sn * rz, wz = -sn * rx + c * rz;
                double az = wx / wz, el = ry / __builtin_sqrt(wx * wx + wz * wz);
                double v = 128 + 60 * dsin(9.0 * az) * dcos(7.0 * el) + 40 * dsin(23.0 * az + 3.0 * el) + 20 * dcos(31.0 * el - 5.0 * az);
                (f ? g1 : g0)[i] = (float)v;
            }
        }
        cam_hom_t hk0, hk2, hz0;
        ASSERT(cam_homography(&v0, &v1, &hk0) == CAM_HOM_OK);   /* right */
        ASSERT(cam_homography(&v0, &v2, &hk2) == CAM_HOM_OK);   /* 4 deg: two frames apart */
        ASSERT(cam_homography(&v1, &v1, &hz0) == CAM_HOM_OK);   /* 0 deg: one frame twice */
        cam_eval_t e0, e2, ez;
        cam_eval_grid(&hk0, g0, g1, dz, 2u, 1, 80, 45, 1920, 1080, 0, 0, &e0);
        cam_eval_grid(&hk2, g0, g1, dz, 2u, 1, 80, 45, 1920, 1080, 0, 0, &e2);
        cam_eval_grid(&hz0, g0, g1, dz, 2u, 1, 80, 45, 1920, 1080, 0, 0, &ez);
        printf("B R5 offsets on a texture panning 2 deg / frame: right sv/s0 %.3f match %.2f | two frames %.3f / %.2f | "
               "same frame %.3f / %.2f\n", e0.sv_s0, e0.match_frac, e2.sv_s0, e2.match_frac, ez.sv_s0, ez.match_frac);
        ASSERT(e0.informative && e0.sv_s0 < 0.5f && e0.match_frac > 0.8f);
        ASSERT(e2.sv_s0 > e0.sv_s0 + 0.3f && e2.match_frac < e0.match_frac - 0.3f);
        ASSERT(ez.sv_s0 > 0.9f);
    }
    printf("B self-check: right pair < 0.5 px median, one frame late / swapped >> 2 px, still camera = no vote\n");
    return 0;
}
"""


def part_ab() -> None:
    out = T.run_c("camcap_ab", T.PRE + "#include <string.h>\n" + B_MAIN)
    print(out, end="")


def part_c() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    cc = (SRC / "camcap.h").read_text(encoding="utf-8")
    mc = (SRC / "main.c").read_text(encoding="utf-8")
    ct = (SRC / "c236tier.h").read_text(encoding="utf-8")
    cl = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    gc = (SRC / "gvcam.h").read_text(encoding="utf-8")
    cf = (SRC / "camfollow.h").read_text(encoding="utf-8")
    assert "static int g_camcap = 0;" in gv
    assert "int gv_cam_mv_on(void) { return g_cammv && !g_camcap; }" in gv, "the canvas never reads the camera under camcap"
    i = gv.index("void gv_frame_end(void)\n{")
    body = gv[i:gv.index("\n}\n", i)]
    assert body.index("if (g_camcap || g_camrun) camcap_frame_end();") < body.index("if (CF_RUN()) camfol_frame_end();"), \
        "the capture must run before the follow's list is spent"   # R11: camcap or CAMPROD; CF_RUN() = g_cammv || CAMPROD
    assert "if (g_camcap || g_camrun) camcap_skip();" in gv and "if (g_camcap || g_camrun) camcap_io_tick(io_now);" in gv
    assert "#define GVCAM_MAP_MARGIN() (g_camcap ? (2u << 20) : (16u << 20))" in gv
    assert "gvp_map(g_gcm_sz, GVCAM_MAP_MARGIN()," in gc and "#define GVCAM_MAP_MARGIN() (16u << 20)" in gc
    assert "gvp_map(sz, CF_MAP_MARGIN()," in cf and "#define CF_MAP_MARGIN() (16u << 20)" in cf
    ld = cc[cc.index("void gv_camcap_load(void)"):cc.index("int gv_camcap_on(void)")]
    assert "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE" in ld and 'GV_DIR "/camcap"' in ld
    assert ld.index("if (fd < 0) { camprod_load(); return; }") < ld.index("g_camcap = 1;"), "no file: camcap not armed"
    for s in ("g_mvfg = 0;", "g_cammv = 1;", "g_zfg_cam = 1;", "g_egomo = 0;"):
        assert s in ld, s
    assert "gv_cam_mv_confirm(conf)" in cc, "the LOCK vote goes through the cam_mv confirm"
    j = mc.index("#define CV_CAMCAP 1")
    # CAMPUB (owner 27.11: the beta ships the camera path for no-vector titles): CV_CAMCAP is compiled into public builds
    # too; what stays dev-only is the camcap FILE switch (asserted above in gv_camcap_load) - not the canvas hooks.
    assert "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE" not in mc[j - 80:j] and "camcap's ZCAM check and camraw stay dev-only" in mc[j - 400:j]
    assert "gv_egomo_load(alloc_gv_dm); gv_camcap_load(); gv_camraw_load(); }" in mc
    assert "#ifndef CV_CAMCAP\n#define CV_CAMCAP 0" in cl
    k = ct.index("gv_camcap_check(zsm, 3600u, 80u, 24.f)")   # R7: every 8th tier frame, the most-moving check kept
    assert "#if CV_CAMCAP" in ct[k - 400:k], "the harvest hook only with CV_CAMCAP"
    assert "#define CF_FOLLOW_ARMED() (GCAM.trusted_any)" in cf and "#define CF_FOLLOW_CAND(c) ((c)->tr.trusted)" in cf,         "without camcap the follow needs 30/30 as before"
    assert "#define CF_FOLLOW_ARMED() (g_camrun ? camtrust_armed() : (GCAM.trusted_any || (g_camcap && !g_camcap_r2 && camcap_untrusted_ok())))" in gv
    assert "int vote = (ha && GCAM.trusted_any) ? cam_cap_vote(a.status, &a) : CAM_VOTE_NONE;" in cc, \
        "untrusted checks must not vote for LOCKED"   # R9: the vote rule moved to camcb.c cam_cap_vote (status OK, 64 far)
    assert "UNTRUSTED" in cc
    # R4: strict watch, pair line, r2 token
    # R5: CS-bound VS buffers followed under camcap; stuck retry and offset evaluation are no-ops without it
    assert "#define CF_GPU_ONLY(flags, stage, prefer) (((flags) & PM4_CAMF_CS) || (stage) == CAM_STAGE_CS || (prefer))" in cf
    assert "if (CF_GPU_ONLY(pl.flags[k], pl.watch[k].stage, pl.prefer_gpu[k])) {" in cf
    assert "#define GVCAM_STUCK_RETRY(st0, st1, d0, d1) 0" in gc and "do { } while (0)" in gc
    assert "#define GVCAM_STUCK_RETRY(st0, st1, d0, d1) (GVCAM_RULES() && gvcam_mem_kept() && camcap_stuck_retry(" in gv and \
        "#define GVCAM_RULES() (g_camcap ? !g_camcap_r2 : (g_camrun && gvcam_no_vectors()))" in gv   # R11: camcap / CAMPROD
    assert "CAMCAP offsets #%d f %u/%u" in cc and "CAMCAP stuck #%u" in cc
    assert "#define GVCAM_STRICT_WATCH() 0" in gc and "#define GVCAM_PAIR_LOG(bank, w, ci, pv, cv, rot) do { } while (0)" in gc,         "without camcap: the old copy rule, no pair line"
    assert "#define GVCAM_STRICT_WATCH() (GVCAM_RULES())" in gv and "#define GVCAM_ZNEAR_SCENE() (!g_camcap_r2)" in gv
    rs = gc[gc.index("static void gvcam_resolve_slot("):gc.index("// Emit GPU DMA_DATA")]
    assert "GCAM.slot_skip[bank][s] |= 1u << w;" in rs and "GCAM.slot_frame[bank][s] = R.frames;" in rs
    sn = gc[gc.index("static void gvcam_snap_cpu_slot("):gc.index("// Submit thread (at gv_frame_end under g_lock)")]
    assert "if (GVCAM_STRICT_WATCH() && ((GCAM.slot_skip[bank][s] >> w) & 1u)) continue;" in sn
    assert "GCAM.nonconsec++" in gc and "CAMCAP pair %s #%d w%d: f %u/%u (d %d) z f %u" in cc and "g_camcap_r2 = 1;" in cc
    print("C wiring: dev-only, file-gated; canvas never reads the camera; capture before the list is spent; "
          "2 MB margin only under camcap; harvest hook only with CV_CAMCAP; LOCK vote via gv_cam_mv_confirm")


def main() -> None:
    part_ab()
    part_c()
    print("test_camcap: all checks passed")


if __name__ == "__main__":
    main()
