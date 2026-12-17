// gvfit.c - see gvfit.h. No libm (the plugin is built without -O): own fabs / sqrt / finite as in gvcal.c.
#include "gvfit.h"
#include <string.h>

#define GVF_FMAX      160.0f   // |own flow| limit (display px)
#define GVF_RAWMAX    1e6f     // |raw| limit (garbage / huge sentinels)
#define GVF_E0_MIN    .02f     // the cell moves on the check grid (canvas_mv_check / gvw_moving use the same 0.02)
#define GVF_EOWN_K    .5f      // the own flow explains the cell: eown <= 0.5 e0
#define GVF_MIN_CELLS 8u       // usable cells of an informative frame
#define GVF_MIN_FRAMES 4u      // informative frames before a decision
#define GVF_MIN_PTS   120u     // inliers on x before a decision
#define GVF_R2_MIN    .80f
#define GVF_STD_MIN   2.0f     // flow spread of the inliers (display px) for an axis to be determined
#define GVF_SLOPE_TOL .15f     // |a_fit / a_dec - 1|
#define GVF_PRED_TOL  3.0f     // |prediction difference at the mean raw| (display px)
#define GVF_STABLE    2        // the same answer on this many informative frames in a row
#define GVF_STABLE_FIT 4       // ... for a 'fit' decode (no usual encoding near)
#define GVF_SLOPE_TOL_Y .35f   // y slope tolerance when x matches and the y line is weaker
#define GVF_FIT_R2    .90f     // both axes for a 'fit' decode
#define GVF_FIT_BIT   31u
// a free 'fit' decode (fitted numbers when no named decode is near): off. Its intercept b shifts every pixel, a scale
// error passes the 0.75 canvas check, and a trusted one goes to gvcache (review R-GC1); only the named decodes snap
#ifndef GVF_FREE_FIT
#define GVF_FREE_FIT 0
#endif

static float fabs_(float x) { return x < 0.0f ? -x : x; }
static double dabs_(double x) { return x < 0.0 ? -x : x; }
static float sqrt_(float x)
{
    if (!(x > 0.0f)) return 0.0f;
    uint32_t u; float y;
    memcpy(&u, &x, 4);
    u = 0x1FBD1DF5u + (u >> 1);
    memcpy(&y, &u, 4);
    for (int i = 0; i < 4; i++) y = 0.5f * (y + x / y);
    return y;
}
static int finite_(float x) { uint32_t u; memcpy(&u, &x, 4); return (u & 0x7F800000u) != 0x7F800000u; }

static void dec_set(gvw_dec_t *d, float ax, float ay, float bx, float by, const char *name)
{
    memset(d, 0, sizeof(*d));
    d->ax = ax; d->ay = ay; d->bx = bx; d->by = by;
    size_t n = strlen(name);
    if (n > sizeof(d->name) - 1u) n = sizeof(d->name) - 1u;
    memcpy(d->name, name, n);
}

void gvfit_init(gvfit_t *f, uint32_t num, uint32_t dw, uint32_t dh)
{
    memset(f, 0, sizeof(*f));
    f->last = -1;
    gvw_dec_t h[GVW_MAXH];
    int n = gvw_hyps(0, 5u, num, 0u, dw, dh, h, GVW_MAXH);   // the walk list without profile / dec= (cfg NULL)
    for (int i = 0; i < n && f->nh < GVF_NH; i++) { f->h[f->nh] = h[i]; f->listed[f->nh++] = 1; }
    if (num == 7u) {   // display px rendered at another scale (half / double resolution targets)
        static const struct { float k; const char *name; } sc[4] = { { 2.f, "px*2" }, { -2.f, "-px*2" }, { .5f, "px/2" }, { -.5f, "-px/2" } };
        for (int i = 0; i < 4 && f->nh < GVF_NH; i++) { dec_set(&f->h[f->nh], sc[i].k, sc[i].k, 0.f, 0.f, sc[i].name); f->listed[f->nh++] = 0; }
    }
}

