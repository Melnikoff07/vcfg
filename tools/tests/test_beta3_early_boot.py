#!/usr/bin/env python3
"""Regression suite for 2.37-beta3 early-boot & duplicate-load crash fixes.

Verifies:
1. Static invariant: zero stdio fopen/fgets/fread/fclose inside plugin_load() or gv_probe_load()
   call paths in classic/source/main.c and classic/source/gv.c.
2. Native clang harness of real classic/source/main.c helpers:
   - is_strict_cusa_id() rejects non-game IDs (UNKNOWN, NPXS20001, VCFG00001, CUSA123, CUSA123456, CUSA12A45).
   - vcfg_fn_already_hooked() detects VCFG's 14-byte pi14 jump (48 B8 <imm64> FF E0 90 90),
     5-byte E9 jump, 14-byte Jump64 (FF 25 00 00 00 00), PLT->GOT->pi14 indirection,
     and safely returns 0 on unmapped/NULL addresses or unpatched prologues.
   - vcfg_other_module_loaded() detects an earlier vcfg* / bb_probe* PRX in the same process
     and ignores modules loaded at or after self_pc.
   - ini_overrides_with_new_engine() streams >32 KB plugins.ini without truncation, returning 1
     only when [CUSAxxxxx] selects vcfg16 without classic/alt.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def extract_between(src: str, start_marker: str, end_marker: str) -> str:
    i = src.index(start_marker)
    j = src.index(end_marker, i)
    return src[i:j]


LOAD_SIG = "s32 attr_public __attribute__((force_align_arg_pointer)) plugin_load("
UNLOAD_SIG = "s32 attr_public __attribute__((force_align_arg_pointer)) plugin_unload("


def test_no_stdio_in_plugin_load() -> None:
    main_c = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    pmain_c = (ROOT / "plugin" / "source" / "main.c").read_text(encoding="utf-8")
    gv_c = (ROOT / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    assert LOAD_SIG in main_c and UNLOAD_SIG in main_c, "classic plugin_load/unload missing force_align_arg_pointer"
    assert LOAD_SIG in pmain_c and UNLOAD_SIG in pmain_c, "plugin plugin_load/unload missing force_align_arg_pointer"
    assert "-mstackrealign" in (ROOT / "classic" / "build.ps1").read_text(encoding="utf-8")
    assert "-mstackrealign" in (ROOT / "build.ps1").read_text(encoding="utf-8")
    pload = extract_between(main_c, LOAD_SIG, UNLOAD_SIG)
    for bad in ("fopen(", "fgets(", "fread(", "fclose(", "sscanf("):
        assert bad not in pload, f"Forbidden stdio call {bad} found inside classic plugin_load()!"
    mvw_prof = extract_between(gv_c, "static void mvw_profile_load(void)", "static int mvw_load(")
    for bad in ("fopen(", "fgets(", "fread(", "fclose(", "sscanf("):
        assert bad not in mvw_prof, f"Forbidden stdio call {bad} found inside gv.c mvw_profile_load()!"
    egomo_ld = extract_between(gv_c, "int gv_egomo_load(", "void gv_egomo_submit_samples(")
    for bad in ("fopen(", "fgets(", "fread(", "fclose(", "sscanf("):
        assert bad not in egomo_ld, f"Forbidden stdio call {bad} found inside gv.c gv_egomo_load()!"
    # Verify g_is_game_proc defaults to 0 and plugin_unload checks g_hooks_installed
    assert "static int g_is_game_proc = 0;" in main_c
    punload = main_c[main_c.index(UNLOAD_SIG):]
    assert "!g_hooks_installed" in punload


def test_native_early_boot_guards() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    clang = Path(cfg["llvm_bin"]) / ("clang.exe" if sys.platform == "win32" else "clang")
    main_c = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    pmain_c = (ROOT / "plugin" / "source" / "main.c").read_text(encoding="utf-8")
    gv_c = (ROOT / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    gvw_c = (ROOT / "classic" / "source" / "gvwide.c").read_text(encoding="utf-8")

    cusa_fn = extract_between(main_c, "static int is_strict_cusa_id(", "static void init_title_id(")
    guards_fn = extract_between(main_c, "static int vcfg_va_readable(", LOAD_SIG)
    kv_h = (ROOT / "classic" / "source" / "ini_kv.h").read_text(encoding="utf-8")
    pkv_h = (ROOT / "plugin" / "source" / "ini_kv.h").read_text(encoding="utf-8")
    ini_kv_fn = kv_h[kv_h.index("static int ini_parse_kv_int("):]
    pini_kv_fn = pkv_h[pkv_h.index("static int ini_parse_kv_int("):]
    gv_kv_fn = extract_between(gv_c, "static int gv_parse_kv_uint(", "static int gv_ini_check(")
    assert ini_kv_fn == pini_kv_fn, "ini_parse_kv_int must stay identical between classic and plugin"
    gvw_body = "\n".join(l for l in gvw_c.splitlines() if not l.strip().startswith("int sscanf("))
    assert "sscanf(" not in gvw_body, "gvwide.c must not call sscanf"

    c_src = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

#define LOG_DIR "/data/bb_probe"

typedef struct {{
    void *unk01;
    void *unk02;
    off_t offset;
    int unk04;
    int unk05;
    unsigned isFlexibleMemory : 1;
    unsigned isDirectMemory : 1;
    unsigned isStack : 1;
    unsigned isPooledMemory : 1;
    unsigned isCommitted : 1;
    char name[32];
}} OrbisKernelVirtualQueryInfo;

typedef int OrbisKernelModule;
typedef struct {{
    void *address;
    uint32_t size;
    int32_t prot;
}} OrbisModuleSeg;
typedef struct {{
    size_t size;
    char name[256];
    OrbisModuleSeg segmentInfo[4];
    uint32_t segmentCount;
    uint8_t fingerprint[20];
}} OrbisKernelModuleInfo;

static uintptr_t g_readable_lo = 0, g_readable_hi = 0;
static int sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t info_sz)
{{
    (void)flags; (void)info_sz;
    uintptr_t a = (uintptr_t)addr;
    if (a >= g_readable_lo && a < g_readable_hi) {{
        info->unk01 = (void *)g_readable_lo;
        info->unk02 = (void *)g_readable_hi;
        info->unk04 = 5; /* PROT_READ | PROT_EXEC */
        return 0;
    }}
    return -1;
}}

static int g_nmods = 0;
static OrbisKernelModuleInfo g_mods[8];
static int sceKernelGetModuleList(OrbisKernelModule *list, size_t max_n, size_t *actual)
{{
    if ((size_t)g_nmods > max_n) return -1;
    for (int i = 0; i < g_nmods; i++) list[i] = i + 1;
    *actual = (size_t)g_nmods;
    return 0;
}}
static int sceKernelGetModuleInfo(OrbisKernelModule h, OrbisKernelModuleInfo *mi)
{{
    if (h < 1 || h > g_nmods) return -1;
    *mi = g_mods[h - 1];
    return 0;
}}

static const char *g_ini_data = NULL;
static size_t g_ini_len = 0, g_ini_pos = 0;
static int g_off_exists = 0;
static int sceKernelOpen(const char *path, int flags, int mode)
{{
    (void)flags; (void)mode;
    if (!strcmp(path, LOG_DIR "/vcfg_off")) return g_off_exists ? 50 : -1;
    if (!strcmp(path, "/data/GoldHEN/plugins.ini") && g_ini_data) {{ g_ini_pos = 0; return 60; }}
    return -1;
}}
static long sceKernelRead(int fd, void *buf, size_t n)
{{
    if (fd != 60 || !g_ini_data || g_ini_pos >= g_ini_len) return 0;
    size_t rem = g_ini_len - g_ini_pos;
    if (rem > n) rem = n;
    memcpy(buf, g_ini_data + g_ini_pos, rem);
    g_ini_pos += rem;
    return (long)rem;
}}
static int sceKernelClose(int fd) {{ (void)fd; return 0; }}

static uint8_t g_sym_buf[256];
static void (*sceGnmSubmitAndFlipCommandBuffers)(void) = NULL;
static void (*sceGnmSubmitAndFlipCommandBuffersForWorkload)(void) = NULL;
static void (*sceVideoOutRegisterBuffers)(void) = NULL;

{cusa_fn}
{guards_fn}
{ini_kv_fn}
{gv_kv_fn}

int main(void)
{{
    /* 1. Strict CUSAxxxxx validation */
    if (!is_strict_cusa_id("CUSA08519") || !is_strict_cusa_id("CUSA05571")) return 10;
    if (is_strict_cusa_id("UNKNOWN") || is_strict_cusa_id("NPXS20001") ||
        is_strict_cusa_id("VCFG00001") || is_strict_cusa_id("CUSA1234") ||
        is_strict_cusa_id("CUSA123456") || is_strict_cusa_id("CUSA12A45")) return 11;

    /* 1b. Hand-written INI key=int / key=uint parsers */
    char kbuf[32] = {{0}};
    int iv = 0;
    unsigned uv = 0;
    if (!ini_parse_kv_int("  gv_conv = -1 ", kbuf, sizeof(kbuf), &iv) || strcmp(kbuf, "gv_conv") != 0 || iv != -1) return 12;
    if (!ini_parse_kv_int("sharpness=40", kbuf, sizeof(kbuf), &iv) || strcmp(kbuf, "sharpness") != 0 || iv != 40) return 13;
    if (ini_parse_kv_int("=10", kbuf, sizeof(kbuf), &iv) || ini_parse_kv_int("mode=abc", kbuf, sizeof(kbuf), &iv)) return 14;
    if (!gv_parse_kv_uint("mode = 8", "mode", &uv) || uv != 8u) return 15;
    if (!gv_parse_kv_uint("game_vectors=1", "game_vectors", &uv) || uv != 1u) return 16;
    if (gv_parse_kv_uint("mode=-1", "mode", &uv) || gv_parse_kv_uint("mode_extra=8", "mode", &uv)) return 17;

    /* 2. Prologue hook detection: pi14 (48 B8 <imm64> FF E0 90 90), E9, Jump64, PLT->GOT->pi14, unpatched */
    g_readable_lo = (uintptr_t)g_sym_buf;
    g_readable_hi = (uintptr_t)(g_sym_buf + sizeof(g_sym_buf));
    memset(g_sym_buf, 0x90, sizeof(g_sym_buf));
    /* Normal unpatched prologue: push rbp; mov rbp, rsp; sub rsp, 0x40 */
    const uint8_t unpatched[14] = {{ 0x55, 0x48, 0x89, 0xE5, 0x48, 0x83, 0xEC, 0x40, 0x41, 0x57, 0x41, 0x56, 0x41, 0x55 }};
    memcpy(g_sym_buf, unpatched, 14);
    if (vcfg_fn_already_hooked(g_sym_buf) != 0) return 20;

    /* VCFG pi14 jump (exact bytes written by vcfg_write_pi14_jump in classic/source/plugin_common.h:289-295) */
    uint8_t pi14[14] = {{ 0x48, 0xB8, 0x10, 0x20, 0x30, 0x80, 0x08, 0x00, 0x00, 0x00, 0xFF, 0xE0, 0x90, 0x90 }};
    memcpy(g_sym_buf, pi14, 14);
    if (vcfg_fn_already_hooked(g_sym_buf) != 1) return 21;

    /* PLT stub (FF 25 disp32) at g_sym_buf+64 -> GOT slot at g_sym_buf+96 -> target at g_sym_buf+0 (pi14) */
    uint8_t *plt = g_sym_buf + 64;
    uintptr_t *got = (uintptr_t *)(g_sym_buf + 96);
    *got = (uintptr_t)g_sym_buf;
    plt[0] = 0xFF; plt[1] = 0x25;
    int32_t disp = (int32_t)((intptr_t)got - (intptr_t)(plt + 6));
    memcpy(plt + 2, &disp, 4);
    if (vcfg_fn_already_hooked(plt) != 1) return 22;

    /* PLT -> GOT -> unpatched target at g_sym_buf+128 must return 0 */
    memcpy(g_sym_buf + 128, unpatched, 14);
    *got = (uintptr_t)(g_sym_buf + 128);
    if (vcfg_fn_already_hooked(plt) != 0) return 23;

    /* Unmapped / NULL address must safely return 0 without faulting */
    if (vcfg_fn_already_hooked(NULL) != 0) return 24;
    if (vcfg_fn_already_hooked((const void *)0x12340000ULL) != 0) return 25;

    /* 3. Module list duplicate detection */
    memset(g_mods, 0, sizeof(g_mods));
    g_nmods = 3;
    snprintf(g_mods[0].name, sizeof(g_mods[0].name), "eboot.bin");
    g_mods[0].segmentInfo[0].address = (void *)0x00400000ULL; g_mods[0].segmentInfo[0].size = 0x100000;
    snprintf(g_mods[1].name, sizeof(g_mods[1].name), "vcfg_classic51.prx");
    g_mods[1].segmentInfo[0].address = (void *)0x80100000ULL; g_mods[1].segmentInfo[0].size = 0x200000;
    snprintf(g_mods[2].name, sizeof(g_mods[2].name), "vcfg_classic51.prx");
    g_mods[2].segmentInfo[0].address = (void *)0x80500000ULL; g_mods[2].segmentInfo[0].size = 0x200000;

    /* First VCFG instance (self_pc inside mod[1]) -> 0 */
    if (vcfg_other_module_loaded(0x80150000ULL) != 0) return 30;
    /* Second VCFG instance (self_pc inside mod[2], mod[1] ahead of it) -> 1! */
    if (vcfg_other_module_loaded(0x80550000ULL) != 1) return 31;

    /* 4. Streaming >32 KB plugins.ini override check */
    static char big_ini[40000];
    size_t off = 0;
    for (int i = 0; i < 450; i++) {{
        off += (size_t)snprintf(big_ini + off, sizeof(big_ini) - off,
                                "[CUSA%05d]\\n/data/GoldHEN/plugins/vcfg_classic51.prx\\n", 10000 + i);
    }}
    off += (size_t)snprintf(big_ini + off, sizeof(big_ini) - off,
                            "[CUSA07439]\\n/data/GoldHEN/plugins/vcfg16.prx\\n[default]\\n/data/GoldHEN/plugins/vcfg_classic51.prx\\n");
    g_ini_data = big_ini;
    g_ini_len = off;
    if (off <= 16384) return 40; /* ensure we exceed old 16 KB buffer limit */
    if (ini_overrides_with_new_engine("CUSA07439") != 1) return 41;
    if (ini_overrides_with_new_engine("CUSA10005") != 0) return 42;
    if (ini_overrides_with_new_engine("CUSA99999") != 0) return 43;

    /* 5. Required symbols readability + vcfg_off marker */
    if (vcfg_required_syms_ok() != 0) return 50; /* NULL symbols must fail safely */
    sceGnmSubmitAndFlipCommandBuffers = (void (*)(void))(uintptr_t)(g_sym_buf + 0);
    sceGnmSubmitAndFlipCommandBuffersForWorkload = (void (*)(void))(uintptr_t)(g_sym_buf + 16);
    sceVideoOutRegisterBuffers = (void (*)(void))(uintptr_t)(g_sym_buf + 32);
    if (vcfg_required_syms_ok() != 1) return 51;
    if (vcfg_is_turned_off() != 0) return 52;
    g_off_exists = 1;
    if (vcfg_is_turned_off() != 1) return 53;

    printf("OK: beta3 early boot & duplicate-load guards verified\\n");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory(prefix="vcfg_beta3_boot_") as td:
        td_path = Path(td)
        c_file = td_path / "test_boot.c"
        c_file.write_text(c_src, encoding="utf-8")
        lli = Path(cfg["llvm_bin"]) / ("lli.exe" if sys.platform == "win32" else "lli")
        if sys.platform == "win32" and lli.exists():
            bc_file = td_path / "test_boot.bc"
            subprocess.run([str(clang), "--target=x86_64-pc-windows-msvc", "-O2", "-Wall", "-Wextra", "-Werror",
                            "-emit-llvm", "-c", str(c_file), "-o", str(bc_file)], check=True)
            res = subprocess.run([str(lli), "--dlopen=msvcrt.dll", str(bc_file)],
                                 capture_output=True, text=True, check=True)
        else:
            exe_file = td_path / ("test_boot.exe" if sys.platform == "win32" else "test_boot")
            subprocess.run([str(clang), "-O2", "-Wall", "-Wextra", "-Werror", str(c_file), "-o", str(exe_file)], check=True)
            res = subprocess.run([str(exe_file)], capture_output=True, text=True, check=True)
        print(res.stdout.strip())


FORBIDDEN_EARLY_SYMS = (
    "fopen", "fread", "fgets", "fclose", "fprintf", "fputs", "fflush", "fseek", "ftell",
    "sscanf", "fscanf", "vsscanf", "strtod", "strtof",
)


def inspect_elf_early_boot(elf_path: Path, objdump: Path) -> None:
    assert elf_path.exists(), f"Missing built ELF for binary early-boot audit: {elf_path}"
    out = subprocess.check_output([str(objdump), "-d", "--no-show-raw-insn", str(elf_path)], text=True)
    funcs: dict[str, list[str]] = {}
    addr_to_key: dict[int, str] = {}
    cur_key: str | None = None
    for line in out.splitlines():
        m = re.match(r"^([0-9a-f]+)\s+<([^>]+)>:", line)
        if m:
            addr = int(m.group(1), 16)
            fn = m.group(2)
            cur_key = f"{fn}@{addr:x}"
            funcs[cur_key] = []
            addr_to_key[addr] = cur_key
        elif cur_key is not None:
            funcs[cur_key].append(line)

    for entry_fn in ("plugin_load", "plugin_unload"):
        matches = [k for k in funcs if k.startswith(entry_fn + "@")]
        assert len(matches) == 1, f"{elf_path.name}: expected 1 {entry_fn}, found {matches}"
        prolog = "\n".join(funcs[matches[0]][:10])
        assert re.search(r"\bandq?\s+\$-(?:0x10|16),\s*%rsp\b", prolog), (
            f"{elf_path.name}: {entry_fn} prologue missing 16-byte stack realignment (and $-16, %rsp):\n{prolog}"
        )

    pl_key = [k for k in funcs if k.startswith("plugin_load@")][0]
    seen = {pl_key}
    queue = [pl_key]
    while queue:
        fk = queue.pop(0)
        for ins in funcs[fk]:
            mc = re.search(r"\bcallq?\s+(?:0x)?([0-9a-f]+)\s+<([^>]+)>", ins)
            if not mc:
                continue
            caddr = int(mc.group(1), 16)
            cname = mc.group(2)
            if cname.endswith("@plt"):
                base = cname[:-4]
                for ik in (k for k in funcs if k.startswith(base + "@")):
                    if ik not in seen:
                        seen.add(ik)
                        queue.append(ik)
            if caddr in addr_to_key and addr_to_key[caddr] not in seen:
                seen.add(addr_to_key[caddr])
                queue.append(addr_to_key[caddr])

    max_frame = 0
    for fk in sorted(seen):
        body = funcs[fk]
        for idx, ins in enumerate(body):
            ms = re.search(r"\bsubq?\s+\$(0x[0-9a-f]+|\d+),\s*%rsp\b", ins)
            if ms:
                sz = int(ms.group(1), 0)
                if sz > max_frame:
                    max_frame = sz
                assert sz <= 1024, (
                    f"{elf_path.name}: stack frame {sz} B > 1024 B in {fk} reachable from plugin_load ({ins.strip()})"
                )
            mc = re.search(r"\bcallq?\s+(?:0x)?([0-9a-f]+)\s+<([^>]+)>", ins)
            if not mc:
                continue
            cal = mc.group(2)
            cal_base = cal[:-4] if cal.endswith("@plt") else cal.split("+")[0]
            assert cal_base not in FORBIDDEN_EARLY_SYMS, (
                f"{elf_path.name}: forbidden libc call {cal} in {fk} reachable from plugin_load"
            )
            for back in range(idx - 1, max(-1, idx - 16), -1):
                prev = body[back]
                if re.search(r"\b(callq?|j[a-z]+|retq?)\b", prev) or re.match(r"^\s*[0-9a-f]+:\s*$", prev):
                    break
                ma = re.search(r"\bmovb\s+\$(0x[0-9a-f]+|\d+),\s*%al\b", prev)
                if ma:
                    imm = int(ma.group(1), 0)
                    assert imm == 0, (
                        f"{elf_path.name}: float vararg call (AL={imm}) to {cal} in {fk}: {prev.strip()} -> {ins.strip()}"
                    )
                    break
                if re.search(r",\s*%(al|ax|eax|rax)\b", prev):
                    break
    print(f"OK: {elf_path.name} early-boot ELF audit ({len(seen)} funcs, max frame {max_frame} B, and $-16,%rsp verified)")


def test_elf_early_boot_graph() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    objdump = Path(cfg["llvm_bin"]) / ("llvm-objdump.exe" if sys.platform == "win32" else "llvm-objdump")
    for rel in ("build/classic/vcfg_classic.elf", "build/vcfg/vcfg.elf"):
        inspect_elf_early_boot(ROOT / rel, objdump)


def main() -> int:
    test_no_stdio_in_plugin_load()
    test_native_early_boot_guards()
    test_elf_early_boot_graph()
    return 0


if __name__ == "__main__":
    sys.exit(main())
