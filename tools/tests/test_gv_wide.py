#!/usr/bin/env python3
"""gv_wide: wider game-vector gate of the canvas (flag file /data/bb_probe/gv_wide, default off).

A. gvwide.c (pure C) on the host: eligibility of a target (16_16 UNORM / SNORM / FLOAT, 1/2 .. 2 x display, score),
   decode hypotheses (dec= token, classic profile, usual encodings), tokens, profile text, T# check, the zero-vector
   check of the canvas.
B. gv.c glue on the host (real mv_score / mv_collect / mvfg_pick / gv_mvfg_target / gv_mvfg_invalid + the gv_wide
   block): with the flag a 960x540 FLOAT candidate is taken with decode 'px', a failed canvas check moves to the next
   decode of the same address, after the last one the address is banned for 60 s; a standard target still wins and
   runs the standard path; without the flag nothing changes.
C. bit-equivalence without the flag: the same functions of gv.c at 3121338 (the build on the console) and of the
   working tree run the same 6000 random steps (scans with random targets, failed checks, target reads, time);
   the logs, the cached target and every T# / address / size / scale returned must be identical.
D. canvas (F4 first: against d092dc3 only the code of the pcnet kernels that read the game vector changed, memory
   sizes equal; then on d092dc3's files:) every shader binary and every plan value of 3121338 is unchanged (only the offsets of the variant passes
   after the main code move, inside the same 64 KB rounding: pool, FlexibleMemory block and pc-lite sizes equal);
   gmv_splat_w fits the main code region; the real canvas_build dispatches gmv_splat_w and writes the decode only for
   a gv_wide target, and leaves the table, the code region and the order as before otherwise.
"""
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "gv_wide"
BASE = "3121338"   # the merge the console build 3d21df9c comes from