uint32_t gvfit_usable(const float *st, uint64_t *mask)
{
    uint32_t n = 0;
    uint64_t m = 0;
    for (uint32_t j = 0; j < GVF_CELLS; j++) {
        float e0 = st[4u * j + 1u];
        const float *p = st + GVF_B1 + 4u * j;
        float eo = st[GVF_B2 + 4u * j];
        if (!finite_(e0) || !finite_(eo) || !finite_(p[0]) || !finite_(p[1]) || !finite_(p[2]) || !finite_(p[3])) continue;
        if (fabs_(p[0]) > GVF_FMAX || fabs_(p[1]) > GVF_FMAX || fabs_(p[2]) > GVF_RAWMAX || fabs_(p[3]) > GVF_RAWMAX) continue;
        if (!(e0 >= GVF_E0_MIN) || !(eo <= GVF_EOWN_K * e0)) continue;
        m |= 1ull << j; n++;
    }
    if (mask) *mask = m;
    return n;
}

void gvfit_why(const float *st, uint32_t c[5])
{
    for (uint32_t j = 0; j < GVF_CELLS; j++) {
        float e0 = st[4u * j + 1u];
        const float *p = st + GVF_B1 + 4u * j;
        float eo = st[GVF_B2 + 4u * j];
        if (!finite_(e0) || !finite_(eo) || !finite_(p[0]) || !finite_(p[1]) || !finite_(p[2]) || !finite_(p[3])) c[0]++;
        else if (fabs_(p[0]) > GVF_FMAX || fabs_(p[1]) > GVF_FMAX || fabs_(p[2]) > GVF_RAWMAX || fabs_(p[3]) > GVF_RAWMAX) c[1]++;
        else if (!(e0 >= GVF_E0_MIN)) c[2]++;
        else if (!(eo <= GVF_EOWN_K * e0)) c[3]++;
        else c[4]++;
    }
}

// k-th smallest of a[0..n) (quickselect, in place)
static float kth(float *a, uint32_t n, uint32_t k)
{
    int lo = 0, hi = (int)n - 1;
    while (lo < hi) {
        float p = a[(lo + hi) >> 1];
        int i = lo, j = hi;
        while (i <= j) {
            while (a[i] < p) i++;
            while (a[j] > p) j--;
            if (i <= j) { float t = a[i]; a[i] = a[j]; a[j] = t; i++; j--; }
        }
        if ((int)k <= j) hi = j; else if ((int)k >= i) lo = i; else return a[k];
    }
    return a[k];
}

#define GVF_NP (GVF_FR * GVF_CELLS)
static float g_tmp[GVF_NP];
static uint8_t g_keep[GVF_NP];

// least squares over the kept points, two passes (means, then centred sums: |raw| ~1e5 with a small spread keeps its
// precision). A degenerate raw (no spread) gives a = 0 AND R2 = 0 (review R-GC1: R2 of the slope was still reported).
// Returns the number of kept points.
static double fit_keep(const float *r, const float *fl, uint32_t n, const uint8_t *keep, double *a, double *b,
                       double *r2, double *vf, double *mr)
{
    double cnt = 0.0, m_r = 0.0, m_f = 0.0;
    for (uint32_t i = 0; i < n; i++) if (keep[i]) { cnt++; m_r += r[i]; m_f += fl[i]; }
    if (cnt < 2.0) return cnt;
    m_r /= cnt; m_f /= cnt;
    double vr = 0.0, v_f = 0.0, cv = 0.0;
    for (uint32_t i = 0; i < n; i++) {
        if (!keep[i]) continue;
        double x = (double)r[i] - m_r, y = (double)fl[i] - m_f;
        vr += x * x; v_f += y * y; cv += x * y;
    }
    vr /= cnt; v_f /= cnt; cv /= cnt;
    if (vr <= 1e-12 * (1.0 + m_r * m_r)) { *a = 0.0; *b = m_f; *r2 = 0.0; }
    else {
        *a = cv / vr; *b = m_f - *a * m_r;
        *r2 = v_f > 1e-9 ? cv * cv / (vr * v_f) : 0.0;
    }
    *vf = v_f;
    *mr = m_r;
    return cnt;
}

