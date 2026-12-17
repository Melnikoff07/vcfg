/* egomo.h - EGOMO: camera ego-motion from colour + Z32F depth without ViewProj search.
   /data/bb_probe/egomo (off by default = bit-for-bit identical to e76c369).
   Coarse 80x45 (3600 blocks) luma-SAD correspondences + robust RANSAC + Huber/Tukey IRLS
   3-DoF / 6-DoF pose solver + quarter-grid 480x270 3x3 SAD edge refinement (FlowRefine idea).
   Pure 7-bit ASCII, 0 libm calls, own code (MIT). */
#pragma once
#include <stdint.h>
#include <stddef.h>

#define EGO_BW 80u
#define EGO_BH 45u
#define EGO_N  (EGO_BW * EGO_BH)   /* 3600 blocks */
#define EGO_QW 480u
#define EGO_QH 270u
#define EGO_VEC_BYTES  (EGO_QW * EGO_QH * 4u)   /* 518,400 B (16_16 FLOAT) */
#define EGO_CAND_BYTES (EGO_QW * EGO_QH * 4u)   /* 518,400 B (16_16 FLOAT raw pose) */
#define EGO_SAMP_BYTES (EGO_N * 16u)            /* 57,600 B ({u, v, rho, w}) */

/* One 80x45 block sample written by egomo_bm (16 bytes, row-major iy * 80 + ix) */
typedef struct {
    float u;     /* B -> A horizontal motion in 1920x1080 display px */
    float v;     /* B -> A vertical motion in 1920x1080 display px */
    float rho;   /* positive depth factor: z for reversed Z, (1 - z) for standard Z */
    float w;     /* 1.0f if reliable static-world candidate, 0.0f if rejected */
} ego_samp_t;

/* Solved camera pose B -> A (64 bytes): P_A = R * d_B + t * rho, d_B = (xn/fx, yn/fy, 1) */
typedef struct {
    float R[9];      /* 3x3 rotation matrix, row-major */
    float t[3];      /* 3D translation scaled for raw rho */
    float fx, fy;    /* projection focal scale: fx = 1 / tan(hfov / 2), fy = fx * 16 / 9 */
    float inl;       /* inlier ratio in [0, 1] */
    uint32_t ok;     /* 1 = valid pose, 0 = insufficient evidence (emit 0 / NaN) */
} ego_pose_t;

/* ---- Self-contained math (0 libm symbols even at -O0 -fno-builtin) ---- */
static inline float ego_fabsf(float x) { return x < 0.0f ? -x : x; }
static inline double ego_fabsd(double x) { return x < 0.0 ? -x : x; }

static inline float ego_sqrtf(float x)
{
    if (!(x > 0.0f)) return 0.0f;
    union { float f; uint32_t u; } v = { x };
    v.u = 0x1fbd1df5u + (v.u >> 1);
    float r = v.f;
    r = 0.5f * (r + x / r);
    r = 0.5f * (r + x / r);
    return r;
}

static inline float ego_rsqrtf(float x)
{
    if (!(x > 0.0f)) return 0.0f;
    union { float f; uint32_t u; } v = { x };
    v.u = 0x5f3759dfu - (v.u >> 1);
    float y = v.f, hx = 0.5f * x;
    y = y * (1.5f - hx * y * y);
    y = y * (1.5f - hx * y * y);
    return y;
}

static inline double ego_sqrtd(double x)
{
    if (!(x > 0.0)) return 0.0;
    double r = (double)ego_sqrtf((float)x);
    if (!(r > 0.0)) r = x > 1.0 ? x : 1.0;
    r = 0.5 * (r + x / r);
    r = 0.5 * (r + x / r);
    return r;
}

static inline double ego_sind(double x)
{
    const double pi = 3.14159265358979323846, twopi = 6.28318530717958647692;
    while (x > pi) x -= twopi;
    while (x < -pi) x += twopi;
    double x2 = x * x, t = x, s = x;
    for (int i = 1; i <= 9; ++i) {
        t *= -x2 / (double)((2 * i) * (2 * i + 1));
        s += t;
    }
    return s;
}

static inline double ego_cosd(double x)
{
    return ego_sind(x + 1.57079632679489661923);
}

static inline double ego_tand_deg_half(float deg)
{
    double a = (double)deg * (3.14159265358979323846 / 360.0);
    double c = ego_cosd(a);
    return c > 1e-6 ? ego_sind(a) / c : 1.0;
}

static inline void ego_fx_fy_from_hfov(float hfov_deg, float *fx, float *fy)
{
    if (!(hfov_deg >= 35.0f && hfov_deg <= 135.0f)) hfov_deg = 75.0f;
    float f = (float)(1.0 / ego_tand_deg_half(hfov_deg));
    *fx = f;
    *fy = f * (1920.0f / 1080.0f);
}

static inline void ego_rodrigues(const double w[3], double R[9])
{
    double w0 = w[0], w1 = w[1], w2 = w[2];
    double th2 = w0 * w0 + w1 * w1 + w2 * w2;
    double sc, cc;
    if (th2 < 0.5) {
        sc = 1.0 - th2 * (0.16666666666666666 - th2 * (0.008333333333333333 - th2 * 0.0001984126984126984));
        cc = 0.5 - th2 * (0.041666666666666664 - th2 * (0.001388888888888889 - th2 * 0.0000248015873015873));
    } else {
        double th = ego_sqrtd(th2), inv = 1.0 / th;
        sc = ego_sind(th) * inv;
        cc = (1.0 - ego_cosd(th)) * (inv * inv);
    }
    double x00 = w0 * w0, x11 = w1 * w1, x22 = w2 * w2;
    double c01 = cc * w0 * w1, c02 = cc * w0 * w2, c12 = cc * w1 * w2;
    double s0 = sc * w0, s1 = sc * w1, s2 = sc * w2;
    R[0] = 1.0 - cc * (x11 + x22);
    R[1] = c01 - s2;
    R[2] = c02 + s1;
    R[3] = c01 + s2;
    R[4] = 1.0 - cc * (x00 + x22);
    R[5] = c12 - s0;
    R[6] = c02 - s1;
    R[7] = c12 + s0;
    R[8] = 1.0 - cc * (x00 + x11);
}

static inline void ego_log_so3(const double R[9], double w[3])
{
    double vx = R[7] - R[5], vy = R[2] - R[6], vz = R[3] - R[1];
    double s2 = vx * vx + vy * vy + vz * vz;
    double tr = (R[0] + R[4] + R[8] - 1.0) * 0.5;
    if (s2 < 1e-16) {
        w[0] = 0.5 * vx; w[1] = 0.5 * vy; w[2] = 0.5 * vz;
        return;
    }
    double s = 0.5 * ego_sqrtd(s2);
    if (s > 1.0) s = 1.0;
    double ang;
    if (tr >= 0.0) {
        double t = s / (1.0 + tr);
        double t2 = t * t, p = t, a = t;
        for (int i = 1; i <= 6; ++i) { p *= -t2; a += p / (double)(2 * i + 1); }
        ang = 2.0 * a;
    } else {
        double t = s / (1.0 - tr);
        double t2 = t * t, p = t, a = t;
        for (int i = 1; i <= 6; ++i) { p *= -t2; a += p / (double)(2 * i + 1); }
        ang = 3.14159265358979323846 - 2.0 * a;
    }
    double k = ang / (2.0 * s);
    w[0] = k * vx; w[1] = k * vy; w[2] = k * vz;
}

