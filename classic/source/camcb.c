// Camera constant-buffer (CB / SRT) observation, ViewProj detection, double-precision homography reprojection,
// sparse-grid photometric trust evaluation, and gvcache 'cam' entry formatting/parsing.
// Pure C (7-bit ASCII, no libm / stdlib / Orbis SDK dependencies; plugin builds without -O, see gvfit.c).
// License: MIT / project own code.
#include "camcb.h"
#include <stdio.h>
#include <string.h>

#define CAM_PI 3.14159265358979323846
#define CAM_RAD2DEG (180.0 / CAM_PI)

static inline float cam_fabsf(float x) { return x < 0.0f ? -x : x; }
static inline double cam_fabs(double x) { return x < 0.0 ? -x : x; }
static inline int cam_iabs(int x) { return x < 0 ? -x : x; }

static inline int cam_isfinite_f(float x)
{
    uint32_t u;
    memcpy(&u, &x, sizeof(u));
    return (u & 0x7F800000u) != 0x7F800000u;
}

static inline int cam_isfinite_d(double x)
{
    uint64_t u;
    memcpy(&u, &x, sizeof(u));
    return (u & 0x7FF0000000000000ull) != 0x7FF0000000000000ull;
}

static float cam_sqrtf(float x)
{
    if (!(x > 0.0f)) return 0.0f;
    uint32_t u;
    float y;
    memcpy(&u, &x, sizeof(u));
    u = 0x1FBD1DF5u + (u >> 1);
    memcpy(&y, &u, sizeof(y));
    for (int i = 0; i < 4; i++) y = 0.5f * (y + x / y);
    return y;
}

static double cam_sqrt(double x)
{
    if (!(x > 0.0)) return 0.0;
    uint64_t u;
    double y;
    memcpy(&u, &x, sizeof(u));
    u = 0x1FF7A3BEA91D9B1Bull + (u >> 1);
    memcpy(&y, &u, sizeof(y));
    for (int i = 0; i < 6; i++) y = 0.5 * (y + x / y);
    return y;
}

static double cam_atan_pos(double t)
{
    int inv = 0, oct = 0;
    if (t > 1.0) { t = 1.0 / t; inv = 1; }
    if (t > 0.41421356237309505) {
        t = (t - 1.0) / (t + 1.0);
        oct = 1;
    }
    double t2 = t * t;
    double r = t * (1.0 - t2 * ((1.0 / 3.0) - t2 * ((1.0 / 5.0) - t2 * ((1.0 / 7.0) -
               t2 * ((1.0 / 9.0) - t2 * ((1.0 / 11.0) - t2 * (1.0 / 13.0)))))));
    if (oct) r += 0.25 * CAM_PI;
    if (inv) r = 0.5 * CAM_PI - r;
    return r;
}

static double cam_atan2(double y, double x)
{
    if (x == 0.0 && y == 0.0) return 0.0;
    double ay = cam_fabs(y), ax = cam_fabs(x);
    double a = (ax > 0.0) ? cam_atan_pos(ay / ax) : (0.5 * CAM_PI);
    if (x < 0.0) a = CAM_PI - a;
    return y < 0.0 ? -a : a;
}

static double cam_asin(double x)
{
    if (x >= 1.0) return 0.5 * CAM_PI;
    if (x <= -1.0) return -0.5 * CAM_PI;
    return cam_atan2(x, cam_sqrt(1.0 - x * x));
}

static double cam_acos(double x)
{
    if (x >= 1.0) return 0.0;
    if (x <= -1.0) return CAM_PI;
    return cam_atan2(cam_sqrt(1.0 - x * x), x);
}

static inline int cam_round_i(float x)
{
    return x >= 0.0f ? (int)(x + 0.5f) : -(int)(-x + 0.5f);
}

static int cam_is_sep(char c)
{
    return c == ' ' || c == ',' || c == '\t' || c == '\r' || c == '\n' || c == ';';
}

static char cam_tolower(char c)
{
    return (c >= 'A' && c <= 'Z') ? (char)(c - 'A' + 'a') : c;
}

static int cam_tok_eq(const char *s, uint32_t n, const char *lit)
{
    uint32_t k = 0;
    while (lit[k]) {
        if (k >= n || cam_tolower(s[k]) != lit[k]) return 0;
        k++;
    }
    return k == n;
}

