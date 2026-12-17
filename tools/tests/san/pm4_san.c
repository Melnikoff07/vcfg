// ASan+UBSan host harness for pm4_walk_entry (plugin/source/pm4scan.c; with -DPM4_CLASSIC against classic/source).
// Deterministic: structured frames, edge-case packets, then a seeded random packet fuzz loop (no libFuzzer needed).
// The arena sits below 2^40 (the plugin walker ignores table pointers above it; ASan's shadow gap leaves 0x20000000 free).
// Memory model: the DCB is an exact-size heap block (ASan redzone). IB and descriptor-table targets live in an arena
// that ends at a PROT_NONE guard page; readable() answers 1 only inside the DCB or the arena, so any read outside what
// the scanner checked faults (heap-overflow report / guard-page SEGV under ASan).
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include "pm4scan.h"

#define ARENA_BASE ((uintptr_t)0x20000000ull)
#define ARENA_SZ   0x20000u
static uintptr_t g_a0, g_a1, g_d0, g_d1;
static uint64_t g_clk;
static uint32_t g_rng = 0x1234567u;
static uint32_t rnd(void) { g_rng ^= g_rng << 13; g_rng ^= g_rng >> 17; g_rng ^= g_rng << 5; return g_rng; }

static int readable(const void *p, size_t n, void *u)
{
    (void)u;
    uintptr_t a = (uintptr_t)p;
    if (a + n < a) return 0;
    if (a >= g_a0 && a + n <= g_a1) return 1;
    if (a >= g_d0 && a + n <= g_d1) return 1;
    return 0;
}
static uint64_t clk(void *u) { (void)u; return g_clk += 3; }
#ifdef PM4_CLASSIC
static uintptr_t region_end(const void *p, void *u)
{
    (void)u;
    uintptr_t a = (uintptr_t)p;
    if (a >= g_a0 && a < g_a1) return g_a1;
    if (a >= g_d0 && a < g_d1) return g_d1;
    return 0;
}
#endif

// ---- packet builders ----
#define T3(op, n) ((3u << 30) | ((((uint32_t)(n)) - 2u) << 16) | ((uint32_t)(op) << 8))
enum { OP_NOP = 0x10, OP_CLEAR_STATE = 0x12, OP_DISPATCH = 0x15, OP_DRAW_IDX2 = 0x27, OP_CTXCTL = 0x28, OP_DRAW_AUTO = 0x2D,
       OP_DRAW_OFF2 = 0x35, OP_IB = 0x3F, OP_EVENT = 0x46, OP_DMA = 0x50, OP_LOAD_CTX = 0x61, OP_SET_CTX = 0x69,
       OP_SET_SH = 0x76, OP_IB_CONST = 0x33, OP_WRITE_DATA = 0x37, OP_COPY_DATA = 0x40 };
static const uint8_t k_ops[] = { 0x10, 0x12, 0x15, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x35, 0x33, 0x37, 0x3F, 0x40, 0x46, 0x50,
                                 0x58, 0x5C, 0x61, 0x62, 0x63, 0x69, 0x76, 0x79, 0x77, 0x68, 0x3C, 0x3D, 0x49, 0x4B, 0x1C };

