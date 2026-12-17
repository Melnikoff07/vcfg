// libFuzzer harness: pm4_walk_entry (plugin/source/pm4scan.c; built again against classic/source for the classic copy).
// Input layout: [0] mode bits (b0 FULL, b1 TRACK, b2 clock on, b3 trk_on, b4 second entry, b5 call_begin between)
//               [1] budget selector  [2..3] arena size A (LE, clamped)  [4..4+A) IB arena  rest = DCB dwords.
// Memory model: the DCB is an exact-size heap block (ASan redzone). IB / descriptor-table targets must lie in a fixed
// arena mapped at ARENA_END - A (ending at a guard page), so a packet decoded to the arena base 0x1001_0000_0000
// region is dereferenced for real. f->readable() answers 1 only for ranges inside the DCB or the arena, so any
// read the scanner does outside what it checked faults (ASan heap-overflow / guard-page SEGV).
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include "pm4scan.h"

#define ARENA_BASE ((uintptr_t)0x100100000000ull)
#define ARENA_MAX  0x10000u
static uintptr_t g_a0, g_a1, g_d0, g_d1;
static uint64_t g_clk;

static int readable(const void *p, size_t n, void *u)
{
    (void)u;
    uintptr_t a = (uintptr_t)p;
    if (a + n < a) return 0;
    if (a >= g_a0 && a + n <= g_a1) return 1;
    if (a >= g_d0 && a + n <= g_d1) return 1;
    return 0;
}
static uint64_t clk(void *u) { (void)u; return g_clk += 37; }

static pm4_frame_t F;

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
    static int init;
    if (!init) {
        void *m = mmap((void *)ARENA_BASE, ARENA_MAX + 4096, PROT_READ | PROT_WRITE,
                       MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
        if (m != (void *)ARENA_BASE) abort();
        mprotect((void *)(ARENA_BASE + ARENA_MAX), 4096, PROT_NONE);   // guard page right after the arena
        init = 1;
    }
    if (size < 4) return 0;
    uint8_t mode = data[0], bud = data[1];
    size_t A = (size_t)data[2] | ((size_t)data[3] << 8);
    A &= ~(size_t)3;
    data += 4; size -= 4;
    if (A > size) A = size & ~(size_t)3;
    if (A > ARENA_MAX) A = ARENA_MAX;
    g_a0 = ARENA_BASE + ARENA_MAX - A; g_a1 = ARENA_BASE + ARENA_MAX;
    if (A) memcpy((void *)g_a0, data, A);
    data += A; size -= A;
    size_t ndw = size / 4;
    uint32_t *dcb = NULL;
    if (ndw) {
        dcb = (uint32_t *)malloc(ndw * 4);
        if (!dcb) return 0;
        memcpy(dcb, data, ndw * 4);
    }
    g_d0 = (uintptr_t)dcb; g_d1 = g_d0 + ndw * 4;

    memset(&F, 0, sizeof(F));
    F.mode = ((mode & 1) ? PM4_FULL : 0) | ((mode & 2) ? PM4_TRACK : 0);
    F.readable = readable;
    F.clock = (mode & 4) ? clk : NULL;
    F.budget_us = (uint32_t)bud * 50u;
    F.max_dwords = 1u << 20;
    F.trk_on = (mode >> 3) & 1;
    F.trk_ordinal = bud & 3;
    F.ndisplay = 1; F.display[0] = ARENA_BASE;
    pm4_frame_begin(&F);
    pm4_call_begin(&F);
    int rc = pm4_walk_entry(&F, dcb, (uint32_t)ndw, 0);
    if ((mode & 0x20)) pm4_call_begin(&F);
    if ((mode & 0x10)) rc = pm4_walk_entry(&F, dcb, (uint32_t)ndw, 1);
    (void)rc;
    pm4_rank(&F, 1920, 1080);
    free(dcb);
    return 0;
}
