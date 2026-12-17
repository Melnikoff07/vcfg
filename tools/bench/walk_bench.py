#!/usr/bin/env python3
"""walk_bench: time the PM4 discovery walk (classic/source/pm4scan.c) on recorded frames of real titles.

Replays one round of a profile-CUSAxxxxx-*.bin through pm4_walk_entry in ONE piece (no budget) and prints what the
walk found and what it cost, for pm4scan.c compiled at -O0 (as the plugin is built) and at -O2.

  PYTHONUTF8=1 python tools/bench/walk_bench.py PROFILE.bin [--round N] [--cam] [--taa] [--reps 20]
"""
import argparse
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
import test_regress_profile_walk as T  # noqa: E402  (blob builder + toolchain lookup)
import profile_read as pr  # noqa: E402

DRIVER = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
__declspec(dllimport) int __stdcall QueryPerformanceCounter(long long *);
__declspec(dllimport) int __stdcall QueryPerformanceFrequency(long long *);
#include "pm4scan.c"

typedef struct { uint64_t a, n; } span_t;
static span_t g_sp[4096]; static uint32_t g_nsp;
static uint64_t g_rd_calls, g_rd_bytes;
static int rd(const void *p, size_t n, void *u)
{
    (void)u; g_rd_calls++; g_rd_bytes += n;
    uint64_t a = (uint64_t)(uintptr_t)p;
    for (uint32_t i = 0; i < g_nsp; i++) if (a >= g_sp[i].a && a + n <= g_sp[i].a + g_sp[i].n) return 1;
    return 0;
}
static long long g_qf;
static uint64_t clk(void *u) { (void)u; long long c; QueryPerformanceCounter(&c); return (uint64_t)(c * 1000000ll / g_qf); }
static uint64_t now_ns(void) { long long c; QueryPerformanceCounter(&c); return (uint64_t)((double)c * 1e9 / (double)g_qf); }

typedef struct { uint64_t addr; uint32_t ndw, bytes; uint16_t call, entry; } ent_t;
static ent_t g_ent[1024]; static uint32_t g_nent;
static pm4_frame_t F;

int main(int argc, char **argv)
{
    QueryPerformanceFrequency(&g_qf);
    FILE *fp = fopen(argv[1], "rb");
    int cam = atoi(argv[2]), taa = atoi(argv[3]), reps = atoi(argv[4]);
    uint32_t n = 0;
    fread(&n, 4, 1, fp);
    for (uint32_t i = 0; i < n; i++) {
        uint64_t a, s; fread(&a, 8, 1, fp); fread(&s, 8, 1, fp);
        if (!VirtualAlloc((void *)(uintptr_t)a, s, 0x3000u, 0x04u)) { printf("map fail %llx\n", (unsigned long long)a); return 2; }
        g_sp[g_nsp].a = a; g_sp[g_nsp++].n = s;
    }
    fread(&n, 4, 1, fp);
    for (uint32_t i = 0; i < n; i++) { uint64_t a, s; fread(&a, 8, 1, fp); fread(&s, 8, 1, fp); }   /* render targets: not mapped */
    fread(&n, 4, 1, fp);
    for (uint32_t i = 0; i < n; i++) {
        uint64_t a; uint32_t dw; fread(&a, 8, 1, fp); fread(&dw, 4, 1, fp);
        fread((void *)(uintptr_t)a, 4, dw, fp);
    }
    fread(&g_nent, 4, 1, fp);
    for (uint32_t i = 0; i < g_nent; i++) {
        ent_t *e = &g_ent[i];
        fread(&e->addr, 8, 1, fp); fread(&e->ndw, 4, 1, fp); fread(&e->bytes, 4, 1, fp);
        fread(&e->call, 2, 1, fp); fread(&e->entry, 2, 1, fp);
        fread((void *)(uintptr_t)e->addr, 1, e->bytes, fp);
    }
    fclose(fp);
    uint64_t best = ~0ull, sum = 0;
    for (int r = 0; r < reps; r++) {
        memset(&F, 0, sizeof(F));
        F.mode = PM4_FULL; F.readable = rd; F.clock = clk; F.budget_us = 0; F.max_dwords = 8u << 20;
        F.cam_on = cam; F.taa_on = (uint32_t)taa;
        g_rd_calls = g_rd_bytes = 0;
        uint64_t t0 = now_ns();
        pm4_frame_begin(&F);
        int last = -1;
        for (uint32_t i = 0; i < g_nent; i++) {
            if ((int)g_ent[i].call != last) { pm4_call_begin(&F); last = g_ent[i].call; }
            pm4_walk_entry(&F, (const uint32_t *)(uintptr_t)g_ent[i].addr, g_ent[i].ndw, g_ent[i].entry);
        }
        uint64_t dt = now_ns() - t0;
        if (dt < best) best = dt;
        sum += dt;
    }
    printf("entries %u draws %u dispatches %u passes %u targets %u dw %u ibs %u abort %d | tables %u (%u us) "
           "tsharp_hits %u | readable calls %llu | walk best %.1f us avg %.1f us\n",
           g_nent, F.draws, F.dispatches, F.passes, F.nrt, F.dwords, F.ibs, (int)F.abort, F.tables_read, F.tables_us,
           F.tsharp_hits, (unsigned long long)g_rd_calls, (double)best / 1e3, (double)sum / (1e3 * reps));
    return 0;
}
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("profile")
    ap.add_argument("--round", type=int, default=-1)
    ap.add_argument("--cam", action="store_true")
    ap.add_argument("--taa", action="store_true")
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--src", default=str(ROOT / "classic" / "source"))
    a = ap.parse_args()
    prof = pathlib.Path(a.profile)
    parsed = pr.parse(prof)
    rounds = sorted({c["round"] for c in parsed["chunks"] if c["kind"] == 0}) or sorted({c["round"] for c in parsed["chunks"]})
    rnd = a.round if a.round >= 0 else max(rounds, key=lambda r: sum(len(c["data"]) for c in parsed["chunks"] if c["round"] == r))
    out = pathlib.Path(tempfile.mkdtemp(prefix="walk_bench_"))
    blob = out / "frame.blob"
    T.build_profile_blob(prof, rnd, blob, False)
    mode, cc, lli = T.find_toolchain()
    assert mode == "win_lli", "walk_bench needs the Windows clang + lli toolchain"
    inc = out / "inc"
    inc.mkdir()
    (inc / "Common.h").write_text(T.COMMON_H, encoding="utf-8")
    (out / "driver.c").write_text(DRIVER, encoding="utf-8")
    print(f"{prof.name} round {rnd} (rounds {rounds}), cam_on={int(a.cam)} taa_on={int(a.taa)}")
    for opt in ("-O0", "-O2"):
        bc = out / f"driver{opt}.bc"
        subprocess.run([cc, "--target=x86_64-pc-windows-msvc", opt, "-fno-builtin", "-w", "-I", str(inc), "-I", a.src,
                        "-emit-llvm", "-c", str(out / "driver.c"), "-o", str(bc)], check=True, timeout=120)
        r = subprocess.run([lli, f"-O{0 if opt == '-O0' else 2}", str(bc), str(blob), str(int(a.cam)), str(int(a.taa)), str(a.reps)],
                           capture_output=True, text=True, timeout=300)
        print(f"  {opt}: {r.stdout.strip() or r.stderr.strip()[-400:]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
