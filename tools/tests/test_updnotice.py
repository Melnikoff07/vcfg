#!/usr/bin/env python3
"""updnotice (classic/source/updnotice.h): the plugin's once-a-day "VCFG update may be available" hint.

The whole header (pure core AND the IO-thread part) is compiled on the host; the raw syscalls (socket / connect /
poll / send / recv / gettimeofday), sceKernelOpen/Read/Write and the clock are shims driven by a scripted server:
  A. gates: kill switch /data/bb_probe/upd_check "0"/"off" (default on), dev marker dev_plugins, launcher file
     upd_notice.ini missing / malformed / check=0, not before 3 min of play, once per 24 h (state written before the
     request, also when the request fails), at most one attempt per session;
  B. the request: fixed text only (GET <path>/manifest.json, Host, User-Agent: VCFG, Connection: close) - no ids;
  C. answers: good -> one notice per seq; seq not newer / already shown -> none; malformed HTTP / JSON, oversized,
     chunked, encoded, connect timeout, refused, slow (incomplete within 2 s) -> no notice, one log line, no retry;
  D. static: un_io_tick is called only from main.c io_thread; VN_UPD text starts with "VCFG: ".
"""
from __future__ import annotations

import ctypes
import json
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(CFG["llvm_bin"])
SRC = ROOT / "classic" / "source"
OUT = ROOT / "build" / "tests" / "updnotice"

SHIM = r'''
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdarg.h>
#define X __declspec(dllexport)
static char g_dir[260];
#define UN_DIR g_dir
static uint64_t g_t, g_unix;
uint64_t sceKernelGetProcessTime(void) { return g_t; }
static char g_log[4096]; static int g_nlog;
static void lg(const char *fmt, ...) { va_list ap; va_start(ap, fmt); size_t n = strlen(g_log);
    vsnprintf(g_log + n, sizeof(g_log) - n, fmt, ap); va_end(ap); g_nlog++; }
enum { VN_UPD = 99 };
static char g_note[160]; static int g_nnote;
static void vn_event_s(uint32_t k, const char *s) { (void)k; g_nnote++; snprintf(g_note, sizeof(g_note), "%s", s); }
/* files */
static FILE *g_fd[8];
int sceKernelOpen(const char *p, int fl, int mode)
{
    (void)mode;
    for (int i = 3; i < 8; i++) {
        if (!g_fd[i]) { g_fd[i] = fopen(p, fl == 0 ? "rb" : "wb"); return g_fd[i] ? i : -2; }
    }
    return -24;
}
long sceKernelRead(int fd, void *b, size_t n) { return (long)fread(b, 1, n, g_fd[fd]); }
long sceKernelWrite(int fd, const void *b, size_t n) { return (long)fwrite(b, 1, n, g_fd[fd]); }
int sceKernelClose(int fd) { fclose(g_fd[fd]); g_fd[fd] = 0; return 0; }
/* scripted server */
static int g_mode;              /* 0 connects, 1 connect times out, 2 refused */
static char g_resp[40000]; static size_t g_rlen, g_rpos;
static size_t g_chunk = 1 << 20; static uint64_t g_delay_us; static int g_hold;  /* hold: never closes */
static char g_sent[1024]; static size_t g_nsent; static int g_nsock;
#define UN_SYSARG long long   /* Windows long is 32-bit: pointers go through as 64-bit */
static long long ph_syscall6(long long n, long long a1, long long a2, long long a3, long long a4, long long a5, long long a6, int *err)
{
    (void)a4; (void)a5; (void)a6; *err = 0;
    switch (n) {
    case 97: g_nsock++; return 7;
    case 105: case 6: case 118: return 0;
    case 92: return 0;
    case 98: if (g_mode == 2) { *err = 61; return -1; } *err = 36; return -1;
    case 209: {
        struct { int fd; short events, revents; } *p = (void *)(uintptr_t)a1;
        uint64_t ms = (uint64_t)a3;
        if (p->events == 4) { if (g_mode == 1) { g_t += ms * 1000ull; return 0; } return 1; }
        if (g_rpos < g_rlen) { if (g_delay_us > ms * 1000ull) { g_t += ms * 1000ull; return 0; } g_t += g_delay_us; return 1; }
        if (g_hold) { g_t += ms * 1000ull; return 0; }
        return 1; }
    case 133: { size_t k = (size_t)a3; if (g_nsent + k < sizeof(g_sent)) { memcpy(g_sent + g_nsent, (void *)(uintptr_t)a2, k); g_nsent += k; } return (long)k; }
    case 29: { size_t k = g_rlen - g_rpos; if (k > g_chunk) k = g_chunk; if (k > (size_t)a3) k = (size_t)a3;
        memcpy((void *)(uintptr_t)a2, g_resp + g_rpos, k); g_rpos += k; return (long)k; }
    case 116: { int64_t *tv = (void *)(uintptr_t)a1; tv[0] = (int64_t)g_unix; tv[1] = 0; return 0; }
    }
    *err = 78; return -1;
}
#include "updnotice.h"
X void t_reset(const char *dir, uint64_t unix_now) { snprintf(g_dir, sizeof(g_dir), "%s", dir); g_unix = unix_now;
    g_t = 0; g_log[0] = 0; g_nlog = 0; g_nnote = 0; g_note[0] = 0; g_mode = 0; g_rlen = g_rpos = 0; g_chunk = 1 << 20;
    g_delay_us = 0; g_hold = 0; g_nsent = 0; g_sent[0] = 0; g_nsock = 0; g_un_done = 0; }
X void t_server(int mode, const char *resp, size_t n, size_t chunk, uint64_t delay_us, int hold) {
    g_mode = mode; memcpy(g_resp, resp, n); g_rlen = n; g_chunk = chunk ? chunk : (1 << 20); g_delay_us = delay_us; g_hold = hold; }
X void t_tick(uint64_t run_us) { g_t = run_us; un_io_tick(run_us); }
X int t_nnote(void) { return g_nnote; }
X const char *t_note(void) { return g_note; }
X const char *t_log(void) { return g_log; }
X int t_nsock(void) { return g_nsock; }
X const char *t_sent(void) { g_sent[g_nsent] = 0; return g_sent; }
X uint64_t t_elapsed(void) { return g_t; }
X int t_flag_off(const char *t) { return un_flag_off(t, strlen(t)); }
X int t_manifest(const char *b, size_t n, uint64_t *seq) { char v[32]; return un_parse_manifest(b, n, seq, v, sizeof(v)); }
'''