typedef struct { uint32_t *p; uint32_t n, cap; } buf_t;
static void put(buf_t *b, uint32_t v) { if (b->n < b->cap) b->p[b->n++] = v; }
static void setctx(buf_t *b, uint32_t reg, const uint32_t *v, uint32_t n)
{ put(b, T3(OP_SET_CTX, n + 2)); put(b, reg); for (uint32_t i = 0; i < n; i++) put(b, v[i]); }
static void setsh(buf_t *b, uint32_t reg, const uint32_t *v, uint32_t n)
{ put(b, T3(OP_SET_SH, n + 2)); put(b, reg); for (uint32_t i = 0; i < n; i++) put(b, v[i]); }
static void set1(buf_t *b, uint32_t reg, uint32_t v) { setctx(b, reg, &v, 1); }
static void draw(buf_t *b) { put(b, T3(OP_DRAW_AUTO, 3)); put(b, 3); put(b, 2); }
static void rt_setup(buf_t *b, uint32_t n, uint64_t addr, uint32_t w, uint32_t h)
{
    uint32_t r = CTX_CB_COLOR0_BASE + CB_STRIDE * n;
    set1(b, r + CB_BASE, (uint32_t)(addr >> 8));
    set1(b, r + CB_PITCH, (w / 8u) - 1u);
    set1(b, r + CB_SLICE, (w * h / 64u) - 1u);
    set1(b, r + CB_INFO, (0xAu << 2) | (7u << 0) | (1u << 8));
    set1(b, r + CB_ATTRIB, 0x4u << 0);
    set1(b, CTX_CB_COLOR_CONTROL, 1u << 4);
    set1(b, CTX_CB_SHADER_MASK, 0xFu << (4u * n));
    set1(b, CTX_CB_TARGET_MASK, 0xFu << (4u * n));
    set1(b, CTX_PA_SC_WINDOW_SCISSOR_BR, (h << 16) | w);
    set1(b, CTX_PA_SC_SCREEN_SCISSOR_BR, (h << 16) | w);
}
static void z_setup(buf_t *b, uint64_t addr, uint32_t w, uint32_t h)
{
    set1(b, CTX_DB_Z_INFO, 3u | (1u << 20));
    set1(b, CTX_DB_DEPTH_CONTROL, 2u | 4u | (6u << 4));
    set1(b, CTX_DB_Z_WRITE_BASE, (uint32_t)(addr >> 8));
    set1(b, CTX_DB_Z_READ_BASE, (uint32_t)(addr >> 8));
    set1(b, CTX_DB_DEPTH_SIZE, ((w / 8u - 1u) & 0x7FFu) | (((h / 8u - 1u) & 0x7FFu) << 11));
}
static void tsharp(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h, uint32_t tile)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8); t[1] = (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14); t[3] = (tile << 20) | (9u << 28); t[4] = (w - 1u) << 13;
}
static void ib_call(buf_t *b, uint64_t addr, uint32_t dw)
{ put(b, T3(OP_IB, 4)); put(b, (uint32_t)addr); put(b, (uint32_t)(addr >> 32)); put(b, dw); }

static pm4_frame_t F, ACC;
static uint32_t g_total;
static uint64_t c_ibs, c_tab, c_draw, c_rt, c_abort, c_disp;

static void cfg(pm4_frame_t *f, uint32_t mode, int clock_on, uint32_t budget)
{
    memset(f, 0, sizeof(*f));
    f->mode = mode;
    f->readable = readable;
    f->clock = clock_on ? clk : NULL;
    f->budget_us = budget;
    f->max_dwords = 1u << 20;
    f->ndisplay = 1; f->display[0] = ARENA_BASE;
    f->trk_on = (mode & PM4_TRACK) ? 1 : 0; f->trk_ordinal = 0;
#ifdef PM4_CLASSIC
    f->readable_fresh = readable; f->region_end = region_end;
    f->cam_on = 1;
#endif
}

