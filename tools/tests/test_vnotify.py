#!/usr/bin/env python3
"""work-notify: on-screen notifications (classic/source/vnotify.c, compiled on the host with VN_HOST).

A. queue: a message queued on any thread is sent by vn_io_tick only, at most one per VN_GAP_US (3 s); duplicates of the
   last sent / of a queued one are dropped; a full queue drops (counted); VN_CAND at most every 15 s; once-kinds once.
B. texts: every kind formats to "VCFG: ..." in valid UTF-8, <= 80 characters, < VN_LEN bytes; long input is cut on a
   character boundary; the inert reasons map to the plain-word kinds (LOWMEM / FORMAT / HDR / 60FPS / RES / other).
C. flag /data/bb_probe/notify "off" (any case): nothing is sent; no file / other text: on.
D. static: the system call (NotifyStatic / sceKernelSendNotificationRequest) is reached only from vnotify.c vn_io_tick,
   called only from main.c io_thread; gv.c only queues (vn_event); NotifyStatic copies bounded (no strcpy / vsprintf).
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
OUT = ROOT / "build" / "tests" / "vnotify"

MAIN = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#define VN_HOST 1
#include "vnotify.c"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uint64_t now_us = 1000000;
uint64_t vn_now(void) { return now_us; }
static char sent[32][VN_LEN]; static int nsent = 0;
void vn_host_send(const char *t) { ASSERT(nsent < 32); strcpy(sent[nsent++], t); }
static const char *flag = 0;
int vn_host_flag(char *b, int cap) { if (!flag) return -1; int n = (int)strlen(flag); if (n > cap - 1) n = cap - 1; memcpy(b, flag, n); return n; }
static int valid_utf8(const char *s)
{
    const unsigned char *p = (const unsigned char *)s;
    while (*p) {
        int n = *p < 0x80 ? 1 : (*p & 0xE0) == 0xC0 ? 2 : (*p & 0xF0) == 0xE0 ? 3 : (*p & 0xF8) == 0xF0 ? 4 : 0;
        if (!n) return 0;
        for (int k = 1; k < n; k++) if ((p[k] & 0xC0) != 0x80) return 0;
        p += n;
    }
    return 1;
}
static int tick(void) { char m[VN_LEN]; return vn_io_tick(now_us, m, sizeof(m)); }
int main(void)
{
    /* A: queue + rate limit (plugin path) */
    vn_event(VN_SEARCH, 0, 0);
    vn_event(VN_SEARCH, 0, 0);                  /* once-kind: dropped */
    vn_event(VN_CAND, 960, 540);
    vn_event(VN_CAND, 1920, 1080);              /* within 15 s: dropped */
    vn_event(VN_TRUST, 0, 0);
    ASSERT(g_vn.head - g_vn.tail == 3);
    ASSERT(tick() == 1 && nsent == 1);
    ASSERT(tick() == 0);                        /* < 3 s */
    now_us += 2999999; ASSERT(tick() == 0);
    now_us += 1; ASSERT(tick() == 1 && nsent == 2);
    now_us += 3000000; ASSERT(tick() == 1 && nsent == 3);
    now_us += 3000000; ASSERT(tick() == 0);     /* empty */
    ASSERT(strstr(sent[0], "searching for motion vectors") && strstr(sent[1], "960x540") && strstr(sent[2], "FOUND vectors"));
    vn_event(VN_TRUST, 0, 0);                   /* the same text as the last sent: dropped */
    ASSERT(g_vn.head == g_vn.tail);
    now_us += 15000000; vn_event(VN_CAND, 1920, 1080);   /* 15 s later: allowed */
    ASSERT(g_vn.head - g_vn.tail == 1);
    ASSERT(tick() == 1 && strstr(sent[nsent - 1], "1920x1080"));
    printf("A1 one message per 3 s from vn_io_tick; once-kinds once; candidate at most every 15 s; duplicates dropped\n");
    /* full queue */
    uint32_t lost0 = g_vn.lost;
    for (int i = 0; i < 12; i++) { char t[40]; snprintf(t, sizeof(t), "VCFG: m%d", i); vn_q_push(&g_vn, VN_CONF, t, now_us, 0, 0); }
    ASSERT(g_vn.head - g_vn.tail == VN_N && g_vn.lost - lost0 == 12 - VN_N);
    /* contended lock: the producer does not wait, drops */
    g_vn.lock = 1; ASSERT(vn_q_push(&g_vn, VN_CONF, "VCFG: x", now_us, 0, 0) == 0); g_vn.lock = 0;
    int n0 = nsent;
    for (int i = 0; i < VN_N; i++) { now_us += 3000000; ASSERT(tick() == 1); }
    ASSERT(nsent - n0 == VN_N && strcmp(sent[n0], "VCFG: m0") == 0);
    printf("A2 full queue drops (%u lost), a held lock is not waited for, the queue drains in order\n", g_vn.lost - lost0);

    /* B: texts */
    for (uint32_t k = 0; k < VN_KINDS; k++) {
        char t[VN_LEN];
        size_t n = vn_format(t, sizeof(t), k, 1920, 1080, "SAFE SOMETHING VERY LONG REASON TEXT THAT GOES ON AND ON AND ON");
        ASSERT(n > 6 && n < VN_LEN && strncmp(t, "VCFG: ", 6) == 0 && valid_utf8(t) && vn_utf8_chars(t) <= 80);
        printf("   kind %2u (%2u chars, %3u bytes): %s\n", k, vn_utf8_chars(t), (unsigned)n, t);
    }
    {   /* cut on a character boundary */
        char big[600], o[VN_LEN]; big[0] = 0;
        for (int i = 0; i < 100; i++) strcat(big, "ж");
        size_t n = vn_copy_utf8(o, sizeof(o), big);
        ASSERT(valid_utf8(o) && n % 2 == 0 && vn_utf8_chars(o) <= 80);
        n = vn_copy_utf8(o, 8, big);
        ASSERT(n == 6 && valid_utf8(o));
    }
    ASSERT(vn_inert_kind("") == -1);
    ASSERT(vn_inert_kind("INERT: SAFE CANVAS LOWMEM") == VN_INERT_LOWMEM);
    ASSERT(vn_inert_kind("INERT: SAFE CANVAS FORMAT") == VN_INERT_FORMAT);
    ASSERT(vn_inert_kind("INERT: HDR/FMT 0x88060000") == VN_INERT_FORMAT);
    ASSERT(vn_inert_kind("60FPS NATIVE (FG OFF)") == VN_INERT_60);
    ASSERT(vn_inert_kind("INERT: RES 1280x720") == VN_INERT_RES);
    ASSERT(vn_inert_kind("INERT: NO GNM FLIP") == VN_INERT_OTHER);
    {
        char lt[VN_LEN];
        vn_format(lt, sizeof(lt), VN_LADDER_CLASSIC, 172, 0x80000000u, "CANVAS LOWMEM");
        ASSERT(strstr(lt, "17.2 MB") && strstr(lt, "classic next launch") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_CLASSIC, 0, 0x88740000u, "CANVAS HDR PQ");
        ASSERT(strstr(lt, "HDR PQ") && strstr(lt, "0x88740000") && strstr(lt, "classic next launch") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_CLASSIC, 0, 0x80000000u, "CANVAS NEO");
        ASSERT(strstr(lt, "PS4 Pro") && strstr(lt, "classic next launch") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_CLASSIC, 3840, 2160, "CANVAS RES");
        ASSERT(strstr(lt, "3840x2160") && strstr(lt, "classic next launch") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_CLASSIC, 0, 0x80000000u, "PLUGIN_LOAD");
        ASSERT(strstr(lt, "classic 2.36") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_CLASSIC, 1, 0x80000000u, "PLUGIN_LOAD");
        ASSERT(strstr(lt, "classic 2.36") && strstr(lt, "saved from last run") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_SCAN_ONLY, 0, 0, "CANVAS LOWMEM");
        ASSERT(strstr(lt, "low memory") && strstr(lt, "scanning vectors") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_SCAN_ONLY, 190, 0x88000000u, "CANVAS LOWMEM");
        ASSERT(strstr(lt, "19.0 MB") && strstr(lt, "scanning vectors") && vn_utf8_chars(lt) <= 80);
        /* the launch wrote scanout-<title>.early: the player is told what to do, not what the plugin does */
        vn_format(lt, sizeof(lt), VN_LADDER_SCAN_ONLY, 271, 0x80000000u, "CANVAS LOWMEM RESTART");
        ASSERT(strstr(lt, "restart the game") && !strstr(lt, "scanning vectors") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_SCAN_ONLY, 0, 0x88740000u, "CANVAS HDR PQ");
        ASSERT(strstr(lt, "HDR PQ") && strstr(lt, "0x88740000") && strstr(lt, "scanning vectors") && vn_utf8_chars(lt) <= 80);
        vn_format(lt, sizeof(lt), VN_LADDER_CV_POOL, 10, 0, 0);
        ASSERT(strstr(lt, "10-bit") && strstr(lt, "pool"));
        vn_format(lt, sizeof(lt), VN_LADDER_CV_10BIT, 0, 0, 0);
        ASSERT(strstr(lt, "0x88000000") && vn_utf8_chars(lt) <= 80);
        ASSERT(vn_once(VN_LADDER_CV_GAME) && vn_once(VN_LADDER_CLASSIC) && vn_once(VN_LADDER_SCAN_ONLY));
    }
    printf("B every text 'VCFG: ...', valid UTF-8, <= 80 characters; cut on a character boundary; inert reasons mapped\n");

    /* C: flag off */
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_state = 0; flag = "OFF\n";
    vn_event(VN_CONF, 0, 0);
    now_us += 10000000; n0 = nsent;
    ASSERT(tick() == 0 && nsent == n0 && !vn_enabled());
    vn_event(VN_LOST, 0, 0);
    ASSERT(g_vn.head - g_vn.tail <= 1);
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_state = 0; flag = "on";
    vn_event(VN_CONF, 0, 0); now_us += 10000000;
    ASSERT(tick() == 1 && vn_enabled());
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_state = 0; flag = 0;
    vn_event(VN_CONF, 0, 0); now_us += 10000000;
    ASSERT(tick() == 1);
    printf("C flag 'off' (any case): nothing sent; 'on' / no file: sent\n");

    /* E (betafix A): the FG gate. Search kinds wait for the frame-120 decision and are said only when FG is live */
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_state = 0; flag = 0; g_vn_fg = 0; g_vn_pend = 0;
    vn_fg_hold(); ASSERT(vn_fg_state() == 1);
    vn_event(VN_SEARCH, 0, 0); vn_event(VN_CAND, 960, 540);
    ASSERT(g_vn.head == g_vn.tail);                       /* held, not queued */
    vn_fg_decide(-1); ASSERT(vn_fg_state() == 1);         /* undecided: no-op */
    vn_event_full(VN_LADDER_NATIVE_60, 0, 0, 0);          /* ladder / inert kinds are not gated */
    ASSERT(g_vn.head - g_vn.tail == 1);
    vn_fg_decide(0); ASSERT(vn_fg_state() == 3 && g_vn.head - g_vn.tail == 1);
    vn_event(VN_SEARCH, 0, 0); ASSERT(g_vn.head - g_vn.tail == 1);   /* FG not live: dropped */
    now_us += 10000000; n0 = nsent; ASSERT(tick() == 1 && strstr(sent[n0], "already 60 fps"));
    now_us += 10000000; ASSERT(tick() == 0);
    printf("E1 native 60 / scan-only launch: 'searching for motion vectors' held, then dropped; ladder text sent\n");
    memset(&g_vn, 0, sizeof(g_vn)); g_vn_fg = 0; g_vn_pend = 0;
    vn_fg_hold(); vn_event(VN_SEARCH, 0, 0); vn_event(VN_CAND, 960, 540);
    vn_fg_decide(1); ASSERT(vn_fg_state() == 2 && g_vn.head - g_vn.tail == 2);
    now_us += 10000000; n0 = nsent; ASSERT(tick() == 1 && strstr(sent[n0], "searching for motion vectors"));
    now_us += 10000000; ASSERT(tick() == 1 && strstr(sent[n0 + 1], "960x540"));
    vn_event(VN_TRUST, 0, 0); ASSERT(g_vn.head - g_vn.tail == 1);    /* live: straight to the queue */
    vn_fg_decide(0); ASSERT(g_vn.head == g_vn.tail);                  /* FG went off: queued search news purged */
    printf("E2 FG live at the decision: held messages released in order; FG off later purges the queued ones\n");
    {   /* purge keeps the other kinds in order */
        memset(&g_vn, 0, sizeof(g_vn));
        vn_q_push(&g_vn, VN_CONF, "VCFG: a", 1, 0, 0); vn_q_push(&g_vn, VN_SEARCH, "VCFG: b", 1, 0, 0);
        vn_q_push(&g_vn, VN_LOST, "VCFG: c", 1, 0, 0);
        ASSERT(vn_q_purge(&g_vn, 1u << VN_SEARCH) == 1 && g_vn.head - g_vn.tail == 2);
        ASSERT(!strcmp(g_vn.msg[g_vn.tail % VN_N], "VCFG: a") && !strcmp(g_vn.msg[(g_vn.tail + 1) % VN_N], "VCFG: c"));
    }
    {   /* 'game memory tight' only from the memory check (b = g_mem_tight) */
        char lt[VN_LEN];
        vn_format(lt, sizeof(lt), VN_LADDER_CV_POOL, 0, 0, 0);
        ASSERT(!strstr(lt, "tight") && strstr(lt, "pool"));
        vn_format(lt, sizeof(lt), VN_LADDER_CV_POOL, 0, 1, 0);
        ASSERT(strstr(lt, "game memory tight") && strstr(lt, "pool"));
    }
    printf("E3 purge keeps order; 'game memory tight' only when the memory check said tight\n");
    return 0;
}
"""


