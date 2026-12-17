#!/usr/bin/env python3
"""VOEV dev telemetry (classic/source/avtrace_voev.h, wired in classic/source/main.c, VCFG_DEV_REMOTE builds only).

0. source guards: every line of main.c that names voev lies inside '#if VCFG_DEV_REMOTE'; the whole header body lies
   inside '#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE'; the install runs after padhook_install, reads the flag
   file before it hooks anything, checks each prologue before vcfg_hook_install; the AddFlipEvent detour exists only
   in '#if !VCFG_2BUF_TEST' (two_buffer_test.h owns it in test builds); sceKernelWaitEqueue is never unhooked; the
   hooks never call lg().
1. the header compiled on the host with stubs: no flag file -> one 'VOEV: off' line and nothing hooked; with the flag
   -> three hooks and the bb_voev thread; queues matched on the low 32 bits, the plugin's own queue skipped, raw
   (filter, ident) buckets with the flip data statistics for filter -13, bucket and queue overflow, and the remove
   path leaves sceKernelWaitEqueue hooked.
"""
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
MAIN_C = SRC / "main.c"
HDR = SRC / "avtrace_voev.h"


def body(src, head):
    s = src[src.index(head):]
    return s[:s.index("\n}\n")]


class VoevSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = MAIN_C.read_text(encoding="utf-8").replace("\r\n", "\n")
        cls.hdr = HDR.read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_main_guards(self):
        stack = []
        seen = 0
        for no, line in enumerate(self.main.splitlines(), 1):
            s = line.strip()
            if s.startswith("#if"):
                stack.append(s == "#if VCFG_DEV_REMOTE")
            elif s.startswith("#el"):
                stack[-1] = False
            elif s.startswith("#endif"):
                stack.pop()
            elif "voev" in line.lower():
                seen += 1
                self.assertTrue(any(stack), f"main.c:{no} names voev outside '#if VCFG_DEV_REMOTE': {s}")
        self.assertEqual(stack, [])
        self.assertGreaterEqual(seen, 3)   # include, install, remove

    def test_main_wiring(self):
        m = self.main
        self.assertEqual(m.count('#include "avtrace_voev.h"'), 1)
        self.assertLess(m.index("static void padhook_install(void)"), m.index('#include "avtrace_voev.h"'))
        load = m[m.index("plugin_load(s32 argc"):]
        self.assertLess(load.index("    padhook_install();"), load.index("    voev_install();"))
        unload = body(m, "plugin_unload(s32 argc")
        self.assertIn("voev_remove();", unload)

    def test_header_guard(self):
        lines = self.hdr.splitlines()
        code = [i for i, l in enumerate(lines) if l.strip() and not l.strip().startswith("//")]
        self.assertEqual(lines[code[0]].strip(), "#pragma once")
        self.assertEqual(lines[code[1]].strip(), "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE")
        self.assertEqual(lines[code[-1]].strip(), "#endif")
        depth = 0
        for i in code[1:]:
            s = lines[i].strip()
            if s.startswith("#if"):
                depth += 1
            elif s.startswith("#endif"):
                depth -= 1
                if i != code[-1]:
                    self.assertGreater(depth, 0, f"avtrace_voev.h:{i + 1} closes the dev guard early")
        self.assertEqual(depth, 0)

    def test_header_rules(self):
        h = self.hdr
        inst = body(h, "static void voev_install(void)")
        self.assertLess(inst.index("sceKernelStat("), inst.index("voev_hook("))
        self.assertIn('LOG_DIR "/voev"', inst)
        self.assertIn('LOG_DIR "/voev_%s", g_title_id', inst)
        hk = body(h, "static int voev_hook(")
        self.assertLess(hk.index("padhook_prologue_bad("), hk.index("vcfg_hook_install("))
        self.assertNotIn("UNHOOK(sceKernelWaitEqueue)", h)
        for m in re.finditer(r"sceVideoOutAddFlipEvent", h):
            pre = h[:m.start()]
            opens = [x.start() for x in re.finditer(r"^#if !VCFG_2BUF_TEST$", pre, re.M)]
            closes = [x.start() for x in re.finditer(r"^#(endif|else)", pre, re.M)]
            in_guard = opens and (not closes or max(opens) > max(closes))
            line = h[h.rfind("\n", 0, m.start()) + 1:h.find("\n", m.start())]
            if line.lstrip().startswith("//") or "lg(" in line:
                continue
            self.assertTrue(in_guard, f"AddFlipEvent outside '#if !VCFG_2BUF_TEST': {line.strip()}")
        for name in ("voev_waiteq_hook", "voev_addvbl_hook", "voev_addflip_hook", "voev_event", "voev_reg_note"):
            self.assertNotIn("lg(", body(h, f" {name}("), name)