/* Known title family default horizontal FOV (degrees); 0 = unknown -> 75 deg + IO auto-calibration */
static inline float egomo_default_hfov(const char *title, int (*same_fn)(const char *, const char *))
{
    if (!title || !title[0]) return 75.0f;
    int c05571 = same_fn ? same_fn(title, "CUSA05571")
                         : (title[0] == 'C' && title[4] == '0' && title[5] == '5' && title[6] == '5' && title[7] == '7' && title[8] == '1');
    if (c05571) return 91.4929f;
    int c00207 = same_fn ? same_fn(title, "CUSA00207")
                         : (title[0] == 'C' && title[4] == '0' && title[5] == '0' && title[6] == '2' && title[7] == '0' && title[8] == '7');
    if (c00207) return 70.0060f;
    return 0.0f;
}

/* Parse /data/bb_probe/egomo:
   - NULL or empty / whitespace / comments only -> 0 (off)
   - "0" or "off" -> 0 (off)
   - "1" / "*" / "all" / "on" -> 1 (on for every title)
   - CUSAxxxxx tokens -> 1 if matching title (or regional family via same_fn)
   - optional "hfov=<deg>" token sets *hfov_out (35..135 deg) and *hfov_fixed = 1 */
static inline int egomo_flag_decide(const char *text, const char *title,
                                    int (*same_fn)(const char *, const char *),
                                    float *hfov_out, int *hfov_fixed)
{
    if (hfov_fixed) *hfov_fixed = 0;
    float def_fov = egomo_default_hfov(title, same_fn);
    if (hfov_out) *hfov_out = def_fov > 0.0f ? def_fov : 75.0f;
    if (hfov_fixed && def_fov > 0.0f) *hfov_fixed = 1;
    if (!text) return 0;

    int match = 0, global_on = 0;
    const char *p = text;
    while (*p) {
        while (*p == ' ' || *p == '\t' || *p == ',' || *p == ';' || *p == '\r' || *p == '\n') ++p;
        if (*p == '#') {
            while (*p && *p != '\n') ++p;
            continue;
        }
        if (!*p) break;
        const char *s = p;
        while (*p && *p != ' ' && *p != '\t' && *p != ',' && *p != ';' && *p != '\r' && *p != '\n' && *p != '#') ++p;
        size_t n = (size_t)(p - s);
        if (n >= 6u && (s[0] == 'h' || s[0] == 'H') && (s[1] == 'f' || s[1] == 'F') &&
            (s[2] == 'o' || s[2] == 'O') && (s[3] == 'v' || s[3] == 'V') && s[4] == '=') {
            double v = 0.0, frac = 0.1;
            int dot = 0, ok = 0;
            for (size_t i = 5u; i < n; ++i) {
                if (s[i] == '.' && !dot) { dot = 1; continue; }
                if (s[i] >= '0' && s[i] <= '9') {
                    ok = 1;
                    if (!dot) v = v * 10.0 + (double)(s[i] - '0');
                    else { v += (double)(s[i] - '0') * frac; frac *= 0.1; }
                } else { ok = 0; break; }
            }
            if (ok && v >= 35.0 && v <= 135.0) {
                if (hfov_out) *hfov_out = (float)v;
                if (hfov_fixed) *hfov_fixed = 1;
            }
            continue;
        }
        if ((n == 1u && s[0] == '0') ||
            (n == 3u && (s[0] | 32) == 'o' && (s[1] | 32) == 'f' && (s[2] | 32) == 'f'))
            return 0;
        if ((n == 1u && (s[0] == '1' || s[0] == '*')) ||
            (n == 2u && (s[0] | 32) == 'o' && (s[1] | 32) == 'n') ||
            (n == 3u && (s[0] | 32) == 'a' && (s[1] | 32) == 'l' && (s[2] | 32) == 'l')) {
            global_on = 1;
            continue;
        }
        if (n == 9u && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A' && title && title[0]) {
            char tok[10];
            for (size_t i = 0; i < 9u; ++i) tok[i] = s[i];
            tok[9] = 0;
            if (same_fn ? same_fn(tok, title) : (
                tok[4] == title[4] && tok[5] == title[5] && tok[6] == title[6] && tok[7] == title[7] && tok[8] == title[8]))
                match = 1;
        }
    }
    return global_on || match;
}

/* Quickselect k-th smallest in a[0..n-1] (in-place) */
static inline float ego_kth_f(float *a, int n, int k)
{
    if (n <= 0) return 0.0f;
    if (k < 0) k = 0;
    if (k >= n) k = n - 1;
    int l = 0, r = n - 1;
    while (l < r) {
        float piv = a[(l + r) >> 1];
        int i = l, j = r;
        while (i <= j) {
            while (a[i] < piv) ++i;
            while (a[j] > piv) --j;
            if (i <= j) { float t = a[i]; a[i] = a[j]; a[j] = t; ++i; --j; }
        }
        if (k <= j) r = j;
        else if (k >= i) l = i;
        else break;
    }
    return a[k];
}