// one run: dcb (n dwords, exact heap block) and arena content (A bytes, at the end of the arena)
static int run(const uint32_t *dcb_src, uint32_t ndw, const uint32_t *ar, uint32_t adw, uint32_t mode, int second, int clock_on, uint32_t budget)
{
    uint32_t *dcb = NULL;
    if (ndw) { dcb = (uint32_t *)malloc((size_t)ndw * 4); memcpy(dcb, dcb_src, (size_t)ndw * 4); }
    if (adw > ARENA_SZ / 4) adw = ARENA_SZ / 4;
    g_a0 = ARENA_BASE + ARENA_SZ - adw * 4u; g_a1 = ARENA_BASE + ARENA_SZ;
    if (adw) memcpy((void *)g_a0, ar, (size_t)adw * 4);
    g_d0 = (uintptr_t)dcb; g_d1 = g_d0 + (uintptr_t)ndw * 4;
    cfg(&F, mode, clock_on, budget);
    pm4_frame_begin(&F);
    pm4_call_begin(&F);
    int rc = pm4_walk_entry(&F, dcb, ndw, 0);
    if (second) { pm4_call_begin(&F); rc = pm4_walk_entry(&F, dcb, ndw, 1); }
    pm4_rank(&F, 1920, 1080);
    c_ibs += F.ibs; c_tab += F.tables_read; c_draw += F.draws; c_rt += F.nrt; c_abort += F.abort != 0; c_disp += F.dispatches;
#ifdef PM4_CLASSIC
    pm4_taa_finalize(&F);
    uint32_t ibs, dr;
    (void)pm4_top_count(dcb, ndw, &ibs, &dr);
    (void)pm4_sync(dcb, ndw, 0, 4096, 2);
    (void)pm4_sync(dcb, ndw, ndw ? ndw - 1 : 0, 4096, 3);
    (void)pm4_sync(dcb, ndw, ndw + 5, 16, 1);
#endif
    free(dcb);
    g_total++;
    return rc;
}

static uint32_t A[ARENA_SZ / 4];
static uint32_t D[8192];

static void case_structured(void)
{
    // realistic frames: MRT + depth passes, IB call, descriptor tables (T# of an earlier target, nested pointer), DMA,
    // dispatch, marker NOP. The arena image is [IB][table 128 dw] and ends at the guard page.
    for (int variant = 0; variant < 16; variant++) {
        buf_t d = { D, 0, 8192 }, ib = { A, 0, 4096 };
        uint64_t t0 = 0x2000000ull + (uint64_t)variant * 0x100000ull;
        rt_setup(&ib, 0, t0, 1920, 1080); z_setup(&ib, 0x6000000ull, 1920, 1080);
        draw(&ib); draw(&ib);
        rt_setup(&ib, 1, 0x4000000ull, 960, 540);
        draw(&ib);
        uint32_t ibdw = ib.n, tdw = 128;
        uint32_t *img = (uint32_t *)calloc(ibdw + tdw, 4);
        memcpy(img, A, (size_t)ibdw * 4);
        uint64_t iva = ARENA_BASE + ARENA_SZ - (uint64_t)(ibdw + tdw) * 4u, tva = iva + (uint64_t)ibdw * 4u;
        tsharp(img + ibdw, t0, 10, 0, 1920, 1080, 4);
        tsharp(img + ibdw + 8, 0x4000000ull, 10, 0, 960, 540, 4);
        tsharp(img + ibdw + 16, 0x6000000ull, 4, 7, 1920, 1080, 3);
        if (variant & 8) { img[ibdw + 24] = (uint32_t)iva; img[ibdw + 25] = 0; }   // nested pointer (EUD)
        // DCB
        rt_setup(&d, 0, t0, 1920, 1080);
        draw(&d);
        uint32_t ud[2] = { (uint32_t)tva, (uint32_t)(tva >> 32) };
        setsh(&d, SH_USER_DATA_PS_0, ud, 2);
        setsh(&d, SH_USER_DATA_VS_0, ud, 2);
        setsh(&d, SH_COMPUTE_USER_DATA_0, ud, 2);
        draw(&d);
        if (variant & 1) { put(&d, T3(OP_DISPATCH, 5)); put(&d, 8); put(&d, 8); put(&d, 1); put(&d, 1); }
        if (variant & 2) { put(&d, T3(OP_DMA, 7)); for (int i = 0; i < 6; i++) put(&d, i ? 0x2000000u : 0u); }
        if (variant & 4) { put(&d, T3(OP_NOP, 4)); put(&d, 0x68750000u); put(&d, 0x414243u); put(&d, 0); }
        put(&d, T3(OP_CTXCTL, 3)); put(&d, 0x80000000u); put(&d, 0x80000000u);
        put(&d, T3(OP_CLEAR_STATE, 2)); put(&d, 0);
        ib_call(&d, iva, ibdw);
        rt_setup(&d, 0, t0, 1920, 1080);
        draw(&d);
        run(D, d.n, img, ibdw + tdw, PM4_FULL, variant & 1, variant & 2, 1000);
        run(D, d.n, img, ibdw + tdw, PM4_FULL | PM4_TRACK, 0, 1, 100000);
        run(D, d.n, img, ibdw + tdw, PM4_FULL | PM4_TRACK, 1, 1, 0);
        free(img);
    }
}

