#!/usr/bin/env python3
"""GVP blind walker (gvp_blind/REPORT.txt): deferred scan walk, bad packets in discovery, 'GVP late' diagnostics.

A. pm4scan.c on the host: a scan frame's submit calls kept (pm4_defer_call) and walked later (pm4_defer_walk) see
   the IB calls the game wrote into the top-level AFTER the submit (a walk at the submit sees none); calls keep
   their boundaries and order; no room = 0 (the caller walks at once); a NULL / unaligned entry = BADPKT as before.
B. bad packets: in a discovery walk (trk_on 0) a packet running past its buffer / a type-1 header ends only its IB
   level (nested or top), counted with the first header; the rest of the frame is walked. A tracking walk still
   aborts with BADPKT. pm4_top_count.
C. gv.c 'gvp late' block on the host: copy at the submit, copy + counts at the flip, the walk result, the IO-thread
   line "GVP late: changed N dw, IBs a->b, draws a->b ..." and scan_raw_<n>.txt with the packet decode
   (INDIRECT_BUFFER address / size / CHAIN, WAIT_REG_MEM, REWIND, RELEASE_MEM, a packet running past the buffer);
   only GV_LATE_N reports per run.
D. gv.c glue (static): the deferral only for R.mode == PM4_FULL (tracking frames untouched), not on the flip call,
   before pm4_call_begin; the flip call walks the kept calls first; gv_frame_end walks what is left (VideoOut flip);
   frame_begin empties the list; probe_scan / process_scan report.
"""
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "gvp_late"

INC = {
    "string.h": """#pragma once
#include <stddef.h>
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int memcmp(const void *, const void *, size_t);
extern char *strstr(const char *, const char *);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern size_t strlen(const char *);
""",
    "stdio.h": """#pragma once
#include <stddef.h>
#include <stdarg.h>
extern int _snprintf(char *, size_t, const char *, ...);
extern int _vsnprintf(char *, size_t, const char *, va_list);
#define snprintf _snprintf
extern int printf(const char *, ...);
extern int strcmp(const char *, const char *);
extern char *strcpy(char *, const char *);
/* in-memory files (under lli the process CRT's fopen and msvcrt's fclose do not mix) */
typedef struct { char name[128]; char data[1 << 16]; size_t n; int used; } FILE;
static FILE mem_files[6];
static FILE *fopen(const char *p, const char *m)
{
    (void)m;
    for (int i = 0; i < 6; i++) if (mem_files[i].used && !strcmp(mem_files[i].name, p)) { mem_files[i].n = 0; return &mem_files[i]; }
    for (int i = 0; i < 6; i++) if (!mem_files[i].used) { mem_files[i].used = 1; strcpy(mem_files[i].name, p); mem_files[i].n = 0; return &mem_files[i]; }
    return 0;
}
static int fprintf(FILE *f, const char *fmt, ...)
{
    va_list a; va_start(a, fmt);
    int k = _vsnprintf(f->data + f->n, sizeof(f->data) - 1 - f->n, fmt, a);
    va_end(a);
    if (k > 0) { f->n += (size_t)k; f->data[f->n] = 0; }
    return k;
}
static int fclose(FILE *f) { (void)f; return 0; }
static const char *mem_file(const char *p)
{
    for (int i = 0; i < 6; i++) if (mem_files[i].used && !strcmp(mem_files[i].name, p)) return mem_files[i].data;
    return 0;
}
""",
}

