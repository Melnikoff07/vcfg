#!/usr/bin/env python3
"""crash2 (CUSA29533 beta14: SIGSEGV in pm4_snap on the game's submit thread, scan-only after a canvas refusal).

A. pm4scan.c on the host: readable_table_dwords asks the frame's uncached readable_fresh for the exact span pm4_snap
   reads (16-byte rounded) after the (possibly cached) readable said yes. Cached yes + gone now -> 0 dwords (the table
   is not read, tables_gone counts it); fresh yes -> the same answer as before; readable_fresh NULL -> as before.
B. static: every pm4_snap call takes its length from readable_table_dwords; gv.c gives every R.pf a readable_fresh that
   empties its own cache for each check (no per-frame cache on this path).
A3. crashfix, the CUSA29533 layout: a table at region_end - 0x1b0, the next region cached readable but gone at read
   time. With region_end the read is clamped to 108 dwords (0x1b0 bytes) and never touches the next region.
"""
import json
import pathlib
import re
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"

DRV = r"""
#include <stdio.h>
#include <stdlib.h>
#include "pm4scan.c"
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uintptr_t g_lo, g_hi, g_gone_lo, g_gone_hi; static int g_fresh_calls; static uintptr_t g_fs, g_fe;
static uintptr_t g_reg_end;
static uintptr_t reg_end(const void *p, void *u) { (void)u; return (uintptr_t)p < g_reg_end ? g_reg_end : 0; }
static int cached_yes(const void *p, size_t n, void *u) { (void)u; uintptr_t a = (uintptr_t)p; return a >= g_lo && a + n <= g_hi; }
static int fresh(const void *p, size_t n, void *u) {
    (void)u; uintptr_t a = (uintptr_t)p; g_fresh_calls++; g_fs = a; g_fe = a + n;
    if (a < g_gone_hi && a + n > g_gone_lo) return 0;
    return a >= g_lo && a + n <= g_hi;
}
int main(void) {
    static pm4_frame_t f;
    static uint32_t mem[16384];
    g_lo = (uintptr_t)mem; g_hi = g_lo + sizeof(mem);
    const uint32_t *tb = mem + 100;                    /* 400 bytes in: a 128-dword table fits */
    f.readable = cached_yes;
    ASSERT(readable_table_dwords(&f, tb) == 128u);     /* no fresh check configured: as before */
    f.readable_fresh = fresh;
    ASSERT(readable_table_dwords(&f, tb) == 128u && g_fresh_calls == 1);
    ASSERT(g_fs == ((uintptr_t)tb & ~(uintptr_t)15u) && g_fe >= (uintptr_t)tb + 512u);   /* the span pm4_snap reads */
    g_gone_lo = (uintptr_t)tb + 256u; g_gone_hi = g_gone_lo + 0x10000u;   /* the game protected the second half */
    ASSERT(readable_table_dwords(&f, tb) == 0u && f.tables_gone == 1u);
    printf("A cached yes + gone now: table not read (tables_gone %u); fresh yes: 128 dwords as before\n", f.tables_gone);
    /* crash3: the camera watch's in-place V# / pointer reads take the same second check */
    ASSERT(watch_rd(&f, (const void *)g_gone_lo, 16u) == 0 && f.tables_gone == 2u);
    ASSERT(watch_rd(&f, (const void *)(mem + 10), 8u) == 1);
    f.readable_fresh = NULL;
    ASSERT(watch_rd(&f, (const void *)g_gone_lo, 16u) == 1);   /* no fresh check configured: as before */
    /* A3 crashfix (CUSA29533 layout): table at region_end - 0x1b0; the next region was cached readable, now it is gone */
    f.readable_fresh = fresh;
    g_reg_end = ((uintptr_t)(mem + 8192) + 0xFFFu) & ~(uintptr_t)0xFFFu;
    const uint32_t *t3 = (const uint32_t *)(g_reg_end - 0x1b0u);
    g_gone_lo = g_reg_end; g_gone_hi = g_reg_end + 0x10000u;
    uint32_t gone0 = f.tables_gone;
    ASSERT(readable_table_dwords(&f, t3) == 0u && f.tables_gone == gone0 + 1u);   /* no clamp: the 128-dword span hits the gone region */
    f.region_end = reg_end;
    ASSERT(readable_table_dwords(&f, t3) == 0x1b0u / 4u && f.tables_gone == gone0 + 1u);   /* clamped to the region: read */
    ASSERT(g_fe <= g_reg_end);                                                       /* the checked (= read) span stays inside */
    ASSERT(readable_table_dwords(&f, tb) == 128u);                                   /* a table far from the end: as before */
    f.region_end = NULL;
    printf("A3 CUSA29533 layout: table at region_end - 0x1b0 clamped to %u dwords, next (gone) region not read\n", 0x1b0u / 4u);
    printf("A2 camera watch read: cached yes + gone now -> not read; fresh yes / no callback -> as before\n");
    return 0;
}
"""