/* Loop-free 6x6 symmetric positive-definite LDL^T solver in float (0 sqrt, 0 loops, 0 pivoting overhead at -O0) */
static inline int ego_solve_spd6f(
    float a00, float a01, float a02, float a03, float a04, float a05,
    float a11, float a12, float a13, float a14, float a15,
    float a22, float a23, float a24, float a25,
    float a33, float a34, float a35,
    float a44, float a45, float a55,
    float b0, float b1, float b2, float b3, float b4, float b5,
    float x[6])
{
    if (!(a00 > 1e-12f)) return 0;
    float id0 = 1.0f / a00;
    float l10 = a01 * id0, l20 = a02 * id0, l30 = a03 * id0, l40 = a04 * id0, l50 = a05 * id0;

    float d1 = a11 - l10 * a01;
    if (!(d1 > 1e-12f)) return 0;
    float id1 = 1.0f / d1;
    float t21 = a12 - l20 * a01, t31 = a13 - l30 * a01, t41 = a14 - l40 * a01, t51 = a15 - l50 * a01;
    float l21 = t21 * id1, l31 = t31 * id1, l41 = t41 * id1, l51 = t51 * id1;

    float d2 = a22 - l20 * a02 - l21 * t21;
    if (!(d2 > 1e-12f)) return 0;
    float id2 = 1.0f / d2;
    float t32 = a23 - l30 * a02 - l31 * t21;
    float t42 = a24 - l40 * a02 - l41 * t21;
    float t52 = a25 - l50 * a02 - l51 * t21;
    float l32 = t32 * id2, l42 = t42 * id2, l52 = t52 * id2;

    float d3 = a33 - l30 * a03 - l31 * t31 - l32 * t32;
    if (!(d3 > 1e-12f)) return 0;
    float id3 = 1.0f / d3;
    float t43 = a34 - l40 * a03 - l41 * t31 - l42 * t32;
    float t53 = a35 - l50 * a03 - l51 * t31 - l52 * t32;
    float l43 = t43 * id3, l53 = t53 * id3;

    float d4 = a44 - l40 * a04 - l41 * t41 - l42 * t42 - l43 * t43;
    if (!(d4 > 1e-12f)) return 0;
    float id4 = 1.0f / d4;
    float t54 = a45 - l50 * a04 - l51 * t41 - l52 * t42 - l53 * t43;
    float l54 = t54 * id4;

    float d5 = a55 - l50 * a05 - l51 * t51 - l52 * t52 - l53 * t53 - l54 * t54;
    if (!(d5 > 1e-12f)) return 0;
    float id5 = 1.0f / d5;

    float y0 = b0;
    float y1 = b1 - l10 * y0;
    float y2 = b2 - l20 * y0 - l21 * y1;
    float y3 = b3 - l30 * y0 - l31 * y1 - l32 * y2;
    float y4 = b4 - l40 * y0 - l41 * y1 - l42 * y2 - l43 * y3;
    float y5 = b5 - l50 * y0 - l51 * y1 - l52 * y2 - l53 * y3 - l54 * y4;

    float x5 = y5 * id5;
    float x4 = y4 * id4 - l54 * x5;
    float x3 = y3 * id3 - l43 * x4 - l53 * x5;
    float x2 = y2 * id2 - l32 * x3 - l42 * x4 - l52 * x5;
    float x1 = y1 * id1 - l21 * x2 - l31 * x3 - l41 * x4 - l51 * x5;
    float x0 = y0 * id0 - l10 * x1 - l20 * x2 - l30 * x3 - l40 * x4 - l50 * x5;
    x[0] = x0; x[1] = x1; x[2] = x2; x[3] = x3; x[4] = x4; x[5] = x5;
    return 1;
}

typedef struct {
    float rx, ry, qx, qy, u, v, rho, mag;
} ego_pt_t;

static inline double ego_eval_pose(const ego_pt_t *pts, int n, const double R[9], const double t[3],
                                   double fx, double fy, double *inl_out, double *min_pz_p80, float rho_p80)
{
    float sx = (float)(fx * 960.0), sy = (float)(fy * 540.0);
    float r0 = (float)R[0], r1 = (float)R[1], r2 = (float)R[2];
    float r3 = (float)R[3], r4 = (float)R[4], r5 = (float)R[5];
    float r6 = (float)R[6], r7 = (float)R[7], r8 = (float)R[8];
    float t0 = (float)t[0], t1 = (float)t[1], t2 = (float)t[2];
    float sum = 0.0f, min_pz = 1e9f;
    int inl = 0, chk_pz = (min_pz_p80 != NULL);
    for (int i = 0; i < n; ++i) {
        const ego_pt_t *p = &pts[i];
        float rx = p->rx, ry = p->ry, rho = p->rho;
        float rz = r6 * rx + r7 * ry + r8;
        float P2 = rz + rho * t2;
        if (chk_pz) {
            float rc = rho < rho_p80 ? rho : rho_p80;
            float pzc = rz + rc * t2;
            if (pzc < min_pz) min_pz = pzc;
        }
        if (!(P2 > 1e-3f)) {
            sum += 1.0f;
            continue;
        }
        float invz = 1.0f / P2;
        float P0 = r0 * rx + r1 * ry + r2 + rho * t0;
        float P1 = r3 * rx + r4 * ry + r5 + rho * t1;
        float du = p->u - (P0 * invz - rx) * sx;
        float dv = p->v + (P1 * invz - ry) * sy;
        float e2 = du * du + dv * dv;
        float tau = 1.5f + 0.03f * p->mag;
        float t2_tol = tau * tau;
        if (e2 < t2_tol) { ++inl; sum += e2 / t2_tol; }
        else sum += 1.0f;
    }
    if (inl_out) *inl_out = (double)inl / (double)n;
    if (min_pz_p80) *min_pz_p80 = (double)min_pz;
    return (double)sum / (double)n;
}