uint32_t gvfit_line(const float *r, const float *fl, uint32_t n, float *a, float *b, float *r2, float *sd, float *mr)
{
    *a = *b = *r2 = *sd = *mr = 0.0f;
    if (n < 2u || n > GVF_NP) return 0;
    for (uint32_t i = 0; i < n; i++) g_tmp[i] = r[i];
    float medr = kth(g_tmp, n, n / 2u);
    for (uint32_t i = 0; i < n; i++) g_tmp[i] = fabs_(r[i] - medr);
    float mad = kth(g_tmp, n, n / 2u);
    float p95 = kth(g_tmp, n, (n * 19u) / 20u);
    float rscale = 1.4826f * mad > p95 ? 1.4826f * mad : p95;
    float rmax = 10.0f * rscale + 1e-5f * fabs_(medr) + 1e-6f;
    for (uint32_t i = 0; i < n; i++) g_keep[i] = fabs_(r[i] - medr) <= rmax;
    double da = 0.0, db = 0.0, dr2 = 0.0, dvf = 0.0, dmr = 0.0;
    for (int it = 0; it < 4; it++) {
        if (fit_keep(r, fl, n, g_keep, &da, &db, &dr2, &dvf, &dmr) < 2.0) return 0;
        if (it == 3) break;
        uint32_t k = 0;
        for (uint32_t i = 0; i < n; i++) if (g_keep[i]) g_tmp[k++] = (float)dabs_((double)fl[i] - (da * r[i] + db));
        float med = kth(g_tmp, k, k / 2u);
        float thr = 3.0f * 1.4826f * med;
        if (thr < 1.0f) thr = 1.0f;
        for (uint32_t i = 0; i < n; i++)
            g_keep[i] = dabs_((double)fl[i] - (da * r[i] + db)) <= thr && fabs_(r[i] - medr) <= rmax;
    }
    uint32_t nin = 0;
    for (uint32_t i = 0; i < n; i++) nin += g_keep[i];
    *a = (float)da; *b = (float)db; *r2 = (float)dr2; *sd = sqrt_((float)dvf); *mr = (float)dmr;
    return nin;
}

static float g_r[2][GVF_NP], g_f[2][GVF_NP];

static int match1(float a_fit, float b_fit, float mr, float ah, float bh, float tol)
{
    if (ah == 0.0f) return 0;
    float q = a_fit / ah;
    return fabs_(q - 1.0f) <= tol && fabs_((a_fit - ah) * mr + (b_fit - bh)) <= GVF_PRED_TOL;
}

// the answer of the stored frames: index into h, GVF_NH = 'fit', -1 none
static int evaluate(gvfit_t *f)
{
    if (f->inf < GVF_MIN_FRAMES) return -1;
    uint32_t n = 0;
    for (uint32_t k = 0; k < f->stored; k++) {
        uint32_t fr = (f->head + GVF_FR - f->stored + k) % GVF_FR;   // oldest first
        for (uint32_t j = 0; j < f->n[fr]; j++) {
            const float *p = f->pt[fr][j];
            g_r[0][n] = p[0]; g_r[1][n] = p[1]; g_f[0][n] = p[2]; g_f[1][n] = p[3]; n++;
        }
    }
    f->npts = n;
    for (int ax = 0; ax < 2; ax++)
        f->nin[ax] = gvfit_line(g_r[ax], g_f[ax], n, &f->a[ax], &f->b[ax], &f->r2[ax], &f->sd[ax], &f->mr[ax]);
    f->detx = f->dety = 0;
    if (f->nin[0] < GVF_MIN_PTS) return -1;
    f->detx = f->r2[0] >= GVF_R2_MIN && f->sd[0] >= GVF_STD_MIN && f->nin[0] * 2u >= n;
    f->dety = f->r2[1] >= GVF_R2_MIN && f->sd[1] >= GVF_STD_MIN && f->nin[1] * 2u >= n;
    if (!f->detx || f->a[0] == 0.0f) return -1;
    if (f->a[1] == 0.0f) f->dety = 0;
    // x matches over every decode: an excluded one is not proposed, and not replaced by a 'fit' of the same numbers
    int mx[GVF_NH], nmx = 0;
    for (int i = 0; i < f->nh; i++)
        if (match1(f->a[0], f->b[0], f->mr[0], f->h[i].ax, f->h[i].bx, GVF_SLOPE_TOL)) mx[nmx++] = i;
#define GVF_OK(i) (!(f->excl & (1u << (i))))
    if (f->dety) {
        int strict = 0;
        for (int k = 0; k < nmx; k++)
            if (match1(f->a[1], f->b[1], f->mr[1], f->h[mx[k]].ay, f->h[mx[k]].by, GVF_SLOPE_TOL)) {
                strict = 1;
                if (GVF_OK(mx[k])) return mx[k];
            }
        if (strict) return -1;
        int one = -1, nl = 0;   // a looser y: only one x match
        for (int k = 0; k < nmx; k++)
            if (match1(f->a[1], f->b[1], f->mr[1], f->h[mx[k]].ay, f->h[mx[k]].by, GVF_SLOPE_TOL_Y)) { one = mx[k]; nl++; }
        if (nl == 1) return GVF_OK(one) ? one : -1;
#if GVF_FREE_FIT
        if ((f->excl & (1u << GVF_FIT_BIT)) || f->r2[0] < GVF_FIT_R2 || f->r2[1] < GVF_FIT_R2 || f->nin[1] < GVF_MIN_PTS)
            return -1;
        dec_set(&f->fit, f->a[0], f->a[1], f->b[0], f->b[1], "fit");
        return GVF_NH;
#else
        return -1;   // no named decode near: the walk goes on (a free 'fit' is off, review R-GC1)
#endif
    }
    return nmx == 1 && GVF_OK(mx[0]) ? mx[0] : -1;   // y not determined: only a unique x match
#undef GVF_OK
}

