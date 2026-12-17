#!/usr/bin/env python3
"""The dev-only pad hook (classic/source/main.c, 'padhook core', VCFG_DEV_REMOTE builds) on the host.

 0. source guards: everything named padhook / pad_hook lies inside '#if VCFG_DEV_REMOTE' (a public build has none of
    it); the install looks for LOG_DIR/pad_hook before it touches anything and runs after the other hooks; a function
    is hooked only after padhook_prologue_bad said 0; the hooks never call a twin (Ext) function; the poll thread
    asks padhook_poll_yields before it reads.
 1. prologue check, with the GoldHEN SDK's own disassembler (HDE64.c): ordinary prologues (frame set-up, register
    saves, the stack guard read through fs:) are accepted, with whole instructions covering at least 14 bytes;
    a relative jump or call, a RIP-relative operand, a return / trap / ud2, an indirect jump or call (another
    plugin's hook, our own pi14 jump) anywhere in the first 14 bytes are refused, with the offset.
 2. whatever the check accepts, the installer's own pi14 test (vcfg_can_patch_pi14, plugin_common.h) accepts too,
    with the same size: an accepted function is always hooked by the 14-byte absolute jump, and its stub is a
    plain copy of position-independent instructions.
 3. the poll gives way only while the hook is on and a game read came through it less than 1 s ago, and never
    while a recording that chose the poll as its source is running.
"""
import json
import os
import pathlib

import subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
OUT = ROOT / "build" / "tests" / "padhook"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(CFG["llvm_bin"])
SDK = pathlib.Path(CFG["goldhen_sdk"])

src = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
common = (ROOT / "classic" / "source" / "plugin_common.h").read_text(encoding="utf-8")

# 0. source guards
stack = []   # per open #if: True when this branch is inside '#if VCFG_DEV_REMOTE'
for no, line in enumerate(src.splitlines(), 1):
    s = line.strip()
    if s.startswith("#if"):
        stack.append(s == "#if VCFG_DEV_REMOTE")
    elif s.startswith("#el"):
        stack[-1] = False
    elif s.startswith("#endif"):
        stack.pop()
    elif ("padhook" in line or "/pad_hook" in line) and not any(stack):
        raise AssertionError(f"main.c:{no} uses the pad hook outside '#if VCFG_DEV_REMOTE': {s}")
assert not stack
inst = src[src.index("static void padhook_install(void)"):]
inst = inst[:inst.index("\n}\n")]
assert inst.index('sceKernelStat(LOG_DIR "/pad_hook"') < inst.index("padhook_try(")
assert src.index('STAGE("hooks installed");') < src.index("    padhook_install();")
tri = src[src.index("static int padhook_try("):]
tri = tri[:tri.index("\n}\n")]
assert tri.index("padhook_prologue_bad(") < tri.index("vcfg_hook_install(")
for name in ("padhook_read_state", "padhook_read"):
    body = src[src.index(f"static int32_t {name}("):]
    body = body[:body.index("\n}\n")]
    assert "Ext" not in body and body.count("pad_menu_step(") == 1 and "slot >= 0" in body
poll = src[src.index("static void *pad_poll_thread(void *arg)"):]
poll = poll[:poll.index("\n}\n")]
assert poll.index("padhook_poll_yields(") < poll.index("REM_REC(REM_POLL")
assert "g_padhook_poll_tid, scePthreadGetthreadid()" in poll

block = src[src.index("/* padhook core */"):src.index("/* end padhook core */")]
l2 = common[common.index("static inline int vcfg_is_l2_thunk"):common.index("static inline void vcfg_build_stub")]
pi14 = l2 + common[common.index("static inline int vcfg_can_patch_pi14"):common.index("static inline void vcfg_write_pi14_jump")]

C = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "HDE64.h"
#define ASSERT(x) do { if (!(x)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
''' + block + pi14 + r'''
/* a vector is 'bytes' followed by int3 padding, so a check that runs past it stops on a trap */
static int check(const char *hex, size_t *len, size_t *at)
{
    static uint8_t b[64];
    size_t n = 0;
    memset(b, 0xCC, sizeof(b));
    for (const char *p = hex; p[0] && p[1]; ) {
        if (*p == ' ') { p++; continue; }
        unsigned v; sscanf(p, "%2x", &v); b[n++] = (uint8_t)v; p += 2;
    }
    int r = padhook_prologue_bad(b, 14, len, at);
    if (r == 0) {   /* 2: the installer takes its pi14 path for the same bytes */
        size_t ins = 0;
        ASSERT(vcfg_can_patch_pi14((uint64_t)(uintptr_t)b, "t", &ins) == 1 && ins == *len);
    }
    return r;
}
int main(void)
{
    size_t len = 0, at = 0;
    /* 1. accepted */
    ASSERT(check("55 4889e5 4157 4156 53 4883ec18 4889fb", &len, &at) == 0 && len == 16);
    ASSERT(check("55 4889e5 4883ec20 64488b042528000000", &len, &at) == 0 && len == 17);   /* fs:[0x28] is absolute */
    ASSERT(check("48895c2408 4889742410 48897c2418", &len, &at) == 0 && len == 15);
    /* 1. refused: a thunk that sets a flag and jumps (what the Ext twins are believed to look like) */
    ASSERT(check("31c9 e910000000", &len, &at) == 2 && at == 2);
    ASSERT(check("b901000000 e900000000", &len, &at) == 2 && at == 5);
    ASSERT(check("e900100000 90909090909090909090", &len, &at) == 2 && at == 0);          /* another plugin's E9 hook */
    ASSERT(check("55 e800000000 4889e5 4883ec10", &len, &at) == 2 && at == 1);
    ASSERT(check("55 4889e5 7505 4883ec10 90909090", &len, &at) == 2 && at == 4);
    ASSERT(check("55 0f8410000000 4883ec10 9090", &len, &at) == 2 && at == 1);
    ASSERT(check("55 488b0500100000 4889e5 9090", &len, &at) == 3 && at == 1);            /* mov rax,[rip+x] */
    ASSERT(check("488d0d00000000 55 4889e5 909090", &len, &at) == 3 && at == 0);          /* lea rcx,[rip] */
    ASSERT(check("ff2500000000 1122334455667788", &len, &at) == 3 && at == 0);            /* jmp [rip]: SDK x64 jump */
    ASSERT(check("48b81122334455667788 ffe0 9090", &len, &at) == 5 && at == 10);         /* our own pi14 jump */
    ASSERT(check("55 4889e5 ffd0 4883ec10 909090", &len, &at) == 5 && at == 4);           /* call rax */
    ASSERT(check("31c0 c3", &len, &at) == 4 && at == 2);
    { int r = check("55 0f0b", &len, &at); ASSERT(r != 0 && at == 1);                     /* ud2 */
      printf("  ud2 -> reason %d at +%u\n", r, (unsigned)at); }
    ASSERT(check("55 4889e5 0f05 90909090909090", &len, &at) == 4 && at == 4);            /* syscall */
    ASSERT(check("4889f8", &len, &at) == 4 && at == 3);                                   /* runs into the padding */
    ASSERT(check("06 909090909090909090909090909090", &len, &at) == 1 && at == 0);       /* invalid in 64-bit */
    { int r = check("c5f877 909090909090909090909090", &len, &at); ASSERT(r != 0);        /* VEX: never accepted */
      printf("  VEX vzeroupper -> reason %d at +%u\n", r, (unsigned)at); }
    /* 3. the poll gives way */
    ASSERT(!padhook_poll_yields(0, 5000000u, 4900000u, 0));          /* hook off */
    ASSERT(!padhook_poll_yields(1, 5000000u, 0u, 0));                /* no game read through the hook yet */
    ASSERT(padhook_poll_yields(1, 5000000u, 4500000u, 0));           /* a game read 0.5 s ago */
    ASSERT(!padhook_poll_yields(1, 5000000u, 3500000u, 0));          /* 1.5 s ago: the game stopped reading */
    ASSERT(!padhook_poll_yields(1, 5000000u, 4999000u, 1));          /* a recording takes the poll as its source */
    ASSERT(padhook_poll_yields(1, 5000000u, 5000100u, 0));           /* the read is newer than the poll's clock */
    /* the thunks seen on the owner's console 2026-11-18 (bytes from the PADHOOK: REFUSED line) */
    {
        static const uint8_t rs[16] = { 0x31,0xd2,0xe9,0x49,0xec,0xff,0xff,0x90,0x90,0x90,0x90,0x90,0x90,0x90,0x90,0x90 };
        static const uint8_t rd[16] = { 0x31,0xc9,0xe9,0xe9,0xed,0xff,0xff,0x90,0x90,0x90,0x90,0x90,0x90,0x90,0x90,0x90 };
        static const uint8_t rse[16] = { 0xba,0x01,0x00,0x00,0x00,0xe9,0x26,0xec,0xff,0xff,0x90,0x90,0x90,0x90,0x90,0x90 };
        int64_t d = 0;
        if (!padhook_thunk(rs, 0xD2, &d) || d != 7 + (int64_t)(int32_t)0xffffec49) { printf("FAILED thunk ReadState %lld\n", (long long)d); return 1; }
        if (!padhook_thunk(rd, 0xC9, &d) || d != 7 + (int64_t)(int32_t)0xffffede9) { printf("FAILED thunk Read %lld\n", (long long)d); return 1; }
        if (padhook_thunk(rs, 0xC9, &d) || padhook_thunk(rd, 0xD2, &d) || padhook_thunk(rse, 0xD2, &d)) { printf("FAILED thunk: wrong register or the Ext twin accepted\n"); return 1; }
        uint8_t x[16]; memcpy(x, rs, 16); x[9] = 0xC3;            /* something after the jump that is not padding */
        if (padhook_thunk(x, 0xD2, &d)) { printf("FAILED thunk: bytes after the jump are not nops\n"); return 1; }
        memcpy(x, rs, 16); x[2] = 0xEB;
        if (padhook_thunk(x, 0xD2, &d)) { printf("FAILED thunk: not a near jump\n"); return 1; }
        memcpy(x, rs, 16); x[3] = 0xf9; x[4] = x[5] = x[6] = 0xff;   /* a jump to itself: distance 0 */
        if (padhook_thunk(x, 0xD2, &d)) { printf("FAILED thunk: zero distance\n"); return 1; }
    }
    printf("test_padhook: source guards, prologue check (accepts %d, refuses 17), same as the pi14 installer, poll yields: OK\n", 3);
    return 0;
}
'''
OUT.mkdir(parents=True, exist_ok=True)
cf = OUT / "padhook.c"
cf.write_text(C, encoding="utf-8")
cc = [str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-w", "-emit-llvm", "-c", f"-I{SDK / 'include'}"]
subprocess.run(cc + [str(cf), "-o", str(OUT / "padhook.bc")], check=True)
subprocess.run(cc + [str(SDK / "source" / "HDE64.c"), "-o", str(OUT / "hde64.bc")], check=True)
subprocess.run([str(LLVM / "llvm-link.exe"), str(OUT / "padhook.bc"), str(OUT / "hde64.bc"), "-o", str(OUT / "all.bc")], check=True)
subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(OUT / "all.bc")], check=True)