int cam_flag_decide(const char *text, const char *title, cam_same_title_fn same_fn)
{
    if (!text) return CAM_MODE_OFF;
    int wild = 0, matched = 0, saw_cusa = 0, saw_shadow = 0;
    for (const char *p = text; *p;) {
        while (*p && cam_is_sep(*p)) p++;
        if (*p == '#') {
            while (*p && *p != '\n') p++;
            continue;
        }
        if (!*p) break;
        const char *s = p;
        while (*p && !cam_is_sep(*p) && *p != '#') p++;
        uint32_t n = (uint32_t)(p - s);
        if (cam_tok_eq(s, n, "0") || cam_tok_eq(s, n, "off"))
            return CAM_MODE_OFF;
        if (cam_tok_eq(s, n, "*") || cam_tok_eq(s, n, "1") || cam_tok_eq(s, n, "all")) {
            wild = 1;
            continue;
        }
        if (cam_tok_eq(s, n, "shadow") || cam_tok_eq(s, n, "active")) {
            saw_shadow = 1;
            continue;
        }
        if (n == 9u && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A')
            saw_cusa = 1;
        if (title && title[0]) {
            if (same_fn) {
                if (same_fn(s, n, title)) matched = 1;
            } else {
                uint32_t i = 0;
                while (i < n && title[i] == s[i]) i++;
                if (i == n && title[i] == 0) matched = 1;
            }
        }
    }
    if (wild || matched) return CAM_MODE_SHADOW;
    if (!saw_cusa && saw_shadow) return CAM_MODE_SHADOW;
    return CAM_MODE_OFF;
}

int cam_vsharp_cb(const uint32_t w[4], uint64_t *base_out, uint32_t *bytes_out, uint32_t *copy_out)
{
    if (!w) return 0;
    if ((w[3] >> 30) != 0u) return 0;              // SQ_IMG_RSRC_WORD3 type == 0 (buffer V#, not T#)
    uint32_t dfmt = (w[3] >> 15) & 0xFu;
    if (dfmt == 0u || dfmt == 15u) return 0;       // valid buffer data format 1..14
    if ((w[3] >> 23) & 1u) return 0;               // reject ADD_TID_ENABLE (scratch); keep bit 29 MTYPE (e.g. 0x20077fac)
    if ((w[1] >> 30) != 0u) return 0;              // SWIZZLE_ENABLE == 0
    for (int c = 0; c < 4; c++) {
        uint32_t sel = (w[3] >> (3 * c)) & 7u;
        if (sel == 2u || sel == 3u) return 0;
    }
    uint64_t base = ((uint64_t)(w[1] & 0xFFFu) << 32) | (uint64_t)(w[0] & ~3u);   // CAMLIVE: 44-bit GNM buffer VA (w1[15:12] MTYPE)
    uint32_t stride = (w[1] >> 16) & 0x3FFFu;
    uint64_t bytes = (uint64_t)w[2] * (stride ? (uint64_t)stride : 1ull);
    if (bytes < 64ull || bytes > 4096ull || base < 0x100000ull || base >= (1ull << 47)) return 0;
    uint32_t cb = (uint32_t)((bytes + 3ull) & ~3ull);
    if (cb > 4096u) cb = 4096u;
    if (base_out) *base_out = base;
    if (bytes_out) *bytes_out = (uint32_t)bytes;
    if (copy_out) *copy_out = cb;
    return 1;
}

static inline float cam_u2f(uint32_t u)
{
    float v;
    memcpy(&v, &u, sizeof(v));
    return v;
}

static int cam_aspect_ok(double r)
{
    static const double aspects[4] = { 16.0 / 9.0, 16.0 / 10.0, 4.0 / 3.0, 21.0 / 9.0 };
    for (int k = 0; k < 4; k++) {
        if (cam_fabs(r - aspects[k]) <= 0.02 * aspects[k]) return 1;
    }
    return 0;
}

static int cam_check_matrix(const double m[16], uint32_t off_dw, uint8_t layout, cam_vp_t *out)
{
    for (int i = 0; i < 16; i++) {
        if (!cam_isfinite_d(m[i])) return 0;
    }
    double f0 = m[12], f1 = m[13], f2 = m[14];
    double nf2 = f0 * f0 + f1 * f1 + f2 * f2;
    if (!(nf2 >= 0.970225 && nf2 <= 1.030225)) return 0;   // ||f|| in [0.985, 1.015]
    double nf = cam_sqrt(nf2);
    double inv_nf = 1.0 / nf, inv_nf2 = 1.0 / nf2;
    double fh0 = f0 * inv_nf, fh1 = f1 * inv_nf, fh2 = f2 * inv_nf;

    // Subpixel TAA jitter: c_x' = c_x + jx_s * c_w, c_y' = c_y + jy_s * c_w.
    // Subtract jx_s * M[3,:] and jy_s * M[3,:] across ALL 4 columns (including M[0,3], M[1,3]).
    double jx_s = (m[0] * f0 + m[1] * f1 + m[2] * f2) * inv_nf2;
    double jy_s = (m[4] * f0 + m[5] * f1 + m[6] * f2) * inv_nf2;
    double jx = jx_s * nf, jy = jy_s * nf;

    double mu[16];
    for (int c = 0; c < 4; c++) {
        mu[0 + c]  = m[0 + c] - jx_s * m[12 + c];
        mu[4 + c]  = m[4 + c] - jy_s * m[12 + c];
        mu[8 + c]  = m[8 + c];
        mu[12 + c] = m[12 + c];
    }

    double xp0 = mu[0], xp1 = mu[1], xp2 = mu[2];
    double yp0 = mu[4], yp1 = mu[5], yp2 = mu[6];
    double fx = cam_sqrt(xp0 * xp0 + xp1 * xp1 + xp2 * xp2);
    double fy = cam_sqrt(yp0 * yp0 + yp1 * yp1 + yp2 * yp2);
    if (!(fx >= 0.3 && fx <= 6.0 && fy >= 0.3 && fy <= 10.0)) return 0;
    if (cam_fabs(jx) > 0.05 * fx || cam_fabs(jy) > 0.05 * fy) return 0;

    double cos_xy = cam_fabs(xp0 * yp0 + xp1 * yp1 + xp2 * yp2) / (fx * fy);
    if (cos_xy > 0.015) return 0;

    double aspect = fy / fx;
    if (!cam_aspect_ok(aspect)) return 0;

    double z0 = m[8], z1 = m[9], z2 = m[10];
    double nz = cam_sqrt(z0 * z0 + z1 * z1 + z2 * z2);
    double za = 0.0, zb = 0.0;
    uint8_t zmode = CAM_Z_STD;
    if (nz > 1e-4) {
        double zn0 = z0 / nz, zn1 = z1 / nz, zn2 = z2 / nz;
        double cx = zn1 * fh2 - zn2 * fh1;
        double cy = zn2 * fh0 - zn0 * fh2;
        double cz = zn0 * fh1 - zn1 * fh0;
        if (cam_sqrt(cx * cx + cy * cy + cz * cz) > 0.01) return 0;
        za = (z0 * f0 + z1 * f1 + z2 * f2) * inv_nf2;
        zb = m[11] - za * m[15];
        if (cam_fabs(zb) < 1e-5) return 0;
        if (za > 0.85 && zb < -1e-5) {
            zmode = CAM_Z_STD;
        } else if (za < 0.05 && za > -0.25 && zb > 1e-5) {
            zmode = CAM_Z_REV;
        } else {
            return 0;
        }
    } else {
        za = 0.0;
        zb = m[11];
        if (!(zb > 1e-4)) return 0;
        zmode = CAM_Z_INF_REV;
    }

    if (out) {
        memset(out, 0, sizeof(*out));
        out->off_dw = off_dw;
        out->prev_dw = -1;
        out->layout = layout;
        out->zmode = zmode;
        out->cam_rel = (cam_fabs(mu[3]) < 1e-3 && cam_fabs(mu[7]) < 1e-3 && cam_fabs(mu[15]) < 1e-3) ? 1u : 0u;
        memcpy(out->m_raw, m, sizeof(out->m_raw));
        memcpy(out->m_unjit, mu, sizeof(out->m_unjit));
        out->fx = fx;
        out->fy = fy;
        out->aspect = aspect;
        out->jx = jx;
        out->jy = jy;
        out->za = za;
        out->zb = zb;
        out->fwd[0] = fh0;
        out->fwd[1] = fh1;
        out->fwd[2] = fh2;
        double cl_y = fh1 < -1.0 ? -1.0 : (fh1 > 1.0 ? 1.0 : fh1);
        out->yaw_deg = cam_atan2(fh0, fh2) * CAM_RAD2DEG;
        out->pitch_deg = cam_asin(cl_y) * CAM_RAD2DEG;
    }
    return 1;
}

static int cam_split_vp(const uint32_t *words, uint32_t ndw, uint32_t off_dw, uint8_t layout, double vp[16]);
int cam_extract_vp_at(const uint32_t *words, uint32_t ndw, uint32_t off_dw, uint8_t layout, cam_vp_t *out)
{
    if (words && (layout & CAM_LAYOUT_SPLIT)) {   // camsplit: WorldViewProj * World^-1
        double vp[16];
        if (!cam_split_vp(words, ndw, off_dw, layout, vp)) return 0;
        return cam_check_matrix(vp, off_dw, layout, out);
    }
    if (!words || off_dw + 16u > ndw || layout > CAM_LAYOUT_COL) return 0;
    double m[16];
    if (layout == CAM_LAYOUT_ROW) {
        for (int i = 0; i < 16; i++) m[i] = (double)cam_u2f(words[off_dw + (uint32_t)i]);
    } else {
        for (int r = 0; r < 4; r++)
            for (int c = 0; c < 4; c++)
                m[r * 4 + c] = (double)cam_u2f(words[off_dw + (uint32_t)(c * 4 + r)]);
    }
    return cam_check_matrix(m, off_dw, layout, out);
}

static int cam_compatible_pair(const cam_vp_t *a, const cam_vp_t *b)
{
    if (a->layout != b->layout || a->zmode != b->zmode) return 0;
    if (cam_fabs(a->fx - b->fx) > 0.02 * a->fx || cam_fabs(a->fy - b->fy) > 0.02 * a->fy) return 0;
    if (cam_fabs(a->zb - b->zb) > 0.05 * cam_fabs(a->zb)) return 0;
    double dotf = a->fwd[0] * b->fwd[0] + a->fwd[1] * b->fwd[1] + a->fwd[2] * b->fwd[2];
    return dotf >= 0.8191520442889918;   // cos(35 deg)
}

int cam_detect_vp(const uint32_t *words, uint32_t ndw, cam_vp_t *out, int max_out)
{
    if (!words || ndw < 16u || !out || max_out <= 0) return 0;
    int n = 0;
    uint32_t lim = ndw - 16u;
    for (uint8_t layout = 0; layout <= 1u; layout++) {
        for (uint32_t i = 0; i <= lim; i++) {
            double f0, f1, f2;
            if (layout == CAM_LAYOUT_ROW) {
                f0 = (double)cam_u2f(words[i + 12u]);
                f1 = (double)cam_u2f(words[i + 13u]);
                f2 = (double)cam_u2f(words[i + 14u]);
            } else {
                f0 = (double)cam_u2f(words[i + 3u]);
                f1 = (double)cam_u2f(words[i + 7u]);
                f2 = (double)cam_u2f(words[i + 11u]);
            }
            double nf2 = f0 * f0 + f1 * f1 + f2 * f2;
            if (!(nf2 >= 0.970225 && nf2 <= 1.030225)) continue;
            cam_vp_t vp;
            if (!cam_extract_vp_at(words, ndw, i, layout, &vp)) continue;
            if (vp.cam_rel) {
                // Check for a finite world-space camera translation vector (x, y, z) in the CB before/around the matrix
                for (uint32_t k = 0; k + 4u <= ndw; k += 4u) {
                    if (k >= i && k < i + 16u) continue;
                    double vx = (double)cam_u2f(words[k + 0u]);
                    double vy = (double)cam_u2f(words[k + 1u]);
                    double vz = (double)cam_u2f(words[k + 2u]);
                    double vw = (double)cam_u2f(words[k + 3u]);
                    if (!cam_isfinite_d(vx) || !cam_isfinite_d(vy) || !cam_isfinite_d(vz) || !cam_isfinite_d(vw)) continue;
                    double mag2 = vx * vx + vy * vy + vz * vz;
                    if (mag2 > 1.0 && mag2 < 1e12 && (cam_fabs(vw) < 1e-5 || cam_fabs(vw - 1.0) < 1e-5)) {
                        vp.has_cpos = 1u;
                        vp.cpos_dw = k;
                        break;
                    }
                }
            }
            if (n < max_out) out[n++] = vp;
        }
    }
    // Link intra-CB Curr/Prev candidates (preferring adjacent +-16 dword slots)
    for (int a = 0; a < n; a++) {
        int best = -1;
        uint32_t best_dist = 0xFFFFFFFFu;
        for (int b = 0; b < n; b++) {
            if (a == b) continue;
            uint32_t da = out[a].off_dw, db = out[b].off_dw;
            uint32_t dist = da > db ? (da - db) : (db - da);
            if (dist < 16u || dist > 64u) continue;
            if (!cam_compatible_pair(&out[a], &out[b])) continue;
            uint32_t prio = (dist == 16u) ? 0u : dist;
            if (prio < best_dist) {
                best_dist = prio;
                best = b;
            }
        }
        if (best >= 0) out[a].prev_dw = (int32_t)out[best].off_dw;
    }
    return n;
}

static double cam_mat_max_diff(const double a[16], const double b[16])
{
    double md = 0.0;
    for (int i = 0; i < 16; i++) {
        double d = cam_fabs(a[i] - b[i]);
        if (d > md) md = d;
    }
    return md;
}

int cam_resolve_pair_order(const uint32_t *words_t0, uint32_t ndw0,
                           const uint32_t *words_t1, uint32_t ndw1,
                           uint32_t hit_dw, uint8_t layout,
                           uint32_t *curr_dw_out, int32_t *prev_dw_out)
{
    if (curr_dw_out) *curr_dw_out = hit_dw;
    if (prev_dw_out) *prev_dw_out = -1;
    if (!words_t0 || !words_t1) return 0;

    cam_vp_t t0_hit, t1_hit;
    int t0_ok = cam_extract_vp_at(words_t0, ndw0, hit_dw, layout, &t0_hit);
    if (!cam_extract_vp_at(words_t1, ndw1, hit_dw, layout, &t1_hit)) return 0;

    // Check +-16 and +-32 dword neighbours in T1 for an exact match to T0[hit_dw] (or vice versa, like CUSA00207 0x180/0x1c0)
    static const int32_t offs[4] = { 16, -16, 32, -32 };
    for (int k = 0; k < 4; k++) {
        int32_t cand_i = (int32_t)hit_dw + offs[k];
        if (cand_i < 0 || (uint32_t)cand_i + 16u > ndw1) continue;
        cam_vp_t t1_nb;
        if (!cam_extract_vp_at(words_t1, ndw1, (uint32_t)cand_i, layout, &t1_nb)) continue;
        if (!cam_compatible_pair(&t1_hit, &t1_nb)) continue;
        // Case 1: hit_dw is Curr, cand_i is Prev -> T1[cand_i] == T0[hit_dw] (when camera moved between T0 and T1)
        if (t0_ok) {
            double d_curr_prev = cam_mat_max_diff(t1_nb.m_unjit, t0_hit.m_unjit);
            double d_self      = cam_mat_max_diff(t1_hit.m_unjit, t0_hit.m_unjit);
            if (d_curr_prev < 1e-3 && d_self > 2e-3) {
                if (curr_dw_out) *curr_dw_out = hit_dw;
                if (prev_dw_out) *prev_dw_out = cand_i;
                return 1;
            }
        }
        // Case 2: hit_dw is Prev, cand_i is Curr -> T1[hit_dw] == T0[cand_i] (e.g. Prev at 0x180, Curr at 0x1c0)
        if ((uint32_t)cand_i + 16u <= ndw0) {
            cam_vp_t t0_nb;
            if (cam_extract_vp_at(words_t0, ndw0, (uint32_t)cand_i, layout, &t0_nb)) {
                double d_prev_curr = cam_mat_max_diff(t1_hit.m_unjit, t0_nb.m_unjit);
                double d_nb_self   = cam_mat_max_diff(t1_nb.m_unjit, t0_nb.m_unjit);
                if (d_prev_curr < 1e-3 && d_nb_self > 2e-3) {
                    if (curr_dw_out) *curr_dw_out = (uint32_t)cand_i;
                    if (prev_dw_out) *prev_dw_out = (int32_t)hit_dw;
                    return 1;
                }
            }
        }
    }
    return 0;
}

static int cam_inv4x4(const double m[16], double inv[16])
{
    double a[4][8];
    for (int r = 0; r < 4; r++) {
        for (int c = 0; c < 4; c++) {
            a[r][c] = m[r * 4 + c];
            a[r][c + 4] = (r == c) ? 1.0 : 0.0;
        }
    }
    for (int col = 0; col < 4; col++) {
        int piv = col;
        double best = cam_fabs(a[col][col]);
        for (int r = col + 1; r < 4; r++) {
            double v = cam_fabs(a[r][col]);
            if (v > best) { best = v; piv = r; }
        }
        if (!(best > 1e-12)) return 0;
        if (piv != col) {
            for (int k = 0; k < 8; k++) {
                double tmp = a[col][k];
                a[col][k] = a[piv][k];
                a[piv][k] = tmp;
            }
        }
        double inv_d = 1.0 / a[col][col];
        for (int k = 0; k < 8; k++) a[col][k] *= inv_d;
        for (int r = 0; r < 4; r++) {
            if (r == col) continue;
            double f = a[r][col];
            if (f == 0.0) continue;
            for (int k = 0; k < 8; k++) a[r][k] -= f * a[col][k];
        }
    }
    for (int r = 0; r < 4; r++) {
        for (int c = 0; c < 4; c++) {
            double v = a[r][c + 4];
            if (!cam_isfinite_d(v)) return 0;
            inv[r * 4 + c] = v;
        }
    }
    return 1;
}

static void cam_camera_center(const cam_vp_t *vp, double c_out[3], int *valid)
{
    if (vp->cam_rel) {
        c_out[0] = c_out[1] = c_out[2] = 0.0;
        *valid = 0;
        return;
    }
    // Rows 0, 1, 3 of m_unjit satisfy R_k . C_world + m_unjit[k, 3] = 0 -> solve 3x3 orthogonal system:
    // u0 = mu[0,:3]/fx, u1 = mu[1,:3]/fy, u2 = mu[3,:3]/nf form an orthonormal triad!
    double nf = cam_sqrt(vp->m_unjit[12] * vp->m_unjit[12] +
                         vp->m_unjit[13] * vp->m_unjit[13] +
                         vp->m_unjit[14] * vp->m_unjit[14]);
    double u0[3] = { vp->m_unjit[0] / vp->fx, vp->m_unjit[1] / vp->fx, vp->m_unjit[2] / vp->fx };
    double u1[3] = { vp->m_unjit[4] / vp->fy, vp->m_unjit[5] / vp->fy, vp->m_unjit[6] / vp->fy };
    double u2[3] = { vp->m_unjit[12] / nf,    vp->m_unjit[13] / nf,    vp->m_unjit[14] / nf };
    double d0 = -vp->m_unjit[3] / vp->fx;
    double d1 = -vp->m_unjit[7] / vp->fy;
    double d2 = -vp->m_unjit[15] / nf;
    for (int i = 0; i < 3; i++)
        c_out[i] = u0[i] * d0 + u1[i] * d1 + u2[i] * d2;
    *valid = 1;
}

int cam_homography(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, cam_hom_t *out)
{
    if (!out) return CAM_HOM_BAD;
    memset(out, 0, sizeof(*out));
    if (!prev_vp || !curr_vp) { out->status = CAM_HOM_BAD; return CAM_HOM_BAD; }
    if (prev_vp->layout != curr_vp->layout || prev_vp->zmode != curr_vp->zmode) {
        out->status = CAM_HOM_CUT;
        return CAM_HOM_CUT;
    }
    if (cam_fabs(prev_vp->fx - curr_vp->fx) > 0.05 * curr_vp->fx ||
        cam_fabs(prev_vp->fy - curr_vp->fy) > 0.05 * curr_vp->fy) {
        out->status = CAM_HOM_CUT;
        return CAM_HOM_CUT;
    }

    double dotf = prev_vp->fwd[0] * curr_vp->fwd[0] +
                  prev_vp->fwd[1] * curr_vp->fwd[1] +
                  prev_vp->fwd[2] * curr_vp->fwd[2];
    if (dotf > 1.0) dotf = 1.0;
    if (dotf < -1.0) dotf = -1.0;
    double ang_fwd = cam_acos(dotf) * CAM_RAD2DEG;

    // Check camera roll jump around the forward axis too
    double up_p[3] = { prev_vp->m_unjit[4] / prev_vp->fy, prev_vp->m_unjit[5] / prev_vp->fy, prev_vp->m_unjit[6] / prev_vp->fy };
    double up_c[3] = { curr_vp->m_unjit[4] / curr_vp->fy, curr_vp->m_unjit[5] / curr_vp->fy, curr_vp->m_unjit[6] / curr_vp->fy };
    double dotu = up_p[0] * up_c[0] + up_p[1] * up_c[1] + up_p[2] * up_c[2];
    if (dotu > 1.0) dotu = 1.0;
    if (dotu < -1.0) dotu = -1.0;
    double ang_up = cam_acos(dotu) * CAM_RAD2DEG;
    out->ang_deg = ang_fwd > ang_up ? ang_fwd : ang_up;
    if (out->ang_deg > 35.0) {
        out->status = CAM_HOM_CUT;
        return CAM_HOM_CUT;
    }

    int cp_ok = 0, cc_ok = 0;
    double cp[3], cc[3];
    cam_camera_center(prev_vp, cp, &cp_ok);
    cam_camera_center(curr_vp, cc, &cc_ok);
    if (cp_ok && cc_ok) {
        double dx = cc[0] - cp[0], dy = cc[1] - cp[1], dz = cc[2] - cp[2];
        out->trans_norm = cam_sqrt(dx * dx + dy * dy + dz * dz);
        double near_est = cam_fabs(curr_vp->zb) / (cam_fabs(curr_vp->za) > 0.5 ? cam_fabs(curr_vp->za) : 1.0);
        if (near_est < 0.01) near_est = 0.01;
        // Teleport / camera cut if translation in a single 33 ms frame exceeds 500x near plane (e.g. > 50 m for near=0.1 m)
        if (out->trans_norm > 500.0 * near_est && out->trans_norm > 50.0) {
            out->status = CAM_HOM_CUT;
            return CAM_HOM_CUT;
        }
    }

    double inv_curr[16];
    if (!cam_inv4x4(curr_vp->m_unjit, inv_curr)) {
        out->status = CAM_HOM_BAD;
        return CAM_HOM_BAD;
    }
    for (int r = 0; r < 4; r++) {
        for (int c = 0; c < 4; c++) {
            double s = 0.0;
            for (int k = 0; k < 4; k++) s += prev_vp->m_unjit[r * 4 + k] * inv_curr[k * 4 + c];
            out->h[r * 4 + c] = s;
        }
    }
    out->status = CAM_HOM_OK;
    return CAM_HOM_OK;
}

int cam_reproj_px(const cam_hom_t *hom, double px, double py, double z_hw,
                  uint32_t disp_w, uint32_t disp_h, float *vx_out, float *vy_out)
{
    if (!hom || hom->status != CAM_HOM_OK || !disp_w || !disp_h) return 0;
    double dw = (double)disp_w, dh = (double)disp_h;
    double x_ndc = (2.0 * px) / dw - 1.0;
    double y_ndc = 1.0 - (2.0 * py) / dh;
    const double *h = hom->h;
    double qx = h[0]  * x_ndc + h[1]  * y_ndc + h[2]  * z_hw + h[3];
    double qy = h[4]  * x_ndc + h[5]  * y_ndc + h[6]  * z_hw + h[7];
    double qw = h[12] * x_ndc + h[13] * y_ndc + h[14] * z_hw + h[15];
    if (!(qw > 1e-6) || !cam_isfinite_d(qx) || !cam_isfinite_d(qy) || !cam_isfinite_d(qw)) return 0;
    double inv_w = 1.0 / qw;
    double px_prev = (qx * inv_w + 1.0) * (0.5 * dw);
    double py_prev = (1.0 - qy * inv_w) * (0.5 * dh);
    double vx = px_prev - px;
    double vy = py_prev - py;
    if (!cam_isfinite_d(vx) || !cam_isfinite_d(vy) || cam_fabs(vx) > 1024.0 || cam_fabs(vy) > 1024.0) return 0;
    if (vx_out) *vx_out = (float)vx;
    if (vy_out) *vy_out = (float)vy;
    return 1;
}

static float cam_bilerp(const float *img, uint32_t w, uint32_t h, float x, float y)
{
    if (x < 0.0f) x = 0.0f;
    if (y < 0.0f) y = 0.0f;
    float xm = (float)(w - 1u), ym = (float)(h - 1u);
    if (x > xm) x = xm;
    if (y > ym) y = ym;
    uint32_t x0 = (uint32_t)x, y0 = (uint32_t)y;
    uint32_t x1 = x0 + 1u < w ? x0 + 1u : x0;
    uint32_t y1 = y0 + 1u < h ? y0 + 1u : y0;
    float fx = x - (float)x0, fy = y - (float)y0;
    float v00 = img[y0 * w + x0], v10 = img[y0 * w + x1];
    float v01 = img[y1 * w + x0], v11 = img[y1 * w + x1];
    return (v00 * (1.0f - fx) + v10 * fx) * (1.0f - fy) +
           (v01 * (1.0f - fx) + v11 * fx) * fy;
}

static float cam_patch_sad_int3(const float *y0, const float *y1, uint32_t w,
                                int cx, int cy, int ix, int iy)
{
    const float *r1 = y1 + (uint32_t)(cy - 1) * w + (uint32_t)(cx - 1);
    const float *r0 = y0 + (uint32_t)(cy + iy - 1) * w + (uint32_t)(cx + ix - 1);
    float s = 0.0f;
    for (int oy = 0; oy < 3; oy++, r1 += w, r0 += w) {
        s += __builtin_fabsf(r1[0] - r0[0]) + __builtin_fabsf(r1[1] - r0[1]) +
             __builtin_fabsf(r1[2] - r0[2]);
    }
    return s * (1.0f / 9.0f);
}

static float cam_patch_sad_int(const float *y0, const float *y1, uint32_t w,
                               int cx, int cy, int ix, int iy)
{
    if (w <= 96u) return cam_patch_sad_int3(y0, y1, w, cx, cy, ix, iy);
    const float *r1 = y1 + (uint32_t)(cy - 2) * w + (uint32_t)(cx - 2);
    const float *r0 = y0 + (uint32_t)(cy + iy - 2) * w + (uint32_t)(cx + ix - 2);
    float s = 0.0f;
    for (int oy = 0; oy < 5; oy++, r1 += w, r0 += w) {
        s += __builtin_fabsf(r1[0] - r0[0]) + __builtin_fabsf(r1[1] - r0[1]) +
             __builtin_fabsf(r1[2] - r0[2]) + __builtin_fabsf(r1[3] - r0[3]) +
             __builtin_fabsf(r1[4] - r0[4]);
    }
    return s * (1.0f / 25.0f);
}

static float cam_patch_sad3(const float *y0, const float *y1, uint32_t w, uint32_t h,
                            int cx, int cy, float dx, float dy)
{
    float sx = (float)(cx - 1) + dx, sy = (float)(cy - 1) + dy;
    if (sx >= 0.0f && sy >= 0.0f) {
        uint32_t ix = (uint32_t)sx, iy = (uint32_t)sy;
        if (ix + 3u < w && iy + 3u < h) {
            float fx = sx - (float)ix, fy = sy - (float)iy;
            float w00 = (1.0f - fx) * (1.0f - fy), w10 = fx * (1.0f - fy);
            float w01 = (1.0f - fx) * fy,          w11 = fx * fy;
            const float *r1 = y1 + (uint32_t)(cy - 1) * w + (uint32_t)(cx - 1);
            const float *r0 = y0 + iy * w + ix;
            float s = 0.0f;
            for (int oy = 0; oy < 3; oy++, r1 += w, r0 += w) {
                const float *rn = r0 + w;
                s += __builtin_fabsf(r1[0] - (r0[0] * w00 + r0[1] * w10 + rn[0] * w01 + rn[1] * w11)) +
                     __builtin_fabsf(r1[1] - (r0[1] * w00 + r0[2] * w10 + rn[1] * w01 + rn[2] * w11)) +
                     __builtin_fabsf(r1[2] - (r0[2] * w00 + r0[3] * w10 + rn[2] * w01 + rn[3] * w11));
            }
            return s * (1.0f / 9.0f);
        }
    }
    float s = 0.0f;
    for (int oy = -1; oy <= 1; oy++) {
        for (int ox = -1; ox <= 1; ox++) {
            float a = y1[(uint32_t)(cy + oy) * w + (uint32_t)(cx + ox)];
            float b = cam_bilerp(y0, w, h, (float)(cx + ox) + dx, (float)(cy + oy) + dy);
            s += __builtin_fabsf(a - b);
        }
    }
    return s * (1.0f / 9.0f);
}

static float cam_patch_sad(const float *y0, const float *y1, uint32_t w, uint32_t h,
                           int cx, int cy, float dx, float dy)
{
    if (w <= 96u) return cam_patch_sad3(y0, y1, w, h, cx, cy, dx, dy);
    // Precompute bilinear weights once per 5x5 patch and unroll X taps so -O0 PS4 builds emit 0 inner calls
    float sx = (float)(cx - 2) + dx, sy = (float)(cy - 2) + dy;
    if (sx >= 0.0f && sy >= 0.0f) {
        uint32_t ix = (uint32_t)sx, iy = (uint32_t)sy;
        if (ix + 5u < w && iy + 5u < h) {
            float fx = sx - (float)ix, fy = sy - (float)iy;
            float w00 = (1.0f - fx) * (1.0f - fy), w10 = fx * (1.0f - fy);
            float w01 = (1.0f - fx) * fy,          w11 = fx * fy;
            const float *r1 = y1 + (uint32_t)(cy - 2) * w + (uint32_t)(cx - 2);
            const float *r0 = y0 + iy * w + ix;
            float s = 0.0f;
            for (int oy = 0; oy < 5; oy++, r1 += w, r0 += w) {
                const float *rn = r0 + w;
                s += __builtin_fabsf(r1[0] - (r0[0] * w00 + r0[1] * w10 + rn[0] * w01 + rn[1] * w11)) +
                     __builtin_fabsf(r1[1] - (r0[1] * w00 + r0[2] * w10 + rn[1] * w01 + rn[2] * w11)) +
                     __builtin_fabsf(r1[2] - (r0[2] * w00 + r0[3] * w10 + rn[2] * w01 + rn[3] * w11)) +
                     __builtin_fabsf(r1[3] - (r0[3] * w00 + r0[4] * w10 + rn[3] * w01 + rn[4] * w11)) +
                     __builtin_fabsf(r1[4] - (r0[4] * w00 + r0[5] * w10 + rn[4] * w01 + rn[5] * w11));
            }
            return s * (1.0f / 25.0f);
        }
    }
    float s = 0.0f;
    for (int oy = -2; oy <= 2; oy++) {
        for (int ox = -2; ox <= 2; ox++) {
            float a = y1[(uint32_t)(cy + oy) * w + (uint32_t)(cx + ox)];
            float b = cam_bilerp(y0, w, h, (float)(cx + ox) + dx, (float)(cy + oy) + dy);
            s += __builtin_fabsf(a - b);
        }
    }
    return s * (1.0f / 25.0f);
}

// Fast coarse-to-fine integer + sub-cell 5x5 block match on the sparse grid (io_thread only, < 0.4 ms at -O0)
static void cam_local_flow(const float *y0, const float *y1, uint32_t w, uint32_t h,
                           int cx, int cy, float seed_dx, float seed_dy,
                           float *best_dx, float *best_dy, float *best_err)
{
    int best_ix = 0, best_iy = 0;
    float bcost = cam_patch_sad_int(y0, y1, w, cx, cy, 0, 0);
    // Coarse 2-step 3x3 integer search over [-4..4]^2
    for (int iy = -4; iy <= 4; iy += 2) {
        for (int ix = -4; ix <= 4; ix += 2) {
            if (ix == 0 && iy == 0) continue;
            if (cx + ix < 2 || cx + ix >= (int)w - 2 || cy + iy < 2 || cy + iy >= (int)h - 2) continue;
            float c = cam_patch_sad_int(y0, y1, w, cx, cy, ix, iy);
            if (c < bcost) { bcost = c; best_ix = ix; best_iy = iy; }
        }
    }
    // Fine 1-step 3x3 integer search around coarse winner
    int cix = best_ix, ciy = best_iy;
    for (int oy = -1; oy <= 1; oy++) {
        for (int ox = -1; ox <= 1; ox++) {
            if (ox == 0 && oy == 0) continue;
            int tx = cix + ox, ty = ciy + oy;
            if (cx + tx < 2 || cx + tx >= (int)w - 2 || cy + ty < 2 || cy + ty >= (int)h - 2) continue;
            float c = cam_patch_sad_int(y0, y1, w, cx, cy, tx, ty);
            if (c < bcost) { bcost = c; best_ix = tx; best_iy = ty; }
        }
    }
    // Also check 3x3 integer neighbourhood around seed_dx/seed_dy when large rotation shifts > 4 grid cells
    int sx0 = cam_round_i(seed_dx), sy0 = cam_round_i(seed_dy);
    if (cam_iabs(sx0 - best_ix) > 1 || cam_iabs(sy0 - best_iy) > 1) {
        for (int oy = -1; oy <= 1; oy++) {
            for (int ox = -1; ox <= 1; ox++) {
                int tx = sx0 + ox, ty = sy0 + oy;
                if (cx + tx < 2 || cx + tx >= (int)w - 2 || cy + ty < 2 || cy + ty >= (int)h - 2) continue;
                float c = cam_patch_sad_int(y0, y1, w, cx, cy, tx, ty);
                if (c < bcost) { bcost = c; best_ix = tx; best_iy = ty; }
            }
        }
    }
    float bx = (float)best_ix, by = (float)best_iy;
    // Half-cell diamond refinement
    static const float hx[4] = { -0.5f, 0.5f, 0.0f, 0.0f };
    static const float hy[4] = { 0.0f, 0.0f, -0.5f, 0.5f };
    for (int it = 0; it < 2; it++) {
        float step = it == 0 ? 1.0f : 0.5f;
        for (int d = 0; d < 4; d++) {
            float tx = bx + hx[d] * step, ty = by + hy[d] * step;
            float c = cam_patch_sad(y0, y1, w, h, cx, cy, tx, ty);
            if (c + 1e-4f < bcost) { bcost = c; bx = tx; by = ty; }
        }
    }
    *best_dx = bx;
    *best_dy = by;
    *best_err = bcost;
}

void cam_eval_grid(const cam_hom_t *hom,
                   const float *y0, const float *y1,
                   const float *depth, uint32_t depth_stride, int z_rev,
                   uint32_t gw, uint32_t gh, uint32_t disp_w, uint32_t disp_h,
                   const float *ref_vx, const float *ref_vy,
                   cam_eval_t *ev)
{
    if (!ev) return;
    memset(ev, 0, sizeof(*ev));
    if (!hom || hom->status != CAM_HOM_OK || !y0 || !y1 || !depth || gw < 8u || gh < 8u || !disp_w || !disp_h)
        return;

    double step_x = (double)disp_w / (double)gw;
    double step_y = (double)disp_h / (double)gh;
    float inv_sx = (float)((double)gw / (double)disp_w);
    float inv_sy = (float)((double)gh / (double)disp_h);
    uint32_t margin_x = gw >= 32u ? (gw / 16u) : 2u;
    uint32_t margin_y = gh >= 20u ? (gh / 10u) : 2u;
    if (margin_x < 3u) margin_x = 3u;
    if (margin_y < 3u) margin_y = 3u;
    uint32_t stride_xy = (!ref_vx && gw * gh > 16000u) ? 4u : (gw * gh > 4800u ? 2u : 1u);

    double sum_s0 = 0.0, sum_sv = 0.0, sum_sref = 0.0, sum_mag = 0.0;
    uint32_t n_tex = 0, n_mov = 0, n_match = 0;

    for (uint32_t cy = margin_y; cy + margin_y < gh; cy += stride_xy) {
        for (uint32_t cx = margin_x; cx + margin_x < gw; cx += stride_xy) {
            uint32_t idx = cy * gw + cx;
            // Local gradient texture check on 3x3 neighbourhood in y1
            float gx = cam_fabsf(y1[idx + 1u] - y1[idx - 1u]);
            float gy = cam_fabsf(y1[idx + gw] - y1[idx - gw]);
            if (gx + gy < 6.0f) continue;

            const float *dp = depth + (size_t)idx * (depth_stride ? depth_stride : 1u);
            float z_hw = (depth_stride >= 2u) ? (z_rev ? dp[1] : dp[0]) : dp[0];
            if (!cam_isfinite_f(z_hw) || z_hw <= 1e-6f || z_hw >= 0.999999f) continue;   // skip sky / clear plane

            double px = ((double)cx + 0.5) * step_x;
            double py = ((double)cy + 0.5) * step_y;
            float vx = 0.0f, vy = 0.0f;
            if (!cam_reproj_px(hom, px, py, (double)z_hw, disp_w, disp_h, &vx, &vy)) continue;

            float dcx = vx * inv_sx, dcy = vy * inv_sy;
            if ((float)cx + dcx < 2.0f || (float)cx + dcx > (float)(gw - 3u) ||
                (float)cy + dcy < 2.0f || (float)cy + dcy > (float)(gh - 3u))
                continue;   // leaves frame border (disocclusion at screen edge)

            n_tex++;
            float mag = cam_sqrtf(vx * vx + vy * vy);
            float rdx = 0.0f, rdy = 0.0f, e_ref = 0.0f;
            if (ref_vx && ref_vy) {
                rdx = ref_vx[idx] * inv_sx;
                rdy = ref_vy[idx] * inv_sy;
                e_ref = cam_patch_sad(y0, y1, gw, gh, (int)cx, (int)cy, rdx, rdy);
            } else {
                cam_local_flow(y0, y1, gw, gh, (int)cx, (int)cy, dcx, dcy, &rdx, &rdy, &e_ref);
            }
            float rmag = cam_sqrtf((rdx * (float)step_x) * (rdx * (float)step_x) +
                                   (rdy * (float)step_y) * (rdy * (float)step_y));
            if (mag < 0.75f && rmag < 0.75f) continue;

            float e0 = cam_patch_sad_int(y0, y1, gw, (int)cx, (int)cy, 0, 0);
            float ev_c = cam_patch_sad(y0, y1, gw, gh, (int)cx, (int)cy, dcx, dcy);

            n_mov++;
            sum_s0 += (double)e0;
            sum_sv += (double)ev_c;
            sum_sref += (double)e_ref;
            sum_mag += (double)mag;

            // Cell matches reference flow if v_cam reduces zero-motion error AND is within photometric tolerance of ref flow
            float tol = 1.75f + 0.12f * e0;
            if (ev_c + 0.25f < e0 && ev_c <= e_ref + tol)
                n_match++;
        }
    }

    ev->n_tex = n_tex;
    ev->n_mov = n_mov;
    ev->n_match = n_match;
    if (n_mov > 0) {
        ev->s0 = (float)(sum_s0 / (double)n_mov);
        ev->sv = (float)(sum_sv / (double)n_mov);
        ev->sref = (float)(sum_sref / (double)n_mov);
        ev->sv_s0 = ev->s0 > 1e-3f ? (ev->sv / ev->s0) : 1.0f;
        ev->match_frac = (float)n_match / (float)n_mov;
        ev->mean_mag = (float)(sum_mag / (double)n_mov);
    } else {
        ev->sv_s0 = 1.0f;
    }
    float min_mag = (float)((hom->ang_deg < 0.20 ? 0.40 : 0.20) * step_x);
    if (min_mag < 1.5f) min_mag = 1.5f;
    ev->informative = (n_mov >= 20u && ev->mean_mag >= min_mag && ev->s0 >= 3.0f) ? 1 : 0;
}

int cam_trust_step(cam_trust_t *tr, const cam_eval_t *ev)
{
    if (!tr || !ev) return 0;
    tr->checks++;
    if (!ev->informative) {
        tr->neutral++;
        return 0;
    }
    if ((ev->sv_s0 <= 0.88f && ev->match_frac >= 0.55f) ||
        (ev->sv_s0 <= 0.93f && ev->match_frac >= 0.60f)) {
        tr->bad = 0;
        if (tr->good < CAM_TRUST_TARGET) tr->good++;
        if (tr->good >= CAM_TRUST_TARGET) {
            // Require cumulative bad fraction <= 20% (bad_total / (good + bad_total) <= 0.20 <=> 4 * bad_total <= good)
            if (tr->bad_total * 4u <= tr->good) {
                tr->trusted = 1u;
            } else {
                tr->good = 0;
                tr->bad_total = 0;
            }
        }
        return 1;
    }
    if ((ev->sv_s0 > 1.05f && ev->match_frac < 0.40f) ||
        (ev->sv_s0 > 1.20f && ev->match_frac < 0.45f) ||
        (ev->sv_s0 > 0.95f && ev->match_frac < 0.30f) ||
        ev->match_frac < 0.20f) {
        tr->bad++;
        tr->bad_total++;
        if (tr->bad >= CAM_BAD_RESET) {
            tr->good = 0;
            tr->bad = 0;
            tr->bad_total = 0;
            tr->neutral = 0;
            tr->checks = 0;
            tr->trusted = 0;
            return -2;
        }
        return -1;
    }
    tr->neutral++;
    return 0;
}

const char *cam_zmode_name(uint8_t zmode)
{
    switch (zmode) {
    case CAM_Z_STD:     return "std";
    case CAM_Z_REV:     return "rev";
    case CAM_Z_INF_REV: return "inf";
    default:            return "?";
    }
}

const char *cam_layout_name(uint8_t layout)
{
    if (layout & CAM_LAYOUT_SPLIT) return (layout & CAM_LAYOUT_SPLIT_COL) ? "splitc" : "splitr";
    return layout == CAM_LAYOUT_COL ? "col" : "row";
}

const char *cam_stage_name(uint8_t stage)
{
    switch (stage) {
    case CAM_STAGE_VS: return "vs";
    case CAM_STAGE_PS: return "ps";
    case CAM_STAGE_CS: return "cs";
    default:           return "vs";
    }
}

const char *cam_kind_name(uint8_t kind)
{
    return kind == CAM_KIND_SRT ? "srt" : "vsharp";
}

int cam_cache_format(const cam_cache_ent_t *e, char *buf, size_t cap)
{
    if (!e || !e->ok || !buf || cap < 96u) return 0;
    if (e->layout & CAM_LAYOUT_SPLIT) return 0;   // camsplit: a per-object buffer is found again each session
    if (e->bytes < 64u || e->bytes > 4096u || e->addr < 0x100000ull || e->addr >= (1ull << 47)) return 0;
    if (e->off_dw + 16u > e->bytes / 4u) return 0;
    int n = snprintf(buf, cap,
                     "cam %010llx sz %u bind %s:%u:%u kind %s off %u prev %d layout %s zmode %s score %d",
                     (unsigned long long)e->addr, e->bytes,
                     cam_stage_name(e->stage), (unsigned)e->ud_slot, (unsigned)e->tbl_dw,
                     cam_kind_name(e->kind), e->off_dw, (int)e->prev_dw,
                     cam_layout_name(e->layout), cam_zmode_name(e->zmode), (int)e->score);
    return (n > 0 && (size_t)n < cap) ? 1 : 0;
}

int cam_cache_parse(const char *line, cam_cache_ent_t *out)
{
    if (!line || !out) return 0;
    memset(out, 0, sizeof(*out));
    unsigned long long addr = 0;
    unsigned bytes = 0, ud = 0, tdw = 0, off_dw = 0;
    int prev_dw = -1, score = 0;
    char stg[8] = { 0 }, knd[12] = { 0 }, lay[8] = { 0 }, zm[8] = { 0 };
    if (sscanf(line, "cam %llx sz %u bind %7[^:]:%u:%u kind %11s off %u prev %d layout %7s zmode %7s score %d",
               &addr, &bytes, stg, &ud, &tdw, knd, &off_dw, &prev_dw, lay, zm, &score) != 11)
        return 0;
    if (addr < 0x100000ull || addr >= (1ull << 47) || (addr & 3ull)) return 0;
    // CAMTRUST-b T1: 0x8000 | dword = the block a pointer at that table dword points to (pm4scan PM4_CAM_NESTED, < 32)
    if (bytes < 64u || bytes > 4096u || ud > 15u ||
        (tdw > 256u && tdw != 0xFFFFu && tdw != 0xFFFEu && !((tdw & 0x8000u) && (tdw & 0x7FFFu) < 32u))) return 0;
    if (off_dw + 16u > bytes / 4u) return 0;
    if (prev_dw != -1 && (prev_dw < 0 || (uint32_t)prev_dw + 16u > bytes / 4u)) return 0;

    if (!strcmp(stg, "vs")) out->stage = CAM_STAGE_VS;
    else if (!strcmp(stg, "ps")) out->stage = CAM_STAGE_PS;
    else if (!strcmp(stg, "cs")) out->stage = CAM_STAGE_CS;
    else return 0;

    if (!strcmp(knd, "vsharp")) out->kind = CAM_KIND_VSHARP;
    else if (!strcmp(knd, "srt")) out->kind = CAM_KIND_SRT;
    else return 0;

    if (!strcmp(lay, "row")) out->layout = CAM_LAYOUT_ROW;
    else if (!strcmp(lay, "col")) out->layout = CAM_LAYOUT_COL;
    else return 0;

    if (!strcmp(zm, "std")) out->zmode = CAM_Z_STD;
    else if (!strcmp(zm, "rev")) out->zmode = CAM_Z_REV;
    else if (!strcmp(zm, "inf")) out->zmode = CAM_Z_INF_REV;
    else return 0;

    out->addr = (uint64_t)addr;
    out->bytes = bytes;
    out->ud_slot = (uint8_t)ud;
    out->tbl_dw = (uint16_t)tdw;
    out->off_dw = off_dw;
    out->prev_dw = (int32_t)prev_dw;
    out->score = (int32_t)score;
    out->ok = 1;
    return 1;
}

// ---- cam_mv (camnet) ------------------------------------------------------------------------------------------------
int cam_mv_flag_decide(const char *text, const char *title, cam_same_title_fn same_fn)
{
    if (!text) return 0;
    int wild = 0, matched = 0;
    for (const char *p = text; *p;) {
        while (*p && cam_is_sep(*p)) p++;
        if (*p == '#') {
            while (*p && *p != '\n') p++;
            continue;
        }
        if (!*p) break;
        const char *s = p;
        while (*p && !cam_is_sep(*p) && *p != '#') p++;
        uint32_t n = (uint32_t)(p - s);
        if (cam_tok_eq(s, n, "0") || cam_tok_eq(s, n, "off")) return 0;
        if (cam_tok_eq(s, n, "*") || cam_tok_eq(s, n, "1") || cam_tok_eq(s, n, "all") || cam_tok_eq(s, n, "on")) {
            wild = 1;
            continue;
        }
        if (title && title[0]) {
            if (same_fn) {
                if (same_fn(s, n, title)) matched = 1;
            } else {
                uint32_t i = 0;
                while (i < n && title[i] == s[i]) i++;
                if (i == n && title[i] == 0) matched = 1;
            }
        }
    }
    return wild || matched;
}

int cam_mv_table(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, float h[16], double *ang_deg)
{
    if (ang_deg) *ang_deg = 0.0;
    if (!prev_vp || !curr_vp || !h) return CAM_MV_BAD;
    if (prev_vp->cam_rel || curr_vp->cam_rel) return CAM_MV_CAMREL;
    cam_hom_t hom;
    int st = cam_homography(prev_vp, curr_vp, &hom);
    if (ang_deg) *ang_deg = hom.ang_deg;
    if (st == CAM_HOM_CUT) return CAM_MV_CUT;
    if (st != CAM_HOM_OK) return CAM_MV_BAD;
    double m = 0.0;
    for (int i = 0; i < 16; i++) {
        if (!cam_isfinite_d(hom.h[i])) return CAM_MV_BAD;
        if (cam_fabs(hom.h[i]) > m) m = cam_fabs(hom.h[i]);
    }
    if (!(m > 1e-30)) return CAM_MV_BAD;
    for (int i = 0; i < 16; i++) h[i] = (float)(hom.h[i] / m);
    return CAM_MV_OK;
}

// ---- camtrust ---------------------------------------------------------------------------------------------------------
uint32_t cam_bind_key(uint8_t stage, uint8_t kind, uint8_t ud_slot, uint16_t tbl_dw, uint32_t bytes)
{
    uint32_t sz = bytes / 64u;
    if (sz > 63u) sz = 63u;
    return ((uint32_t)(stage & 3u) << 30) | ((uint32_t)(kind & 1u) << 29) | ((uint32_t)(ud_slot & 15u) << 25) |
           ((uint32_t)tbl_dw << 6) | sz;
}

uint32_t cam_ban_add(cam_ban_t *b, uint32_t key, uint32_t add)
{
    if (!b) return 0;
    uint32_t i = 0;
    while (i < b->n && b->key[i] != key) i++;
    if (i == b->n) {
        if (b->n < CAM_BAN_MAX) b->n++;
        else {   // full: drop the entry with the fewest empty checks (a binding that keeps failing stays banned)
            uint32_t lo = 0;
            for (uint32_t k = 1; k < CAM_BAN_MAX; k++) if (b->empty[k] < b->empty[lo]) lo = k;
            i = lo;
        }
        b->key[i] = key;
        b->empty[i] = 0;
    }
    uint32_t t = (uint32_t)b->empty[i] + add;
    b->empty[i] = (uint8_t)(t > 255u ? 255u : t);
    b->at[i] = b->now;
    return b->empty[i];
}

uint32_t cam_ban_tick(cam_ban_t *b)
{
    if (!b) return 0;
    b->now++;
    uint32_t gone = 0;
    for (uint32_t i = 0; i < b->n;) {
        if (b->now - b->at[i] > CAM_BAN_AGE) {
            b->n--;
            b->key[i] = b->key[b->n]; b->empty[i] = b->empty[b->n]; b->at[i] = b->at[b->n];
            gone++;
        } else i++;
    }
    b->expired += gone;
    return gone;
}

int cam_ban_is(const cam_ban_t *b, uint32_t key)
{
    if (!b) return 0;
    for (uint32_t i = 0; i < b->n; i++) if (b->key[i] == key) return b->empty[i] >= CAM_BAN_EMPTY;
    return 0;
}

void cam_ban_forget(cam_ban_t *b, uint32_t key)
{
    if (!b) return;
    for (uint32_t i = 0; i < b->n; i++)
        if (b->key[i] == key) {
            b->key[i] = b->key[b->n - 1u]; b->empty[i] = b->empty[b->n - 1u]; b->at[i] = b->at[b->n - 1u]; b->n--;
            return;
        }
}

void cam_ban_clear(cam_ban_t *b)
{
    if (!b) return;
    b->n = 0;
    b->clears++;
}

int cam_pick_hit(const cam_vp_t *hits, int n, int z_rev)
{
    int best = 0, best_p = -1000000;
    for (int h = 0; h < n; h++) {
        int z_ok = z_rev ? (hits[h].zmode != CAM_Z_STD) : (hits[h].zmode == CAM_Z_STD);
        int p = (z_ok ? 100 : 0) + (hits[h].prev_dw >= 0 ? 40 : 0) - (hits[h].cam_rel ? 60 : 0) - (int)(hits[h].off_dw / 16u);
        if (p > best_p) { best_p = p; best = h; }
    }
    return best;
}

int cam_refind(const uint32_t *w0, uint32_t ndw0, const uint32_t *w1, uint32_t ndw1, double fx, double fy,
               uint8_t zmode, uint32_t *off_dw, uint8_t *layout)
{
    if (!w0 || !w1 || !off_dw || !layout || !(fx > 0.0) || !(fy > 0.0)) return 0;
    cam_vp_t hits[CAM_MAX_HITS];
    int nh = cam_detect_vp(w1, ndw1, hits, CAM_MAX_HITS);
    int best = -1, best_p = -1000000;
    for (int h = 0; h < nh; h++) {
        if (hits[h].zmode != zmode) continue;
        if (cam_fabs(hits[h].fx - fx) > 0.02 * fx || cam_fabs(hits[h].fy - fy) > 0.02 * fy) continue;
        cam_vp_t p0;
        if (!cam_extract_vp_at(w0, ndw0, hits[h].off_dw, hits[h].layout, &p0)) continue;
        if (p0.zmode != zmode || cam_fabs(p0.fx - fx) > 0.02 * fx || cam_fabs(p0.fy - fy) > 0.02 * fy) continue;
        int p = (hits[h].cam_rel ? -60 : 0) - (int)(hits[h].off_dw / 16u);
        if (p > best_p) { best_p = p; best = h; }
    }
    if (best < 0) return 0;
    *off_dw = hits[best].off_dw;
    *layout = hits[best].layout;
    return 1;
}

// ---- camsplit -------------------------------------------------------------------------------------------------------
static void cam_read16(const uint32_t *w, uint32_t off, int col, double m[16])
{
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 4; c++)
            m[r * 4 + c] = (double)cam_u2f(w[off + (uint32_t)(col ? c * 4 + r : r * 4 + c)]);
}

