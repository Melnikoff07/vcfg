#!/usr/bin/env python3
"""work-notify D + AUTH1: the one-run game profile (classic/source/profile.c on the host with PROF_HOST) and its
reader / replay (tools/profile_read.py).
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
CFG_PATH = ROOT / "config.json"
CFG = json.loads(CFG_PATH.read_text(encoding="utf-8")) if CFG_PATH.exists() else {}
LLVM = pathlib.Path(CFG["llvm_bin"]) if "llvm_bin" in CFG else None
USE_WIN_LLI = sys.platform == "win32" and LLVM is not None and (LLVM / "clang.exe").exists()
OUT = ROOT / "build" / "tests" / "profile"
sys.path.insert(0, str(ROOT / "tools"))
spec = importlib.util.spec_from_file_location("profile_read", ROOT / "tools" / "profile_read.py")
PR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PR)

POSIX_SHIM = r"""
#include <sys/mman.h>
static void *VirtualAlloc(void *addr, size_t sz, unsigned long a, unsigned long b) {
    (void)a; (void)b;
    void *p = mmap(addr, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    return p == MAP_FAILED ? NULL : p;
}
static void host_noaccess(void *addr, size_t sz) { mprotect(addr, sz, PROT_NONE); }
static void host_readwrite(void *addr, size_t sz) { mprotect(addr, sz, PROT_READ | PROT_WRITE); }
"""

WIN_SHIM = r"""
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
__declspec(dllimport) int __stdcall VirtualProtect(void *, size_t, unsigned long, unsigned long *);
static void host_noaccess(void *addr, size_t sz) { unsigned long old = 0; VirtualProtect(addr, sz, 0x01 /*PAGE_NOACCESS*/, &old); }
static void host_readwrite(void *addr, size_t sz) { unsigned long old = 0; VirtualProtect(addr, sz, 0x04 /*PAGE_READWRITE*/, &old); }
"""

DRIVER = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#define PROF_HOST 1
#include "profile.c"
#include "pm4scan.h"
extern void exit(int);
@SHIM@
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t tnow = 1000000;
uint64_t prof_now(void) { return tnow; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *fo;
static const char *out_path = "@OUT@";
static uint32_t wr_calls = 0, wr_non16k = 0, last_u32 = 0;
static size_t wr_bytes = 0, cap_len = 0;
static uint8_t cap_buf[512u << 10];
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; cap_len = 0; fo = fopen(out_path, "wb"); return fo ? 3 : -1; }
int prof_write(int fd, const void *p, size_t n)
{
    (void)fd;
    wr_calls++;
    if (n != 16384u) wr_non16k++;
    wr_bytes += n;
    if (cap_len + n <= sizeof(cap_buf)) { memcpy(cap_buf + cap_len, p, n); cap_len += n; }
    if (n >= 4u) memcpy(&last_u32, (const uint8_t *)p + n - 4u, 4u);
    return (int)fwrite(p, 1, n, fo);
}
void prof_close(int fd) { (void)fd; if (fo) fclose(fo); fo = 0; }

static uint32_t chunk_flags_at(uint64_t want_a, uint32_t *out_ndw)
{
    prof_flush();
    ASSERT(cap_len >= 8u && memcmp(cap_buf, PROF_MAGIC, 8) == 0);
    size_t p = 8u;
    while (p + 8u <= cap_len) {
        uint32_t typ = 0, ln = 0;
        memcpy(&typ, cap_buf + p, 4u);
        memcpy(&ln, cap_buf + p + 4u, 4u);
        p += 8u;
        ASSERT(p + ln <= cap_len);
        if (typ == 3u && ln >= 32u) {
            uint64_t ca = 0; uint32_t ndw = 0, fl = 0;
            memcpy(&ca, cap_buf + p, 8u);
            memcpy(&ndw, cap_buf + p + 24u, 4u);
            ASSERT(28u + ndw * 4u + 4u == ln);
            memcpy(&fl, cap_buf + p + 28u + ndw * 4u, 4u);
            if (ca == want_a) { if (out_ndw) *out_ndw = ndw; return fl; }
        }
        p += ln;
    }
    ASSERT(0 && "chunk not found");
    return 0;
}

#define BASE 0x0880000000ull
static uint8_t *mem;
static size_t rd_max = 0;
static uint32_t rd_cost_us = 0;
static int p1_guard = 0;
static void *p1_prev = 0;
static size_t p1_prev_sz = 0;
static uint64_t p1_fail_at = 0, p1_fail_end = 0;
static uint32_t p1_fail_hit = 0, p1_after_fail = 0;
static int r1_mode = 0;
static uint32_t r1_slice = 0;
static uint64_t r1_target_a = 0;
static uint32_t r1_target_dw = 0;

void prof_host_mid(void)
{
    uint32_t s = r1_slice++;
    if (r1_mode == 1 && s == 0 && r1_target_a)
        ((uint32_t *)(uintptr_t)r1_target_a)[r1_target_dw] ^= 0x5A5A5A5Au;
    else if (r1_mode == 2 && s == 1 && r1_target_a)
        ((uint32_t *)(uintptr_t)r1_target_a)[r1_target_dw] ^= 0xA5A5A5A5u;
    else if (r1_mode == 3 && s == 0 && r1_target_a) {
        p1_fail_at = r1_target_a;
        host_noaccess((void *)(uintptr_t)r1_target_a, 16384u);
    }
}

static int rd(const void *p, size_t n)
{
    uint64_t a = (uint64_t)(uintptr_t)p;
    if (n > rd_max) rd_max = n;
    if (rd_cost_us) tnow += rd_cost_us;
    if (p1_guard) {
        ASSERT(n <= 16384u);
        void *pg = (void *)(((uintptr_t)p) & ~(uintptr_t)16383u);
        if (p1_prev && p1_prev != pg) {
            memset(p1_prev, 0xFF, p1_prev_sz);
            host_noaccess(p1_prev, p1_prev_sz);
            p1_prev = 0;
        }
        if (p1_fail_at) {
            if (p1_fail_hit && a > p1_fail_at && a < p1_fail_end) p1_after_fail++;
            if (a == p1_fail_at) {
                p1_fail_hit++;
                host_noaccess((void *)(uintptr_t)a, 16384u);
                return 0;
            }
        }
        p1_prev = pg;
        p1_prev_sz = 16384u;
    }
    return a >= BASE && a + n <= BASE + (64u << 20);
}

static uint32_t *W; static uint32_t nw;
static void ctx(uint32_t off, uint32_t v) { W[nw++] = PKT3(0x69, 1); W[nw++] = off; W[nw++] = v; }
static void sh1(uint32_t off, uint32_t v) { W[nw++] = PKT3(0x76, 1); W[nw++] = off; W[nw++] = v; }   /* split pointers */
static void draw(void) { W[nw++] = PKT3(0x2D, 1); W[nw++] = 3; W[nw++] = 2; }
static void bind_cb(uint64_t base, uint32_t fmt, uint32_t num, uint32_t ah)
{
    ctx(0x202, 1u << 4); ctx(0x08E, 0xFu);
    ctx(0x318, (uint32_t)(base >> 8)); ctx(0x319, 1920u / 8u - 1u); ctx(0x31A, 1920u * ah / 64u - 1u);
    ctx(0x31C, (fmt << 2) | (num << 8)); ctx(0x31D, 14u);
}
static void tsh(uint32_t *t, uint64_t base, uint32_t dfmt, uint32_t nfmt, uint32_t w, uint32_t h, uint32_t tile)
{
    memset(t, 0, 32);
    t[0] = (uint32_t)(base >> 8); t[1] = (uint32_t)((base >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14); t[3] = (tile << 20) | (9u << 28); t[4] = (w - 1u) << 13;
}
#define VEL (BASE + (32u << 20))          /* the 16_16 target lives in the readable range too (raw blocks) */
#define OTHER 0x0890000000ull
static uint64_t ent_a[3]; static uint32_t ent_n[3]; static uint64_t ib_a; static uint32_t ib_n;
static void build(void)
{
    uint32_t *tb = (uint32_t *)(mem + (16u << 20));   /* tables at BASE + 16 MB, 512 B apart */
    for (int i = 0; i < 40; i++) tsh(tb + i * 128, i < 20 ? OTHER : VEL, i < 20 ? 12 : 5, 7, 1920, 1080, 14);
    /* call 0: 30 draws into OTHER, no tables */
    W = (uint32_t *)mem; nw = 0;
    bind_cb(OTHER, 12, 7, 1080);
    for (int d = 0; d < 30; d++) draw();
    ent_a[0] = BASE; ent_n[0] = nw;
    /* call 1: 20 draws into VEL, each reads an OTHER table (pointer in two SET_SH_REG writes) */
    W = (uint32_t *)(mem + 0x100000); nw = 0;
    bind_cb(VEL, 5, 7, 1088);
    for (int d = 0; d < 20; d++) { uint64_t a = BASE + (16u << 20) + (uint64_t)d * 512u; sh1(0x00C, (uint32_t)a); sh1(0x00D, (uint32_t)(a >> 32)); draw(); }
    ent_a[1] = BASE + 0x100000; ent_n[1] = nw;
    /* the IB: 20 draws into OTHER reading VEL late */
    W = (uint32_t *)(mem + 0x300000); nw = 0;
    bind_cb(OTHER + 0x1000000, 12, 7, 1080);
    for (int d = 0; d < 20; d++) { uint64_t a = BASE + (16u << 20) + (uint64_t)(20 + d) * 512u; sh1(0x00C, (uint32_t)a); sh1(0x00D, (uint32_t)(a >> 32)); draw(); }
    ib_a = BASE + 0x300000; ib_n = nw;
    /* call 2: calls the IB */
    W = (uint32_t *)(mem + 0x200000); nw = 0;
    W[nw++] = PKT3(0x3F, 2); W[nw++] = (uint32_t)ib_a; W[nw++] = (uint32_t)(ib_a >> 32) & 0xFFFFu; W[nw++] = ib_n;
    ent_a[2] = BASE + 0x200000; ent_n[2] = nw;
}
static void frame(void)
{
    for (int c = 0; c < 3; c++) { void *p = (void *)(uintptr_t)ent_a[c]; uint32_t sz = ent_n[c] * 4u; prof_submit(1, &p, &sz); }
    prof_flip();
}

/* AUTH1 P1: g_stage-only parse across 16 KB slice boundary, <= 16 KB g_prd checks, zero live re-reads */
static void test_p1_stage_only(void)
{
    uint64_t s0 = BASE + (48u << 20);
    uint64_t s1 = s0 + 16384ull;
    uint64_t eud_a = s0 + 32768ull;
    uint64_t leaf_a = s0 + 49152ull;
    uint64_t ib2_a = s0 + 65536ull;
    uint32_t *d = (uint32_t *)(uintptr_t)s0;
    for (uint32_t i = 0; i < 8192u; i++) d[i] = 0x80000000u;   /* type-2 NOP filler */
    /* straddle INDIRECT_BUFFER right across dword 4094..4097 (slice 0 -> slice 1) */
    d[4094] = PKT3(0x3F, 2);
    d[4095] = (uint32_t)ib2_a;
    d[4096] = (uint32_t)(ib2_a >> 32) & 0xFFFFu;
    d[4097] = 16u;
    W = d; nw = 4098u;
    sh1(0x00C, (uint32_t)eud_a);
    sh1(0x00D, (uint32_t)(eud_a >> 32));
    draw();

    uint32_t *ib2 = (uint32_t *)(uintptr_t)ib2_a;
    for (uint32_t i = 0; i < 16u; i++) ib2[i] = 0x80000000u;
    uint32_t *eud = (uint32_t *)(uintptr_t)eud_a;
    memset(eud, 0, 512);
    eud[0] = (uint32_t)leaf_a;
    eud[1] = (uint32_t)(leaf_a >> 32);
    uint32_t *leaf = (uint32_t *)(uintptr_t)leaf_a;
    tsh(leaf, VEL, 5, 7, 1920, 1080, 14);

    /* Warm 4 frames of 1-entry submits so rolling entry window matches 1, then arm p1_guard */
    void *dp = (void *)(uintptr_t)s0; uint32_t dsz = 8192u * 4u;
    g_parm = 1;
    for (int w = 0; w < 4; w++) { prof_submit(1, &dp, &dsz); prof_flip(); }
    memset(g_pseen, 0, sizeof(g_pseen));
    memset(g_sh, 0, sizeof(g_sh));
    g_pqn = g_pqi = 0;
    g_pst8 = 1; g_round = 0; g_next = 0; g_rgoal = 0; g_pqc = 0;
    rd_max = 0; p1_prev = 0; p1_fail_at = 0; p1_guard = 1;

    /* Run through public prof_submit / prof_flip / prof_io_tick so d8b45d0's live re-reads fault or see 0xFFFFFFFF */
    for (int step = 0; step < 4 && g_round == 0; step++) {
        prof_submit(1, &dp, &dsz);
        prof_flip();
        prof_io_tick("CUSA99999", "01.00", tnow); tnow += 33333;
        host_readwrite((void *)(uintptr_t)s0, 128u << 10);
        p1_prev = 0;
    }
    p1_guard = 0; p1_prev = 0;
    host_readwrite((void *)(uintptr_t)s0, 128u << 10);
    ASSERT(g_round == 1u && rd_max <= 16384u);

    /* AUTH1b R2: 3-slice (48 KB) DCB with middle 16 KB slice unmapped -> PROF_F_CUT, zeroed tail, no slice-2 read/parse */
    uint64_t m0 = BASE + (50u << 20);
    uint64_t m1 = m0 + 16384ull;
    uint32_t *md = (uint32_t *)(uintptr_t)m0;
    for (uint32_t i = 0; i < 12288u; i++) md[i] = 0x80000000u;
    md[8192] = PKT3(0x3F, 2); md[8193] = (uint32_t)ib2_a; md[8194] = (uint32_t)(ib2_a >> 32) & 0xFFFFu; md[8195] = 16u;
    memset(g_pseen, 0, sizeof(g_pseen));
    g_pst8 = 1; g_round = 0; g_next = 0; g_rgoal = 0; g_pqc = 0; g_pqn = g_pqi = 0; g_parm = 1;
    p1_prev = 0; p1_fail_at = m1; p1_fail_end = m0 + 49152ull; p1_fail_hit = 0; p1_after_fail = 0; p1_guard = 1;
    void *mp = (void *)(uintptr_t)m0; uint32_t msz = 12288u * 4u;
    prof_submit(1, &mp, &msz);
    prof_flip();
    prof_io_tick("CUSA99999", "01.00", tnow); tnow += 33333;
    p1_guard = 0; p1_prev = 0; p1_fail_at = 0; p1_fail_end = 0;
    host_readwrite((void *)(uintptr_t)m0, 64u << 10);
    uint32_t cut_ndw = 0;
    uint32_t cut_flags = chunk_flags_at(m0, &cut_ndw);
    ASSERT(g_round == 1u && p1_fail_hit == 1u && p1_after_fail == 0u && g_pqn == 0u);
    ASSERT(cut_ndw == 12288u && cut_flags == PROF_F_CUT);
}

/* AUTH1 P2: 16 KB write buffer, g_tdone + block index progression, <= 6 ms unified tick budget incl. targets */
static void test_p2_wbuf_and_budget(void)
{
    out_path = "@OUT@.p2";
    g_pst8 = 0; g_pfd = -1; g_pbytes = 0; g_popen_t = 0;
    g_round = 0; g_next = 0; g_rgoal = 0; g_pqc = 0; g_pqn = 0; g_pqi = 0; g_tdone = 0;
    memset(g_pseen, 0, sizeof(g_pseen));
    g_ptgn = 0;
    prof_target(VEL, 1920u * 1088u * 4u, "16_16 FLOAT 1920x1080 t0");
    prof_target(VEL + (4u << 20), 1920u * 1088u * 4u, "16_16 FLOAT 1920x1080 t1");
    wr_calls = 0; wr_non16k = 0; wr_bytes = 0;
    rd_cost_us = 450u;   /* 0.45 ms per slice/block read: 64 target blocks + 41 IBs/tables = ~48 ms total */
    uint64_t max_tick_us = 0;
    int ticks = 0;
    for (; ticks < 80 && g_round < 1u; ticks++) {
        frame();
        uint64_t t_in = tnow;
        prof_io_tick("CUSA99999", "01.00", tnow);
        uint64_t dt = tnow - t_in;
        if (dt > max_tick_us) max_tick_us = dt;
        tnow += 20000;
    }
    rd_cost_us = 0;
    ASSERT(g_round == 1u);
    ASSERT(max_tick_us <= 6000u);   /* shared <= 4-6 ms budget obeyed across DCB, IB/tables, and targets */
    ASSERT(ticks >= 8);             /* 64 target blocks + 41 IB/tables split across multiple ticks */
    prof_end("p2 end");
    ASSERT(wr_calls <= 16u && wr_non16k <= 1u);
    printf("AUTH1-P2 wbuf calls=%u (non16k=%u, bytes=%zu), max_tick=%llu us across %d ticks\n",
           wr_calls, wr_non16k, wr_bytes, (unsigned long long)max_tick_us, ticks);
}

/* AUTH1 P3: decoupled SubmitCommandBuffers + non-injected VideoOutSubmitFlip frame boundaries, zero game-thread I/O */
static void test_p3_decoupled_vout_flips(void)
{
    memset(&g_pst, 0, sizeof(g_pst));
    memset(&g_pc, 0, sizeof(g_pc));
    memset(&g_pub, 0, sizeof(g_pub));
    g_pon = 1; g_parm = 0; g_pframe = 0; g_plk = 0;
    uint32_t w0 = wr_calls;
    for (int f = 0; f < 120; f++) {
        for (int c = 0; c < 3; c++) { void *p = (void *)(uintptr_t)ent_a[c]; uint32_t sz = ent_n[c] * 4u; prof_submit(1, &p, &sz); }
        prof_flip();   /* called on non-injected sceVideoOutSubmitFlip */
    }
    ASSERT(wr_calls == w0 && g_pub.seq == 0u);   /* zero I/O and zero publish memcpy when disarmed */
    ASSERT(g_pst.frames == 120u && g_pst.cmin == 3u && g_pst.cmax == 3u);
    char st[256];
    prof_stats(st, sizeof(st));
    ASSERT(strstr(st, "STATS frames 120, submit calls / frame 3..3") != NULL);
}

/* AUTH1 P4: fluctuating entry counts (4 vs 2 dip frames across multi-tick DCB capture) + g_pseen cleared per round */
static uint64_t p4_a[4];
static uint32_t p4_n[4];
static uint64_t p4_ib;
static uint32_t p4_ib_pad_off;
static void p4_build(void)
{
    W = (uint32_t *)(mem + (52u << 20)); nw = 0;
    bind_cb(OTHER, 12, 7, 1080);
    for (int d = 0; d < 10; d++) draw();
    p4_a[0] = BASE + (52u << 20); p4_n[0] = nw;

    W = (uint32_t *)(mem + (53u << 20)); nw = 0;
    bind_cb(OTHER, 12, 7, 1080);
    for (int d = 0; d < 10; d++) draw();
    p4_a[1] = BASE + (53u << 20); p4_n[1] = nw;

    W = (uint32_t *)(mem + (54u << 20)); nw = 0;
    bind_cb(VEL, 5, 7, 1088);
    for (int d = 0; d < 20; d++) { uint64_t a = BASE + (16u << 20) + (uint64_t)d * 512u; sh1(0x00C, (uint32_t)a); sh1(0x00D, (uint32_t)(a >> 32)); draw(); }
    p4_a[2] = BASE + (54u << 20); p4_n[2] = nw;

    W = (uint32_t *)(mem + (56u << 20)); nw = 0;
    bind_cb(OTHER + 0x1000000, 12, 7, 1080);
    for (int d = 0; d < 20; d++) { uint64_t a = BASE + (16u << 20) + (uint64_t)(20 + d) * 512u; sh1(0x00C, (uint32_t)a); sh1(0x00D, (uint32_t)(a >> 32)); draw(); }
    p4_ib_pad_off = nw;
    for (int i = 0; i < 15; i++) W[nw++] = 0x80000000u;   /* NOP slots overwritten with 5 draws in round 1 */
    p4_ib = BASE + (56u << 20); uint32_t p4_ib_n = nw;

    W = (uint32_t *)(mem + (55u << 20)); nw = 0;
    W[nw++] = PKT3(0x3F, 2); W[nw++] = (uint32_t)p4_ib; W[nw++] = (uint32_t)(p4_ib >> 32) & 0xFFFFu; W[nw++] = p4_ib_n;
    p4_a[3] = BASE + (55u << 20); p4_n[3] = nw;
}
static void p4_frame(int ncalls)
{
    for (int c = 0; c < ncalls; c++) { void *p = (void *)(uintptr_t)p4_a[c]; uint32_t sz = p4_n[c] * 4u; prof_submit(1, &p, &sz); }
    prof_flip();
}
static void test_p4_fluctuating_and_rounds(void)
{
    p4_build();
    out_path = "@OUT@.p4";
    g_pst8 = 0; g_pfd = -1; g_pbytes = 0; g_popen_t = 0;
    g_round = 0; g_next = 0; g_rgoal = 0; g_pqc = 0; g_pqn = 0; g_pqi = 0; g_tdone = 0; g_ptgn = 0;
    g_parm = 1;
    /* Seed 4-frame window with 4 entries, then land on a 2-entry dip frame right as round 0 tries to start */
    p4_frame(4); p4_frame(4); p4_frame(4); p4_frame(2);
    rd_cost_us = 2000u;   /* 2 ms per slice: 4 DCBs cannot fit in one 5 ms tick, spanning across a 2-entry dip frame */
    prof_io_tick("CUSA99999", "01.00", tnow); tnow += 20000;
    int mutated = 0;
    for (int step = 0; step < 120 && g_round < 2u; step++) {
        if (g_round == 1u && !mutated) {
            W = (uint32_t *)(uintptr_t)p4_ib; nw = p4_ib_pad_off;
            for (int d = 0; d < 5; d++) draw();   /* ring-buffered IB updated in place from 20 to 25 draws */
            mutated = 1;
        }
        p4_frame((step & 1) ? 2 : 4);
        prof_io_tick("CUSA99999", "01.00", tnow);
        tnow += 20000;
    }
    rd_cost_us = 0;
    ASSERT(g_round == 2u && mutated == 1);
    prof_end("p4 end");
}

static void test_r1_changed(void)
{
    /* 1) 2-round capture: round 0 call 0 rewritten mid-copy -> PROF_F_CHANGED; round 1 clean -> best_round == 1 */
    out_path = "@OUT@.r1";
    g_pst8 = 0; g_pfd = -1; g_pbytes = 0; g_popen_t = 0;
    g_round = 0; g_next = 0; g_rgoal = 0; g_pqc = 0; g_pqn = 0; g_pqi = 0; g_tdone = 0; g_ptgn = 0;
    g_parm = 1;
    for (int w = 0; w < 4; w++) frame();
    uint32_t *e0 = (uint32_t *)(uintptr_t)ent_a[0];
    uint32_t saved0 = e0[0];
    r1_mode = 1; r1_slice = 0; r1_target_a = ent_a[0]; r1_target_dw = 0;
    for (int step = 0; step < 20 && g_round < 1u; step++) {
        frame();
        prof_io_tick("CUSA99999", "01.00", tnow);
        tnow += 20000;
    }
    e0[0] = saved0;
    r1_mode = 0;
    for (int step = 0; step < 20 && g_round < 2u; step++) {
        frame();
        prof_io_tick("CUSA99999", "01.00", tnow);
        tnow += 20000;
    }
    ASSERT(g_round == 2u);
    prof_end("r1 end");

    /* 2) Multi-slice last-dword rewrite (dw 8191) skips torn parse; 3) unmap right after memcpy -> CHANGED */
    out_path = "@OUT@.r1x";
    g_pst8 = 0; g_pfd = -1; g_pbytes = 0; g_popen_t = 0;
    g_round = 0; g_next = 0; g_rgoal = 0; g_pqc = 0; g_pqn = 0; g_pqi = 0; g_tdone = 0; g_ptgn = 0;
    prof_io_tick("CUSA99999", "01.00", tnow); tnow += 20000;
    ASSERT(g_pst8 == 1);

    uint64_t m_tail = BASE + (51u << 20);
    uint32_t *mt = (uint32_t *)(uintptr_t)m_tail;
    for (uint32_t i = 0; i < 8192u; i++) mt[i] = 0x80000000u;
    uint64_t fake_ib = BASE + (51u << 20) + 65536ull;
    mt[4100] = PKT3(0x3F, 2); mt[4101] = (uint32_t)fake_ib; mt[4102] = (uint32_t)(fake_ib >> 32) & 0xFFFFu; mt[4103] = 16u;
    r1_mode = 2; r1_slice = 0; r1_target_a = m_tail; r1_target_dw = 8191u;
    ASSERT(prof_copy(m_tail, 8192u, PROF_K_DCB, 7u, 0u, 0) == 1);
    r1_mode = 0;
    prof_flush();
    ASSERT(last_u32 == PROF_F_CHANGED && g_pqn == 0u);

    uint64_t m_unmap = BASE + (51u << 20) + 32768ull;
    uint32_t *mu = (uint32_t *)(uintptr_t)m_unmap;
    for (uint32_t i = 0; i < 4096u; i++) mu[i] = 0x80000000u;
    p1_prev = 0; p1_fail_at = 0; p1_guard = 1;
    r1_mode = 3; r1_slice = 0; r1_target_a = m_unmap;
    ASSERT(prof_copy(m_unmap, 4096u, PROF_K_DCB, 8u, 0u, 0) == 1);
    r1_mode = 0; p1_guard = 0; p1_prev = 0; p1_fail_at = 0;
    host_readwrite((void *)(uintptr_t)m_unmap, 16384u);
    prof_flush();
    ASSERT(last_u32 == PROF_F_CHANGED);
    prof_end("r1x end");
}

int main(void)
{
    mem = (uint8_t *)VirtualAlloc((void *)(uintptr_t)BASE, 64u << 20, 0x3000, 0x04);
    ASSERT(mem == (uint8_t *)(uintptr_t)BASE);
    for (uint32_t i = 0; i < (8u << 20); i += 4) *(uint32_t *)(mem + (32u << 20) + i) = 0x3C003C00u + (i >> 12);
    build();
    prof_set_readable(rd);
    /* no game frame yet: nothing armed, the game thread records nothing */
    for (int f = 0; f < 5; f++) { frame(); prof_io_tick("CUSA99999", "01.00", tnow); tnow += 33333; }
    ASSERT(g_parm == 0 && g_pub.n == 0 && g_pst8 == 1);
    prof_text("HEADER v1: title CUSA99999 ver 01.00 (synthetic)");
    prof_game_frame(70);
    prof_target(VEL, 1920u * 1088u * 4u, "16_16 FLOAT 1920x1080 pitch 1920 allocH 1088 tile 14 bpp 4");
    int f = 0;
    for (; f < 400 && g_round < PROF_ROUNDS; f++) { frame(); prof_io_tick("CUSA99999", "01.00", tnow); tnow += 33333; }
    ASSERT(g_round == PROF_ROUNDS && g_parm == 0);
    ASSERT(rd_max <= 16384u);
    ASSERT(wr_calls <= 24u && wr_non16k <= 2u);   /* AUTH1 P2: ~228 KB coalesced into 16 KB writes */
    printf("P1 3 rounds captured in %d frames, %u bytes, %u writes, %u IBs / tables queued in the last round, contended %u\n",
           f, g_pbytes, wr_calls, g_pqn, g_pcont);
    /* contended submit is dropped, not waited for */
    g_plk = 1; uint32_t c0 = g_pcont; void *p = (void *)(uintptr_t)ent_a[0]; uint32_t sz = 4; prof_submit(1, &p, &sz);
    ASSERT(g_pcont == c0 + 1); g_plk = 0;
    /* AUTH1 P1: staging-only parse + per-16KB g_prd + unmapped-page immunity */
    uint32_t saved_ptgn = g_ptgn; g_ptgn = 0;
    test_p1_stage_only();
    g_ptgn = saved_ptgn;
    g_round = PROF_ROUNDS; g_parm = 0;
    char s[256]; prof_stats(s, sizeof(s)); prof_text(s);
    prof_end("test end");
    test_p2_wbuf_and_budget();
    test_p3_decoupled_vout_flips();
    test_p4_fluctuating_and_rounds();
    test_r1_changed();
    printf("AUTH1-P1..P4+R1 staging-only parse, 16KB wbuf, <=6ms budget, flip paths, fluctuating & CHANGED OK\n");
    return 0;
}
"""


def host_cc() -> str:
    for c in ("clang", "clang-22", "cc", "gcc"):
        p = shutil.which(c)
        if p:
            return p
    raise SystemExit("no host C compiler found")


def run_driver(path: pathlib.Path) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "drv.c"
    shim = WIN_SHIM if USE_WIN_LLI else POSIX_SHIM
    code = DRIVER.replace("@SHIM@", shim).replace("@OUT@", str(path).replace("\\", "/"))
    src.write_text(code, encoding="utf-8")
    if USE_WIN_LLI:
        bc = OUT / "drv.bc"
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                        "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc)],
                           capture_output=True, text=True)
    else:
        exe = OUT / "drv"
        subprocess.run([host_cc(), "-O0", "-fno-builtin", "-w", "-I", str(SRC), str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode:
        print(r.stdout[-5000:], r.stderr[-3000:])
        raise SystemExit(f"profile driver: exit {r.returncode}")
    return r.stdout


def host_replay(pr: dict, rnd: int, budget: int) -> str:
    if USE_WIN_LLI:
        return PR.replay(pr, rnd, budget)
    out = OUT / "replay_posix"
    out.mkdir(parents=True, exist_ok=True)
    n = PR.replay_file(pr, rnd, out / "replay.bin")
    assert n > 0, f"round {rnd}: no DCB entries"
    rep_c = PR.REPLAY_C.replace("atoi(argv[2])", "strtoul(argv[2], 0, 10)").replace(
        "extern void exit(int);", "extern void exit(int);\nextern unsigned long strtoul(const char *, char **, int);"
    ).replace(
        "__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);",
        POSIX_SHIM
    )
    src, exe = out / "replay.c", out / "replay"
    src.write_text(rep_c, encoding="utf-8")
    subprocess.run([host_cc(), "-O1", "-fno-builtin", "-w", "-I", str(SRC), str(src), "-o", str(exe)], check=True)
    r = subprocess.run([str(exe), str(out / "replay.bin"), str(budget)], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"replay: exit {r.returncode}\n{r.stdout[-4000:]}\n{r.stderr[-2000:]}")
    return r.stdout


def check_p1_static() -> None:
    prof_c = (SRC / "profile.c").read_text(encoding="utf-8")
    assert "prof_parse(" not in prof_c and not re.search(r"\bsrc\[", prof_c), "unguarded live scan still present"
    assert "(const uint32_t *)(uintptr_t)x->a" not in prof_c, "live DCB parse still present"
    assert "(const uint32_t *)(uintptr_t)g_pq" not in prof_c, "live IB/table parse still present"
    # crashfix: the post-slice sample (vsrc[k]) runs in prof_cmp_fn, called only after g_prd and under the fault guard
    pc = prof_c[prof_c.index("static int prof_copy("):]
    pc = pc[:pc.index("\n}\n")]   # this function only
    assert "!g_prd(src + o, (size_t)n * 4u) || !vcfg_probe_call(prof_cmp_fn, &cs)" in pc, "sample not under the guard"
    assert "vcfg_probe_copy(" not in pc and pc.count("!prof_pcopy(g_stage") == 2, "slice reads not via the counted guard"
    assert "vsrc[k]" in prof_c[prof_c.index("static void prof_cmp_fn("):prof_c.index("static int prof_copy(")]


def check_p3_flip_paths() -> None:
    main_c = (SRC / "main.c").read_text(encoding="utf-8")
    gv_c = (SRC / "gv.c").read_text(encoding="utf-8")
    prof_c = (SRC / "profile.c").read_text(encoding="utf-8")
    fe = gv_c[gv_c.index("void gv_frame_end(void)"):]
    fe = fe[:fe.index("\n}\n") + 3]
    assert "prof_flip();" in fe[:fe.index("if (!g_live)")], "gv_frame_end must call prof_flip before early returns"
    for fn in ("sceGnmSubmitAndFlipCommandBuffers_hook", "sceGnmSubmitAndFlipCommandBuffersForWorkload_hook"):
        body = main_c[main_c.index(f"int32_t {fn}("):]
        body = body[:body.index("\n}\n") + 3]
        assert "gv_frame_end();" in body, f"{fn} missing gv_frame_end"
    vout = main_c[main_c.index("int32_t sceVideoOutSubmitFlip_hook("):]
    vout = vout[:vout.index("\n}\n") + 3]
    rets = [m.group(1).strip() for m in re.finditer(r"\breturn\s+([^;]+);", vout)]
    assert rets == ["vr", "vr_hib", "vr1", "vr"], f"unexpected sceVideoOutSubmitFlip_hook returns: {rets}"
    passthru = vout[:vout.index("gv_note_submit")]
    assert "prof_flip()" not in passthru and "gv_frame_end()" not in passthru, "nested/blank pass-through must not flip"
    hib = vout[vout.index("if (on_sub_hibernation_gate"):vout.index("return vr_hib;")]
    assert "prof_flip();" in hib and "gv_frame_end()" not in hib, "hibernated VideoOutSubmitFlip missing cheap prof_flip"
    inj = vout[vout.index("if (n > 0)"):vout.index("return vr1;")]
    assert "gv_frame_end();" in inj, "injected VideoOutSubmitFlip missing gv_frame_end"
    fb = vout[vout.rindex("#endif"):vout.rindex("return vr;")]
    assert "prof_flip();" in fb and "gv_frame_end()" not in fb, "non-injected VideoOutSubmitFlip missing cheap prof_flip"
    io = main_c[main_c.index("static void *io_thread(void *arg)"):]
    io = io[:io.index("\nstatic ", 10)]
    hdr_blk = io[io.index("prof_io_tick("):io.index("prof_hdr = 1;")]
    assert "g_vo_submit_flips" in hdr_blk, "io_thread HEADER/STATE gate must count g_vo_submit_flips"
    gt = prof_c[prof_c.index("void prof_submit("):prof_c.index("// IO thread")]
    assert "sceKernel" not in gt and "prof_write" not in gt and "prof_copy" not in gt and "prof_parse" not in gt


def main() -> None:
    prof = OUT / "profile-CUSA99999-01.00.bin"
    OUT.mkdir(parents=True, exist_ok=True)
    print(run_driver(prof), end="")
    pr = PR.parse(prof)
    assert not pr["truncated"], "profile binary framing truncated"
    PR.summary(pr, False)
    # 3 rounds + 1 P1 test SUBMITS
    main_subs = [s for s in pr["submits"] if len(s["entries"]) == 3]
    assert len(main_subs) == 3
    kinds = {}
    for c in pr["chunks"]:
        if c["addr"] < 0x0883000000:   # main 3-round synthetic chunks (below 48 MB P1 test arena)
            kinds.setdefault((c["round"], c["kind"]), []).append(c)
    for rnd in range(3):
        assert len(kinds[(rnd, 0)]) == 3, rnd
        assert len(kinds[(rnd, 1)]) == 1 and len(kinds[(rnd, 2)]) == 40, rnd   # AUTH1 P4: g_pseen cleared per round
        assert len(kinds.get((rnd, 3), [])) == 32, rnd
        assert all(not (c["flags"] & 1) for c in kinds[(rnd, 0)])
    assert any(s.startswith("HEADER v1") for _, s in pr["text"]) and any(s.startswith("STATS frames") for _, s in pr["text"])
    assert pr["end"] and pr["end"][1] == "test end"
    p1_addrs = {c["addr"] for c in pr["chunks"] if c["addr"] >= 0x0883000000}
    assert {0x0883000000, 0x0883008000, 0x088300C000, 0x0883010000}.issubset(p1_addrs), p1_addrs
    p1_cut = [c for c in pr["chunks"] if c["addr"] == 0x0883200000]
    assert len(p1_cut) == 1 and p1_cut[0]["ndw"] == 12288 and p1_cut[0]["flags"] == 2
    assert p1_cut[0]["data"][:16384] == b"\x00\x00\x00\x80" * 4096 and p1_cut[0]["data"][16384:] == b"\x00" * 32768
    check_p1_static()
    check_p3_flip_paths()
    pr2 = PR.parse(pathlib.Path(str(prof) + ".p2"))
    assert not pr2["truncated"] and pr2["end"] and pr2["end"][1] == "p2 end"
    p2_tgts = [c for c in pr2["chunks"] if c["kind"] == 3]
    assert len(p2_tgts) == 64, len(p2_tgts)
    assert {(c["call"], c["entry"]) for c in p2_tgts} == {(t, k) for t in (0, 1) for k in range(32)}
    assert sum(1 for _, s in pr2["text"] if s.startswith("TARGET ")) == 2
    pr4 = PR.parse(pathlib.Path(str(prof) + ".p4"))
    assert not pr4["truncated"] and pr4["end"] and pr4["end"][1] == "p4 end"
    assert len(pr4["submits"]) == 2 and all(len(s["entries"]) == 4 for s in pr4["submits"]), pr4["submits"]
    for rnd, exp_draws in ((0, 60), (1, 65)):
        r_dcb = [c for c in pr4["chunks"] if c["round"] == rnd and c["kind"] == 0]
        r_ib = [c for c in pr4["chunks"] if c["round"] == rnd and c["kind"] == 1]
        r_tb = [c for c in pr4["chunks"] if c["round"] == rnd and c["kind"] == 2]
        assert len(r_dcb) == 4 and len(r_ib) == 1 and len(r_tb) == 40, (rnd, len(r_dcb), len(r_ib), len(r_tb))
        r_out = host_replay(pr4, rnd, 0)
        assert f"frame: 4 calls, 4 entries, 1 IBs (0 unreadable), {exp_draws} draws" in r_out, r_out
        assert "0882000000 16_16  FLOAT 1920x1080" in r_out, r_out
    print("P2/P4 parsed & replayed: 3 rounds w/ per-round IB+40 tables, fluctuating 4/2 frames -> 60 & 65 draws")
    pr_r1 = PR.parse(pathlib.Path(str(prof) + ".r1"))
    assert not pr_r1["truncated"] and pr_r1["end"] and pr_r1["end"][1] == "r1 end"
    r1_dcb0 = [c for c in pr_r1["chunks"] if c["round"] == 0 and c["kind"] == 0]
    r1_dcb1 = [c for c in pr_r1["chunks"] if c["round"] == 1 and c["kind"] == 0]
    assert [c["flags"] for c in r1_dcb0] == [1, 0, 0] and [c["flags"] for c in r1_dcb1] == [0, 0, 0]
    assert PR.best_round(pr_r1) == 1, "best_round must prefer clean round 1 over torn round 0"
    assert "frame: 3 calls, 3 entries, 1 IBs (0 unreadable), 70 draws" in host_replay(pr_r1, 1, 0)
    assert "frame: 2 calls, 2 entries, 1 IBs (0 unreadable), 40 draws" in host_replay(pr_r1, 0, 0)
    pr_r1x = PR.parse(pathlib.Path(str(prof) + ".r1x"))
    assert not pr_r1x["truncated"] and [c["flags"] for c in pr_r1x["chunks"]] == [1, 1]
    # Filter out the P1 synthetic DCB at 0x0883000000 before replaying round 0
    pr["chunks"] = [c for c in pr["chunks"] if c["addr"] < 0x0883000000]
    out = host_replay(pr, 0, 0)
    print(out, end="")
    assert "frame: 3 calls, 3 entries, 1 IBs (0 unreadable), 70 draws" in out, out
    vel = [l for l in out.splitlines() if "0882000000" in l]
    assert vel and "16_16" in vel[0], out
    assert " ps 20 " in vel[0] or "ps 20 cs" in vel[0], vel
    out2 = host_replay(pr, 0, 40)
    assert "pieces: DONE" in out2 and "jumped 1" in out2, out2[-2000:]
    tail = out2[out2.index("pieces: DONE"):]
    assert "0882000000 16_16  FLOAT 1920x1080 pitch 1920 allocH 1088" in tail and "w   20" in tail, tail
    print("P3 replay at the original addresses: 3 calls, the IB followed, 70 draws, the 16_16 row written and sampled; "
          "the jump resume over the captured frame: DONE")
    print("test_profile: OK")


if __name__ == "__main__":
    main()
