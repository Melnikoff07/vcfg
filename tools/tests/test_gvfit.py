#!/usr/bin/env python3
"""gvfit: the units of an unconfirmed gv_wide velocity target from a regression on the canvas check cells
(classic/source/gvfit.c, REPORT_GVCAL.txt). Runs on the host (clang -> lli, like test_gv_walk).

A. gvfit.c against its Python reference (tools/gvcal_offline/gvfit_ref.py) on the same synthetic gmv_stats frames
   (pan + zoom camera, 15 % wrong own-flow cells, per-frame TAA jitter, every 5th frame still): each convention of the
   walk (FLOAT px / uv / -px / -uv / -ndc / +ndc, SNORM -uv, UNORM u-uv), render-scale px (px*2) and one convention
   outside the list (NDC with y down -> 'fit', the fitted numbers); the same decision on the same frame, the numbers
   within 1e-3. No decision on still / fade frames, on a raw value that is noise, constant, or the image itself.
   Exclusion: an excluded decode is not proposed again (px excluded -> nothing; +ndc excluded on NDC y-down -> 'fit').
B. gvfit_order / gvfit_same: the fitted decode at the current index, the rest in their order without its twin.
C. gv.c glue (GV_FIT 1, the test_gv_walk / test_gvcache harness): a writer-unknown FLOAT target starts the walk at
   decode 1/6 'px'; the shadow frames (raw = -uv) go through gv_mvfg_fit -> gvf_tick; the fit switches to '-uv' at
   index 0 (a new target generation, not counted as a failure, '-uv' moved: still 6 decodes), log + gvw note; a later failure of '-uv'
   moves to 'px' (the old current, index 1) and the fit never names '-uv' again; frames of another generation are
   dropped; a fit that names the current decode changes nothing; a seeded target is not fitted; without gv_wide the
   box stays empty.
D. static: the canvas hook, gmv_stats layout (gmv.py / canvas_plan.h / gvfit.h), drop limit, GV_FIT on in the plugin.
G. f1x, the NP13 console condition: gv_probe_load on mv_fg 'CUSA08519 mv=08c2610000 / CUSA13323 / CUSA10249', no
   gv_wide file -> default search; shadow frames reach the fit; while it cannot decide, the gvw journal gets 'GVF start',
   state notes (cells by reason, box-full drops, skips), the state at a failed decode, one skip note per reason;
   informative frames on the same flags -> FIT '-uv'. Fails on d092dc3 (no GVF note in the journal).
"""
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "gvfit"
sys.path.insert(0, str(ROOT / "tools" / "gvcal_offline"))
import gvfit_ref as G  # noqa: E402

W, H = 1920.0, 1080.0


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run_c(name: str, code: str, args=()) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(code, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc), *args], capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout[-4000:], r.stderr[-2000:])
    return r.stdout


# ---------------------------------------------------------------- A: synthetic frames
CX = (7 + 59 * np.arange(8)) * 4 + 2 - W / 2
CY = (5 + 33 * np.arange(8)) * 4 + 2 - H / 2
PX, PY = np.meshgrid(CX, CY)
PX, PY = PX.ravel(), PY.ravel()