// affine World (last row 0 0 0 1, invertible 3x3) -> its inverse
static int cam_affine_inv(const double w[16], double o[16])
{
    for (int i = 0; i < 16; i++) if (!cam_isfinite_d(w[i])) return 0;
    if (cam_fabs(w[12]) > 1e-5 || cam_fabs(w[13]) > 1e-5 || cam_fabs(w[14]) > 1e-5 || cam_fabs(w[15] - 1.0) > 1e-5) return 0;
    double a = w[0], b = w[1], c = w[2], d = w[4], e = w[5], f = w[6], g = w[8], h = w[9], k = w[10];
    double det = a * (e * k - f * h) - b * (d * k - f * g) + c * (d * h - e * g);
    // CAMSPLIT-b: relative test (a tiny-scale World is fine): |det| against the product of the row lengths
    double n0 = cam_sqrt(a * a + b * b + c * c), n1 = cam_sqrt(d * d + e * e + f * f), n2 = cam_sqrt(g * g + h * h + k * k);
    if (!(n0 > 0.0 && n1 > 0.0 && n2 > 0.0) || !(cam_fabs(det) > 1e-6 * n0 * n1 * n2)) return 0;
    double id = 1.0 / det;
    double r[9] = { (e * k - f * h) * id, (c * h - b * k) * id, (b * f - c * e) * id,
                    (f * g - d * k) * id, (a * k - c * g) * id, (c * d - a * f) * id,
                    (d * h - e * g) * id, (b * g - a * h) * id, (a * e - b * d) * id };
    // identity World (R = I and t = 0): nothing to derive. CAMSPLIT-b S1: an unrotated object (R = I, t != 0) is fine
    if (cam_fabs(a - 1.0) < 1e-6 && cam_fabs(e - 1.0) < 1e-6 && cam_fabs(k - 1.0) < 1e-6 && cam_fabs(b) < 1e-6 &&
        cam_fabs(c) < 1e-6 && cam_fabs(d) < 1e-6 && cam_fabs(f) < 1e-6 && cam_fabs(g) < 1e-6 && cam_fabs(h) < 1e-6 &&
        cam_fabs(w[3]) < 1e-6 && cam_fabs(w[7]) < 1e-6 && cam_fabs(w[11]) < 1e-6)
        return 0;
    for (int i = 0; i < 3; i++) {
        o[i * 4 + 0] = r[i * 3 + 0]; o[i * 4 + 1] = r[i * 3 + 1]; o[i * 4 + 2] = r[i * 3 + 2];
        o[i * 4 + 3] = -(r[i * 3 + 0] * w[3] + r[i * 3 + 1] * w[7] + r[i * 3 + 2] * w[11]);
    }
    o[12] = o[13] = o[14] = 0.0; o[15] = 1.0;
    return 1;
}

