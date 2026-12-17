// ASan+UBSan host harness for classic/source/profile.c prof_copy (static; reached by including the .c under -DPROF_HOST).
// Memory model: game memory is an mmap'd region at PBASE ending at a PROF_NONE guard page. The readable() callback
// (g_prd) answers 1 only inside the region, so prof_copy reading past what it checked hits the guard page (SEGV) and
// writes into its own staging / record buffers are caught by ASan.
#define PROF_HOST 1
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include "profile.c"

#define PBASE ((uintptr_t)0x100300000000ull)
#define PSZ   (8u << 20)
static uint32_t g_rng = 0x2468ACEu;
static uint32_t rnd(void) { g_rng ^= g_rng << 13; g_rng ^= g_rng >> 17; g_rng ^= g_rng << 5; return g_rng; }
static uint64_t tnow;
static uint32_t mid_mode, mid_n;
static uint32_t calls_done;

uint64_t prof_now(void) { return tnow += 7; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; return 3; }
int prof_write(int fd, const void *p, size_t n) { (void)fd; (void)p; return (int)n; }
void prof_close(int fd) { (void)fd; }
void prof_host_mid(void)
{
    // between the slice copy and the re-check: rewrite a dword of the region (torn-read simulation)
    if (mid_mode && (mid_n++ % 3u) == 0u)
        ((volatile uint32_t *)(PBASE + (size_t)(rnd() % (PSZ / 4u)) * 4u))[0] ^= rnd();
}
static int rd(const void *p, size_t n)
{
    uintptr_t a = (uintptr_t)p;
    if (a + n < a) return 0;
    return a >= PBASE && a + n <= PBASE + PSZ;
}

#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))

static void fresh(void)
{
    g_pst8 = 1; g_pfd = 3; g_pbytes = 0; g_pqn = g_pqi = 0; g_pqc = 0; g_round = 0;
    memset(g_pseen, 0, sizeof(g_pseen));
}
static void call(uint64_t a, uint32_t ndw, int kind, int depth)
{
    fresh();
    (void)prof_copy(a, ndw, kind, (uint16_t)rnd(), (uint16_t)rnd(), depth);
    calls_done++;
}
static void fill_packets(uint32_t *p, uint32_t n)
{
    static const uint8_t ops[] = { 0x10, 0x12, 0x15, 0x27, 0x28, 0x2D, 0x3F, 0x33, 0x46, 0x50, 0x61, 0x69, 0x76 };
    for (uint32_t i = 0; i < n;) {
        uint32_t r = rnd() % 10;
        if (r == 0) { p[i++] = 0x80000000u; continue; }
        uint32_t op = ops[rnd() % sizeof(ops)], len = 2 + rnd() % 6;
        if (op == 0x3F && i + 3 < n) {   // INDIRECT_BUFFER to a random in-region or outside address
            uint64_t t = (rnd() & 1) ? PBASE + (uint64_t)(rnd() % (PSZ / 4u)) * 4u : ((uint64_t)rnd() << 20);
            p[i++] = PKT3(0x3F, 4); p[i++] = (uint32_t)t; p[i++] = (uint32_t)(t >> 32); p[i++] = rnd() % 5000;
            continue;
        }
        p[i++] = PKT3(op, len);
        for (uint32_t k = 1; k < len && i < n; k++) {
            uint32_t v = rnd();
            if (rnd() % 3 == 0) v = (uint32_t)PBASE + (rnd() % (PSZ / 4u)) * 4u;   // table / IB pointer words
            if (rnd() % 7 == 0) v = 0;
            p[i++] = v;
        }
    }
}

