#!/usr/bin/env python3
"""Canvas build scanner (gv.c, depth_fg / mv_fg, IO thread): review items 5 and 6 of CODE_REVIEW (6b3fe7b).

Runs the real probe_tick, mv_score, mv_collect, mvfg_pick, gv_zfg_invalid and gv_mvfg_invalid of gv.c on the host
(clang -> LLVM bitcode -> lli) with a simulated clock, a simulated submit thread (a requested scan is walked on the
next tick) and a stub probe_scan that feeds a scripted target table to the real mv_collect / mvfg_pick.

Item 5 (a full walk of a frame, ~7-10 ms on the game's submit thread):
 1. no target ever: the first scans keep the 2 s cadence, then the pause between empty scans doubles up to a cap
    of 10 s (review of e461256: CUSA08519 sees the game frame rarely, long pauses would miss it).
 2. target found at once: one scan, then the 120 s refresh (unchanged).
 3. a target that appears late is still found within the cap.
 4. target dropped by the canvas (gv_zfg_invalid): rescans at most every 10 s as before (the first at once when the
    last scan is older), then the pauses grow.
 5. gv_probe_idle(1) (the canvas cannot use the result: FG off, canvas faulted): no frame-generator scans at all;
    gv_probe_idle(0) scans again within 2 s. Diagnostics (depth_probe lists the title) keep their 10 s table.
Item 6 (mv_fg): an address the canvas check failed is not picked again for 60 s (then it may come back: the canvas
 still turns the vectors off after 3 failures). A candidate the walker saw in an earlier scan stays eligible
 (review of e461256): in CUSA08519 the walker sees the game frame rarely (trace_p3c.txt:282-283, "seen 1 last scan 195",
 "found 2, lost 1"), the target comes back only from the cached candidate.
 7. CUSA08519: target seen in one scan only, dropped by the canvas, found again from the cache when its ban ends;
    scans stay <= 10 s apart while the only candidate is banned.
"""
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")


def between(start: str, end: str) -> str:
    s = GV.find(start)
    assert s >= 0, start
    e = GV.find(end, s)
    assert e > s, end
    return GV[s:e]


def fn(name: str, optional: bool = False) -> str:
    m = re.search(r"^(?:static\s+)?[^\n(]+\b" + name + r"\([^\n]*\)\n\{", GV, re.M)
    if not m:
        assert optional, f"{name} not in gv.c"
        return ""
    pos = GV.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (GV[end] == "{") - (GV[end] == "}")
        end += 1
    return GV[m.start():end] + "\n"


DECLS = between("#define PD_SLOTS", "// descriptors (same encodings")
PSTRUCT = between("#define PD_DIR", "static const char *pdz_name")
WIDE = between("// ---- gv_wide: IO thread", "// ---- gv_wide end") if "// ---- gv_wide: IO thread" in GV else ""

HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include "pm4scan.h"
extern int printf(const char *, ...);
extern int _snprintf(char *, size_t, const char *, ...);
#define snprintf _snprintf
extern size_t strlen(const char *);
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define GV_DIR "/data/bb_probe"
typedef struct { int dummy; } FILE;
static FILE *fopen(const char *p, const char *m) { (void)p; (void)m; return 0; }
static int fprintf(FILE *f, const char *fmt, ...) { (void)f; (void)fmt; return 0; }
static int fclose(FILE *f) { (void)f; return 0; }
static uint64_t sim_now = 0;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
static int sceKernelOpen(const char *p, int f, int m) { (void)p; (void)f; (void)m; return -1; }
static int sceKernelClose(int fd) { (void)fd; return 0; }
static int sceKernelUnlink(const char *p) { (void)p; return 0; }
static int log_quiet = 1;
static void lg(const char *fmt, ...) { if (!log_quiet) printf("  lg: %s", fmt); }
const char *pm4_fmt_name(uint32_t depth, uint32_t fmt) { (void)depth; (void)fmt; return "fmt"; }
const char *pm4_num_name(uint32_t num) { (void)num; return "num"; }
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *tile, uint32_t *pitch) { (void)r; (void)tile; (void)pitch; return 0; }
static char g_title[16] = "CUSA00000";
static uint32_t g_dw = 1920, g_dh = 1080;
static volatile int g_scan_state = 0;
static pm4_frame_t g_scan;
#include "gvwide.c"   /* gv_wide (gvwide.h): the V struct and the gv_wide block of gv.c */
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
"""

SIM = r"""
static void probe_tick(void);
static void probe_drain(uint64_t now) { (void)now; }
static void probe_start_dump(uint64_t now) { (void)now; }
static double pd_ms(uint64_t t) { (void)t; return 0.0; }

