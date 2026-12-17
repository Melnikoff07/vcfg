// LOOP line (SLOW13323): which wait sets the game's frame period when FG is on and the canvas is cheap.
// No console API here: compiled into main.c and, unchanged, into tools/tests/test_loop_probe.py.
//
// Per canvas frame k the plugin knows three CPU times (process time, us):
//   S_k  the game's SubmitAndFlip that carried canvas k (game thread, canvas build)
//   E_k  canvas k seen finished on the GPU (monitor thread polls the canvas label, ~0.5 ms steps)
//   M_k  the generated frame of k on screen (monitor thread, flip status)
// and G_k = E_k - canvas GPU time (the game's own GPU work of frame k done). For the next frame the candidates are
//   S_{k+1} - M_k   the game waits on the CPU until its old buffer leaves the screen (our mid frees it)
//   S_{k+1} - G_k   the game waits on the CPU for its own GPU work of the previous frame
//   G_{k+1} - M_k   the game's GPU work waits (GPU-side) for that buffer, then renders
// The one with the smallest spread is the dependency; its average + canvas + (M - E) is the frame period. The share
// of frames submitted before M_k tells a CPU wait (never before) from a GPU-side one (mostly before).
#pragma once
#include <stdint.h>
#include <stdio.h>

#define LP_Q 8u   // frames between canvas done and their mid on screen (normally 1)

typedef struct { uint64_t n, sum, sq; } lp_acc_t;   // samples in us, signed values offset by LP_OFS
#define LP_OFS 1000000ll

typedef struct {
    // canvas frames done, waiting for their mid on screen
    uint64_t qs[LP_Q], qe[LP_Q], qg[LP_Q];
    uint32_t qr, qw;
    // previous frame shown (k)
    uint64_t pm, pe, pg;
    int have_prev;
    lp_acc_t sm, sg, gm, em, per;
    uint32_t before, frames, drops;
} lp_t;

static inline void lp_add(lp_acc_t *a, int64_t v_us)
{
    if (v_us < -LP_OFS) v_us = -LP_OFS;
    if (v_us > LP_OFS) v_us = LP_OFS;
    a->n++; a->sum += (uint64_t)(v_us + LP_OFS); a->sq += (uint64_t)((v_us * v_us) / 16);   // sq in us^2 / 16
}
static inline double lp_avg_ms(const lp_acc_t *a)
{
    return a->n ? ((double)a->sum / (double)a->n - (double)LP_OFS) / 1000.0 : 0.0;
}
// standard deviation in ms (variance from sum of squares; no libm: Newton on the double)
static inline double lp_sd_ms(const lp_acc_t *a)
{
    if (a->n < 2) return 0.0;
    double m = (double)a->sum / (double)a->n - (double)LP_OFS;
    double v = (double)a->sq * 16.0 / (double)a->n - m * m;
    if (v <= 0.0) return 0.0;
    double x = v > 1.0 ? v : 1.0;
    for (int i = 0; i < 40; i++) x = 0.5 * (x + v / x);
    return x / 1000.0;
}

// canvas frame done: s = its submit, e = seen done, canvas_us = its GPU time (window average is enough)
static inline void lp_on_done(lp_t *p, uint64_t s, uint64_t e, uint32_t canvas_us)
{
    if (p->qw - p->qr >= LP_Q) { p->qr = p->qw; p->have_prev = 0; p->drops++; }   // lost track: start over
    uint32_t i = p->qw++ % LP_Q;
    p->qs[i] = s; p->qe[i] = e; p->qg[i] = e > canvas_us ? e - canvas_us : e;
}

// a generated frame came on screen at m: it belongs to the oldest done canvas frame
static inline void lp_on_mid(lp_t *p, uint64_t m)
{
    if (p->qw == p->qr) { p->have_prev = 0; return; }   // a mid we did not see finish (copy, first frames)
    uint32_t i = p->qr++ % LP_Q;
    uint64_t s = p->qs[i], e = p->qe[i], g = p->qg[i];
    if (m + 2000u < e || m > e + 200000u) { p->have_prev = 0; p->drops++; return; }   // e is seen up to a poll late
    if (p->have_prev && s + 200000u > p->pm && s < p->pm + 200000u) {   // the next frame, not one after a gap
        p->frames++;
        if (s < p->pm) p->before++;
        lp_add(&p->sm, (int64_t)s - (int64_t)p->pm);
        lp_add(&p->sg, (int64_t)s - (int64_t)p->pg);
        lp_add(&p->gm, (int64_t)g - (int64_t)p->pm);
        lp_add(&p->em, m > e ? (int64_t)(m - e) : 0);
        lp_add(&p->per, (int64_t)m - (int64_t)p->pm);
    }
    p->pm = m; p->pe = e; p->pg = g; p->have_prev = 1;
}

static inline void lp_window_reset(lp_t *p)
{
    lp_acc_t z = { 0, 0, 0 };
    p->sm = p->sg = p->gm = p->em = p->per = z;
    p->before = p->frames = p->drops = 0;
}

// "LOOP" line body (fits the 384-byte log buffer)
static inline int lp_format(char *buf, unsigned n, const lp_t *p, uint32_t canvas_us)
{
    return snprintf(buf, n,
        "LOOP game frame wait (%u frames, %u lost): submit before its buffer left the screen %u | wait on mid shown: "
        "submit %+.1f sd %.1f, game GPU done %+.1f sd %.1f | wait on own GPU: submit %+.1f sd %.1f | canvas %.1f, "
        "done->mid shown %.1f sd %.1f | mid period %.1f sd %.1f ms\n",
        p->frames, p->drops, p->before, lp_avg_ms(&p->sm), lp_sd_ms(&p->sm), lp_avg_ms(&p->gm), lp_sd_ms(&p->gm),
        lp_avg_ms(&p->sg), lp_sd_ms(&p->sg), canvas_us / 1000.0, lp_avg_ms(&p->em), lp_sd_ms(&p->em),
        lp_avg_ms(&p->per), lp_sd_ms(&p->per));
}