static void case_edges(void)
{
    uint32_t d[64];
    // empty, 1 dword of every packet type at the very end
    run(D, 0, NULL, 0, PM4_FULL, 0, 0, 0);
    for (uint32_t t = 0; t < 4; t++)
        for (uint32_t op = 0; op < 256; op += 5) {
            uint32_t h = (t << 30) | (op << 8) | (t == 3 ? 0 : 0x3FFFu << 16);
            run(&h, 1, NULL, 0, PM4_FULL, 0, 0, 0);
            h = (t << 30) | (op << 8) | (0x3FFFu << 16);
            run(&h, 1, NULL, 0, PM4_FULL | PM4_TRACK, 0, 0, 0);
        }
    // truncated packets: header claims n dwords, buffer has fewer (every opcode in the list, every size mismatch)
    for (unsigned oi = 0; oi < sizeof(k_ops); oi++)
        for (uint32_t claim = 2; claim < 40; claim += 3)
            for (uint32_t have = 1; have < claim && have < 8; have++) {
                d[0] = T3(k_ops[oi], claim);
                for (uint32_t i = 1; i < have; i++) d[i] = 0xFFFFFFFFu;
                run(d, have, NULL, 0, PM4_FULL, 0, 0, 0);
                for (uint32_t i = 1; i < have; i++) d[i] = 0;
                run(d, have, NULL, 0, PM4_FULL | PM4_TRACK, 1, 1, 50);
            }
    // huge counts at the buffer end, count field extremes
    static const uint32_t cnts[] = { 0, 1, 2, 0xFF, 0x3FFE, 0x3FFF };
    for (unsigned oi = 0; oi < sizeof(k_ops); oi++)
        for (unsigned ci = 0; ci < 6; ci++) {
            d[0] = (3u << 30) | (cnts[ci] << 16) | ((uint32_t)k_ops[oi] << 8);
            for (int i = 1; i < 16; i++) d[i] = 0x7FFFFFFFu * (uint32_t)i;
            run(d, 16, NULL, 0, PM4_FULL, 0, 0, 0);
            run(d, 3, NULL, 0, PM4_FULL | PM4_TRACK, 0, 0, 0);
        }
    // SET_*_REG with offsets at / past the end of the shadow (0x400 dwords), reg + count overflow
    static const uint32_t regs[] = { 0, 0x3FF, 0x400, 0x401, 0xFFFF, 0xFFFFFFFFu, 0x3FE };
    for (unsigned op = 0; op < 2; op++)
        for (unsigned ri = 0; ri < 7; ri++)
            for (uint32_t n = 1; n < 6; n++) {
                d[0] = T3(op ? OP_SET_SH : OP_SET_CTX, n + 2); d[1] = regs[ri];
                for (uint32_t i = 0; i < n; i++) d[2 + i] = 0xDEADBEEFu;
                run(d, n + 2, NULL, 0, PM4_FULL, 0, 0, 0);
                run(d, n + 2, NULL, 0, PM4_FULL | PM4_TRACK, 0, 0, 0);
            }
    // INDIRECT_BUFFER: self reference, NULL, misaligned, huge size, last-byte-of-arena, size 0, size past arena
    uint64_t av[] = { 0, 1, 3, 0x100000, ARENA_BASE, ARENA_BASE + ARENA_SZ - 4, ARENA_BASE + ARENA_SZ, ARENA_BASE + ARENA_SZ - 16,
                      (uint64_t)(uintptr_t)D, 0x7FFFFFFFFFFFull, 0xFFFFFFFFFFFFFFFFull, 0x800000000000ull };
    uint32_t szs[] = { 0, 1, 4, 0xFFFFF, 0x100000, 0xFFFFFFFFu, 3 };
    for (unsigned ai = 0; ai < sizeof(av) / sizeof(av[0]); ai++)
        for (unsigned si = 0; si < 7; si++) {
            buf_t b = { d, 0, 64 };
            ib_call(&b, av[ai], szs[si]);
            ib_call(&b, av[ai], szs[si]);
            for (uint32_t i = 0; i < 64; i++) A[i] = T3(OP_NOP, 2);
            run(d, b.n, A, 64, PM4_FULL, 1, 0, 0);
            for (uint32_t i = 0; i < 64; i++) A[i] = T3(OP_IB, 4);   // an IB full of IB calls (depth limit)
            run(d, b.n, A, 64, PM4_FULL | PM4_TRACK, 0, 1, 1000);
        }
    // IB chain / recursion: the arena IB calls itself (arena end - own size)
    {
        uint32_t n = 64;
        buf_t b = { A, 0, n };
        for (uint32_t i = 0; i < 16; i++) ib_call(&b, ARENA_BASE + ARENA_SZ - n * 4u, n);
        buf_t c = { d, 0, 64 };
        ib_call(&c, ARENA_BASE + ARENA_SZ - n * 4u, n);
        run(d, c.n, A, n, PM4_FULL, 0, 1, 100000);
    }
    // descriptor table pointers: at the arena end (table must not be read past the guard), start, below base
    for (uint32_t off = 4; off <= 600; off += 4)
        for (int sh = 0; sh < 2; sh++) {
            uint64_t p = ARENA_BASE + ARENA_SZ - off;
            uint32_t ud[2] = { (uint32_t)p, (uint32_t)(p >> 32) };
            buf_t b = { d, 0, 64 };
            rt_setup(&b, 0, 0x2000000ull, 256, 256);
            setsh(&b, sh ? SH_USER_DATA_VS_0 : SH_USER_DATA_PS_0, ud, 2);
            draw(&b);
            for (uint32_t i = 0; i < 160; i++) A[i] = (i & 7) == 0 ? (0x2000000u >> 8) : (0x00800000u | rnd());
            run(d, b.n, A, off / 4, PM4_FULL, 0, 0, 0);
            run(d, b.n, A, off / 4, PM4_FULL | PM4_TRACK, 0, 1, 100000);
        }
}

