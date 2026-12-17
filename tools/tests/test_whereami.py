#!/usr/bin/env python3
"""whereami probe (step 0, tools/physhm_creator/whereami.c): host tests of the tiny "where am I" .bin core.

whereami is the smallest possible own payload: sent to a loader (the owner's already-installed GoldHEN BinLoader on
port 9090, or any ELF loader), it writes its own pid, its parent pid, and - if an open way works - its process path to
/data/bb_probe/whereami.txt, then RETURNS from the entry point. It never calls exit: if the loader runs the .bin as a
thread or a call inside its own process, an exit syscall would kill that host, so returning is the only safe end. It
takes nothing, creates no shared memory, waits for nothing. Its log tells the owner whether the creator may run as a
separate process (safe) or would be code inside a host process (must be discussed first).

1. Normal run: opens the file, writes "whereami pid <pid> ppid <ppid>", adds the process path when sysctl gives one.
2. sysctl refused: the path line says unavailable, the run still succeeds and returns 0.
3. No output file (open refused): the run still returns 0, nothing crashes.
4. Source guards: only syscalls 4/5/6/20/39/202 in the core; no exit (1), /dev/dmem, fork, budget, GPU; no libc;
   the entry returns (not __attribute__((noreturn))).
"""
import json
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = (ROOT / "tools" / "physhm_creator" / "whereami.c").read_text(encoding="utf-8")


def between(src, a, b):
    s = src.find(a)
    assert s >= 0, f"marker not found: {a}"
    e = src.find(b, s)
    assert e > s, f"marker not found: {b}"
    return src[s:e]


CORE = between(SRC, "/* whereami core */", "/* end whereami core */")

PRELUDE = r"""
#define PC_HOST_TEST 1
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
static int g_fail = 0;
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); g_fail = 1; } } while (0)
"""

FAKES = r"""
typedef struct { int open_err, sysctl_err; } World;
static World W;
static char out[4096]; static int nout;
static int outfd_open;

static int has(const char *needle) {
    for (int i = 0; i < nout; i++) { int j = 0; while (needle[j] && i + j < nout && out[i + j] == needle[j]) j++; if (!needle[j]) return 1; }
    return 0;
}
static int ends(const char *p, const char *t) {
    int n = 0, k = 0; while (p[n]) n++; while (t[k]) k++;
    if (k > n) return 0;
    for (int i = 0; i < k; i++) if (p[n - k + i] != t[i]) return 0;
    return 1;
}
enum { FD_OUT = 3 };
static int bad_sys;

static int64_t fsys(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err) {
    (void)a4; (void)a5; (void)a6;
    *err = 0;
    switch (n) {
    case 4: {   /* write */
        const char *p = (const char *)(intptr_t)a2;
        if (a1 == FD_OUT) for (int64_t i = 0; i < a3 && nout < (int)sizeof(out) - 1; i++) out[nout++] = p[i];
        else ASSERT(0);
        return a3;
    }
    case 5: {   /* open */
        const char *p = (const char *)(intptr_t)a1;
        ASSERT(ends(p, "/whereami.txt")); ASSERT(a2 == 0x601);
        if (W.open_err) { *err = 13; return -1; }
        outfd_open = 1; return FD_OUT;
    }
    case 6: ASSERT(a1 == FD_OUT); outfd_open = 0; return 0;   /* close */
    case 20: return 4242;   /* getpid */
    case 39: return 7;      /* getppid */
    case 202: {   /* __sysctl(mib, miblen, oldp, oldlenp, NULL, 0): KERN_PROC_PATHNAME */
        const int *mib = (const int *)(intptr_t)a1;
        ASSERT(a2 == 4); ASSERT(mib[0] == 1 && mib[1] == 14 && mib[2] == 12);
        if (W.sysctl_err) { *err = 22; return -1; }
        char *oldp = (char *)(intptr_t)a3; uint64_t *oldlen = (uint64_t *)(intptr_t)a4;
        const char *path = "/system/vsh/app/NPXS21016/eboot.bin";
        int k = 0; if (oldp) { for (; path[k]; k++) oldp[k] = path[k]; oldp[k++] = 0; }
        else { k = 36; } if (oldlen) *oldlen = (uint64_t)k;
        return 0;
    }
    default: bad_sys = 1; *err = 78; return -1;
    }
}
static const PcOps OPS = { fsys };

static int run(World w) {
    W = w; nout = 0; out[0] = 0; outfd_open = 0; bad_sys = 0;
    for (int i = 0; i < (int)sizeof(out); i++) out[i] = 0;
    return wh_main(&OPS);
}
"""

TESTS = r"""
int main(void) {
    World z = {0};
    {   /* 1. normal: pid, ppid, process path */
        int rc = run(z);
        ASSERT(rc == 0); ASSERT(!bad_sys); ASSERT(!outfd_open);
        ASSERT(has("pid 4242")); ASSERT(has("ppid 7"));
        ASSERT(has("/system/vsh/app/NPXS21016/eboot.bin"));
    }
    {   /* 2. sysctl refused: the path is unavailable, still ok */
        World w = z; w.sysctl_err = 1; int rc = run(w);
        ASSERT(rc == 0); ASSERT(has("pid 4242")); ASSERT(has("ppid 7"));
        ASSERT(!has("eboot.bin"));
    }
    {   /* 3. output file refused: still returns 0, nothing taken */
        World w = z; w.open_err = 1; int rc = run(w);
        ASSERT(rc == 0); ASSERT(nout == 0); ASSERT(!outfd_open);
    }
    if (g_fail) { printf("whereami tests: FAILED\n"); return 1; }
    printf("whereami tests: all passed\n");
    return 0;
}
"""


def static_checks():
    code = re.sub(r"//[^\n]*", "", SRC)
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    for bad in ("/dev/dmem", "fork", "budget", "Dmem", "sceGnm", "physhm", "ftruncate",
                "#include <std", "#include <unistd", "#include <sys"):
        assert bad not in code, f"whereami.c must not use {bad}"
    core = re.sub(r"/\*.*?\*/", "", CORE, flags=re.S)
    nums = set(int(n) for n in re.findall(r"PC_SYS\(\s*(\d+)", core))
    assert nums and nums <= {4, 5, 6, 20, 39, 202}, nums
    assert not re.search(r"PC_SYS\(\s*1\b", core) and not re.search(r"pc_raw\(\s*1\b", code), "no exit syscall (1)"
    assert not re.search(r"static\s+const\s+PcOps\s+\w+\s*=\s*\{", code), "no static ops table (needs a relocation)"
    assert "noreturn" not in code, "the entry must return, never exit the host process"
    assert "#ifdef PC_HOST_TEST" in code, "PcOps indirection is test-only"
    assert re.search(r"#define\s+PC_SYS\([^)]*\)\s*\\?\s*\n?\s*pc_raw\(", code), "production PC_SYS calls pc_raw directly"


def main():
    static_checks()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    out = pathlib.Path(tempfile.mkdtemp(prefix="whereami_test_"))
    src = out / "t.c"
    src.write_text(PRELUDE + CORE + FAKES + TESTS, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    bc = out / "t.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-Wall", "-Wextra", "-Werror",
                    "-fno-builtin", "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)


if __name__ == "__main__":
    main()