def run() -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "vn.c"
    src.write_text(MAIN, encoding="utf-8")
    if USE_WIN_LLI:
        bc = OUT / "vn.bc"
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                        "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    else:
        exe = OUT / "vn"
        cc = shutil.which("clang") or shutil.which("cc")
        assert cc, "no host C compiler found"
        subprocess.run([cc, "-O0", "-fno-builtin", "-w", "-I", str(SRC), str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        print(out[-6000:])
        print(r.stderr.decode("utf-8", "replace")[-3000:])
        raise SystemExit(f"vnotify: exit {r.returncode}")
    return out


def part_d() -> None:
    main = (SRC / "main.c").read_text(encoding="utf-8")
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    vn = (SRC / "vnotify.c").read_text(encoding="utf-8")
    pc = (SRC / "plugin_common.c").read_text(encoding="utf-8")
    srcs = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in SRC.glob("*.[ch]")}
    callers = [n for n, t in srcs.items() if re.search(r"\bNotify(Static)?\(", t) and n not in ("plugin_common.c", "plugin_common.h")]
    assert callers == ["vnotify.c"], callers
    assert vn.count("NotifyStatic(") == 1 and "int vn_io_tick(" in vn
    calls = [n for n, t in srcs.items() if "vn_io_tick(" in t and n not in ("vnotify.c", "vnotify.h")]
    assert calls == ["main.c"], calls
    io = main[main.index("static void *io_thread(void *arg)"):]
    io = io[:io.index("\nstatic ", 10)]
    assert "vn_io_tick(" in io and main.count("vn_io_tick(") == 1
    assert "sceKernelSendNotificationRequest" not in gv and "vn_io_tick" not in gv and "vn_event(" in gv
    assert "strcpy(" not in pc and "vsprintf(" not in pc and "strncpy(Buffer.message" in pc
    for name in ("gv.c", "main.c", "pm4scan.c"):
        assert all(ord(ch) < 128 for ch in srcs[name]), f"{name}: non-ASCII (the texts belong in vnotify.c)"
    print("D the system call only from vnotify.c vn_io_tick <- main.c io_thread; gv.c only queues; NotifyStatic bounded")
    # F (betafix A): one source of truth in main.c
    assert main.count("vn_fg_decide(fg_live_now());") == 1 and io.index("vn_fg_decide(fg_live_now());") < io.index("vn_io_tick(")
    assert "vn_fg_hold();" in main and "g_fg_decided, 1, __ATOMIC_RELEASE" in main
    assert re.search(r"vn_event\(VN_LADDER_CV_POOL, [^;]*g_mem_tight", main), "pool text must carry the memory check"
    assert "g_memo_boots = classic_memo_boots(" in main and "has_memo = g_memo_boots ? classic_memo_read(" in main
    assert "if (g_ladder_wrote_memo && g_memo_boots)" in main, "'classic next launch' only when the next launch reads the memo"
    print("F main.c: FG gate fed by fg_live_now in io_thread; pool text from g_mem_tight; memo forecast = plugin_load rule")


def main() -> None:
    print(run(), end="")
    part_d()
    print("test_vnotify: OK")


if __name__ == "__main__":
    main()