static void rand_packets(buf_t *b, uint32_t npk, uint32_t arena_dw)
{
    for (uint32_t k = 0; k < npk; k++) {
        uint32_t r = rnd() % 16;
        if (r == 2 || r == 3) { uint32_t reg = (rnd() % 3) ? (CTX_CB_COLOR0_BASE + rnd() % 130) : rnd() % 0x300; put(b, T3(OP_SET_CTX, 3)); put(b, reg); put(b, rnd() % 4 ? (rnd() & 0xFFFFF) : rnd()); continue; }
        if (r == 4) { draw(b); continue; }
        if (r == 0) { put(b, (rnd() % 8) ? 0x80000000u : (0x40000000u | (rnd() & 0x3FFFFFFFu))); continue; }          // type 2 / type 1
        if (r == 1 && rnd() % 16 == 0) { put(b, rnd() & 0x7FFFFFFFu); continue; }                           // type 0 (+ rubbish)
        uint32_t op = (rnd() % 4) ? k_ops[rnd() % sizeof(k_ops)] : (rnd() & 0xFF);
        uint32_t n = (rnd() % 4) ? 2 + rnd() % 8 : 2 + rnd() % 300;
        uint32_t hdr = T3(op, n);
        if (rnd() % 8 == 0) hdr ^= 1u << (rnd() % 32);
        put(b, hdr);
        for (uint32_t i = 1; i < n; i++) {
            uint32_t v;
            switch (rnd() % 6) {
            case 0: v = (uint32_t)(ARENA_BASE >> 0) + (rnd() % (arena_dw + 1)) * 4u; break;
            case 1: v = rnd() % 0x500; break;
            case 2: v = 0x2000000u >> 8; break;
            case 3: v = 0; break;
            case 4: v = (uint32_t)(ARENA_BASE >> 32); break;
            default: v = rnd(); break;
            }
            put(b, v);
        }
    }
}

