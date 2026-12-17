/* Frame thumbnail (dev builds only, #if VCFG_DEV_REMOTE): a 64x36 point-sampled luma grid of a display buffer, so a
 * test run can tell menu / gameplay / frozen frame from probe.log (THUMB lines) and /data/bb_probe/thumb.pgm.
 *
 * The buffer may be tiled (alt_tile on Neo). Fixed sample addresses of a tiled surface still hit the same texels every
 * frame, so the grid is a scrambled picture but a stable motion signal: equal frames give motion 0, a changing picture
 * gives motion > 0. The pixel order is assumed 8888 with R in bits 16..23 (a B/R swap only shifts the luma weights).
 * Pure functions, no allocation, no file IO; the caller guarantees the buffer is mapped for pitch * h * 4 bytes.
 */
#pragma once
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE

#include <stdint.h>
#include <stddef.h>

#define THUMB_W 64u
#define THUMB_H 36u
#define THUMB_N (THUMB_W * THUMB_H)

static inline uint8_t thumb_luma8888(uint32_t p)
{
    uint32_t r = (p >> 16) & 255u, g = (p >> 8) & 255u, b = p & 255u;
    return (uint8_t)((r * 77u + g * 150u + b * 29u) >> 8);
}

/* Fill out[THUMB_N] from buf (w x h pixels, pitch in pixels). Returns 0 and touches nothing when buf is NULL, w or h is
 * 0, or pitch < w. Sample (i, j) reads pixel (i * w / 64, j * h / 36): always inside w x h, so inside pitch * h * 4. */
static int thumb_sample(const volatile uint32_t *buf, uint32_t w, uint32_t h, uint32_t pitch, uint8_t *out)
{
    if (!buf || !out || !w || !h || pitch < w) return 0;
    for (uint32_t j = 0; j < THUMB_H; j++) {
        size_t row = (size_t)((uint64_t)j * h / THUMB_H) * pitch;
        for (uint32_t i = 0; i < THUMB_W; i++)
            out[j * THUMB_W + i] = thumb_luma8888(buf[row + (size_t)((uint64_t)i * w / THUMB_W)]);
    }
    return 1;
}

static uint32_t thumb_mean(const uint8_t *t)
{
    uint32_t s = 0;
    for (uint32_t i = 0; i < THUMB_N; i++) s += t[i];
    return s / THUMB_N;
}

/* Mean absolute difference x100 (0..25500). */
static uint32_t thumb_motion_x100(const uint8_t *a, const uint8_t *b)
{
    uint32_t s = 0;
    for (uint32_t i = 0; i < THUMB_N; i++) s += a[i] > b[i] ? (uint32_t)(a[i] - b[i]) : (uint32_t)(b[i] - a[i]);
    return (s * 100u) / THUMB_N;
}

#endif