static int cam_split_vp(const uint32_t *words, uint32_t ndw, uint32_t off_dw, uint8_t layout, double vp[16])
{
    int k = CAM_SPLIT_K(layout), col = (layout & CAM_LAYOUT_SPLIT_COL) ? 1 : 0;
    if (!k) return 0;
    int64_t woff = (int64_t)off_dw + 4 * (int64_t)k;
    if (off_dw + 16u > ndw || woff < 0 || (uint64_t)woff + 16u > ndw) return 0;
    double m[16], w[16], wi[16];
    cam_read16(words, off_dw, col, m);
    cam_read16(words, (uint32_t)woff, col, w);
    if (!cam_affine_inv(w, wi)) return 0;
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 4; c++) {
            double s = 0.0;
            for (int q = 0; q < 4; q++) s += m[r * 4 + q] * wi[q * 4 + c];
            vp[r * 4 + c] = s;
        }
    return 1;
}

int cam_detect_vp_split(const uint32_t *words, uint32_t ndw, cam_vp_t *out, int max_out)
{
    if (!words || ndw < 32u || !out || max_out <= 0) return 0;
    int n = 0;
    for (int col = 0; col <= 1 && n < max_out; col++) {
        for (uint32_t i = 0; i + 16u <= ndw && n < max_out; i += 4u) {
            // a projective row (w = f . x + t): row 3 of a WorldViewProj, any scale, not affine
            double m[16];
            cam_read16(words, i, col, m);
            double s2 = m[12] * m[12] + m[13] * m[13] + m[14] * m[14];
            if (!(s2 > 1e-6 && s2 < 1e6)) continue;
            for (int k = -31; k <= 31 && n < max_out; k++) {
                if (!k) continue;
                uint8_t lay = (uint8_t)(CAM_LAYOUT_SPLIT | (col ? CAM_LAYOUT_SPLIT_COL : 0u) | ((uint32_t)k & 0x3Fu));
                double vp[16];
                if (!cam_split_vp(words, ndw, i, lay, vp)) continue;
                cam_vp_t v;
                if (!cam_check_matrix(vp, i, lay, &v) || v.cam_rel) continue;
                out[n++] = v;
                break;
            }
        }
    }
    return n;
}