int main(int argc, char **argv)
{
    uint32_t iters = argc > 1 ? (uint32_t)atoi(argv[1]) : 20000;
    if (argc > 2) g_rng = (uint32_t)strtoul(argv[2], NULL, 0) | 1u;
    void *m = mmap((void *)PBASE, PSZ + 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (m != (void *)PBASE) { fprintf(stderr, "mmap failed\n"); return 2; }
    mprotect((void *)(PBASE + PSZ), 4096, PROT_NONE);
    prof_set_readable(rd);
    uint32_t *R = (uint32_t *)PBASE;
    fill_packets(R, PSZ / 4u);

    // sizes around slice (4096 dw) and cap boundaries, at the region start and flush against the guard page
    static const uint32_t sizes[] = { 1, 2, 3, 4, 5, 31, 32, 33, 127, 128, 129, 4095, 4096, 4097, 8191, 8192, 8193, 12289,
                                      PROF_IB_MAX - 1, PROF_IB_MAX, PROF_IB_MAX + 1, 0xFFFFFFFFu, 0x80000000u };
    for (int kind = 0; kind <= 3; kind++)
        for (int depth = 0; depth <= 4; depth++)
            for (unsigned si = 0; si < sizeof(sizes) / sizeof(sizes[0]); si++) {
                uint32_t n = sizes[si];
                call(PBASE, n, kind, depth);
                if (n <= PSZ / 4u) call(PBASE + PSZ - (uint64_t)n * 4u, n, kind, depth);   // ends exactly at the guard page
                if (n <= PSZ / 4u) call(PBASE + PSZ - (uint64_t)n * 4u + 4u, n, kind, depth);   // 1 dword past the end: g_prd must refuse
                call(PBASE + PSZ - 4u, n, kind, depth);
            }
    // addresses: misaligned, NULL, below / above the region, all-ones, wrap
    static const uint64_t addrs[] = { 0, 1, 2, 3, 4, 0xFFFFFFFCull, PBASE - 4, PBASE + 1, PBASE + 2, PBASE + 3, PBASE + PSZ,
                                      PBASE + PSZ + 4, 0x7FFFFFFFFFFCull, 0xFFFFFFFFFFFFFFFCull, 0xFFFFFFFFFFFFFFFFull };
    for (unsigned ai = 0; ai < sizeof(addrs) / sizeof(addrs[0]); ai++)
        for (int kind = 0; kind <= 3; kind++) { call(addrs[ai], 16, kind, 0); call(addrs[ai], 0, kind, 0); call(addrs[ai], 0xFFFFFFFFu, kind, 2); }

    // table kinds: V# / pointer words everywhere, nested depth limit
    for (uint32_t it = 0; it < 400; it++) {
        uint32_t off = (rnd() % (PSZ / 4u - 600u)) & ~3u;
        for (uint32_t i = 0; i < 128; i++) {
            uint32_t r = rnd() % 4;
            R[off + i] = r == 0 ? (uint32_t)PBASE + (rnd() % 1000) * 4u : r == 1 ? 0 : r == 2 ? (rnd() & 0xFFFFu) : rnd();
        }
        call(PBASE + (uint64_t)off * 4u, 128, PROF_K_TABLE, rnd() % 5);
        call(PBASE + (uint64_t)off * 4u, PROF_CB_DW, PROF_K_TABLE, rnd() % 5);
    }

    // random content and parameters, with torn rewrites between copy and re-check half of the time
    for (uint32_t it = 0; it < iters; it++) {
        mid_mode = it & 1;
        uint32_t n = (rnd() % 8) ? 1 + rnd() % 300 : 1 + rnd() % 20000;
        uint32_t off = (rnd() % (PSZ / 4u - n));
        if (rnd() % 4 == 0) off = PSZ / 4u - n;
        fill_packets(R + off, n);
        if (rnd() % 5 == 0 && n > 2) R[off + n - 1] = PKT3(0x3F, 1 + rnd() % 5000);   // truncated packet at the chunk end
        call(PBASE + (uint64_t)off * 4u, n, (int)(rnd() % 4), (int)(rnd() % 5));
    }
    mid_mode = 0;

    // pure V# parser
    uint64_t cb; uint32_t cn; uint32_t hits = 0;
    for (uint32_t it = 0; it < 2000000u; it++) {
        uint32_t w[4] = { rnd(), rnd(), rnd(), rnd() };
        if (it & 1) { w[1] &= 0x0000FFFFu | (rnd() & 0x20000000u); w[2] = 64u + rnd() % 5000u; }
        if (prof_vsharp_cb(w, &cb, &cn)) hits++;
    }
    printf("profile_san: %u prof_copy calls, %u V# accepted, g_pfault %u: clean (seed 0x%x)\n", calls_done, hits, (unsigned)g_pfault, g_rng);
    return 0;
}