HARNESS = r"""
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define VCFG_DEV_REMOTE 1
#define VCFG_2BUF_TEST 0
#define LOG_DIR "/data/bb_probe"
typedef uint64_t OrbisKernelEqueue;
typedef struct { uintptr_t ident; short filter; uint16_t flags; uint32_t fflags; intptr_t data; void *udata; } OrbisKernelEvent;
typedef uint32_t OrbisKernelUseconds;
typedef struct { int unused; } OrbisKernelStat;
typedef void *OrbisPthread;
typedef struct { int unused; } Detour;
static char g_title_id[16] = "CUSA03173";
static OrbisKernelEqueue g_cc_eq = 0x5500000077ull;
static int g_cc_eq_made = 1;
static void lg(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void lg(const char *fmt, ...) { va_list a; va_start(a, fmt); vprintf(fmt, a); va_end(a); }
static const char *g_flag;
static int sceKernelStat(const char *p, OrbisKernelStat *s) { (void)s; return g_flag && strcmp(p, g_flag) == 0 ? 0 : -1; }
static uint64_t g_t;
static uint64_t sceKernelGetProcessTime(void) { return g_t; }
static int sceKernelUsleep(unsigned u) { (void)u; return 0; }
static int scePthreadCreate(OrbisPthread *t, void *a, void *(*f)(void *), void *arg, const char *n)
{ (void)t; (void)a; (void)f; (void)arg; printf("THREAD %s\n", n); return 0; }
static void padhook_hex(uintptr_t fn, char *s, size_t n) { (void)fn; snprintf(s, n, "55"); }
static int padhook_prologue_bad(const uint8_t *p, size_t need, size_t *len, size_t *at) { (void)p; (void)need; *len = 17; *at = 0; return 0; }
static void *vcfg_hook_install(Detour *d, uint64_t fn, void *hk, const char *name) { (void)d; (void)fn; (void)hk; printf("HOOK %s\n", name); return (void *)1; }
#define HOOK_INIT(name) static Detour Detour_##name
#define UNHOOK(name) printf("UNHOOK %s\n", #name)
#define HOOK_CONTINUE(sym, fn_t, ...) raw_##sym(__VA_ARGS__)
static int32_t sceVideoOutAddFlipEvent(OrbisKernelEqueue q, int32_t h, void *u) { (void)q; (void)h; (void)u; return 0; }
static int32_t sceVideoOutAddVblankEvent(OrbisKernelEqueue q, int32_t h, void *u) { (void)q; (void)h; (void)u; return 0; }
static OrbisKernelEvent g_ev[64];
static int32_t g_ev_n, g_wait_rc;
static int32_t sceKernelWaitEqueue(OrbisKernelEqueue q, OrbisKernelEvent *e, int32_t num, int32_t *out, OrbisKernelUseconds *to)
{ (void)q; (void)e; (void)num; (void)out; (void)to; return 0; }
#define raw_sceVideoOutAddFlipEvent sceVideoOutAddFlipEvent
#define raw_sceVideoOutAddVblankEvent sceVideoOutAddVblankEvent
static int32_t raw_sceKernelWaitEqueue(OrbisKernelEqueue q, OrbisKernelEvent *e, int32_t num, int32_t *out, OrbisKernelUseconds *to)
{
    (void)q; (void)to;
    int32_t n = g_ev_n < num ? g_ev_n : num;
    memcpy(e, g_ev, sizeof(OrbisKernelEvent) * (size_t)n);
    *out = g_wait_rc == 0 ? n : 0;
    return g_wait_rc;
}
#include "avtrace_voev.h"

static void wait1(OrbisKernelEqueue q, int32_t rc)
{
    OrbisKernelEvent ev[64];
    int32_t n = -1;
    OrbisKernelUseconds to = 1000;
    g_wait_rc = rc;
    voev_waiteq_hook(q, ev, 64, &n, &to);
}
static void flip_ev(int i, uintptr_t ident, int64_t arg, unsigned cnt)
{
    memset(&g_ev[i], 0, sizeof(g_ev[i]));
    g_ev[i].filter = -13; g_ev[i].ident = ident;
    g_ev[i].data = (intptr_t)(((uint64_t)arg << 16) | ((uint64_t)(cnt & 0xFu) << 12) | 0x123u);
}

int main(void)
{
    uint32_t reg_done = 0;
    printf("== off\n");
    voev_install();
    wait1(0x12, 0);
    printf("== on\n");
    g_flag = "/data/bb_probe/voev_CUSA03173";
    voev_install();
    voev_addflip_hook(0x20c700000012ull, 7, NULL);
    voev_addvbl_hook(g_cc_eq, 7, NULL);   /* own queue: no record */
    g_t = 1000; g_ev_n = 2; flip_ev(0, 6, 10, 1); flip_ev(1, 6, 10, 2);
    wait1(0x20c700000012ull, 0);
    g_t = 17000; g_ev_n = 1; flip_ev(0, 6, 11, 1);
    wait1(0x99990000000012ull, 0);             /* same low 32 bits: same queue */
    g_ev_n = 1; memset(&g_ev[0], 0, sizeof(g_ev[0])); g_ev[0].filter = -14; g_ev[0].ident = 0x40;
    wait1(0x12, 0);
    wait1(0x12, (int32_t)0x8002003cu);
    wait1(0x12, (int32_t)0x80020009u);
    wait1(g_cc_eq, 0);                         /* own queue: skipped */
    g_ev_n = 17;
    for (int i = 0; i < 17; i++) { memset(&g_ev[i], 0, sizeof(g_ev[i])); g_ev[i].filter = -1; g_ev[i].ident = 100u + (unsigned)i; }
    wait1(0x30, 0);                            /* 16 buckets, 1 overflow */
    g_ev_n = 0;
    for (uint64_t q = 0x40; q < 0x47; q++) wait1(q, 0);   /* 6 more queues fit (8 in all), then overflow */
    voev_report(&reg_done);
    printf("== second\n");
    voev_report(&reg_done);
    printf("== remove\n");
    voev_remove();
    g_ev_n = 1; flip_ev(0, 6, 12, 1);
    wait1(0x12, 0);                            /* off: pass-through only */
    voev_report(&reg_done);
    return 0;
}
"""