def git_show(path: str, rev: str = BASE) -> str:
    # the base files come from git: this checkout, or VCFG_GIT_DIR when the tree is a 'git archive' export
    repo = os.environ.get("VCFG_GIT_DIR", str(ROOT))
    r = subprocess.run(["git", "-C", repo, "show", f"{rev}:{path}"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, f"git show {rev}:{path} in {repo} failed (an export? set VCFG_GIT_DIR): {r.stderr.strip()}"
    return r.stdout


def between(text: str, start: str, end: str) -> str:
    s = text.find(start)
    assert s >= 0, start
    e = text.find(end, s)
    assert e > s, end
    return text[s:e]


def fn(text: str, name: str) -> str:
    m = re.search(r"^(?:static\s+)?[^\n(]+\b" + name + r"\([^)]*\)\n\{", text, re.M)   # signature may wrap
    assert m, f"{name} not found"
    pos = text.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[m.start():end] + "\n"


def run_c(name: str, body: str, defines=()) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / f"{name}.c"
    bc = OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    *[f"-D{d}" for d in defines], "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)],
                   check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:])
        print(r.stderr[-4000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


LIBC = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
extern int printf(const char *, ...);
extern int _snprintf(char *, size_t, const char *, ...);
#define snprintf _snprintf
extern size_t strlen(const char *);
extern int vprintf(const char *, va_list);
extern int sscanf(const char *, const char *, ...);
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int memcmp(const void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern size_t strlen(const char *);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
"""

# ---------------------------------------------------------------------------------------------------------------
UNIT = LIBC + r"""
#include "gvwide.c"
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
static int near(float a, float b) { float d = a - b; return d < 1e-3f && d > -1e-3f; }
int main(void)
{
    /* eligibility: CUSA05571-like half-resolution FLOAT (score 70), CUSA00411-like display FLOAT aliased (50) */
    ASSERT(gvw_eligible(0, 5, 7, 960, 540, 0x100, 70, 1920, 1080) == GVW_OK);
    ASSERT(gvw_eligible(0, 5, 7, 1920, 1080, 0x100, 50, 1920, 1080) == GVW_OK);
    ASSERT(gvw_eligible(0, 5, 7, 1920, 1080, 0x120, 50, 1920, 1080) == GVW_FLAGS);   /* review B3: ALIASED (CUSA00411) */
    ASSERT(gvw_eligible(0, 5, 0, 1920, 1080, 0x100, 60, 1920, 1080) == GVW_OK);      /* UNORM (CUSA10123-like) */
    ASSERT(gvw_eligible(0, 5, 1, 1920, 1080, 0x100, 60, 1920, 1080) == GVW_OK);      /* SNORM */
    ASSERT(gvw_eligible(0, 5, 7, 2560, 1440, 0x100, 60, 1920, 1080) == GVW_OK);      /* CUSA03448-like 2560 target */
    ASSERT(gvw_eligible(0, 5, 7, 1408, 792, 0x100, 60, 1920, 1080) == GVW_OK);       /* CUSA02299-like DRS target */
    ASSERT(gvw_eligible(1, 3, 7, 1920, 1080, 0, 99, 1920, 1080) == GVW_DEPTH);
    ASSERT(gvw_eligible(0, 12, 7, 1920, 1080, 0, 99, 1920, 1080) == GVW_FMT);
    ASSERT(gvw_eligible(0, 5, 4, 1920, 1080, 0, 99, 1920, 1080) == GVW_NUM);
    ASSERT(gvw_eligible(0, 5, 5, 1920, 1080, 0, 99, 1920, 1080) == GVW_NUM);
    ASSERT(gvw_eligible(0, 5, 7, 480, 270, 0, 99, 1920, 1080) == GVW_SMALL);
    ASSERT(gvw_eligible(0, 5, 7, 959, 540, 0, 99, 1920, 1080) == GVW_SMALL);
    ASSERT(gvw_eligible(0, 5, 7, 3841, 2160, 0, 99, 1920, 1080) == GVW_BIG);
    ASSERT(gvw_eligible(0, 5, 7, 1920, 1080, 0x80, 99, 1920, 1080) == GVW_FLAGS);
    ASSERT(gvw_eligible(0, 5, 7, 1920, 1080, 0x200, 99, 1920, 1080) == GVW_FLAGS);
    ASSERT(gvw_eligible(0, 5, 7, 1920, 1080, 0, 39, 1920, 1080) == GVW_SCORE);
    ASSERT(!strcmp(gvw_std_reason(0, 5, 7, 960, 540, 70, 1920, 1080, 90), "not display size"));
    ASSERT(!strcmp(gvw_std_reason(0, 5, 7, 1920, 1080, 50, 1920, 1080, 90), "score"));
    ASSERT(!strcmp(gvw_std_reason(0, 5, 0, 1920, 1080, 95, 1920, 1080, 90), "not FLOAT"));
    ASSERT(!strcmp(gvw_std_reason(0, 5, 7, 1920, 1080, 95, 1920, 1080, 90), ""));

    /* hypotheses */
    gvw_cfg_t c; memset(&c, 0, sizeof(c));
    gvw_dec_t h[GVW_MAXH];
    int n = gvw_hyps(&c, 5, 7, 1024, 1920, 1080, h, GVW_MAXH);
    ASSERT(n == 6 && !strcmp(h[0].name, "px") && near(h[0].ax, 1) && near(h[0].ay, 1) && h[0].bx == 0 && h[0].by == 0);
    ASSERT(!strcmp(h[5].name, "+ndc") && near(h[5].ax, 960) && near(h[5].ay, -540) && h[5].bx == 0 && h[5].by == 0);   /* gvwalk */
    ASSERT(!strcmp(h[1].name, "uv") && near(h[1].ax, 1920) && near(h[1].ay, 1080));
    ASSERT(!strcmp(h[2].name, "-px") && near(h[2].ax, -1));
    n = gvw_hyps(&c, 5, 1, 1920, 1920, 1080, h, GVW_MAXH);
    ASSERT(n == 4 && !strcmp(h[0].name, "uv"));                  /* SNORM: no pixel units */
    n = gvw_hyps(&c, 5, 0, 1920, 1920, 1080, h, GVW_MAXH);
    ASSERT(n == 2 && near(h[0].ax * .5f + h[0].bx, 0) && near(h[0].ay * .5f + h[0].by, 0));   /* UNORM: 0.5 = no motion */
    ASSERT(near(h[1].ax * .5f + h[1].bx, 0) && h[1].ax < 0);
    ASSERT(gvw_hyps(&c, 5, 7, 1024, 1920, 1080, h, 2) == 2);
    /* tokens */
    ASSERT(gvw_token(&c, "dec=1920:-1080:0.5:0", 20) == 1 && c.forced && near(c.force.ax, 1920) && near(c.force.ay, -1080)
           && near(c.force.bx, .5f) && c.force.by == 0);
    n = gvw_hyps(&c, 5, 0, 1920, 1920, 1080, h, GVW_MAXH);
    ASSERT(n == 1 && !strcmp(h[0].name, "dec") && near(h[0].ax, 1920));
    gvw_cfg_t c2; memset(&c2, 0, sizeof(c2));
    ASSERT(gvw_token(&c2, "dec=1:2:3", 9) == 0 && !c2.forced);
    ASSERT(gvw_token(&c2, "dec=1:2:3:4:5", 13) == 0 && !c2.forced);
    ASSERT(gvw_token(&c2, "dec=1:x:3:4", 11) == 0 && !c2.forced);
    ASSERT(gvw_token(&c2, "walk=40", 7) == 1 && c2.walk_ms == 40);
    ASSERT(gvw_token(&c2, "walk=400", 8) == 1 && c2.walk_ms == 40);
    ASSERT(gvw_token(&c2, "walk=2", 6) == 1 && c2.walk_ms == 10);
    ASSERT(gvw_token(&c2, "walk=4x", 7) == 0);
    ASSERT(!c2.diag && gvw_token(&c2, "diag", 4) == 1 && c2.diag);      /* review B1: diagnostics only */
    c2.diag = 0;
    ASSERT(gvw_token(&c2, "CUSA00918", 9) == 0 && gvw_token(&c2, "mv", 2) == 0);
    /* classic profile (prof_write format), CUSA00918-like UV units */
    const char *prof =
        "; bb_probe velocity profile\nversion=1\ntitle=CUSA00000\napp_ver=01.00\nstate=accepted\nreason=calibrated\n"
        "vel_depth=0\nvel_fmt=5\nvel_num=7\nvel_pitch=1920\nvel_alloc_h=1088\nvel_tile=14\nvel_ordinal=0\nvel_swz=0\n"
        "capture=track\nax=1938.5\nbx=0\nay=1086.3\nby=0.02802\nr2x=0.99\nr2y=0.98\n";
    ASSERT(gvw_profile(&c2, prof) == 1 && c2.prof && c2.pfmt == 5 && c2.pnum == 7 && c2.ppitch == 1920);
    n = gvw_hyps(&c2, 5, 7, 1920, 1920, 1080, h, GVW_MAXH);
    ASSERT(n == 7 && !strcmp(h[0].name, "profile") && near(h[0].ax, 1938.5f) && near(h[0].by, .02802f) && !strcmp(h[1].name, "px"));
    for (int k = 0; k < n; k++) {                                    /* review: no uninitialised bytes after the name */
        size_t l = strlen(h[k].name);
        for (size_t q = l; q < sizeof(h[k].name); q++) ASSERT(h[k].name[q] == 0);
    }
    n = gvw_hyps(&c2, 5, 7, 1024, 1920, 1080, h, GVW_MAXH);        /* review: profile of another pitch is not used */
    ASSERT(n == 6 && !strcmp(h[0].name, "px"));
    n = gvw_hyps(&c2, 5, 0, 1920, 1920, 1080, h, GVW_MAXH);        /* the profile is for FLOAT only */
    ASSERT(n == 2 && strcmp(h[0].name, "profile"));
    gvw_cfg_t c3; memset(&c3, 0, sizeof(c3));
    char bad[1024];
    ASSERT(gvw_profile(&c3, "version=1\nstate=none\nvel_fmt=5\nvel_num=7\nax=1\nay=1\n") == 0 && !c3.prof);
    ASSERT(gvw_profile(&c3, "version=1\nstate=accepted\nvel_fmt=12\nvel_num=7\nax=1\nay=1\n") == 0);
    ASSERT(gvw_profile(&c3, "version=1\nstate=accepted\nvel_fmt=5\nvel_num=7\nvel_swz=1\nax=1\nay=1\n") == 0);
    ASSERT(gvw_profile(&c3, "version=1\nstate=accepted\nvel_fmt=5\nvel_num=7\nax=1\nay=1\nswap_xy=1\n") == 0);
    ASSERT(gvw_profile(&c3, "version=1\nstate=accepted\nvel_fmt=5\nvel_num=7\nax=1\n") == 0);
    ASSERT(gvw_profile(&c3, "version=1\nstate=accepted\nvel_fmt=5\nvel_num=0\nax=-228.51\nay=134.64\nbx=113.4\nby=-67.27\n") == 1
           && c3.pnum == 0 && near(c3.pdec.bx, 113.4f));            /* CUSA10123-like UNORM */
    (void)bad;
    /* T# check */
    ASSERT(gvw_target_ok(0, 5, 7, 960, 540, 1024, 576, 1920, 1080));
    ASSERT(gvw_target_ok(0, 5, 0, 1920, 1080, 1920, 1088, 1920, 1080));
    ASSERT(!gvw_target_ok(1, 5, 7, 1920, 1080, 1920, 1088, 1920, 1080));
    ASSERT(!gvw_target_ok(0, 5, 4, 1920, 1080, 1920, 1088, 1920, 1080));
    ASSERT(!gvw_target_ok(0, 5, 7, 1920, 1080, 1024, 1088, 1920, 1080));     /* pitch < width */
    ASSERT(!gvw_target_ok(0, 5, 7, 3840, 2160, 8192, 4096, 1920, 1080));     /* > 64 MB */
    /* zero vectors on a moving picture */
    float st[256];
    /* review B2: 'zero vectors on a changing picture' = most cells (>= 40 of 64) differ by > 0.05, < 8 move */
    for (int j = 0; j < 64; j++) { st[4*j] = .1f; st[4*j+1] = .1f; st[4*j+2] = 0.f; st[4*j+3] = .5f; }
    ASSERT(gvw_check(st) == 1);
    for (int j = 0; j < 64; j++) st[4*j+1] = .005f;
    ASSERT(gvw_check(st) == 0);                                     /* still picture */
    for (int j = 0; j < 64; j++) st[4*j+1] = j < 39 ? .1f : .01f;
    ASSERT(gvw_check(st) == 0);                                     /* a part of the picture changes (particles, a light) */
    for (int j = 0; j < 64; j++) st[4*j+1] = .04f;
    ASSERT(gvw_check(st) == 0);                                     /* a soft change everywhere (mean .04 > .03 before) */
    for (int j = 0; j < 64; j++) { st[4*j+1] = .1f; st[4*j+2] = j < 8 ? 2.f : 0.f; }
    ASSERT(gvw_check(st) == 0);                                     /* 8 moving cells: the standard verdict decides */
    printf("gvwide unit: eligibility, hypotheses, tokens, profile, T#, zero-vector check passed\n");
    return 0;
}
"""

# ---------------------------------------------------------------------------------------------------------------
VN_STUB = """#ifndef VN_STUB_DONE\n#define VN_STUB_DONE\n#include "vnotify.h"   /* work-notify: gv.c queues events */\nstatic int vn_ev_n[VN_KINDS];\nvoid vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }\n#endif\n"""
HARNESS = LIBC + r"""
#include "pm4scan.h"
#include "gvwide.h"
#define GV_DIR "/data/bb_probe"
#define GV_PROF_DIR GV_DIR "/profiles"
#define PROT_GPU_READ 0x10
static uint64_t sim_now = 1000000u;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
static void lg(const char *fmt, ...) { va_list a; va_start(a, fmt); printf("  lg: "); vprintf(fmt, a); va_end(a); }
const char *pm4_fmt_name(uint32_t depth, uint32_t fmt) { (void)depth; (void)fmt; return "fmt"; }
const char *pm4_num_name(uint32_t num) { return num == 7 ? "FLOAT" : num == 0 ? "UNORM" : num == 1 ? "SNORM" : "num"; }
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *tile, uint32_t *pitch) { if (!(r->flags & 0x100u)) return 0; *tile = r->d.tile; *pitch = r->d.pitch; return 1; }
static char g_title[16] = "CUSA00000";
static uint32_t g_dw = 1920, g_dh = 1080;
static int g_gv_neo = 0;
static uint32_t g_mcn = 0;
static int mem_ok(uintptr_t a, size_t n, int prot) { (void)n; (void)prot; return ((a >> 28) & 1u) == 0; }
#define mem_ok_canvas mem_ok
static pm4_frame_t g_scan;
"""

DRIVER = r"""
static uint32_t rng = 12345u;
static uint32_t rnd(void) { rng = rng * 1664525u + 1013904223u; return rng >> 8; }
static const uint32_t SZ[][2] = { {1920,1080}, {960,540}, {1280,720}, {2560,1440}, {480,270}, {1408,792}, {1920,1088} };
static const uint64_t ADDR[7] = { 0x8c2610000ull, 0x8a2440000ull, 0x8a4850000ull, 0x8ba2b0000ull, 0x91000000ull, 0x8bad88000ull, 0x8c5120000ull };
static void rand_rt(pm4_rt_t *r)
{
    memset(r, 0, sizeof(*r));
    r->base = ADDR[rnd() % 7u];
    uint32_t s = rnd() % 7u;
    r->w = SZ[s][0]; r->h = SZ[s][1];
    static const uint32_t F[] = { 5, 5, 5, 5, 12, 3 }, N[] = { 7, 7, 0, 1, 4, 5 };
    r->d.fmt = F[rnd() % 6u]; r->d.num = N[rnd() % 6u]; r->d.depth = rnd() % 13u == 0;
    r->d.pitch = (r->w + 255u) & ~255u; r->d.alloc_h = (r->h + 63u) & ~63u; r->d.tile = 13u + rnd() % 2u;
    r->draws = rnd() % 3u == 0 ? 500u : rnd() % 30u; r->zdraws = rnd() % 2u ? r->draws : 0u;
    static const uint32_t FL[] = { 0x100, 0x120, 0x0, 0x500, 0x80, 0x200, 0x101 };
    r->flags = FL[rnd() % 7u]; r->slot_mask = 1u; r->ordinal = rnd() % 2u;
    r->samp_ps = rnd() % 3u; r->samp_cs = rnd() % 2u;
    if (rnd() % 4u == 0) {   /* a CUSA08519-like target (FLOAT, display size, many draws), sometimes on a new pitch */
        r->d.fmt = 5; r->d.num = 7; r->d.depth = 0; r->w = 1920; r->h = 1080; r->draws = r->zdraws = 524;
        r->d.pitch = rnd() % 5u ? 1920u : 2048u; r->d.alloc_h = 1088; r->flags = rnd() % 4u ? 0x501u : 0x521u;
    }
}
int main(void)
{
    g_mvfg = 1; g_zfg = 1;
    for (uint32_t step = 0; step < 6000u; step++) {
        uint32_t a = rnd() % 10u;
        if (a < 5u) {
            g_scan.nrt = rnd() % 5u;
            for (uint32_t i = 0; i < g_scan.nrt; i++) rand_rt(&g_scan.rt[i]);
            P.scans++;
            mv_collect(&g_scan);
            mvfg_pick();
        } else if (a < 6u) {
            gv_mvfg_invalid();
        } else {
            uint32_t t[8] = { 0 }, by = 0, gen = 0; uint64_t ad = 0; float sc = 0.f;
            int r = gv_mvfg_target(t, &ad, &by, &gen, &sc);
            printf("T %d %llx %u %u %.4f | %08x %08x %08x %08x %08x %08x %08x %08x\n", r, (unsigned long long)ad, by, gen,
                   (double)sc, t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7]);
#ifdef NEW
            float dd[4];
            ASSERT(gv_mvfg_wide(dd) == 0);
#endif
        }
        sim_now += rnd() % 20000000u;
        printf("V %d %llx %u %u %u %u %.4f %u %u %d %u | nc %d ban %d\n", V.ok, (unsigned long long)V.addr, V.w, V.h,
               V.d.pitch, V.d.tile, (double)V.scale, V.found, V.lost, V.want_scan, V.gen, g_mvc_n, g_mvfg_only_banned);
    }
#ifdef NEW
    ASSERT(g_gvwide == 0 && g_gvwide_fg == 0);
#endif
    return 0;
}
"""

WIDE_MAIN = r"""
static pm4_rt_t cand(uint64_t base, uint32_t w, uint32_t h, uint32_t num, uint32_t draws)
{
    pm4_rt_t r; memset(&r, 0, sizeof(r));
    r.base = base; r.d.fmt = 5; r.d.num = num; r.d.pitch = (w + 63u) & ~63u; r.d.alloc_h = (h + 31u) & ~31u; r.d.tile = 14;
    r.w = w; r.h = h; r.draws = draws; r.zdraws = draws; r.flags = 0x100u; r.slot_mask = 1u; r.samp_ps = 2;
    return r;
}
static void scan(const pm4_rt_t *rt, uint32_t n)
{
    g_scan.nrt = n; g_scan.draws = 1000;   /* a game frame (gvwalk: GVW_GAME_DRAWS) */
    for (uint32_t i = 0; i < n; i++) g_scan.rt[i] = rt[i];
    P.scans++;
    mv_collect(&g_scan);
    mvfg_pick();
}
static void reset(int wide)
{
    memset(&P, 0, sizeof(P)); memset((void *)&V, 0, sizeof(V)); memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0; memset(g_mvw, 0, sizeof(g_mvw)); g_mvw_next_req = 0;
    memset(&g_gvwc, 0, sizeof(g_gvwc));
    g_mvfg = 1; g_zfg = 1; g_gvwide = wide; g_gvwide_fg = wide; g_mvw_gaveup = 0; g_mvw_ndead = 0;
}
static int near(float a, float b) { float d = a - b; return d < 1e-3f && d > -1e-3f; }
int main(void)
{
    const uint64_t A = 0x8a2440000ull, B = 0x8c2610000ull;
    pm4_rt_t half = cand(A, 960, 540, 7, 7);
    uint32_t t[8], by, gen; uint64_t ad; float sc, dd[4];

    /* without the flag: the half-resolution candidate is refused, as on the console (CUSA05571 trace) */
    reset(0);
    scan(&half, 1);
    ASSERT(!V.ok && !gv_mvfg_target(t, &ad, &by, &gen, &sc) && gv_mvfg_wide(dd) == 0);

    /* gv_wide: taken with the first decode 'px*s' (mv32: pixels of the half-res grid, x2); the T# has the target's
       size, scale 1, the decode for the canvas */
    reset(1);
    scan(&half, 1);
    ASSERT(V.ok && V.wide && V.addr == A && V.hyp == 0 && V.nhyp == 8 && !strcmp(V.dec.name, "px*s"));
    ASSERT(gv_mvfg_target(t, &ad, &by, &gen, &sc) == 1 && ad == A && sc == 1.f);
    ASSERT((t[2] & 0x3fffu) + 1u == 960u && ((t[2] >> 14) & 0x3fffu) + 1u == 540u && ((t[1] >> 20) & 63u) == 5u && ((t[1] >> 26) & 15u) == 7u);
    ASSERT(by == 960u * 544u * 4u);
    ASSERT(gv_mvfg_wide(dd) == 1 && near(dd[0], 2) && near(dd[1], 2) && dd[2] == 0 && dd[3] == 0);
    /* failed canvas checks walk the decodes of the same address: px*s, -px*s (mv32), px, uv, -px, -uv, -ndc, +ndc */
    const char *want[8] = { "px*s", "-px*s", "px", "uv", "-px", "-uv", "-ndc", "+ndc" };
    for (int k = 1; k < 8; k++) {
        gv_mvfg_invalid();
        ASSERT(!V.ok && !gv_mvfg_target(t, &ad, &by, &gen, &sc) && gv_mvfg_wide(dd) == 0);
        sim_now += 2000000u;
        scan(&half, 1);
        ASSERT(V.ok && V.wide && V.addr == A && V.hyp == k && !strcmp(V.dec.name, want[k]));
        ASSERT(gv_mvfg_target(t, &ad, &by, &gen, &sc) == 1 && gv_mvfg_wide(dd) == 1 && near(dd[0], V.dec.ax));
    }
    ASSERT(V.lost == 7u && V.found == 8u);
    gv_mvfg_invalid();
    uint64_t t_ban = sim_now;
    sim_now += 2000000u;
    scan(&half, 1);
    ASSERT(!V.ok && g_mvw_gaveup);   /* gvwalk round 2: every decode failed -> no game vectors this session */
    sim_now = t_ban + 63000000u;
    scan(&half, 1);
    ASSERT(!V.ok);                   /* (before: from the first decode again after the 60 s ban) */

    /* a standard target (FLOAT display size, score >= 90) of a title with a measured decode wins and runs the standard
       path (no wide pass) */
    reset(1);
    strcpy(g_title, "CUSA08519");
    pm4_rt_t both[2] = { half, cand(B, 1920, 1080, 7, 500) };
    scan(both, 2);
    ASSERT(V.ok && !V.wide && V.addr == B);
    ASSERT(gv_mvfg_target(t, &ad, &by, &gen, &sc) == 1 && ad == B && gv_mvfg_wide(dd) == 0);
    /* the standard target fails: the standard ban (60 s), then the wide candidate */
    gv_mvfg_invalid();
    sim_now += 2000000u;
    scan(both, 2);
    ASSERT(V.ok && V.wide && V.addr == A);
    strcpy(g_title, "CUSA00000");
    /* gvwalk: no measured decode for the title: the >= 90 candidate goes through the decode hypotheses (wide pass) */
    reset(1);
    scan(both, 2);
    ASSERT(V.ok && V.wide && V.addr == B && V.hyp == 0 && !strcmp(V.dec.name, "px") && V.nhyp == 6);

    /* dec= token: one decode only; UNORM: the two centre-0.5 decodes */
    reset(1);
    ASSERT(gvw_token(&g_gvwc, "dec=-1:-1:0:0", 13));
    scan(&half, 1);
    ASSERT(V.ok && V.wide && V.nhyp == 1 && near(V.dec.ax, -1));
    gv_mvfg_invalid();
    sim_now += 2000000u;
    scan(&half, 1);
    ASSERT(!V.ok);                                                        /* the only decode failed: banned */
    reset(1);
    pm4_rt_t un = cand(A, 1920, 1080, 0, 7);
    scan(&un, 1);
    ASSERT(V.ok && V.wide && V.nhyp == 2 && near(V.dec.ax * .5f + V.dec.bx, 0));
    ASSERT(gv_mvfg_target(t, &ad, &by, &gen, &sc) == 1 && ((t[1] >> 26) & 15u) == 0u);   /* UNORM T#: normalised read */
    /* refused even with the flag: UINT, 8_8, a quarter-size target, an MSAA one */
    reset(1);
    pm4_rt_t no[3] = { cand(A, 1920, 1080, 4, 500), cand(B, 480, 270, 7, 500), cand(0x8d0000000ull, 1920, 1080, 7, 500) };
    no[2].flags |= 0x80u;
    scan(no, 3);
    ASSERT(!V.ok);
    /* the zero-vector check */
    float st[256];
    for (int j = 0; j < 64; j++) { st[4*j] = .1f; st[4*j+1] = .1f; st[4*j+2] = 0.f; st[4*j+3] = .5f; }
    ASSERT(gv_mvfg_check_wide(st) == 1);
    /* review B1: 'diag' = listed for the log only: the wide gate never takes a target */
    reset(1); g_gvwide_fg = 0;
    scan(&half, 1);
    ASSERT(!V.ok && !gv_mvfg_target(t, &ad, &by, &gen, &sc) && gv_mvfg_wide(dd) == 0);
    /* review B3: an ALIASED candidate (CUSA00411 08ba2b0000) is not taken */
    reset(1);
    pm4_rt_t al = cand(A, 1920, 1080, 7, 20); al.flags |= 0x20u;
    scan(&al, 1);
    ASSERT(!V.ok);
    printf("gv_wide glue: half-resolution target with decodes, walk on failure, ban, standard first, dec=, UNORM passed\n");
    return 0;
}
"""


def gv_parts(text: str, new: bool) -> str:
    decls = between(text, "#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = between(text, "#define PD_DIR", "static const char *pdz_name")
    funcs = fn(text, "mk_t_target") + fn(text, "mv_score") + fn(text, "mv_collect")
    if new:
        funcs += between(text, "// ---- gv_wide: IO thread", "// ---- gv_wide end")
    funcs += fn(text, "mvfg_pick") + (fn(text, "mvw_target") if new else "")
    funcs += fn(text, "gv_mvfg_target") + fn(text, "gv_mvfg_invalid")
    if new:
        funcs += fn(text, "gv_mvfg_wide") + fn(text, "gv_mvfg_check_wide")
    return decls + pstruct + funcs


def part_a() -> None:
    print(run_c("gvwide_unit", UNIT).strip())


def part_b(gv_new: str) -> None:
    out = run_c("gvwide_glue", HARNESS + '#include "gvwide.c"\n' + VN_STUB + gv_parts(gv_new, True) + WIDE_MAIN)
    print(out.strip().splitlines()[-1])


def part_c(gv_new: str) -> None:
    gv_old = git_show("classic/source/gv.c")
    old = run_c("gvwide_equiv_old", HARNESS + gv_parts(gv_old, False) + DRIVER)
    new = run_c("gvwide_equiv_new", HARNESS + '#include "gvwide.c"\n' + VN_STUB + gv_parts(gv_new, True) + DRIVER, ["NEW"])
    lo, ln = old.splitlines(), new.splitlines()
    assert len(lo) > 12000, len(lo)
    for i, (a, b) in enumerate(zip(lo, ln)):
        assert a == b, f"line {i}: 3121338 '{a}' vs now '{b}'"
    assert len(lo) == len(ln), (len(lo), len(ln))
    picks = sum(1 for x in lo if x.startswith("  lg: GVM velocity target"))
    reads = sum(1 for x in lo if x.startswith("T 1 "))
    assert picks > 20 and reads >= 10, (picks, reads)
    print(f"gv.c without gv_wide == 3121338: {len(lo)} output lines identical ({picks} target picks, {reads} T# reads)")


# ---------------------------------------------------------------------------------------------------------------
def shader_arrays(text: str) -> dict:
    return {m.group(1): re.sub(r"\s+", "", m.group(2)) for m in
            re.finditer(r"static const uint32_t cv_(\w+)\[\] = \{(.*?)\};", text, re.S)}


def defines(text: str) -> dict:
    return dict(re.findall(r"^#define (\w+) (\S+)", text, re.M))


def block(text: str, start: str) -> str:
    s = text.index(start)
    return text[s:text.index("};", s) + 2]


def u(v: str) -> int:
    return int(v.rstrip("u"), 0)


F1Q_PASSES = ("gmv_splat", "pc_vcopy")     # F1q: vector at the nearest depth sample (REPORT_F1Q)


GVCAL_BASE = "21c6b0a"   # work-f1q before gvcal (REPORT_GVCAL: gmv_stats 3 KB, gmv_resolve writes the gvfit cells)


def gvcal_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """gvcal changed only gmv_resolve (code) and the plan values that follow from it: CV_GMV_STATS_BYTES 1024 -> 3072,
    the pcnet / pc-lite buffers placed after gmv_stats + 2048, code offsets after gmv_resolve. Returns the GVCAL_BASE
    files, on which the gv_wide / F1q invariants against 3121338 are checked."""
    plan_b = git_show("classic/source/canvas_plan.h", GVCAL_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", GVCAL_BASE))
    assert set(sh_b) == set(sh_cur) and [k for k in sh_b if sh_b[k] != sh_cur[k]] == ["gmv_resolve"]
    db, dc = defines(plan_b), defines(plan_cur)
    assert set(db) == set(dc)
    grow = (len(sh_cur["gmv_resolve"].split(",")) - len(sh_b["gmv_resolve"].split(","))) * 4
    for k in db:
        if db[k] == dc[k]:
            continue
        if k == "CV_GMV_STATS_BYTES":
            assert (u(db[k]), u(dc[k])) == (1024, 3072)
        elif k == "CV_CODE_ALL_BYTES":
            assert u(dc[k]) - u(db[k]) == grow, (k, grow)
        else:
            assert k.startswith(("CV_PC_", "CV_PCL_")) and u(dc[k]) - u(db[k]) == 2048, (k, db[k], dc[k])
    return plan_b, sh_b


F4_BASE = "d092dc3"     # work-gvcal-f1w gw3 (prx d092dc37-gw3), before F4 (REPORT_F4)
# F4: the pcnet kernels that read the game vector (pcnet._vel: uniform branch, gv_wide decode) and their variants
F4_PASSES = ("pc_cell", "pc_feat", "pc_out", "pc_vcopy", "pc_out_720", "pc_feat_y", "pc_out_y", "pc_out_720_y")
PASS_RE = r'\{ "(\w+)", cv_\w+, (\d+)u, (0x[0-9a-f]+)u, (0x[0-9a-f]+)u, (\d+)u, (\d+)u, (\d+)u(.*?)\}'


def f4_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """F4 changed only the code of F4_PASSES (sizes, rsrc1) and so the code offsets, CV_CODE_ALL_BYTES and
    CV_CODE_HY_BYTES; every memory size stays equal after the 64 KB rounding, the main code still fits its region.
    Returns the F4_BASE files, on which the older invariants are checked. (tools/pcnet_port/wide_check.py proves the
    changed kernels compute the same bits on standard targets, test_gv_pcw part C runs it.)"""
    plan_b = git_show("classic/source/canvas_plan.h", F4_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", F4_BASE))
    assert set(sh_b) == set(sh_cur)
    changed = sorted(k for k in sh_b if sh_b[k] != sh_cur[k])
    assert set(changed) <= set(F4_PASSES), changed
    db, dc = defines(plan_b), defines(plan_cur)
    assert set(db) == set(dc)
    for k in db:
        assert db[k] == dc[k] or k in ("CV_CODE_ALL_BYTES", "CV_CODE_HY_BYTES"), (k, db[k], dc[k])
    r64 = lambda x: (x + 0xFFFF) & ~0xFFFF   # noqa: E731
    hb, hc = u(db["CV_CODE_HY_BYTES"]), u(dc["CV_CODE_HY_BYTES"])
    ab, ac = u(db["CV_CODE_ALL_BYTES"]), u(dc["CV_CODE_ALL_BYTES"])
    assert r64(ab) == r64(ac) and r64(ab + hb) == r64(ac + hc), (ab, ac, hb, hc)
    for tab in ("cv_pass[]", "cv_pass720[]", "cv_passw[]", "cv_passy[]"):
        pb, pc = re.findall(PASS_RE, block(plan_b, tab)), re.findall(PASS_RE, block(plan_cur, tab))
        assert [x[0] for x in pb] == [x[0] for x in pc], tab
        for x, y in zip(pb, pc):
            assert x[3:6] == y[3:6] and x[7] == y[7], (x, y)
            assert x[0] in F4_PASSES or x[1:3] == y[1:3], (x, y)
    main_end = max(int(x[6]) + int(x[1]) for x in re.findall(PASS_RE, block(plan_cur, "cv_pass[]") + block(plan_cur, "cv_passw[]")))
    assert main_end <= u(dc["CV_DEPTH_A_OFFSET"]) - u(dc["CV_CODE_OFFSET"]), main_end
    strip = lambda s: re.sub(PASS_RE, "", re.sub(r"#define CV_CODE_(ALL|HY)_BYTES \d+u", "", s))   # noqa: E731
    assert strip(plan_b) == strip(plan_cur)
    print(f"canvas plan / shaders vs {F4_BASE}: only the code of {', '.join(changed)} changed (F4), memory sizes equal")
    return plan_b, sh_b

F4X_BASE = "6d5ed00"    # work-gvcal-f4x before f4x (F4 + f1x)


def f4x_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """f4x (graph.py: a4 / b4 live until screen_gather, the shadow has no second box8): only zero_weight moved, into the
    bytes of gmv_key (build.py place_gmv: they share), the same 518400 bytes; no shader, no size, no other offset.
    Returns the F4X_BASE files."""
    plan_b = git_show("classic/source/canvas_plan.h", F4X_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", F4X_BASE))
    assert sh_b == sh_cur, sorted(k for k in sh_b if sh_b[k] != sh_cur.get(k))
    zb, zc = defines(plan_b)["CV_ZERO_WEIGHT_OFFSET"], defines(plan_cur)["CV_ZERO_WEIGHT_OFFSET"]
    if zb != zc:
        assert (zb, zc) == ("4644864u", "6718464u") and zc == defines(plan_cur)["CV_GMV_KEY_OFFSET"], (zb, zc)
        undo = plan_cur.replace("#define CV_ZERO_WEIGHT_OFFSET 6718464u", "#define CV_ZERO_WEIGHT_OFFSET 4644864u")
        undo = undo.replace("{ 6718464u, 518400u }, /* zero_weight */", "{ 4644864u, 518400u }, /* zero_weight */")
        assert undo == plan_b
        print(f"canvas plan / shaders vs {F4X_BASE}: only zero_weight moved {zb} -> {zc} (shares gmv_key, f4x)")
    return plan_b, sh_b


SPEED3_BASE = "8587523"  # work-gvcal-f4x f4x (prx 85875236-fb), before work-speed3 (REPORT_SPEED.txt)
# speed3: kernels whose code changed (pc_feat swizzle reduction, independent loads before F4's branches, the F1q index
# buffer, the higher-occupancy schedule) and their variants; tools/pcnet_port/wide_check.py and f1q_check.py prove the
# same bits (test_gv_pcw part C runs wide_check against d092dc3)
SPEED3_PASSES = ("pc_cell", "pc_feat", "pc_out", "pc_vcopy", "pc_out_720", "pc_feat_y", "pc_out_y", "pc_out_720_y",
                 "gmv_splat", "gmv_splat_w", "pc_d2", "depth_near", "gmv_resolve")


def speed3_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """speed3 changed only the code of SPEED3_PASSES (sizes, rsrc1 / rsrc2: VGPRs and pc_feat's LDS) and so the code
    offsets, CV_CODE_ALL_BYTES / CV_CODE_HY_BYTES, plus the zidx pcnet buffer (the F1q index, 32400 bytes, placed
    last: CV_PC_ZIDX_*, CV_PCL_PC_ZIDX_OFFSET, one more cv_pc_buf / cv_pc_buf_pcl entry, CV_PC_NBUF + 1, CV_TABLE_BYTES
    + 16). Every memory size (pool, pc-lite scratch) stays equal, every other buffer keeps its bytes, the main code still
    fits its region. Returns the SPEED3_BASE files."""
    plan_b = git_show("classic/source/canvas_plan.h", SPEED3_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", SPEED3_BASE))
    if plan_b == plan_cur and sh_b == sh_cur:
        return plan_b, sh_b
    assert set(sh_b) == set(sh_cur)
    changed = sorted(k for k in sh_b if sh_b[k] != sh_cur[k])
    assert set(changed) <= set(SPEED3_PASSES), changed
    db, dc = defines(plan_b), defines(plan_cur)
    zidx = {"CV_PC_ZIDX_OFFSET", "CV_PC_ZIDX_BYTES", "CV_PCL_PC_ZIDX_OFFSET"}
    added = set(dc) - set(db)
    assert added in (set(), zidx) and not set(db) - set(dc), (added, set(db) - set(dc))
    nz = int(bool(added))
    if nz:
        assert u(dc["CV_PC_ZIDX_BYTES"]) == 270 * 480 // 16 * 4
    for k in db:
        if db[k] == dc[k]:
            continue
        if k == "CV_TABLE_BYTES":
            assert u(dc[k]) - u(db[k]) == 16 * nz, (k, db[k], dc[k])
        elif k == "CV_PC_NBUF":
            assert u(dc[k]) - u(db[k]) == nz, (k, db[k], dc[k])
        else:
            assert k in ("CV_CODE_ALL_BYTES", "CV_CODE_HY_BYTES"), (k, db[k], dc[k])
    r64 = lambda x: (x + 0xFFFF) & ~0xFFFF   # noqa: E731
    hb, hc = u(db["CV_CODE_HY_BYTES"]), u(dc["CV_CODE_HY_BYTES"])
    ab, ac = u(db["CV_CODE_ALL_BYTES"]), u(dc["CV_CODE_ALL_BYTES"])
    assert r64(ab) == r64(ac) and r64(ab + hb) == r64(ac + hc), (ab, ac, hb, hc)
    for tab in ("cv_pass[]", "cv_pass720[]", "cv_passw[]", "cv_passy[]"):
        pb, pc = re.findall(PASS_RE, block(plan_b, tab)), re.findall(PASS_RE, block(plan_cur, tab))
        assert [x[0] for x in pb] == [x[0] for x in pc], tab
        for x, y in zip(pb, pc):
            assert x[4:6] == y[4:6] and x[7] == y[7], (x, y)
            assert x[0] in SPEED3_PASSES or x[1:4] == y[1:4], (x, y)
    main_end = max(int(x[6]) + int(x[1]) for x in re.findall(PASS_RE, block(plan_cur, "cv_pass[]") + block(plan_cur, "cv_passw[]")))
    assert main_end <= u(dc["CV_DEPTH_A_OFFSET"]) - u(dc["CV_CODE_OFFSET"]), main_end

    def strip(s):
        s = re.sub(PASS_RE, "", re.sub(r"#define CV_(CODE_ALL|CODE_HY|TABLE)_BYTES \d+u", "", s))
        s = re.sub(r"#define CV_PC_NBUF \d+u", "", s)
        s = re.sub(r"#define CV_(PC|PCL_PC)_ZIDX_(OFFSET|BYTES) \d+u\n", "", s)
        return re.sub(r", \{ \d+u, 32400u \}(?= \};)", "", s)
    assert strip(plan_b) == strip(plan_cur)
    print(f"canvas plan / shaders vs {SPEED3_BASE}: only the code of {', '.join(changed)} changed (speed3)"
          f"{', + the zidx buffer' if nz else ''}, memory sizes equal")
    return plan_b, sh_b


C2PORT_BASE = "e82ce57"  # work-night2, before C2PORT-A (pc_wb V# constant buffer + C2 non-vector passes)
C2PORT_WB_PASSES = ("pc_l1", "pc_pool", "pc_d1", "pc_d2", "pc_d3", "pc_l5a", "pc_l5")
C2PORT_NEW_SHADERS = {"c2_tp_cost", "c2_tp_pick", "c2_anchor", "c2_splat", "c2_resolve",
                      "c2_feat", "c2_vb", "c2_cf", "c2_out", "c2_out_720"}
C2PORT_NEW_DEFS = {"CV_PC_WB", "CV_PC_WB_BYTES", "CV_PC_WB_VQ_OFFSET", "CV_PC_WB_PCL_OFFSET",
                   "CV_C2", "CV_CTABLE", "CV_PC_WB_C2_OFFSET", "CV_C2_NVBUF", "CV_C2_COUNT", "CV_C2_WAIT"}


def c2port_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """c2port moved pc_l1..pc_l5 weights to CV_PC_WB V# and appended the C2 non-vector passes (gated on c2_nonvec).
    Every non-C2/non-WB shader binary, CV_POOL_BYTES, CV_LITE_FLEX_BYTES and CV_PCL_* stay equal."""
    plan_b = git_show("classic/source/canvas_plan.h", C2PORT_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", C2PORT_BASE))
    if plan_b == plan_cur and sh_b == sh_cur:
        return plan_b, sh_b
    assert set(sh_cur) - set(sh_b) == C2PORT_NEW_SHADERS and not (set(sh_b) - set(sh_cur)), set(sh_cur) ^ set(sh_b)
    changed = sorted(k for k in sh_b if sh_b[k] != sh_cur[k])
    assert set(changed) == set(C2PORT_WB_PASSES), changed
    db, dc = defines(plan_b), defines(plan_cur)
    assert set(dc) - set(db) == C2PORT_NEW_DEFS and not (set(db) - set(dc)), (set(dc) - set(db), set(db) - set(dc))
    for k in db:
        if db[k] == dc[k]:
            continue
        assert k in ("CV_COUNT", "CV_TABLE_BYTES", "CV_720_COUNT", "CV_CODE_ALL_BYTES", "CV_CODE_HY_BYTES"), (k, db[k], dc[k])
    assert u(dc["CV_TABLE_BYTES"]) <= 4096, dc["CV_TABLE_BYTES"]
    r64 = lambda x: (x + 0xFFFF) & ~0xFFFF   # noqa: E731
    hb, hc = u(db["CV_CODE_HY_BYTES"]), u(dc["CV_CODE_HY_BYTES"])
    ab, ac = u(db["CV_CODE_ALL_BYTES"]), u(dc["CV_CODE_ALL_BYTES"])
    assert r64(ab) == r64(ac) and r64(ab + hb) == r64(ac + hc), (ab, ac, hb, hc)
    main_end = max(int(x[6]) + int(x[1]) for x in re.findall(PASS_RE, block(plan_cur, "cv_pass[]") + block(plan_cur, "cv_passw[]")))
    assert main_end <= u(dc["CV_DEPTH_A_OFFSET"]) - u(dc["CV_CODE_OFFSET"]), main_end
    for b in ("static const struct { uint32_t offset, bytes; } cv_buffer[]", "static const uint8_t cv_mv_order[]",
              "static const uint8_t cv_pc_order[]", "static const struct { uint32_t offset, bytes; } cv_buffer_pcl[]",
              "static const uint32_t cv_pc_buf[][2]", "static const uint32_t cv_pc_buf_pcl[][2]"):
        assert block(plan_b, b) == block(plan_cur, b), b
    print(f"canvas plan / shaders vs {C2PORT_BASE}: only {', '.join(changed)} + {len(C2PORT_NEW_SHADERS)} c2 shaders added, "
          f"main code {main_end} <= {u(dc['CV_DEPTH_A_OFFSET']) - u(dc['CV_CODE_OFFSET'])}, pool {dc['CV_POOL_BYTES']} equal")
    return plan_b, sh_b


ES_BASE = "df4c243"  # beta11, before surface-anchored es in gmv_resolve block 2


def es_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """Task 2(d): gmv_resolve writes surface-anchored unwarped error es into gmv_stats block 2; plan & all other 126 shaders equal."""
    plan_b = git_show("classic/source/canvas_plan.h", ES_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", ES_BASE))
    if plan_b == plan_cur and sh_b == sh_cur:
        return plan_b, sh_b
    assert plan_b == plan_cur, "canvas_plan.h must stay byte-for-byte identical for gmv_resolve es"
    changed = sorted(k for k in sh_cur if sh_b.get(k) != sh_cur[k])
    assert changed == ["gmv_resolve"] and set(sh_b) == set(sh_cur), changed
    print(f"canvas plan / shaders vs {ES_BASE}: only gmv_resolve changed (surface-anchored es), canvas_plan.h byte-identical")
    return plan_b, sh_b


OWNFLOW_BASE = "5522565"  # beta14, before own-flow LITE / CHEAP GPU budget tiers
OWNFLOW_CHANGED_PASSES = ("cut_pause", "lk_mix", "depth_mbs", "zero_q")
OWNFLOW_NEW_SHADERS = {
    "tr_pyr_feat", "tr_seed30", "tr_seed60", "tr_lk_pyr", "tr_copy_pyr",
    "tr_box_pyr", "tr_up_pyr", "tr_adv_lvl", "tr_up240_q", "tr_lite_base",
    "tr_pair_cost", "tr_mix_mask", "tr_gather_fast", "tr_gather_fast_720",
}
OWNFLOW_NEW_DEFS = {"CV_OTABLE", "CV_TR_NVBUF", "CV_LITE_COUNT", "CV_LITE_WAIT", "CV_CHEAP_COUNT", "CV_CHEAP_WAIT"}


def ownflow_tiers_delta(plan_cur: str, sh_cur: dict) -> tuple:
    """Own-flow LITE / CHEAP GPU budget tiers: 14 tr_* shaders added, loop-compacted depth_mbs + zero_q + seamless
    transition flags in cut_pause + lk_mix; all other 122 shaders and all pool / flex / pc-lite sizes stay equal."""
    plan_b = git_show("classic/source/canvas_plan.h", OWNFLOW_BASE)
    sh_b = shader_arrays(git_show("classic/source/canvas_shaders.h", OWNFLOW_BASE))
    if plan_b == plan_cur and sh_b == sh_cur:
        return plan_b, sh_b
    assert set(sh_cur) - set(sh_b) == OWNFLOW_NEW_SHADERS and not (set(sh_b) - set(sh_cur)), set(sh_cur) ^ set(sh_b)
    changed = sorted(k for k in sh_b if sh_b[k] != sh_cur[k])
    assert set(changed) == set(OWNFLOW_CHANGED_PASSES), changed
    db, dc = defines(plan_b), defines(plan_cur)
    assert set(dc) - set(db) == OWNFLOW_NEW_DEFS and not (set(db) - set(dc)), (set(dc) - set(db), set(db) - set(dc))
    for k in db:
        if db[k] == dc[k]:
            continue
        assert k in ("CV_COUNT", "CV_TABLE_BYTES", "CV_720_COUNT", "CV_CODE_ALL_BYTES", "CV_PC_WB_PCL_OFFSET"), (k, db[k], dc[k])
    assert u(dc["CV_TABLE_BYTES"]) <= 0xE00, dc["CV_TABLE_BYTES"]
    r64 = lambda x: (x + 0xFFFF) & ~0xFFFF   # noqa: E731
    hb, hc = u(db["CV_CODE_HY_BYTES"]), u(dc["CV_CODE_HY_BYTES"])
    ab, ac = u(db["CV_CODE_ALL_BYTES"]), u(dc["CV_CODE_ALL_BYTES"])
    assert r64(ab) == r64(ac) and r64(ab + hb) == r64(ac + hc), (ab, ac, hb, hc)
    main_end = max(int(x[6]) + int(x[1]) for x in re.findall(PASS_RE, block(plan_cur, "cv_pass[]") + block(plan_cur, "cv_passw[]")))
    assert main_end <= u(dc["CV_DEPTH_A_OFFSET"]) - u(dc["CV_CODE_OFFSET"]), main_end
    for b in ("static const struct { uint32_t offset, bytes; } cv_buffer[]", "static const uint8_t cv_mv_order[]",
              "static const uint8_t cv_pc_order[]", "static const uint8_t cv_c2_order[]",
              "static const struct { uint32_t offset, bytes; } cv_buffer_pcl[]",
              "static const uint32_t cv_pc_buf[][2]", "static const uint32_t cv_pc_buf_pcl[][2]"):
        assert block(plan_b, b) == block(plan_cur, b), b
    print(f"canvas plan / shaders vs {OWNFLOW_BASE}: only {', '.join(changed)} + {len(OWNFLOW_NEW_SHADERS)} own-flow tier shaders added, "
          f"main code {main_end} <= {u(dc['CV_DEPTH_A_OFFSET']) - u(dc['CV_CODE_OFFSET'])}, pool {dc['CV_POOL_BYTES']} equal")
    return plan_b, sh_b


def part_d_static() -> int:
    plan_old, plan_new = git_show("classic/source/canvas_plan.h"), (SRC / "canvas_plan.h").read_text(encoding="utf-8")
    sh_old = shader_arrays(git_show("classic/source/canvas_shaders.h"))
    sh_new = shader_arrays((SRC / "canvas_shaders.h").read_text(encoding="utf-8"))
    plan_new, sh_new = ownflow_tiers_delta(plan_new, sh_new)
    plan_new, sh_new = es_delta(plan_new, sh_new)
    plan_new, sh_new = c2port_delta(plan_new, sh_new)
    plan_new, sh_new = speed3_delta(plan_new, sh_new)
    plan_new, sh_new = f4x_delta(plan_new, sh_new)
    plan_new, sh_new = f4_delta(plan_new, sh_new)
    if defines(plan_new).get("CV_GMV_STATS_BYTES") == "3072u":
        plan_new, sh_new = gvcal_delta(plan_new, sh_new)
        print(f"canvas plan / shaders vs {GVCAL_BASE}: only gmv_resolve and the gvfit stats layout changed (gvcal)")
    for name, words in sh_old.items():
        assert name in F1Q_PASSES or sh_new.get(name) == words, f"shader {name} changed"
    assert set(sh_new) - set(sh_old) == {"gmv_splat_w"}, set(sh_new) - set(sh_old)
    do, dn = defines(plan_old), defines(plan_new)
    for k, v in do.items():
        if k != "CV_CODE_ALL_BYTES":
            assert dn.get(k) == v, f"{k}: {v} -> {dn.get(k)}"
    assert set(dn) - set(do) == {"CV_GWIDE", "CV_W_COUNT", "CV_F1Q"}, set(dn) - set(do)
    # F1q (work-f1q): gmv_splat / pc_vcopy grew; the passes after them keep everything but the code offset
    var = r'\{ "(\w+)", cv_\w+, (\d+)u, (0x[0-9a-f]+)u, (0x[0-9a-f]+)u, (\d+)u, (\d+)u, (\d+)u(.*?)\}'
    po = re.findall(var, block(plan_old, "cv_pass[]"))
    pn = re.findall(var, block(plan_new, "cv_pass[]"))
    assert [x[0] for x in po] == [x[0] for x in pn]
    f1q, shift = 0, 0
    for a, b in zip(po, pn):
        assert int(b[6]) - int(a[6]) == shift, (a, b, shift)
        if a[0] in F1Q_PASSES:
            assert a[4:6] == b[4:6], (a, b)
            f1q += int(b[1]) - int(a[1]); shift = f1q
        else:
            assert a[1:6] == b[1:6] and a[7] == b[7], (a, b)
    for b in ("static const struct { uint32_t offset, bytes; } cv_buffer[]", "static const uint8_t cv_mv_order[]",
              "static const uint8_t cv_pc_order[]", "static const struct { uint32_t offset, bytes; } cv_buffer_pcl[]",
              "static const uint32_t cv_pc_buf[][2]", "static const uint32_t cv_pc_buf_pcl[][2]"):
        assert block(plan_old, b) == block(plan_new, b), b
    var = r'\{ "(\w+)", cv_\w+, (\d+)u, (0x[0-9a-f]+)u, (0x[0-9a-f]+)u, (\d+)u, (\d+)u, (\d+)u(.*?)\}'
    vo = re.findall(var, block(plan_old, "cv_pass720[]") + block(plan_old, "cv_passy[]"))
    vn = re.findall(var, block(plan_new, "cv_pass720[]") + block(plan_new, "cv_passy[]"))
    w = re.findall(var, block(plan_new, "cv_passw[]"))
    assert len(w) == 1 and w[0][0] == "gmv_splat_w", w
    wbytes, woff = int(w[0][1]), int(w[0][6])
    assert len(vo) == len(vn) and vo
    for a, b in zip(vo, vn):
        assert a[:6] == b[:6] and a[7] == b[7] and int(b[6]) - int(a[6]) == wbytes + f1q, (a, b)
    main_end = max(int(x[6]) + int(x[1]) for x in re.findall(var, block(plan_new, "cv_pass[]")))
    assert woff == main_end, (woff, main_end)                       # right after the main code
    region = u(dn["CV_DEPTH_A_OFFSET"]) - u(dn["CV_CODE_OFFSET"])
    assert woff + wbytes <= region, (woff, wbytes, region)          # the full canvas code region has room for it
    r64 = lambda x: (x + 0xFFFF) & ~0xFFFF
    ca_o, ca_n, hy = u(do["CV_CODE_ALL_BYTES"]), u(dn["CV_CODE_ALL_BYTES"]), u(dn["CV_CODE_HY_BYTES"])
    assert ca_n == ca_o + wbytes + f1q and r64(ca_n) == r64(ca_o) and r64(ca_n + hy) == r64(ca_o + hy)
    assert u(dn["CV_GWIDE"]) == u(dn["CV_GFLAGS2"]) + 16 and u(dn["CV_GWIDE"]) + 16 <= u(dn["CV_PTABLE"])
    print(f"canvas plan / shaders: {len(sh_old)} binaries and all values of {BASE} unchanged; gmv_splat_w {wbytes} bytes at "
          f"{woff} (region {region}); flex / pc-lite code sizes equal after rounding")
    return wbytes


CANVAS_MAIN = r"""
#define GV_HAS_WIDE 1
#define GV_HAS_WIDE_POSSIBLE 1
static int wide_on = 0, wide_poss = 0, wide_ready_state = -1, wide_tgt = 0, wide_notes = 0;
static float wide_dec[4] = { 1920.f, 1080.f, 0.f, 0.f };
static int gv_wide_on(void) { return wide_on; }
#define gv_wide_possible test_gv_wide_possible
#define gv_wide_code_ready test_gv_wide_code_ready
static int test_gv_wide_possible(void) { return wide_poss; }
static void test_gv_wide_code_ready(int r) { wide_ready_state = r; }
static int gv_mvfg_wide(float d[4]) { if (!wide_on || !wide_tgt || !mvfg_mode) return 0; memcpy(d, wide_dec, 16); return 1; }
static int gv_mvfg_check_wide(const float *st) {
    uint32_t m = 0, d = 0;
    for (uint32_t j = 0; j < 64u; j++) { d += st[4u * j + 1u] > .05f; m += st[4u * j + 2u] >= .5f; }
    return m < 8u && d >= 40u;
}
static void gv_mvfg_wide_note(uint32_t g, uint32_t n, uint32_t b) { (void)g; (void)n; (void)b; wide_notes++; }
static int gv_mvfg_moving(const float *st) { uint32_t d = 0; for (uint32_t j = 0; j < 64u; j++) d += st[4u * j + 1u] > .02f; return d >= 16u; }
static void gv_zfg_stale(uint32_t gen, int on) { (void)gen; (void)on; }   /* DEPTHFIX-b (night8) */
#include "canvas_live.h"
#define CHECK(x) do { if (!(x)) { printf("canvas gv_wide check line %d failed\n",__LINE__); return __LINE__; } } while (0)
static size_t cv_pool_need(void) { return CV_POOL_BYTES; }
static int code_at(const uint32_t *d, uint32_t n, uint32_t k, uint64_t *a) {
    uint32_t off=0, j=0;
    while (off<n-64u) {
        uint32_t header=d[off], op=(header>>8)&255u;
        if (op==0x76u && d[off+1]==0x20Cu) { if (j==k) { *a=((uint64_t)d[off+3]<<40)|((uint64_t)d[off+2]<<8); return 1; } j++; }
        off+=((header>>16)&0x3fffu)+2u;
    }
    return 0;
}
static void finish(uint32_t seq, float reset) {
    volatile uint64_t *t=(volatile uint64_t *)(cv_ctl+cv_pending_slot*CV_SLOT_BYTES+CV_STAMPS);
    for (unsigned i=0;i<=CV_COUNT;i++) t[i]=1000u+100u*i;
    t[CV_COUNT+1u]=t[CV_WAIT_PASS]+10u;
    *(float *)(g_work+CV_RESET_OFFSET)=reset;
    *cv_label=seq;
}
/* position of gmv_splat in the order of this frame and the code address dispatched there */
static int splat_code(const uint32_t *d, uint32_t n, const uint32_t *t, uint64_t *a) {
    const uint8_t *ord = t[CV_PTABLE/4u] ? cv_pc_order : cv_mv_order;
    uint32_t cnt = t[CV_PTABLE/4u] ? CV_PC_COUNT : CV_MV_COUNT;
    for (uint32_t k=0;k<cnt;k++) if (ord[k]==cv_passw[0].of) return code_at(d,n,k,a);
    return 0;
}
static void good_stats(void) {
    float *st=(float *)(g_work+CV_GMV_STATS_OFFSET);
    for (unsigned j=0;j<64u;j++) { st[4*j]=.02f; st[4*j+1]=.1f; st[4*j+2]=2.f; st[4*j+3]=.5f; }
}
int main(void) {
    uint32_t tail[64]={PKT3(0x10,63,0)},*d=0;
    uint64_t b=0x123400000ull, mid=0x125000000ull, pool=(uint64_t)(uintptr_t)g_work, code=pool+CV_CODE_OFFSET, a=0;
    CHECK(!strcmp(cv_pass[cv_passw[0].of].name,"gmv_splat") && cv_passw[0].gx==cv_pass[cv_passw[0].of].gx && CV_WIDE==1);
    memset(work+CV_CODE_OFFSET+cv_passw[0].offset,0xAB,cv_passw[0].bytes);
    uint32_t n=canvas_build(&d,b,mid,1920,8,0,1,33333,1,1,15,tail);
    CHECK(n);
    finish(1,3.f);
    /* the title is not in gv_wide: gmv_splat, the decode words and the gmv_splat_w code bytes untouched */
    zfg_mode=1; mvfg_mode=1; good_stats();
    uint32_t seq=2;
    for (unsigned f=0;f<3u;f++,seq++) {
        n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
        uint32_t *t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
        CHECK(n && t[CV_GTABLE/4u]==1 && splat_code(d,n,t,&a) && a==code+cv_pass[cv_passw[0].of].offset);
        for (unsigned j=0;j<4u;j++) CHECK(t[CV_GWIDE/4u+j]==0);
        finish(seq,0.f);
    }
    CHECK(work[CV_CODE_OFFSET+cv_passw[0].offset]==0xAB && work[CV_CODE_OFFSET+cv_passw[0].offset+cv_passw[0].bytes-1u]==0xAB);
    CHECK(wide_ready_state==0);
    /* review item 5 (2a): runtime auto-wide when gmv_splat_w was NOT staged at startup must refuse wide dispatch and
       NEVER overwrite live shader memory while GPU may execute it */
    wide_on=1; wide_tgt=1;
    n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
    uint32_t *t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
    CHECK(n && t[CV_GTABLE/4u]==0 && cv_pend_order==0 && (!splat_code(d,n,t,&a) || a!=code+cv_passw[0].offset));
    CHECK(work[CV_CODE_OFFSET+cv_passw[0].offset]==0xAB && work[CV_CODE_OFFSET+cv_passw[0].offset+cv_passw[0].bytes-1u]==0xAB);
    finish(seq,0.f); seq++;
    /* pinned mv_fg title (gv_wide_possible()==1, wide_on==0 at startup): stages gmv_splat_w upfront so later runtime
       auto-transition to gv_wide dispatches staged code without touching live shader memory */
    wide_on=0; wide_tgt=0; wide_poss=1; cv_initialized_pool=0;
    n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
    t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
    CHECK(n && wide_ready_state==1 && *(uint32_t *)(code+cv_passw[0].offset)==cv_passw[0].code[0]);
    CHECK(splat_code(d,n,t,&a) && a==code+cv_pass[cv_passw[0].of].offset);
    finish(seq,0.f); seq++;
    /* listed, standard target (gv_mvfg_wide 0): still gmv_splat (no cv_initialized_pool reset needed!) */
    wide_on=1;
    n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
    t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
    CHECK(n && splat_code(d,n,t,&a) && a==code+cv_pass[cv_passw[0].of].offset);
    CHECK(*(uint32_t *)(code+cv_passw[0].offset)==cv_passw[0].code[0]);   /* copied with the pool for a listed title */
    finish(seq,0.f); seq++;
    /* gv_wide target: gmv_splat_w at the place of gmv_splat, the decode in the table, the rest of the order unchanged */
    wide_tgt=1;
    for (unsigned f=0;f<3u;f++,seq++) {
        n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
        t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
        CHECK(n && splat_code(d,n,t,&a) && a==code+cv_passw[0].offset);
        float w4[4]; memcpy(w4,t+CV_GWIDE/4u,16);
        CHECK(w4[0]==1920.f && w4[1]==1080.f && w4[2]==0.f && w4[3]==0.f);
        const uint8_t *ord = t[CV_PTABLE/4u] ? cv_pc_order : cv_mv_order;
        uint32_t cnt = t[CV_PTABLE/4u] ? CV_PC_COUNT : CV_MV_COUNT;
        for (uint32_t k=0;k<cnt;k++) if (ord[k]!=cv_passw[0].of) { CHECK(code_at(d,n,k,&a) && a==code+cv_pass[ord[k]].offset); }
        finish(seq,0.f);
    }
    /* review B2: zero vectors on a changing picture: a drop only after 45 frames in a row, never once the target has
       30 good checks (fades / flashes on a proven target); more drops before 'off' (9) for a wide target */
    float *st=(float *)(g_work+CV_GMV_STATS_OFFSET);
    uint32_t drops=0;
    for (unsigned round=0;round<4u;round++) {
        mvfg_mode=1;
        unsigned nf = round ? 46u : 45u;   /* round > 0: the first build harvests the non-mv frame */
        for (unsigned f=0;f<nf;f++,seq++) {
            for (unsigned j=0;j<64u;j++) { st[4*j]=.1f; st[4*j+1]=.1f; st[4*j+2]=0.f; st[4*j+3]=.5f; st[256+4*j+2]=.001f*(float)j; st[256+4*j+3]=0.f; }
            CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
            if (f==nf-2u) CHECK(mvfg_invalid_calls==(int)drops);        /* not before the 45th */
            finish(seq,0.f);
        }
        drops++;
        printf("round %u: invalid %d mode %d notes %d bad %u\n",round,mvfg_invalid_calls,mvfg_mode,wide_notes,cv_mv_bad);
        CHECK(mvfg_invalid_calls==(int)drops && !mvfg_mode && wide_notes==(int)drops);
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;
    }
    /* a proven wide target (30 good checks) is not dropped by a long fade */
    mvfg_mode=1; wide_tgt=1;
    for (unsigned f=0;f<32u;f++,seq++) { good_stats(); CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); }
    for (unsigned f=0;f<90u;f++,seq++) {
        for (unsigned j=0;j<64u;j++) { st[4*j]=.1f; st[4*j+1]=.1f; st[4*j+2]=0.f; st[4*j+3]=.5f; st[256+4*j+2]=.001f*(float)j; st[256+4*j+3]=0.f; }
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
        finish(seq,0.f);
    }
    CHECK(mvfg_invalid_calls==(int)drops && mvfg_mode);
    /* the same stats without a wide target: no evidence, no invalid (the standard check, as before) */
    wide_tgt=0; mvfg_mode=1;
    for (unsigned f=0;f<60u;f++,seq++) {
        for (unsigned j=0;j<64u;j++) { st[4*j]=.1f; st[4*j+1]=.1f; st[4*j+2]=0.f; st[4*j+3]=.5f; st[256+4*j+2]=.001f*(float)j; st[256+4*j+3]=0.f; }
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
        finish(seq,0.f);
    }
    CHECK(mvfg_invalid_calls==(int)drops && mvfg_mode);
    /* beta13: the canvas never turns the vectors off for the session: every 15 bad frames are one drop for gv (which
       owns the search and its end), the target is taken again as soon as gv returns one */
    {
        int inv0 = mvfg_invalid_calls;
        for (unsigned round=0;round<6u;round++) {
            mvfg_mode=1;
            for (unsigned f=0;f<16u;f++,seq++) {
                for (unsigned j=0;j<64u;j++) { st[4*j]=.2f; st[4*j+1]=.1f; st[4*j+2]=2.f; st[4*j+3]=.5f; }
                CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
                finish(seq,0.f);
            }
        }
        CHECK(mvfg_invalid_calls==inv0+6);
        mvfg_mode=1;
        CHECK(canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)); finish(seq,0.f); seq++;
        CHECK(mvfg_mode==1);
    }
    printf("canvas gv_wide: gmv_splat_w and the decode only for a gv_wide target, order / table / code untouched otherwise, "
           "zero-vector check and drop limit passed\n");
    return 0;
}
"""


def part_d_runtime() -> None:
    sys.path.insert(0, str(ROOT / "tools" / "tests"))
    import test_canvas_runtime as tcr
    text = (ROOT / "tools" / "tests" / "test_canvas_runtime.py").read_text(encoding="utf-8")
    pre = between(text, "pre=r'''", "'''\n    checks=")[len("pre=r'''"):]
    code = tcr.macro('PKT3') + pre + tcr.DESC[tcr.DESC.index('static inline void make_t_ex'):
                                               tcr.DESC.index('static inline void fill_pcopy8_table')]
    code += tcr.macro('PASS_BARRIER') + tcr.macro('SET_PASS') + CANVAS_MAIN
    print(run_c("gvwide_canvas", code).strip())


DIAG_MAIN = r"""
static pm4_rt_t rt(uint64_t base, uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t nch, uint32_t bpp)
{
    pm4_rt_t r; memset(&r, 0, sizeof(r));
    r.base = base; r.d.depth = depth; r.d.fmt = fmt; r.d.num = num; r.d.pitch = w; r.d.alloc_h = h; r.d.tile = 14;
    r.w = w; r.h = h; r.nch = nch; r.bpp = bpp; r.draws = r.zdraws = 9; r.flags = 0x100u; r.slot_mask = 1;
    return r;
}
int main(void)
{
    g_mvfg = 1; g_zfg = 1; g_gvwide = 1;
    g_scan.nrt = 0;
    g_scan.rt[g_scan.nrt++] = rt(0x8a2440000ull, 0, 5, 7, 960, 540, 2, 4);      /* CUSA05571-like half resolution */
    g_scan.rt[g_scan.nrt++] = rt(0x8ba2b0000ull, 0, 5, 7, 1920, 1080, 2, 4);    /* display size, low score */
    g_scan.rt[g_scan.nrt++] = rt(0x8c7000000ull, 0, 3, 0, 1920, 1080, 2, 2);    /* 8_8 UNORM */
    g_scan.rt[g_scan.nrt++] = rt(0x8b0510000ull, 0, 12, 7, 1920, 1080, 4, 8);   /* 16_16_16_16 FLOAT */
    g_scan.rt[g_scan.nrt++] = rt(0x8c74a0000ull, 0, 5, 0, 256, 256, 2, 4);      /* small: not logged */
    g_scan.rt[g_scan.nrt++] = rt(0x8a6e90000ull, 0, 10, 0, 1920, 1080, 4, 4);   /* 8_8_8_8: not logged */
    g_scan.rt[g_scan.nrt++] = rt(0x8aac30000ull, 1, 3, 7, 1408, 792, 1, 4);     /* depth, DRS size */
    P.scans = 1;
    mv_collect(&g_scan);
    static uint8_t v0[sizeof(V)], c0[sizeof(g_mvc)];
    memcpy(v0, (const void *)&V, sizeof(V)); memcpy(c0, g_mvc, sizeof(g_mvc));
    int n0 = g_mvc_n;
    printf("--- scan log\n");
    mvw_scan_log(&g_scan);
    printf("--- end\n");
    ASSERT(!memcmp(v0, (const void *)&V, sizeof(V)) && !memcmp(c0, g_mvc, sizeof(g_mvc)) && n0 == g_mvc_n);   /* read only */
    P.scans = 21; printf("--- scan 21\n"); mvw_scan_log(&g_scan); printf("--- end\n");   /* not logged */
    P.scans = 30; printf("--- scan 30\n"); mvw_scan_log(&g_scan); printf("--- end\n");   /* every 10th */
    return 0;
}
"""


def part_f(gv_new: str) -> None:
    """review: load path (diag, '*'), log text, decode name read under the gen protocol"""
    load = between(gv_new, "int gv_probe_load(", "static volatile int g_started")
    assert "g_mvfg = mvfg == 1 || wide_fg;" in load and "g_gvwide_fg = wide_fg;" in load, "diag: mv_fg only for a used gv_wide"
    assert 'list_has_title(GV_DIR "/gv_wide", NULL, NULL, 0, NULL)' in gv_new, "gv_wide: '*' is not a title"
    live = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    assert "for this session" not in live.split("canvas_harvest(void)")[1].split("static uint32_t canvas_build_locked")[0].replace("egomo dropped 5 times: off for this session", ""), "beta13: the canvas has no session-off for game vectors"
    assert "cv_mv_off" not in live and "gv_mvfg_drop_limit" not in live and "gv_mvfg_drop_limit" not in gv_new, "beta13: the drop limit is gone"
    inv = between(gv_new, "static void mvw_invalid(void)", "// ---- gv_wide end")
    assert "V.gen" in inv.split("lg(")[0] and "name[" in inv, "mvw_invalid copies the decode name under the gen protocol"
    print("gv_wide review fixes: diag mode, '*', limits, log text, name copy")


def part_e(gv_new: str) -> None:
    """diagnostics (read only): every vector-like target of a scan with the reason of each gate, the depth the canvas
    would need; probe_scan calls it only with the flag"""
    ps = fn(gv_new, "probe_scan")
    assert "    if (g_gvwide) mvw_scan_log(f);\n" in ps, "probe_scan: mvw_scan_log only with the flag"
    assert ("if (g_probe && !track && !g_mv && g_gvwide && g_gvwc.walk_ms) R.pf.budget_us = g_gvwc.walk_ms * 1000u;"
            in gv_new), "walk=<ms>: the budget of a scan frame (the load-time value is overwritten every frame)"
    out = run_c("gvwide_diag", HARNESS + '#include "gvwide.c"\n' + VN_STUB + gv_parts(gv_new, True) + DIAG_MAIN)
    log = between(out, "--- scan log", "--- end")
    lines = [x for x in log.splitlines() if "GVW scan 1 cand" in x]
    assert len(lines) == 4, log
    assert "08a2440000" in lines[0] and "standard: not display size" in lines[0] and "gv_wide: ok" in lines[0], lines[0]
    assert "08ba2b0000" in lines[1] and "standard: score" in lines[1] and "gv_wide: ok" in lines[1], lines[1]
    assert "standard: format" in lines[2] and "gv_wide: format (16_16 only)" in lines[2], lines[2]
    assert "standard: format" in lines[3] and "bpp 8" in lines[3], lines[3]
    assert "4 vector-like targets; depth 08aac30000" in log and "1408x792" in log and "NOT 1920x1080" in log, log
    assert "GVW" not in between(out, "--- scan 21", "--- end") and "GVW scan 30" in between(out, "--- scan 30", "--- end")
    print("gv_wide diagnostics: candidate table with both gates' reasons and the depth size, read only, scans 1-20 + every 10th")


def main() -> None:
    gv_new = (SRC / "gv.c").read_text(encoding="utf-8")
    part_a()
    part_b(gv_new)
    part_c(gv_new)
    part_d_static()
    part_d_runtime()
    part_e(gv_new)
    part_f(gv_new)
    print("test_gv_wide: all checks passed")


if __name__ == "__main__":
    main()
