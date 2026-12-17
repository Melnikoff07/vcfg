#!/usr/bin/env python3
"""The launcher's check of plugins pushed from the PC (launcher/src/main.c, 'dev manifest core') on the host.

The marker /data/bb_probe/dev_plugins (written by E:/ngfg/deploy/push_plugins.py):
    for_build=<the launcher's build number>
    <file>=<size>:<FNV-1a 64, 16 hex digits>
 1. FNV-1a 64 is the standard one (known vectors), so the PC and the console agree.
 2. a file matches only with its own size and hash: one changed byte, a shorter file, a missing line, a line of
    another file, a hash of the wrong width, a missing file -> no match.
 3. the marker counts only for the build it names: another build number, no number, build 0 -> not for this package.
 4. a key is matched at the start of a line only (a file name inside another line does not count).
 5. source guards: no clock comparison is left (no 'epoch='), the launcher takes no launch command from a file,
    a valid pushed set with a wrong plugins.ini gets the mapping repaired without an install.
"""
import json
import os
import pathlib
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
OUT = ROOT / "build" / "tests" / "dev_manifest"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])

src = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")
# 5
assert '"epoch="' not in src and "remote_launch" not in src and "g_launch_skip_check" not in src
assert "st = dev == 1 ? 3 : 2;" in src and "a->plugin_state == 3" in src
i3 = src.index("a->plugin_state == 3")
assert "do_install" not in src[i3:src.index("a->plugin_state != 1", i3)]
block = src[src.index("/* dev manifest core */"):src.index("/* end dev manifest core */")]


def fnv64(data: bytes) -> int:
    h = 0xcbf29ce484222325
    for b in data:
        h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return h


assert fnv64(b"") == 0xcbf29ce484222325 and fnv64(b"a") == 0xaf63dc4c8601ec8c and fnv64(b"foobar") == 0x85944171f73967e8
A, B = bytes(range(256)) * 40, b"\x4fSCE" + bytes(5000)
man = f"for_build=1795000000\nversion=2.37-auto4\nvcfg16.prx={len(A)}:{fnv64(A):016x}\nvcfg_classic51.prx={len(B)}:{fnv64(B):016x}\n"

C = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#define ASSERT(x) do { if (!(x)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
''' + block + r'''
static unsigned char A[256 * 40], B[5004];
int main(void)
{
    for (int i = 0; i < (int)sizeof(A); i++) A[i] = (unsigned char)i;
    memcpy(B, "\x4fSCE", 4);
    const char *m = "''' + man.replace("\n", "\\n") + r'''";
    /* 1 */
    ASSERT(dev_fnv64((const unsigned char *)"", 0) == 0xcbf29ce484222325ull);
    ASSERT(dev_fnv64((const unsigned char *)"a", 1) == 0xaf63dc4c8601ec8cull);
    ASSERT(dev_fnv64((const unsigned char *)"foobar", 6) == 0x85944171f73967e8ull);
    /* 2 */
    ASSERT(dev_file_ok(m, "vcfg16.prx", A, sizeof(A)) && dev_file_ok(m, "vcfg_classic51.prx", B, sizeof(B)));
    A[1234] ^= 1; ASSERT(!dev_file_ok(m, "vcfg16.prx", A, sizeof(A))); A[1234] ^= 1;
    ASSERT(!dev_file_ok(m, "vcfg16.prx", A, sizeof(A) - 1));
    ASSERT(!dev_file_ok(m, "vcfg16.prx", B, sizeof(B)));              /* the other file's bytes */
    ASSERT(!dev_file_ok(m, "vcfg_alt_16.prx", B, sizeof(B)));         /* no line for this file */
    ASSERT(!dev_file_ok(m, "vcfg16.prx", NULL, 0));                   /* the file is not there */
    ASSERT(!dev_file_ok("vcfg16.prx=10240:abc\n", "vcfg16.prx", A, sizeof(A)));
    ASSERT(!dev_file_ok("vcfg16.prx=10240\n", "vcfg16.prx", A, sizeof(A)));
    ASSERT(!dev_file_ok("vcfg16.prx=\n", "vcfg16.prx", A, sizeof(A)));
    /* 4 */
    { char t[256]; snprintf(t, sizeof(t), "x=vcfg16.prx=%u:%016llx\n", (unsigned)sizeof(A), dev_fnv64(A, sizeof(A)));
      ASSERT(!dev_file_ok(t, "vcfg16.prx", A, sizeof(A))); }
    /* 3 */
    ASSERT(dev_for_build(m, 1795000000ll));
    ASSERT(!dev_for_build(m, 1795000001ll) && !dev_for_build(m, 0));
    ASSERT(!dev_for_build("epoch=1795000000\n", 1795000000ll) && !dev_for_build("", 5) && !dev_for_build("for_build=0\n", 0));
    /* 6. third review: the decisions. 'Absent' only when proven; an error is 'not known' and never installs. */
    {
        static const char *names[2] = { "vcfg16.prx", "vcfg_classic51.prx" };
        const unsigned char *d[2] = { A, B }; size_t n[2] = { sizeof(A), sizeof(B) };
        int ok[2] = { 1, 1 };
        long long bld = 1795000000ll;
        ASSERT(dev_decide(1, m, bld, 2, names, ok, d, n) == 1);
        ASSERT(dev_decide(0, NULL, bld, 2, names, ok, d, n) == 0);            /* no marker, proven */
        ASSERT(dev_decide(-1, NULL, bld, 2, names, ok, d, n) == -2);          /* the marker cannot even be looked at */
        ASSERT(dev_decide(1, NULL, bld, 2, names, ok, d, n) == -2);           /* it is there, but could not be read */
        ASSERT(dev_decide(1, m, bld + 1, 2, names, ok, d, n) == 2);           /* another package */
        { const unsigned char *d2[2] = { A, NULL }; int f2[2] = { 1, -1 };    /* a file could not be read */
          ASSERT(dev_decide(1, m, bld, 2, names, f2, d2, n) == -2);
          f2[1] = 1; ASSERT(dev_decide(1, m, bld, 2, names, f2, d2, n) == -2);   /* there, opened, read failed */
          f2[1] = 0; ASSERT(dev_decide(1, m, bld, 2, names, f2, d2, n) == -1); } /* proven missing */
        { const unsigned char *d3[2] = { B, NULL }; size_t n3[2] = { sizeof(B), 0 }; int f3[2] = { 1, -1 };
          ASSERT(dev_decide(1, m, bld, 2, names, f3, d3, n3) == -1); }           /* a proven mismatch wins over 'not known' */
        /* one plugin file: (dev, path state, read, equals the package's) */
        ASSERT(plug_file_decide(1, 1, 1, 0) == 1);       /* a verified pushed file differs from the package: kept */
        ASSERT(plug_file_decide(1, -1, 0, 0) == 4);      /* verified, then the re-read failed: nothing is installed */
        ASSERT(plug_file_decide(1, 0, 0, 0) == 4);       /* ...even if it now looks absent: it was there a moment ago */
        ASSERT(plug_file_decide(-2, -1, 0, 0) == 4 && plug_file_decide(-2, 1, 1, 0) == 4);
        ASSERT(plug_file_decide(-2, 0, 0, 0) == 0);      /* proven missing: that is 'not installed' */
        ASSERT(plug_file_decide(-1, 1, 1, 0) == 2 && plug_file_decide(-1, 1, 1, 1) == 1);   /* a bad set: the package's */
        ASSERT(plug_file_decide(0, 1, 1, 1) == 1 && plug_file_decide(0, 1, 1, 0) == 2 && plug_file_decide(0, 0, 0, 0) == 0);
        ASSERT(plug_file_decide(0, -1, 0, 0) == 0);      /* no pushed set: the package's own rule, as in the public app */
    }
    printf("test_dev_manifest: FNV vectors, per-file match, build binding, line-start keys, decisions on read errors: OK\n");
    return 0;
}
'''
OUT.mkdir(parents=True, exist_ok=True)
cf = OUT / "dev_manifest.c"
cf.write_text(C, encoding="utf-8")
bc = OUT / "dev_manifest.bc"
subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-w", "-emit-llvm", "-c", str(cf), "-o", str(bc)],
               check=True)
subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)