def frames(conv: str, n: int, seed: int, kind: str = "real", ymove: float = 9.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros((n, 64, 12), np.float32)
    for t in range(n):
        pan = np.array([25 * np.sin(.21 * t + .5) + 3, ymove * np.sin(.13 * t + 1.1)])
        z = .01 * np.sin(.17 * t)
        true = np.stack([pan[0] + z * PX, pan[1] + z * PY], 1)
        own = true + rng.normal(0, .3, true.shape)
        bad = rng.random(64) < .15
        own[bad] = rng.uniform(-30, 30, (int(bad.sum()), 2))
        m = true + rng.uniform(-.5, .5, 2)                     # TAA jitter: one offset per frame
        raw = {
            "px": m, "uv": m / [W, H], "-px": -m, "-uv": -m / [W, H], "-ndc": -2 * m / [W, H],
            "+ndc": m * [2 / W, -2 / H], "px*2": m / 2, "fit": m * [2 / W, 2 / H],
            "u-uv": np.round(np.clip((m / [W, H] + 1) / 2, 0, 1) * 65535) / 65535,
            "snorm-uv": np.round(np.clip(-m / [W, H], -1, 1) * 32767) / 32767,
            "noise": rng.normal(0, .01, (64, 2)), "const": np.full((64, 2), .25),
            "huge": 100000.0 + 0.05 * (m / 40),
            "image": np.stack([np.sin(PX * .01 + t), np.cos(PY * .013 - t)], 1),
        }[conv]
        e0 = np.full(64, .1)
        eown = np.full(64, .02)
        if kind == "fade":
            eown = e0.copy()
        if kind == "still" or t % 5 == 4:
            e0 = np.full(64, .005)
        out[t, :, 1] = e0
        out[t, :, 4:6] = own
        out[t, :, 6:8] = raw
        out[t, :, 8] = eown
    return out


A_MAIN = r"""
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void *fopen(const char *, const char *);
extern size_t fread(void *, size_t, size_t, void *);
extern int fclose(void *);
extern int atoi(const char *);
extern void exit(int);
#include "gvwide.c"
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
#include "gvfit.c"
static float st[GVF_STATS_FLOATS], rd[64 * 12];
int main(int argc, char **argv)
{
    /* argv: file, frames, num, exclude-name (or -), reinit-after-exclusion flag */
    void *fp = fopen(argv[1], "rb");
    int n = atoi(argv[2]);
    static gvfit_t f;
    gvfit_init(&f, (uint32_t)atoi(argv[3]), 1920u, 1080u);
    printf("nh %d\n", f.nh);
    for (int t = 0; t < n; t++) {
        if (fread(rd, sizeof(float), 64 * 12, fp) != 64 * 12) { printf("short\n"); exit(2); }
        for (int k = 0; k < GVF_STATS_FLOATS; k++) st[k] = 0.f;
        for (int j = 0; j < 64; j++) {
            for (int c = 0; c < 4; c++) { st[4 * j + c] = rd[12 * j + c]; st[GVF_B1 + 4 * j + c] = rd[12 * j + 4 + c]; st[GVF_B2 + 4 * j + c] = rd[12 * j + 8 + c]; }
        }
        gvw_dec_t d;
        if (gvfit_add(&f, st, &d)) {
            printf("DEC %d %s %.6g %.6g %.6g %.6g inf %u\n", t, d.name, d.ax, d.ay, d.bx, d.by, f.inf);
            if (argv[4][0] != '-' && !strcmp(d.name, argv[4])) { gvfit_exclude(&f, &d); printf("EXCL %s\n", d.name); }
        }
    }
    fclose(fp);
    printf("END inf %u a %.6g %.6g r2 %.4f %.4f\n", f.inf, f.a[0], f.a[1], f.r2[0], f.r2[1]);
    return 0;
}
"""


def ref_run(fr: np.ndarray, num: int, excl: str = "-"):
    g = G.GvFit(num)
    dec = []
    for t in range(len(fr)):
        d = g.add(fr[t].astype(np.float64))
        if d is not None:
            dec.append((t, d))
            if excl != "-" and d[0] == excl:
                g.excluded.add(d[0]); g.decided = None; g.last = None; g.stable = 0
    return dec


def c_run(fr: np.ndarray, num: int, excl: str = "-"):
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / "frames.bin"
    fr.astype(np.float32).tofile(p)
    out = run_c("gvfit_unit", A_MAIN, [str(p), str(len(fr)), str(num), excl])
    dec = []
    for m in re.finditer(r"^DEC (\d+) (\S+) (\S+) (\S+) (\S+) (\S+)", out, re.M):
        dec.append((int(m.group(1)), (m.group(2), *map(float, m.group(3, 4, 5, 6)))))
    return dec, out


def same_dec(c, p):
    assert len(c) == len(p), (c, p)
    for (tc, dc), (tp, dp) in zip(c, p):
        assert tc == tp and dc[0] == dp[0], (c, p)
        for x, y in zip(dc[1:], dp[1:]):
            assert abs(x - y) <= 1e-3 * max(abs(x), abs(y), 1.0), (dc, dp)


def part_a() -> None:
    # 'y-down' = NDC with y down (not a named decode): x alone names '+ndc' while y is not determined; once the canvas
    # fails it (excluded here) nothing else is named (a free 'fit' is off, review R-GC1)
    cases = [("px", 7, ["px"]), ("uv", 7, ["uv"]), ("-px", 7, ["-px"]), ("-uv", 7, ["-uv"]), ("-ndc", 7, ["-ndc"]),
             ("+ndc", 7, ["+ndc"]), ("px*2", 7, ["px*2"]), ("fit", 7, ["+ndc"]), ("u-uv", 0, ["u-uv"]),
             ("snorm-uv", 1, ["-uv"])]
    lines = []
    for k, (conv, num, want) in enumerate(cases):
        fr = frames(conv, 160, 10 + k)
        excl = "+ndc" if conv == "fit" else "-"
        c, out = c_run(fr, num, excl)
        p = ref_run(fr, num, excl)
        same_dec(c, p)
        assert [d[1][0] for d in c] == want, (conv, c, out[-400:])
        lines.append(" -> ".join(f"{d[1][0]}@{d[0]}" for d in c) + f" ({'y-down' if conv == 'fit' else conv})")
    # no decision: still / fade frames, raw = noise / constant / the image / a huge raw with a tiny spread (degenerate:
    # a = 0 must come with R2 = 0, review R-GC1)
    for conv, kind in (("-uv", "still"), ("-uv", "fade"), ("noise", "real"), ("const", "real"), ("image", "real"),
                       ("huge", "real")):
        fr = frames(conv, 200, 3, kind)
        c, _ = c_run(fr, 7)
        assert not c and not ref_run(fr, 7), (conv, kind, c)
    r = np.linspace(-20, 20, 200)
    a, b, r2, n_in, sd, mr = G.robust_fit(100000.0 + 0.05 * (r / 40), r)
    assert a == 0 and r2 == 0, (a, r2)
    # exclusion: px excluded -> no other decode fits
    fr = frames("px", 200, 21)
    c, _ = c_run(fr, 7, "px")
    assert [d[1][0] for d in c] == ["px"], c
    same_dec(c, ref_run(fr, 7, "px"))
    print("A gvfit.c = Python reference; decisions " + ", ".join(lines) +
          "; none on still / fade / noise / constant / image / degenerate raw (a = 0, R2 = 0); px only once")

# ---------------------------------------------------------------- B: order
B_MAIN = r"""
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#include "gvwide.c"
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
#include "gvfit.c"
static void names(const gvw_dec_t *h, int n, char *o) { o[0] = 0; for (int i = 0; i < n; i++) { strcat(o, h[i].name); strcat(o, " "); } }
int main(void)
{
    gvw_dec_t h[GVW_MAXH], o[GVW_MAXH + 2], d; char s[200];
    int n = gvw_hyps(0, 5u, 7u, 0u, 1920u, 1080u, h, GVW_MAXH);
    ASSERT(n == 6);
    d = h[3];   /* -uv */
    int k = gvfit_order(h, n, 0, &d, o, GVW_MAXH + 2); names(o, k, s); printf("%s\n", s);
    ASSERT(k == 6 && !strcmp(s, "-uv px uv -px -ndc +ndc "));
    memset(&d, 0, sizeof(d)); d.ax = 960.f; d.ay = 540.f; strcpy(d.name, "fit");
    k = gvfit_order(h, n, 2, &d, o, GVW_MAXH + 2); names(o, k, s); printf("%s\n", s);
    ASSERT(k == 7 && !strcmp(s, "px uv fit -px -uv -ndc +ndc "));
    gvw_dec_t o2[GVW_MAXH + 2];   /* a second insertion on the first list (the per-address jumps of gv.c) */
    int k2 = gvfit_order(o, k, 3, &h[5], o2, GVW_MAXH + 2); names(o2, k2, s); printf("%s\n", s);
    ASSERT(k2 == 7 && !strcmp(s, "px uv fit +ndc -px -uv -ndc "));
    ASSERT(gvfit_same(&h[3], &o[4]) && !gvfit_same(&h[3], &h[1]));
    printf("B ok\n");
    return 0;
}
"""


def part_b() -> None:
    out = run_c("gvfit_order", B_MAIN)

    assert "B ok" in out, out
    print("B gvfit_order: '-uv' at index 0 -> -uv px uv -px -ndc +ndc; 'fit' at index 2 -> px uv fit -px -uv -ndc +ndc; "
          "a second insertion keeps the first")


# ---------------------------------------------------------------- C: gv.c glue
C_MAIN = r"""
static float sst[GVF_STATS_FLOATS];
static uint32_t rs = 12345u;
static float urand(void) { rs ^= rs << 13; rs ^= rs >> 17; rs ^= rs << 5; return (float)(rs >> 8) / 16777216.f; }
/* one shadow frame: camera pan + zoom, raw in the convention conv (0 -uv, 1 px) */
static void mkframe(int t, int conv)
{
    for (int k = 0; k < GVF_STATS_FLOATS; k++) sst[k] = 0.f;
    float sx = 0, cx = 0;
    /* no libm: a small table of pans */
    static const float pan[16][2] = { {20,3},{-14,6},{8,-9},{25,1},{-22,-4},{3,7},{-6,-8},{17,5},{-11,2},{12,-6},{-25,8},{5,-2},{14,9},{-9,-7},{22,-3},{-3,4} };
    float px = pan[t % 16][0], py = pan[t % 16][1], z = .004f * (float)((t % 7) - 3);
    (void)sx; (void)cx;
    float jx = urand() - .5f, jy = urand() - .5f;
    for (int j = 0; j < 64; j++) {
        float X = (float)((7 + 59 * (j % 8)) * 4 + 2) - 960.f, Y = (float)((5 + 33 * (j / 8)) * 4 + 2) - 540.f;
        float fx = px + z * X, fy = py + z * Y;
        float mx = fx + jx, my = fy + jy;
        sst[4 * j + 1] = .1f;
        sst[GVF_B1 + 4 * j + 0] = fx + .6f * (urand() - .5f);
        sst[GVF_B1 + 4 * j + 1] = fy + .6f * (urand() - .5f);
        sst[GVF_B1 + 4 * j + 2] = conv == 0 ? -mx / 1920.f : mx;
        sst[GVF_B1 + 4 * j + 3] = conv == 0 ? -my / 1080.f : my;
        sst[GVF_B2 + 4 * j] = .02f;
    }
}
static void fsession(int wide)
{
    session13323(wide);
    memset(&g_gvf, 0, sizeof(g_gvf)); memset(g_gvf_ord, 0, sizeof(g_gvf_ord)); g_gvf_box.full = 0;
    g_gvf_addr = 0; g_gvf_num = 99u; g_gvf_seen = 0; g_gvf_inf_log = 0;
}
/* the canvas hands frames of the current generation, the IO thread ticks after each */
static int feed(int n, int conv, int t0)
{
    for (int t = 0; t < n; t++) {
        uint32_t tt[8], b, gen; uint64_t a; float sc;
        if (gv_mvfg_target(tt, &a, &b, &gen, &sc) != 1) return t;
        mkframe(t0 + t, conv);
        gv_mvfg_fit(sst, gen);
        gvf_tick();
    }
    return n;
}
int main(void)
{
    fs_reset();
    /* C1: writer unknown FLOAT target, the walk starts at 'px'; raw is -uv: the fit jumps to '-uv' */
    fsession(1);
    pm4_rt_t r1[1] = { tso(AX, 7, 1920, 1080, 960) };
    scan_rows(r1, 1);
    ASSERT(V.ok && V.wide && V.hyp == 0 && !strcmp(V.dec.name, "px") && V.nhyp == 6);
    uint32_t gen0 = V.gen, lost0 = V.lost;
    feed(40, 0, 0);
    ASSERT(seen("GVF fit of 1524c80000 (16_16 FLOAT 1920x1080) started"));
    ASSERT(seen("GVF 1524c80000 decided: frames"));
    ASSERT(seen("GVF 1524c80000: the fit names decode '-uv' (flow x = -1920 * raw + 0, y = -1080 * raw + 0): it goes to "
                "the canvas check now, before decode 1/6 'px'"));
    ASSERT(V.ok && V.wide && V.addr == AX && V.hyp == 0 && !strcmp(V.dec.name, "-uv") && V.nhyp == 6 && V.gen != gen0);
    ASSERT(V.lost == lost0 && !g_mvw_next_req);                         /* not a failure of 'px' */
    ASSERT(seen("GVW velocity target cached: 1524c80000") && seen("decode 1/6 '-uv'"));
    { int fitn = 0; for (uint32_t i = g_gvwn.tail; i != g_gvwn.head; i++) fitn += strstr(g_gvwn.line[i % GVW_NOTE_N], "FIT 1524c80000 '-uv'") != 0; ASSERT(fitn == 1); }
    printf("C1 ok\n");
    /* trust is per generation: the new decode needs GV_TRUST_GOOD good checks of its own */
    ASSERT(!gv_mvfg_trusted(V.gen));
    /* C2: the canvas fails '-uv' -> the next decode is 'px' (index 1), the fit never names '-uv' again */
    log_clear();
    gv_mvfg_invalid();                                   /* canvas thread: a request only, V untouched */
    ASSERT(V.ok && g_mvinv_req == V.gen + 1u);
    mvinv_tick();                                        /* IO thread applies it */
    ASSERT(!V.ok && g_mvw_next_req == AX && !g_mvinv_req);
    mvfg_pick();
    ASSERT(V.ok && V.hyp == 1 && !strcmp(V.dec.name, "px") && V.nhyp == 6);
    ASSERT(g_gvf.excl != 0u);
    feed(60, 0, 40);
    ASSERT(!seen("the fit names decode '-uv'") && V.hyp == 1 && !strcmp(V.dec.name, "px"));
    /* a failure of an older generation (the decode before the fit's jump) is ignored */
    {
        uint32_t g = V.gen, h = V.hyp;
        log_clear();
        gv_mvfg_invalid_gen(g - 2u);
        mvinv_tick();
        ASSERT(V.ok && V.gen == g && V.hyp == h && !g_mvw_next_req);
        ASSERT(seen("GVM canvas check failure of target generation") && seen("ignored"));
        gv_mvfg_invalid_gen(g);                          /* the current one is applied */
        mvinv_tick();
        ASSERT(!V.ok && g_mvw_next_req == AX);
        mvfg_pick();
        ASSERT(V.ok && V.hyp == h + 1);
    }
    printf("C2 ok\n");
    /* C3: frames of another generation are dropped; a fit naming the current decode changes nothing */
    fsession(1);
    scan_rows(r1, 1);
    mkframe(0, 1);
    gv_mvfg_fit(sst, V.gen + 2u); gvf_tick();
    ASSERT(g_gvf_seen == 0 && !g_gvf_box.full);
    uint32_t g1 = V.gen;
    feed(40, 1, 0);
    ASSERT(seen("GVF 1524c80000: the fit names the current decode 1/6 'px': the canvas check goes on (30 good checks to trust)"));
    ASSERT(V.gen == g1 && V.hyp == 0 && !strcmp(V.dec.name, "px") && V.nhyp == 6);
    printf("C3 ok\n");
    /* C4: without gv_wide the box stays empty; a seeded target is not fitted */
    fsession(0);
    mkframe(0, 0);
    gv_mvfg_fit(sst, 0u);
    ASSERT(!g_gvf_box.full);
    fsession(1);
    scan_rows(r1, 1);
    V.seeded = 1;
    feed(40, 0, 0);
    ASSERT(g_gvf_seen == 0 && !strcmp(V.dec.name, "px"));
    printf("C4 ok\n");
    /* C6: back at an address after the fit was elsewhere: the decodes before the current index (failed) are excluded */
    fsession(1);
    scan_rows(r1, 1);
    gv_mvfg_invalid(); mvinv_tick(); mvfg_pick();           /* 'px' failed: now 'uv' (index 1) */
    ASSERT(V.ok && V.hyp == 1 && !strcmp(V.dec.name, "uv"));
    g_gvf_addr = 0x777ull;                                  /* the fit was at another address meanwhile */
    log_clear();
    feed(40, 1, 0);                                         /* raw in display px: would name 'px' */
    ASSERT(seen("GVF fit of 1524c80000") && !seen("the fit names decode 'px'") && V.hyp == 1);
    printf("C6 ok\n");
    return 0;
}
"""


def part_c() -> None:
    tgw = load("test_gv_walk")
    body = tgw.glue_body()
    assert '#include "gvwide.c"' in body and tgw.GLUE in body
    body = body.replace('#include "gvwide.c"', '#include "gvwide.c"\n#define GV_FIT 1\n#include "gvfit.c"', 1)
    glue = tgw.GLUE[:tgw.GLUE.index("int main(void)")]
    extra = tgw.GVC.fn("gv_mvfg_invalid_gen") + tgw.GVC.fn("gv_mvfg_wide_strict")
    body = body.replace(tgw.GLUE, glue + extra + C_MAIN)
    out = run_c("gvfit_glue", body)
    for k in ("C1 ok", "C2 ok", "C3 ok", "C4 ok", "C6 ok"):
        assert k in out, out[-3000:]
    n = re.search(r"GVF 1524c80000 decided: frames (\d+)", out).group(1)
    print(f"C gv.c glue: fit -> '-uv' at index 0 after {n} shadow frames (new generation, not a failure, the list keeps 6 decodes), "
          "'-uv' failing -> 'px' at index 1, never named again; other generation dropped; agreeing fit keeps the decode; "
          "no gv_wide / seeded: nothing")


# ---------------------------------------------------------------- E: canvas (canvas_live.h, test_canvas_runtime harness)
E_MAIN = r'''
#define GV_HAS_WIDE 1
static int wide_on = 1, wide_tgt = 1, wide_notes = 0;
static float wide_dec[4] = { 1920.f, 1080.f, 0.f, 0.f };
static int gv_wide_on(void) { return wide_on; }
static int gv_mvfg_wide(float d[4]) { if (!wide_on || !wide_tgt || !mvfg_mode) return 0; memcpy(d, wide_dec, 16); return 1; }
static uint32_t gv_mvfg_drop_limit(void) { return 12u; }
static int gv_mvfg_check_wide(const float *st) { (void)st; return 0; }
static void gv_mvfg_wide_note(uint32_t g, uint32_t n, uint32_t b) { (void)g; (void)n; (void)b; wide_notes++; }
#define GV_HAS_TRUST 1
#define GV_MV_QUIET_MAX 120u
static int trusted = 0;
static int gv_mvfg_trusted(uint32_t g) { (void)g; return trusted; }
static int gv_mvfg_moving(const float *st) { (void)st; return 0; }
static void gv_mvfg_window(uint32_t sh, uint32_t g, uint32_t n, uint32_t b, uint32_t q) { (void)sh; (void)g; (void)n; (void)b; (void)q; }
#define GV_HAS_FIT 1
static int fit_calls = 0, inv_calls = 0, strict = 0; static uint32_t fit_gen = 0, inv_gen = 0;
static void gv_mvfg_fit(const float *st, uint32_t gen) { (void)st; fit_calls++; fit_gen = gen; }
static void gv_mvfg_invalid_gen(uint32_t gen) { inv_calls++; inv_gen = gen; }
static int gv_mvfg_wide_strict(void) { return strict && wide_tgt && mvfg_mode; }
#include "canvas_live.h"
#define CHECK(x) do { if (!(x)) { printf("gvfit canvas check line %d failed\n",__LINE__); return __LINE__; } } while (0)
static size_t cv_pool_need(void) { return CV_POOL_BYTES; }
static void finish(uint32_t seq, float reset) {
    volatile uint64_t *t=(volatile uint64_t *)(cv_ctl+cv_pending_slot*CV_SLOT_BYTES+CV_STAMPS);
    for (unsigned i=0;i<=CV_COUNT;i++) t[i]=1000u+100u*i;
    t[CV_COUNT+1u]=t[CV_WAIT_PASS]+10u;
    *(float *)(g_work+CV_RESET_OFFSET)=reset;
    *cv_label=seq;
}
static void stats(float ev, float e0, float mag) {
    float *st = (float *)(g_work+CV_GMV_STATS_OFFSET);
    for (unsigned j=0;j<64u;j++) { st[4*j]=ev; st[4*j+1]=e0; st[4*j+2]=mag; st[4*j+3]=.5f; }
}
static uint32_t seq = 2, *d = 0, tail[64];
static uint64_t b = 0x123400000ull, mid = 0x125000000ull;
/* one frame: the stats judge the frame built before (harvest of the pending one) */
static int frame(float ev, float e0, float mag) {
    stats(ev, e0, mag);
    if (!canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail)) return 0;
    finish(seq,0.f); seq++;
    return 1;
}
int main(void) {
    tail[0] = PKT3(0x10,63,0);
    CHECK(canvas_build(&d,b,mid,1920,8,0,1,33333,1,1,15,tail)); finish(1,3.f);
    zfg_mode=1; mvfg_mode=1; trusted=0; sim_mgen=4;
    CHECK(frame(.05f,.1f,2.f));
    /* E1: 10 bad frames of generation 4, then the fit's generation 6: its bad run starts at 0 */
    for (int f = 0; f < 10; f++) CHECK(frame(.1f,.1f,2.f));
    CHECK(inv_calls == 0 && cv_mv_bad >= 9u);
    sim_mgen = 6;
    for (int f = 0; f < 14; f++) CHECK(frame(.1f,.1f,2.f));
    CHECK(inv_calls == 0);            /* gen 4 had 10 + 1 in flight, gen 6 has 13 now: no drop yet */
    for (int f = 0; f < 4 && !inv_calls; f++) CHECK(frame(.1f,.1f,2.f));
    CHECK(inv_calls == 1 && inv_gen == 6u);   /* the generation these checks judged */
    CHECK(fit_calls > 20 && fit_gen == 6u);   /* shadow frames of the wide target went to gv with their generation */
    /* E2: a px-scale decode: sv = 0.6 s0 passes 0.75 but not 0.5 */
    mvfg_mode = 1; sim_mgen = 8; strict = 0;
    uint32_t good0 = cv_mvn_good;
    for (int f = 0; f < 6; f++) CHECK(frame(.06f,.1f,2.f));
    CHECK(cv_mvn_good >= good0 + 5u);
    strict = 1; sim_mgen = 10;
    uint32_t bad0 = cv_mvn_bad; good0 = cv_mvn_good;
    for (int f = 0; f < 6; f++) CHECK(frame(.06f,.1f,2.f));
    CHECK(cv_mvn_bad >= bad0 + 5u && cv_mvn_good <= good0 + 1u);
    for (int f = 0; f < 6; f++) CHECK(frame(.04f,.1f,2.f));   /* 0.4 s0: good under the strict check too */
    CHECK(cv_mvn_good >= good0 + 5u);
    /* E3: trusted: no frames to the fit */
    trusted = 1; strict = 0; int fc = fit_calls;
    for (int f = 0; f < 4; f++) CHECK(frame(.02f,.1f,2.f));
    CHECK(fit_calls <= fc + 1);
    printf("E canvas ok\n");
    return 0;
}
'''


def part_e() -> None:
    tcr = load("test_canvas_runtime")
    text = (HERE / "test_canvas_runtime.py").read_text(encoding="utf-8")
    s0 = text.index("pre=r'''") + len("pre=r'''")
    pre = text[s0:text.index("'''\n    checks=", s0)]
    assert "*gen=4; *scale=1.f; return 1;" in pre
    pre = pre.replace("*gen=4; *scale=1.f; return 1;", "*gen=sim_mgen; *scale=1.f; return 1;")
    pre = pre.replace("static int mvfg_mode=0, mvfg_invalid_calls=0;", "static int mvfg_mode=0, mvfg_invalid_calls=0; static uint32_t sim_mgen=4;")
    code = tcr.macro('PKT3') + pre + tcr.DESC[tcr.DESC.index('static inline void make_t_ex'):
                                               tcr.DESC.index('static inline void fill_pcopy8_table')]
    code += tcr.macro('PASS_BARRIER') + tcr.macro('SET_PASS') + E_MAIN
    out = run_c("gvfit_canvas", code)
    assert "E canvas ok" in out, out[-3000:]
    print("E canvas: the bad run is per target generation (10 bad of gen 4 + 14 of gen 6: no drop; the drop names gen 6), "
          "shadow frames to gv with their generation, a px-scale decode needs sv <= 0.5 s0, trusted: no fit frames")

# ---------------------------------------------------------------- F: two threads on V
F_MAIN = r"""
extern uintptr_t _beginthreadex(void *, unsigned, unsigned (*)(void *), void *, unsigned, unsigned *);
static volatile int io_stop = 0, io_done = 0; static volatile uint32_t io_picks = 0, io_rescans = 0;
static pm4_rt_t frow[1];
static unsigned io_fn(void *u)
{
    (void)u;
    while (!io_stop) {
        mvinv_tick();
        if (__atomic_load_n(&g_mvw_next_req, __ATOMIC_ACQUIRE)) { mvfg_pick(); io_picks++; }
        gvf_tick();
        if (!V.ok && !g_mvw_next_req) {                    /* a fresh walk (the IO thread owns V) */
            memset(g_mvw, 0, sizeof(g_mvw)); memset(g_mvban, 0, sizeof(g_mvban)); memset(g_gvf_ord, 0, sizeof(g_gvf_ord));
            g_mvw_ndead = 0; g_mvw_gaveup = 0; g_mvw_unk_n = 0; g_mvw_unk_addr = 0; g_mvw_unk_next = 0; g_gvf_addr = 0;
            if (logn > 30000u) log_clear();
            scan_rows(frow, 1); io_rescans++;
        }
    }
    io_done = 1;
    return 0;
}
static int is_dec(const float *d)
{
    gvw_dec_t h[GVW_MAXH];
    int n = gvw_hyps(0, 5u, 7u, 0u, 1920u, 1080u, h, GVW_MAXH);
    for (int i = 0; i < n; i++) if (d[0] == h[i].ax && d[1] == h[i].ay && d[2] == h[i].bx && d[3] == h[i].by) return 1;
    return 0;
}
int main(void)
{
    fsession(1);
    frow[0] = tso(AX, 7, 1920, 1080, 960);
    scan_rows(frow, 1);
    _beginthreadex(0, 0, io_fn, 0, 0, 0);
    uint32_t reads = 0, torn = 0, odd = 0, fails = 0, stale = 0;
    for (uint32_t i = 0; i < 400000u && io_picks < 1500u; i++) {
        uint32_t tt[8], b, gen; uint64_t a; float sc, dec[4];
        if (gv_mvfg_target(tt, &a, &b, &gen, &sc) != 1) continue;
        reads++;
        odd += gen & 1u;
        if (gv_mvfg_wide(dec) && !is_dec(dec)) torn++;
        if (i % 5u == 0u) { gv_mvfg_invalid_gen(gen); fails++; }
        else if (i % 11u == 0u) { gv_mvfg_invalid_gen(gen - 2u); stale++; }
        else { mkframe((int)i, 0); gv_mvfg_fit(sst, gen); }
    }
    io_stop = 1;
    while (!io_done) {}
    printf("F reads %u picks %u rescans %u fails %u stale %u torn %u odd %u gen %u\n", reads, io_picks, io_rescans, fails,
           stale, torn, odd, V.gen);
    ASSERT(reads > 1000u && io_picks > 100u && torn == 0u && odd == 0u && !(V.gen & 1u));
    printf("F ok\n");
    return 0;
}
"""


def part_f() -> None:
    tgw = load("test_gv_walk")
    body = tgw.glue_body()
    body = body.replace('#include "gvwide.c"', '#include "gvwide.c"\n#define GV_FIT 1\n#include "gvfit.c"', 1)
    glue = tgw.GLUE[:tgw.GLUE.index("int main(void)")]
    cm = C_MAIN[:C_MAIN.index("int main(void)")]
    extra = tgw.GVC.fn("gv_mvfg_invalid_gen") + tgw.GVC.fn("gv_mvfg_wide_strict") + tgw.GVC.fn("gv_mvfg_wide")
    body = body.replace(tgw.GLUE, glue + extra + cm + F_MAIN)
    body = body.replace('    printf("  lg: %s", line);\n', '')      # quiet: the IO thread logs thousands of lines
    out = run_c("gvfit_threads", body)
    assert "F ok" in out, out[-3000:]
    print("F two threads: " + re.search(r"F reads .*", out).group(0) +
          " - the canvas thread only publishes {gen} failures, the IO thread alone writes V: no torn decode, no odd gen")

# ---------------------------------------------------------------- D: static
def part_d() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    cl = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    gh = (SRC / "gvfit.h").read_text(encoding="utf-8")
    plan = (SRC / "canvas_plan.h").read_text(encoding="utf-8")
    gmv = (ROOT / "classic" / "canvas" / "gmv.py").read_text(encoding="utf-8")
    bld = (ROOT / "classic" / "canvas" / "build.py").read_text(encoding="utf-8")
    assert "#if CV_TRUST && CV_WIDE && defined(GV_HAS_FIT)" in cl
    assert "if (cv_mv_spend && cv_mv_wpend) gv_mvfg_fit((const float *)(g_work + CV_O(GMV_STATS)), cv_mv_wpgen);" in cl
    assert "#define GV_HAS_FIT 1" in (SRC / "gv.h").read_text(encoding="utf-8")
    assert "#if !defined(GV_FIT) && defined(__PS4__)\n#define GV_FIT 1" in gv
    assert "if (g_gvwide_fg && g_scan_state != 2) gvf_tick();" in gv
    assert "return g_gvwide_fg ? 3u + GVW_HMAX : 3u;" in gv
    # review R-GC1: one writer of V, bad run per generation, failure names its generation, strict px-scale check
    k = gv.index("void gv_mvfg_invalid(void)\n{")
    inv = gv[k:k + 900]
    assert inv.index("if (!g_mvinv_apply) {") < inv.index("mvw_invalid();") < inv.index("__atomic_add_fetch(&V.gen")
    assert "if (!g_mvinv_apply) { __atomic_store_n(&g_mvinv_req," in inv
    assert "    mvinv_tick();   // the canvas check failed a target generation" in gv
    assert "if (cv_mv_pgen != cv_mv_bgen) { cv_mv_bgen = cv_mv_pgen; cv_mv_bad = 0; }" in cl
    assert "if (r > 0 && cv_mv_wpstrict) r = canvas_mv_check_k((const float *)(g_work + CV_O(GMV_STATS)), .5f);" in cl
    assert "gv_mvfg_invalid_gen(cv_mv_pgen);" in cl
    assert "#define GVF_FREE_FIT 0" in (SRC / "gvfit.c").read_text(encoding="utf-8")
    floats = int(re.search(r"#define GVF_STATS_FLOATS (\d+)u", gh).group(1))
    b1 = int(re.search(r"#define GVF_B1 +(\d+)u", gh).group(1))
    b2 = int(re.search(r"#define GVF_B2 +(\d+)u", gh).group(1))
    assert int(re.search(r"#define CV_GMV_STATS_BYTES (\d+)u", plan).group(1)) == 4 * floats == 3072
    assert "('gmv_stats',64*48)" in bld
    assert f"b1 = k.op('add', base, {b1})" in gmv and f"b2 = k.op('add', base, {b2})" in gmv
    # speed3: the own flow is loaded only in the 64 sample cells (own_l under on_grid, phi own), still before the store
    assert "own_l = [_ldf(k, cf, k.op('add', k.op('shl', i, 2), c)) for c in range(4)]" in gmv
    assert "k.e(f'  br i1 {on_grid},label %own_ld,label %own_done')" in gmv
    assert gmv.index("own_l = [_ldf(") < gmv.index("k.store_vector('corrected_flow', i, [ax, ay, bx, by])")
    print("D static: canvas hook in the shadow of a wide target, gmv_stats 3 x 64 x 4 floats (block 1 at 256, block 2 "
          "at 512), own flow read before gmv_resolve overwrites it, GV_FIT on in the plugin, drop limit + fit decodes")


# ---------------------------------------------------------------- G: the NP13 console condition (f1x)
G_MAIN = r"""
/* the flag files of the NP13 run, in memory: mv_fg with 13323 listed without a pin, no gv_wide / pcw / f1q file */
static const char *gf_name[2]; static const char *gf_text[2];
static int sceKernelOpen(const char *p, int a, int b)
{
    (void)a; (void)b;
    for (int i = 0; i < 2; i++) if (gf_name[i] && !strcmp(gf_name[i], p)) return 10 + i;
    return -1;
}
static long sceKernelRead(int fd, void *b, size_t n)
{
    const char *t = gf_text[fd - 10];
    size_t k = strlen(t);
    if (k > n) k = n;
    memcpy(b, t, k);
    return (long)k;
}
static int sceKernelClose(int fd) { (void)fd; return 0; }
static void gv_read_title(void) {}
#define klog lg
typedef struct { int dummy; } FILE;   /* no measured profile files */
static FILE *fopen(const char *p, const char *m) { (void)p; (void)m; return 0; }
static size_t fread(void *b, size_t a, size_t n, FILE *f) { (void)b; (void)a; (void)n; (void)f; return 0; }
static int fclose(FILE *f) { (void)f; return 0; }
@PROBE@
static int notes(const char *s)
{
    int n = 0;
    for (uint32_t i = g_gvwn.tail; i != g_gvwn.head; i++) n += strstr(g_gvwn.line[i % GVW_NOTE_N], s) != 0;
    return n;
}
static void notes_clear(void) { g_gvwn.head = g_gvwn.tail = g_gvwn.lost = 0; }
static void dump_notes(void) { for (uint32_t i = g_gvwn.tail; i != g_gvwn.head; i++) printf("  note: %s", g_gvwn.line[i % GVW_NOTE_N]); }
/* a console-like shadow frame the fit cannot use: the cells move (e0 0.1), the own flow does not explain them */
static void mkbad(int t)
{
    mkframe(t, 0);
    for (int j = 0; j < 64; j++) sst[GVF_B2 + 4 * j] = .09f;
}
int main(void)
{
    fs_reset();
    fsession(1);
    /* the decision of gv_probe_load on the NP13 files, not the flags set by hand */
    g_mvfg = g_zfg = g_gvwide = g_gvwide_fg = g_mvsearch = 0;
    gf_name[0] = GV_DIR "/mv_fg"; gf_text[0] = "CUSA08519 mv=08c2610000\nCUSA13323\nCUSA10249\n";
    gf_name[1] = 0; gf_text[1] = 0;
    strcpy(g_title, "CUSA13323");
    ASSERT(probe_decide() == 1);
    ASSERT(g_mvfg == 1 && g_gvwide == 1 && g_gvwide_fg == 1 && g_mvsearch == 1);
    ASSERT(seen("searched by default"));
#ifdef GVF_STATE_EVERY   /* f1x counters (the same test runs against the tree before f1x: it fails on the notes) */
    g_gvf_skip_said = 0; memset(g_gvf_skip_n, 0, sizeof(g_gvf_skip_n)); g_gvf_busy = 0;
#define SKIPN(i) g_gvf_skip_n[i]
#else
    static uint32_t no_skip[7] = { 3u, 0u, 3u, 0u, 0u, 2u, 0u };
#define SKIPN(i) no_skip[i]
#endif
    pm4_rt_t r1[1] = { tso(AX, 7, 1920, 1080, 960) };
    scan_rows(r1, 1);
    ASSERT(V.ok && V.wide && !V.seeded && V.hyp == 0 && !strcmp(V.dec.name, "px"));
    /* G1: shadow frames reach the fit; while it cannot decide, the journal says why (before f1x: nothing at all) */
    notes_clear(); log_clear();
    for (int t = 0; t < 90; t++) {
        uint32_t tt[8], b, gen; uint64_t a; float sc;
        ASSERT(gv_mvfg_target(tt, &a, &b, &gen, &sc) == 1);
        mkbad(t);
        gv_mvfg_fit(sst, gen);
        gv_mvfg_fit(sst, gen);                       /* the box is full: dropped, counted */
        gvf_tick();
    }
    dump_notes();
    ASSERT(seen("GVF fit of 1524c80000 (16_16 FLOAT 1920x1080) started"));
    ASSERT(notes("GVF start 1524c80000 16_16 FLOAT 1920x1080") == 1);
    ASSERT(notes("GVF 1524c80000 first frame 'px': frames 1 inf 0 | cells ok 0 still 0 eown 64 big 0 nan 0") == 1);
    ASSERT(notes("GVF 1524c80000 pending 'px': frames 90 inf 0 | cells ok 0 still 0 eown 5760 big 0 nan 0 | busy 90 skip 0") == 1);
    ASSERT(notes("GVF 1524c80000 no evaluation yet (0 informative frames of 4)") == 2);
    ASSERT(!notes("FIT ") && !g_gvf.decided);
    printf("G1 ok\n");
    /* G2: frames the IO thread does not fit: one log line + one note per reason */
    notes_clear(); log_clear();
    mkframe(0, 0);
    for (int k = 0; k < 3; k++) { gv_mvfg_fit(sst, V.gen + 2u); gvf_tick(); }
    ASSERT(notes("GVF skip: a frame of an older target generation (1524c80000)") == 1 && SKIPN(2) == 3u);
    ASSERT(seen("GVF shadow frame not fitted: a frame of an older target generation (logged once per reason"));
    V.seeded = 1;
    for (int k = 0; k < 2; k++) { gv_mvfg_fit(sst, V.gen); gvf_tick(); }
    ASSERT(notes("GVF skip: the target is seeded from gvcache") == 1 && SKIPN(5) == 2u);
    V.seeded = 0;
    g_gvwide_fg = 0; gv_mvfg_fit(sst, V.gen); gv_mvfg_fit(sst, V.gen); g_gvwide_fg = 1;
    ASSERT(notes("GVF skip: the title is not searched with gv_wide decodes") == 1 && !g_gvf_box.full);
    printf("G2 ok\n");
    /* G3: 'px' fails at the fitted address: the fit's state goes to the journal with the failure */
    notes_clear();
    gv_mvfg_invalid(); mvinv_tick(); mvfg_pick();
    ASSERT(notes("GVF 1524c80000 failed 'px': frames 90 inf 0") == 1);
    ASSERT(V.ok && V.hyp == 1 && !strcmp(V.dec.name, "uv"));
    /* G4: informative frames (raw -uv) on the same console flags: the fit decides and names '-uv' */
    notes_clear(); log_clear();
    feed(40, 0, 0);
    dump_notes();
    ASSERT(seen("the fit names decode '-uv'") && notes("FIT 1524c80000 '-uv'") == 1);
    ASSERT(V.ok && V.hyp == 1 && !strcmp(V.dec.name, "-uv"));
    printf("G ok\n");
    return 0;
}
"""


def part_g() -> None:
    tgw = load("test_gv_walk")
    prod = load("test_gv_prod")
    body = tgw.glue_body()
    body = body.replace('#include "gvwide.c"', '#include "gvwide.c"\n#define GV_FIT 1\n#include "gvfit.c"', 1)
    glue = tgw.GLUE[:tgw.GLUE.index("int main(void)")]
    cm = C_MAIN[:C_MAIN.index("int main(void)")]
    extra = tgw.GVC.fn("gv_mvfg_invalid_gen") + tgw.GVC.fn("gv_mvfg_wide_strict")
    probe = (tgw.GVC.fn("list_has_title") + tgw.GVC.fn("mvfg_own_pin") + tgw.GVC.fn("mvw_title_match") +
             tgw.GVC.fn("mvw_profile_load") + tgw.GVC.fn("scan_load") + tgw.GVC.fn("mvw_load") + prod.probe_decide())
    body = body.replace(tgw.GLUE, glue + extra + cm + G_MAIN.replace("@PROBE@", probe))
    out = run_c("gvfit_console", body)
    for k in ("G1 ok", "G2 ok", "G ok"):
        assert k in out, out[-4000:]
    print("G NP13 console flags (mv_fg without pin, no gv_wide): gv_probe_load -> default search; shadow frames reach the "
          "fit; while it cannot decide the gvw journal gets 'GVF start' / state (cells by reason, busy, skips) / 'no "
          "evaluation yet', the state at a failed decode, one skip note per reason; informative frames -> FIT '-uv'")


# ---------------------------------------------------------------- D2: the shadow keeps the own flow (f4x)
def shadow_order(cl: str, names: list, mv_order: list, base: int, retain: int) -> list:
    """cv_shadow_build (canvas_live.h) in Python: the base order without retain_b, [box8 again if the source still
    has it], the mv passes >= base up to gmv_resolve, retain_b"""
    body = cl[cl.index("static int cv_shadow_build(void)"):]
    body = body[:body.index("\n}\n")]
    o = list(range(base - 1))
    if re.search(r"cv_sh_order\[n\+\+\] = cv_mv_order\[0\];", body):
        o.append(mv_order[0])
    for i in mv_order:
        if i < base:
            continue
        o.append(i)
        if names[i] == "gmv_resolve":
            break
    return o + [retain]


def part_d2() -> None:
    cl = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    plan = (SRC / "canvas_plan.h").read_text(encoding="utf-8")
    sys.path.insert(0, str(ROOT / "classic" / "canvas"))
    import graph  # noqa: E402
    # build.py --thin-mid --stationary --edge-history --depth-fg --mv-fg --pcnet (names and buffers only)
    _, steps = graph.make_graph((64, 72, 56, 40, 24), (4, 8, 8, 8, 8), steady=True, edge_history=True, depth={}, mv=True,
                                pc=True)
    tbl = plan[plan.index("cv_pass[]"):]
    names = re.findall(r'\{ "(\w+)", cv_\w+,', tbl[:tbl.index("};")])
    base = int(re.search(r"#define CV_BASE_COUNT (\d+)u", plan).group(1))
    retain = int(re.search(r"#define CV_RETAIN_PASS (\d+)u", plan).group(1))
    mv_order = [int(x) for x in re.search(r"cv_mv_order\[\] = \{([^}]*)\}", plan).group(1).split(",")]
    assert [s["name"] for s in steps[:base]] == names[:base]
    # the full layout: the first {offset, bytes} table of canvas_plan.h, one row per graph buffer
    rows = {}
    for o, b, n in re.findall(r"\{ (\d+)u, (\d+)u \}, /\* (\w+)", plan):
        rows.setdefault(n, (int(o), int(b)))
    for g in ("KEY", "VEC", "MASK", "STATS"):
        rows["gmv_" + g.lower()] = (int(re.search(rf"#define CV_GMV_{g}_OFFSET (\d+)u", plan).group(1)),
                                   int(re.search(rf"#define CV_GMV_{g}_BYTES (\d+)u", plan).group(1)))
    writes = {s["name"]: list(s["outputs"]) for s in steps}
    writes.update({"gmv_clear": ["gmv_key"], "gmv_splat": ["gmv_key", "gmv_vec"], "gmv_splat_w": ["gmv_key", "gmv_vec"]})
    order = shadow_order(cl, names, mv_order, base, retain)
    sg, gr = order.index(names.index("screen_gather")), order.index(names.index("gmv_resolve"))

    def hit(a, b):
        (oa, ba), (ob, bb) = rows[a], rows[b]
        return oa < ob + bb and ob < oa + ba

    # gmv_resolve reads the own flow (corrected_flow as screen_gather left it) and a4 / b4 of this frame: no pass of
    # the shadow between screen_gather and gmv_resolve writes their bytes (NP13: box8's pool8 / lum4 / static4 /
    # changed8 at 0 .. 1684 KB took 56 of the 64 check cells of corrected_flow)
    bad = [(names[i], w, r) for i in order[sg + 1:gr] for w in writes.get(names[i], []) if w in rows
           for r in ("corrected_flow", "a4", "b4") if w != r and hit(w, r)]
    assert not bad, ("shadow passes overwrite what gmv_resolve reads", bad)
    # a4 / b4 from box8 (pass 0) reach gmv_resolve: no base pass after box8 writes over them
    last = [(s["name"], w, r) for s in steps[1:base - 1] for w in s["outputs"] for r in ("a4", "b4")
            if w != r and hit(w, r)]
    assert not last and "box8" not in [names[i] for i in order[sg + 1:gr]], last
    print(f"D2 shadow order: {' / '.join(names[i] for i in order[sg:gr + 1])}: corrected_flow, a4, b4 untouched between "
          "screen_gather and gmv_resolve (no second box8)")


def main() -> None:
    part_a()
    part_b()
    part_c()
    part_e()
    part_f()
    part_d()
    part_d2()
    part_g()
    print("test_gvfit: all parts passed")


if __name__ == "__main__":
    main()