int cam_split_prefer(int per_draw, const cam_vp_t *plain, int np)
{
    if (per_draw) return 1;
    for (int i = 0; i < np; i++) if (!plain[i].cam_rel) return 0;
    return 1;
}

static int cam_refind_one(const uint32_t *w, uint32_t ndw, double fx, double fy, uint8_t zmode, int lay_want,
                          uint32_t *off, uint8_t *lay)
{
    cam_vp_t hits[CAM_MAX_HITS];
    int nh = cam_detect_vp(w, ndw, hits, CAM_MAX_HITS);
    int best = -1, best_p = -1000000;
    for (int h = 0; h < nh; h++) {
        if (hits[h].zmode != zmode || (lay_want >= 0 && hits[h].layout != (uint8_t)lay_want)) continue;
        if (cam_fabs(hits[h].fx - fx) > 0.02 * fx || cam_fabs(hits[h].fy - fy) > 0.02 * fy) continue;
        int p = (hits[h].cam_rel ? -60 : 0) - (int)(hits[h].off_dw / 16u);
        if (p > best_p) { best_p = p; best = h; }
    }
    if (best < 0) return 0;
    *off = hits[best].off_dw;
    *lay = hits[best].layout;
    return 1;
}

int cam_refind2(const uint32_t *w0, uint32_t ndw0, const uint32_t *w1, uint32_t ndw1, double fx, double fy,
                uint8_t zmode, uint32_t *off1, uint32_t *off0, uint8_t *layout)
{
    if (!w0 || !w1 || !off1 || !off0 || !layout || !(fx > 0.0) || !(fy > 0.0)) return 0;
    uint32_t o1 = 0, o0 = 0;
    uint8_t l1 = 0, l0 = 0;
    if (!cam_refind_one(w1, ndw1, fx, fy, zmode, -1, &o1, &l1)) return 0;
    if (!cam_refind_one(w0, ndw0, fx, fy, zmode, (int)l1, &o0, &l0)) return 0;
    *off1 = o1;
    *off0 = o0;
    *layout = l1;
    return 1;
}

int cam_refind_at(const uint32_t *w, uint32_t ndw, double fx, double fy, uint8_t zmode, uint32_t *off_dw,
                  uint8_t *layout)
{
    if (!w || !off_dw || !layout || !(fx > 0.0) || !(fy > 0.0)) return 0;
    return cam_refind_one(w, ndw, fx, fy, zmode, -1, off_dw, layout);
}

// ---- camcap (CAMCAP_REPORT.md) --------------------------------------------------------------------------------------
int cam_cap_flag_decide(const char *text, const char *title, cam_same_title_fn same_fn)
{
    return cam_mv_flag_decide(text, title, same_fn);
}

