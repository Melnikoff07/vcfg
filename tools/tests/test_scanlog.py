#!/usr/bin/env python3
"""work-notify C: the persistent scan log (classic/source/scanlog.c, compiled on the host with SLOG_HOST).

A. queue: any thread puts (try-lock, never waits; contended / full = dropped and counted), the IO thread writes;
   lines wait in the queue until the title is known; a "lines lost" note says how many were dropped.
B. file: one "---- session" header, the previous session renamed to scan-<CUSA>.old.txt; the 2 MB cap ends the
   session's log with one "log cap reached" line; flag /data/bb_probe/scanlog "off": no file, nothing kept.
C. filter: scanner / vectors / notify / inert lines always; CANVAS / PASSES / NET pass / HOOK ms timing lines only in
   one burst per 10 s.
D. static: file I/O only in slog_io_tick, called only from main.c io_thread; gv.c / pm4scan.c only queue.
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CFG_PATH = ROOT / "config.json"
cfg = json.loads(CFG_PATH.read_text(encoding="utf-8")) if CFG_PATH.exists() else {}
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(cfg["llvm_bin"]) if "llvm_bin" in cfg else None
USE_WIN_LLI = sys.platform == "win32" and LLVM is not None and (LLVM / "clang.exe").exists()
OUT = ROOT / "build" / "tests" / "scanlog"

MAIN = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#define SLOG_HOST 1
#include "scanlog.c"
extern void exit(int);
extern void *malloc(size_t);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uint64_t now_us = 1000000;
uint64_t slog_now(void) { return now_us; }
static const char *flag = 0;
int slog_host_flag(char *b, int cap) { if (!flag) return -1; int n = (int)strlen(flag); if (n > cap - 1) n = cap - 1; memcpy(b, flag, n); return n; }
static char *file; static size_t fn = 0; static int opened = 0; static char opath[96], oold[104];
int slog_host_open(const char *path, const char *old) { opened++; strcpy(opath, path); strcpy(oold, old); fn = 0; return 3; }
int slog_host_write(int fd, const char *s, size_t n) { ASSERT(fd == 3); ASSERT(fn + n < (3u << 20)); memcpy(file + fn, s, n); fn += n; file[fn] = 0; return (int)n; }
static int count(const char *needle) { int c = 0; const char *p = file; while ((p = strstr(p, needle))) { c++; p++; } return c; }
int main(void)
{
    file = (char *)malloc(3u << 20); file[0] = 0;
    /* A: lines wait for the title */
    slog_put("GVP scan 1: early line");
    slog_io_tick("UNKNOWN", 0, now_us);
    ASSERT(opened == 0 && g_slq.head - g_slq.tail == 1);
    slog_io_tick("CUSA00411", "01.38", now_us);
    ASSERT(opened == 1 && !strcmp(opath, "/data/bb_probe/scan-CUSA00411.txt") && !strcmp(oold, "/data/bb_probe/scan-CUSA00411.old.txt"));
    ASSERT(strstr(file, "---- session: title CUSA00411 ver 01.38") == file && strstr(file, "GVP scan 1: early line\n"));
    /* contended / full: dropped, counted, reported */
    g_slq.lock = 1; slog_put("x"); g_slq.lock = 0;
    for (int i = 0; i < (int)SLOG_N + 5; i++) slog_printf("GVP line %d", i);
    slog_io_tick("CUSA00411", "01.38", now_us);
    ASSERT(strstr(file, "(6 lines lost") && count("GVP line ") == (int)SLOG_N);
    printf("A lines wait for the title; contended / full queue drops (6), the log says so\n");
    /* C: filter */
    uint64_t win = 0;
    ASSERT(slog_want("GVW scan 5", now_us, &win) && slog_want("\x01GVP x", now_us, &win) && slog_want("notify: VCFG", now_us, &win));
    ASSERT(slog_want("gvcache: seeded", now_us, &win) && slog_want("INERT: x", now_us, &win) && !slog_want("STAT gnm", now_us, &win));
    ASSERT(slog_want("LADDER step 1 (canvas_game): ok", now_us, &win));
    ASSERT(slog_want("NET pass: a", now_us, &win) && slog_want("CANVAS: b", now_us + 100000, &win));
    ASSERT(!slog_want("PASSES ms: c", now_us + 400000, &win) && !slog_want("NET pass: d", now_us + 9000000, &win));
    ASSERT(slog_want("\x01PASSES ms: e", now_us + 10000000, &win));
    fn = 0; file[0] = 0;
    slog_trace_line("GVP via the trace\n"); slog_trace_line("FTRACE x\n");
    slog_io_tick("CUSA00411", "01.38", now_us);
    ASSERT(strstr(file, "GVP via the trace") && !strstr(file, "FTRACE"));
    printf("C scanner / notify / inert lines always, timing lines in one burst per 10 s, others not\n");
    /* B: cap */
    char big[SLOG_LEN]; memset(big, 'a', sizeof(big) - 1); big[sizeof(big) - 1] = 0; memcpy(big, "GVP ", 4);
    for (int i = 0; i < 20000 && g_sl_state == 1; i++) { slog_put(big); if ((i & 31) == 31) slog_io_tick("CUSA00411", "01.38", now_us); }
    slog_io_tick("CUSA00411", "01.38", now_us);
    ASSERT(g_sl_state == 2 && strstr(file, "log cap reached") && g_sl_bytes <= SLOG_CAP);
    slog_put("GVP after the cap"); slog_io_tick("CUSA00411", "01.38", now_us);
    ASSERT(!strstr(file, "after the cap") && g_slq.head == g_slq.tail);
    printf("B cap %u KB: one 'log cap reached' line, nothing after it (bytes %u)\n", SLOG_CAP >> 10, g_sl_bytes);
    /* B: flag off */
    memset(&g_slq, 0, sizeof(g_slq)); g_sl_state = 0; g_sl_bytes = 0; opened = 0; flag = "Off";
    slog_put("GVP x"); slog_io_tick("CUSA00411", "01.38", now_us);
    ASSERT(opened == 0 && !slog_enabled());
    slog_put("GVP y"); slog_io_tick("CUSA00411", "01.38", now_us); ASSERT(g_slq.head == g_slq.tail && opened == 0);
    printf("B flag 'off': no file, nothing queued\n");
    return 0;
}
"""


