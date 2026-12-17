// gvfit: the units of an unconfirmed gv_wide velocity target from a regression instead of trying the decodes one by
// one. Per axis  own flow = a * raw + b  over the 64 check cells of gmv_stats (gmv_resolve writes, in the shadow, the
// cell's own flow B -> A, the raw value of the target at the B point of that flow and |A(x + own fA) - B(x + own fB)|
// next to the photometric check), robust least squares over the last GVF_FR informative frames; the fit is snapped to
// the nearest usual encoding (the walk list of gvw_hyps + display px x 2 / x 0.5); a free 'fit' (the fitted numbers)
// is compiled out (GVF_FREE_FIT 0, review R-GC1). It only ORDERS the decodes: the snapped decode goes to the canvas check
// next (30 good checks, the same trust rules), the walk continues after it if it fails.
// Pure C (no PS4 calls): runs in the plugin's IO thread and on a PC in tools/tests/test_gvfit.py.
// Offline proof and thresholds: REPORT_GVCAL.txt; Python reference tools/gvcal_offline/gvfit_ref.py.
#pragma once
#include <stdint.h>
#include "gvwide.h"

#define GVF_CELLS 64u
#define GVF_FR    32u      // informative frames kept (ring)
#define GVF_NH    12       // snap candidates (FLOAT: 6 walk decodes + 4 px scales)
// gmv_stats layout (floats): block 0 {ev, e0, mag, m} x 64 (canvas_mv_check), block 1 {own fx, own fy, raw x, raw y}
// x 64 at GVF_B1, block 2 {eown, 0, 0, 0} x 64 at GVF_B2
#define GVF_B1    256u
#define GVF_B2    512u
#define GVF_STATS_FLOATS 768u

typedef struct {
    float pt[GVF_FR][GVF_CELLS][4];   // raw x, raw y, own fx, own fy of the usable cells
    uint8_t n[GVF_FR];
    uint32_t head, stored;
    uint32_t frames, inf;             // frames seen, informative frames (>= GVF_MIN_CELLS usable cells)
    gvw_dec_t h[GVF_NH]; int nh; int listed[GVF_NH];
    uint32_t excl;                    // decodes not proposed again (bit i: h[i], bit 31: 'fit')
    int last, stable, decided;        // last answer (-1 none, GVF_NH = fit), repeats, a decision was returned
    gvw_dec_t fit;                    // the 'fit' decode of the last evaluation
    // last evaluation (log)
    float a[2], b[2], r2[2], sd[2], mr[2];
    uint32_t nin[2], npts;
    int detx, dety;
} gvfit_t;

// num: 7 FLOAT, 1 SNORM, 0 UNORM (pm4 number type of the target); dw, dh: display size
void gvfit_init(gvfit_t *f, uint32_t num, uint32_t dw, uint32_t dh);
// usable cells of one gmv_stats frame (bit i = cell i); returns their number
uint32_t gvfit_usable(const float *st, uint64_t *mask);
// why the cells of one gmv_stats frame are (not) usable, the same tests in the same order as gvfit_usable (log only,
// f1x): c[0] not finite, c[1] |own flow| > 160 px or |raw| > 1e6, c[2] still (e0 < 0.02), c[3] the own flow does not
// explain the cell (eown > 0.5 e0), c[4] usable; adds to c
void gvfit_why(const float *st, uint32_t c[5]);
// one frame of gmv_stats (GVF_STATS_FLOATS floats). 1 = a new decision in *out (once; again only after
// gvfit_exclude), 0 = none
int gvfit_add(gvfit_t *f, const float *st, gvw_dec_t *out);
// the canvas check failed this decode: never proposed again, a later evaluation may decide another one
void gvfit_exclude(gvfit_t *f, const gvw_dec_t *d);
// robust per-axis fit (exposed for the tests): flow = a raw + b over n points; returns inliers
uint32_t gvfit_line(const float *r, const float *fl, uint32_t n, float *a, float *b, float *r2, float *sd, float *mr);
// order of decodes: h[0..n) of gvw_hyps, the current index cur, a decode d from the fit: writes the new list to out
// (at most max) with d at index cur, then the rest in their order without d (its listed twin), returns the count
int gvfit_order(const gvw_dec_t *h, int n, int cur, const gvw_dec_t *d, gvw_dec_t *out, int max);
// 1 = the same decode (all four numbers within 0.1 %)
int gvfit_same(const gvw_dec_t *a, const gvw_dec_t *b);