#define CAM_CAP_EBINS 513u            // 1/8 px bins 0..64 px, the last one = 64 px and more
#define CAM_CAP_ZBINS 1024u           // depth key bins: the float bits >> 18 (32 per octave) from 2^-24 up

static uint32_t cam_cap_ebin(float e)
{
    if (!(e >= 0.0f)) return CAM_CAP_EBINS - 1u;
    float b = e * 8.0f;
    return b >= (float)(CAM_CAP_EBINS - 1u) ? CAM_CAP_EBINS - 1u : (uint32_t)b;
}

static uint32_t cam_cap_zbin(float z)
{
    if (!(z > 0.0f)) return 0u;
    uint32_t u;
    memcpy(&u, &z, 4);
    uint32_t k = u >> 18, k0 = 0x33800000u >> 18;   // 2^-24
    if (k <= k0) return 0u;
    k -= k0;
    return k >= CAM_CAP_ZBINS ? CAM_CAP_ZBINS - 1u : k;
}

// median of a histogram of n entries (the lower median), in px (bin centre)
static float cam_cap_hmed(const uint16_t *h, uint32_t n)
{
    if (!n) return -1.0f;
    uint32_t need = (n + 1u) / 2u, acc = 0u;
    for (uint32_t b = 0; b < CAM_CAP_EBINS; b++) {
        acc += h[b];
        if (acc >= need) return b + 1u >= CAM_CAP_EBINS ? 64.0f : ((float)b + 0.5f) / 8.0f;
    }
    return 64.0f;
}

int cam_cap_check(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, const float *samp, uint32_t n, uint32_t gw,
                  float cell, int zrev, uint32_t disp_w, uint32_t disp_h, cam_cap_check_t *out)
{
    return cam_cap_check_n(prev_vp, curr_vp, samp, n, gw, cell, zrev, 0.0, disp_w, disp_h, out);
}

int cam_cap_check_n(const cam_vp_t *prev_vp, const cam_vp_t *curr_vp, const float *samp, uint32_t n, uint32_t gw,
                    float cell, int zrev, double target_near, uint32_t disp_w, uint32_t disp_h, cam_cap_check_t *out)
{
    if (!out) return CAM_HOM_BAD;
    memset(out, 0, sizeof(*out));
    out->med_all = out->med_far = out->med_zero_far = out->med_cam_far = -1.0f;
    out->status = CAM_HOM_BAD;
    if (!prev_vp || !curr_vp || !samp || !n || !gw || !(cell > 0.0f) || !disp_w || !disp_h) return CAM_HOM_BAD;
    cam_hom_t hom;
    out->status = cam_homography(prev_vp, curr_vp, &hom);
    if (out->status != CAM_HOM_OK) return out->status;
    cam_hom_zfix_n(&hom, curr_vp, zrev, target_near);   // R2 / R3: the target's convention (and near) -> the matrix's
    // pass 1: the median depth key of the valid samples (bigger key = nearer)
    uint16_t zh[CAM_CAP_ZBINS];
    memset(zh, 0, sizeof(zh));
    for (uint32_t i = 0; i < n; i++) {
        const float *s = samp + (size_t)i * 4u;
        if (!(s[3] > 0.5f) || !cam_isfinite_f(s[0]) || !cam_isfinite_f(s[1]) || !cam_isfinite_f(s[2])) continue;
        out->n_w++;
        zh[cam_cap_zbin(s[2])]++;
    }
    if (!out->n_w) return out->status;
    uint32_t zmed = 0u;
    for (uint32_t acc = 0u, need = (out->n_w + 1u) / 2u; zmed < CAM_CAP_ZBINS; zmed++) {
        acc += zh[zmed];
        if (acc >= need) break;
    }
    // pass 2: the errors
    uint16_t ea[CAM_CAP_EBINS], ef[CAM_CAP_EBINS], e0[CAM_CAP_EBINS], ec[CAM_CAP_EBINS];
    memset(ea, 0, sizeof(ea)); memset(ef, 0, sizeof(ef)); memset(e0, 0, sizeof(e0)); memset(ec, 0, sizeof(ec));
    uint32_t in2a = 0u, in2f = 0u;
    for (uint32_t i = 0; i < n; i++) {
        const float *s = samp + (size_t)i * 4u;
        if (!(s[3] > 0.5f) || !cam_isfinite_f(s[0]) || !cam_isfinite_f(s[1]) || !cam_isfinite_f(s[2])) continue;
        double px = (double)(i % gw) * cell + 0.5 * cell, py = (double)(i / gw) * cell + 0.5 * cell;
        double key = s[2] < 0.0f ? 0.0 : (s[2] > 1.0f ? 1.0 : (double)s[2]);
        double z_hw = zrev ? key : 1.0 - key;
        float vx, vy;
        if (!cam_reproj_px(&hom, px, py, z_hw, disp_w, disp_h, &vx, &vy)) continue;
        out->n_ok++;
        float dx = s[0] - vx, dy = s[1] - vy;
        float e = cam_sqrtf(dx * dx + dy * dy);
        ea[cam_cap_ebin(e)]++;
        if (e <= 2.0f) in2a++;
        if (cam_cap_zbin(s[2]) <= zmed) {
            out->n_far++;
            ef[cam_cap_ebin(e)]++;
            if (e <= 2.0f) in2f++;
            e0[cam_cap_ebin(cam_sqrtf(s[0] * s[0] + s[1] * s[1]))]++;
            ec[cam_cap_ebin(cam_sqrtf(vx * vx + vy * vy))]++;
        }
    }
    out->med_all = cam_cap_hmed(ea, out->n_ok);
    out->in2_all = out->n_ok ? (float)in2a / (float)out->n_ok : 0.0f;
    out->med_far = cam_cap_hmed(ef, out->n_far);
    out->in2_far = out->n_far ? (float)in2f / (float)out->n_far : 0.0f;
    out->med_zero_far = cam_cap_hmed(e0, out->n_far);
    out->med_cam_far = cam_cap_hmed(ec, out->n_far);
    return out->status;
}

double cam_hfov_deg(double fx)
{
    if (!(fx > 0.0)) return 0.0;
    return 2.0 * cam_atan2(1.0, fx) * (180.0 / 3.14159265358979323846);
}

int cam_hom_zfix(cam_hom_t *hom, const cam_vp_t *curr_vp, int target_zrev)
{
    return cam_hom_zfix_n(hom, curr_vp, target_zrev, 0.0);
}

double cam_vp_near(const cam_vp_t *vp)
{
    if (!vp) return 0.0;
    double n = 0.0;
    if (vp->zmode == CAM_Z_STD) n = vp->za != 0.0 ? -vp->zb / vp->za : 0.0;
    else if (vp->zmode == CAM_Z_REV) n = (1.0 - vp->za) != 0.0 ? vp->zb / (1.0 - vp->za) : 0.0;
    else n = vp->zb;
    return n > 0.0 && cam_isfinite_d(n) ? n : 0.0;
}

int cam_hom_zfix_n(cam_hom_t *hom, const cam_vp_t *curr_vp, int target_zrev, double target_near)
{
    if (!hom || !curr_vp || hom->status != CAM_HOM_OK) return 0;
    double a, b, za = curr_vp->za, zb = curr_vp->zb, nt = target_near;
    // the matrix's z of a point at view distance d: za + zb / d (every mode, cam_vp_t)
    if (curr_vp->zmode == CAM_Z_STD && target_zrev) {
        if (nt > 0.0) { a = za; b = zb / nt; }               // target z = nt / d -> 1 / d = z / nt
        else { a = za; b = -za; }
    } else if (curr_vp->zmode != CAM_Z_STD && !target_zrev) {
        if (nt > 0.0) { a = za + zb / nt; b = -zb / nt; }    // target z = 1 - nt / d -> 1 / d = (1 - z) / nt
        else { a = 1.0; b = -(1.0 - za); }
    } else return 0;
    for (int r = 0; r < 4; r++) {
        double c2 = hom->h[r * 4 + 2];
        hom->h[r * 4 + 3] += a * c2;
        hom->h[r * 4 + 2] = b * c2;
    }
    return 1;
}

int cam_vp_center(const cam_vp_t *vp, double c[3])
{
    if (!vp || !c) return 0;
    const double *m = vp->m_raw;
    // rows 0, 1, 3: a[i] . X = -t[i]
    double a[3][3] = { { m[0], m[1], m[2] }, { m[4], m[5], m[6] }, { m[12], m[13], m[14] } };
    double b[3] = { -m[3], -m[7], -m[15] };
    double det = a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) +
                 a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]);
    if (!(cam_fabs(det) > 1e-12)) return 0;
    for (int k = 0; k < 3; k++) {
        double t[3][3];
        for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) t[i][j] = j == k ? b[i] : a[i][j];
        double dk = t[0][0] * (t[1][1] * t[2][2] - t[1][2] * t[2][1]) - t[0][1] * (t[1][0] * t[2][2] - t[1][2] * t[2][0]) +
                    t[0][2] * (t[1][0] * t[2][1] - t[1][1] * t[2][0]);
        c[k] = dk / det;
    }
    return cam_isfinite_d(c[0]) && cam_isfinite_d(c[1]) && cam_isfinite_d(c[2]);
}

int cam_cap_vote(int status, const cam_cap_check_t *k)
{
    if (!k || status != CAM_HOM_OK || k->n_far < CAM_VOTE_MIN_FAR) return CAM_VOTE_NONE;
    if (k->med_cam_far < CAM_VOTE_MOVE_PX && k->med_zero_far < CAM_VOTE_MOVE_PX) return CAM_VOTE_STILL;
    if (k->med_far <= CAM_VOTE_PASS_PX && k->in2_far >= 0.5f) return CAM_VOTE_PASS;
    return CAM_VOTE_FAIL;
}

int cam_wd_vote(cam_wd_t *wd, int vote)
{
    if (!wd) return 0;
    if (vote == CAM_VOTE_NONE) { wd->none++; return 0; }
    if (vote == CAM_VOTE_STILL) { wd->still++; return 0; }
    uint32_t m = (1u << CAM_WD_WIN) - 1u;
    wd->hist = ((wd->hist << 1) | (vote == CAM_VOTE_FAIL ? 1u : 0u)) & m;
    if (wd->n < CAM_WD_WIN) wd->n++;
    if (vote == CAM_VOTE_FAIL) wd->fail++; else wd->pass++;
    if (wd->tripped) return 0;
    uint32_t f = 0;
    for (uint32_t b = wd->hist; b; b &= b - 1u) f++;
    if (f >= CAM_WD_FAIL) { wd->tripped = 1; return 1; }
    return 0;
}

int cam_mem_pick(int flex_query_ok, size_t flex_free, size_t need, size_t margin, int direct_allowed)
{
    if (flex_query_ok && flex_free >= need && flex_free - need >= margin) return CAM_MEM_FLEX;
    return direct_allowed ? CAM_MEM_DIRECT : CAM_MEM_OFF;
}

// CAMPUB: the camvec mode of /data/bb_probe/camvec (the 2.36 tier re-reads it every 2 s; it only counts once the camera
// path was chosen for the title - camcap.h campub_io_tick, or the dev camprod_load): no file, 'on', '*', 'all', '1' or a
// CUSA list -> 1 (the reach rule RW + me1 slot 9); '2' / '3' / '5' -> those dev modes; '0' / 'off' -> 0
uint32_t cam_vec_mode(const char *b)
{
    if (!b) return 1u;
    while (*b == ' ' || *b == '\t' || *b == '\r' || *b == '\n') b++;
    if (b[0] == '0' || ((b[0] == 'o' || b[0] == 'O') && (b[1] == 'f' || b[1] == 'F'))) return 0u;
    int end = !b[1] || b[1] == ' ' || b[1] == '\t' || b[1] == '\r' || b[1] == '\n' || b[1] == ',';
    if (end && (b[0] == '2' || b[0] == '3' || b[0] == '5')) return (uint32_t)(b[0] - '0');
    return 1u;
}

int cam_pub_choose(int decided, int struck, int owned, int camcb, int scan_only, int novec, int scope)
{
    if (decided != CAM_PUB_FORCED && decided != CAM_PUB_DEFAULT) return 0;   // '0' / a CUSA list without the title
    if (struck || owned || !camcb || scan_only) return 0;
    return novec && scope;
}