/* ---- scripted scanner: what the walker would find in the scanned frame ---- */
static int sim_depth = 0;                 /* the frame has a capturable depth target */
static pm4_rt_t sim_rt[4]; static uint32_t sim_nrt = 0;
static uint64_t sim_scan_t[4096]; static uint32_t sim_nscan = 0;
static void probe_scan(void)
{
    P.scans++;
    sim_scan_t[sim_nscan++] = sim_now;
    pm4_frame_t *f = &g_scan;
    f->nrt = sim_nrt;
    for (uint32_t i = 0; i < sim_nrt; i++) f->rt[i] = sim_rt[i];
    if (g_mv || g_mvfg) mv_collect(f);
    if (g_mvfg) mvfg_pick();
    if (sim_depth && g_zfg) {
        if (!Z.ok) { Z.gen += 2u; Z.ok = 1; Z.addr = 0x800000000ull; Z.w = 1920; Z.h = 1080; Z.found++; }
        Z.want_scan = 0;
    }
}
static pm4_rt_t mv_target(uint64_t base)
{
    pm4_rt_t r;
    memset(&r, 0, sizeof(r));
    r.base = base; r.d.fmt = 5; r.d.num = 7; r.d.pitch = 1920; r.d.alloc_h = 1088; r.d.tile = 13;
    r.w = 1920; r.h = 1080; r.draws = 100; r.zdraws = 10; r.flags = PM4RT_SAMPLED; r.slot_mask = 2;
    return r;
}
static void sim_reset(int zfg, int mvfg, int diag)
{
    memset(&P, 0, sizeof(P)); memset((void *)&Z, 0, sizeof(Z)); memset((void *)&V, 0, sizeof(V));
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    g_zfg = zfg; g_mvfg = mvfg; g_probe_diag = diag; g_mv = 0; g_scan_state = 0;
    sim_depth = 0; sim_nrt = 0; sim_nscan = 0; sim_now = 1000000u;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0;
}
/* the IO thread ticks every 10 ms; a requested scan is walked by the submit thread on the next tick */
static void sim_run(uint64_t us)
{
    uint64_t end = sim_now + us;
    while (sim_now < end) {
        if (g_scan_state == 1) g_scan_state = 2;
        probe_tick();
        sim_now += 10000u;
    }
}
static uint32_t scans_between(uint64_t t0, uint64_t t1)
{
    uint32_t n = 0;
    for (uint32_t i = 0; i < sim_nscan; i++) n += sim_scan_t[i] >= t0 && sim_scan_t[i] < t1;
    return n;
}
static uint64_t max_gap(uint32_t from)
{
    uint64_t g = 0;
    for (uint32_t i = from + 1u; i < sim_nscan; i++) if (sim_scan_t[i] - sim_scan_t[i - 1u] > g) g = sim_scan_t[i] - sim_scan_t[i - 1u];
    return g;
}
"""

CORE_MAIN = r"""
int main(void)
{
    /* 1. no target ever */
    sim_reset(1, 0, 0);
    uint64_t t0 = sim_now;
    sim_run(600000000u);
    printf("no target, 600 s: %u scans (old cadence: one every 2 s), longest pause %.0f s\n", sim_nscan, max_gap(0) / 1e6);
    ASSERT(scans_between(t0, t0 + 9000000u) >= 4u);          /* the start keeps the 2 s cadence */
    ASSERT(sim_nscan >= 55u && sim_nscan <= 70u);
    ASSERT(max_gap(0) <= 10100000u);                          /* cap: never more than 10 s between scans */
    ASSERT(scans_between(sim_now - 130000000u, sim_now) >= 2u);   /* still scanning at the end */

    /* 2. target at once: the 120 s refresh, as before */
    sim_reset(1, 0, 0);
    sim_depth = 1;
    sim_run(600000000u);
    printf("target at once, 600 s: %u scans\n", sim_nscan);
    ASSERT(Z.ok && sim_nscan >= 5u && sim_nscan <= 6u && max_gap(0) >= 119000000u);

    /* 3. late target (after 300 s of menus) */
    sim_reset(1, 0, 0);
    sim_run(300000000u);
    uint64_t t_on = sim_now;
    sim_depth = 1;
    sim_run(70000000u);
    ASSERT(Z.ok && Z.found == 1u);
    uint32_t i_found = 0;
    for (uint32_t i = 0; i < sim_nscan; i++) if (sim_scan_t[i] >= t_on) { i_found = i; break; }
    printf("late target: found %.1f s after it appeared\n", (sim_scan_t[i_found] - t_on) / 1e6);
    ASSERT(sim_scan_t[i_found] - t_on <= 10100000u);
    uint32_t n_found = sim_nscan;
    sim_run(240000000u);
    ASSERT(sim_nscan - n_found <= 2u);                        /* refresh cadence after the find */

    /* 4. target dropped by the canvas: rescans at most every 10 s, then growing pauses */
    sim_reset(1, 0, 0);
    sim_depth = 1;
    sim_run(50000000u);
    ASSERT(Z.ok);
    sim_depth = 0;
    gv_zfg_invalid(Z.gen);
    uint64_t t_inv = sim_now; uint32_t n_inv = sim_nscan;
    sim_run(600000000u);
    ASSERT(sim_nscan > n_inv);
    printf("dropped target: first rescan after %.1f s, %u scans in 600 s\n", (sim_scan_t[n_inv] - t_inv) / 1e6, sim_nscan - n_inv);
    /* 'at most every 10 s': the last scan was 50 s ago, so the rescan comes at once (as on the base) */
    ASSERT(sim_scan_t[n_inv] - t_inv <= 100000u);
    ASSERT(sim_scan_t[n_inv + 1u] - sim_scan_t[n_inv] >= 9900000u && sim_scan_t[n_inv + 1u] - sim_scan_t[n_inv] <= 10100000u);
    ASSERT(sim_nscan - n_inv <= 61u && max_gap(n_inv) <= 10100000u);   /* the 10 s of the base */

    /* 5b. diagnostics (depth_probe lists the title): the 10 s table, unchanged */
    sim_reset(1, 0, 1);
    sim_run(600000000u);
    ASSERT(sim_nscan >= 58u && sim_nscan <= 61u);

    /* 6. mv_fg: stale candidates and failed addresses */
    const uint64_t A = 0x8c2610000ull, B = 0x8d0000000ull;
    sim_reset(1, 1, 0);
    sim_depth = 1;
    sim_rt[0] = mv_target(A); sim_nrt = 1;
    sim_run(3000000u);
    ASSERT(V.ok && V.addr == A);
    gv_mvfg_invalid();                                        /* canvas check failed (CUSA08519-like) */
    uint64_t t_banA = sim_now;
    sim_nrt = 0;                                              /* menu: no 16_16 target in the frame */
    uint32_t n0 = sim_nscan;
    while (sim_nscan == n0) sim_run(10000u);
    printf("mv_fg: after the failed check the menu scan picks %s\n", V.ok ? "the failed address again" : "nothing");
    ASSERT(!V.ok);                                            /* A is banned */
    sim_rt[0] = mv_target(A); sim_rt[1] = mv_target(B); sim_nrt = 2;
    n0 = sim_nscan;
    while (sim_nscan == n0) sim_run(10000u);
    printf("mv_fg: A (failed) and B in the scan -> %s\n", V.ok ? (V.addr == B ? "B" : "A") : "none");
    ASSERT(V.ok && V.addr == B);                              /* the failed address is skipped */
    gv_mvfg_invalid();                                        /* B fails too */
    sim_rt[0] = mv_target(A); sim_nrt = 1;
    while (!V.ok && sim_now < t_banA + 300000000u) sim_run(10000u);
    printf("mv_fg: A picked again %.1f s after its failure\n", (sim_now - t_banA) / 1e6);
    ASSERT(V.ok && V.addr == A && sim_now >= t_banA + 60000000u && sim_now <= t_banA + 125000000u);

    /* 7. CUSA08519 (trace_p3c.txt:282-283): the walker sees the target in one scan only, then 0 targets */
    sim_reset(1, 1, 0);
    sim_depth = 1;
    sim_rt[0] = mv_target(A); sim_nrt = 1;
    sim_run(1000000u);
    ASSERT(V.ok && V.addr == A);
    sim_nrt = 0;
    sim_run(100000000u);
    ASSERT(V.ok && V.addr == A);
    gv_mvfg_invalid();
    uint64_t t_inv8 = sim_now; uint32_t n_inv8 = sim_nscan;
    sim_run(59000000u);
    ASSERT(!V.ok);                                            /* banned for 60 s */
    while (!V.ok && sim_now < t_inv8 + 200000000u) sim_run(10000u);
    printf("CUSA08519-like: target dropped, found again from the cached candidate %.1f s later (found %u, lost %u), "
           "longest pause %.1f s\n", (sim_now - t_inv8) / 1e6, V.found, V.lost, max_gap(n_inv8) / 1e6);
    ASSERT(V.ok && V.addr == A && V.found == 2u && V.lost == 1u);
    ASSERT(sim_now >= t_inv8 + 60000000u && sim_now <= t_inv8 + 71000000u);
    ASSERT(max_gap(n_inv8) <= 10100000u);

    printf("scanner (items 5, 6): all checks passed\n");
    return 0;
}
"""

IDLE_MAIN = r"""
int main(void)
{
    sim_reset(1, 0, 0);
    sim_run(20000000u);
    uint32_t n0 = sim_nscan;
    gv_probe_idle(1);
    sim_run(600000000u);
    printf("idle (canvas not running), 600 s: %u frame-generator scans\n", sim_nscan - n0);
    ASSERT(sim_nscan == n0);
    gv_probe_idle(0);
    uint64_t t1 = sim_now;
    sim_run(2100000u);
    ASSERT(sim_nscan >= n0 + 1u && sim_scan_t[n0] - t1 <= 2100000u);
    /* diagnostics ignore the idle flag */
    sim_reset(1, 0, 1);
    gv_probe_idle(1);
    sim_run(100000000u);
    ASSERT(sim_nscan >= 9u);
    gv_probe_idle(0);
    printf("scanner idle (item 5): all checks passed\n");
    return 0;
}
"""


def build_and_run(name: str, body: str) -> None:
    out = ROOT / "build" / "tests" / "cvfix"
    out.mkdir(parents=True, exist_ok=True)
    src = out / f"{name}.c"
    bc = out / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)


def main() -> None:
    funcs = (fn("probe_pause_us", optional=True) + fn("mv_score") + fn("mv_collect") + WIDE + fn("mvfg_pick"))
    common = HARNESS + DECLS + PSTRUCT + funcs + fn("gv_zfg_invalid") + fn("gv_mvfg_invalid") + SIM + fn("probe_tick")
    failed = []
    for name, body in (("cvfix_scanner", common + CORE_MAIN),
                       ("cvfix_scanner_idle", common + fn("gv_probe_idle", optional=True) + IDLE_MAIN)):
        try:
            build_and_run(name, body)
        except subprocess.CalledProcessError as e:
            failed.append(f"{name}: {e}")
    assert not failed, "; ".join(failed)


if __name__ == "__main__":
    main()
