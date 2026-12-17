// Freeze diagnostics: time spent inside the raw submit calls (sceGnmSubmitAndFlipCommandBuffers*, sceVideoOutSubmitFlip)
// and the plugin's own hook time, as 8-bucket histograms of one 10 s window, plus the stall counter (2 s steps).
// No lock, no syscall, no allocation: relaxed atomics only. Compiled into main.c and, unchanged, into the host tests
// (tools/tests/test_rawsub.py).
#pragma once
#include <stdint.h>

// Buckets (ms): <0.25 <1 <2 <4 <8 <16 <50 >=50
#define RS_NB 8
#define RS_SLOW_US 500000u   // a sample this long is latched and logged at once (RAWSUB SLOW)

typedef struct { uint32_t hist[8], n, max_t; } rawsub_t;   // max_t in us

static inline uint32_t rawsub_bucket(uint32_t us)
{
    static const uint32_t edge[RS_NB - 1] = { 250u, 1000u, 2000u, 4000u, 8000u, 16000u, 50000u };
    uint32_t b = 0;
    while (b < RS_NB - 1 && us >= edge[b]) b++;
    return b;
}

static inline uint32_t rawsub_us(uint64_t dt_ticks, uint64_t freq)
{
    if (!freq) return 0u;
    uint64_t us = dt_ticks * 1000000ull / freq;
    return us > 0xFFFFFFFFull ? 0xFFFFFFFFu : (uint32_t)us;
}

// One sample (ticks of the process time counter). Returns its length in us.
static inline uint32_t rawsub_note(rawsub_t *r, uint64_t dt_ticks, uint64_t freq)
{
    uint32_t us = rawsub_us(dt_ticks, freq);
    __atomic_fetch_add(&r->hist[rawsub_bucket(us)], 1u, __ATOMIC_RELAXED);
    __atomic_fetch_add(&r->n, 1u, __ATOMIC_RELAXED);
    if (us > __atomic_load_n(&r->max_t, __ATOMIC_RELAXED)) __atomic_store_n(&r->max_t, us, __ATOMIC_RELAXED);   // racy on purpose
    return us;
}

// Take the window (io thread): copy out and reset every field.
static inline void rawsub_take(rawsub_t *r, rawsub_t *out)
{
    for (int i = 0; i < RS_NB; i++) out->hist[i] = __atomic_exchange_n(&r->hist[i], 0u, __ATOMIC_RELAXED);
    out->n = __atomic_exchange_n(&r->n, 0u, __ATOMIC_RELAXED);
    out->max_t = __atomic_exchange_n(&r->max_t, 0u, __ATOMIC_RELAXED);
}

// Stall detector: one step per 2 s window.
typedef struct { uint32_t last_flips, win_cnt; } stall_t;
#define STALL_NONE 0
#define STALL_SNAP 1        // 2 s and 5 s without a flip
#define STALL_RECOVERED 2   // flips moved again after >= 2 windows

// *win is the number of windows without a flip (for STALL_RECOVERED: the number before the reset).
static inline int stall_tick(stall_t *s, uint32_t cur_flips, uint32_t *win)
{
    if (cur_flips > 0 && cur_flips == s->last_flips) {
        s->win_cnt++;
        *win = s->win_cnt;
        return (s->win_cnt == 2 || s->win_cnt == 5) ? STALL_SNAP : STALL_NONE;
    }
    int r = STALL_NONE;
    *win = s->win_cnt;
    if (s->win_cnt >= 2) r = STALL_RECOVERED;
    s->win_cnt = 0;
    s->last_flips = cur_flips;
    return r;
}
