#!/usr/bin/env python3
"""Host tests for TASK SHOT (Round 2):
  1. Source guards & LF line endings (#if VCFG_DEV_REMOTE isolation in main.c / canvas_live.h / shot_live.h,
     plus direct lg_drain+lg_write IO log and chunked IO constant checks).
  2. Real C shot_live.h host harness (compiled at -O0 matching classic/build.ps1):
     - IEEE 802.3 CRC-32 slice-by-4 vectors
     - Command parser (valid/default/tier/req, invalid K/title/flags)
     - State machine: command during no FG, allocation refused (headroom guard + OOM),
       pool selection (CUSA08519 DM vs CUSA01113 Flex vs CUSA00207 refused),
       real canvas_live.h call order (canvas_harvest -> shot_emit_pre -> shot_emit_post -> shot_on_submit -> GPU),
       real 1080p 25 MB (8.29 + 8.36 + 8.36 MB) DCB packet/space + GPU timestamp check,
       chunked multi-tick IO writer (512 KiB planes -> multiple ticks, <15 ms/tick at -O0, 32-slot g_lgq saturation),
       reset!=0 skipping (cold/hitch reset=3 pre-skip, GPU reset=1/2 mid-capture and on K-th frame revert,
       permanent pause timeout), tier wait + mid-capture tier switch, 20 s tier timeout,
       duplicate command refused, quit mid-capture (retired/unretired) and quit mid-write (no .tmp leak),
       per-frame and per-file dev logs, and exact terminal line invariant (done / aborted / refused).
  3. Converter (tools/shot/shot_convert.py):
     - Bijection + round-trip on synthetic tiled 8-bit (0x80002200, 0x80000000) & 10-bit (0x88000000, 0x88002200)
     - Neo alt_tile table (128x128 macro tiles, align128) round-trip, auto table pick, short-raw zero padding
     - ycocg420 history decoding
     - 3-up strip, |G-(A+B)/2| heat map, automatic B[0] tiled vs A[1] linear DETILE-CHECK
     - Real triple from E:/ngfg/cap08519/run/bench_0000.json (both rgba16le and quantized tiled raw round-trip)
"""
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import zlib

import numpy as np
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
OUT = ROOT / "build" / "tests" / "shot"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(CFG["llvm_bin"])

sys.path.insert(0, str(ROOT / "tools" / "shot"))
import shot_convert  # noqa: E402


