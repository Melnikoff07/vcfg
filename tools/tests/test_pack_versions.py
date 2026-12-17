#!/usr/bin/env python3
"""The launcher's beta pack leaves out files written by another version (launcher/src/main.c, 'beta pack: files of
another version'): the real functions, compiled for the host and run on a folder of files.

Why: of 267 traces in the packs of open beta 14 only 42 were its own (2026-11-18); five of six 'crashes' were files of
2.35 / 2.36. Only a PROVEN other version is left out: a file whose version cannot be read stays in the pack.
"""
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")
LLVM = pathlib.Path("E:/Documents/ps4-framegen/llvm/bin")


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, a
    e = src.find(b, s)
    assert e > s, b
    return src[s:e]


CUSA = between(SRC, "static void extract_cusa_from_str(", "// ---- beta pack: files of another version ----")
PACK = between(SRC, "// ---- beta pack: files of another version ----", "// ---- end beta pack: files of another version ----")
assert SRC.index('pack_stale_file(cfgdir, e->d_name, active_ver)') < SRC.index('has_named_scan = 1;'), "files of another version are left out before anything is chosen among the files"
assert 'launcher_version=%s' in SRC, "beta log ZIP manifest must report launcher_version separately from active plugin version"

MAIN = r"""
#define CHECK(x) do { if (!(x)) { printf("FAILED line %d: %s\n", __LINE__, #x); return 1; } } while (0)
static void put(const char *dir, const char *name, const char *text)
{
    char fp[512]; snprintf(fp, sizeof(fp), "%s/%s", dir, name);
    FILE *f = fopen(fp, "wb"); fwrite(text, 1, strlen(text), f); fclose(f);
}
int main(int argc, char **argv)
{
    const char *d = argv[1], *me = "2.37-beta16";
    (void)argc;
    /* heads */
    const char *b_me = "    3.445 [t:1 f:0] plugin_load enter: title=CUSA00001 (family=CUSA00001) version=2.37-beta16 engine=classic neo=0\n";
    const char *b_old = "    3.445 [t:1 f:0] plugin_load enter: title=CUSA00002 (family=CUSA00002) version=2.36 engine=classic neo=0\n";
    const char *b_pre = "    3.445 [t:1 f:0] plugin_load enter: title=CUSA00003 version=2.37-beta1 engine=classic\n";   /* a prefix of mine is another version */
    const char *t_me = "VCFG trace\nversion: 2.37-beta16\nengine: classic\ntitle: CUSA00001\n";
    const char *t_old = "VCFG trace\nversion: 2.36\nengine: classic\ntitle: CUSA00001\n";
    CHECK(pack_head_other_version(b_me, strlen(b_me), me) == 0);
    CHECK(pack_head_other_version(b_old, strlen(b_old), me) == 1);
    CHECK(pack_head_other_version(b_pre, strlen(b_pre), me) == 1);
    CHECK(pack_head_other_version(t_me, strlen(t_me), me) == 0);
    CHECK(pack_head_other_version(t_old, strlen(t_old), me) == 1);
    CHECK(pack_head_other_version("no such word here\n", 18, me) == 0);              /* unknown: kept */
    CHECK(pack_head_other_version("trace_version=2.36 x\n", 21, me) == 0);          /* another word */
    CHECK(pack_head_other_version("version\n", 8, me) == 0);
    CHECK(pack_head_other_version("version=", 8, me) == 0);                          /* cut before the value: unknown */
    CHECK(pack_head_other_version(b_old, strlen(b_old), "") == 0);
    CHECK(pack_head_other_version(b_me, 60, me) == 0);                               /* head cut before the word */
    /* files */
    put(d, "boot-CUSA00001.txt", b_me);   put(d, "trace-CUSA00001.txt", t_me);
    put(d, "crash-CUSA00001.txt", "\n=== CRASH SIGSEGV (sig=11 code=1) at 3.2s | flips=0 ===\n  BUILD: version=2.37-beta16 engine=classic\n  FAULT_ADDR: x\n");
    put(d, "trace-CUSA00001.prev.txt", t_old);                                       /* the run before, by 2.36 */
    put(d, "boot-CUSA00002.txt", b_old);  put(d, "trace-CUSA00002.txt", t_old);
    /* MY crash of the title; its boot file was rewritten later by a run of 2.36 */
    put(d, "crash-CUSA00002.txt", "\n=== CRASH SIGBUS (sig=10 code=3) at 3.0s ===\n  BUILD: version=2.37-beta16 engine=classic\n");
    put(d, "scan-CUSA00002.txt", "scan\n"); put(d, "gvw-CUSA00002.txt", "gvw\n");
    put(d, "crash-CUSA00004.txt", "\n=== CRASH SIGSEGV (sig=11 code=1) at 9.0s ===\n  FAULT_ADDR: z\n");   /* no BUILD line: older than the line */
    put(d, "crash-CUSA00005.txt", "\n=== CRASH SIGSEGV (sig=11 code=1) at 9.0s ===\n  BUILD: version=2.36 engine=classic\n");
    put(d, "boot-CUSA00005.txt", b_me);                                              /* an old crash next to MY boot */
    put(d, "crash-CUSA00006.txt", "not a crash report\n");                           /* unknown content: kept */
    put(d, "probe.log", "version=2.36 in a file of no title\n");                     /* no title, not boot / trace: kept */
    CHECK(pack_stale_file(d, "boot-CUSA00001.txt", me) == 0);
    CHECK(pack_stale_file(d, "trace-CUSA00001.txt", me) == 0);
    CHECK(pack_stale_file(d, "crash-CUSA00001.txt", me) == 0);
    CHECK(pack_stale_file(d, "trace-CUSA00001.prev.txt", me) == 1);
    CHECK(pack_stale_file(d, "boot-CUSA00002.txt", me) == 1);
    CHECK(pack_stale_file(d, "trace-CUSA00002.txt", me) == 1);
    CHECK(pack_stale_file(d, "crash-CUSA00002.txt", me) == 0);                       /* judged by its own BUILD line */
    CHECK(pack_stale_file(d, "scan-CUSA00002.txt", me) == 1);
    CHECK(pack_stale_file(d, "gvw-CUSA00002.txt", me) == 1);
    CHECK(pack_stale_file(d, "crash-CUSA00004.txt", me) == 1);
    CHECK(pack_stale_file(d, "crash-CUSA00005.txt", me) == 1);
    CHECK(pack_stale_file(d, "crash-CUSA00006.txt", me) == 0);
    /* second review A2.1: MY crash report cut short inside the build line is unknown, not 'older' */
    put(d, "crash-CUSA00007.txt", "\n=== CRASH SIGSEGV (sig=11 code=1) at 9.0s ===\n  BUI");
    CHECK(pack_stale_file(d, "crash-CUSA00007.txt", me) == 0);
    /* A2.2: a kept copy of the run before follows boot-<id>.prev.txt, not the fresh boot */
    put(d, "scan-CUSA00001.old.txt", "scan of the run before\n");
    put(d, "evpack-CUSA00001-01.00-a.old.bin", "x");
    CHECK(pack_stale_file(d, "scan-CUSA00001.old.txt", me) == 0);                    /* no boot .prev: unknown, kept */
    put(d, "boot-CUSA00001.prev.txt", b_old);
    CHECK(pack_stale_file(d, "scan-CUSA00001.old.txt", me) == 1);
    CHECK(pack_stale_file(d, "evpack-CUSA00001-01.00-a.old.bin", me) == 1);
    CHECK(pack_stale_file(d, "boot-CUSA00001.prev.txt", me) == 1);
    CHECK(pack_stale_file(d, "crash-CUSA00001.txt", me) == 0);                       /* the fresh files are not touched */
    CHECK(pack_stale_file(d, "probe.log", me) == 0);
    CHECK(pack_stale_file(d, "missing-CUSA00009.txt", me) == 0);
    /* the old version reads the same folder the other way round */
    CHECK(pack_stale_file(d, "boot-CUSA00001.txt", "2.36") == 1 && pack_stale_file(d, "crash-CUSA00002.txt", "2.36") == 1);
    CHECK(pack_stale_file(d, "crash-CUSA00005.txt", "2.36") == 0);
    /* a value cut by the end of what was read is unknown, not 'another version' */
    CHECK(pack_head_other_version("x version=2.37-beta1", 20, me) == 0);
    printf("pack versions: OK\n");
    return 0;
}
"""


def main() -> int:
    out = ROOT / "build" / "tests"
    out.mkdir(parents=True, exist_ok=True)
    c = out / "test_pack_versions.c"
    bc = out / "test_pack_versions.bc"
    c.write_text("#include <stdio.h>\n#include <string.h>\n#include <stdlib.h>\n" + CUSA + PACK + MAIN, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-Wall", "-Werror", "-Wno-deprecated-declarations",
                    "-emit-llvm", "-c", str(c), "-o", str(bc)], check=True)
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc), d.replace("\\", "/")], capture_output=True, text=True)
    print(r.stdout.strip() or r.stderr.strip())
    return 0 if r.returncode == 0 and "pack versions: OK" in r.stdout else 1


if __name__ == "__main__":
    sys.exit(main())