static inline double ego_irls_refine_R(const ego_pt_t *pts, int n, float *scratch,
                                       double R[9], double t_io[3], int dof,
                                       double fx, double fy, float rho_p90, int iters,
                                       double *inl_out, double *min_pz_out, float rho_p80)
{
    int is6 = (dof == 6);
    float sxf = (float)(fx * 960.0), syf = (float)(fy * 540.0);
    float lam_tf = 0.02f * rho_p90 * rho_p90;
    double lam = 1e-3;
    if (n > 200) n = 200;

    /* Reuse caller scratch[200..2599] for ping-pong projection buffers so accepted steps do 0 redundant projections */
    float *cur_b = scratch + 200, *nxt_b = scratch + 1400;
    {
        float r0 = (float)R[0], r1 = (float)R[1], r2 = (float)R[2];
        float r3 = (float)R[3], r4 = (float)R[4], r5 = (float)R[5];
        float r6 = (float)R[6], r7 = (float)R[7], r8 = (float)R[8];
        float t0 = (float)t_io[0], t1 = (float)t_io[1], t2 = (float)t_io[2];
        float *q = cur_b;
        for (int i = 0; i < n; ++i, q += 6) {
            const ego_pt_t *p = &pts[i];
            float rx = p->rx, ry = p->ry, rho = p->rho;
            float P2 = r6 * rx + r7 * ry + r8 + rho * t2;
            if (!(P2 > 1e-4f)) { q[0] = -1.0f; continue; }
            float invz = 1.0f / P2;
            float ux = (r0 * rx + r1 * ry + r2 + rho * t0) * invz;
            float uy = (r3 * rx + r4 * ry + r5 + rho * t1) * invz;
            float ru = p->u - (ux - rx) * sxf;
            float rv = p->v + (uy - ry) * syf;
            q[0] = ru * ru + rv * rv;
            q[1] = ru; q[2] = rv; q[3] = ux; q[4] = uy; q[5] = invz;
        }
    }

    float sig = 6.0f;
    for (int it = 0; it < iters; ++it) {
        int ninl = 0;
        const float *q0 = cur_b;
        int st_s = (n > 96) ? 4 : 2, st_q = st_s * 6;
        for (int i = 0; i < n; i += st_s, q0 += st_q) {
            float rn2 = q0[0];
            if (rn2 >= 0.0f) {
                float tol = 3.0f + 0.05f * pts[i].mag;
                if (rn2 < 4.0f * tol * tol) scratch[ninl++] = rn2;
            }
        }
        sig = (ninl >= 6) ? (1.4826f * ego_sqrtf(ego_kth_f(scratch, ninl, ninl >> 1))) : 6.0f;
        if (sig < 0.75f) sig = 0.75f;
        if (sig > 12.0f) sig = 12.0f;
        int huber = (it == 0);
        float kh = 2.0f * sig, kh2 = kh * kh, ct = 4.685f * sig, ct2 = ct * ct, inv_ct2 = 1.0f / ct2;
        float c_ceil = huber ? (2.0f * kh2) : (ct2 * 0.16666667f);

        float r0 = (float)R[0], r1 = (float)R[1], r2 = (float)R[2];
        float r3 = (float)R[3], r4 = (float)R[4], r5 = (float)R[5];
        float r6 = (float)R[6], r7 = (float)R[7], r8 = (float)R[8];
        float t0f = (float)t_io[0], t1f = (float)t_io[1], t2f = (float)t_io[2];

        float h00 = 0.f, h01 = 0.f, h02 = 0.f, h03 = 0.f, h04 = 0.f, h05 = 0.f;
        float h11 = 0.f, h12 = 0.f, h13 = 0.f, h14 = 0.f, h15 = 0.f;
        float h22 = 0.f, h23 = 0.f, h24 = 0.f, h25 = 0.f;
        float h33 = 0.f, h35 = 0.f, h44 = 0.f, h45 = 0.f, h55 = 0.f;
        float g0 = 0.f, g1 = 0.f, g2 = 0.f, g3 = 0.f, g4 = 0.f, g5 = 0.f;
        float wsum = 0.f, cost0 = 0.f;

        const float *q = cur_b;
        for (int i = 0; i < n; ++i, q += 6) {
            float rn2 = q[0];
            if (rn2 < 0.0f) { cost0 += c_ceil; continue; }
            float wt = 0.0f;
            if (huber) {
                if (rn2 <= kh2) {
                    wt = 1.0f;
                    cost0 += 0.5f * rn2;
                } else {
                    float r = ego_sqrtf(rn2);
                    wt = kh / (r + 1e-12f);
                    cost0 += kh * (r - 0.5f * kh);
                }
            } else if (rn2 < ct2) {
                float qt = 1.0f - rn2 * inv_ct2;
                wt = qt * qt;
                cost0 += c_ceil * (1.0f - qt * wt);
            } else {
                cost0 += c_ceil;
                continue;
            }
            wsum += wt;
            const ego_pt_t *p = &pts[i];
            float rx = p->rx, ry = p->ry;
            float Rd0 = r0 * rx + r1 * ry + r2;
            float Rd1 = r3 * rx + r4 * ry + r5;
            float Rd2 = r6 * rx + r7 * ry + r8;
            float ru = q[1], rv = q[2], ux = q[3], uy = q[4], invz = q[5];
            float sxz = sxf * invz, syz = syf * invz;
            float j00 = -sxz * ux * Rd1, j01 = sxz * (Rd2 + ux * Rd0), j02 = -sxz * Rd1;
            float j10 = syz * (Rd2 + uy * Rd1), j11 = -syz * uy * Rd0, j12 = -syz * Rd0;
            float wru = wt * ru, wrv = wt * rv;
            g0 += j00 * wru + j10 * wrv;
            g1 += j01 * wru + j11 * wrv;
            g2 += j02 * wru + j12 * wrv;
            h00 += wt * (j00 * j00 + j10 * j10);
            h01 += wt * (j00 * j01 + j10 * j11);
            h02 += wt * (j00 * j02 + j10 * j12);
            h11 += wt * (j01 * j01 + j11 * j11);
            h12 += wt * (j01 * j02 + j11 * j12);
            h22 += wt * (j02 * j02 + j12 * j12);
            if (is6) {
                float rho = p->rho;
                float j03 = sxz * rho, j05 = -j03 * ux;
                float j14 = -syz * rho, j15 = -j14 * uy;
                g3 += j03 * wru;
                g4 += j14 * wrv;
                g5 += j05 * wru + j15 * wrv;
                h03 += wt * (j00 * j03);
                h04 += wt * (j10 * j14);
                h05 += wt * (j00 * j05 + j10 * j15);
                h13 += wt * (j01 * j03);
                h14 += wt * (j11 * j14);
                h15 += wt * (j01 * j05 + j11 * j15);
                h23 += wt * (j02 * j03);
                h24 += wt * (j12 * j14);
                h25 += wt * (j02 * j05 + j12 * j15);
                h33 += wt * (j03 * j03);
                h35 += wt * (j03 * j05);
                h44 += wt * (j14 * j14);
                h45 += wt * (j14 * j15);
                h55 += wt * (j05 * j05 + j15 * j15);
            }
        }
        if (wsum < 5.0f) break;
        if (is6) {
            h33 += lam_tf; g3 -= lam_tf * t0f; cost0 += 0.5f * lam_tf * t0f * t0f;
            h44 += lam_tf; g4 -= lam_tf * t1f; cost0 += 0.5f * lam_tf * t1f * t1f;
            h55 += lam_tf; g5 -= lam_tf * t2f; cost0 += 0.5f * lam_tf * t2f * t2f;
        }

        int accepted = 0;
        float stepf[6] = {0};
        for (int tr = 0; tr < 2; ++tr) {
            float lmf = 1.0f + (float)lam;
            int ok_s;
            if (!is6) {
                ok_s = ego_solve_spd6f(
                    h00 * lmf + 1e-6f, h01, h02, 0.f, 0.f, 0.f,
                    h11 * lmf + 1e-6f, h12, 0.f, 0.f, 0.f,
                    h22 * lmf + 1e-6f, 0.f, 0.f, 0.f,
                    1.f, 0.f, 0.f, 1.f, 0.f, 1.f,
                    g0, g1, g2, 0.f, 0.f, 0.f, stepf);
            } else {
                ok_s = ego_solve_spd6f(
                    h00 * lmf + 1e-6f, h01, h02, h03, h04, h05,
                    h11 * lmf + 1e-6f, h12, h13, h14, h15,
                    h22 * lmf + 1e-6f, h23, h24, h25,
                    h33 * lmf + 1e-6f, 0.f, h35,
                    h44 * lmf + 1e-6f, h45, h55 * lmf + 1e-6f,
                    g0, g1, g2, g3, g4, g5, stepf);
            }
            if (!ok_s) { lam *= 8.0; continue; }
            double wd[3] = { (double)stepf[0], (double)stepf[1], (double)stepf[2] };
            double dR[9], Rnew[9];
            double tn0 = t_io[0], tn1 = t_io[1], tn2 = t_io[2];
            ego_rodrigues(wd, dR);
            Rnew[0] = dR[0] * R[0] + dR[1] * R[3] + dR[2] * R[6];
            Rnew[1] = dR[0] * R[1] + dR[1] * R[4] + dR[2] * R[7];
            Rnew[2] = dR[0] * R[2] + dR[1] * R[5] + dR[2] * R[8];
            Rnew[3] = dR[3] * R[0] + dR[4] * R[3] + dR[5] * R[6];
            Rnew[4] = dR[3] * R[1] + dR[4] * R[4] + dR[5] * R[7];
            Rnew[5] = dR[3] * R[2] + dR[4] * R[5] + dR[5] * R[8];
            Rnew[6] = dR[6] * R[0] + dR[7] * R[3] + dR[8] * R[6];
            Rnew[7] = dR[6] * R[1] + dR[7] * R[4] + dR[8] * R[7];
            Rnew[8] = dR[6] * R[2] + dR[7] * R[5] + dR[8] * R[8];
            if (is6) { tn0 += (double)stepf[3]; tn1 += (double)stepf[4]; tn2 += (double)stepf[5]; }

            float nr0 = (float)Rnew[0], nr1 = (float)Rnew[1], nr2 = (float)Rnew[2];
            float nr3 = (float)Rnew[3], nr4 = (float)Rnew[4], nr5 = (float)Rnew[5];
            float nr6 = (float)Rnew[6], nr7 = (float)Rnew[7], nr8 = (float)Rnew[8];
            float nt0 = (float)tn0, nt1 = (float)tn1, nt2 = (float)tn2;
            float cost1 = is6 ? (0.5f * lam_tf * (nt0 * nt0 + nt1 * nt1 + nt2 * nt2)) : 0.0f;
            float *qn = nxt_b;
            for (int i = 0; i < n; ++i, qn += 6) {
                const ego_pt_t *p = &pts[i];
                float rx = p->rx, ry = p->ry, rho = p->rho;
                float P2 = nr6 * rx + nr7 * ry + nr8 + rho * nt2;
                if (!(P2 > 1e-4f)) { qn[0] = -1.0f; cost1 += c_ceil; continue; }
                float invz = 1.0f / P2;
                float ux = (nr0 * rx + nr1 * ry + nr2 + rho * nt0) * invz;
                float uy = (nr3 * rx + nr4 * ry + nr5 + rho * nt1) * invz;
                float ru0 = p->u - (ux - rx) * sxf;
                float rv0 = p->v + (uy - ry) * syf;
                float rn2 = ru0 * ru0 + rv0 * rv0;
                qn[0] = rn2; qn[1] = ru0; qn[2] = rv0; qn[3] = ux; qn[4] = uy; qn[5] = invz;
                if (huber) {
                    if (rn2 <= kh2) cost1 += 0.5f * rn2;
                    else cost1 += kh * (ego_sqrtf(rn2) - 0.5f * kh);
                } else if (rn2 < ct2) {
                    float qt = 1.0f - rn2 * inv_ct2;
                    cost1 += c_ceil * (1.0f - qt * qt * qt);
                } else {
                    cost1 += c_ceil;
                }
            }
            if (cost1 <= cost0 + 1e-3f) {
                for (int k = 0; k < 9; ++k) R[k] = Rnew[k];
                t_io[0] = tn0; t_io[1] = tn1; t_io[2] = tn2;
                float *swp = cur_b; cur_b = nxt_b; nxt_b = swp;
                lam = (lam * 0.3 > 1e-7) ? lam * 0.3 : 1e-7;
                accepted = 1;
                break;
            }
            lam *= 8.0;
        }
        if (!accepted) break;
        float w2 = stepf[0] * stepf[0] + stepf[1] * stepf[1] + stepf[2] * stepf[2];
        float t2s = is6 ? ((stepf[3] * stepf[3] + stepf[4] * stepf[4] + stepf[5] * stepf[5]) * rho_p90 * rho_p90) : 0.0f;
        if (it >= 1 && w2 < 1e-8f && t2s < 1e-8f) break;
    }
    return ego_eval_pose(pts, n, R, t_io, fx, fy, inl_out, min_pz_out, rho_p80);
}

