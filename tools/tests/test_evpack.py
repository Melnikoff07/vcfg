#!/usr/bin/env python3
"""EVPACK: the open-beta evidence pack (classic/source/evpack.h, evpack_rounds.c, gvevpack.h) and its readers
(tools/evpack_read.py, tools/evpack_summary.py).

A  the pure part on the host: flag, marker (once per title and build; 'a' before part A = a crash never repeats),
   the state machine: happy path, LOCK held <= 15 s and never work under LOCK, give-up / late part B, hunt timeout,
   and NO work at all after the pack (every input, LOCKED or not).
B  the writer (the profile v2 writer, second instance) on the host: 4 rounds of a synthetic frame (DCB -> IB, user
   data -> constant buffer with a ViewProj that turns 10 degrees per frame), cross-round SAME records, a preview PAIR
   (colour, chosen + other depth, 32_32 as bf16, TAA history) and a CAMCB record; read back by evpack_read.py: rounds,
   SAME resolved to the same bytes, the camera yaw per round and per CB record, the bf16 values, PNG / JSON / the
   profile-format rounds file; evpack_summary.py prints 'what we know / what to do next'.
C  size cap: rounds stop with the previews' room kept, a record over the cap is refused, the file stays <= cap; after
   close the game-thread hooks and the IO tick do nothing.
D  glue (static): evp_tick before searchmode, the LOCK guarded by evp_hold_lock, entry lists only when not LOCKED,
   marker 'a' before the file opens, main.c binds the writer, pairs: 32_32 / TAA / other depth in the evidence plan.
Fails on 768fdb1 (no evpack).
"""
import importlib.util
import json
import math
import pathlib
import re
import struct
import subprocess
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
OUT = ROOT / "build" / "tests" / "evpack"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8")) if (ROOT / "config.json").exists() else {}
LLVM = pathlib.Path(CFG["llvm_bin"]) if "llvm_bin" in CFG else None

if not (SRC / "evpack.h").exists() or not (SRC / "evpack_rounds.c").exists() or not (ROOT / "tools" / "evpack_read.py").exists():
    raise SystemExit("test_evpack: classic/source/evpack.h / evpack_rounds.c / tools/evpack_read.py not found: the evidence "
                     "pack is not applied")