#if 1   /* CAMTRUST (160 KB of buffers): dev builds and host tests until CAMPUB; public builds too since (the camera path) */
// ---- CAMTRUST (round 10): the pixel vote of a camera pair against the 2.36 tier's own field ----------------------
// cam: cv8's CAM1 of the pair (120 x 68 float2, display px, B -> A, the L1 mid grid, NaN = none); F: the tier's F cur of
// the same frame (same grid, units and convention); l2: the tier's L2 luma of B (480 x 270). The blocks: interior (2
// blocks off every edge), textured (the 4 x 4 L2 texels of the block: std > CAM_PV_TEX), F coherent (|F - the
// per-component median of its 3 x 3 neighbourhood| <= CAM_PV_COH px), F and cam finite. Over them: median |cam - F|,
// the share within tol = max(CAM_PV_TOL_MIN, CAM_PV_TOL_REL x median |F|), median |F| (zero motion) and median
// |F - median F| (the best single translation: the role of gm8's translation). Vote, in this order:
//   still  max(median |cam|, median |F|) < CAM_PV_MOVE                      (no evidence either way)
//   fail   median |cam - F| > CAM_PV_GROSS x max(median |F|, median |cam|)  (off by half the motion or more)
//   none   median |F| > CAM_PV_REACH                                        (F at / beyond the tier's search reach)
//   pass   median |cam - F| <= tol, share within tol >= CAM_PV_IN_TOL, median |cam - F| <= CAM_PV_BEAT x translation
//   fail   median |cam - F| > 2 tol, or > tol and worse than the translation (R10b: within tol never fails)
//   none   otherwise (between tol and 2 tol, or a translation explains F about as well)
// The rule of camcap/r10/camvote_offline.py (the camraw proof). Static buffers: one caller at a time.
#define CAM_PV_N (CAM_PV_W * CAM_PV_H)
static float cam_pv_e[CAM_PV_N], cam_pv_fx[CAM_PV_N], cam_pv_fy[CAM_PV_N], cam_pv_cm[CAM_PV_N], cam_pv_z[CAM_PV_N];
static float cam_pv_tmp[CAM_PV_N];
static uint16_t cam_pv_ix[CAM_PV_N];   // R11b: the block index (by x 120 + bx) of each voting block

static void cam_sort_f(float *a, uint32_t n)   // insertion sort for n <= 9, else a heap sort (no libc qsort)
{
    if (n <= 9u) {
        for (uint32_t i = 1; i < n; i++) {
            float v = a[i]; uint32_t j = i;
            while (j > 0 && a[j - 1] > v) { a[j] = a[j - 1]; j--; }
            a[j] = v;
        }
        return;
    }
    for (uint32_t s = n / 2u; s-- > 0;) {
        uint32_t r = s;
        for (;;) {
            uint32_t c = 2u * r + 1u;
            if (c >= n) break;
            if (c + 1u < n && a[c + 1u] > a[c]) c++;
            if (a[r] >= a[c]) break;
            float t = a[r]; a[r] = a[c]; a[c] = t; r = c;
        }
    }
    for (uint32_t e = n; e-- > 1;) {
        float t = a[0]; a[0] = a[e]; a[e] = t;
        uint32_t r = 0;
        for (;;) {
            uint32_t c = 2u * r + 1u;
            if (c >= e) break;
            if (c + 1u < e && a[c + 1u] > a[c]) c++;
            if (a[r] >= a[c]) break;
            float u = a[r]; a[r] = a[c]; a[c] = u; r = c;
        }
    }
}
// numpy's median of a[0..n) (the mean of the two middle values), on a copy
static float cam_median_f(const float *a, uint32_t n, float *tmp)
{
    if (!n) return 0.f;
    memcpy(tmp, a, (size_t)n * sizeof(float));
    cam_sort_f(tmp, n);
    return (n & 1u) ? tmp[n / 2u] : 0.5f * (tmp[n / 2u - 1u] + tmp[n / 2u]);
}

// R11b: the bilinear L2 texel of A at (y, x), clamped as camvote2.py does
static float cam_l2_bil(const uint8_t *A, float y, float x)
{
    if (y < 0.f) y = 0.f;
    if (y > 268.999f) y = 268.999f;
    if (x < 0.f) x = 0.f;
    if (x > 478.999f) x = 478.999f;
    int y0 = (int)y, x0 = (int)x;
    float fy = y - (float)y0, fx = x - (float)x0;
    const uint8_t *r0 = A + y0 * 480 + x0, *r1 = r0 + 480;
    return (float)r0[0] * (1.f - fx) * (1.f - fy) + (float)r0[1] * fx * (1.f - fy) + (float)r1[0] * (1.f - fx) * fy +
           (float)r1[1] * fx * fy;
}
// mean |B(the block's 4 x 4 L2 texels) - A(texel + d / 4)|, d in display px (B -> A)
static float cam_block_sad(const uint8_t *A, const uint8_t *B, int bx, int by, float dx, float dy)
{
    float s = 0.f;
    for (int y = 0; y < 4; y++) {
        int yb = by * 4 + y;
        if (yb > 269) yb = 269;
        for (int x = 0; x < 4; x++) {
            float a = cam_l2_bil(A, (float)yb + dy * 0.25f, (float)(bx * 4 + x) + dx * 0.25f);
            float d = a - (float)B[yb * 480 + bx * 4 + x];
            s += d < 0.f ? -d : d;
        }
    }
    return s * (1.f / 16.f);
}

int cam_vote_pair(const float *cam, const float *F, const uint8_t *l2, const uint8_t *l2prev, cam_pv_t *o)
{
    memset(o, 0, sizeof(*o));
    o->vote = CAM_VOTE_NONE;
    o->why = CAM_PV_WHY_INPUT;
    if (!cam || !F || !l2) return o->vote;
    o->why = CAM_PV_WHY_BLOCKS;
    uint32_t n = 0;
    for (int by = CAM_PV_BORDER; by < CAM_PV_H - CAM_PV_BORDER; by++)
        for (int bx = CAM_PV_BORDER; bx < CAM_PV_W - CAM_PV_BORDER; bx++) {
            const float *f = F + 2 * (by * CAM_PV_W + bx), *c = cam + 2 * (by * CAM_PV_W + bx);
            if (!cam_isfinite_f(f[0]) || !cam_isfinite_f(f[1]) || !cam_isfinite_f(c[0]) || !cam_isfinite_f(c[1])) continue;
            double s = 0, s2 = 0;   // texture: the 4 x 4 L2 texels (rows past 269 repeat the last one)
            for (int y = 0; y < 4; y++) {
                int ly = by * 4 + y;
                if (ly > 269) ly = 269;
                for (int x = 0; x < 4; x++) { double v = l2[ly * 480 + bx * 4 + x]; s += v; s2 += v * v; }
            }
            double var = s2 / 16.0 - (s / 16.0) * (s / 16.0);
            if (!(var > (double)CAM_PV_TEX * CAM_PV_TEX)) continue;
            float nx[9], ny[9], t9[9];   // coherence: the per-component median of the 3 x 3 neighbourhood (interior)
            int k = 0;
            for (int dy = -1; dy <= 1; dy++)
                for (int dx = -1; dx <= 1; dx++) {
                    const float *g = F + 2 * ((by + dy) * CAM_PV_W + bx + dx);
                    nx[k] = g[0]; ny[k] = g[1]; k++;
                }
            float qx = f[0] - cam_median_f(nx, 9u, t9), qy = f[1] - cam_median_f(ny, 9u, t9);
            if (!(qx * qx + qy * qy <= CAM_PV_COH * CAM_PV_COH)) continue;
            float ex = c[0] - f[0], ey = c[1] - f[1];
            cam_pv_e[n] = cam_sqrtf(ex * ex + ey * ey);
            cam_pv_cm[n] = cam_sqrtf(c[0] * c[0] + c[1] * c[1]);
            cam_pv_fx[n] = f[0]; cam_pv_fy[n] = f[1];
            cam_pv_ix[n] = (uint16_t)(by * CAM_PV_W + bx);
            n++;
        }
    o->n = n;
    if (n < CAM_PV_MIN_BLOCKS) return o->vote;
    float tx = cam_median_f(cam_pv_fx, n, cam_pv_tmp), ty = cam_median_f(cam_pv_fy, n, cam_pv_tmp);
    o->tx = tx; o->ty = ty;
    for (uint32_t i = 0; i < n; i++) cam_pv_z[i] = cam_sqrtf(cam_pv_fx[i] * cam_pv_fx[i] + cam_pv_fy[i] * cam_pv_fy[i]);
    o->zero_med = cam_median_f(cam_pv_z, n, cam_pv_tmp);
    for (uint32_t i = 0; i < n; i++) {
        float ax = cam_pv_fx[i] - tx, ay = cam_pv_fy[i] - ty;
        cam_pv_fx[i] = cam_sqrtf(ax * ax + ay * ay);   // fx now holds |F - median F|
    }
    o->trans_med = cam_median_f(cam_pv_fx, n, cam_pv_tmp);
    o->cam_mag = cam_median_f(cam_pv_cm, n, cam_pv_tmp);
    float tol = CAM_PV_TOL_REL * o->zero_med;
    if (tol < CAM_PV_TOL_MIN) tol = CAM_PV_TOL_MIN;
    o->tol = tol;
    uint32_t in2 = 0, intol = 0;
    for (uint32_t i = 0; i < n; i++) { in2 += cam_pv_e[i] <= 2.0f; intol += cam_pv_e[i] <= tol; }
    o->in2 = (float)in2 / (float)n;
    o->intol = (float)intol / (float)n;
    o->cam_med = cam_median_f(cam_pv_e, n, cam_pv_tmp);
    float big = o->zero_med > o->cam_mag ? o->zero_med : o->cam_mag;
    if (big < CAM_PV_MOVE) o->vote = CAM_VOTE_STILL;
    else if (o->cam_med > CAM_PV_GROSS * big) o->vote = CAM_VOTE_FAIL;
    else if (o->zero_med > CAM_PV_REACH) { o->vote = CAM_VOTE_NONE; o->why = CAM_PV_WHY_REACH; }
    else if (o->cam_med <= tol && o->intol >= CAM_PV_IN_TOL && o->cam_med <= CAM_PV_BEAT * o->trans_med) o->vote = CAM_VOTE_PASS;
    else if (o->cam_med > 2.0f * tol || (o->cam_med > tol && o->cam_med > o->trans_med)) o->vote = CAM_VOTE_FAIL;   // R10b: within tol never fails
    else { o->vote = CAM_VOTE_NONE; o->why = CAM_PV_WHY_AMBIG; }
    if (o->vote != CAM_VOTE_NONE) o->why = CAM_PV_WHY_NONE;
    if (o->vote == CAM_VOTE_FAIL) {   // R11b: only on confident evidence (the pixels explain the field, the camera loses)
        uint32_t nc = 0;
        if (l2prev)
            for (uint32_t i = 0; i < n; i++) {
                int ix = cam_pv_ix[i], bx = ix % CAM_PV_W, by = ix / CAM_PV_W;
                const float *f = F + 2 * ix, *c = cam + 2 * ix;
                float sf = cam_block_sad(l2prev, l2, bx, by, f[0], f[1]), s0 = cam_block_sad(l2prev, l2, bx, by, 0.f, 0.f);
                if (!(sf <= CAM_PV_SAD_REL * s0 && sf <= CAM_PV_SAD_ABS)) continue;
                float ex = c[0] - f[0], ey = c[1] - f[1];
                cam_pv_z[nc] = cam_sqrtf(ex * ex + ey * ey);                      // the camera's error on the block
                cam_pv_cm[nc] = cam_block_sad(l2prev, l2, bx, by, c[0], c[1]);    // its SAD
                cam_pv_fx[nc] = sf;                                               // F's SAD
                nc++;
            }
        o->nconf = nc;
        int ok = 0;
        if (nc >= CAM_PV_CONF_MIN && (float)nc >= CAM_PV_CONF_SHARE * (float)n) {
            o->econf = cam_median_f(cam_pv_z, nc, cam_pv_tmp);
            o->sadc = cam_median_f(cam_pv_cm, nc, cam_pv_tmp);
            o->sadf = cam_median_f(cam_pv_fx, nc, cam_pv_tmp);
            int geo = o->econf > CAM_PV_GROSS * big || o->econf > 2.0f * tol || (o->econf > tol && o->econf > o->trans_med);
            ok = geo && o->sadc > CAM_PV_SAD_LOSE * o->sadf;
        }
        if (!ok) { o->vote = CAM_VOTE_NONE; o->why = CAM_PV_WHY_WEAK; }
    }
    return o->vote;
}

// the trust state machine of the no-vector camvec path (one candidate at a time)
int cam_ts_vote(cam_ts_t *ts, int vote, float tx, float ty)
{
    if (!ts) return CAM_TS_EV_NONE;
    if (vote == CAM_VOTE_PASS) ts->pass++;
    else if (vote == CAM_VOTE_FAIL) ts->fail++;
    else if (vote == CAM_VOTE_STILL) ts->still++;
    else ts->none++;
    if (ts->state == CAM_TS_DROPPED) return CAM_TS_EV_NONE;
    if (ts->state == CAM_TS_TRUSTED) {
        if (cam_wd_vote(&ts->wd, vote)) {   // R11b: back to searching (vote only) with a backoff; the 3rd drop = off
            ts->drops++;
            if (ts->drops >= CAM_TS_DROPS_MAX) { ts->state = CAM_TS_DROPPED; return CAM_TS_EV_DROPPED; }
            ts->state = CAM_TS_SEARCH; ts->run = 0; ts->dmot = 0.f; ts->cand_fail = 0; ts->fail_t = 0;
            ts->k_need = CAM_TS_K << ts->drops;
            return CAM_TS_EV_REARM;
        }
        return CAM_TS_EV_NONE;
    }
    if (vote == CAM_VOTE_PASS) {
        if (ts->cand_fail) ts->cand_fail--;   // R11 (review 11): passes pay old fails back
        if (ts->run == 0) { ts->t0x = tx; ts->t0y = ty; ts->dmot = 0.f; }
        else {
            float dx = tx - ts->t0x, dy = ty - ts->t0y, d = cam_sqrtf(dx * dx + dy * dy);
            if (d > ts->dmot) ts->dmot = d;
        }
        float m0 = cam_sqrtf(ts->t0x * ts->t0x + ts->t0y * ts->t0y), need = CAM_TS_DMOT_REL * m0;
        if (need < CAM_TS_DMOT_MIN) need = CAM_TS_DMOT_MIN;
        uint32_t k = ts->k_need ? ts->k_need : CAM_TS_K;
        if (++ts->run >= k && ts->dmot >= need) {
            ts->state = CAM_TS_TRUSTED; memset(&ts->wd, 0, sizeof(ts->wd)); return CAM_TS_EV_TRUSTED;
        }
    } else if (vote == CAM_VOTE_FAIL) {
        ts->run = 0; ts->dmot = 0.f;
        if (ts->now_us && ts->fail_t && ts->now_us - ts->fail_t < CAM_TS_FAIL_SPACE_US) { ts->fail_burst++; return CAM_TS_EV_NONE; }
        ts->fail_t = ts->now_us;   // R12c: a new episode
        if (++ts->cand_fail >= CAM_TS_M) { ts->cand_fail = 0; ts->fail_t = 0; ts->switches++; return CAM_TS_EV_SWITCH; }
    }
    return CAM_TS_EV_NONE;
}