int gvfit_add(gvfit_t *f, const float *st, gvw_dec_t *out)
{
    f->frames++;
    uint64_t m;
    uint32_t nu = gvfit_usable(st, &m);
    if (nu < GVF_MIN_CELLS) return 0;
    f->inf++;
    uint32_t fr = f->head % GVF_FR, k = 0;
    for (uint32_t j = 0; j < GVF_CELLS; j++) {
        if (!(m >> j & 1u)) continue;
        const float *p = st + GVF_B1 + 4u * j;
        f->pt[fr][k][0] = p[2]; f->pt[fr][k][1] = p[3]; f->pt[fr][k][2] = p[0]; f->pt[fr][k][3] = p[1];
        k++;
    }
    f->n[fr] = (uint8_t)k;
    f->head = (f->head + 1u) % GVF_FR;
    if (f->stored < GVF_FR) f->stored++;
    if (f->decided) return 0;
    int d = evaluate(f);
    if (d >= 0 && d == f->last) f->stable++;
    else f->stable = d >= 0 ? 1 : 0;
    f->last = d;
    if (d < 0 || f->stable < (d == GVF_NH ? GVF_STABLE_FIT : GVF_STABLE)) return 0;
    f->decided = 1;
    if (out) *out = d == GVF_NH ? f->fit : f->h[d];
    return 1;
}

int gvfit_same(const gvw_dec_t *a, const gvw_dec_t *b)
{
    const float x[4] = { a->ax, a->ay, a->bx, a->by }, y[4] = { b->ax, b->ay, b->bx, b->by };
    for (int i = 0; i < 4; i++) {
        float m = fabs_(x[i]) > fabs_(y[i]) ? fabs_(x[i]) : fabs_(y[i]);
        if (fabs_(x[i] - y[i]) > 1e-3f * m + 1e-6f) return 0;
    }
    return 1;
}

void gvfit_exclude(gvfit_t *f, const gvw_dec_t *d)
{
    int hit = 0;
    for (int i = 0; i < f->nh; i++) if (gvfit_same(&f->h[i], d)) { f->excl |= 1u << i; hit = 1; }
    if (!hit && !strcmp(d->name, "fit")) f->excl |= 1u << GVF_FIT_BIT;
    f->decided = 0; f->last = -1; f->stable = 0;
}

int gvfit_order(const gvw_dec_t *h, int n, int cur, const gvw_dec_t *d, gvw_dec_t *out, int max)
{
    int k = 0;
    if (cur < 0) cur = 0;
    if (cur > n) cur = n;
    for (int i = 0; i < cur && k < max; i++) out[k++] = h[i];   // tried already: indices stay
    if (k < max) out[k++] = *d;
    for (int i = cur; i < n && k < max; i++)
        if (!gvfit_same(&h[i], d)) out[k++] = h[i];
    return k;
}
