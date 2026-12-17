#!/usr/bin/env python3
"""Manual bug report title: the selected list row, or the game that ran last when that start is newer (beta19 K9).

Field evidence: reports/CUSA01780/20261212_193909_manual_92FBBC.txt was filed under the selected row CUSA01780 (no
trace or boot file of its own), its plugin log names `title CUSA03946`. list_traces() sorts by title ID, so tf[0] is
not the last game: newest_trace_title() picks the trace-/boot-<TITLE>.txt (not .prev) with the latest mtime.
report_title() (the real functions, compiled for the host) keeps the selected row unless that newest start is newer
than the row's own trace-/boot- file and at most REPORT_LAST_RUN_SECS (6 h) old; no row and no recent start: "GLOBAL".
The report header names both ids (selected:, last_run:) and the one it is filed under.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, a
    e = src.find(b, s)
    assert e > s, b
    return src[s:e]


def check_sources() -> None:
    up = between(MAIN, "if (a->net_telemetry && a->telemetry_host[0]) {", "net_send_report(")
    assert "newest_trace_title(" not in up, "the title is chosen once, at the top of do_report"
    rep = between(MAIN, "static void do_report(App *a)", "\n}\n")
    i_list = rep.find("list_traces(tf, 128, &terr)")
    i_new = rep.find("newest_trace_title(tf, nt, last, sizeof(last))")
    i_tid = rep.find("report_title(sel, sel_mt, last, last_mt, (int64_t)now)")
    i_hdr = rep.find('"selected: %s (last start file %lld)\\nlast_run: %s (last start file %lld)\\nfiled under: %s\\n"')
    assert 0 <= i_list < i_new < i_tid < i_hdr, (i_list, i_new, i_tid, i_hdr)
    assert "title_start_mtime(sel)" in rep
    assert '"manual", a->console_id' in rep and "net_send_report(a->telemetry_host, a->telemetry_port, tid," in rep
    assert "#define REPORT_LAST_RUN_SECS (6 * 3600)" in MAIN


C_MAIN = r"""
#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include <sys/stat.h>
#include <sys/types.h>
#define CHECK(x) do { if (!(x)) { printf("FAILED line %d: %s\n", __LINE__, #x); return 1; } } while (0)
%TYPE%
%FN%
int main(int argc, char **argv)
{
    if (argc < 3) return 2;
    char o[12]; const char *mode = argv[1], *want = argv[2];
    TraceFile tf[8]; int nt = 0; memset(tf, 0, sizeof(tf));
    CHECK(newest_trace_title(tf, 0, o, sizeof(o)) == -1 && o[0] == 0);
    /* sorted by title like list_traces: CUSA01780 first, but CUSA03946 is the newest start */
    strcpy(tf[nt].id, "CUSA01780"); tf[nt++].prev = 0;
    strcpy(tf[nt].id, "CUSA03946"); tf[nt++].prev = 0;
    strcpy(tf[nt].id, "CUSA03946"); tf[nt++].prev = 1;
    strcpy(tf[nt].id, "CUSA09999"); tf[nt++].prev = 1;   /* only a .prev file, newest of all: never chosen */
    strcpy(tf[nt].id, "CUSA12555"); tf[nt++].prev = 0;   /* boot-only start (no trace file) */
    int64_t mt = newest_trace_title(tf, nt, o, sizeof(o));
    if (!strcmp(mode, "newest")) { CHECK(!strcmp(o, want)); CHECK(mt == title_start_mtime(o)); }
    else {   /* report <selected or -> <now>: the title do_report files under */
        if (argc < 5) return 2;
        const char *sel = strcmp(argv[3], "-") ? argv[3] : "";
        int64_t now = 0; sscanf(argv[4], "%lld", (long long *)&now);
        const char *t = report_title(sel, sel[0] ? title_start_mtime(sel) : -1, o, mt, now);
        if (strcmp(t, want)) { printf("got %s\n", t); return 1; }
    }
    printf("OK\n");
    return 0;
}
"""


def touch(d: pathlib.Path, name: str, t: int) -> None:
    p = d / name
    p.write_text("x", encoding="utf-8")
    os.utime(p, (t, t))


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
        print("test_launcher_report_title: no host C compiler, function check skipped")
        return
    typ = between(MAIN, "typedef struct { char id[12]; int prev; } TraceFile;", "\n") + "\n"
    fn = between(MAIN, "static int64_t title_start_mtime(", "\n// Last non-empty line of a text buffer") + "\n"
    with tempfile.TemporaryDirectory() as d:
        dp = pathlib.Path(d)
        cfg = dp / "bb_probe"
        cfg.mkdir()
        src = dp / "t.c"
        exe = dp / "t"
        src.write_text(C_MAIN.replace("%TYPE%", typ).replace("%FN%", fn), encoding="utf-8")
        # CFGDIR goes into a C string: forward slashes (backslashes of a Windows path are C escapes); the MSVC headers of a
        # Windows clang mark strcpy/sscanf deprecated, an error under -Werror
        win = ["-D_CRT_SECURE_NO_WARNINGS"] if sys.platform == "win32" else []
        subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", *win,
                        f'-DCFGDIR="{cfg.as_posix()}"', "-o", str(exe), str(src)], check=True)
        env = san_env(cc)

        def expect(*args: str) -> None:
            out = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, env=env)
            assert out.returncode == 0 and out.stdout.strip() == "OK", (args, out.stdout + out.stderr)

        base = 1_765_000_000
        h = 3600
        touch(cfg, "trace-CUSA03946.txt", base + 100)
        touch(cfg, "trace-CUSA03946.prev.txt", base + 50)
        touch(cfg, "trace-CUSA09999.prev.txt", base + 900)
        expect("newest", "CUSA03946")
        # The field case: selected row CUSA01780 has no file of its own, CUSA03946 ran minutes ago.
        expect("report", "CUSA03946", "CUSA01780", base + 600)
        # The same start weeks old: the selected row wins.
        expect("report", "CUSA01780", "CUSA01780", base + 100 + 21 * 24 * h)
        expect("report", "CUSA03946", "CUSA01780", base + 100 + 6 * h)          # window edge: still recent
        expect("report", "CUSA01780", "CUSA01780", base + 101 + 6 * h)
        expect("report", "CUSA03946", "-", base + 600)                         # no row selected
        expect("report", "GLOBAL", "-", base + 100 + 7 * h)                    # no row, no recent start
        expect("report", "CUSA03946", "CUSA01780", base - 200)                 # small clock step back
        expect("report", "CUSA01780", "CUSA01780", base - 400)
        # The selected row has its own start files: the newest start must be newer than them.
        touch(cfg, "trace-CUSA01780.txt", base)
        touch(cfg, "boot-CUSA01780.txt", base + 1)
        expect("newest", "CUSA03946")
        expect("report", "CUSA03946", "CUSA01780", base + 600)
        expect("report", "CUSA03946", "CUSA03946", base + 600)                  # selected = last run
        touch(cfg, "boot-CUSA12555.txt", base + 200)
        expect("newest", "CUSA12555")                                          # a boot-only start counts too
        touch(cfg, "trace-CUSA01780.txt", base + 300)
        expect("newest", "CUSA01780")
        expect("report", "CUSA01780", "CUSA03946", base + 600)                  # selected 03946 is older: last run
        expect("report", "CUSA01780", "CUSA01780", base + 600)
        touch(cfg, "boot-CUSA12555.txt", base + 300)                            # same second: the row is kept
        expect("report", "CUSA12555", "CUSA12555", base + 600)


def main() -> int:
    check_sources()
    run_c()
    print("test_launcher_report_title: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