def main() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    llvm = pathlib.Path(cfg["llvm_bin"])
    out = ROOT / "build" / "tests" / "crash2"
    out.mkdir(parents=True, exist_ok=True)
    (out / "drv.c").write_text(DRV, encoding="utf-8")
    bc = out / "drv.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-msse4.1",
                    "-I", str(SRC), "-emit-llvm", "-c", str(out / "drv.c"), "-o", str(bc)], check=True)
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print(r.stdout, end="")
    if r.returncode != 0:
        print(r.stderr[-2000:])
        raise SystemExit("test_crash2: FAILED")
    pm = (SRC / "pm4scan.c").read_text(encoding="utf-8")
    # crashfix: table reads go through pm4_snap_safe (fault guard); the raw read only in its callback
    assert "#define pm4_snap" not in pm
    assert pm.count("pm4_snap_raw(") == 2, "pm4_snap_raw called outside pm4_snap_fn"
    sites = list(re.finditer(r"pm4_snap_safe\(f, (\w+), (\w+), &(\w+)\)", pm))
    assert len(sites) == 4, f"expected 4 pm4_snap_safe sites, got {len(sites)}"
    for m in sites:
        dw = m.group(3)
        assert re.search(rf"\b{dw} = readable_table_dwords\(f, {m.group(2)}\)", pm), f"pm4_snap length {dw} not from readable_table_dwords"
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    assert gv.count("R.pf.readable = pm4_readable;") == gv.count("R.pf.readable_fresh = pm4_readable_fresh")
    assert gv.count("R.pf.readable = pm4_readable;") == gv.count("R.pf.region_end = pm4_region_end;")
    assert re.search(r"static int pm4_readable_fresh\([^)]*\) \{ \(void\)u; g_mcf\.n = 0;", gv)
    print("B every pm4_snap length from readable_table_dwords; every R.pf has an uncached readable_fresh")
    # C (crash3): every pm4 walker set-up in the plugin (scanner, camera search, camera follow, camraw) gets the check
    sites = []
    for p in sorted(SRC.glob("*.[ch]")):
        if p.name.startswith("pm4scan"):
            continue
        t = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").split("\n")
        for i, ln in enumerate(t):
            m = re.search(r"(\w+(?:\.|->))readable = pm4_readable;", ln)
            if m:
                near = "\n".join(t[i:i + 3])
                ok = f"{m.group(1)}readable_fresh = pm4_readable_fresh" in near and f"{m.group(1)}region_end = pm4_region_end;" in near
                sites.append((p.name, i + 1, ok))
    bad = [s for s in sites if not s[2]]
    assert len(sites) >= 8 and not bad, f"walker set-ups without readable_fresh: {bad}"
    print("C %d walker set-ups, all with readable_fresh: %s" % (len(sites), ", ".join(f"{n}:{l}" for n, l, _ in sites)))
    print("test_crash2: OK")


if __name__ == "__main__":
    main()