static void case_random(uint32_t iters)
{
    for (uint32_t it = 0; it < iters; it++) {
        uint32_t adw = (rnd() % 3) ? rnd() % 2048 : rnd() % 16;
        for (uint32_t i = 0; i < adw; i++) {
            uint32_t r = rnd() % 8;
            A[i] = r == 0 ? T3(OP_IB, 4) : r == 1 ? (uint32_t)(ARENA_BASE + ARENA_SZ - 4u * (rnd() % (adw + 1))) : r < 4 ? T3(OP_DRAW_AUTO, 3) : rnd();
        }
        buf_t b = { D, 0, 1 + rnd() % 2000 };
        // seed realistic state half of the time
        if (rnd() & 1) { if (rnd() & 1) z_setup(&b, 0x6000000ull, 256, 256); rt_setup(&b, rnd() % 8, 0x2000000ull + (rnd() % 4) * 0x400000ull, 64u << (rnd() % 6), 64u << (rnd() % 5)); draw(&b); }
        rand_packets(&b, 1 + rnd() % 60, adw);
        // trailing truncated packet sometimes
        if (rnd() % 3 == 0) put(&b, T3(k_ops[rnd() % sizeof(k_ops)], 2 + rnd() % 50));
        run(D, b.n, A, adw, (rnd() & 1) ? PM4_FULL : (PM4_FULL | PM4_TRACK), rnd() & 1, rnd() & 1, rnd() % 4000);
    }
}