sys.path.insert(0, str(ROOT / "tools"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ER = load("evpack_read")
ES = load("evpack_summary")
MV = load("mvfit")
PR = load("profile_read")

WIN_SHIM = r"""
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
"""


def run_c(name: str, code: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / f"{name}.c"
    src.write_text(code, encoding="utf-8")
    if sys.platform == "win32" and LLVM and (LLVM / "clang.exe").exists():
        bc = OUT / f"{name}.bc"
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-I", str(SRC),
                        "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc)],
                           capture_output=True, text=True)
    else:
        import shutil
        cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
        exe = OUT / name
        code2 = code.replace("@WINALLOC@", "")
        src.write_text(code2, encoding="utf-8")
        subprocess.run([cc, "-O0", "-fno-builtin", "-w", "-I", str(SRC), str(src), "-o", str(exe), "-lm"], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode:
        print(r.stdout[-6000:], r.stderr[-3000:])
        raise SystemExit(f"test_evpack {name}: exit {r.returncode}")
    return r.stdout


# ---------------------------------------------------------------------------------------------------------------
PURE = r"""
#include <stdio.h>
#include "evpack.h"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define S 1000000ull
static evp_t E; static evp_in_t I;
static uint32_t step(uint64_t t) { I.now = t; return evp_step(&E, &I); }
static void clr(void) { uint64_t t = I.now; memset(&I, 0, sizeof(I)); I.now = t; }
static uint32_t work = EVP_DO_OPEN_A | EVP_DO_ROUNDS | EVP_DO_PREVIEW | EVP_DO_SHOT | EVP_DO_OPEN_B;

static void a_done(uint64_t t0)   /* WAIT -> part A written at t0 .. t0 + 3 s */
{
    clr(); I.gameplay = 1;
    ASSERT(step(t0) == (EVP_DO_OPEN_A | EVP_DO_ROUNDS) && E.st == EVP_A);
    I.rounds_done = 1;
    ASSERT(step(t0 + 1 * S) == EVP_DO_PREVIEW);
    I.preview = 1;
    ASSERT(step(t0 + 2 * S) == EVP_DO_CLOSE_A && E.st == EVP_GAP);
    I.preview = 0;
}

int main(void)
{
    /* flag */
    evp_cfg_t c;
    evp_cfg_parse(&c, NULL); ASSERT(c.on == 1 && c.rounds == 4 && !c.again);
    evp_cfg_parse(&c, "off\n"); ASSERT(c.on == 0);
    evp_cfg_parse(&c, "0"); ASSERT(c.on == 0);
    evp_cfg_parse(&c, "rounds=6 again"); ASSERT(c.on == 1 && c.rounds == 6 && c.again);
    evp_cfg_parse(&c, "rounds=99"); ASSERT(c.rounds == 8);
    evp_cfg_parse(&c, "rounds=0"); ASSERT(c.rounds == 1);
    /* marker */
    const char *m = "a 768fdb1 01.32\nB 768fdb1 01.32\nA 1234567 01.32\n";
    ASSERT(evp_marker_has(m, 'a', "768fdb1") && !evp_marker_has(m, 'A', "768fdb1") && evp_marker_has(m, 'B', "768fdb1"));
    ASSERT(!evp_marker_has(m, 'a', "768fdb") && !evp_marker_has(m, 'b', "768fdb1") && evp_marker_has(m, 'A', "1234567"));
    ASSERT(!evp_marker_has("", 'a', "768fdb1") && !evp_marker_has(NULL, 'a', "768fdb1"));
    char l[64];
    ASSERT(evp_marker_line(l, sizeof(l), 'A', "768fdb1", "01.32") == 16 && !strcmp(l, "A 768fdb1 01.32\n"));
    ASSERT(evp_marker_has(l, 'A', "768fdb1"));
    {   /* EVPACK-b (review M1): a marker of many builds, read in odd-size pieces; this build's line at the end */
        static char big[8192]; size_t o = 0;
        for (int b = 0; b < 120; b++) o += (size_t)snprintf(big + o, sizeof(big) - o, "a %07x 01.32\nA %07x 01.32\n", b, b);
        size_t at = o;
        o += (size_t)snprintf(big + o, sizeof(big) - o, "a 768fdb1 01.32\nB 768fdb1 01.3");   /* no final newline */
        ASSERT(at > 3000);
        for (size_t piece = 1; piece < 600; piece += 37) {
            evp_mscan_t ms; memset(&ms, 0, sizeof(ms));
            for (size_t i = 0; i < o; i += piece) evp_mscan_feed(&ms, big + i, o - i < piece ? o - i : piece, "768fdb1");
            ASSERT(evp_mscan_end(&ms, "768fdb1") == (1u | 8u));
        }
        evp_mscan_t ms; memset(&ms, 0, sizeof(ms));
        char lng[300]; memset(lng, 'x', sizeof(lng)); memcpy(lng + 200, "\nb 768fdb1 01.32", 16);
        evp_mscan_feed(&ms, "A 768fdb1", 9, "768fdb1"); evp_mscan_feed(&ms, lng, 200, "768fdb1");   /* 'A ...' + 200 x: too long */
        evp_mscan_feed(&ms, lng + 200, 16, "768fdb1");
        ASSERT(evp_mscan_end(&ms, "768fdb1") == 4u);
    }
    printf("A1 flag + marker (also a 3 KB marker of 120 builds read in pieces of 1..600 bytes): OK\n");

    /* once per title and build: both parts marked -> OFF, and nothing for any input */
    evp_init(&E, 1, 1, 1); ASSERT(E.st == EVP_OFF && evp_quiet(&E));
    evp_init(&E, 0, 0, 0); ASSERT(E.st == EVP_OFF);
    for (int k = 0; k < 4096; k++) {
        I.gameplay = k & 1; I.want_lock = (k >> 1) & 1; I.verdict_fail = (k >> 2) & 1; I.locked = (k >> 3) & 1;
        I.rounds_done = (k >> 4) & 1; I.preview = ((k >> 5) % 3) - 1;
        ASSERT(step((uint64_t)k * 77777u) == 0);
    }
    printf("A2 marker of both parts / flag off: no work for 4096 inputs: OK\n");

    /* happy path: A at gameplay, B at the LOCK, the LOCK held while B runs, then nothing ever again */
    evp_init(&E, 1, 0, 0); ASSERT(E.st == EVP_WAIT);
    clr(); ASSERT(step(1 * S) == 0);
    a_done(10 * S);
    clr(); ASSERT(step(20 * S) == 0);
    I.want_lock = 1;
    uint32_t a = step(30 * S);
    ASSERT(a == (EVP_DO_OPEN_B | EVP_DO_SHOT | EVP_DO_HOLD) && E.st == EVP_B && E.why == EVP_WHY_LOCK);
    ASSERT(step(30 * S + 100000) == (EVP_DO_SHOT | EVP_DO_HOLD));
    I.preview = 1;
    ASSERT(step(31 * S) == EVP_DO_CLOSE_B && E.st == EVP_DONE);   /* no hold in this tick: the LOCK goes ahead */
    for (int k = 0; k < 4096; k++) {
        I.gameplay = k & 1; I.want_lock = (k >> 1) & 1; I.verdict_fail = (k >> 2) & 1; I.locked = (k >> 3) & 1;
        I.rounds_done = (k >> 4) & 1; I.preview = ((k >> 5) % 3) - 1;
        ASSERT(step(31 * S + (uint64_t)k * 1000000u) == 0);
    }
    printf("A3 part A at gameplay, part B at LOCK (held %.1f s), then 0 actions for 4096 inputs (LOCKED or not): OK\n", 1.0);

    /* LOCK at once (gvcache seed): A runs under a held LOCK, rounds cut at 5 s, a shot, B, all within 15 s */
    evp_init(&E, 1, 0, 0);
    clr(); I.gameplay = 1; I.want_lock = 1;
    uint64_t t, hold_last = 0, t0 = 100 * S;
    int rounds_after_cut = 0, closed_a = 0, opened_b = 0;
    for (t = t0; t < t0 + 40 * S; t += 100000) {
        a = step(t);
        if (a & EVP_DO_HOLD) hold_last = t;
        if ((a & EVP_DO_ROUNDS) && t - t0 > 5 * S + 200000) rounds_after_cut++;
        if (a & EVP_DO_CLOSE_A) closed_a = 1;
        if (a & EVP_DO_OPEN_B) opened_b = 1;
        if (E.st == EVP_DONE) break;
    }
    ASSERT(!rounds_after_cut && closed_a && opened_b && E.st == EVP_DONE);
    ASSERT(hold_last && hold_last - t0 < EVP_HOLD_MAX_US);
    printf("A4 LOCK at gameplay start: rounds cut at 5 s, part A shot + part B, LOCK held %.1f s (< 15): OK\n",
           (double)(hold_last - t0) / 1e6);

    /* the hold never exceeds 15 s even if nothing completes; once LOCKED nothing runs */
    evp_init(&E, 1, 0, 0);
    clr(); I.gameplay = 1; I.want_lock = 1;
    hold_last = 0;
    for (t = t0; t < t0 + 30 * S; t += 100000) { a = step(t); if (a & EVP_DO_HOLD) hold_last = t; }
    ASSERT(hold_last - t0 < EVP_HOLD_MAX_US);
    printf("A5 rounds / previews never complete: hold ends after %.1f s: OK\n", (double)(hold_last - t0) / 1e6);
    evp_init(&E, 1, 0, 0);
    clr(); I.gameplay = 1;
    ASSERT(step(t0) == (EVP_DO_OPEN_A | EVP_DO_ROUNDS));
    I.locked = 1;
    a = step(t0 + S);
    ASSERT(a == EVP_DO_CLOSE_A && E.st == EVP_GAP);
    for (int k = 0; k < 200; k++) { I.want_lock = 0; I.verdict_fail = k & 1; a = step(t0 + 2 * S + (uint64_t)k * 5 * S); ASSERT(!(a & work)); }
    printf("A6 LOCKED during part A: closed at once, then no capture work while LOCKED: OK\n");

    /* part B at the give-up (no hold), and after 10 min without a verdict */
    evp_init(&E, 1, 0, 0);
    a_done(10 * S);
    clr(); I.verdict_fail = 1;
    a = step(50 * S);
    ASSERT(a == (EVP_DO_OPEN_B | EVP_DO_SHOT) && E.why == EVP_WHY_FAIL);
    I.preview = -1;
    ASSERT(step(51 * S) == EVP_DO_CLOSE_B && E.st == EVP_DONE);
    evp_init(&E, 1, 0, 0);
    a_done(10 * S);
    clr();
    ASSERT(step(10 * S + EVP_B_LATE_US - S) == 0);
    a = step(10 * S + EVP_B_LATE_US);
    ASSERT((a & EVP_DO_OPEN_B) && E.why == EVP_WHY_LATE);
    ASSERT(step(10 * S + EVP_B_LATE_US + EVP_SHOT_US) == EVP_DO_CLOSE_B);
    printf("A7 part B at the give-up / after 10 min: OK\n");

    /* part A marked (interrupted earlier): only B; hunt timeout: 25 s of hunting, then a 3 s shot */
    evp_init(&E, 1, 1, 0);
    clr(); I.gameplay = 1;
    ASSERT(step(5 * S) == 0 && E.st == EVP_GAP);
    I.want_lock = 1;
    ASSERT(step(6 * S) == (EVP_DO_OPEN_B | EVP_DO_SHOT | EVP_DO_HOLD));
    evp_init(&E, 1, 0, 1);
    clr(); I.gameplay = 1;
    step(0 + S); I.rounds_done = 1; step(2 * S);
    int hunts = 0, shots = 0;
    for (t = 2 * S; t < 40 * S; t += 500000) {
        a = step(t);
        hunts += !!(a & EVP_DO_PREVIEW); shots += !!(a & EVP_DO_SHOT);
        if (a & EVP_DO_CLOSE_A) break;
    }
    ASSERT(hunts >= 49 && hunts <= 51 && shots >= 5 && shots <= 7 && E.st == EVP_GAP);
    ASSERT(step(t + 500000) == 0 && E.st == EVP_DONE);
    printf("A8 part A marked: only part B; hunt %d ticks, shot %d ticks, then closed (B marked: done): OK\n", hunts, shots);
    printf("PURE OK\n");
    return 0;
}
"""


# ---------------------------------------------------------------------------------------------------------------
def viewproj(yaw_deg: float, hfov: float = 70.0) -> list[float]:
    y = math.radians(yaw_deg)
    f = (math.sin(y), 0.0, math.cos(y))
    r = (math.cos(y), 0.0, -math.sin(y))
    u = (0.0, 1.0, 0.0)
    fx = 1.0 / math.tan(math.radians(hfov) / 2)
    fy = fx * 16.0 / 9.0
    a, b = 1.0001, -0.1
    eye = (3.0, 2.0, -5.0)
    dot = lambda v: sum(p * q for p, q in zip(v, eye))   # noqa: E731
    return [fx * r[0], fx * r[1], fx * r[2], -fx * dot(r),
            fy * u[0], fy * u[1], fy * u[2], -fy * dot(u),
            a * f[0], a * f[1], a * f[2], -a * dot(f) + b,
            f[0], f[1], f[2], -dot(f)]


def pair_bytes() -> tuple[bytes, dict]:
    gw, gh = 160, 90
    yy, xx = np.mgrid[0:gh, 0:gw]
    col0 = ((xx * 1.5).astype(np.uint32) & 0xFF) | (((yy * 2).astype(np.uint32) & 0xFF) << 8) | (0x40 << 16)
    col1 = ((xx * 1.5 + 4).astype(np.uint32) & 0xFF) | (((yy * 2).astype(np.uint32) & 0xFF) << 8) | (0x40 << 16)
    dep = np.stack([0.1 + xx / 400.0, 0.1 + xx / 400.0 + 0.01], -1).astype(np.float32)
    dep2 = np.full((gh, gw, 2), 0.5, np.float32)
    vx = np.full((gh, gw), -3.25, np.float32)
    vy = np.full((gh, gw), 0.5, np.float32)
    hi = lambda a: (a.view(np.uint32) >> 16).astype(np.uint32)   # noqa: E731  bf16 (truncated) of the float
    v32 = hi(vx) | (hi(vy) << 16)
    hist = np.full((gh, gw), 0x00203040, np.uint32)
    caps = [
        {"kind": 0, "bpc": 4, "fmt": 10, "w": 1920, "h": 1080, "addr": 0x0880000000, "data": (col0, col1)},
        {"kind": 1, "bpc": 8, "fmt": 3, "w": 1920, "h": 1080, "addr": 0x08a2710000, "zrev": 1, "score": 0, "data": (dep, dep)},
        {"kind": 1, "bpc": 8, "fmt": 3, "w": 1920, "h": 1080, "addr": 0x08f4310000, "score": -1, "data": (dep2, dep2)},
        {"kind": 4, "bpc": 4, "fmt": 11, "num": 7, "w": 960, "h": 540, "addr": 0x0932328000, "score": 7000, "data": (v32, v32)},
        {"kind": 5, "bpc": 4, "fmt": 12, "num": 7, "w": 1920, "h": 1080, "addr": 0x094c688000, "score": 7001, "data": (hist, hist)},
    ]
    b = bytearray(MV.build_pair(0, gw, gh, 3, caps))
    struct.pack_into("<I", b, 24, 2 | 4)   # flags: evpack, a still shot
    return bytes(b), {"vx": float(vx[0, 0]), "vy": float(vy[0, 0])}


def c_bytes(name: str, b: bytes) -> str:
    return f"static const unsigned char {name}[{len(b)}] = {{" + ",".join(str(x) for x in b) + "};\n"


WRITER = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#define PROF_HOST 1
#include "evpack_rounds.c"
extern void exit(int);
extern void *malloc(size_t);
@SHIM@
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t tnow = 1000000;
uint64_t evr_now(void) { return tnow; }
int evr_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *fo;
static char out_path[400];
static uint32_t opens = 0, writes_after_close = 0; static int closed = 0;
int evr_open_file(const char *path, const char *old) { (void)path; (void)old; fo = fopen(out_path, "wb"); opens++; closed = 0; return fo ? 3 : -1; }
int evr_write(int fd, const void *p, size_t n) { (void)fd; if (closed) writes_after_close++; return (int)fwrite(p, 1, n, fo); }
void evr_close(int fd) { (void)fd; if (fo) fclose(fo); fo = 0; closed = 1; }
void prof_host_mid(void) {}
@DATA@
#define BASE 0x0880000000ull
static uint8_t *mem;
static int rd(const void *p, size_t n) { uint64_t a = (uint64_t)(uintptr_t)p; return a >= BASE && a + n <= BASE + (64u << 20); }
static uint32_t *W; static uint32_t nw;
static void sh1(uint32_t off, uint32_t v) { W[nw++] = PKT3(0x76, 1); W[nw++] = off; W[nw++] = v; }
static void draw(void) { W[nw++] = PKT3(0x2D, 1); W[nw++] = 3; W[nw++] = 2; }
#define CB (BASE + (20u << 20))
static uint64_t ent_a[2]; static uint32_t ent_n[2]; static int ib_turn = 0;
static void build(uint32_t ib_dw)
{
    uint64_t ib = BASE + (3u << 20);
    W = (uint32_t *)(uintptr_t)ib; nw = 0;
    while (nw + 3u <= ib_dw) draw();
    uint32_t ibn = nw;
    W = (uint32_t *)mem; nw = 0;   /* entry 0: a constant buffer V# in user data (4 SET_SH_REG), a draw, the IB */
    uint32_t v[4] = { (uint32_t)CB, (uint32_t)(CB >> 32) & 0xFFFFu, 256u, (4u << 15) | 4u | (5u << 3) | (6u << 6) | (7u << 9) };
    for (int k = 0; k < 4; k++) sh1(0x00C + (uint32_t)k, v[k]);
    draw();
    W[nw++] = PKT3(0x3F, 2); W[nw++] = (uint32_t)ib; W[nw++] = (uint32_t)(ib >> 32) & 0xFFFFu; W[nw++] = ibn;
    ent_a[0] = BASE; ent_n[0] = nw;
    W = (uint32_t *)(mem + 0x100000); nw = 0;   /* entry 1: 40 draws */
    for (int d = 0; d < 40; d++) draw();
    ent_a[1] = BASE + 0x100000; ent_n[1] = nw;
}
static void frame(int f)
{
    memcpy((void *)(uintptr_t)CB, vp[f % 64], 64);
    if (ib_turn) ((uint32_t *)(uintptr_t)(BASE + (3u << 20)))[1] = 3u + (uint32_t)f;   /* C: the big IB changes */
    for (int c = 0; c < 2; c++) {
        void *p = (void *)(uintptr_t)ent_a[c]; uint32_t sz = ent_n[c] * 4u;
        g_evr_ops.submit(1, &p, &sz);
    }
    g_evr_ops.flip();
}
static void put_pair(const evp_ops_t *w)
{
    ASSERT(w->rec_open(5, sizeof(pair)));
    w->rec_put(pair, 1000); w->rec_put(pair + 1000, sizeof(pair) - 1000);
    w->rec_close();
    w->text("PAIR 0: synthetic preview (test_evpack)");
    struct { uint32_t slot, watch; uint64_t va; uint32_t bytes, frame, how, zero; } h = { 1, 0, CB, 256, 41, 2, 0 };
    uint8_t cbb[256]; memset(cbb, 0, sizeof(cbb)); memcpy(cbb + 64, vp[3], 64);
    ASSERT(w->rec_open(8, sizeof(h) + 256));
    w->rec_put(&h, sizeof(h)); w->rec_put(cbb, 256); w->rec_close();
}
int main(int argc, char **argv)
{
    mem = (uint8_t *)VirtualAlloc((void *)(uintptr_t)BASE, 64u << 20, 0x3000, 0x04);
    ASSERT(mem == (uint8_t *)(uintptr_t)BASE);
    const evp_ops_t *w = evr_ops();
    ASSERT(w == &g_evr_ops && g_pon == 0);
    /* quiet before open: the game-thread hooks record nothing */
    build(6000);   /* a 24 KB IB: more than one 16 KB slice (hashed in place for SAME) */
    for (int f = 0; f < 3; f++) frame(f);
    ASSERT(g_pc.calls == 0 && g_pst.frames == 0);
    /* B: part A with 4 rounds */
    size_t need = w->mem_need();
    ASSERT(need > 200000u && need < 300000u);
    void *blk = malloc(need);
    w->quiesce(); w->attach(blk);
    w->set_rounds(4, EVP_CAP_A, EVP_RESERVE);
    w->set_readable(rd);
    snprintf(out_path, sizeof(out_path), "@OUT_A@");
    ASSERT(w->open("A", "A.old", "OPEN evpack part A title CUSA99999 ver 01.00 git test (synthetic)"));
    w->text("SNAP A start: title CUSA99999 ver 01.00 git test | part A");
    w->text("SNAP V: ok 1 addr 0932328000 16_16 FLOAT 1920x1080 pitch 1920 allocH 1088 tile 14 | wide 1 decode '-ndc' 1/4");
    w->text("SNAP TAA: found 3 none 0 unconfirmed 0 | vel 094c688000 hist 094c688000 depth 08a2710000 | shadow");
    w->game_frame(1000);
    int f = 0;
    for (; f < 300 && !w->rounds_done(); f++) {
        frame(f);
        for (int k = 0; k < 4; k++) { w->io_tick(tnow); tnow += 8000; }
    }
    ASSERT(w->rounds_done() && w->round() == 4);
    printf("B1 4 rounds in %d frames, %u bytes\n", f, w->bytes());
    put_pair(w);
    uint32_t calls0 = g_pc.calls;
    w->close("part A done");
    w->attach(NULL);
    ASSERT(!w->is_open() && g_pon == 0);
    for (int k = 0; k < 10; k++) { frame(k); w->io_tick(tnow); tnow += 33333; }
    ASSERT(g_pc.calls == calls0 && writes_after_close == 0);
    printf("B2 after close: game-thread hooks and IO tick do nothing (0 writes)\n");
    /* C: cap 192 KB, 64 KB kept for the previews: an 80 KB IB that changes every frame fits once; a 200 KB record is
       refused, a 60 KB one fits */
    snprintf(out_path, sizeof(out_path), "@OUT_C@");
    build(20000);
    ib_turn = 1;
    w->quiesce(); w->attach(blk);
    w->set_rounds(8, 192u << 10, 64u << 10);
    ASSERT(w->open("C", "C.old", "OPEN evpack part A title CUSA99998 (cap test)"));
    w->game_frame(1000);
    for (f = 0; f < 400 && !w->rounds_done(); f++) { frame(f); for (int k = 0; k < 4; k++) { w->io_tick(tnow); tnow += 8000; } }
    ASSERT(w->rounds_done() && w->round() == 8 && w->bytes() + (64u << 10) <= (192u << 10));
    ASSERT(!w->rec_open(5, 200u << 10));
    ASSERT(w->rec_open(5, 60u << 10)); { static uint8_t z[60u << 10]; w->rec_put(z, sizeof(z)); } w->rec_close();
    uint32_t cb = w->bytes();
    w->close("cap test");
    w->attach(NULL);
    printf("C cap: 8 rounds within cap - 64 KB, a 60 KB record fits, 200 KB refused: %u bytes\n", cb);
    return 0;
}
"""


def part_a() -> None:
    out = run_c("pure", PURE)
    print(out.strip())
    assert "PURE OK" in out


def part_b_c() -> None:
    pb, exp = pair_bytes()
    vp = [viewproj(10.0 * i) for i in range(64)]
    data = "static const float vp[64][16] = {" + ",".join("{" + ",".join(f"{x:.9e}f" for x in m) + "}" for m in vp) + "};\n"
    data += c_bytes("pair", pb)
    pa, pc = OUT / "evpack-CUSA99999-01.00-a.bin", OUT / "evpack-CUSA99998-01.00-a.bin"
    code = (WRITER.replace("@SHIM@", WIN_SHIM).replace("@DATA@", data)
            .replace("@OUT_A@", str(pa).replace("\\", "/")).replace("@OUT_C@", str(pc).replace("\\", "/")))
    if sys.platform != "win32":
        code = code.replace(WIN_SHIM, "#include <sys/mman.h>\nstatic void *VirtualAlloc(void *a, size_t n, unsigned long x, "
                            "unsigned long y) { (void)x; (void)y; void *p = mmap(a, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | "
                            "MAP_ANONYMOUS | MAP_FIXED, -1, 0); return p == MAP_FAILED ? 0 : p; }\n")
    out = run_c("writer", code)
    print(out.strip())
    # ---- B: read back
    d = OUT / "a_out"
    sm = ER.read_pack(pa, d)
    assert sm["open"].startswith("OPEN evpack part A") and sm["end"] == "part A done" and not sm["truncated"], sm["end"]
    rs = sm["rounds"]
    assert len(rs) == 4, rs
    frames = [r["frame"] for r in rs]
    assert sm["same_records"] > 0 and sm["same_unresolved"] == 0, (sm["same_records"], sm["same_unresolved"])
    assert rs[0]["same"] == 0 and all(r["same"] >= 2 for r in rs[1:]), rs   # DCB / IB unchanged: SAME after round 0
    pk = ER.parse(pa)
    full = {}
    for c in pk["chunks"]:
        if not c["same"]:
            full.setdefault(c["addr"], c["data"])
    for c in pk["chunks"]:
        if c["same"]:
            assert c["data"] == full[c["addr"]], hex(c["addr"])
    cbs = [c for c in pk["chunks"] if c["addr"] == 0x0880000000 + (20 << 20)]
    assert len(cbs) == 4 and not any(c["same"] for c in cbs), [c["same"] for c in cbs]   # the camera CB changes every frame
    yaws = {int(k): v[0]["yaw"] for k, v in sm["camera"]["rounds"].items()}
    assert sorted(yaws) == [0, 1, 2, 3], yaws
    for r in range(4):
        assert abs(yaws[r] - 10.0 * (frames[r] % 64)) < 0.01, (r, yaws[r], frames[r])
    assert sm["bytes"] <= (6 << 20) and pa.stat().st_size == sm["bytes"]
    p = sm["pairs"][0]
    kinds = [c["kind"] for c in p["caps"]]
    assert kinds == ["colour", "depth", "depth", "vel_bf16", "rgba"], kinds
    v32 = p["caps"][3]
    assert abs(v32["mean_xy"][0] - exp["vx"]) < 0.02 and abs(v32["mean_xy"][1] - exp["vy"]) < 0.01, v32["mean_xy"]
    assert p["caps"][1]["chosen"] and not p["caps"][2]["chosen"] and p["caps"][2]["flat"] and p["still"]
    assert p["caps"][4]["taa"] == "history" and v32.get("taa") == "velocity"
    cam = sm["camera"]["cb"]
    assert len(cam) == 1 and cam[0]["viewproj"] and abs(cam[0]["viewproj"][0]["yaw"] - 30.0) < 0.01 and cam[0]["viewproj"][0]["off"] == 64
    pngs = sorted(x.name for x in d.glob("pair0_*.png"))
    assert len(pngs) == 10 and all((d / n).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" for n in pngs), pngs
    assert (d / "pair0_3_vel_bf16.npy").exists() and (d / "summary.json").exists()
    prof = PR.parse(d / "rounds.prof.bin")
    assert len(prof["submits"]) == 4 and len(prof["chunks"]) == len(pk["chunks"])
    print(f"B3 read back: rounds frames {frames}, chunks {len(pk['chunks'])} ({sm['same_records']} SAME, all resolved to "
          f"the bytes of round 0), camera yaw per round {[round(yaws[r], 2) for r in range(4)]}, CB record yaw "
          f"{cam[0]['viewproj'][0]['yaw']:.2f}; preview {kinds}, bf16 velocity {v32['mean_xy']}; {len(pngs)} PNG, "
          f"rounds.prof.bin readable by profile_read ({len(prof['chunks'])} chunks); {sm['bytes']} bytes")
    txt = ES.summarize([pa])
    print("\n".join("    " + x for x in txt))
    assert any("TAA" in x and "0932328000" in x for x in txt), txt   # TAA velocity != the decided vectors: flagged
    # ---- C: cap
    smc = ER.read_pack(pc, OUT / "c_out", images=False)
    lines = [s for s in smc["lines"]]
    pkc = ER.parse(pc)
    ibs = [c for c in pkc["chunks"] if c["addr"] == 0x0880000000 + (3 << 20)]
    assert len(smc["rounds"]) == 8 and 1 <= len(ibs) < 8 and not any(c["same"] for c in ibs), [c["same"] for c in ibs]
    assert pc.stat().st_size <= (192 << 10) and smc["end"] == "cap test" and len(lines) > 8, pc.stat().st_size
    print(f"C read back: {len(smc['rounds'])} rounds, the changing 80 KB IB written {len(ibs)} of 8 times (room for the "
          f"previews kept), {pc.stat().st_size} bytes <= 192 KB cap")


def cut_fn(text: str, head: str) -> str:
    i = text.index(head)
    j = text.index("\n}\n", i)
    return text[i:j + 3]


def part_d() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    ge = (SRC / "gvevpack.h").read_text(encoding="utf-8")
    gp = (SRC / "gvpairs.h").read_text(encoding="utf-8")
    mc = (SRC / "main.c").read_text(encoding="utf-8")
    io = cut_fn(gv, "void gv_io_tick(void)\n{")
    assert io.index("evp_tick(io_now)") < io.index("searchmode_tick(io_now)"), "evp_tick must run before searchmode"
    st = cut_fn(gv, "static void searchmode_tick(uint64_t now)\n{")
    assert "if (want && !cur) { if (!evp_hold_lock()) searchmode_set_locked(1); }" in st
    ps = gv[gv.index("    taa_scan(f);\n"):]
    assert ps.index("GE.taa_vel = g_taa_vel;") < ps.index("gvp_scan(f)"), "GE.taa_* of this scan before gvp_scan (M2)"
    rw = cut_fn(gv, "uint32_t gv_rewrite(")
    m = re.search(r"if \(!__atomic_load_n\(&g_search_locked, __ATOMIC_RELAXED\) && count && dcb && dcbSz\) \{\s*"
                  r"prof_submit\(count, dcb, dcbSz\);[^\n]*\n\s*evp_submit\(count, dcb, dcbSz\);", rw)
    assert m, "evp_submit only inside the not-LOCKED branch"
    fe = cut_fn(gv, "void gv_frame_end(void)\n{")
    assert re.search(r"if \(!__atomic_load_n\(&g_search_locked, __ATOMIC_RELAXED\)\) \{\s*prof_flip\(\);[^\n]*\n\s*evp_flip\(\);", fe)
    tk = cut_fn(ge, "static void evp_tick(uint64_t now)\n{")
    assert tk.index("if (!g_evo) return;") < tk.index("if (g_evp_init && evp_quiet(&EVP)) return;") < tk.index("evp_step(")
    op = cut_fn(ge, "static void evp_open_part(char part, uint64_t now)\n{")
    assert op.index("evp_marker_add(") < op.index("g_evo->open("), "marker 'a' / 'b' before the file opens"
    assert op.index("sceKernelAvailableFlexibleMemorySize") < op.index("sceKernelMapFlexibleMemory") and "EVP_FLEX_MARGIN" in op
    assert "sceKernelAllocateDirectMemory" not in ge and "sceKernelAllocateDirectMemory" not in (SRC / "evpack_rounds.c").read_text()
    cl = cut_fn(ge, "static void evp_close_part(char part, uint64_t now)\n{")
    assert cl.index("g_evp_hot, 0") < cl.index("g_evo->close(") < cl.index("sceKernelMunmap(g_evp_blk")
    assert mc.count("gv_evpack_bind(evr_ops(), evp_state_line);") == 1
    assert "PP_K_V32" in gp and "gvp_plan_ev(j4, j8)" in gp and "if (k->kind == PP_K_V32) { if (d.fmt != 11u) continue; d.fmt = 12u; }" in gp
    for fn in ("evpack.h", "evpack_rounds.c", "gvevpack.h"):
        t = (SRC / fn).read_bytes()
        assert all(b < 128 for b in t), f"{fn}: not 7-bit ASCII"
    print("D glue: evp_tick before searchmode, LOCK only without evp_hold_lock, entry lists only when not LOCKED, "
          "marker before open, FlexibleMemory with margin (0 DirectMemory), main binds, 32_32 / TAA / other depth planned: OK")


LOCKUAF = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include "gv.h"
#include "pm4scan.h"
#include "profile.h"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define PKT3(op, nbody, st) (0xC0000000u | (((uint32_t)(nbody) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(st) << 1))
#define GVA(ptr) ((uint64_t)(uintptr_t)(ptr))
#define PROT_GPU_READ 0x10
#define GVW_GAME_DRAWS 128u
static uint64_t tnow = 1000000;
uint64_t pm4_clock(void *u) { (void)u; return tnow; }
static uint64_t sceKernelGetProcessTime(void) { return tnow; }
void lg(const char *fmt, ...) { char b[512]; va_list a; va_start(a, fmt); vsnprintf(b, sizeof(b), fmt, a); va_end(a); printf("  lg: %s", b); }
static void gvw_note(const char *fmt, ...) { (void)fmt; }
static int sceKernelOpen(const char *p, int f, int m) { (void)p; (void)f; (void)m; return -1; }
static int64_t sceKernelRead(int fd, void *b, size_t n) { (void)fd; (void)b; (void)n; return -1; }
static int64_t sceKernelWrite(int fd, const void *b, size_t n) { (void)fd; (void)b; return (int64_t)n; }
static int sceKernelClose(int fd) { (void)fd; return 0; }
static int sceKernelUnlink(const char *p) { (void)p; return 0; }
int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = 400u << 20; return 0; }
static uint32_t maps = 0, unmaps = 0;
static int32_t sceKernelMapFlexibleMemory(void **a, size_t len, int prot, int flags) {
    (void)prot; (void)flags;
    void *r = calloc(1, len + 0x10000);
    *a = (void *)(((uintptr_t)r + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
    maps++;
    return 0;
}
static int sceKernelMunmap(void *a, size_t len) { (void)a; (void)len; unmaps++; return 0; }   /* not freed: the 'GPU' still writes */
int prof_enabled(void) { return 0; }
void prof_text(const char *s) { (void)s; }
void prof_flush_now(void) {}
int prof_rec_open(uint32_t t, uint32_t l) { (void)t; (void)l; return 0; }
void prof_rec_put(const void *p, uint32_t n) { (void)p; (void)n; }
void prof_rec_close(void) {}
static struct { uint32_t frames; } R;
static struct { int depth_ok; pm4_desc_t zcap; uint64_t zaddr; uint32_t zw, zh; int zrev; } S;
static struct { volatile int ok; uint64_t addr; pm4_desc_t d; uint32_t w, h; } V;
static uint64_t g_disp[8]; static int g_ndisp = 2;
static uint32_t g_dw = 1920, g_dh = 1080;
static volatile uint32_t g_pd_flip_idx = 0, g_pd_dpitch = 1920, g_pd_dtile = 13, g_pd_dfmt = 10, g_pd_rate = 1000;
static uint8_t g_gpu_buf[64]; static uint8_t *g_gpu_ = g_gpu_buf; static uint32_t g_off_gvc8 = 16;
uint32_t gv_rsrc_gvc8[2] = { 1, 2 };
static char g_title[16] = "CUSA99999", g_appver[8] = "01.00";
static volatile int g_probe_idle = 0, g_gvscan = 0, g_scan_blocked = 0;
static int gv_same_title(const char *a, const char *b) { return strcmp(a, b) == 0; }
static int mem_ok(uintptr_t a, size_t n, int32_t need) { (void)a; (void)n; (void)need; return 1; }
static void mk_v(uint32_t *v, uint64_t a, uint32_t nbytes) { v[0] = (uint32_t)a; v[1] = (uint32_t)(a >> 32); v[2] = nbytes; v[3] = 0; }
static int mk_t_target(uint32_t *t, uint64_t a, const pm4_desc_t *d, uint32_t w, uint32_t h)
{ (void)d; memset(t, 0, 32); t[0] = (uint32_t)(a >> 8); t[2] = w | (h << 14); return 1; }
static uint32_t *ts_eop(uint32_t *p, volatile uint64_t *slot) { (void)slot; *p++ = 0x80000000u; return p; }
#include "profile_pairs.c"
#include "gvpairs.h"
"""

# EVPACK-c: each scenario is its own program over the same harness (compile-isolated: one can run against any commit)
SETUP = r"""
static uint8_t disp[1920 * 1080 * 4 / 16];
static const evp_ops_t w0;
static void *od[GV_MAXE]; static uint32_t os[GV_MAXE]; static void *oc[GV_MAXE]; static uint32_t ocs[GV_MAXE];
/* the profile's pairs are done (memory freed); the pack asks for a shot: armed, claimed, emitted, label not yet written */
static uint32_t shot_in_flight(void)
{
    g_disp[0] = g_disp[1] = (uint64_t)(uintptr_t)disp;
    GQ.done = 1; GQ.off = 1; GQ.last_game = 1;
    GE.w = &w0; GE.req = 2;
    gvp_tick(tnow);
    ASSERT(g_gpm && GP.want == 2 && maps >= 1);
    R.frames = 1; gvp_frame_end();
    ASSERT(gvp_prepend(od, os, oc, ocs, 1, 0) == 1 && GPS[0].st == 2 && GPS[0].fs);
    return GPS[0].fs;
}
static void lock_clears(void)   /* gv.c searchmode_set_locked(1) */
{
    __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE); g_gp_pend = -1;
    __atomic_store_n(&GPS[0].st, 0, __ATOMIC_RELEASE); __atomic_store_n(&GPS[1].st, 0, __ATOMIC_RELEASE);
}
"""

MAIN_M2 = r"""
int main(void)
{   /* review M2 + EVPACK-c: the TAA textures of this scan, the largest view, a ping-pong history kept, a stale one not */
    static pm4_frame_t f; memset(&f, 0, sizeof(f));
    f.draws = 500; f.nrt = 3;
    f.rt[0].base = 0x0941000000ull; f.rt[0].w = 1920; f.rt[0].h = 1080; f.rt[0].d.fmt = 5; f.rt[0].d.num = 7;
    f.rt[1].base = 0x0941000000ull; f.rt[1].w = 240;  f.rt[1].h = 135;  f.rt[1].d.fmt = 5;   /* a mip of it */
    f.rt[2].base = 0x0942000000ull; f.rt[2].w = 1920; f.rt[2].h = 1080; f.rt[2].d.fmt = 12; f.rt[2].d.num = 7;
    GE.taa_vel = 0x0941000000ull; GE.taa_hist = 0x0942000000ull;
    gvp_scan(&f);
    ASSERT(GQ.tx[0].base == 0x0941000000ull && GQ.tx[0].w == 1920 && GQ.tx[1].base == 0x0942000000ull);
    f.rt[0].w = 240; f.rt[0].h = 135; f.rt[1].w = 1920; f.rt[1].h = 1080;   /* order swapped: still the large one */
    gvp_scan(&f);
    ASSERT(GQ.tx[0].w == 1920);
    GE.taa_hist = 0x0943000000ull;   /* ping-pong: this scan's history is the other buffer */
    GE.req = 2; pp_grid(3, &GP.grid); gvp_plan(0, 0);
    int hist = 0, vel = 0;
    for (uint32_t c = 0; c < GP.ncap; c++) if (GP.cap[c].kind == PP_K_RGBA && GP.cap[c].a == 0x0942000000ull) hist = 1;
    ASSERT(hist);
    /* two game scans without those textures (the TAA pass moved on): their previews are stale, not planned */
    f.nrt = 0; gvp_scan(&f); gvp_scan(&f);
    gvp_plan(0, 0); hist = vel = 0;
    for (uint32_t c = 0; c < GP.ncap; c++) { hist |= GP.cap[c].score == 7001; vel |= GP.cap[c].score == 7000; }   /* TAA captures (ordinary candidates stay) */
    ASSERT(!hist && !vel);
    printf("M2 OK: TAA velocity = the 1920x1080 view (240x135 mip ignored), ping-pong history kept, stale TAA dropped\n");
    return 0;
}
"""

MAIN_B1 = r"""
int main(void)
{   /* review B1: LOCK clears the slot states while the shot's fragment runs; nothing is unmapped before its label */
    uint32_t fs0 = shot_in_flight();
    ASSERT(gvp_ev_release() == 0 && unmaps == 0);   /* the shot times out: evp_close_part */
    lock_clears();
    tnow += 2000;
    int r = gvp_ev_release();   /* the next evp_tick */
    printf("B1 after LOCK zeroed the slots, fragment in flight: release %d, unmaps %u\n", r, unmaps);
    ASSERT(r == 0 && unmaps == 0);   /* 0955510: unmapped here under the GPU's gvc8 / EOP writes */
    ((volatile uint64_t *)GVP_CTL(0))[1] = fs0;   /* the GPU writes the done label */
    ASSERT(gvp_ev_release() == 1 && unmaps >= 1 && !g_gpm);
    printf("B1 OK: released only after the done label\n");
    return 0;
}
"""

MAIN_F = r"""
int main(void)
{   /* EVPACK-c: after LOCK -> SEARCH a new probe must not claim (and forget) a slot whose old fragment still runs */
    uint32_t fs0 = shot_in_flight();
    lock_clears();                              /* LOCK, then LOCKED -> SEARCH clears them again */
    GE.req = 2; tnow += 300000;
    gvp_tick(tnow);                             /* a new shot is armed on the same memory */
    ASSERT(GP.want == 2);
    R.frames = 50; gvp_frame_end();             /* claim of slot 0 at the next frame end */
    R.frames = 51; gvp_frame_end();             /* ... whose probe never emitted (no submit call between) */
    int r = gvp_ev_release();
    printf("F claim after unlock, old fragment in flight: slot st %d fs %s, release %d, unmaps %u\n", GPS[0].st,
           GPS[0].fs == fs0 ? "kept" : "lost", r, unmaps);
    ASSERT(GPS[0].fs == fs0 && r == 0 && unmaps == 0);   /* 0f74265: fs zeroed by the claim -> unmapped in flight */
    ((volatile uint64_t *)GVP_CTL(0))[1] = fs0;
    ASSERT(gvp_ev_release() == 1 && unmaps >= 1);
    printf("F OK: the slot is not claimed before its label; released after it\n");
    return 0;
}
"""


def harness(main_c: str) -> str:
    return (LOCKUAF + SETUP + main_c).replace("#include \"pm4scan.h\"", "#include \"pm4scan.h\"\n#include \"pm4scan.c\"")


def part_e() -> None:
    for name, m, tag in (("e_m2", MAIN_M2, "M2 OK"), ("e_b1", MAIN_B1, "B1 OK")):
        out = run_c(name, harness(m))
        print("\n".join(x for x in out.strip().splitlines() if not x.startswith("  lg:")))
        assert tag in out
    print("E review B1 / M2: OK")


def part_f() -> None:
    out = run_c("f_claim", harness(MAIN_F))
    print("\n".join(x for x in out.strip().splitlines() if not x.startswith("  lg:")))
    assert "F OK" in out
    print("F re-review: a claim after unlock waits for the old fragment's label: OK")


def main() -> None:
    part_a()
    part_b_c()
    part_d()
    part_e()
    part_f()
    print("test_evpack: all checks passed")


if __name__ == "__main__":
    main()
