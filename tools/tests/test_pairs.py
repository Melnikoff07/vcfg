#!/usr/bin/env python3
"""work-pairs: profile v2 motion pairs (REPORT_PAIRS.txt).

A. classic/source/profile_pairs.c on the host (clang + lli): flag parsing (pairs / pairs_full, family, limits), grid
   geometry and the slot layout (captures never overlap, every store inside its V#), the camera-motion test (pan kept;
   static, fade / cut, flat, local object rejected), the full-scene row codecs (YCoCg 4:2:0 words of pcopy8 -> Y + CoCg
   planes, depth top 24 bits), the scene size.
B. profile.c v2 record API (prof_rec_open / put / close) on the host: PAIR records built here are written in odd-sized
   pieces into a real profile file; refusals (len not a multiple of 4, a record already open, over the cap); a short
   record is zero padded; tools/profile_read.py parses the file (magic VCFGPRF2) and gets every cell back.
C. tools/mvfit.py on synthetic pairs (smooth texture moved by known camera flows, different per pair, with parallax):
   the reference flow is within 1 px; known decodes are recovered (FLOAT uv, UNORM with offset, RGBA16F .zw swapped
   with a flipped ndc axis, lag 1 when the buffer at T is stale); noise, zero and constant buffers are rejected; the
   suggested gv_wide / gvcache line for the plain case. Through profile_read --fit-mv on the file of B as well.
D. static: gvpairs.h only reaches gv.c through 5 hook lines; no shader / canvas file changed against the base 58e6c7b.
E. classic/source/gvpairs.h itself on the host (pairs_glue_drv.c; mk_v / mk_t_target / ts_eop cut out of gv.c): a
   session of a panning synthetic game, the submit-thread claim / prepend / frame-end protocol, a PM4 emulator that runs
   every fragment (packet structure, waits, labels, gvc8 / pcopy8 semantics, every GPU write inside our own blocks, every
   store inside its V#), the IO thread's probes, motion test, PAIR records, the full-scene writer, and the blocks
   unmapped at the end. Runs: grid only; a frame without a submit call every 7 frames (claims abort cleanly); pairs_full
   with 2 scenes. The profile / pairs file it writes go through profile_read and the fit (decodes recovered).
"""
import importlib.util
import json
import pathlib
import re
import struct
import subprocess
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(CFG["llvm_bin"])
OUT = ROOT / "build" / "tests" / "pairs"
BASE = "58e6c7b"
sys.path.insert(0, str(ROOT / "tools"))
spec = importlib.util.spec_from_file_location("profile_read", ROOT / "tools" / "profile_read.py")
PR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PR)
import mvfit as MF   # noqa: E402