/* Fast float 2-ray SO(3) orthonormal triad for RANSAC hypothesis generation */
static inline int ego_triad_2pt_f(const ego_pt_t *p0, const ego_pt_t *p1, float R[9])
{
    float d0x = p0->rx, d0y = p0->ry;
    float id0 = ego_rsqrtf(d0x * d0x + d0y * d0y + 1.0f);
    d0x *= id0; d0y *= id0; float d0z = id0;

    float b1x = p1->rx, b1y = p1->ry;
    float d2x = d0y - d0z * b1y;
    float d2y = d0z * b1x - d0x;
    float d2z = d0x * b1y - d0y * b1x;
    float n2d = d2x * d2x + d2y * d2y + d2z * d2z;
    if (!(n2d > 1e-4f)) return 0;
    float id2 = ego_rsqrtf(n2d);
    d2x *= id2; d2y *= id2; d2z *= id2;
    float d1x = d2y * d0z - d2z * d0y;
    float d1y = d2z * d0x - d2x * d0z;
    float d1z = d2x * d0y - d2y * d0x;

    float q0x = p0->qx, q0y = p0->qy;
    float iq0 = ego_rsqrtf(q0x * q0x + q0y * q0y + 1.0f);
    q0x *= iq0; q0y *= iq0; float q0z = iq0;

    float a1x = p1->qx, a1y = p1->qy;
    float q2x = q0y - q0z * a1y;
    float q2y = q0z * a1x - q0x;
    float q2z = q0x * a1y - q0y * a1x;
    float n2q = q2x * q2x + q2y * q2y + q2z * q2z;
    if (!(n2q > 1e-4f)) return 0;
    float iq2 = ego_rsqrtf(n2q);
    q2x *= iq2; q2y *= iq2; q2z *= iq2;
    float q1x = q2y * q0z - q2z * q0y;
    float q1y = q2z * q0x - q2x * q0z;
    float q1z = q2x * q0y - q2y * q0x;

    R[0] = q0x * d0x + q1x * d1x + q2x * d2x;
    R[1] = q0x * d0y + q1x * d1y + q2x * d2y;
    R[2] = q0x * d0z + q1x * d1z + q2x * d2z;
    R[3] = q0y * d0x + q1y * d1x + q2y * d2x;
    R[4] = q0y * d0y + q1y * d1y + q2y * d2y;
    R[5] = q0y * d0z + q1y * d1z + q2y * d2z;
    R[6] = q0z * d0x + q1z * d1x + q2z * d2x;
    R[7] = q0z * d0y + q1z * d1y + q2z * d2y;
    R[8] = q0z * d0z + q1z * d1z + q2z * d2z;
    return (R[8] > 0.72f && (R[0] + R[4] + R[8]) > 2.2f);
}