FAILS: list[str] = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{'' if cond else ': ' + str(detail)}")
    if not cond:
        FAILS.append(name)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "shim.c").write_text(SHIM, encoding="utf-8")
    dll = OUT / "updnotice.dll"
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-shared", "-O1", "-Wall", "-Wextra",
                    "-Werror", "-Wno-unused-function", "-D_CRT_SECURE_NO_WARNINGS", f"-I{SRC}", str(OUT / "shim.c"),
                    "-o", str(dll)], check=True)
    L = ctypes.CDLL(str(dll))
    L.t_reset.argtypes = [ctypes.c_char_p, ctypes.c_uint64]
    L.t_server.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint64, ctypes.c_int]
    L.t_tick.argtypes = [ctypes.c_uint64]
    for f in ("t_note", "t_log", "t_sent"):
        getattr(L, f).restype = ctypes.c_char_p
    L.t_elapsed.restype = ctypes.c_uint64
    L.t_flag_off.argtypes = [ctypes.c_char_p]
    L.t_manifest.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint64)]

    T0 = 1795800000
    RUN = 200_000_000  # 200 s of play
    td = pathlib.Path(tempfile.mkdtemp(prefix="updnotice_"))

    def man(seq, ver="2.37-beta18", extra=""):
        return (f'{{\n  "schema": "vcfg-update-v1",\n  "channel": "beta",\n  "version": "{ver}",\n  "seq": {seq},{extra}\n'
                f'  "min_launcher_build": 1795000000,\n  "files": []\n}}\n').encode()

    def http(body, head=None):
        h = head if head is not None else f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        return h.encode() + body

    def env(name, ini="seq=1795700000\nhost=62.60.230.108\nport=80\npath=/vcfg/beta\ncheck=1\n", flag=None, dev=False,
            state=None):
        d = td / name
        d.mkdir()
        if ini is not None:
            (d / "upd_notice.ini").write_text(ini)
        if flag is not None:
            (d / "upd_check").write_text(flag)
        if dev:
            (d / "dev_plugins").write_text("x")
        if state is not None:
            (d / "upd_check.state").write_text(state)
        return d

    def run(d, resp=b"", mode=0, chunk=0, delay=0, hold=0, now=T0, run_us=RUN):
        L.t_reset(str(d).encode(), now)
        L.t_server(mode, resp, len(resp), chunk, delay, hold)
        L.t_tick(run_us)
        return L.t_nnote(), L.t_nsock(), L.t_log().decode()

    good = http(man(1795800001))
    # A. gates
    d = env("good")
    n, s, log = run(d, good)
    check("good answer, newer seq -> one notice", n == 1 and s == 1 and L.t_note() == b"2.37-beta18", (n, s, log))
    st = (d / "upd_check.state").read_text()
    check("state remembers the time and the shown seq", f"last={T0}" in st and "shown=1795800001" in st, st)
    L.t_tick(RUN + 10_000_000)
    check("at most one attempt per session", L.t_nsock() == 1 and L.t_nnote() == 1)
    n, s, log = run(d, good, now=T0 + 3600)
    check("once per 24 h: no request 1 h later", s == 0 and "24 h" in log, log)
    n, s, log = run(d, good, now=T0 + 86400)
    check("a day later: request again, same seq -> no second notice", s == 1 and n == 0, (n, s, log))
    n, s, log = run(d, http(man(1795900000, "2.37-beta19")), now=T0 + 2 * 86400)
    check("a newer seq later -> its notice", n == 1 and L.t_note() == b"2.37-beta19", (n, s, log))
    n, s, log = run(env("future", state=f"last={T0 + 30 * 86400}\nshown=0\n"), good)
    check("a last time far in the future (clock reset) does not block for ever", s == 1 and n == 1, (n, s, log))
    for flag in ("0", " off\n", "OFF"):
        n, s, log = run(env(f"kill_{len(flag)}_{flag.strip()}", flag=flag), good)
        check(f"kill switch upd_check={flag!r} -> no request", s == 0 and n == 0 and "upd_check 0" in log, log)
    check("kill switch default: no file / '1' = on", L.t_flag_off(b"1") == 0 and L.t_flag_off(b"") == 0)
    n, s, log = run(env("dev", dev=True), good)
    check("dev marker dev_plugins -> no request", s == 0 and n == 0 and "dev_plugins" in log, log)
    for label, ini in (("missing", None), ("check=0", "seq=1\nhost=62.60.230.108\nport=80\npath=/vcfg/beta\ncheck=0\n"),
                       ("DNS name", "seq=1\nhost=update.example\nport=80\npath=/vcfg/beta\ncheck=1\n"),
                       ("path ..", "seq=1\nhost=62.60.230.108\nport=80\npath=/vcfg/../x\ncheck=1\n"),
                       ("no seq", "host=62.60.230.108\nport=80\npath=/vcfg/beta\ncheck=1\n")):
        n, s, log = run(env(f"cfg_{label.replace(' ', '_').replace('=', '').replace('.', '')}", ini=ini), good)
        check(f"launcher settings {label} -> no request", s == 0 and n == 0, log)
    d = env("boot")
    n, s, log = run(d, good, run_us=60_000_000)
    check("not during boot (60 s of play) -> nothing, not even the state", s == 0 and not (d / "upd_check.state").exists())
    # B. request
    run(env("req"), good)
    sent = L.t_sent()
    check("request is fixed text only (no console / title ids)",
          sent == b"GET /vcfg/beta/manifest.json HTTP/1.1\r\nHost: 62.60.230.108\r\nUser-Agent: VCFG\r\nConnection: close\r\n\r\n",
          sent)
    # C. answers
    n, s, log = run(env("older"), http(man(1795600000)))
    check("seq not newer than installed -> no notice", n == 0 and "no notice" in log, log)
    bad = {
        "HTTP 302": http(man(1795800001), "HTTP/1.1 302 Found\r\nLocation: /x\r\nContent-Length: 0\r\n\r\n")[:60],
        "chunked": http(b"5\r\nhello\r\n0\r\n\r\n", "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"),
        "gzip": http(man(1795800001), f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {len(man(1795800001))}\r\n\r\n"),
        "no length": http(man(1795800001), "HTTP/1.1 200 OK\r\n\r\n"),
        "two lengths": http(man(1795800001), f"HTTP/1.1 200 OK\r\nContent-Length: {len(man(1795800001))}\r\nContent-Length: 5\r\n\r\n"),
        "truncated body": http(man(1795800001))[:-10],
        "oversized": http(man(1795800001, extra=' "pad": "' + "x" * 17000 + '",')),
        "seq twice": http(man(1795800001, extra=' "seq": 1795800002,')),
        "seq not a number": http(man(1795800001).replace(b"1795800001", b'"1795800001"')),
        "seq 21 digits": http(man(1795800001).replace(b"1795800001", b"123456789012345678901")),
        "version bad char": http(man(1795800001, ver="2.37 beta18")),
        "version 32 chars": http(man(1795800001, ver="v" * 32)),
        "NUL in body": http(man(1795800001).replace(b"files", b"fi\x00es")),
        "garbage": b"\x00\xff garbage",
    }
    for label, resp in bad.items():
        n, s, log = run(env("bad_" + label.replace(" ", "_")), resp)
        check(f"malformed answer ({label}) -> no notice, one 'check failed' line", n == 0 and "check failed" in log, log)
    n, s, log = run(env("refused"), mode=2)
    check("connection refused -> silent, one line", n == 0 and "check failed" in log, log)
    n, s, log = run(env("conn_to"), good, mode=1)
    el = L.t_elapsed() - RUN
    check("connect timeout <= 2 s", n == 0 and "connect timeout" in log and el <= 2_100_000, (log, el))
    n, s, log = run(env("slow"), good, chunk=40, delay=400_000)   # 40 bytes every 0.4 s
    el = L.t_elapsed() - RUN
    check("slow answer: gives up after <= 2 s of reading", n == 0 and "read timeout" in log and el <= 2_200_000, (log, el))
    n, s, log = run(env("hold"), good, hold=1)
    check("keep-alive server that never closes: the answer is complete by Content-Length -> used",
          n == 1, log)
    n, s, log = run(env("hold_part"), good[:-5], hold=1)
    check("never closes and the body is short: read timeout <= 2 s, no notice", n == 0 and "read timeout" in log, log)
    d = env("failed_waits")
    run(d, mode=2)
    n, s, log = run(d, good, now=T0 + 600)
    check("a failed request also waits a day", s == 0 and n == 0, log)
    seq = ctypes.c_uint64()
    check("manifest parse: good", L.t_manifest(man(42), len(man(42)), ctypes.byref(seq)) == 1 and seq.value == 42)
    # D. static
    main_c = (SRC / "main.c").read_text(encoding="utf-8", errors="replace")
    calls = [ln for ln in main_c.splitlines() if "un_io_tick(" in ln]
    io_start = main_c.index("static void *io_thread(void *arg)")
    io_end = main_c.index("\nstatic ", io_start + 10)
    check("un_io_tick is called once, inside io_thread only",
          len(calls) == 1 and io_start < main_c.index("un_io_tick(io_now)") < io_end, calls)
    vn_c = (SRC / "vnotify.c").read_text(encoding="utf-8")
    check("VN_UPD text: 'VCFG: update may be available (...) - open the launcher', said once per session",
          '"VCFG: update may be available (%s) - open the launcher"' in vn_c and "k == VN_UPD ||" in vn_c)
    print(f"test_updnotice: {'OK' if not FAILS else str(len(FAILS)) + ' FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
