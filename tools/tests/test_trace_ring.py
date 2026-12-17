#!/usr/bin/env python3
"""Flight recorder ring (overlay/vcfg_trace.h) and its classic wiring (classic/source/main.c, debug_hooks.h).

1. Static: TRACE_TAIL is 1000, lite (append in place) is the default, the header comment explains the head + tail
   ring and points to scan-<CUSA>.txt for the middle of a session, the tracelite file is no longer read.
2. Static, classic: VCFG_TRACE_IO is defined before the include, io_thread calls vcfg_trace_io_tick, vcfg_trace itself
   does no file I/O (fopen / rename / remove only in the flushers) and returns before the flush once deferred, the crash
   handler calls vcfg_trace_crash_flush, which uses raw syscalls (no stdio) and only bounded lock tries.
3. Host compile of the header with VCFG_TRACE_IO: lines before the first IO tick are flushed directly (early boot),
   after it vcfg_trace leaves the file alone until the next tick, an urgent line goes out at the next tick, and the
   crash flush writes every ring line even while the faulting thread holds both locks.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
TRACE_H = ROOT / "overlay" / "vcfg_trace.h"
MAIN_C = ROOT / "classic" / "source" / "main.c"
HOOKS_H = ROOT / "classic" / "source" / "debug_hooks.h"
PLUGIN_C = ROOT / "plugin" / "source" / "main.c"

TH = TRACE_H.read_text(encoding="utf-8")
MC = MAIN_C.read_text(encoding="utf-8").replace("\r\n", "\n")
DH = HOOKS_H.read_text(encoding="utf-8").replace("\r\n", "\n")
PC = PLUGIN_C.read_text(encoding="utf-8").replace("\r\n", "\n")


def body(src, sig):
    i = src.index(sig)
    j = src.index("\n{\n", i)
    k = src.index("\n}\n", j)
    return src[j:k]


class Static(unittest.TestCase):
    def test_sizes_and_default(self):
        self.assertRegex(TH, r"#define TRACE_TAIL 1000\n")
        self.assertRegex(TH, r"#define TRACE_HEAD 200\n")
        self.assertRegex(TH, r"#define TRACE_W 320\n")
        self.assertIn("static int g_tr_lite = 1;", TH)

    def test_header_comment(self):
        top = TH[:TH.index("#pragma once")]
        for s in ("head + tail ring", "TRACE_HEAD (200)", "TRACE_TAIL (1000)", "scan-<CUSA>.txt"):
            self.assertIn(s, top)

    def test_tracelite_file_no_longer_read(self):
        cuts = body(MC, "static void cc_read_cuts(void)")
        self.assertNotIn('cc_file("tracelite")', cuts)
        self.assertNotIn("g_tr_lite =", MC)

    def test_classic_wiring(self):
        self.assertLess(MC.index("#define VCFG_TRACE_IO"), MC.index('#include "vcfg_trace.h"'))
        io = body(MC, "static void *io_thread(void *arg)")
        self.assertIn("vcfg_trace_io_tick();", io)
        self.assertLess(io.index("lg_drain();"), io.index("vcfg_trace_io_tick();"))
        self.assertNotIn("VCFG_TRACE_IO", PC)   # the other engine: direct flush, no lock

    def test_game_path_no_file_io(self):
        vt = body(TH, "static void vcfg_trace(const char *line)")
        for bad in ("fopen", "rename", "remove", "sceKernelMkdir", "fputs", "malloc"):
            self.assertNotIn(bad, vt)
        self.assertLess(vt.index("if (VCFG_TR_DEFERRED()) return;"), vt.index("vcfg_trace_write(now)"))
        self.assertIn("vcfg_tr_lock();", vt)

    def test_crash_flush(self):
        cf = body(TH, "static void vcfg_trace_crash_flush(void)")
        for bad in ("fopen", "fprintf", "fputs", "vcfg_tr_lock()", "vcfg_trace_copy"):
            self.assertNotIn(bad, cf)
        self.assertIn("sceKernelOpen(", cf)
        self.assertIn("vcfg_tr_try(&g_tr_flock", cf)
        self.assertIn("vcfg_tr_try(&g_tr_lock", cf)
        self.assertIn('"/trace-%s.crash.txt"', cf)
        # the flush state is only written after the file lock was taken
        self.assertLess(cf.index("if (!fl) return;"), cf.index("g_tr_in_file = total;"))
        handler = body(DH, "static void crash_sig_handler(int sig, void *info, void *uctx)")
        self.assertIn("vcfg_trace_crash_flush();", handler)
        self.assertLess(handler.index("=== END CRASH REPORT ==="), handler.index("vcfg_trace_crash_flush();"))


HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#define LOG_DIR "%(dir)s"
static char g_title_id[16] = "CUSA00001";
typedef struct { uint64_t Size; char VersionString[0x1C]; uint32_t Version; } OrbisKernelSwVersion;
static uint64_t g_now = 5000000ull;
static uint64_t sceKernelGetProcessTime(void) { return g_now; }
static int sceKernelMkdir(const char *p, int m) { (void)p; (void)m; return 0; }
static int sceKernelUsleep(unsigned u) { (void)u; return 0; }
static int sceKernelOpen(const char *p, int f, int m) { (void)f; return open(p, O_WRONLY | O_CREAT | O_TRUNC, m); }
static long sceKernelWrite(int fd, const void *b, size_t n) { return (long)write(fd, b, n); }
static int sceKernelClose(int fd) { return close(fd); }
int32_t sceKernelGetSystemSwVersion(OrbisKernelSwVersion *v) { strcpy(v->VersionString, "11.00"); return 0; }
#define VCFG_TRACE_IO 1
#include "vcfg_trace.h"
static unsigned lines_in(const char *path)
{
    FILE *f = fopen(path, "rb"); if (!f) return 0;
    static char b[1 << 20]; size_t n = fread(b, 1, sizeof(b) - 1, f); fclose(f); b[n] = 0;
    unsigned c = 0; for (char *p = b; (p = strstr(p, " line ")); p++) c++;
    return c;
}
static unsigned lines_in_file(void) { return lines_in(LOG_DIR "/trace-CUSA00001.txt"); }
#define CRASH_TXT LOG_DIR "/trace-CUSA00001.crash.txt"
int main(void)
{
    char l[64];
    for (int i = 0; i < 5; i++) { g_now += 1000; snprintf(l, sizeof(l), "line %%d\n", i); vcfg_trace(l); }
    printf("early %%u\n", lines_in_file());                 /* direct flush before the IO thread runs */
    vcfg_trace_io_tick();                                 /* the IO thread starts: deferred from now on */
    for (int i = 5; i < 1500; i++) { g_now += 1000; snprintf(l, sizeof(l), "line %%d\n", i); vcfg_trace(l); }
    printf("deferred %%u\n", lines_in_file());              /* vcfg_trace did not touch the file */
    vcfg_trace_io_tick();
    printf("tick %%u\n", lines_in_file());                  /* head not full in the file yet: written now */
    g_now += 1000; vcfg_trace("line 1500\n");
    vcfg_trace_io_tick();
    unsigned a = lines_in_file();
    g_now += 1000; vcfg_trace("line 1501 FAIL\n");
    unsigned b = lines_in_file();
    vcfg_trace_io_tick();
    printf("urgent %%u %%u %%u\n", a, b, lines_in_file());
    for (int i = 1502; i < 1510; i++) { g_now += 1000; snprintf(l, sizeof(l), "line %%d\n", i); vcfg_trace(l); }
    unsigned live = lines_in_file(), in_file = g_tr_in_file;
    g_tr_flock = 1; g_tr_lock = 1;                         /* the faulting thread holds both locks */
    vcfg_trace_crash_flush();
    /* no file lock: the live file and the flush state are untouched, the dump is in trace-<TITLE>.crash.txt */
    printf("crash %%u live %%d state %%d lite %%d\n", lines_in(CRASH_TXT), lines_in_file() == live,
           g_tr_in_file == in_file, g_tr_file_lite);
    FILE *f = fopen(CRASH_TXT, "rb"); static char t[1 << 20];
    size_t n = fread(t, 1, sizeof(t) - 1, f); fclose(f); t[n] = 0;
    printf("skipped %%d end %%d last %%d\n", strstr(t, "---- last lines (310 skipped before) ----") != 0,
           strstr(t, "---- end of trace ----\n") != 0 && t[n - 1] == '\n', strstr(t, " line 1509\n---- end") != 0);
    remove(CRASH_TXT);
    g_tr_flock = 0;                                        /* only the ring lock is held: the file lock is free */
    vcfg_trace_crash_flush();
    printf("crashlocked %%u state %%d lite %%d crashfile %%d lock %%u\n", lines_in_file(), g_tr_in_file == 1510u,
           g_tr_file_lite, access(CRASH_TXT, F_OK) == 0, g_tr_flock);
    return 0;
}
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "host C build needs POSIX (unistd.h); runs on Linux only")
class HostRing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = shutil.which("clang") or shutil.which("cc")
        if cc is None:
            raise unittest.SkipTest("no host C compiler")
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "ring.c"
            src.write_text(HARNESS % {"dir": td}, encoding="utf-8")
            exe = pathlib.Path(td) / "ring"
            subprocess.run([cc, "-O0", "-Wall", "-Wno-unused-function", "-Werror", "-DVCFG_VER=2.40",
                            "-I" + str(TRACE_H.parent), str(src), "-o", str(exe)], check=True)
            out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout
        cls.r = {ln.split()[0]: ln.split()[1:] for ln in out.splitlines()}

    def test_early_lines_flushed_directly(self):
        self.assertEqual(self.r["early"], ["5"])

    def test_game_path_leaves_the_file_to_io(self):
        self.assertEqual(self.r["deferred"], ["5"])
        self.assertEqual(self.r["tick"], [str(200 + 1000)])   # head + full tail ring

    def test_urgent_at_next_tick(self):
        a, b, c = map(int, self.r["urgent"])
        self.assertEqual(b, a)           # not written by vcfg_trace
        self.assertEqual(c, a + 2)       # appended in place (lite): line 1500 and the urgent line

    def test_crash_flush_with_locks_held(self):
        # without the file lock the IO thread may be writing the live file: the dump goes to .crash.txt,
        # the live file is not truncated and g_tr_in_file / g_tr_file_lite are not touched
        self.assertEqual(self.r["crash"], ["1200", "live", "1", "state", "1", "lite", "1"])
        self.assertEqual(self.r["skipped"], ["1", "end", "1", "last", "1"])

    def test_crash_flush_with_file_lock(self):
        # the file lock taken: the live file is rewritten whole, the state updated, the lock released
        self.assertEqual(self.r["crashlocked"], ["1200", "state", "1", "lite", "0", "crashfile", "0", "lock", "0"])


if __name__ == "__main__":
    unittest.main()