/* Closed-form exact 2-ray SO(3) orthonormal triad R = [q0, q1, q2] * [d0, d1, d2]^T (double precision, 0 iterations) */
static inline int ego_triad_2pt(const ego_pt_t *p0, const ego_pt_t *p1, double R[9])
{
    double d0x = p0->rx, d0y = p0->ry;
    double id0 = 1.0 / ego_sqrtd(d0x * d0x + d0y * d0y + 1.0);
    d0x *= id0; d0y *= id0; double d0z = id0;

    double b1x = p1->rx, b1y = p1->ry;
    double d2x = d0y - d0z * b1y;
    double d2y = d0z * b1x - d0x;
    double d2z = d0x * b1y - d0y * b1x;
    double n2d = d2x * d2x + d2y * d2y + d2z * d2z;
    if (!(n2d > 1e-4)) return 0;
    double id2 = 1.0 / ego_sqrtd(n2d);
    d2x *= id2; d2y *= id2; d2z *= id2;
    double d1x = d2y * d0z - d2z * d0y;
    double d1y = d2z * d0x - d2x * d0z;
    double d1z = d2x * d0y - d2y * d0x;

    double q0x = p0->qx, q0y = p0->qy;
    double iq0 = 1.0 / ego_sqrtd(q0x * q0x + q0y * q0y + 1.0);
    q0x *= iq0; q0y *= iq0; double q0z = iq0;

    double a1x = p1->qx, a1y = p1->qy;
    double q2x = q0y - q0z * a1y;
    double q2y = q0z * a1x - q0x;
    double q2z = q0x * a1y - q0y * a1x;
    double n2q = q2x * q2x + q2y * q2y + q2z * q2z;
    if (!(n2q > 1e-4)) return 0;
    double iq2 = 1.0 / ego_sqrtd(n2q);
    q2x *= iq2; q2y *= iq2; q2z *= iq2;
    double q1x = q2y * q0z - q2z * q0y;
    double q1y = q2z * q0x - q2x * q0z;
    double q1z = q2x * q0y - q2y * q0x;

    R[0] = q0x * d0x + q1x * d1x + q2x * d2x;
    R[1] = q0x * d0y + q1x * d1y + q2x * d2y;
    R[2] = q0x * d0z + q1x * d1z + q2x * d2z;
    R[3] = q0y * d0x + q1y * d1x + q2y * d2x;
    R[4] = q0y * d0y + q1y * d1y + q2y * d2y;
    R[5] = q0y * d0z + q1y * d1z + q2y * d2z;
    R[6] = q0z * d0x + q1z * d1x + q2z * d2x;
    R[7] = q0z * d0y + q1z * d1y + q2z * d2y;
    R[8] = q0z * d0z + q1z * d1z + q2z * d2z;
    double tr = R[0] + R[4] + R[8];
    return (R[8] > 0.72 && tr > 2.2);
}

/* CPU RANSAC + Huber/Tukey IRLS pose fit on up to 3600 coarse blocks (<= 0.7 ms on PS4 Jaguar -O0, keeping <= 200 pts).
   scratch_pts must hold EGO_N ego_pt_t items and scratch_f must hold EGO_N floats (caller-provided, 0 stack bloat). */