def run() -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "sl.c"
    src.write_text(MAIN, encoding="utf-8")
    if USE_WIN_LLI:
        bc = OUT / "sl.bc"
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                        "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    else:
        exe = OUT / "sl"
        cc = shutil.which("clang") or shutil.which("cc")
        assert cc, "no host C compiler found"
        subprocess.run([cc, "-O0", "-fno-builtin", "-w", "-I", str(SRC), str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-6000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"scanlog: exit {r.returncode}")
    return r.stdout


def part_d() -> None:
    srcs = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in SRC.glob("*.[ch]")}
    calls = [n for n, t in srcs.items() if "slog_io_tick(" in t and n not in ("scanlog.c", "scanlog.h")]
    assert calls == ["main.c"], calls
    main = srcs["main.c"]
    io = main[main.index("static void *io_thread(void *arg)"):]
    io = io[:io.index("\nstatic ", 10)]
    assert "slog_io_tick(g_title_id, NULL, io_now);" in io and main.count("slog_io_tick(") == 1
    sl = srcs["scanlog.c"]
    put = sl[sl.index("int slog_q_put("):sl.index("int slog_q_get(")]
    assert "sceKernel" not in put and "while (" not in put
    for n in ("gv.c", "pm4scan.c"):
        assert not re.search(r"sceKernelWrite|sceKernelOpen\(.*scan-", srcs[n]), n
    print("D the file I/O only in slog_io_tick <- main.c io_thread; producers only copy into the queue")


def main() -> None:
    print(run(), end="")
    part_d()
    print("test_scanlog: OK")


if __name__ == "__main__":
    main()
