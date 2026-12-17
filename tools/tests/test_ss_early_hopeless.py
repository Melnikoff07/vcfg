#!/usr/bin/env python3
"""scanout_share: no scanout-<title>.early when the 8 MB reserve cannot be taken (beta19 triage K2).

Field (7c34ebc4, FW 9.00, boot-CUSA35016.txt / boot-CUSA07211.txt): the reserved start had free DirectMemory
"64K 0x0 2M 0x0" at plugin_load, the reserve got r=0x80020023, and frame 120 fell to the classic memo one wasted launch
later; CUSA20594 had just written .early and told the player "a restart retries FG". Now plugin_load measures the free
DirectMemory (largest 2 MB aligned block); below SS_RESERVE the frame-120 scanout refusal writes no .early and goes to
the classic memo / .nopool at once. Titles with enough DirectMemory are unchanged.

1. The real ss_refuse_step / ss_early_hopeless (host C compiler): the field numbers, the edge, "not measured".
   ss_load_measured: only a query that answered (0, or ENOMEM = no free range) counts as measured (review L3).
2. Source wiring: measured in plugin_load before the memo step and the reserve; checked in ss_on_refuse before the
   .early write, returns 0 (the callers write the classic memo / .nopool); one line with the measured value; the player
   text "restart retries FG" needs .early on the disk.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, a
    e = src.find(b, s)
    assert e > s, b
    return src[s:e]


def check_sources() -> None:
    pl = MAIN[MAIN.find("plugin_load(s32 argc, const char *argv[])"):]
    meas = pl.find("int32_t ss_dm_rc = dm_avail_query(0, (long)sceKernelGetDirectMemorySize(), 0x200000u, NULL, "
                   "&g_ss_load_free_2m);")
    assert 0 < meas < pl.find("ss_boot_step(g_ss_enabled, memo, g_ss_prev_fail)"), "measured before the memo step"
    assert meas < pl.find("if (want) ss_take_reserve();"), "measured before the reserve"
    assert "g_ss_load_measured = ss_load_measured(ss_dm_rc);" in pl[meas:meas + 200], "measured only if it answered"
    assert "g_ss_load_measured = 1;" not in MAIN
    dh = (ROOT / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8").replace("\r\n", "\n")
    sig = "static int32_t dm_avail_query(long s, long e, size_t align, off_t *start_out, size_t *size_out)\n{"
    q = between(dh, sig, "\n}\n")
    assert "if (size_out) *size_out = r == 0 ? size : 0;" in q and "return r;" in q
    orf = between(MAIN, "static int ss_on_refuse(const char *why)", "\n}\n")
    hp = orf.find("if (st == SS_WRITE_EARLY && ss_early_hopeless(g_ss_load_measured, g_ss_load_free_2m)) {")
    assert 0 < hp < orf.find("ss_memo_write(line);"), "checked before .early is written"
    blk = orf[hp:orf.find("if (st == SS_DROP)")]
    assert "return g_ss_refused;" in blk and "g_ss_refused = 0;" in orf[:hp], "returns 0: classic memo / .nopool"
    assert blk.count("STAGE(") == 1 and "free DirectMemory at plugin_load was 2M 0x%zx" in blk, "one line, the value"
    assert "ss_memo_write" not in blk and "g_ss_refused = 1" not in blk
    # the callers: 0 from ss_on_refuse = classic memo / .nopool as before
    ld = between(MAIN, "static void ladder_memo_classic_step4(const char *why)", "\n}\n")
    assert 0 < ld.find("if (ss_on_refuse(") < ld.find("classic_memo_write(g_cv_fail_tag, fmt);")
    rf = between(MAIN, "static void safe_refuse(const char *why)", "\n}\n")
    assert "!ss_early) {" in rf
    # "the player is told a restart retries FG" only with .early on the disk, written by this refusal
    assert "int learned = (g_ss_refused == 1) && ss_memo_read() &&" in MAIN


C_MAIN = r"""
#include <stdio.h>
#include <stddef.h>
#include <stdint.h>
#define CHECK(x) do { if (!(x)) { printf("FAILED line %d: %s\n", __LINE__, #x); return 1; } } while (0)
%DEFS%
/* ss_on_refuse's decision: 2 = .early written, 1 = classic memo + .nopool (callers), 0 = nothing learned */
static int refuse(int memo_boot, int scan_short, int lowmem, int measured, size_t free2m)
{
    int st = ss_refuse_step(1, 1, memo_boot, scan_short, lowmem);
    if (st == SS_WRITE_EARLY && ss_early_hopeless(measured, free2m)) return 1;
    if (st == SS_WRITE_EARLY) return 2;
    return 1;
}
int main(void)
{
    CHECK(SS_RESERVE == 0x800000u);
    CHECK(ss_early_hopeless(1, 0x0) == 1);                   /* CUSA35016 / CUSA07211: free 2M 0x0 at plugin_load */
    CHECK(ss_early_hopeless(1, SS_RESERVE - 0x200000) == 1);
    CHECK(ss_early_hopeless(1, SS_RESERVE) == 0);            /* exactly the reserve: try it, as before */
    CHECK(ss_early_hopeless(1, 0xab600000) == 0);            /* CUSA40994: the reserve was taken */
    CHECK(ss_early_hopeless(0, 0x0) == 0);                   /* not measured: as before */
    CHECK(refuse(0, 1, 1, 1, 0x0) == 1);                     /* field case: classic memo at once, no .early */
    CHECK(refuse(0, 1, 1, 1, 0x2b400000) == 2);              /* enough DirectMemory: .early as before */
    CHECK(refuse(0, 1, 1, 0, 0x0) == 2);
    CHECK(refuse(1, 1, 1, 1, 0x0) == 1);                     /* the reserved start refused again: SS_DROP as before */
    CHECK(refuse(0, 0, 1, 1, 0x0) == 1);                     /* not a scanout shortfall: as before */
    CHECK(ss_load_measured(0) == 1);                         /* the query answered with a size */
    CHECK(ss_load_measured((int32_t)0x8002000cu) == 1);      /* ENOMEM: no free 2 MB range, 0 bytes is real */
    CHECK(ss_load_measured((int32_t)0x80020016u) == 0);      /* EINVAL: a failed query is not "no memory" */
    CHECK(ss_load_measured(-1) == 0);
    CHECK(refuse(0, 1, 1, ss_load_measured((int32_t)0x80020016u), 0x0) == 2);   /* failed query: .early as before */
    printf("OK\n");
    return 0;
}
"""


def san_env(cc: str) -> dict[str, str]:
    """Windows clang links the ASan runtime as a DLL beside clang, not on PATH: put its folder first."""
    env = os.environ.copy()
    if sys.platform == "win32":
        r = subprocess.run([cc, "-print-file-name=clang_rt.asan_dynamic-x86_64.dll"], capture_output=True, text=True)
        dll = pathlib.Path(r.stdout.strip())
        if r.returncode == 0 and dll.is_absolute() and dll.exists():
            env["PATH"] = str(dll.parent) + os.pathsep + env.get("PATH", "")
    return env


def run_c() -> None:
    cc = next((shutil.which(c) for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if not cc:
        print("test_ss_early_hopeless: no host C compiler, function check skipped")
        return
    defs = "\n".join([
        between(MAIN, "#define SS_RESERVE ", "\n"),
        between(MAIN, "enum { SS_NONE = 0,", "\n"),
        between(MAIN, "static int ss_refuse_step(", "\n}\n") + "\n}",
        between(MAIN, "static int ss_early_hopeless(", "\n"),
        between(MAIN, "static int ss_load_measured(", "\n"),
    ])
    with tempfile.TemporaryDirectory() as d:
        src = pathlib.Path(d) / "t.c"
        exe = pathlib.Path(d) / "t"
        src.write_text(C_MAIN.replace("%DEFS%", defs), encoding="utf-8")
        subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-o", str(exe),
                        str(src)], check=True)
        out = subprocess.run([str(exe)], capture_output=True, text=True, env=san_env(cc))
        assert out.returncode == 0 and out.stdout.strip() == "OK", out.stdout + out.stderr


def main() -> int:
    check_sources()
    run_c()
    print("test_ss_early_hopeless: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