int cam_ts_idle(uint64_t now_us, uint64_t t_act, uint32_t tier_frames, uint32_t idle_drops)
{
    return idle_drops < CAM_TS_IDLE_MAX && t_act && now_us - t_act >= CAM_TS_IDLE_US && tier_frames >= CAM_TS_IDLE_FRAMES;
}

#endif   /* CAMTRUST */

// CAMTRUST: two gvcam candidates are the same camera buffer + offset when the dword offset and layout agree and the
// bases are the same allocation: equal, or the other half of a double buffer (CUSA08519: 08a065c180 / 08a065ba00,
// 0x780 apart) - within CAM_SAME_BUF_SPAN bytes. The binding (stage, slot, table dword) does not matter.
int cam_same_buffer(uint64_t base_a, uint32_t off_a, uint8_t lay_a, uint64_t base_b, uint32_t off_b, uint8_t lay_b)
{
    if (off_a != off_b || lay_a != lay_b || !base_a || !base_b) return 0;
    uint64_t d = base_a > base_b ? base_a - base_b : base_b - base_a;
    return d < CAM_SAME_BUF_SPAN;
}

int cam_ts_frame_kind(int state, uint32_t *n, float cam_px)
{
    if (state == CAM_TS_DROPPED) return 0;
    if (state != CAM_TS_TRUSTED) return 1;
    uint32_t dummy = 0, *c = n ? n : &dummy;
    if (*c < CAM_TS_WITNESS) (*c)++;
    // R11b: a witness only when due (>= CAM_TS_WITNESS trusted pairs since the last) AND the camera moves slowly enough for
    // the tier's own field to be a judge; in a fast turn the camera is consumed and the witness waits
    if (*c >= CAM_TS_WITNESS && cam_px < CAM_TS_WITNESS_PX) { *c = 0; return 1; }
    return 2;
}

void cam_cv_route(int kind, uint32_t cvm, uint32_t *pend, int *vote)
{
    *pend = 0u; *vote = 0;
    if (kind == 1) { *vote = 1; return; }   // cv8 for the vote; me3 / me1 unchanged
    if (kind == 2) *pend = cvm == 1u ? 3u : cvm == 5u ? 7u : cvm == 3u ? 1u : cvm == 2u ? 2u : 0u;   // bit 0 me3, 1 me1c, 2 me3c
}

int cam_chain_step(uint32_t *chain, int capture)
{
    if (capture == CAM_CAP_WALK) *chain = 1u;
    else if (capture == CAM_CAP_WALK1) *chain = *chain ? *chain + 1u : 1u;   // R12: a proven capture continues the chain
    else if (capture == CAM_CAP_CHEAP1) { if (*chain) (*chain)++; }
    else *chain = 0u;
    return *chain >= 2u;
}

int cam_half_proof(uint32_t gap, int anchored, int a_new, int b_new, int b_is_anchor, int ab_same)
{
    if (gap != 1u || !anchored) return CAM_HALF_UNPROVEN;
    if (a_new && !b_new && b_is_anchor) return CAM_HALF_A;
    if (!a_new && !b_new && ab_same) return CAM_HALF_STILL;   // nothing written, both halves the same matrix: still
    return CAM_HALF_UNPROVEN;
}

int cam_half_by_scan(int scan_a_or_b, int ab_same, int a_is_anchor, int b_is_anchor)
{
    if (ab_same) return CAM_HALF_STILL;   // the picture's matrix is in both halves, whichever it binds
    if (scan_a_or_b == 0 && !a_is_anchor) return CAM_HALF_A;
    if (scan_a_or_b == 1 && !b_is_anchor) return CAM_HALF_B;
    return CAM_HALF_UNPROVEN;
}

int cam_capture_decide(int pr, uint32_t gap, uint32_t vchain, int a_new, int b_new, int a_is_anchor, int b_is_anchor,
                       int ab_same, int recheck, cam_scan_fn scan, void *u, int *kind, int *how, int *sc)
{
    int restart = 0;
    *how = CAM_HOW_CONTENT; *sc = CAM_UDS_NOTRUN; *kind = CAM_CAP_MISS;
    if (pr == CAM_HALF_UNPROVEN && (gap != 1u || !vchain)) {   // the same content rule, the chain starts over
        pr = cam_half_proof(1u, 1, a_new, b_new, b_is_anchor, ab_same);
        restart = pr != CAM_HALF_UNPROVEN;
    }
    if (pr == CAM_HALF_UNPROVEN || recheck) {
        int s = scan ? scan(u) : CAM_UDS_UNSURE;
        *sc = s;
        int ps = cam_half_by_scan(s < 0 ? -1 : s, ab_same, a_is_anchor, b_is_anchor);
        if (pr == CAM_HALF_UNPROVEN) {
            if (ps == CAM_HALF_UNPROVEN) { *how = s >= 0 ? CAM_HOW_ANCHOR : CAM_HOW_OPEN; return CAM_HALF_UNPROVEN; }
            *how = CAM_HOW_SCAN;
            *kind = gap == 1u ? CAM_CAP_WALK1 : CAM_CAP_WALK;   // proven by identity: continues a live chain
            return ps;
        }
        // a content proof is A or STILL; the stream binding the B side (even one holding the last frame's matrix: a picture
        // without a new camera while the game already wrote the next one into A) refuses it
        if (pr == CAM_HALF_A && s == 1 && !ab_same) { *how = CAM_HOW_CONFLICT; return CAM_HALF_UNPROVEN; }
        if (s == 0 || (s == 1 && ab_same)) *how = CAM_HOW_CONF;
    }
    if (restart) { *kind = CAM_CAP_WALK; if (*how == CAM_HOW_CONTENT) *how = CAM_HOW_RESTART; }
    else *kind = gap > 1u ? CAM_CAP_CHEAPGAP : CAM_CAP_CHEAP1;
    return pr;
}

// PM4 (GCN): type 0 = register writes by index, 2 = filler, 3 = opcode packets (header count = body dwords - 1)
#define CUD_TYPE(h)  ((h) >> 30)
#define CUD_COUNT(h) (((h) >> 16) & 0x3FFFu)
#define CUD_OP(h)    (((h) >> 8) & 0xFFu)
static int cud_covers(uint32_t off, uint32_t cnt, uint32_t reg) { return off <= reg && reg < off + cnt; }

int cam_ud_first(const void *const *buf, const uint32_t *bytes, uint32_t nbuf, uint32_t reg, uint32_t lo0, uint32_t lo1,
                 cam_rd_fn rd, void *user, cam_clk_fn clk, uint32_t budget_us, cam_uds_t *o)
{
    memset(o, 0, sizeof(*o));
    uint64_t t0 = (clk && budget_us) ? clk(user) : 0u;
    struct { const uint32_t *base, *p, *end; } st[CAM_UDS_DEPTH + 1];
    lo0 &= ~3u; lo1 &= ~3u;
#define CUD_FAIL(w) do { o->why = (w); return CAM_UDS_UNSURE; } while (0)
    for (uint32_t e = 0; e < nbuf; e++) {
        const uint32_t *top = (const uint32_t *)buf[e];
        uint32_t nd = bytes[e] / 4u;
        if (!top || ((uintptr_t)top & 3u) || (bytes[e] & 3u) || bytes[e] > (16u << 20)) CUD_FAIL(CAM_UDS_WHY_BAD);
        if (!nd) continue;
        if (rd && !rd(top, (size_t)nd * 4u, user)) CUD_FAIL(CAM_UDS_WHY_UNREAD);
        int d = 0;
        st[0].base = st[0].p = top; st[0].end = top + nd;
        while (d >= 0) {
            if (st[d].p >= st[d].end) { d--; continue; }
            const uint32_t *p = st[d].p;
            uint32_t h = p[0], avail = (uint32_t)(st[d].end - p), type = CUD_TYPE(h), n;
            if (type == 2u) { st[d].p++; o->dw++; continue; }
            n = CUD_COUNT(h) + 2u;
            if (type == 3u && CUD_OP(h) == 0x10u && CUD_COUNT(h) == 0x3FFFu) n = 1u;   // 1-dword NOP
            if (type == 1u || n > avail) CUD_FAIL(CAM_UDS_WHY_BAD);
            o->pkts++; o->dw += n;
            if (clk && budget_us && !(o->pkts & 255u) && clk(user) - t0 > budget_us) CUD_FAIL(CAM_UDS_WHY_TIME);
            st[d].p += n;
            const uint32_t *b = p + 1;
            uint32_t nb = n - 1u, v;
            if (type == 0u) {   // absolute register index; the SH block starts at 0x2C00
                uint32_t r = h & 0xFFFFu;
                if (r < 0x2C00u || !cud_covers(r - 0x2C00u, nb, reg)) continue;
                v = b[reg - (r - 0x2C00u)] & ~3u;
                if (v == lo0) return CAM_UDS_0;
                if (v == lo1) return CAM_UDS_1;
                o->other++;
                continue;
            }
            if (type != 3u) continue;
            switch (CUD_OP(h)) {
            case 0x76u:   // SET_SH_REG: b[0] = first register, then the values
                if (nb < 2u || !cud_covers(b[0] & 0xFFFFu, nb - 1u, reg)) break;
                v = b[1u + reg - (b[0] & 0xFFFFu)] & ~3u;
                if (v == lo0) return CAM_UDS_0;
                if (v == lo1) return CAM_UDS_1;
                o->other++;
                break;
            case 0x77u:   // SET_SH_REG_OFFSET: a register from memory
                if (nb >= 1u && (b[0] & 0xFFFFu) == reg) CUD_FAIL(CAM_UDS_WHY_LOAD);
                break;
            case 0x5Fu:   // LOAD_SH_REG: (offset, count) pairs after the address
                for (uint32_t k = 2u; k + 1u < nb; k += 2u)
                    if (cud_covers(b[k] & 0xFFFFu, b[k + 1u] & 0x3FFFu, reg)) CUD_FAIL(CAM_UDS_WHY_LOAD);
                break;
            case 0x63u:   // LOAD_SH_REG_INDEX: one range (DATA_FORMAT 1) or pairs
                if (nb >= 4u && (b[2] >> 31)) { if (cud_covers(b[2] & 0xFFFFu, b[3] & 0x3FFFu, reg)) CUD_FAIL(CAM_UDS_WHY_LOAD); }
                else for (uint32_t k = 2u; k + 1u < nb; k += 2u)
                    if (cud_covers(b[k] & 0xFFFFu, b[k + 1u] & 0x3FFFu, reg)) CUD_FAIL(CAM_UDS_WHY_LOAD);
                break;
            case 0x3Fu: {   // INDIRECT_BUFFER (the constant engine's 0x33 writes no SH registers)
                if (nb < 3u) break;
                uint64_t a = (uint64_t)(b[0] & ~3u) | ((uint64_t)(b[1] & 0xFFFFu) << 32);
                uint32_t sz = b[2] & 0xFFFFFu, chain = (b[2] >> 20) & 1u;
                if (!sz) break;
                if (a < 0x100000ull || a >= (1ull << 47) || ++o->ibs > 4096u) CUD_FAIL(CAM_UDS_WHY_BAD);
                const uint32_t *ib = (const uint32_t *)(uintptr_t)a;
                for (int k = 0; k <= d; k++) if (st[k].base == ib) CUD_FAIL(CAM_UDS_WHY_BAD);   // a cycle
                if (rd && !rd(ib, (size_t)sz * 4u, user)) CUD_FAIL(CAM_UDS_WHY_UNREAD);
                if (chain) { st[d].base = st[d].p = ib; st[d].end = ib + sz; }   // the rest of this buffer does not run
                else if (d < CAM_UDS_DEPTH) { d++; st[d].base = st[d].p = ib; st[d].end = ib + sz; }
                else CUD_FAIL(CAM_UDS_WHY_DEPTH);
                break;
            }
            default: break;
            }
        }
    }
#undef CUD_FAIL
    return CAM_UDS_NONE;
}