COMMON = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include "pm4scan.c"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t clk = 1000;
static int host_readable(const void *p, size_t n, void *u) { (void)u; (void)n; return p != 0; }
static uint64_t host_clock(void *u) { (void)u; return clk += 1; }
static void frame(pm4_frame_t *f, int trk)
{
    memset(f, 0, sizeof(*f));
    f->mode = trk ? (PM4_FULL | PM4_TRACK) : PM4_FULL; f->trk_on = trk;
    f->readable = host_readable; f->clock = host_clock; f->budget_us = 10000; f->max_dwords = 1u << 20;
    pm4_frame_begin(f);
}
/* a nested IB: n draws */
static uint32_t ibs[48][16];
static uint32_t *mk_ib(int k, int draws)
{
    uint32_t *p = ibs[k];
    for (int i = 0; i < draws; i++) { *p++ = PKT3(0x2D, 1); *p++ = 3; *p++ = 2; }
    return p;
}
static uint32_t *put_ib(uint32_t *p, const uint32_t *ib, uint32_t ndw, int chain)
{
    uint64_t a = (uint64_t)(uintptr_t)ib;
    *p++ = PKT3(0x3F, 2); *p++ = (uint32_t)a & ~3u; *p++ = (uint32_t)(a >> 32) & 0xFFFFu; *p++ = ndw | (chain ? 1u << 20 : 0u);
    return p;
}
/* the 222-dw kick of the frame: register setup, a WAIT_REG_MEM, then NOP placeholders where the IB calls go later */
static uint32_t top[222];
static uint32_t label = 0;
static void kick_at_submit(void)
{
    uint32_t *p = top;
    *p++ = PKT3(0x69, 2); *p++ = 0x2A0; *p++ = 1; *p++ = 2;                                  /* SET_CONTEXT_REG */
    uint64_t la = (uint64_t)(uintptr_t)&label;
    *p++ = PKT3(0x3C, 5); *p++ = 0x13; *p++ = (uint32_t)la; *p++ = (uint32_t)(la >> 32); *p++ = 1; *p++ = 0xFFFFFFFFu; *p++ = 4;
    while (p + 2 <= top + 222) { *p++ = PKT3(0x10, 0); *p++ = 0; }                       /* NOP placeholders */
}
static int kick_ibs = 0, kick_draws = 0;
static void kick_written_late(int n)   /* the game's workers write n IB calls into the placeholders */
{
    uint32_t *p = top + 11;
    kick_ibs = kick_draws = 0;
    for (int k = 0; k < n; k++) {
        uint32_t *e = mk_ib(k, 3);
        p = put_ib(p, ibs[k], (uint32_t)(e - ibs[k]), 0);
        kick_ibs++; kick_draws += 3;
    }
}
"""

PM4_MAIN = COMMON + r"""
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc_frame();
    /* A: walk at the submit (today) vs deferred to the flip */
    kick_at_submit();
    frame(f, 0);
    pm4_call_begin(f);
    ASSERT(pm4_walk_entry(f, top, 222, 0) == PM4_OK && f->ibs == 0 && f->draws == 0);       /* blind */
    frame(f, 0);
    pm4_defer_t q; pm4_defer_reset(&q);
    void *dcb[3] = { top, 0, 0 }; uint32_t sz[3] = { 222 * 4, 0, 0 };
    ASSERT(pm4_defer_call(&q, 1, dcb, sz) == 1 && q.n == 1 && q.calls == 1);
    kick_written_late(30);                                                                   /* after the submit */
    static uint32_t flipbuf[16]; uint32_t *fp = flipbuf;
    *fp++ = PKT3(0x10, 0); *fp++ = 0; *fp++ = PKT3(0x2D, 1); *fp++ = 3; *fp++ = 2;           /* the flip DCB: 1 draw */
    ASSERT(pm4_defer_walk(f, &q) == PM4_OK && q.n == 0);
    pm4_call_begin(f);
    ASSERT(pm4_walk_entry(f, flipbuf, (uint32_t)(fp - flipbuf), 0) == PM4_OK);
    ASSERT(f->ibs == 30 && f->draws == 91 && f->calls == 2 && f->entries == 2 && f->abort == 0);
    printf("A deferred walk: submit-time walk 0 IBs / 0 draws, at the flip %u IBs / %u draws (%u calls)\n", f->ibs, f->draws, f->calls);
    /* calls keep their boundaries and order */
    frame(f, 0); pm4_defer_reset(&q);
    static uint32_t e0[8], e1[8], e2[8];
    e0[0] = PKT3(0x2D, 1); e1[0] = PKT3(0x2D, 1); e1[3] = PKT3(0x2D, 1); e2[0] = PKT3(0x10, 0);
    void *c1[2] = { e0, e1 }; uint32_t s1[2] = { 12, 24 };
    void *c2[1] = { e2 }; uint32_t s2[1] = { 8 };
    ASSERT(pm4_defer_call(&q, 2, c1, s1) && pm4_defer_call(&q, 1, c2, s2));
    ASSERT(q.n == 3 && q.call[0] == 0 && q.call[1] == 0 && q.call[2] == 1 && q.entry[1] == 1 && q.entry[2] == 0);
    ASSERT(pm4_defer_walk(f, &q) == PM4_OK && f->calls == 2 && f->entries == 3 && f->draws == 3 && f->cur_entry == 0);
    /* no room */
    pm4_defer_reset(&q);
    void *many[PM4_DEFER_MAX + 1]; uint32_t msz[PM4_DEFER_MAX + 1];
    for (int i = 0; i <= PM4_DEFER_MAX; i++) { many[i] = e2; msz[i] = 8; }
    ASSERT(pm4_defer_call(&q, PM4_DEFER_MAX - 1, many, msz) == 1);
    ASSERT(pm4_defer_call(&q, 2, many, msz) == 0 && q.n == PM4_DEFER_MAX - 1);              /* nothing kept */
    ASSERT(pm4_defer_call(&q, 1, many, msz) == 1 && q.n == PM4_DEFER_MAX);
    /* bad entries: as the direct walk in gv_rewrite */
    frame(f, 0); pm4_defer_reset(&q);
    void *bad[2] = { e0, 0 }; uint32_t bsz[2] = { 12, 8 };
    ASSERT(pm4_defer_call(&q, 2, bad, bsz) && pm4_defer_walk(f, &q) == PM4_ABORT_BADPKT && f->draws == 1);
    frame(f, 0); pm4_defer_reset(&q);
    void *bad2[1] = { e0 }; uint32_t bsz2[1] = { 10 };
    ASSERT(pm4_defer_call(&q, 1, bad2, bsz2) && pm4_defer_walk(f, &q) == PM4_ABORT_BADPKT);
    printf("A calls / order / no room / bad entries passed\n");

    /* B: bad packets */
    static uint32_t ibbad[8], tb[64], tb2[16];
    ibbad[0] = PKT3(0x2D, 1); ibbad[1] = 3; ibbad[2] = 2; ibbad[3] = PKT3(0x10, 20);          /* runs past its IB */
    uint32_t *p = tb;
    p = put_ib(p, ibbad, 5, 0);                         /* nested level with a bad packet */
    uint32_t *e = mk_ib(40, 2); p = put_ib(p, ibs[40], (uint32_t)(e - ibs[40]), 0);   /* the next IB still walked */
    *p++ = PKT3(0x2D, 1); *p++ = 3; *p++ = 2;
    *p++ = PKT3(0x69, 30);                              /* top level: the last packet runs past (CUSA08519 dw 220) */
    uint32_t ntb = (uint32_t)(p - tb);
    tb2[0] = PKT3(0x2D, 1); tb2[1] = 3; tb2[2] = 2; tb2[3] = 0x40000000u; tb2[4] = PKT3(0x2D, 1); tb2[5] = 3; tb2[6] = 2;   /* type 1 */
    frame(f, 0);
    pm4_call_begin(f);
    ASSERT(pm4_walk_entry(f, tb, ntb, 0) == PM4_OK);
    ASSERT(pm4_walk_entry(f, tb2, 7, 1) == PM4_OK);
    ASSERT(f->abort == 0 && f->badpkt == 3 && f->bad_hdr == PKT3(0x10, 20) && f->draws == 1 + 2 + 1 + 1 && f->ibs == 2);
    frame(f, 1);                                        /* tracking: abort as before */
    pm4_call_begin(f);
    ASSERT(pm4_walk_entry(f, tb, ntb, 0) == PM4_ABORT_BADPKT && f->draws == 1);
    ASSERT(pm4_walk_entry(f, tb2, 7, 1) == PM4_ABORT_BADPKT && f->badpkt == 0);
    frame(f, 1);
    pm4_call_begin(f);
    ASSERT(pm4_walk_entry(f, tb2, 7, 0) == PM4_ABORT_BADPKT && f->draws == 1);
    uint32_t ni, nd;
    ASSERT(pm4_top_count(top, 222, &ni, &nd) > 30 && ni == 30 && nd == 0);
    ASSERT(pm4_top_count(tb, ntb, &ni, &nd) == 3 && ni == 2 && nd == 1);
    printf("B bad packets: discovery ends only the IB level (3 skipped, the rest walked), tracking aborts; top count\n");
    return 0;
}
"""


def between(start: str, end: str) -> str:
    s = GV.find(start)
    assert s >= 0, start
    e = GV.find(end, s)
    assert e > s, end
    return GV[s:e]


LATE_MAIN = COMMON + r"""
extern void *calloc(size_t, size_t);
static char logbuf[1 << 15]; static size_t logn = 0;
static void lg(const char *fmt, ...)
{
    char line[1024];
    va_list a; va_start(a, fmt); int n = _vsnprintf(line, sizeof(line) - 1, fmt, a); va_end(a);
    if (n < 0) n = (int)sizeof(line) - 1;
    line[n] = 0;
    printf("  lg: %s", line);
    if (logn + (size_t)n + 1 < sizeof(logbuf)) { memcpy(logbuf + logn, line, (size_t)n); logn += (size_t)n; logbuf[logn] = 0; }
}
static uint64_t sim_now = 5000000u;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
static int pm4_readable(const void *p, size_t n, void *u) { (void)u; (void)n; return p != 0; }
static char g_title[16] = "CUSA08519", g_appver[8] = "01.32";
static struct { pm4_frame_t pf; pm4_defer_t dq; } R;
""" + "#define GV_DIR \"@OUT@\"\n" + "@LATE@" + r"""
static void scan_frame(int late_ibs)
{
    frame(&R.pf, 0);
    pm4_defer_reset(&R.dq);
    kick_at_submit();
    void *dcb[1] = { top }; uint32_t sz[1] = { 222 * 4 };
    ASSERT(pm4_defer_call(&R.dq, 1, dcb, sz));
    late_submit(dcb, sz);
    sim_now += 20000u;
    kick_written_late(late_ibs);
    late_flip(); pm4_defer_walk(&R.pf, &R.dq); late_after();
}
int main(void)
{
    char line[160];
    /* decode */
    static uint32_t pk[16];
    pk[0] = PKT3(0x3F, 2); pk[1] = 0x12345600u; pk[2] = 0x8; pk[3] = 77u | (1u << 20);
    ASSERT(late_decode(pk, 4, line, sizeof(line)) == 4 && !strcmp(line, "INDIRECT_BUFFER 4 dw: ib 0812345600 size 77 dw CHAIN"));
    pk[0] = PKT3(0x3C, 5); pk[1] = 0x13; pk[2] = 0xABCD0000u; pk[3] = 0x9; pk[4] = 1; pk[5] = 0xFF; pk[6] = 4;
    ASSERT(late_decode(pk, 7, line, sizeof(line)) == 7 &&
           !strcmp(line, "WAIT_REG_MEM 7 dw: func 3 memory me addr 09abcd0000 ref 00000001 mask 000000ff poll 4"));
    pk[0] = PKT3(0x59, 0); pk[1] = 0x80000000u;
    ASSERT(late_decode(pk, 2, line, sizeof(line)) == 2 && !strcmp(line, "REWIND 2 dw: 80000000"));
    pk[0] = PKT3(0x49, 4); pk[1] = 0x14;
    ASSERT(late_decode(pk, 6, line, sizeof(line)) == 6 && !strcmp(line, "RELEASE_MEM 6 dw: event 0x14"));
    pk[0] = PKT3(0x69, 30);
    ASSERT(late_decode(pk, 2, line, sizeof(line)) == 2 && strstr(line, "SET_CONTEXT_REG (op 0x69) 32 dw: RUNS PAST THE BUFFER (2 dw left)"));
    pk[0] = PKT3(0x10, 0x3FFF);
    ASSERT(late_decode(pk, 3, line, sizeof(line)) == 1 && !strcmp(line, "NOP (1 dword)"));
    pk[0] = 0x80000000u;
    ASSERT(late_decode(pk, 3, line, sizeof(line)) == 1 && !strcmp(line, "type2 filler"));
    printf("C decode: IB / WAIT_REG_MEM / REWIND / RELEASE_MEM / runs past / 1-dword NOP / type 2\n");

    /* menu frames first (NP4: the first 3 scans were the menu): not reported */
    scan_frame(0);
    ASSERT(g_late.state == 0 && g_late.n == 0);
    scan_frame(5);                                       /* 15 draws, 5 IBs: not a game frame, not 0 IBs */
    ASSERT(g_late.state == 0 && g_late.n == 0);
    late_report();
    ASSERT(logn == 0);
    /* a game frame whose IB calls were written after the submit */
    scan_frame(30);
    ASSERT(g_late.state == 2 && g_late.n == 1 && g_late.n_game == 1);
    late_report();
    ASSERT(g_late.state == 0);
    ASSERT(strstr(logbuf, "GVP late: changed 120 dw, IBs 0->30, draws 0->0 (top-level entry 222 dw at "));
    ASSERT(strstr(logbuf, "submit->flip 20000 us; deferred walk at the flip: 30 IBs, 90 draws, "));
    ASSERT(strstr(logbuf, "abort 0; game frame) -> scan_raw_0.txt"));
    /* after a game frame: a 0-IB frame is reported for comparison */
    logn = 0; logbuf[0] = 0;
    scan_frame(0);
    late_report();
    ASSERT(strstr(logbuf, "GVP late: changed 0 dw, IBs 0->0, draws 0->0") &&
           strstr(logbuf, "0 IBs after a game frame) -> scan_raw_1.txt"));
    scan_frame(5); ASSERT(g_late.state == 0);            /* neither */
    scan_frame(10); late_report();                       /* 30 draws: game frames 2 and 3 */
    scan_frame(10); late_report();
    logn = 0; logbuf[0] = 0;
    scan_frame(10);                                      /* game quota full */
    ASSERT(g_late.state == 0 && g_late.n_game == 3);
    scan_frame(0); late_report();                        /* the second 0-IB frame */
    ASSERT(strstr(logbuf, "-> scan_raw_4.txt") && g_late.n == 5 && g_late.n_zero == 2);
    logn = 0; logbuf[0] = 0;
    scan_frame(0); scan_frame(30);                       /* all reports made: no more copies */
    ASSERT(g_late.state == 0 && g_late.n == 5);
    late_report();
    ASSERT(logn == 0);
    /* a frame that ends without the flip walk does not leave a half report */
    g_late.n = g_late.n_game = g_late.n_zero = 0;
    frame(&R.pf, 0); pm4_defer_reset(&R.dq);
    void *dcb[1] = { top }; uint32_t sz[1] = { 222 * 4 };
    ASSERT(pm4_defer_call(&R.dq, 1, dcb, sz)); late_submit(dcb, sz);
    ASSERT(g_late.state == 1);
    late_after();                                        /* no flip copy: not published */
    ASSERT(g_late.state == 1);
    for (int k = 0; k < 5; k++) {
        char pth[160];
        snprintf(pth, sizeof(pth), GV_DIR "/scan_raw_%d.txt", k);
        const char *t = mem_file(pth);
        ASSERT(t != 0);
        printf("=== %s\n%s=== end\n", pth, t);
    }
    printf("C late report: menu frames skipped, %u game frames + %u 0-IB frames after a game frame, scan_raw_0..4\n", GV_LATE_N, GV_LATE_ZERO);
    return 0;
}
"""


def static_checks() -> None:
    rw = between("uint32_t gv_rewrite(", "\nuint32_t *gv_emit_eof(")
    d = rw.index("if (R.mode == PM4_FULL) {")
    assert d < rw.index("pm4_call_begin(&R.pf);"), "deferral before the walk of this call"
    blk = rw[d:rw.index("pm4_call_begin(&R.pf);")]
    assert "if (!is_flip && !R.dq_off)" in blk and "pm4_defer_call(&R.dq, count, dcb, dcbSz)" in blk and "goto out;" in blk
    assert "pm4_defer_walk(&R.pf, &R.dq)" in blk, "the flip call walks the kept calls first"
    assert rw.index("if (!R.mode || R.pf.abort || g_freeze) goto out;") < d
    fe = between("void gv_frame_end(void)", "\nvoid gv_slot_stats(")
    assert re.search(r"R\.begun && R\.mode == PM4_FULL && R\.dq\.n\).*?pm4_defer_walk\(&R\.pf, &R\.dq\)", fe, re.S)
    assert fe.index("pm4_defer_walk") < fe.index("memcpy(&g_scan, &R.pf, sizeof(g_scan));"), "walk before the scan copy"
    fb = between("static void frame_begin(void)", "\nstatic void cs_now(")
    assert "pm4_defer_reset(&R.dq); R.dq_off = 0;" in fb
    assert "late_report();" in between("static void probe_scan(void)", "\n}\n") and "late_report();" in between("static void process_scan(void)", "\n}\n")
    # tracking frames: the fast track and the walk loop are reached exactly as before when R.mode != PM4_FULL
    assert rw.count("R.mode == PM4_FULL") == 2
    print("D gv.c glue: deferral only for scan frames without tracking, flip walks the kept calls first, gv_frame_end "
          "walks the rest, frame_begin resets, reports on the IO thread")


def run(name: str, body: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    for k, v in INC.items():
        (OUT / k).write_text(v, encoding="utf-8")
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(OUT), "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print("\n".join(x for x in r.stdout.splitlines() if x[:2] in ("A ", "B ", "C ")) if r.returncode == 0
          else r.stdout[-5000:])
    assert r.returncode == 0, f"{name}: exit {r.returncode} {r.stderr[-2000:]}"
    return r.stdout


def main() -> None:
    run("pm4_defer", PM4_MAIN.replace("(pm4_frame_t *)calloc_frame()", "(pm4_frame_t *)calloc(1, sizeof(pm4_frame_t))")
        .replace("int main(void)", "extern void *calloc(size_t, size_t);\nint main(void)", 1))
    late = between("// ---- gvp late: diagnostics", "// ---- gvp late end")
    text = run("gvp_late", LATE_MAIN.replace("@OUT@", "/data/bb_probe").replace("@LATE@", late))
    files = dict(re.findall(r"=== (\S+)\n(.*?)=== end\n", text, re.S))
    raw = files["/data/bb_probe/scan_raw_0.txt"]
    assert "title CUSA08519 ver 01.32: top-level entry" in raw and "changed 120 dw" in raw
    sub, flip = raw.split("--- at the flip")
    assert "--- at the submit" in sub and "WAIT_REG_MEM 7 dw: func 3 memory me" in sub and "INDIRECT_BUFFER" not in sub
    assert flip.count("INDIRECT_BUFFER 4 dw: ib ") == 30 and "NOP 2 dw: 00000000" in flip
    assert all(f"/data/bb_probe/scan_raw_{k}.txt" in files for k in range(5))
    print("C scan_raw_0.txt: decode of the submit copy (no IB) and of the flip copy (30 INDIRECT_BUFFER)")
    static_checks()
    print("test_gvp_late: all checks passed")


if __name__ == "__main__":
    main()