def run_harness():
    cc = shutil.which("clang") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler")
    with tempfile.TemporaryDirectory() as td:
        src = pathlib.Path(td) / "h.c"
        src.write_text(HARNESS, encoding="utf-8")
        exe = pathlib.Path(td) / "h"
        subprocess.run([cc, "-O0", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-I" + str(SRC), str(src), "-o", str(exe)],
                       check=True)
        return subprocess.run([str(exe)], check=True, capture_output=True).stdout.decode()


class VoevHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = run_harness()
        cls.off = out[out.index("== off"):out.index("== on")].splitlines()[1:]
        cls.on = out[out.index("== on"):out.index("== second")].splitlines()[1:]
        cls.second = out[out.index("== second"):out.index("== remove")].splitlines()[1:]
        cls.remove = out[out.index("== remove"):].splitlines()[1:]

    def test_off_is_one_line(self):
        self.assertEqual(len(self.off), 1)
        self.assertTrue(self.off[0].startswith("VOEV: off (no /data/bb_probe/voev or /data/bb_probe/voev_CUSA03173)"))

    def test_on_hooks_and_thread(self):
        hooks = [l for l in self.on if l.startswith("HOOK ")]
        self.assertEqual(hooks, ["HOOK sceVideoOutAddFlipEvent", "HOOK sceVideoOutAddVblankEvent", "HOOK sceKernelWaitEqueue"])
        self.assertIn("THREAD bb_voev", self.on)

    def test_registration(self):
        regs = [l for l in self.on if l.startswith("VOEV reg:")]
        self.assertEqual(len(regs), 1)
        self.assertTrue(regs[0].startswith("VOEV reg: flip q=12 handle=7 "), regs[0])

    def test_queue_low32_and_buckets(self):
        q12 = next(l for l in self.on if l.startswith("VOEV hist: q=12 "))
        self.assertIn("q=12 reg-flip calls 5 tmo 1 err 1 ev 4 ovf 0 |", q12)
        self.assertIn(" f-13/id6 3 (cnt>1 1 dup-arg 1 gap avg/max 8000/16000 us)", q12)
        self.assertIn(" f-14/id40 1", q12)
        self.assertNotIn("q=77", "\n".join(self.on))   # the plugin's own queue

    def test_overflow(self):
        q30 = next(l for l in self.on if l.startswith("VOEV hist: q=30 "))
        self.assertIn("calls 1 tmo 0 err 0 ev 17 ovf 1 |", q30)
        self.assertEqual(q30.count(" f-1/id"), 16)
        self.assertIn("VOEV hist: 1 waits on untracked queues (more than 8)", self.on)
        self.assertEqual(sum(l.startswith("VOEV hist: q=") for l in self.on), 8)

    def test_counters_reset(self):
        self.assertEqual([l for l in self.second if l.startswith("VOEV")], [])

    def test_remove_keeps_waitequeue(self):
        unh = [l for l in self.remove if l.startswith("UNHOOK")]
        self.assertEqual(unh, ["UNHOOK sceVideoOutAddFlipEvent", "UNHOOK sceVideoOutAddVblankEvent"])
        self.assertEqual([l for l in self.remove if l.startswith("VOEV")], [])


if __name__ == "__main__":
    unittest.main()
