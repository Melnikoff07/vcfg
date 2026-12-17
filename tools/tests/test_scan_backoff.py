#!/usr/bin/env python3
"""#83 (CUSA16596 beta19): small loading frames (5-9 draws, all walked) were walked 5 times on consecutive frames
every 1-4 s for minutes. Compiles the real scan_small_pause_us / scan_small_note of gv.c on the PC and checks:
  1. the first small scan may retry on the next frame, later ones do not; the pause grows 2, 4, 8, 16 s and is logged;
  2. a walker miss neither counts nor blocks its retry; a frame of >= 16 draws ends the run (logged);
  3. probe_scan / probe_tick wiring (source text).
"""
from __future__ import annotations
import json, os, pathlib, re, subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "scan_backoff"))).resolve()

GV = (SRC / "gv.c").read_text(encoding="utf-8").replace("\r\n", "\n")


def fn(name: str) -> str:
    m = re.search(r"^static [^\n(]+\b" + name + r"\([^\n]*\)\n\{.*?\n\}\n", GV, re.M | re.S)
    assert m, f"{name} not in gv.c"
    return m.group(0)


C = r"""
#include <stdio.h>
#include <stdint.h>
#include <string.h>
static struct { uint32_t retries, small; } P;
static char logbuf[8192];
static void lg(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#include <stdarg.h>
static void lg(const char *fmt, ...)
{
    va_list a; va_start(a, fmt);
    size_t n = strlen(logbuf);
    vsnprintf(logbuf + n, sizeof(logbuf) - n, fmt, a);
    va_end(a);
}
%FUNCS%
static int fails;
#define CHECK(c) do { if (!(c)) { printf("CHECK FAILED line %d: %s\n", __LINE__, #c); fails++; } } while (0)
/* one scan as probe_scan runs it: the walks it takes (retries on the next frame included) */
static unsigned scan(uint32_t draws, int miss)
{
    unsigned walks = 1;
    while (draws < 16u && P.retries < 4u && (miss || !P.small)) { P.retries++; walks++; }
    P.retries = 0;
    scan_small_note(draws, miss);
    return walks;
}
int main(void)
{
    /* 60 s of loading frames (7 draws), the fast search pause 1 s */
    uint64_t t = 0, last = 0; unsigned walks = 0, scans = 0, w1 = 0;
    for (t = 0; t < 60000000ull; t += 33367u) {
        uint64_t every = 1000000u, sp = scan_small_pause_us(P.small);
        if (every < sp) every = sp;
        if (scans && t - last <= every) continue;
        last = t; scans++;
        unsigned w = scan(7u, 0);
        if (scans == 1) w1 = w;
        walks += w;
    }
    printf("60 s loading: %u scans, %u walks, small run %u\n", scans, walks, P.small);
    CHECK(w1 == 5u && walks == scans + 4u && scans <= 8u);
    CHECK(scan_small_pause_us(0) == 0 && scan_small_pause_us(1) == 0 && scan_small_pause_us(2) == 2000000u &&
          scan_small_pause_us(3) == 4000000u && scan_small_pause_us(4) == 8000000u &&
          scan_small_pause_us(5) == 16000000u && scan_small_pause_us(64) == 16000000u);
    CHECK(strstr(logbuf, "small frame in 2 scans in a row") && strstr(logbuf, "next scan in 16 s"));
    CHECK(!strstr(logbuf, "in 6 scans in a row"));
    uint32_t k = P.small;
    CHECK(scan(7u, 1) == 5u && P.small == k);   /* a walker miss still retries and does not count */
    logbuf[0] = 0;
    CHECK(scan(1200u, 0) == 1u && P.small == 0u && strstr(logbuf, "normal scan pause again"));
    CHECK(scan(7u, 0) == 5u && P.small == 1u);  /* a new run: the first small frame retries again */
    return fails ? 1 : 0;
}
"""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    c = OUT / "scan_backoff_test.c"
    c.write_text(C.replace("%FUNCS%", fn("scan_small_pause_us") + fn("scan_small_note")), encoding="utf-8")
    exe = OUT / "scan_backoff_test.exe"
    subprocess.run([str(LLVM / "clang.exe"), "-O1", "-Wall", "-Werror", str(c), "-o", str(exe)], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    print(r.stdout, end="")
    assert r.returncode == 0, "scan backoff host checks failed"

    ps = fn("probe_scan")
    assert "(miss || !P.small)" in ps, "probe_scan: a small frame retries only on a miss or as the first of a run"
    assert "if (!g_scan_only) scan_small_note(f->draws, miss);" in ps, "probe_scan: complete scans feed the run"
    pt = fn("probe_tick")
    assert "scan_small_pause_us(P.small)" in pt and "if (every < small_pause) every = small_pause;" in pt, \
        "probe_tick: the small-frame pause is a floor of the scan pause"
    print("test_scan_backoff: all checks passed")


if __name__ == "__main__":
    main()