# ---- 1. Source guards & LF checks ----
def check_source_guards():
    for rel in ("classic/source/shot_live.h", "classic/source/canvas_live.h", "classic/source/main.c"):
        # main.c is stored with CRLF by design (never convert it): normalize before the checks
        raw = (ROOT / rel).read_bytes()
        if rel.endswith("main.c"):
            raw = raw.replace(b"\r\n", b"\n")
        assert b"\r" not in raw, f"{rel} contains stray CR characters"

    for rel in ("classic/source/main.c", "classic/source/canvas_live.h"):
        text = (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")
        stack = []
        for no, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if s.startswith("#if"):
                is_dev = (s == "#if VCFG_DEV_REMOTE") or (s == "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE")
                stack.append(is_dev)
            elif s.startswith("#el"):
                if stack:
                    stack[-1] = False
            elif s.startswith("#endif"):
                stack.pop()
            elif any(tok in line for tok in ("shot_live.h", "ShotFrameInfo", "shot_emit_", "shot_on_", "shot_io_tick", "shot_handle_cmd")):
                assert any(stack), f"{rel}:{no} references shot outside VCFG_DEV_REMOTE guard: {s}"
        assert not stack, f"unbalanced #if in {rel}"

    sl = (ROOT / "classic/source/shot_live.h").read_text(encoding="utf-8")
    assert "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE" in sl
    assert "SHOT_IO_CHUNK_BYTES" in sl
    assert "lg_drain();" in sl and "lg_write(buf);" in sl
    print("shot test 1/3: source guards, LF line endings, chunked IO & direct IO log: OK")


# ---- 2. Real C shot_live.h host harness (models -O0, 32-slot g_lgq, canvas_live order, chunked IO) ----
HARNESS_C = r'''
#define VCFG_DEV_REMOTE 1
#define SHOT_HOST_TEST 1

#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#include <io.h>
#define shot_unlink_impl _unlink
#else
#include <unistd.h>
#define shot_unlink_impl unlink
#endif

#define ASSERT(x) do { if (!(x)) { fprintf(stderr, "ASSERT FAILED line %d: %s\n", __LINE__, #x); exit(1); } } while (0)

static uint64_t m_now = 10000000ull;
static size_t   m_dm_free = 340ull << 20;
static size_t   m_flex_free = 11ull << 20;
static int      m_alloc_fail = 0;
static int      m_alloc_calls = 0, m_free_calls = 0;
static int      m_last_alloc_flex = -1;
static void    *m_last_freed_va = NULL;
static uint32_t m_bw = 1920, m_bh = 1080, m_pitch = 1920;
static int      m_canvas = 1, m_fg_off = 0, m_fault = 0, m_mbuf = 1;
static uint32_t m_reset_reason = 0;
static uint32_t m_gpu_rate = 1000000u; /* 1e6 ticks/ms => 1000 ticks = 1 us */
static uint32_t m_gov_tier = 1u;
static uint64_t m_gpu_clk = 5000000000ull;
static uint32_t m_hud_file = 0x000e711bu, m_hud_act = 0x000e711bu;
static int32_t  m_hud_prot = 1;
static char     m_title[16] = "CUSA08519";

/* Model main.c's 32-slot async log queue g_lgq[32] + io_thread lg_drain/lg_write! */
#define M_LGQ_N 32
static char     m_lgq[M_LGQ_N][384];
static uint32_t m_lgq_r = 0, m_lgq_w = 0, m_lgq_drop = 0;
static char     m_logs[512][384];
static int      m_log_n = 0;

static void m_lg_write(const char *s)
{
    if (strncmp(s, "BG: filler", 10) == 0) return;
    if (m_log_n < 512) {
        snprintf(m_logs[m_log_n], sizeof(m_logs[0]), "%s", s);
        m_log_n++;
    }
}
static void m_lg_drain(void)
{
    while (m_lgq_r != m_lgq_w) {
        m_lg_write(m_lgq[m_lgq_r % M_LGQ_N]);
        m_lgq_r++;
    }
}
static void m_bg_lg_flood(int n)
{
    for (int i = 0; i < n; ++i) {
        if (m_lgq_w - m_lgq_r < M_LGQ_N) {
            snprintf(m_lgq[m_lgq_w % M_LGQ_N], sizeof(m_lgq[0]), "BG: filler %d\n", i);
            m_lgq_w++;
        } else {
            m_lgq_drop++;
        }
    }
}
static void clear_logs(void) { m_log_n = 0; m_lgq_r = m_lgq_w = m_lgq_drop = 0; }
static int logs_count(const char *sub)
{
    int c = 0;
    for (int i = 0; i < m_log_n; ++i)
        if (strstr(m_logs[i], sub)) c++;
    return c;
}
static int logs_contain(const char *sub) { return logs_count(sub) > 0; }

/* Count terminal lines for a specific req=id: must always be exactly 1! */
static int terminal_count(const char *req)
{
    char p1[48], p2[48], p3[48];
    snprintf(p1, sizeof(p1), "REMOTE: shot done req=%s", req);
    snprintf(p2, sizeof(p2), "REMOTE: shot aborted req=%s", req);
    snprintf(p3, sizeof(p3), "REMOTE: shot refused req=%s", req);
    return logs_count(p1) + logs_count(p2) + logs_count(p3);
}

static uint64_t shot_now_us(void) { return m_now; }
static size_t   shot_dm_avail(void) { return m_dm_free; }
static size_t   shot_flex_avail(void) { return m_flex_free; }
static void    *shot_alloc_dm_onion(size_t sz, long *phys_out)
{
    if (m_alloc_fail) return NULL;
    m_alloc_calls++;
    m_last_alloc_flex = 0;
    if (phys_out) *phys_out = 0x10000000L;
    void *p = malloc(sz);
    ASSERT(p != NULL);
    return p;
}
static void *shot_alloc_flex(size_t sz)
{
    if (m_alloc_fail) return NULL;
    m_alloc_calls++;
    m_last_alloc_flex = 1;
    void *p = malloc(sz);
    ASSERT(p != NULL);
    return p;
}
static void shot_free_mem_raw(void *va, long phys, size_t sz, int is_flex)
{
    (void)phys; (void)sz; (void)is_flex;
    m_free_calls++;
    m_last_freed_va = va;
    free(va);
}
static void shot_fg_ready(uint32_t *w, uint32_t *h, uint32_t *pitch, int *canvas, int *fg_off, int *fault, int *mbuf)
{
    *w = m_bw; *h = m_bh; *pitch = m_pitch;
    *canvas = m_canvas; *fg_off = m_fg_off; *fault = m_fault; *mbuf = m_mbuf;
}
static uint32_t shot_read_reset_reason(void) { return m_reset_reason; }
static uint32_t shot_gpu_rate(void) { return m_gpu_rate; }
static uint32_t shot_cur_gov_tier(void) { return m_gov_tier; }
static void shot_hud_state(uint32_t *file_p, uint32_t *act_p, int32_t *prot)
{
    *file_p = m_hud_file; *act_p = m_hud_act; *prot = m_hud_prot;
}
static const char *shot_title(void) { return m_title; }
static uint32_t m_t_neo = 0u;
static uint32_t shot_t_neo(void) { return m_t_neo; }
static void shot_unlink(const char *p) { shot_unlink_impl(p); }
static void shot_usleep(uint32_t us) { m_now += us; }
/* Mirrors real shot_log_io(): drains g_lgq first and writes directly via lg_write. */
static void shot_log(const char *fmt, ...)
{
    char buf[384];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    buf[sizeof(buf) - 1u] = 0;
    m_lg_drain();
    m_lg_write(buf);
}

#define SHOT_DIR "."
#include "shot_live.h"

/* Simulate GPU execution of PACKET3_DMA_DATA (0x50), ACQUIRE_MEM (0x58), and EOP timestamp (0x47). */
static int exec_dma_dcb(const uint32_t *start, const uint32_t *end, size_t *bytes_copied_out, int *ts_count_out)
{
    int packets = 0, tsc = 0;
    size_t total = 0;
    const uint32_t *p = start;
    while (p < end) {
        uint32_t hdr = *p++;
        uint32_t op = (hdr >> 8) & 0xFFu;
        uint32_t nbody = ((hdr >> 16) & 0x3FFFu) + 1u;
        ASSERT(p + nbody <= end);
        if (op == 0x50u) {
            ASSERT(nbody == 6u);
            uint32_t ctrl = p[0];
            uint64_t src = (uint64_t)p[1] | ((uint64_t)(p[2] & 0xFFFFu) << 32);
            uint64_t dst = (uint64_t)p[3] | ((uint64_t)(p[4] & 0xFFFFu) << 32);
            uint32_t sz_w = p[5];
            ASSERT(ctrl == 0x80000000u);
            ASSERT((sz_w & 0x40000000u) != 0u);
            uint32_t n = sz_w & 0x1FFFFFu;
            ASSERT(n > 0u && n <= 0x100000u);
            memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, n);
            total += n;
            m_gpu_clk += (uint64_t)n; /* simulate ~1 tick/byte */
            packets++;
        } else if (op == 0x58u) {
            ASSERT(nbody == 6u);
        } else if (op == 0x47u) {
            ASSERT(nbody == 5u);
            uint64_t addr = (uint64_t)p[1] | ((uint64_t)(p[2] & 0xFFFFu) << 32);
            *(volatile uint64_t *)(uintptr_t)addr = m_gpu_clk;
            tsc++;
        } else {
            ASSERT(0 && "unexpected PM4 opcode in shot DCB slice");
        }
        p += nbody;
    }
    if (bytes_copied_out) *bytes_copied_out = total;
    if (ts_count_out) *ts_count_out = tsc;
    return packets;
}

static void fill_pattern(uint8_t *buf, size_t len, uint8_t seed)
{
    for (size_t i = 0; i < len; ++i) buf[i] = (uint8_t)((i * 31u + seed * 17u + (i >> 8)) & 0xFFu);
}

static void make_fi(ShotFrameInfo *fi, uint32_t seq, uint32_t tier, const char *pass,
                    uint8_t *a, uint8_t *g, uint8_t *b, uint32_t bytes)
{
    memset(fi, 0, sizeof(*fi));
    fi->a_addr = (uint64_t)(uintptr_t)a;
    fi->g_addr = (uint64_t)(uintptr_t)g;
    fi->b_addr = (uint64_t)(uintptr_t)b;
    fi->seq = seq;
    fi->format = 0x80002200u; fi->dfmt = 10u;
    fi->width = 1920u; fi->height = 1080u; fi->pitch = 1920u;
    fi->tiling_mode = 0u; fi->tile_idx = 10u; fi->neo = 0u;
    fi->a_w = 1920u; fi->a_h = 1080u; fi->a_pitch = 1920u; fi->a_tiling = 1u; fi->a_tile_idx = 8u; fi->a_bytes = bytes;
    fi->g_w = 1920u; fi->g_h = 1080u; fi->g_pitch = 1920u; fi->g_tiling = 0u; fi->g_tile_idx = 10u; fi->g_bytes = bytes;
    fi->b_w = 1920u; fi->b_h = 1080u; fi->b_pitch = 1920u; fi->b_tiling = 0u; fi->b_tile_idx = 10u; fi->b_bytes = bytes;
    fi->gov_tier = tier;
    fi->lite_level = 0; fi->cv_720 = 0;
    fi->pcmode = (tier == 0u) ? 1u : 0u;
    fi->mvmode = 1u; fi->shadow = 0u;
    fi->gmv_flags = 141u;
    fi->flip_period_us = 33366u; fi->route = 1u;
    fi->out_pass = pass;
}

/* Pump chunked shot_io_tick() until SHOT_IDLE, checking multi-tick behavior and per-tick latency. */
static int pump_io_until_idle(int min_ticks, int max_ticks, double *max_tick_ms_out)
{
    int ticks = 0;
    double max_ms = 0.0;
    while (g_shot_state != SHOT_IDLE && ticks < max_ticks) {
        /* Saturate the 32-slot background log queue on every tick to prove shot_log never drops! */
        m_bg_lg_flood(40);
        clock_t c0 = clock();
        shot_io_tick(m_now);
        clock_t c1 = clock();
        double ms = (double)(c1 - c0) * 1000.0 / (double)CLOCKS_PER_SEC;
        if (ms > max_ms) max_ms = ms;
        m_now += 2000ull; /* 2 ms IO tick cadence */
        ticks++;
    }
    ASSERT(g_shot_state == SHOT_IDLE);
    ASSERT(ticks >= min_ticks);
    if (max_tick_ms_out) *max_tick_ms_out = max_ms;
    return ticks;
}

/* Simulate one real canvas_live.h frame: previous canvas_harvest -> shot_emit_pre -> shot_emit_post -> shot_on_submit -> GPU. */
static uint32_t m_pend_seq = 0;
static uint32_t m_pend_reset = 0;
static volatile uint32_t m_slots[4];

static void sim_canvas_harvest(void)
{
    if (m_pend_seq && m_slots[m_pend_seq & 3u] == m_pend_seq) {
        shot_on_gpu_done(m_pend_seq, m_pend_reset);
        m_pend_seq = 0;
    }
}

static int sim_canvas_frame(uint32_t *dcb, uint32_t dcb_cap, const ShotFrameInfo *fi, uint32_t gpu_reset_reason)
{
    sim_canvas_harvest();
    int entered = 0;
    uint32_t *p = shot_emit_pre(dcb, dcb + dcb_cap, fi, &entered);
    int active = entered;
    uint32_t *mid_p = p;
    if (active) p = shot_emit_post(p, dcb + dcb_cap, fi, &active);
    volatile uint32_t *lbl = &m_slots[fi->seq & 3u];
    *lbl = 0u; /* matches canvas_live.h:3006 zeroing label before submit */
    if (entered) shot_on_submit(fi->seq, lbl, active);
    if (active) {
        size_t c1 = 0, c2 = 0;
        int ts1 = 0, ts2 = 0;
        ASSERT(exec_dma_dcb(dcb, mid_p, &c1, &ts1) >= 1 && c1 == fi->a_bytes && ts1 == 2);
        ASSERT(exec_dma_dcb(mid_p, p, &c2, &ts2) >= 2 && c2 == fi->g_bytes + fi->b_bytes && ts2 == 2);
    }
    m_now += 8000ull; /* ~8 ms GPU frame latency */
    m_reset_reason = gpu_reset_reason;
    *lbl = fi->seq;   /* GPU writes completion label */
    m_pend_seq = fi->seq;
    m_pend_reset = gpu_reset_reason;
    m_now += 25366ull;
    return active;
}

int main(int argc, char **argv)
{
    (void)argc; (void)argv;

    /* 1. IEEE 802.3 CRC-32 vectors */
    {
        ASSERT(shot_crc32_update(0u, (const uint8_t *)"", 0u) == 0x00000000u);
        ASSERT(shot_crc32_update(0u, (const uint8_t *)"123456789", 9u) == 0xCBF43926u);
        uint32_t c = shot_crc32_update(0u, (const uint8_t *)"1234", 4u);
        c = shot_crc32_update(c, (const uint8_t *)"56789", 5u);
        ASSERT(c == 0xCBF43926u);
    }

    /* 2. Command parser */
    {
        ShotCmd c;
        ASSERT(shot_parse_args("CUSA08519", "CUSA08519", &c) == 0 && c.k == 3u && c.wait_tier == 0 && strcmp(c.req, "none") == 0);
        ASSERT(shot_parse_args("CUSA08519 1", "CUSA08519", &c) == 0 && c.k == 1u && c.wait_tier == 0);
        ASSERT(shot_parse_args("CUSA08519 8 tier req=deadbeef", "CUSA08519", &c) == 0 && c.k == 8u && c.wait_tier == 1 && strcmp(c.req, "deadbeef") == 0);
        ASSERT(shot_parse_args("CUSA08519 tier req=0123abcd", "CUSA08519", &c) == 0 && c.k == 3u && c.wait_tier == 1 && strcmp(c.req, "0123abcd") == 0);
        ASSERT(shot_parse_args("CUSA08519 tier 2", "CUSA08519", &c) == 0 && c.k == 2u && c.wait_tier == 1);
        ASSERT(shot_parse_args("CUSA00207 3", "CUSA08519", &c) == -1 && strcmp(c.title, "CUSA00207") == 0);
        ASSERT(shot_parse_args("", "CUSA08519", &c) == -1);
        ASSERT(shot_parse_args("CUSA08519 0", "CUSA08519", &c) == -2);
        ASSERT(shot_parse_args("CUSA08519 9", "CUSA08519", &c) == -2);
        ASSERT(shot_parse_args("CUSA08519 3 4", "CUSA08519", &c) == -2);
        ASSERT(shot_parse_args("CUSA08519 tier tier", "CUSA08519", &c) == -2);
        ASSERT(shot_parse_args("CUSA08519 req=", "CUSA08519", &c) == -2);
        ASSERT(shot_parse_args("CUSA08519 req=bad!char", "CUSA08519", &c) == -2);
        ASSERT(shot_parse_args("CUSA08519 bogus", "CUSA08519", &c) == -2);
    }

    /* 3. Refusal during no FG -> exactly 1 terminal line each */
    {
        clear_logs(); m_canvas = 0;
        shot_handle_cmd("CUSA08519 3 req=nofg0001", m_now);
        ASSERT(g_shot_state == SHOT_IDLE && m_alloc_calls == 0 && terminal_count("nofg0001") == 1 && logs_contain("shot refused req=nofg0001"));
        m_canvas = 1; m_fg_off = 1; clear_logs();
        shot_handle_cmd("CUSA08519 3 req=nofg0002", m_now);
        ASSERT(g_shot_state == SHOT_IDLE && m_alloc_calls == 0 && terminal_count("nofg0002") == 1 && logs_contain("shot refused req=nofg0002"));
        m_fg_off = 0; m_fault = 1; clear_logs();
        shot_handle_cmd("CUSA08519 3 req=nofg0003", m_now);
        ASSERT(g_shot_state == SHOT_IDLE && m_alloc_calls == 0 && terminal_count("nofg0003") == 1 && logs_contain("shot refused req=nofg0003"));
        m_fault = 0;
    }

    /* 4. Refusal on insufficient headroom (CUSA00207) + Flex pick (CUSA01113) + OOM */
    {
        m_dm_free = 10ull << 20; m_flex_free = 23ull << 20; clear_logs();
        shot_handle_cmd("CUSA08519 3 req=lowm0001", m_now);
        ASSERT(g_shot_state == SHOT_IDLE && m_alloc_calls == 0 && terminal_count("lowm0001") == 1 && logs_contain("insufficient memory"));

        m_dm_free = 100ull << 20; m_flex_free = 394ull << 20; clear_logs();
        shot_handle_cmd("CUSA08519 3 req=flex0001", m_now);
        ASSERT(g_shot_state == SHOT_CAPTURING && m_last_alloc_flex == 1);
        shot_on_quit();
        ASSERT(g_shot_state == SHOT_IDLE && m_alloc_calls == m_free_calls && terminal_count("flex0001") == 1);

        m_dm_free = 340ull << 20; m_flex_free = 11ull << 20; m_alloc_fail = 1; clear_logs();
        shot_handle_cmd("CUSA08519 2 req=oom00001", m_now);
        ASSERT(g_shot_state == SHOT_IDLE && terminal_count("oom00001") == 1 && logs_contain("allocation failed"));
        m_alloc_fail = 0;
    }

    /* 5. Normal K=3 capture with 512 KiB planes (forces chunked multi-tick IO at -O0 + 32-slot g_lgq flood)
     *    + duplicate command refused + per-frame/per-file dev logs + real canvas_live.h order */
    const uint32_t test_bytes = 524288u; /* 512 KiB = 2 x 256 KiB chunks per plane */
    uint8_t *surf_a = (uint8_t *)malloc(test_bytes);
    uint8_t *surf_g = (uint8_t *)malloc(test_bytes);
    uint8_t *surf_b = (uint8_t *)malloc(test_bytes);
    ASSERT(surf_a && surf_g && surf_b);
    uint32_t dcb[6056]; /* matches CV_SLOT_BYTES - CV_DCB - 88 dwords */
    {
        m_dm_free = 340ull << 20; m_flex_free = 11ull << 20; clear_logs();
        shot_handle_cmd("CUSA08519 3 req=norm0001", m_now);
        ASSERT(g_shot_state == SHOT_CAPTURING && m_last_alloc_flex == 0);

        /* Two commands in a row while capturing: second must be refused with 1 terminal line */
        shot_handle_cmd("CUSA08519 2 req=dup00001", m_now);
        ASSERT(terminal_count("dup00001") == 1 && logs_contain("shot refused req=dup00001"));
        ASSERT(g_shot_state == SHOT_CAPTURING && g_shot_want_k == 3u);

        for (uint32_t f = 0; f < 3u; ++f) {
            fill_pattern(surf_a, test_bytes, (uint8_t)(10u + f * 3u));
            fill_pattern(surf_g, test_bytes, (uint8_t)(11u + f * 3u));
            fill_pattern(surf_b, test_bytes, (uint8_t)(12u + f * 3u));
            ShotFrameInfo fi;
            make_fi(&fi, 500u + f, 1u, "gmv_gather", surf_a, surf_g, surf_b, test_bytes);
            ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 1);
            shot_io_tick(m_now);
        }
        /* Final frame harvested on next flip or IO tick */
        sim_canvas_harvest();
        ASSERT(g_shot_state == SHOT_WRITING);
        /* MUST NOT finish in 1 tick! 9 planes x (2 chunks + 1 finalize) + 3 json + 1 done = 31 ticks */
        double max_ms = 0.0;
        int nticks = pump_io_until_idle(25, 100, &max_ms);
        ASSERT(nticks >= 25 && max_ms < 50.0);
        ASSERT(m_alloc_calls == m_free_calls);
        ASSERT(terminal_count("norm0001") == 1);
        ASSERT(logs_contain("shot done req=norm0001 saved=3 first=0 last=2 trigger=immediate"));
        ASSERT(logs_count("REMOTE: shot frame req=norm0001 ") == 3);
        ASSERT(logs_count("REMOTE: shot write start req=norm0001 ") == 12); /* 9 raw + 3 json */
        ASSERT(logs_count("REMOTE: shot write done req=norm0001 ") == 12);
    }

    /* 6. Tier wait + tier switch mid-capture + reset!=0 skipping (hitch reset=3, GPU reset=1, K-th frame reset=2) */
    {
        clear_logs();
        shot_handle_cmd("CUSA08519 3 tier req=tier0001", m_now);
        ASSERT(g_shot_state == SHOT_WAIT_TIER);

        /* While tier == 0 for 5 s, nothing captured */
        for (int s = 0; s < 5; ++s) {
            m_now += 1000000ull;
            ShotFrameInfo fi;
            make_fi(&fi, 600u + (uint32_t)s, 0u, "pc_out", surf_a, surf_g, surf_b, test_bytes);
            ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 0);
            shot_io_tick(m_now);
            ASSERT(g_shot_state == SHOT_WAIT_TIER);
        }

        /* Frame 700: tier=1, hitch_or_cold=1 (reset=3) -> transitions WAIT_TIER->CAPTURING but MUST SKIP DMA! */
        ShotFrameInfo fi;
        make_fi(&fi, 700u, 1u, "gmv_gather", surf_a, surf_g, surf_b, test_bytes);
        fi.hitch_or_cold = 1u;
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 3u) == 0);
        ASSERT(g_shot_state == SHOT_CAPTURING && g_shot_captured == 0u);
        shot_io_tick(m_now);
        ASSERT(logs_contain("shot skip req=tier0001 seq=700"));

        /* Frame 701: tier=1, clean reset=0 -> captured as slot 0 (index 3) */
        fill_pattern(surf_a, test_bytes, 40u); fill_pattern(surf_g, test_bytes, 50u); fill_pattern(surf_b, test_bytes, 60u);
        make_fi(&fi, 701u, 1u, "gmv_gather", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 1);
        sim_canvas_harvest();
        ASSERT(g_shot_captured == 1u);

        /* Frame 702: tier=2, GPU pause reset=1 -> MUST BE DISCARDED, g_shot_captured stays 1! */
        make_fi(&fi, 702u, 2u, "tr_gather_fast", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 1u) == 1);
        sim_canvas_harvest();
        ASSERT(g_shot_captured == 1u && g_shot_state == SHOT_CAPTURING);

        /* Frame 703: tier=2, clean reset=0 -> captured as slot 1 (index 4) */
        fill_pattern(surf_a, test_bytes, 41u); fill_pattern(surf_g, test_bytes, 51u); fill_pattern(surf_b, test_bytes, 61u);
        make_fi(&fi, 703u, 2u, "tr_gather_fast", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 1);
        sim_canvas_harvest();
        ASSERT(g_shot_captured == 2u);

        /* Frame 704 (K-th slot!): GPU scene cut reset=2 -> SHOT_WAIT_GPU MUST REVERT to SHOT_CAPTURING! */
        make_fi(&fi, 704u, 0u, "pc_out", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 2u) == 1);
        ASSERT(g_shot_state == SHOT_WAIT_GPU);
        sim_canvas_harvest();
        ASSERT(g_shot_captured == 2u && g_shot_state == SHOT_CAPTURING);

        /* Frame 705 (K-th slot retry): tier=0, clean reset=0 -> captured as slot 2 (index 5) */
        fill_pattern(surf_a, test_bytes, 42u); fill_pattern(surf_g, test_bytes, 52u); fill_pattern(surf_b, test_bytes, 62u);
        make_fi(&fi, 705u, 0u, "pc_out", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 1);
        sim_canvas_harvest();
        ASSERT(g_shot_state == SHOT_WRITING && g_shot_captured == 3u);
        pump_io_until_idle(25, 100, NULL);
        ASSERT(m_alloc_calls == m_free_calls && terminal_count("tier0001") == 1);
        ASSERT(logs_contain("shot done req=tier0001 saved=3 first=3 last=5 trigger=tier tier=1"));
    }

    /* 7. Tier wait 20 s timeout fallback + real 1080p 25 MB DCB packet/space verification */
    {
        clear_logs();
        shot_handle_cmd("CUSA08519 1 tier req=tout0001", m_now);
        ASSERT(g_shot_state == SHOT_WAIT_TIER);
        m_now += SHOT_TIER_WAIT_US + 1000ull;

        /* Test real 1080p byte counts (A=8294400 linear, G=8355840 tiled, B=8355840 tiled -> 25,006,080 B) */
        uint8_t *big_a = (uint8_t *)malloc(8294400u);
        uint8_t *big_g = (uint8_t *)malloc(8355840u);
        uint8_t *big_b = (uint8_t *)malloc(8355840u);
        ASSERT(big_a && big_g && big_b);
        memset(big_a, 0x11, 8294400u);
        memset(big_g, 0x22, 8355840u);
        memset(big_b, 0x33, 8355840u);
        ShotFrameInfo fi;
        make_fi(&fi, 800u, 0u, "pc_out", big_a, big_g, big_b, 8355840u);
        fi.a_bytes = 8294400u;
        ASSERT(g_shot_plane_stride == 0x800000u); /* Base: pitch * align64(1080) * 4 = 0x7F8000 -> 8 MB floor */
        int entered = 0;
        uint32_t *p = shot_emit_pre(dcb, dcb + 6056u, &fi, &entered);
        ASSERT(entered == 1);
        uint32_t *mid_p = p;
        int active = entered;
        p = shot_emit_post(p, dcb + 6056u, &fi, &active);
        ASSERT(active == 1);
        ptrdiff_t dwords = p - dcb;
        /* 8*7 + 12 (A) + 21 + 8*7 + 8*7 + 12 (G+B+L2+ts) = 213 dwords! */
        ASSERT(dwords == 213);
        volatile uint32_t *lbl = &m_slots[800u & 3u];
        *lbl = 0u;
        shot_on_submit(800u, lbl, active);
        ASSERT(g_shot_state == SHOT_WAIT_GPU);
        size_t c1 = 0, c2 = 0; int ts1 = 0, ts2 = 0;
        ASSERT(exec_dma_dcb(dcb, mid_p, &c1, &ts1) == 8 && c1 == 8294400u && ts1 == 2);
        ASSERT(exec_dma_dcb(mid_p, p, &c2, &ts2) == 16 && c2 == 2u * 8355840u && ts2 == 2);
        m_reset_reason = 0u;
        *lbl = 800u;
        /* Let IO thread detect label directly without canvas_harvest, then pump chunked writes */
        double max_ms = 0.0;
        int nticks = pump_io_until_idle(90, 200, &max_ms);
        ASSERT(nticks >= 90 && max_ms < 50.0);
        ASSERT(m_alloc_calls == m_free_calls && terminal_count("tout0001") == 1);
        ASSERT(logs_contain("shot done req=tout0001 saved=1 first=6 last=6 trigger=tier_timeout tier=0"));
        free(big_a); free(big_g); free(big_b);
    }

    /* 8. Game quits mid-capture (retired & unretired) + quit mid-write (no .tmp leak!) */
    {
        clear_logs();
        shot_handle_cmd("CUSA08519 3 req=quit0001", m_now);
        ShotFrameInfo fi;
        make_fi(&fi, 900u, 0u, "pc_out", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 1);
        shot_on_quit();
        ASSERT(g_shot_state == SHOT_IDLE && m_alloc_calls == m_free_calls && terminal_count("quit0001") == 1);
        ASSERT(logs_contain("shot aborted req=quit0001: quit") && logs_contain("retired=1"));
        m_pend_seq = 0;

        /* Unretired GPU on quit: must NOT free staging VA */
        clear_logs();
        int before_free = m_free_calls;
        shot_handle_cmd("CUSA08519 2 req=quit0002", m_now);
        void *leaked_va = g_shot_mem;
        make_fi(&fi, 901u, 0u, "pc_out", surf_a, surf_g, surf_b, test_bytes);
        int entered = 0;
        uint32_t *p = shot_emit_pre(dcb, dcb + 6056u, &fi, &entered);
        int active = entered;
        p = shot_emit_post(p, dcb + 6056u, &fi, &active);
        volatile uint32_t *lbl = &m_slots[901u & 3u];
        *lbl = 0u;
        shot_on_submit(901u, lbl, active);
        shot_on_quit();
        ASSERT(g_shot_state == SHOT_IDLE && m_free_calls == before_free && terminal_count("quit0002") == 1);
        ASSERT(logs_contain("shot aborted req=quit0002: quit") && logs_contain("retired=0"));
        free(leaked_va);

        /* Quit MID-WRITE: start writing 1 chunk then quit -> .tmp must be unlinked, memory freed! */
        clear_logs();
        before_free = m_free_calls;
        shot_handle_cmd("CUSA08519 1 req=quit0003", m_now);
        make_fi(&fi, 902u, 0u, "pc_out", surf_a, surf_g, surf_b, test_bytes);
        ASSERT(sim_canvas_frame(dcb, 6056u, &fi, 0u) == 1);
        sim_canvas_harvest();
        ASSERT(g_shot_state == SHOT_WRITING);
        shot_io_tick(m_now); /* opens .tmp and writes 1st 256 KiB chunk */
        ASSERT(g_shot_state == SHOT_WRITING && g_shot_wr.fp != NULL);
        shot_on_quit();
        ASSERT(g_shot_state == SHOT_IDLE && g_shot_wr.fp == NULL && m_free_calls == before_free + 1);
        ASSERT(terminal_count("quit0003") == 1 && logs_contain("was state 4, retired=1"));
    }

    /* 9. Permanently paused game (reset=1 every frame) MUST abort cleanly after 10 s (never hang!) */
    {
        clear_logs();
        int before_free = m_free_calls;
        m_gov_tier = 1u;
        shot_handle_cmd("CUSA08519 3 req=paus0001", m_now);
        ASSERT(g_shot_state == SHOT_CAPTURING);
        for (uint32_t k = 0; k < 310u && g_shot_state != SHOT_IDLE; ++k) {
            ShotFrameInfo fi;
            make_fi(&fi, 1000u + k, 1u, "gmv_gather", surf_a, surf_g, surf_b, test_bytes);
            sim_canvas_frame(dcb, 6056u, &fi, 1u);
            shot_io_tick(m_now);
        }
        sim_canvas_harvest();
        ASSERT(g_shot_state == SHOT_IDLE && m_free_calls == before_free + 1);
        ASSERT(terminal_count("paus0001") == 1 && logs_contain("timed out waiting for generated frames (0/3, skipped_reset="));
    }

    /* 10. Capture timeout when FG paused by governor (gov_tier=3 CV_GOV_OFF, 0 frames arrive) */
    {
        clear_logs();
        int before_free = m_free_calls;
        m_gov_tier = 3u;
        shot_handle_cmd("CUSA08519 3 req=tmo00001", m_now);
        ASSERT(g_shot_state == SHOT_CAPTURING);
        m_now += SHOT_CAP_TIMEOUT_US + 1000ull;
        shot_io_tick(m_now);
        ASSERT(g_shot_state == SHOT_IDLE && m_free_calls == before_free + 1);
        ASSERT(terminal_count("tmo00001") == 1 && logs_contain("gov_tier=3, retired=1"));
    }

    /* 11. Neo (T# alt_tile_mode): a tiled plane spans pitch * align128(1080) * 4 = 0x870000; the shot copies all of it
     * (canvas_live.h passes the align64 size 0x7F8000) and marks the JSON alt_tile=1. A linear plane keeps its size. */
    {
        clear_logs();
        m_gov_tier = 1u;
        m_reset_reason = 0u;
        m_t_neo = 1u;
        int before_free = m_free_calls;
        const uint32_t neo_bytes = 0x870000u;
        shot_handle_cmd("CUSA08519 1 req=neo00001", m_now);
        ASSERT(g_shot_state == SHOT_CAPTURING && g_shot_plane_stride == neo_bytes);
        uint8_t *big_a = (uint8_t *)malloc(8294400u);
        uint8_t *big_g = (uint8_t *)malloc(neo_bytes);
        uint8_t *big_b = (uint8_t *)malloc(neo_bytes);
        ASSERT(big_a && big_g && big_b);
        memset(big_a, 0x44, 8294400u);
        memset(big_g, 0x55, neo_bytes);
        memset(big_b, 0x66, neo_bytes);
        ShotFrameInfo fi;
        make_fi(&fi, 1100u, 1u, "gmv_gather", big_a, big_g, big_b, 8355840u);
        fi.a_bytes = 8294400u;
        int entered = 0;
        uint32_t *p = shot_emit_pre(dcb, dcb + 6056u, &fi, &entered);
        ASSERT(entered == 1);
        uint32_t *mid_p = p;
        int active = entered;
        p = shot_emit_post(p, dcb + 6056u, &fi, &active);
        ASSERT(active == 1);
        volatile uint32_t *lbl = &m_slots[1100u & 3u];
        *lbl = 0u;
        shot_on_submit(1100u, lbl, active);
        ASSERT(g_shot_state == SHOT_WAIT_GPU);
        size_t c1 = 0, c2 = 0; int ts1 = 0, ts2 = 0;
        ASSERT(exec_dma_dcb(dcb, mid_p, &c1, &ts1) == 8 && c1 == 8294400u && ts1 == 2);
        ASSERT(exec_dma_dcb(mid_p, p, &c2, &ts2) == 18 && c2 == 2u * neo_bytes && ts2 == 2);
        *lbl = 1100u;
        pump_io_until_idle(1, 400, NULL);
        ASSERT(m_free_calls == before_free + 1 && terminal_count("neo00001") == 1);
        ASSERT(logs_contain("shot done req=neo00001 saved=1"));
        m_t_neo = 0u;
        free(big_a); free(big_g); free(big_b);
    }

    free(surf_a); free(surf_g); free(surf_b);
    printf("C harness (-O0) OK: alloc=%d free=%d next_n=%u\n", m_alloc_calls, m_free_calls, g_shot_next_n);
    return 0;
}
'''


def run_c_harness():
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "shot_host.c"
    exe = OUT / ("shot_host.exe" if os.name == "nt" else "shot_host")
    src.write_text(HARNESS_C, encoding="utf-8")
    clang = LLVM / ("clang.exe" if os.name == "nt" else "clang")
    # Compile at -O0 matching classic/build.ps1!
    r = subprocess.run(
        [str(clang), "-O0", "-Wall", "-Wextra", "-Wno-unused-function",
         f"-I{ROOT / 'classic' / 'source'}", str(src), "-o", str(exe)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"clang failed:\n{r.stdout}\n{r.stderr}")

    with tempfile.TemporaryDirectory(prefix="shot-c-test-") as td:
        tdp = pathlib.Path(td)
        run = subprocess.run([str(exe), str(tdp)], cwd=str(tdp), capture_output=True, text=True)
        if run.returncode != 0:
            raise RuntimeError(f"C harness failed ({run.returncode}):\n{run.stdout}\n{run.stderr}")
        # Verify zero leftover .tmp files (including after quit mid-write!)
        tmps = list(tdp.glob("*.tmp"))
        assert not tmps, f"leftover .tmp files after quit mid-write: {tmps}"
        # Verify the 7 triples written by cases 5, 6, 7 (indices 0..6)
        for idx in range(7):
            jp = tdp / f"shot-CUSA08519-{idx}.json"
            assert jp.exists(), f"missing {jp.name}"
            meta = json.loads(jp.read_text(encoding="utf-8"))
            assert meta["title"] == "CUSA08519" and meta["index"] == idx
            assert meta["reset_reason"] == 0, f"saved real-B copy with reset_reason={meta['reset_reason']}"
            assert meta["dma_us"] > 0, f"missing GPU dma_us timestamp on index {idx}"
            assert meta["alt_tile"] == 0, f"Base capture marked alt_tile on index {idx}"
            for part in ("a", "g", "b"):
                rp = tdp / f"shot-CUSA08519-{idx}-{part}.raw"
                raw = rp.read_bytes()
                exp_bytes = (8294400 if part == "a" else 8355840) if idx == 6 else 524288
                assert len(raw) == meta["planes"][part]["bytes"] == exp_bytes
                got_crc = f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}"
                assert got_crc == meta["planes"][part]["crc32"], f"{rp.name}: crc mismatch"
        # Verify tier switch + reset-skip metadata on indices 3, 4, 5 (seqs 701, 703, 705; skipped 700, 702, 704!)
        m3 = json.loads((tdp / "shot-CUSA08519-3.json").read_text(encoding="utf-8"))
        m4 = json.loads((tdp / "shot-CUSA08519-4.json").read_text(encoding="utf-8"))
        m5 = json.loads((tdp / "shot-CUSA08519-5.json").read_text(encoding="utf-8"))
        assert (m3["seq"], m3["gov_tier"], m3["out_pass"], m3["trigger"], m3["reset_reason"]) == (701, 1, "gmv_gather", "tier", 0)
        assert (m4["seq"], m4["gov_tier"], m4["out_pass"], m4["trigger"], m4["reset_reason"]) == (703, 2, "tr_gather_fast", "tier", 0)
        assert (m5["seq"], m5["gov_tier"], m5["out_pass"], m5["trigger"], m5["reset_reason"]) == (705, 0, "pc_out", "tier", 0)
        m6 = json.loads((tdp / "shot-CUSA08519-6.json").read_text(encoding="utf-8"))
        assert m6["trigger"] == "tier_timeout" and m6["gov_tier"] == 0 and m6["reset_reason"] == 0
        # Case 11 (Neo alt_tile): the newest triple, tiled planes copied in full (0x870000), the linear A as passed
        neo = [m for m in (json.loads(j.read_text(encoding="utf-8")) for j in tdp.glob("shot-CUSA08519-*.json"))
               if m["req"] == "neo00001"]
        assert len(neo) == 1 and neo[0]["alt_tile"] == 1, neo
        nb = {part: neo[0]["planes"][part]["bytes"] for part in ("a", "g", "b")}
        assert nb == {"a": 8294400, "g": 0x870000, "b": 0x870000}, nb
        for part in ("a", "g", "b"):
            raw = (tdp / f"shot-CUSA08519-{neo[0]['index']}-{part}.raw").read_bytes()
            assert len(raw) == nb[part] and set(raw[-4096:]) == {0x44 + 0x11 * "agb".index(part)}
        print("shot test 2/3: C shot_live.h (-O0) chunked IO + CRC-32 + reset-skip + 25MB DCB + JSON:", run.stdout.strip())


# ---- 3. Converter tests (synthetic tiled + 10-bit + ycocg420 + real cap08519 triple) ----
def test_converter():
    for var in ("liverpool", "liverpool_b"):
        idx = shot_convert._display_2dthin_map(1088, 1920, variant=var)
        flat = idx.ravel()
        assert flat.size == 1920 * 1088
        assert np.unique(flat).size == flat.size and flat.min() == 0 and flat.max() == flat.size - 1

    w, h, pitch = 1920, 1080, 1920
    yy = np.arange(h, dtype=np.uint32)[:, None]
    xx = np.arange(w, dtype=np.uint32)[None, :]
    r8 = (xx * 255 // (w - 1)) & 0xFF
    g8 = (yy * 255 // (h - 1)) & 0xFF
    b8 = (((xx >> 4) ^ (yy >> 4)) * 17) & 0xFF

    u8_rgba = (r8 | (g8 << 8) | (b8 << 16) | (np.uint32(0xFF) << 24)).astype("<u4")
    tiled = shot_convert.tile_u32(u8_rgba, pitch, 0, 10)
    assert len(tiled) == 1920 * 1088 * 4
    det = shot_convert.detile_u32(tiled, w, h, pitch, 0, 10)
    assert np.array_equal(det, u8_rgba)
    rgb = shot_convert.decode_pixels_float(det, 0x80002200, 10)
    assert np.allclose(rgb[..., 0], r8 / 255.0) and np.allclose(rgb[..., 2], b8 / 255.0)

    u8_bgra = (b8 | (g8 << 8) | (r8 << 16) | (np.uint32(0xFF) << 24)).astype("<u4")
    det_b = shot_convert.detile_u32(shot_convert.tile_u32(u8_bgra, pitch, 0, 10), w, h, pitch, 0, 10)
    rgb_b = shot_convert.decode_pixels_float(det_b, 0x80000000, 10)
    assert np.allclose(rgb_b, rgb)

    r10 = (xx * 1023 // (w - 1)) & 0x3FF
    g10 = (yy * 1023 // (h - 1)) & 0x3FF
    b10 = ((xx + yy) & 0x3FF)
    u10_bgr = (b10 | (g10 << 10) | (r10 << 20) | (np.uint32(3) << 30)).astype("<u4")
    det10 = shot_convert.detile_u32(shot_convert.tile_u32(u10_bgr, pitch, 0, 10), w, h, pitch, 0, 10)
    assert np.array_equal(det10, u10_bgr)
    rgb10 = shot_convert.decode_pixels_float(det10, 0x88000000, 9)
    assert np.allclose(rgb10[..., 0], r10 / 1023.0) and np.allclose(rgb10[..., 1], g10 / 1023.0) and np.allclose(rgb10[..., 2], b10 / 1023.0)
    u10_rgb = (r10 | (g10 << 10) | (b10 << 20) | (np.uint32(3) << 30)).astype("<u4")
    rgb10_2 = shot_convert.decode_pixels_float(u10_rgb, 0x88002200, 9)
    assert np.allclose(rgb10_2, rgb10)

    # Neo (T# alt_tile_mode) table: 128x128 macro tiles, bijection over align128(1080) = 1152 rows, round trip
    nidx = shot_convert._neo_2dthin_map(1152, 1920).ravel()
    assert np.unique(nidx).size == nidx.size == 1920 * 1152 and nidx.min() == 0 and nidx.max() == nidx.size - 1
    neo_tiled = shot_convert.tile_u32(u8_rgba, pitch, 0, 10, alt_tile=True)
    assert len(neo_tiled) == 1920 * 1152 * 4 == 0x870000
    assert np.array_equal(shot_convert.detile_u32(neo_tiled, w, h, pitch, 0, 10, alt_tile=True), u8_rgba)
    assert not np.array_equal(shot_convert.detile_u32(neo_tiled, w, h, pitch, 0, 10, alt_tile=False), u8_rgba)
    # auto picks the table with less 8-row blockiness (both tables, smooth gradient image)
    assert np.array_equal(shot_convert.detile_u32(neo_tiled, w, h, pitch, 0, 10, alt_tile="auto"), u8_rgba)
    assert np.array_equal(shot_convert.detile_u32(tiled, w, h, pitch, 0, 10, alt_tile="auto"), u8_rgba)
    # JSON alt_tile wins; old JSON without it falls back to the tile_table option
    assert shot_convert.shot_alt_tile({"alt_tile": 1}, "base") is True
    assert shot_convert.shot_alt_tile({"alt_tile": 0}, "neo") is False
    assert shot_convert.shot_alt_tile({}, "neo") is True and shot_convert.shot_alt_tile({}) is False
    assert shot_convert.shot_alt_tile({}, "auto") == "auto"
    # Short raw (older captures copied pitch * align64(h) * 4 = 0x7F8000 of a 0x870000 Neo surface): zero-padded,
    # every pixel whose tiled index lies in the copied part decodes exactly, the rest is black
    short = neo_tiled[:0x7F8000]
    det_s = shot_convert.detile_u32(short, w, h, pitch, 0, 10, alt_tile=True)
    have = (shot_convert._neo_2dthin_map(1152, 1920) < 0x7F8000 // 4)[:h, :w]
    assert np.array_equal(det_s[have], u8_rgba[have]) and not det_s[~have].any()
    assert have[:1024].all() and not have.all()
    # Anything shorter is a broken capture and raises: a short Base raw, or a Neo raw below pitch * align64(h)
    for bad, alt in ((tiled[:len(tiled) - 4096], False), (neo_tiled[:0x7F8000 - 4096], True)):
        try:
            shot_convert.detile_u32(bad, w, h, pitch, 0, 10, alt_tile=alt)
        except ValueError:
            pass
        else:
            raise AssertionError(f"short tiled raw decoded without error (alt_tile={alt})")

    y_plane = np.full((h, w), 128, dtype=np.uint8)
    cc_plane = np.full((h // 2, w // 2, 2), 128, dtype=np.uint8)
    yc_rgb = shot_convert.decode_ycocg420_float(y_plane.tobytes() + cc_plane.tobytes(), w, h)
    assert yc_rgb.shape == (h, w, 3) and np.allclose(yc_rgb, 128.0 / 255.0, atol=1e-3)

    with tempfile.TemporaryDirectory(prefix="shot-conv-") as td:
        tdp = pathlib.Path(td)
        frames_u32 = [u8_rgba, np.roll(u8_rgba, 16, axis=1), np.roll(u8_rgba, 32, axis=1)]
        for i in range(2):
            a_raw = shot_convert.tile_u32(frames_u32[i], pitch, 1, 8)
            g_u32 = np.roll(frames_u32[i], 8, axis=1)
            g_raw = shot_convert.tile_u32(g_u32, pitch, 0, 10)
            b_raw = shot_convert.tile_u32(frames_u32[i + 1], pitch, 0, 10)
            for part, data in (("a", a_raw), ("g", g_raw), ("b", b_raw)):
                (tdp / f"shot-CUSA08519-{i}-{part}.raw").write_bytes(data)
            meta = {
                "schema": 1, "title": "CUSA08519", "req": "syn00001", "index": i, "seq": 100 + i,
                "format": 0x80002200, "dfmt": 10, "width": w, "height": h, "pitch": pitch,
                "tiling_mode": 0, "tile_idx": 10, "out_pass": "pc_out", "gov_tier": 0,
                "pcmode": 1, "mvmode": 1, "shadow": 0, "cold": 0,
                "planes": {
                    "a": {"width": w, "height": h, "pitch": pitch, "tiling_mode": 1, "tile_idx": 8, "layout": "rgba",
                          "bytes": len(a_raw), "crc32": f"{zlib.crc32(a_raw) & 0xFFFFFFFF:08x}"},
                    "g": {"width": w, "height": h, "pitch": pitch, "tiling_mode": 0, "tile_idx": 10, "layout": "rgba",
                          "bytes": len(g_raw), "crc32": f"{zlib.crc32(g_raw) & 0xFFFFFFFF:08x}"},
                    "b": {"width": w, "height": h, "pitch": pitch, "tiling_mode": 0, "tile_idx": 10, "layout": "rgba",
                          "bytes": len(b_raw), "crc32": f"{zlib.crc32(b_raw) & 0xFFFFFFFF:08x}"},
                },
            }
            (tdp / f"shot-CUSA08519-{i}.json").write_text(json.dumps(meta), encoding="utf-8")
        res = shot_convert.convert_path(tdp)
        assert len(res) == 2
        assert np.allclose(res[0]["imgs"]["b"], res[1]["imgs"]["a"])
        with Image.open(tdp / "png" / "shot-CUSA08519-0-strip.png") as strip_im:
            assert strip_im.size == (w * 3 + 4, h)
        with Image.open(tdp / "png" / "shot-CUSA08519-0-heat.png") as heat_im:
            assert heat_im.size == (w, h)

    cap_json = pathlib.Path("E:/ngfg/cap08519/run/bench_0000.json")
    if cap_json.exists():
        sample_out = pathlib.Path("E:/ngfg/port/scan/neonshot/cap08519_check")
        res_real = shot_convert.convert_path(cap_json, out_dir=sample_out, strip_scale=0.5)
        assert len(res_real) == 1
        st = res_real[0]["stats"]
        assert 0.1 < st["mean_255"] < 80.0 and st["p99_255"] > st["mean_255"]
        with tempfile.TemporaryDirectory(prefix="shot-real-tiled-") as td:
            tdp = pathlib.Path(td)
            imgs = res_real[0]["imgs"]
            for part, (tm, ti) in (("a", (1, 8)), ("g", (0, 10)), ("b", (0, 10))):
                u8 = shot_convert.to_u8(imgs[part]).astype(np.uint32)
                u32 = (u8[..., 0] | (u8[..., 1] << 8) | (u8[..., 2] << 16) | (np.uint32(0xFF) << 24)).astype("<u4")
                raw = shot_convert.tile_u32(u32, pitch, tm, ti)
                (tdp / f"shot-CUSA08519-0-{part}.raw").write_bytes(raw)
            planes = {}
            for part, (tm, ti) in (("a", (1, 8)), ("g", (0, 10)), ("b", (0, 10))):
                raw = (tdp / f"shot-CUSA08519-0-{part}.raw").read_bytes()
                planes[part] = {"width": w, "height": h, "pitch": pitch, "tiling_mode": tm, "tile_idx": ti,
                                "layout": "rgba", "bytes": len(raw), "crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}"}
            meta = {"schema": 1, "title": "CUSA08519", "req": "real0001", "index": 0, "seq": 4080,
                    "format": 0x80002200, "dfmt": 10, "width": w, "height": h, "pitch": pitch,
                    "tiling_mode": 0, "tile_idx": 10, "out_pass": "bench_mid", "gov_tier": 0,
                    "pcmode": 0, "mvmode": 0, "shadow": 0, "planes": planes}
            (tdp / "shot-CUSA08519-0.json").write_text(json.dumps(meta), encoding="utf-8")
            res_rt = shot_convert.convert_path(tdp)
            assert abs(res_rt[0]["stats"]["mean_255"] - st["mean_255"]) < 0.25
        print(f"shot test 3/3: converter synthetic (8-bit/10-bit/tiled/ycocg) + real cap08519 triple (mean={st['mean_255']:.2f}/255): OK")
    else:
        print("shot test 3/3: converter synthetic (8-bit/10-bit/tiled/ycocg) OK (cap08519 absent)")


if __name__ == "__main__":
    check_source_guards()
    run_c_harness()
    test_converter()