DRIVER = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#define PROF_HOST 1
#include "profile.c"
#include "profile_pairs.c"
void prof_host_mid(void) {}   // carbon-auth1 test hook (profile.c PROF_HOST)
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
static uint64_t tnow = 1000000;
uint64_t prof_now(void) { return tnow; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *fo;
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; fo = fopen("@OUT@/profile.bin", "wb"); return fo ? 3 : -1; }
int prof_write(int fd, const void *p, size_t n) { (void)fd; return (int)fwrite(p, 1, n, fo); }
void prof_close(int fd) { (void)fd; if (fo) fclose(fo); fo = 0; }
static uint8_t *rdf(const char *name, uint32_t *n)
{
    char path[512]; snprintf(path, sizeof(path), "@OUT@/%s", name);
    FILE *f = fopen(path, "rb"); if (!f) return NULL;
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *b = (uint8_t *)malloc((size_t)sz + 4); fread(b, 1, (size_t)sz, f); fclose(f); *n = (uint32_t)sz; return b;
}
static void wrf(const char *name, const void *p, size_t n)
{
    char path[512]; snprintf(path, sizeof(path), "@OUT@/%s", name);
    FILE *f = fopen(path, "wb"); fwrite(p, 1, n, f); fclose(f);
}
static int fam(const char *a, const char *b) { return !strcmp(a, "CUSA00001") && !strcmp(b, "CUSA00002"); }
static void layout(uint32_t k)
{
    pp_grid_t g; ASSERT(pp_grid(k, &g));
    uint8_t *m = (uint8_t *)calloc(g.slot_bytes, 1);
    for (int b8 = 0; b8 < 2; b8++) {
        uint32_t bpc = b8 ? 8u : 4u, n = b8 ? 1u : g.n4max;
        for (uint32_t j = 0; j < n; j++) {
            uint32_t off = pp_cap_off(&g, bpc, j), vsz = pp_cap_bytes(&g, bpc, j);
            ASSERT(off % 256u == 0 || off % (g.gw * 4u) == 0);
            for (uint32_t r = 0; r < g.rows; r++)
                for (uint32_t x = 0; x < g.gw; x++) {
                    uint32_t o = off + (r * 480u + x) * bpc;
                    ASSERT(o + bpc <= g.slot_bytes && (r * 480u + x) * bpc + bpc <= vsz);
                    for (uint32_t i = 0; i < bpc; i++) { ASSERT(!m[o + i]); m[o + i] = 1; }
                }
        }
    }
    free(m);
    printf("A2 k=%u grid %ux%u dispatch %ux%u rows %u, %u x 4-byte + 1 x 8-byte captures, slot %u bytes: disjoint, inside their V#\n",
           k, g.gw, g.gh, g.gx, g.gy, g.rows, g.n4max, g.slot_bytes);
}
int main(void)
{
    pp_cfg_t c;
    pp_cfg_default(&c);
    ASSERT(c.on && c.n == 5 && c.gap_s == 10 && c.k == 3 && c.hunt_ms == 1000 && !c.full && c.scenes == 15 && c.full_cap_mb == 200);
    pp_cfg_pairs(&c, "n=6 gap=20, grid=240\nlo=1.5 hi=40 move=0.3 hunt=500 probes=10");
    ASSERT(c.on && c.n == 6 && c.gap_s == 20 && c.k == 2 && c.mad_lo == 1.5f && c.mad_hi == 40.0f && c.hunt_ms == 500 && c.probes == 10);
    ASSERT(c.move_frac > 0.299f && c.move_frac < 0.301f);
    pp_cfg_pairs(&c, "n=9 gap=3 grid=100 lo=abc"); ASSERT(c.n == 6 && c.gap_s == 10 && c.k == 2 && c.mad_lo == 1.5f);
    pp_cfg_pairs(&c, "Off"); ASSERT(!c.on);
    pp_cfg_default(&c); pp_cfg_pairs(&c, NULL); ASSERT(c.on);
    pp_cfg_default(&c);
    ASSERT(pp_cfg_full(&c, "CUSA00002 scenes=18 cap=150", "CUSA00002", fam) && c.scenes == 18 && c.full_cap_mb == 150);
    ASSERT(!pp_cfg_full(&c, "CUSA00003\nscenes=99", "CUSA00002", fam) && c.scenes == 24);
    ASSERT(pp_cfg_full(&c, "CUSA00001", "CUSA00002", fam));
    ASSERT(!pp_cfg_full(&c, "CUSA00002", "CUSA00001", fam));
    ASSERT(pp_cfg_full(&c, " * ", "CUSA00009", fam));
    ASSERT(!pp_cfg_full(&c, NULL, "CUSA00009", fam));
    printf("A1 flags: pairs n / gap / grid / band / hunt / probes / off, limits clamped; pairs_full id, family, '*', scenes / cap\n");
    layout(3); layout(2);
    { pp_grid_t g; ASSERT(!pp_grid(4, &g) && !pp_grid(1, &g)); }
    { pp_grid_t g; pp_grid(3, &g); ASSERT(g.gw == 160 && g.gh == 90 && g.gx == 20 && g.gy == 12 && g.slot_bytes == 921600u); }
    { pp_grid_t g; pp_grid(2, &g); ASSERT(g.gw == 240 && g.gh == 135 && g.gx == 30 && g.gy == 17 && g.slot_bytes == 1827840u); }
    // A3 motion cases (motion.bin: n, then per case: w, h, expect, y0, y1)
    {
        uint32_t n; uint8_t *b = rdf("motion.bin", &n); ASSERT(b);
        uint32_t cnt = ((uint32_t *)b)[0], o = 4;
        pp_cfg_default(&c);
        for (uint32_t i = 0; i < cnt; i++) {
            uint32_t w = ((uint32_t *)(b + o))[0], h = ((uint32_t *)(b + o))[1]; int ex = ((int32_t *)(b + o))[2];
            o += 12;
            const uint8_t *y0 = b + o, *y1 = b + o + w * h; o += 2u * w * h;
            uint32_t rgba[160 * 90]; uint8_t yy[160 * 90];
            for (uint32_t k = 0; k < w * h; k++) rgba[k] = y0[k] | ((uint32_t)y0[k] << 8) | ((uint32_t)y0[k] << 16) | 0xFF000000u;
            pp_luma(rgba, w, w, h, yy);
            ASSERT(!memcmp(yy, y0, w * h));   // grey RGBA8 -> the same luma
            pp_motion_t m;
            int why = pp_motion(y0, y1, w, h, &c, &m);
            printf("A3 case %u: mad %.2f moving %.2f ystd %.1f/%.1f mean %.1f/%.1f -> %s (expected %s)\n", i, m.mad, m.moving,
                   m.ystd0, m.ystd1, m.mean0, m.mean1, pp_why_name(why), pp_why_name(ex));
            ASSERT(why == ex);
        }
    }
    // A4 codecs
    {
        uint32_t n; uint8_t *b = rdf("ycocg.bin", &n); ASSERT(b);
        uint32_t w = ((uint32_t *)b)[0], h = ((uint32_t *)b)[1];
        const uint32_t *pk = (const uint32_t *)(b + 8);
        uint8_t *o = (uint8_t *)malloc(w * h + w * h);
        uint32_t k = 0;
        for (uint32_t r = 0; r < h; r++) { pp_ycocg_y_row(pk + r * w / 2u, w, o + k); k += w; }
        for (uint32_t r = 0; r < (h + 1u) / 2u; r++) { pp_ycocg_c_row(pk + (2u * r) * w / 2u, w, o + k); k += (w / 2u) * 2u; }
        wrf("ycocg_out.bin", o, k);
        b = rdf("depth.bin", &n); ASSERT(b);
        w = ((uint32_t *)b)[0];
        pp_depth24_row((const uint32_t *)(b + 4), w, o);
        wrf("depth_out.bin", o, w * 3u);
        ASSERT(pp_scene_bytes(1920, 1080, 1920, 1080) == 80u + 2u * (1920u * 1080u + 960u * 540u * 2u) + 1920u * 1080u * 3u);
        ASSERT(pp_scene_bytes(3, 3, 1, 1) == ((80u + 2u * (9u + 1u * 2u * 2u) + 3u + 3u) & ~3u));
        printf("A4 codecs written, scene 1080p = %llu bytes\n", (unsigned long long)pp_scene_bytes(1920, 1080, 1920, 1080));
    {   /* pairs4: netpool tail (review #3) with the console's CUSA13323 numbers: view 0x2014b4000 (not 64 KB aligned),
           32 MB, canvas groups end 0x17bc000 from the view start -> 0x202c70000; the relative rounding gave 0x202c74000 */
        uint64_t tv = 0, tb = 0;
        ASSERT(pp_pool_tail(0x2014b4000ull, 32ull << 20, 0x17bc000ull, &tv, &tb));
        ASSERT(tv == 0x202c70000ull && (tv & 0xFFFFu) == 0 && tb == 0x2014b4000ull + (32ull << 20) - 0x202c70000ull && tb >= 0x1d0000u);
        uint64_t t2 = 0, b2 = 0;
        ASSERT(!pp_pool_tail(0x2014b4000ull, 32ull << 20, 32ull << 20, &t2, &b2));
        ASSERT(!pp_pool_tail(0x2014b4000ull, 0x17c0000ull, 0x17bc000ull, &t2, &b2) || t2 < 0x2014b4000ull + 0x17c0000ull);
        printf("A5 netpool tail: 0x%llx, 0x%llx bytes (absolute 64 KB alignment)\n", (unsigned long long)tv, (unsigned long long)tb);
    }
    }
    // B: profile v2 records
    prof_io_tick("CUSA99999", "01.00", tnow);
    ASSERT(g_pst8 == 1);
    ASSERT(!prof_rec_open(PROF_R_PAIR, 6));                 // not a multiple of 4
    ASSERT(!prof_rec_open(PROF_R_PAIR, PROF_CAP));          // over the cap
    uint32_t npair = 0;
    for (;; npair++) {
        char nm[32]; snprintf(nm, sizeof(nm), "pair%u.bin", npair);
        uint32_t n; uint8_t *b = rdf(nm, &n);
        if (!b) break;
        ASSERT(prof_rec_open(PROF_R_PAIR, n));
        ASSERT(!prof_rec_open(PROF_R_PAIR, 8));             // one record at a time
        uint32_t o = 0, piece = 1;
        while (o < n) { uint32_t m = n - o < piece ? n - o : piece; prof_rec_put(b + o, m); o += m; piece = piece * 3u + 7u; }
        prof_rec_put(b, 64);                                  // more than len: dropped
        prof_rec_close();
        free(b);
    }
    ASSERT(prof_rec_open(PROF_R_PAIR, 16));                  // short record: zero padded by close
    prof_rec_put("abcd", 4);
    prof_rec_close();
    prof_text("PAIR test end");
    prof_end("test end");
    ASSERT(!prof_rec_open(PROF_R_PAIR, 16));                 // closed
    printf("B %u PAIR records written in pieces, refusals ok, short record padded\n", npair);
    printf("DRIVER OK\n");
    return 0;
}
"""


def run_c(body: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "drv.c", OUT / "drv.bc"
    src.write_text(body.replace("@OUT@", OUT.as_posix()), encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-I", str(SRC),
                    "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print(r.stdout, end="")
    if r.returncode != 0 or "DRIVER OK" not in r.stdout:
        print(r.stderr[-3000:])
        raise SystemExit(f"driver: exit {r.returncode}")
    return r.stdout


# ------------------------------------------------------------------------------------------------ synthetic data
class Tex:
    """smooth random texture, continuous in cell coordinates"""

    def __init__(self, seed: int, lo: float = 6.0, hi: float = 30.0, n: int = 28):
        r = np.random.default_rng(seed)
        self.k = []
        for _ in range(n):
            wl = r.uniform(lo, hi)
            th = r.uniform(0, np.pi)
            self.k.append((2 * np.pi / wl * np.cos(th), 2 * np.pi / wl * np.sin(th), r.uniform(0, 2 * np.pi), r.uniform(0.4, 1.0)))

    def __call__(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        v = sum(a * np.sin(kx * x + ky * y + ph) for kx, ky, ph, a in self.k)
        return 128 + 95 * v / np.sqrt(sum(a * a for *_, a in self.k) / 2) / 2.2


def flow_field(gw: int, gh: int, t, zoom: float, rot: float, par: float, seed: int):
    """display px, current -> previous: translation + zoom + rotation about the centre + depth parallax"""
    sx, sy = 1920 / gw, 1080 / gh
    gy, gx = np.mgrid[0:gh, 0:gw].astype(np.float64)
    X, Y = (gx - gw / 2) * sx, (gy - gh / 2) * sy
    pr = Tex(seed + 50, 20, 60, 6)(gx, gy) / 128.0 - 1.0     # smooth "depth" variation
    fx = t[0] + zoom * X - rot * Y + par * pr * t[0]
    fy = t[1] + zoom * Y + rot * X + par * pr * t[1]
    return fx, fy


def grey(y: np.ndarray) -> np.ndarray:
    v = np.clip(np.rint(y), 0, 255).astype(np.uint32)
    return v | (v << 8) | (v << 16) | np.uint32(0xFF000000)


def half_pack(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    a = u.astype(np.float16).view(np.uint16).astype(np.uint32)
    b = v.astype(np.float16).view(np.uint16).astype(np.uint32)
    return a | (b << 16)


def unorm_pack(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    a = np.clip(np.rint(u * 65535), 0, 65535).astype(np.uint32)
    b = np.clip(np.rint(v * 65535), 0, 65535).astype(np.uint32)
    return a | (b << 16)


MOTIONS = [((14.0, 3.0), 0.004, 0.002, 0.3), ((-22.0, 6.0), -0.006, 0.0, 0.2), ((5.0, -18.0), 0.0, -0.004, 0.4),
           ((30.0, 10.0), 0.01, 0.003, 0.1), ((-8.0, -9.0), -0.012, 0.0, 0.3)]


def synth_pairs(gw=160, gh=90):
    """5 pairs: colour, depth, and the candidates of part C. Returns (payloads, truth flows)."""
    rng = np.random.default_rng(7)
    sx, sy = 1920 / gw, 1080 / gh
    gy, gx = np.mgrid[0:gh, 0:gw].astype(np.float64)
    pays, truth = [], []
    for i, (t, zoom, rot, par) in enumerate(MOTIONS):
        tex = Tex(100 + i)
        fx, fy = flow_field(gw, gh, t, zoom, rot, par, i)
        # previous motion (frame T-1 -> T-2): another flow (for lag tests)
        pfx, pfy = flow_field(gw, gh, (-t[1] * 0.7, t[0] * 0.5), -zoom, rot * 0.5, par, i + 9)
        y0 = tex(gx, gy)
        y1 = tex(gx + fx / sx, gy + fy / sy)
        dep = np.stack([0.1 + 0.001 * gx, 0.1 + 0.001 * gx + 0.0005], -1).astype(np.float32)
        caps = [{"kind": MF.K_COLOUR, "bpc": 4, "fmt": 10, "w": 1920, "h": 1080, "addr": 0x1000000000,
                 "data": (grey(y0), grey(y1))},
                {"kind": MF.K_DEPTH, "bpc": 8, "fmt": 3, "num": 7, "w": 1920, "h": 1080, "addr": 0x1100000000, "zrev": 1,
                 "data": (dep, dep)}]
        # c2: FLOAT 16_16 960x540, uv current -> previous (a = 1920 / 1080)
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 5, "num": 7, "w": 960, "h": 540, "pitch": 960, "alloc_h": 544,
                     "tile": 14, "score": 95, "addr": 0x1200000000,
                     "data": (half_pack(pfx / 1920, pfy / 1080), half_pack(fx / 1920, fy / 1080))})
        # c3: UNORM 16_16, value = 0.5 + flow / 512 -> a = 512, b = -256
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 5, "num": 0, "w": 1920, "h": 1080, "addr": 0x1300000000,
                     "data": (unorm_pack(0.5 + pfx / 512, 0.5 + pfy / 512), unorm_pack(0.5 + fx / 512, 0.5 + fy / 512))})
        # c4 / c5: RGBA16F: .xy HDR colour (noise-like), .zw = (-fy / 540 (ndc, flipped), fx / 960): swap + -ndc y
        hdr = rng.uniform(0, 4, (2, 2, gh, gw)).astype(np.float32)
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 12, "num": 7, "w": 1920, "h": 1080, "addr": 0x1400000000,
                     "data": (half_pack(hdr[0, 0], hdr[0, 1]), half_pack(hdr[1, 0], hdr[1, 1]))})
        caps.append({"kind": MF.K_VZW, "bpc": 4, "fmt": 12, "num": 7, "w": 1920, "h": 1080, "addr": 0x1400000000,
                     "data": (half_pack(-pfy / 540, pfx / 960), half_pack(-fy / 540, fx / 960))})
        # c6: lag 1: the buffer read after T is cleared, the one read after T-1 holds this motion
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 5, "num": 7, "w": 1920, "h": 1080, "addr": 0x1500000000,
                     "data": (half_pack(fx / 1920, fy / 1080), np.zeros((gh, gw), np.uint32))})
        # c7: noise, c8: zeros, c9: constant
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 5, "num": 7, "w": 1920, "h": 1080, "addr": 0x1600000000,
                     "data": (half_pack(*rng.normal(0, 0.01, (2, gh, gw))), half_pack(*rng.normal(0, 0.01, (2, gh, gw))))})
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 5, "num": 1, "w": 1920, "h": 1080, "addr": 0x1700000000,
                     "data": (np.zeros((gh, gw), np.uint32), np.zeros((gh, gw), np.uint32))})
        cst = half_pack(np.full((gh, gw), 0.01), np.full((gh, gw), -0.02))
        caps.append({"kind": MF.K_VXY, "bpc": 4, "fmt": 5, "num": 7, "w": 1920, "h": 1080, "addr": 0x1800000000,
                     "data": (cst, cst)})
        pays.append(MF.build_pair(i, gw, gh, 3, caps, frames=(100 + 40 * i, 101 + 40 * i)))
        truth.append((fx, fy))
    return pays, truth


def motion_cases() -> bytes:
    gw, gh = 160, 90
    gy, gx = np.mgrid[0:gh, 0:gw].astype(np.float64)
    tex, tex2 = Tex(1), Tex(2)
    r = np.random.default_rng(3)
    q = lambda a: np.clip(np.rint(a), 0, 255).astype(np.uint8)   # noqa: E731
    base = tex(gx, gy)
    cases = [(base, tex(gx + 1.0, gy + 0.4), 0),                                     # pan 12 px: kept
             (base, base + r.normal(0, 0.8, base.shape), 1),                         # static + noise
             (base, tex2(gx, gy), 2),                                                # cut
             (base, base + 20.0, 2),                                                 # fade
             (np.full(base.shape, 60.0) + r.normal(0, 2, base.shape), np.full(base.shape, 61.0), 3)]   # flat
    loc = base.copy()
    m = (gx >= 40) & (gx < 100) & (gy >= 30) & (gy < 70)
    loc[m] = tex2(gx + 3, gy)[m]
    cases.append((base, loc, 4))                                                     # one object moves
    b = struct.pack("<I", len(cases))
    for y0, y1, ex in cases:
        b += struct.pack("<IIi", gw, gh, ex) + q(y0).tobytes() + q(y1).tobytes()
    return b


def codec_inputs():
    """an RGB image encoded like pcopy8 mode 1 (Y per pixel, Co / Cg 2 x 2 box, 8 bits each)"""
    w, h = 64, 9
    r = np.random.default_rng(5)
    yy, xx = np.mgrid[0:h + 1, 0:w].astype(np.float64)
    rgb = np.stack([0.5 + 0.3 * np.sin(xx / 7 + c + yy / 5) for c in (0.0, 1.3, 2.6)], -1) + r.normal(0, 0.01, (h + 1, w, 3))
    R, G, B = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    m = (R + B) / 2
    Y, Co, Cg = (G + m) / 2, (R - B) / 2 + 0.5, (G - m) / 2 + 0.5
    q8 = lambda a: np.floor(np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint32)   # noqa: E731
    pk = np.zeros((h, w // 2), np.uint32)
    for y in range(h):
        y2 = y & ~1
        for x in range(0, w, 2):
            co = Co[y2:y2 + 2, x:x + 2].mean()
            cg = Cg[y2:y2 + 2, x:x + 2].mean()
            pk[y, x // 2] = q8(Y[y, x]) | (q8(Y[y, x + 1]) << 8) | (q8(co) << 16) | (q8(cg) << 24)
    dep = r.uniform(0.0001, 1.0, 37).astype(np.float32)
    return w, h, rgb[:h], pk, dep


# ------------------------------------------------------------------------------------------------ parts
def part_ab() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("pair*.bin"):
        f.unlink()
    (OUT / "motion.bin").write_bytes(motion_cases())
    w, h, rgb, pk, dep = codec_inputs()
    (OUT / "ycocg.bin").write_bytes(struct.pack("<II", w, h) + pk.tobytes())
    (OUT / "depth.bin").write_bytes(struct.pack("<I", len(dep)) + dep.tobytes())
    pays, truth = synth_pairs()
    for i, p in enumerate(pays):
        (OUT / f"pair{i}.bin").write_bytes(p)
    run_c(DRIVER)
    # A4: the C row codecs + profile_read's decode give the image back (chroma 2 x 2, 8-bit)
    o = (OUT / "ycocg_out.bin").read_bytes()
    yn = w * h
    sc = {"w": w, "h": h, "planes": [(o[:yn], o[yn:])]}
    back = PR.scene_rgb(sc, 0).astype(np.float32) / 255
    err = np.abs(back - rgb)
    assert err.mean() < 0.02 and float(np.abs(back.mean((0, 1)) - rgb.mean((0, 1))).max()) < 0.01, err.mean()
    cch = np.frombuffer(o[yn:], np.uint8).reshape((h + 1) // 2, w // 2, 2)
    assert (cch[..., 0] == ((pk[0::2] >> 16) & 0xFF)).all() and (cch[..., 1] == (pk[0::2] >> 24)).all()
    ych = np.frombuffer(o[:yn], np.uint8).reshape(h, w)
    assert (ych[:, 0::2] == (pk & 0xFF)).all() and (ych[:, 1::2] == ((pk >> 8) & 0xFF)).all()
    d3 = (OUT / "depth_out.bin").read_bytes()
    dd = PR.scene_depth({"depth": d3, "zw": len(dep), "zh": 1})[0]
    rel = np.abs(dd - dep) / dep
    assert rel.max() < 2.0 ** -15 and (dd <= dep).all(), rel.max()
    print(f"A4 YCoCg 4:2:0 rows: luma exact, RGB mean error {err.mean():.3f} (chroma 2x2); depth 24 bits: rel error "
          f"<= {rel.max():.2e}")
    # B: the profile parses, every pair comes back
    pr = PR.parse(OUT / "profile.bin")
    assert pr["version"] == 2 and not pr["truncated"] and pr["end"][1] == "test end", (pr["version"], pr["end"])
    assert pr.get("bad_pairs") == 1, pr.get("bad_pairs")   # the 16-byte test record
    good = [p for p in pr["pairs"] if p["gw"] == 160]
    assert len(good) == len(pays)
    ref = [MF.parse_pair(p) for p in pays]
    for a, b in zip(good, ref):
        assert a["frame0"] == b["frame0"] and len(a["caps"]) == len(b["caps"])
        for ca, cb in zip(a["caps"], b["caps"]):
            assert ca["addr"] == cb["addr"] and ca["kind"] == cb["kind"]
            for f in (0, 1):
                assert np.array_equal(ca["data"][f], cb["data"][f])
    print(f"B profile v2: {len(good)} PAIR records parsed back bit-exact (+ the padded short one), END present")
    return {"pr": pr, "truth": truth}


def part_c(st: dict) -> None:
    pr = {"pairs": [p for p in st["pr"]["pairs"] if p["gw"] == 160], "text": [(0, "OPEN profile v2 title CUSA99999 ver 01.00")]}
    grids, res = MF.fit_all(pr)
    for g, (tx, ty) in zip(grids, st["truth"]):
        v = g["valid"]
        e = np.hypot(g["fx"] - tx, g["fy"] - ty)[v]
        print(f"C0 reference flow pair {g['pair']['index']}: {v.mean() * 100:.0f} % cells valid, error median {np.median(e):.2f} px, "
              f"p90 {np.percentile(e, 90):.2f} px")
        assert v.mean() > 0.4 and np.median(e) < 1.0 and np.percentile(e, 90) < 2.5
    by = {r["key"]: r for r in res}

    def best(addr, kind):
        return by[(addr, kind)]["best"]
    b = best(0x1200000000, MF.K_VXY)
    print(f"C1 FLOAT uv: ok {b['ok']} lag {b['lag']} swap {b['swap']} a {b['ax']:.1f}/{b['ay']:.1f} b {b['bx']:.2f}/{b['by']:.2f} "
          f"({b['name_x']}, {b['name_y']}) R2 {b['r2x']:.3f}/{b['r2y']:.3f} gain {b['gain']:.2f}")
    assert b["ok"] and b["lag"] == 0 and b["swap"] == 0 and b["name_x"] == "+uv" and b["name_y"] == "+uv"
    assert abs(b["bx"]) < 0.5 and abs(b["by"]) < 0.5 and b["gain"] > 0.8
    sug = MF.suggest("CUSA99999", by[(0x1200000000, MF.K_VXY)])
    print("   ", "\n    ".join(sug))
    assert sug[0].startswith("gv_wide: CUSA99999 dec=") and "mv=1200000000" in sug[0] and sug[1].startswith("gvcache: mv 1200000000")
    assert "alloch 544" in sug[1] and "pitch 960" in sug[1]
    b = best(0x1300000000, MF.K_VXY)
    print(f"C2 UNORM + offset: ok {b['ok']} a {b['ax']:.1f}/{b['ay']:.1f} b {b['bx']:.1f}/{b['by']:.1f} gain {b['gain']:.2f}")
    assert b["ok"] and b["lag"] == 0 and abs(b["ax"] - 512) < 15 and abs(b["bx"] + 256) < 8 and abs(b["by"] + 256) < 8
    b = best(0x1400000000, MF.K_VZW)
    print(f"C3 RGBA16F .zw: ok {b['ok']} swap {b['swap']} a {b['ax']:.1f}/{b['ay']:.1f} ({b['name_x']}, {b['name_y']}) "
          f"gain {b['gain']:.2f}")
    assert b["ok"] and b["swap"] == 1 and b["name_x"] == "+ndc" and b["name_y"] == "-ndc"
    sug = MF.suggest("CUSA99999", by[(0x1400000000, MF.K_VZW)])
    assert "not expressible" in sug[0] and "swap_xy" in sug[0] and ".zw" in sug[0], sug
    b = best(0x1400000000, MF.K_VXY)
    print(f"C4 RGBA16F .xy (HDR colour): ok {b['ok']} inliers {b['inliers']:.2f} gain {b['gain']:.2f}")
    assert not b["ok"]
    b = best(0x1500000000, MF.K_VXY)
    print(f"C5 stale at T, motion after T-1: ok {b['ok']} lag {b['lag']} a {b['ax']:.1f}/{b['ay']:.1f}")
    assert b["ok"] and b["lag"] == 1 and b["name_x"] == "+uv"
    for addr, what in ((0x1600000000, "noise"), (0x1700000000, "zeros"), (0x1800000000, "constant")):
        b = best(addr, MF.K_VXY)
        print(f"C6 {what}: ok {b['ok']} inliers {b['inliers']:.2f} R2 {b['r2x']:.2f}/{b['r2y']:.2f} gain {b['gain']:.2f}")
        assert not b["ok"]
    # through the reader's CLI path on the file of part B
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "profile_read.py"), str(OUT / "profile.bin"), "--fit-mv",
                        "--pairs", str(OUT / "dump")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith(("candidate", "    gv_wide", "    gvcache"))]
    print("C7 profile_read --fit-mv:\n  " + "\n  ".join(lines))
    assert sum(" DECODE " in ln for ln in lines) == 4 and any(ln.startswith("    gv_wide: CUSA99999 dec=") for ln in lines)
    assert (OUT / "dump" / "pair0.npz").exists() and (OUT / "dump" / "pair0_colour_1.ppm").exists()


def part_d() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    hooks = [ln for ln in gv.splitlines() if re.search(r"(^|[^a-z_])gvp_[a-z_]+\(", ln.split("//")[0]) or '#include "gvpairs.h"' in ln]
    print("D gv.c hooks:\n  " + "\n  ".join(h.strip() for h in hooks))
    assert len(hooks) == 5, hooks
    d = subprocess.run(["git", "-C", str(ROOT), "diff", "--stat", BASE, "--", "classic/shaders", "classic/canvas",
                        "classic/source/canvas_shaders.h", "classic/source/canvas_plan.h",
                        "classic/source/net_shaders.h", "classic/source/netpool.h"],
                       capture_output=True, text=True, check=True).stdout.strip()
    assert d == "", d
    d_cv = subprocess.run(["git", "-C", str(ROOT), "diff", "--stat", f"{BASE}..0911d13", "--",
                           "classic/source/canvas_live.h"], capture_output=True, text=True)
    if d_cv.returncode == 0:
        assert d_cv.stdout.strip() == "", d_cv.stdout.strip()
    m = (SRC / "main.c").read_text(encoding="utf-8")
    assert m.count("gv_pairs_set_pcopy(") == 1 and m.count("gv_pairs_set_pool(") == 1
    # pairs3: shaders.h may differ from the base ONLY in the gvc8 array (regenerated from the committed gvc8.ll: the
    # shipped one predated mode 4, so every raw velocity capture of 6fcfd661 stored nothing)
    old = subprocess.run(["git", "-C", str(ROOT), "show", f"{BASE}:classic/source/shaders.h"], capture_output=True, text=True,
                         check=True).stdout
    new = (SRC / "shaders.h").read_text(encoding="utf-8")
    arr = lambda t: dict(re.findall(r"static const uint32_t (\w+)_code\[\d*\]\s*=\s*\{([^}]*)\}", t))   # noqa: E731
    ao, an = arr(old), arr(new)
    changed = sorted(k for k in set(ao) | set(an) if ao.get(k) != an.get(k))
    assert changed == ["gvc8"], changed
    strip = lambda t: re.sub(r"static const uint32_t gvc8_code\[\d*\]\s*=\s*\{[^}]*\}", "", t)   # noqa: E731
    assert strip(old) == strip(new)
    # guard: the arrays the pairs rely on equal a fresh compile of their .ll (when the llc of config.json is there)
    llc = pathlib.Path(CFG.get("llc_gfx700", ""))
    if llc.exists():
        tmp = OUT / "shcheck"
        tmp.mkdir(parents=True, exist_ok=True)
        for f in tmp.glob("*"):
            f.unlink()
        for nm in ("gvc8", "pcopy8"):
            (tmp / f"{nm}.ll").write_bytes((ROOT / "classic" / "shaders" / f"{nm}.ll").read_bytes())
        subprocess.run([sys.executable, "-I", str(ROOT / "classic" / "gen_shaders.py"), str(llc), str(tmp), str(tmp / "sh.h")],
                       check=True, capture_output=True, text=True)
        fresh = arr((tmp / "sh.h").read_text(encoding="utf-8"))
        for nm in ("gvc8", "pcopy8"):
            w1 = re.findall(r"0x[0-9A-Fa-f]+", fresh[nm]); w2 = re.findall(r"0x[0-9A-Fa-f]+", an[nm])
            assert [int(x, 16) for x in w1] == [int(x, 16) for x in w2], f"shaders.h {nm} is not the compile of {nm}.ll"
        print("D shaders.h gvc8 / pcopy8 = a fresh compile of gvc8.ll / pcopy8.ll")
    print(f"D no canvas / pool file changed against {BASE}; shaders.h: only gvc8; main.c: pcopy + pool hooks")


def cut_fn(src: str, head: str) -> str:
    i = src.index(head)
    j = src.index("{", i)
    d = 0
    for k in range(j, len(src)):
        d += (src[k] == "{") - (src[k] == "}")
        if d == 0:
            return src[i:k + 1] + "\n"
    raise SystemExit(f"cut_fn: {head}")


def part_e() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    helpers = "".join(cut_fn(gv, h) for h in ("static void mk_v(", "static int mk_t_target(", "static uint32_t *ts_eop("))
    drv = (HERE / "pairs_glue_drv.c").read_text(encoding="utf-8").replace("@GVHELPERS@", helpers)

    def go(name: str, frames: int, skip: int, full: str, pool: int = 0) -> str:
        body = drv.replace("@FRAMES@", str(frames)).replace("@SKIP@", str(skip)).replace("@FULLFLAG@", full)
        body = body.replace("@POOL@", str(pool))
        for f in ("glue_profile.bin", "glue_pairs.bin"):
            if (OUT / f).exists():
                (OUT / f).unlink()
        out = run_c_named(name, body)
        m = re.search(r"probes (\d+) kept.*fragments (\d+) .*gvc8 dispatches (\d+)", out)
        k = re.search(r"\(keep (\d+),", out)
        nfr, ndis, keeps = int(m.group(2)), int(m.group(3)), int(k.group(1))
        assert ndis == (nfr - 2 * keeps) + 6 * 2 * keeps, (nfr, ndis, keeps)   # hunt: 1 dispatch, keep: 6 (1 refused)
        print("\n".join(ln for ln in out.splitlines() if ln.startswith(("E ", "  lg: PAIRS", "  lg: PAIR "))))
        return out

    def check_profile(n_scene: int) -> dict:
        pr = PR.parse(OUT / "glue_profile.bin")
        assert pr["end"] and pr["end"][1] == "glue end" and len(pr["pairs"]) == 5, (pr["end"], len(pr["pairs"]))
        for p in pr["pairs"]:
            assert p["frame1"] == p["frame0"] + 1 and abs((p["t1"] - p["t0"]) - 33333) < 2 and p["gw"] == 160 and p["gh"] == 90
            kinds = [(c["kind"], c["addr"], c["emitted"]) for c in p["caps"]]
            assert kinds[0][0] == MF.K_COLOUR and kinds[1] == (MF.K_DEPTH, 0x1100000000, 3), kinds
            assert kinds[2] == (MF.K_VXY, 0x1B00000000, 3), kinds   # gv's own target first (positive control)
            assert (MF.K_VXY, 0x1200000000, 3) in kinds and (MF.K_VXY, 0x1400000000, 3) in kinds and                 (MF.K_VZW, 0x1400000000, 3) in kinds and (MF.K_VXY, 0x1900000000, 0) in kinds, kinds
            assert all(a != 0x0900000000 and a != 0x1A00000000 for k, a, _ in kinds if k >= MF.K_VXY)   # display / small
            assert p["gpu_ms0"] > 0 and p["mad"] >= 2.0 and p["moving"] >= 0.25
            z = next(c for c in p["caps"] if c["kind"] == MF.K_DEPTH)["data"][1]
            assert abs(float(z[0, 0, 0]) - (0.05 + 0.0001 + 0.00002)) < 1e-4 and z[0, 0, 1] >= z[0, 0, 0]
        assert sum(p["flags"] & 1 for p in pr["pairs"]) == n_scene, [p["flags"] for p in pr["pairs"]]
        _, res = MF.fit_all(pr)
        by = {r["key"]: r["best"] for r in res}
        a, z = by[(0x1200000000, MF.K_VXY)], by[(0x1400000000, MF.K_VZW)]
        ctl = by[(0x1B00000000, MF.K_VXY)]
        assert ctl["ok"] and ctl["name_x"] == "-uv" and ctl["name_y"] == "-uv", ctl   # positive control: -uv
        print(f"E fit on the emulated session: 16_16 {a['ok']} lag {a['lag']} {a['name_x']} {a['name_y']} gain {a['gain']:.2f}; "
              f".zw {z['ok']} swap {z['swap']} {z['name_x']} {z['name_y']}; .xy HDR {by[(0x1400000000, MF.K_VXY)]['ok']}")
        assert a["ok"] and a["lag"] == 0 and a["name_x"] == "+uv" and a["name_y"] == "+uv"
        assert z["ok"] and z["swap"] == 1 and z["name_x"] == "+ndc" and z["name_y"] == "-ndc"
        assert not by[(0x1400000000, MF.K_VXY)]["ok"] and (0x1900000000, MF.K_VXY) not in by
        return pr

    out = go("glue_grid", 2100, 0, "", 1)
    assert "grids 0x1d0000 in the netpool tail" in out, "the grids must go to the pool when there is one"
    assert "pairs_full off" in out and not (OUT / "glue_pairs.bin").exists()
    check_profile(0)
    out = go("glue_skip", 2400, 7, "")
    assert "grids 0x1d0000 FlexibleMemory" in out
    m = re.search(r"fail emit (\d+)", out)
    assert m and int(m.group(1)) > 0, "a frame without a submit call must abort its probe"
    check_profile(0)
    out = go("glue_full", 2400, 0, "CUSA99999 scenes=2")
    pr = check_profile(2)
    ps = PR.parse(OUT / "glue_pairs.bin")
    assert ps["kind"] == "pairs" and len(ps["scenes"]) == 2 and ps["text"][-1][1] == "END done", ps["text"][-1:]
    for sc in ps["scenes"]:
        assert sc["w"] == 1920 and sc["h"] == 1080 and sc["zw"] == 1920 and sc["zh"] == 1080 and sc["flags"] == 7
        assert sc["frames"][1] == sc["frames"][0] + 1
        p = next(p for p in pr["pairs"] if p["frame0"] == sc["frames"][0])
        col = next(c for c in p["caps"] if c["kind"] == MF.K_COLOUR)
        for i in (0, 1):
            y = np.frombuffer(sc["planes"][i][0], np.uint8).reshape(1080, 1920)
            g = (col["data"][i] & 0xFF).astype(np.uint8)
            assert np.array_equal(y[7::12, 7::12][:90, :160], g), "full-resolution colour and the grid disagree"
            c = np.frombuffer(sc["planes"][i][1], np.uint8)
            assert (c == 128).all()
        d = PR.scene_depth(sc)
        yy, xx = np.mgrid[0:1080, 0:1920]
        ref = (0.05 + 0.0001 * xx + 0.00002 * yy).astype(np.float32)
        assert float((np.abs(d - ref) / ref).max()) < 2.0 ** -15
        rgb = PR.scene_rgb(sc, 1)
        assert np.abs(rgb[..., 0].astype(int) - y).max() <= 1
    print(f"E pairs_full: 2 scenes of {ps['scenes'][0]['w']}x{ps['scenes'][0]['h']} + depth, colour equal to the grid at its "
          f"sample points, depth within 2^-15, file {(OUT / 'glue_pairs.bin').stat().st_size} bytes")


def run_c_named(name: str, body: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body.replace("@OUT@", OUT.as_posix()), encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-I", str(SRC),
                    "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.returncode != 0 or "DRIVER OK" not in r.stdout:
        print(r.stdout[-6000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


def main() -> None:
    st = part_ab()
    part_c(st)
    part_d()
    part_e()
    print("test_pairs: OK")


if __name__ == "__main__":
    main()
