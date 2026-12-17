#!/usr/bin/env python3
"""7a: readable_table_dwords (pm4scan.c) follows adjacent readable ranges of the walk's cache (g_mcw) through
gv.c pm4_region_end, up to the 512-byte read, and falls back to the first range's clamp when the joined span is gone.

Runs the real gv.c pm4_region_end (with the mcache types it reads) and pm4scan.c readable_table_dwords on the host
(clang -> lli, like test_crash2).

1. pm4_region_end: the end of the cached readable range holding p; 0 for a non-readable or uncached p.
2. A table near the end of range A, range B cached readable and starting exactly at A's end: the full 128-dword read
   (no clamp to A); a chain A -> B -> C -> D of short ranges is followed while under 512 bytes, then the walk stops.
3. The next range cached but not readable, cached with a gap (starts after A's end), or not cached: clamped to A's end
   (108 dwords, the CUSA29533 clamp as before).
4. B cached readable but gone at read time: the joined span fails readable_fresh, A's part alone is read (108 dwords,
   no tables_gone), as before 7a. A gone too: 0 and tables_gone.
"""
import json
import pathlib
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")


def piece(start: str, end: str) -> str:
    s = GV.index(start)
    e = GV.index(end, s)
    return GV[s:e]


def func(head: str) -> str:
    s = GV.index(head)
    e = GV.index("\n}\n", s)
    return GV[s:e + 3]


DRV = r"""
#include <stdio.h>
#include <stdlib.h>
#include "pm4scan.c"
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
@GV@
static void put(uintptr_t s, uintptr_t e, int32_t prot) { g_mcw.e[g_mcw.n % GV_MC_MAX] = (mrange_t){ s, e, prot }; g_mcw.n++; }
static uintptr_t g_gone_lo, g_gone_hi;
static int cached(const void *p, size_t n, void *u) {
    (void)u; uintptr_t a = (uintptr_t)p, e = a + n;
    while (a < e) {                       /* covered by cached readable ranges, adjacent ones joined */
        uintptr_t nx = 0;
        for (uint32_t i = 0; i < g_mcw.n && i < GV_MC_MAX; i++)
            if (a >= g_mcw.e[i].s && a < g_mcw.e[i].e && (g_mcw.e[i].prot & PROT_CPU_READ)) { nx = g_mcw.e[i].e; break; }
        if (!nx) return 0;
        a = nx;
    }
    return 1;
}
static int fresh(const void *p, size_t n, void *u) {
    uintptr_t a = (uintptr_t)p;
    if (a < g_gone_hi && a + n > g_gone_lo) return 0;
    return cached(p, n, u);
}
static int always(const void *p, size_t n, void *u) { (void)p; (void)n; (void)u; return 1; }
static unsigned g_re_calls;
static uintptr_t re_count(const void *p, void *u) { g_re_calls++; return pm4_region_end(p, u); }
int main(void) {
    static uint32_t mem[16384];
    static pm4_frame_t f;
    uintptr_t A = ((uintptr_t)mem + 0x3FFFu) & ~(uintptr_t)0x3FFFu, B = A + 0x4000u, C = B + 0x40u, D = C + 0x40u;
    const uint32_t *t = (const uint32_t *)(B - 0x1b0u);   /* the CUSA29533 layout: 108 dwords left in A */
    /* 1 */
    g_mcw.n = 0; put(A, B, 0x33); put(B, B + 0x1000u, 0x33);
    ASSERT(pm4_region_end((const void *)(A + 0x100u), NULL) == B);
    ASSERT(pm4_region_end((const void *)B, NULL) == B + 0x1000u);
    g_mcw.n = 0; put(A, B, 0); put(B, B + 0x1000u, 0x33);
    ASSERT(pm4_region_end(t, NULL) == 0);
    ASSERT(pm4_region_end((const void *)(D + 0x5000u), NULL) == 0);
    printf("1 pm4_region_end: end of the cached readable range; non-readable / uncached: 0\n");
    /* 2 */
    f.readable = always; f.readable_fresh = fresh; f.region_end = re_count;
    g_mcw.n = 0; put(A, B, 0x33); put(B, B + 0x1000u, 0x33);
    ASSERT(readable_table_dwords(&f, t) == 128u);
    g_mcw.n = 0; put(A, B, 0x33); put(C, D, 0x13); put(B, C, 0x13); put(D, D + 0x40u, 0x13);   /* any cache order */
    g_re_calls = 0;
    ASSERT(readable_table_dwords(&f, (const uint32_t *)(B - 0x100u)) == 0x1c0u / 4u);   /* all of B, C, D, then uncached */
    ASSERT(g_re_calls == 5u);
    g_re_calls = 0;
    ASSERT(readable_table_dwords(&f, t) == 128u);                                        /* 0x1b0 + 0x80 >= 512: stops at D */
    ASSERT(g_re_calls == 3u);
    printf("2 adjacent readable ranges joined up to 512 bytes\n");
    /* 3 */
    g_mcw.n = 0; put(A, B, 0x33); put(B, B + 0x1000u, 0x10);                 /* GPU-only next range */
    ASSERT(readable_table_dwords(&f, t) == 108u);
    g_mcw.n = 0; put(A, B, 0x33); put(B + 0x10u, B + 0x1000u, 0x33);         /* not adjacent */
    ASSERT(readable_table_dwords(&f, t) == 108u);
    g_mcw.n = 0; put(A, B, 0x33);                                           /* next not cached */
    ASSERT(readable_table_dwords(&f, t) == 108u);
    ASSERT(f.tables_gone == 0u);
    printf("3 gap / non-readable / uncached next range: clamped to the first range as before\n");
    /* 4 */
    f.readable = cached;
    g_mcw.n = 0; put(A, B, 0x33); put(B, B + 0x1000u, 0x33);
    g_gone_lo = B; g_gone_hi = B + 0x1000u;                                 /* B cached readable, gone now */
    ASSERT(readable_table_dwords(&f, t) == 108u && f.tables_gone == 0u);
    g_gone_lo = A; g_gone_hi = B + 0x1000u;                                 /* A gone too */
    ASSERT(readable_table_dwords(&f, t) == 0u && f.tables_gone == 1u);
    printf("4 joined span gone: first range's part read (108, no tables_gone); all gone: 0, tables_gone\n");
    return 0;
}
"""


def main() -> None:
    gv = "\n".join([
        piece("#define PROT_CPU_READ", "\n#define PROT_GPU_READ"),
        "#define GV_MC_MAX     128u",
        piece("typedef struct { uintptr_t s, e; int32_t prot; } mrange_t;", "\n"),
        piece("typedef struct { mrange_t e[GV_MC_MAX]; uint32_t n; } mcache_t;", "\n"),
        "static mcache_t g_mcw;",
        func("static uintptr_t pm4_region_end(const void *p, void *u)"),
    ])
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    llvm = pathlib.Path(cfg["llvm_bin"])
    out = ROOT / "build" / "tests" / "region_walk"
    out.mkdir(parents=True, exist_ok=True)
    (out / "drv.c").write_text(DRV.replace("@GV@", gv), encoding="utf-8")
    bc = out / "drv.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-msse4.1",
                    "-I", str(SRC), "-emit-llvm", "-c", str(out / "drv.c"), "-o", str(bc)], check=True)
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print(r.stdout, end="")
    if r.returncode != 0:
        print(r.stderr[-2000:])
        raise SystemExit("test_region_walk: FAILED")
    print("test_region_walk: OK")


if __name__ == "__main__":
    main()