#ifdef PM4_CLASSIC
static void case_classic_api(void)
{
    // defer queue: pointers into the exact heap block, NULL / unaligned / oversize entries, over-full queue
    static pm4_defer_t q;
    for (int round = 0; round < 40; round++) {
        pm4_defer_reset(&q);
        uint32_t *blk[8]; uint32_t sz[8]; uint32_t cnt = 1 + rnd() % 8;
        buf_t tmp[8];
        for (uint32_t i = 0; i < cnt; i++) {
            uint32_t ndw = (rnd() % 5) ? 1 + rnd() % 60 : 0;
            blk[i] = ndw ? (uint32_t *)malloc((size_t)ndw * 4) : NULL;
            tmp[i].p = blk[i]; tmp[i].n = 0; tmp[i].cap = ndw;
            if (ndw) { rand_packets(&tmp[i], 4, 0); while (tmp[i].n < ndw) put(&tmp[i], T3(OP_NOP, 2)); }
            sz[i] = ndw * 4u;
            if (round % 7 == 3 && i == 0) { sz[i] += 2; }                         // unaligned size
            if (round % 11 == 5 && i == 1) { sz[i] = 0x2000000u; }                // oversize: must be rejected, not read
        }
        void *cb[8];
        for (uint32_t i = 0; i < cnt; i++) cb[i] = blk[i];
        // readable window: whole blocks only
        cfg(&F, PM4_FULL, 1, 100000);
        g_a0 = g_a1 = 0; g_d0 = 0; g_d1 = 0;
        // allow all small blocks: widen DCB window by registering a union range
        uintptr_t lo = ~(uintptr_t)0, hi = 0;
        for (uint32_t i = 0; i < cnt; i++) if (blk[i]) { if ((uintptr_t)blk[i] < lo) lo = (uintptr_t)blk[i]; if ((uintptr_t)blk[i] + sz[i] > hi) hi = (uintptr_t)blk[i] + sz[i]; }
        (void)lo; (void)hi;
        pm4_defer_call(&q, cnt, cb, sz);
        pm4_frame_begin(&F);
        F.readable = NULL;   // NULL readable: walker must not read anything it cannot vouch for, or must accept (documented as optional)
        (void)pm4_defer_walk(&F, &q);
        for (uint32_t i = 0; i < cnt; i++) free(blk[i]);
        g_total++;
    }
    // defer overfull
    pm4_defer_reset(&q);
    for (int i = 0; i < PM4_DEFER_MAX + 8; i++) { void *c[1] = { NULL }; uint32_t s[1] = { 0 }; pm4_defer_call(&q, 1, c, s); }
    pm4_defer_call(&q, 0, NULL, NULL);
    pm4_defer_reset(&q);
    // resume: pieces with a tiny clock budget over a long frame, then merge
    for (int variant = 0; variant < 6; variant++) {
        buf_t d = { D, 0, 8192 };
        for (int k = 0; k < 40 + variant * 20; k++) { rt_setup(&d, k & 3, 0x2000000ull + (uint64_t)(k & 7) * 0x400000ull, 512, 512); draw(&d); draw(&d); }
        pm4_resume_t rs; memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 8, 1);
        pm4_resume_policy_x(&rs, variant & 1, variant & 2, variant & 4);
        pm4_resume_policy_j(&rs, variant & 1);
        uint32_t *dcb = (uint32_t *)malloc((size_t)d.n * 4); memcpy(dcb, D, (size_t)d.n * 4);
        g_d0 = (uintptr_t)dcb; g_d1 = g_d0 + (uintptr_t)d.n * 4; g_a0 = g_a1 = 0;
        for (int piece = 0; piece < 40; piece++) {
            if (rs.wait) { rs.wait--; continue; }
            cfg(&F, PM4_FULL, 1, 20 + (uint32_t)variant * 5);
            pm4_resume_arm(&rs, &F);
            pm4_frame_begin(&F); pm4_call_begin(&F);
            (void)pm4_walk_entry(&F, dcb, d.n, 0);
            if (pm4_resume_step(&rs, &F, &ACC)) break;
        }
        pm4_merge(&F, &ACC); pm4_merge_add(&F, &ACC);
        pm4_resume_abort(&rs);
        free(dcb);
        g_total++;
    }
}
#endif

int main(int argc, char **argv)
{
    uint32_t iters = argc > 1 ? (uint32_t)atoi(argv[1]) : 20000;
    if (argc > 2) g_rng = (uint32_t)strtoul(argv[2], NULL, 0) | 1u;
    void *m = mmap((void *)ARENA_BASE, ARENA_SZ + 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (m != (void *)ARENA_BASE) { fprintf(stderr, "arena mmap failed\n"); return 2; }
    mprotect((void *)(ARENA_BASE + ARENA_SZ), 4096, PROT_NONE);
    case_structured();
    case_edges();
#ifdef PM4_CLASSIC
    case_classic_api();
#endif
    case_random(iters);
    printf("pm4_san %s: %u walks clean (seed 0x%x, %u random iterations)\n",
#ifdef PM4_CLASSIC
           "classic",
#else
           "plugin",
#endif
           g_total, g_rng, iters);
    printf("  coverage: ibs %llu tables %llu draws %llu rt rows %llu dispatches %llu aborted walks %llu\n", (unsigned long long)c_ibs,
           (unsigned long long)c_tab, (unsigned long long)c_draw, (unsigned long long)c_rt, (unsigned long long)c_disp, (unsigned long long)c_abort);
    return 0;
}