static inline int egomo_fit_pose_cpu(const ego_samp_t *samp, float fx, float fy,
                                     ego_pt_t *pts, float *scratch_f,
                                     ego_pose_t *out, double *score_out)
{
    out->R[0] = 1.0f; out->R[1] = 0.0f; out->R[2] = 0.0f;
    out->R[3] = 0.0f; out->R[4] = 1.0f; out->R[5] = 0.0f;
    out->R[6] = 0.0f; out->R[7] = 0.0f; out->R[8] = 1.0f;
    out->t[0] = out->t[1] = out->t[2] = 0.0f;
    out->fx = fx; out->fy = fy; out->inl = 0.0f; out->ok = 0u;
    if (score_out) *score_out = 1.0;
    if (!(fx > 0.1f && fy > 0.1f)) return 0;

    /* Single 4x-unrolled integer-bit pass over 3600 blocks collects all valid indices, then takes <= 200 evenly spaced points */
    uint16_t vidx[EGO_N];
    uint32_t n_val = 0u, n_mov = 0u;
    const uint32_t *wu = (const uint32_t *)samp + 3u;
    for (uint32_t idx = 0u; idx < EGO_N; idx += 4u, wu += 16u) {
        uint32_t w0 = wu[0], w1 = wu[4], w2 = wu[8], w3 = wu[12];
        if (w0 > 0x3F000000u && w0 < 0x7F800000u) { vidx[n_val++] = (uint16_t)(idx + 0u); if (w0 > 0x3F828F5Cu) ++n_mov; }
        if (w1 > 0x3F000000u && w1 < 0x7F800000u) { vidx[n_val++] = (uint16_t)(idx + 1u); if (w1 > 0x3F828F5Cu) ++n_mov; }
        if (w2 > 0x3F000000u && w2 < 0x7F800000u) { vidx[n_val++] = (uint16_t)(idx + 2u); if (w2 > 0x3F828F5Cu) ++n_mov; }
        if (w3 > 0x3F000000u && w3 < 0x7F800000u) { vidx[n_val++] = (uint16_t)(idx + 3u); if (w3 > 0x3F828F5Cu) ++n_mov; }
    }
    if (n_val < 16u) return 0;
    if (n_mov >= 32u && (n_mov << 2) >= n_val) {
        const uint32_t *sb = (const uint32_t *)samp;
        uint32_t nw_v = 0u;
        for (uint32_t k = 0u; k < n_val; ++k) {
            uint32_t idx = vidx[k];
            if (sb[(idx << 2) + 3u] > 0x3F80C49Cu) vidx[nw_v++] = (uint16_t)idx;
        }
        n_val = nw_v;
        if (n_val < 16u) return 0;
    }

    float inv_fx = 1.0f / fx, inv_fy = 1.0f / fy;
    uint32_t target_n = (n_val > 200u) ? 200u : n_val;
    int n = 0, npos = 0;
    for (uint32_t k = 0u; k < target_n; ++k) {
        uint32_t idx = vidx[(k * n_val) / target_n];
        const ego_samp_t *sp = &samp[idx];
        float u = sp->u, v = sp->v, r = sp->rho;
        if (!(u > -600.0f && u < 600.0f && v > -600.0f && v < 600.0f && r >= 0.0f && r < 10.0f)) continue;
        uint32_t iy = (idx * 3277u) >> 18, ix = idx - iy * 80u;
        float px = (float)ix * 24.0f + 12.0f;
        float py = (float)iy * 24.0f + 12.0f;
        float xn = px * (2.0f / 1920.0f) - 1.0f;
        float yn = 1.0f - py * (2.0f / 1080.0f);
        ego_pt_t *dp = &pts[n];
        dp->rx = xn * inv_fx;
        dp->ry = yn * inv_fy;
        dp->qx = ((px + u) * (2.0f / 1920.0f) - 1.0f) * inv_fx;
        dp->qy = (1.0f - (py + v) * (2.0f / 1080.0f)) * inv_fy;
        dp->u = u;
        dp->v = v;
        dp->rho = r;
        dp->mag = ego_sqrtf(u * u + v * v);
        if (r > 1e-7f) scratch_f[npos++] = r;
        ++n;
    }
    if (n < 16) return 0;

    float rho_scale = (npos >= 8) ? ego_kth_f(scratch_f, npos, (npos * 3) >> 2) : 1.0f;
    if (rho_scale < 1e-6f) rho_scale = 1e-6f;
    float inv_rs = 1.0f / rho_scale;
    for (int i = 0; i < n; ++i) {
        float rs = pts[i].rho * inv_rs;
        pts[i].rho = rs;
        scratch_f[i] = rs;
    }
    int k80 = (n * 4) / 5, k90 = (n * 9) / 10;
    float rho_p80 = ego_kth_f(scratch_f, n, k80);
    float rho_p90 = (k90 > k80) ? ego_kth_f(scratch_f + k80, n - k80, k90 - k80) : rho_p80;
    if (rho_p90 < 1e-4f) rho_p90 = 1e-4f;

    /* Compact contiguous RANSAC scoring subset (<= 40 pts) in scratch_f[2600..2999] for tight -O0 sequential loads */
    int stride = (n > 150) ? 5 : ((n > 100) ? 4 : ((n > 60) ? 3 : 2));
    float *sc_buf = scratch_f + 2600;
    int n_sc = 0;
    for (int i = 0; i < n; i += stride) {
        const ego_pt_t *p = &pts[i];
        float tl = 2.5f + 0.08f * p->mag;
        float *sb = sc_buf + n_sc * 6;
        sb[0] = p->rx; sb[1] = p->ry; sb[2] = p->u; sb[3] = p->v; sb[4] = p->rho;
        sb[5] = 1.0f / (tl * tl);
        ++n_sc;
    }
    float inv_nsc = 1.0f / (float)(n_sc ? n_sc : 1);
    uint32_t rng = 0x9E3779B9u ^ (uint32_t)n;
    float sxf = fx * 960.0f, syf = fy * 540.0f;

    /* ---- 3-DoF RANSAC (44 fast-float 2-point SO(3) triad hypotheses + identity, exact double rebuild of winner) ---- */
    double R3[9] = { 1, 0, 0, 0, 1, 0, 0, 0, 1 };
    float best3_sc = 1e9f;
    int best3_i0 = -1, best3_i1 = -1;
    for (int h = 0; h <= 44; ++h) {
        float Rhf[9] = { 1.f, 0.f, 0.f, 0.f, 1.f, 0.f, 0.f, 0.f, 1.f };
        int i0 = -1, i1 = -1;
        if (h > 0) {
            rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
            i0 = (int)(rng % (uint32_t)n);
            rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
            i1 = (int)(rng % (uint32_t)(n - 1));
            if (i1 >= i0) ++i1;
            if (!ego_triad_2pt_f(&pts[i0], &pts[i1], Rhf)) continue;
        }
        float r0 = Rhf[0], r1 = Rhf[1], r2 = Rhf[2];
        float r3 = Rhf[3], r4 = Rhf[4], r5 = Rhf[5];
        float r6 = Rhf[6], r7 = Rhf[7], r8 = Rhf[8];
        float sc = 0.0f;
        const float *sb = sc_buf;
        for (int k = 0; k < n_sc; ++k, sb += 6) {
            float rx = sb[0], ry = sb[1];
            float P2 = r6 * rx + r7 * ry + r8;
            if (!(P2 > 1e-3f)) { sc += 1.0f; continue; }
            float invz = 1.0f / P2;
            float du = sb[2] - ((r0 * rx + r1 * ry + r2) * invz - rx) * sxf;
            float dv = sb[3] + ((r3 * rx + r4 * ry + r5) * invz - ry) * syf;
            float q = (du * du + dv * dv) * sb[5];
            sc += (q < 1.0f) ? q : 1.0f;
        }
        sc *= inv_nsc;
        if (sc < best3_sc) {
            best3_sc = sc;
            best3_i0 = i0; best3_i1 = i1;
            if (h >= 16 && best3_sc < 0.03f) break;
        }
    }
    if (best3_i0 >= 0) (void)ego_triad_2pt(&pts[best3_i0], &pts[best3_i1], R3);

    double t3z[3] = {0}, inl3 = 0.0;
    double sc3 = (best3_sc < 1e8f)
                 ? ego_irls_refine_R(pts, n, scratch_f, R3, t3z, 3, (double)fx, (double)fy, rho_p90, 3, &inl3, NULL, 0.0f)
                 : 1e9;

    /* Score refined 3-DoF winner under the RANSAC metric */
    float sc3_ransac = 0.0f;
    {
        float r0 = (float)R3[0], r1 = (float)R3[1], r2 = (float)R3[2];
        float r3 = (float)R3[3], r4 = (float)R3[4], r5 = (float)R3[5];
        float r6 = (float)R3[6], r7 = (float)R3[7], r8 = (float)R3[8];
        const float *sb = sc_buf;
        for (int k = 0; k < n_sc; ++k, sb += 6) {
            float rx = sb[0], ry = sb[1];
            float P2 = r6 * rx + r7 * ry + r8;
            if (!(P2 > 1e-3f)) { sc3_ransac += 1.0f; continue; }
            float invz = 1.0f / P2;
            float du = sb[2] - ((r0 * rx + r1 * ry + r2) * invz - rx) * sxf;
            float dv = sb[3] + ((r3 * rx + r4 * ry + r5) * invz - ry) * syf;
            float q = (du * du + dv * dv) * sb[5];
            sc3_ransac += (q < 1.0f) ? q : 1.0f;
        }
        sc3_ransac *= inv_nsc;
    }

    /* ---- 6-DoF RANSAC (32 minimal 4-point DLT hypotheses via loop-free float LDL^T; 12 when R3 is already crisp) ---- */
    double best6_R[9], best6_t[3] = {0};
    for (int c = 0; c < 9; ++c) best6_R[c] = R3[c];
    float best6_dlt_sc = 1e9f;
    float best6_x[6] = {0};
    int have_best6 = 0;
    float reg_tf = 1e-6f * rho_p90 * rho_p90;
    int n_dlt = (sc3_ransac < 0.08f) ? 12 : 32;

    for (int h = 0; h < n_dlt; ++h) {
        float a00 = 1e-9f, a01 = 0.f, a02 = 0.f, a03 = 0.f, a04 = 0.f, a05 = 0.f;
        float a11 = 1e-9f, a12 = 0.f, a13 = 0.f, a14 = 0.f, a15 = 0.f;
        float a22 = 1e-9f, a23 = 0.f, a24 = 0.f, a25 = 0.f;
        float a33 = reg_tf, a35 = 0.f, a44 = reg_tf, a45 = 0.f, a55 = reg_tf;
        float b0 = 0.f, b1 = 0.f, b2 = 0.f, b3 = 0.f, b4 = 0.f, b5 = 0.f;
        for (int s = 0; s < 4; ++s) {
            rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
            const ego_pt_t *p = &pts[rng % (uint32_t)n];
            float rx = p->rx, ry = p->ry, qx = p->qx, qy = p->qy, rho = p->rho;
            float r00 = -qx * ry, r01 = 1.0f + qx * rx, r02 = -ry, r03 = rho, r05 = -qx * rho;
            float r10 = -(1.0f + qy * ry), r11 = qy * rx, r12 = rx, r14 = rho, r15 = -qy * rho;
            float y0 = qx - rx, y1 = qy - ry;
            b0 += r00 * y0 + r10 * y1;
            b1 += r01 * y0 + r11 * y1;
            b2 += r02 * y0 + r12 * y1;
            b3 += r03 * y0;
            b4 += r14 * y1;
            b5 += r05 * y0 + r15 * y1;
            a00 += r00 * r00 + r10 * r10;
            a01 += r00 * r01 + r10 * r11;
            a02 += r00 * r02 + r10 * r12;
            a03 += r00 * r03;
            a04 += r10 * r14;
            a05 += r00 * r05 + r10 * r15;
            a11 += r01 * r01 + r11 * r11;
            a12 += r01 * r02 + r11 * r12;
            a13 += r01 * r03;
            a14 += r11 * r14;
            a15 += r01 * r05 + r11 * r15;
            a22 += r02 * r02 + r12 * r12;
            a23 += r02 * r03;
            a24 += r12 * r14;
            a25 += r02 * r05 + r12 * r15;
            a33 += r03 * r03;
            a35 += r03 * r05;
            a44 += r14 * r14;
            a45 += r14 * r15;
            a55 += r05 * r05 + r15 * r15;
        }
        float x6[6];
        if (!ego_solve_spd6f(a00, a01, a02, a03, a04, a05,
                             a11, a12, a13, a14, a15,
                             a22, a23, a24, a25,
                             a33, 0.f, a35, a44, a45, a55,
                             b0, b1, b2, b3, b4, b5, x6)) continue;
        float w0 = x6[0], w1 = x6[1], w2 = x6[2];
        float th2 = w0 * w0 + w1 * w1 + w2 * w2;
        if (th2 > 0.40f) continue;
        /* Exact 3-term Rodrigues polynomial for th2 <= 0.40 */
        float sc_r = 1.0f - th2 * (0.16666667f - th2 * (0.008333333f - th2 * 0.0001984127f));
        float cc_r = 0.5f - th2 * (0.041666668f - th2 * (0.001388889f - th2 * 0.00002480159f));
        float x00 = w0 * w0, x11 = w1 * w1, x22 = w2 * w2;
        float c01 = cc_r * w0 * w1, c02 = cc_r * w0 * w2, c12 = cc_r * w1 * w2;
        float s0 = sc_r * w0, s1 = sc_r * w1, s2 = sc_r * w2;
        float r0 = 1.0f - cc_r * (x11 + x22), r1 = c01 - s2, r2 = c02 + s1;
        float r3 = c01 + s2, r4 = 1.0f - cc_r * (x00 + x22), r5 = c12 - s0;
        float r6 = c02 - s1, r7 = c12 + s0, r8 = 1.0f - cc_r * (x00 + x11);
        float tx = x6[3], ty = x6[4], tz = x6[5];
        float sc = 0.0f;
        const float *sb = sc_buf;
        for (int k = 0; k < n_sc; ++k, sb += 6) {
            float rx = sb[0], ry = sb[1], rho = sb[4];
            float P2 = r6 * rx + r7 * ry + r8 + rho * tz;
            if (!(P2 > 1e-3f)) { sc += 1.0f; continue; }
            float invz = 1.0f / P2;
            float du = sb[2] - ((r0 * rx + r1 * ry + r2 + rho * tx) * invz - rx) * sxf;
            float dv = sb[3] + ((r3 * rx + r4 * ry + r5 + rho * ty) * invz - ry) * syf;
            float q = (du * du + dv * dv) * sb[5];
            sc += (q < 1.0f) ? q : 1.0f;
        }
        sc *= inv_nsc;
        if (sc < best6_dlt_sc) {
            best6_dlt_sc = sc;
            for (int c = 0; c < 6; ++c) best6_x[c] = x6[c];
            have_best6 = 1;
        }
    }
    if (have_best6) {
        double wd6[3] = { (double)best6_x[0], (double)best6_x[1], (double)best6_x[2] };
        ego_rodrigues(wd6, best6_R);
        best6_t[0] = (double)best6_x[3]; best6_t[1] = (double)best6_x[4]; best6_t[2] = (double)best6_x[5];
    }

    /* Refine in 6-DoF: seed from DLT6 directly when it beats R3 (< 0.96x), else seed from R3 and only try DLT6 if R6 didn't converge cleanly */
    double R6[9], t6[3] = {0}, inl6 = 0.0, min_pz = 1.0, sc6 = 1e9;
    int dlt_first = (have_best6 && best6_dlt_sc < sc3_ransac * 0.96f && best6_dlt_sc < 0.99f);
    if (dlt_first) {
        for (int c = 0; c < 9; ++c) R6[c] = best6_R[c];
        t6[0] = best6_t[0]; t6[1] = best6_t[1]; t6[2] = best6_t[2];
        sc6 = ego_irls_refine_R(pts, n, scratch_f, R6, t6, 6, (double)fx, (double)fy, rho_p90, 3, &inl6, &min_pz, rho_p80);
        if (!(sc6 < sc3 - 0.002 && min_pz > 0.1 && (R6[0] + R6[4] + R6[8]) > 2.30) && sc3 < 1e8) {
            double R6a[9], t6a[3] = {0}, inl6a = 0.0, mpza = 1.0;
            for (int c = 0; c < 9; ++c) R6a[c] = R3[c];
            double sc6a = ego_irls_refine_R(pts, n, scratch_f, R6a, t6a, 6, (double)fx, (double)fy, rho_p90, 2, &inl6a, &mpza, rho_p80);
            if (sc6a < sc6 && mpza > 0.1 && (R6a[0] + R6a[4] + R6a[8]) > 2.30) {
                for (int c = 0; c < 9; ++c) R6[c] = R6a[c];
                t6[0] = t6a[0]; t6[1] = t6a[1]; t6[2] = t6a[2];
                sc6 = sc6a; inl6 = inl6a; min_pz = mpza;
            }
        }
    } else {
        for (int c = 0; c < 9; ++c) R6[c] = R3[c];
        if (sc3 < 1e8)
            sc6 = ego_irls_refine_R(pts, n, scratch_f, R6, t6, 6, (double)fx, (double)fy, rho_p90, 3, &inl6, &min_pz, rho_p80);
        if (have_best6 && best6_dlt_sc < sc3_ransac * 1.15f && best6_dlt_sc < 0.99f && !(sc6 < 0.025 && sc6 < sc3 - 0.01)) {
            double R6b[9], t6b[3] = { best6_t[0], best6_t[1], best6_t[2] }, inl6b = 0.0, mpzb = 1.0;
            for (int c = 0; c < 9; ++c) R6b[c] = best6_R[c];
            double sc6b = ego_irls_refine_R(pts, n, scratch_f, R6b, t6b, 6, (double)fx, (double)fy, rho_p90, 3, &inl6b, &mpzb, rho_p80);
            if (sc6b < sc6 && mpzb > 0.1 && (R6b[0] + R6b[4] + R6b[8]) > 2.30) {
                for (int c = 0; c < 9; ++c) R6[c] = R6b[c];
                t6[0] = t6b[0]; t6[1] = t6b[1]; t6[2] = t6b[2];
                sc6 = sc6b; inl6 = inl6b; min_pz = mpzb;
            }
        }
    }

    double tr6 = R6[0] + R6[4] + R6[8];
    int use6 = (sc6 < sc3 - 0.002) && (min_pz > 0.1) && (tr6 > 2.30);

    const double *Rf = use6 ? R6 : R3;
    for (int i = 0; i < 9; ++i) out->R[i] = (float)Rf[i];
    if (use6) {
        out->t[0] = (float)(t6[0] * (double)inv_rs);
        out->t[1] = (float)(t6[1] * (double)inv_rs);
        out->t[2] = (float)(t6[2] * (double)inv_rs);
    }
    out->inl = (float)(use6 ? inl6 : inl3);
    out->ok = (out->inl >= 0.14f) ? 1u : 0u;
    if (score_out) *score_out = use6 ? sc6 : sc3;
    return (int)out->ok;
}
