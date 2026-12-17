#!/usr/bin/env python3
"""vctl (tools/vctl/vctl.c): host tests of the one-command console control payload.

The real core runs on the host with mocked syscalls (open/write/close of the log, getpid, dynlib load 594, dlsym 591)
and mocked launch-service functions; the command is put into the core's own slot (vc_slot) before each run, as the PC
writes it into its copy of vctl.bin. Design under test (after four reviews, 2026-11-18): the payload reads no memory
of the system and asks the kernel nothing about it; the two unexported functions are reached by the distance the
launcher measured in its own process and the PC passes in the command.
 1. source guards: only syscalls 4/5/6/20/202/591/594 (no read, no unlink, no 593 module info, no exit, sockets,
    fork); in the
    core no byte is read through a pointer to system code (no 'code[' / 'cand[' scan left); the entry realigns the
    stack and returns; the binary on disk is the one built from this source (source and binary sha256 recorded by the
    build in the tracked file tools/vctl/BUILD.sha256), and the slot marker is in it exactly once, at the recorded
    offset.
 2. probe: resolves names, calls nothing, answers with the request number.
 3. the console's case (only sceSystemService* names exported) with the launcher's distance: the initializer is
    called at exported + rel - 0x20, launch at exported + rel, with the title and the 24-byte block; kill goes to
    sceSystemServiceKillApp(id, -1, 0, 0) only when the running app id is the given one.
 4. a refused initializer: nothing else is called. Distance 00000000: only exported names are used.
 5. refused without any call: unknown verbs, bad title ids, missing / extra fields, bad app ids and user ids,
    distances the launcher's search could not have produced, text after the line, an over-long line, an empty slot.
 6. the slot still holds the marker (the PC never filled it): refused, nothing called; a slot with no NUL in its 128
    bytes, or with bytes after the NUL: refused.
 7. the library cannot be loaded / a name is missing: logged, nothing called.
"""
import hashlib
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRCP = ROOT / "tools" / "vctl" / "vctl.c"
SRC = SRCP.read_text(encoding="utf-8")
OUT = ROOT / "build" / "tests" / "vctl"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])

a = SRC.index("/* vctl core */")
b = SRC.index("/* end vctl core */")
CORE = SRC[a:b]

# 1. source guards
nums = sorted({int(n) for n in re.findall(r"VC_SYS\((\d+),", CORE)})
assert nums == [4, 5, 6, 20, 202, 591, 594], nums
assert "vctl_cmd" not in SRC and "VC_SYS(3," not in SRC and "VC_SYS(10," not in SRC
tail = SRC[b:]
assert "force_align_arg_pointer" in tail and "noreturn" not in SRC
for bad in ("socket", "fork", "/dev/", "exit(", "code[", "cand[", "0xE8", "VcModInfo", "unsigned char *"):
    assert bad not in CORE, bad       # no byte pointer at all in the core: nothing can be read through one

C = r'''
#define VC_HOST_TEST 1
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#define ASSERT(x) do { if (!(x)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
''' + CORE + r'''
#define SL ((void *)0x7000004600ull)          /* where the mock 'exports' sceSystemServiceLaunchApp */
static char g_log[4096]; static int g_logn;
static int g_lib_ok = 1, g_only_sys = 1, g_no_sl, g_init_ret;
static int n_init, n_launch, n_appid, n_kill, g_running_id, g_kill_arg, g_sk_opt, g_sk_method, g_sk_reason;
static void *g_init_at, *g_launch_at;
static char g_l_title[16]; static unsigned char g_l_blk[24];
static int o_init(void *fn) { n_init++; g_init_at = fn; return g_init_ret; }
static int o_launch(void *fn, const char *t, void *p)
{ n_launch++; g_launch_at = fn; strncpy(g_l_title, t, 15); memcpy(g_l_blk, p, 24); return 0x60000123; }
static int m_appid(const char *t) { n_appid++; ASSERT(strlen(t) == 9); return g_running_id; }
static int m_kill(int id) { n_kill++; g_kill_arg = id; g_sk_opt = 77; return 0; }
static int m_big(void) { n_appid++; return g_running_id; }
static int m_sk(int id, int opt, int method, int reason) { n_kill++; g_kill_arg = id; g_sk_opt = opt; g_sk_method = method; g_sk_reason = reason; return 0; }
static int64_t msys(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err)
{
    (void)a4; (void)a5; (void)a6;
    *err = 0;
    switch (n) {
    case 20: return 45;
    case 202: *err = 1; return -1;
    case 5:
        if (!strcmp((const char *)a1, "/data/bb_probe/vctl.txt")) { ASSERT(a2 == 0x601); return 7; }
        ASSERT(0); return -1;
    case 4: ASSERT(a1 == 7); ASSERT(g_logn + a3 < (int64_t)sizeof(g_log)); memcpy(g_log + g_logn, (void *)a2, (size_t)a3); g_logn += (int)a3; g_log[g_logn] = 0; return a3;
    case 6: return 0;
    case 594:
        ASSERT(!strcmp((const char *)a1, "/system/common/lib/libSceSystemService.sprx"));
        if (!g_lib_ok) { *err = 2; return -1; }
        *(int *)a3 = 147; return 0;
    case 591: {
        ASSERT(a1 == 147);
        const char *s = (const char *)a2; void **o = (void **)a3;
        if (!strncmp(s, "sceLncUtil", 10)) {
            if (g_only_sys) { *err = 3; return -1; }
            if (!strcmp(s, "sceLncUtilInitialize")) { *o = (void *)0x1111; return 0; }
            if (!strcmp(s, "sceLncUtilLaunchApp")) { *o = (void *)0x2222; return 0; }
            if (!strcmp(s, "sceLncUtilGetAppId")) { *o = (void *)m_appid; return 0; }
            if (!strcmp(s, "sceLncUtilKillApp")) { *o = (void *)m_kill; return 0; }
        }
        if (!strcmp(s, "sceSystemServiceLaunchApp")) { if (g_no_sl) { *err = 3; return -1; } *o = SL; return 0; }
        if (!strcmp(s, "sceSystemServiceGetAppIdOfBigApp")) { *o = (void *)m_big; return 0; }
        if (!strcmp(s, "sceSystemServiceKillApp")) { *o = (void *)m_sk; return 0; }
        ASSERT(0); return -1; }
    }
    printf("unexpected syscall %lld\n", (long long)n); exit(1);
}
static const VcOps OPS = { msys, o_init, o_launch };
#define MARK "@VCTL-COMMAND-SLOT@"
static void go(void)
{
    g_logn = 0; g_log[0] = 0; n_init = n_launch = n_appid = n_kill = 0; g_kill_arg = -1; g_init_at = g_launch_at = NULL;
    g_sk_opt = 0;
    ASSERT(vc_main(&OPS) == 0);
}
/* as the PC does it: the line (at most 127 bytes) and NUL padding over the whole slot */
static void run(const char *cmd)
{
    size_t l = strlen(cmd); if (l > VC_SLOT - 1) l = VC_SLOT - 1;
    memset(vc_slot, 0, VC_SLOT); memcpy(vc_slot, cmd, l);
    go();
}
#define CALLS (n_init + n_launch + n_appid + n_kill)
#define REL "000012b0"      /* the owner's firmware: 0x58b0 - 0x4600 */
int main(void)
{
    g_running_id = 0x60000555;
    /* 2 */
    run("0000aa01 probe\n");
    ASSERT(strstr(g_log, "RESULT VCTL-PROBE-OK") && CALLS == 0 && strstr(g_log, "vctl pid 45"));
    ASSERT(strstr(g_log, "init no, launch no, appid no, kill no") && strstr(g_log, "sys launch yes, big app id yes, sys kill yes"));
    ASSERT(strstr(g_log, "req 0000aa01 ") && strstr(g_log, "\nEND 0000aa01\n") && strstr(g_log, "not used by probe"));
    g_no_sl = 1; run("0000aa02 probe");
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-PROBE-MISSING") && strstr(g_log, "sys launch no"));
    g_no_sl = 0;
    /* 3 */
    run("0000aa03 launch CUSA08519 338610117 " REL "\n");
    ASSERT(n_init == 1 && n_launch == 1 && n_kill == 0 && n_appid == 0 && !strcmp(g_l_title, "CUSA08519"));
    ASSERT(g_launch_at == (void *)0x70000058b0ull && g_init_at == (void *)0x7000005890ull);
    { uint32_t w[6]; memcpy(w, g_l_blk, 24); ASSERT(w[0] == 24u && w[1] == 338610117u && w[2] == 0 && w[3] == 0 && w[4] == 0 && w[5] == 0); }
    ASSERT(strstr(g_log, "RESULT VCTL-LAUNCHED 0x60000123") && strstr(g_log, "taken, +0x000012b0") && strstr(g_log, "\nEND 0000aa03\n"));
    run("0000aa04 kill CUSA08519 60000555 " REL "\r\n");
    ASSERT(n_init == 1 && g_init_at == (void *)0x7000005890ull && n_appid == 1 && n_kill == 1 && g_kill_arg == 0x60000555);
    ASSERT(g_sk_opt == -1 && g_sk_method == 0 && g_sk_reason == 0 && n_launch == 0 && strstr(g_log, "RESULT VCTL-KILLED"));
    run("0000aa05 kill CUSA08519 60000556 " REL);                 /* another app is in front: nothing closed */
    ASSERT(n_appid == 1 && n_kill == 0 && strstr(g_log, "RESULT VCTL-KILL-REFUSED") && strstr(g_log, "nothing closed"));
    g_running_id = (int)0x80940031;
    run("0000aa06 kill CUSA08519 60000555 " REL);
    ASSERT(n_appid == 1 && n_kill == 0 && strstr(g_log, "RESULT VCTL-NOTRUNNING"));
    run("0000aa07 appid CUSA08519 " REL);
    ASSERT(n_appid == 1 && n_kill == 0 && n_launch == 0 && strstr(g_log, "RESULT VCTL-APPID 0x80940031"));
    g_running_id = 0x60000555;
    /* 4 */
    g_init_ret = (int)0x80940005;
    run("0000aa08 launch CUSA08519 338610117 " REL);
    ASSERT(n_init == 1 && n_launch == 0 && n_kill == 0 && n_appid == 0 && strstr(g_log, "RESULT VCTL-INIT-REFUSED"));
    run("0000aa09 kill CUSA08519 60000555 " REL);
    ASSERT(n_init == 1 && n_kill == 0 && n_appid == 0 && strstr(g_log, "RESULT VCTL-INIT-REFUSED"));
    g_init_ret = 0;
    run("0000aa0a launch CUSA08519 338610117 00000000");          /* no distance: the exported function, no initializer */
    ASSERT(n_init == 0 && n_launch == 1 && g_launch_at == SL && strstr(g_log, "sceSystemServiceLaunchApp -> ") && strstr(g_log, ": not used"));
    run("0000aa0b kill CUSA08519 60000555 00000000");
    ASSERT(n_init == 0 && n_kill == 1 && g_kill_arg == 0x60000555);
    g_only_sys = 0;                                               /* a firmware that exports the names: they win */
    run("0000aa0c launch CUSA08519 338610117 " REL);
    ASSERT(n_init == 1 && n_launch == 1 && g_init_at == (void *)0x1111 && g_launch_at == (void *)0x2222 && strstr(g_log, ": not used"));
    run("0000aa0d kill CUSA08519 60000555 " REL);
    ASSERT(n_kill == 1 && g_kill_arg == 0x60000555 && g_sk_opt == 77);       /* the title-bound kill by name */
    g_only_sys = 1;
    /* 5 */
    static const char *bad[] = {
        "0000aa10 reboot", "", "0000aa10 launch cusa08519 1 " REL, "0000aa10 launch CUSA085190 1 " REL, "0000aa10 launch ../../x 1 " REL,
        "0000aa10 kill CUSA0851 60000555 " REL, "0000aa10 launch CUSA08519 " REL, "0000aa10 launch CUSA08519 0 " REL,
        "0000aa10 launch CUSA08519 -5 " REL, "0000aa10 launch CUSA08519 99999999999 " REL, "0000aa10 kill", "0000aa10 launch  CUSA08519 1 " REL,
        "probe", "kill CUSA08519 60000555 " REL, "0000AA10 probe", "0000aa1 probe", "0000aa10 probe x", "0000aa10 probe ", " 0000aa10 probe",
        "0000aa10 appid CUSA08519", "0000aa10 appid CUSA08519 1 " REL, "0000aa10 kill CUSA08519 " REL, "0000aa10 kill CUSA08519 60000555",
        "0000aa10 kill CUSA08519 6000055 " REL, "0000aa10 kill CUSA08519 0x600005 " REL, "0000aa10 kill CUSA08519 80940031 " REL,
        "0000aa10 kill CUSA08519 00000000 " REL, "0000aa10 kill CUSA08519 60000555 " REL " x", "0000aa10 launch CUSA08519 12x " REL,
        "0000aa10 launch CUSA08519 1", "0000aa10 launch ABCD08519 1 " REL, "0000aa10 probe\n0000aa11 kill CUSA08519 60000555 " REL "\n",
        "0000aa10 probe\tx", "0000aa10 scan", "0000aa10 scan x",
        /* distances the launcher's search cannot have produced */
        "0000aa10 launch CUSA08519 1 00000820", "0000aa10 launch CUSA08519 1 00003060", "0000aa10 launch CUSA08519 1 000012b8",
        "0000aa10 launch CUSA08519 1 ffffffe0", "0000aa10 launch CUSA08519 1 12b0", "0000aa10 launch CUSA08519 1 000012B0",
        "0000aa10 kill CUSA08519 60000555 00100000", "0000aa10 appid CUSA08519 00000010",
        "0000aa10 kill CUSA08519 60000555 000012b0 and a very long tail that does not fit into the command buffer at all......",
        NULL };
    int nbad = 0;
    for (int i = 0; bad[i]; i++, nbad++) { run(bad[i]); if (CALLS != 0 || !strstr(g_log, "RESULT VCTL-REFUSED")) { printf("bad[%d] '%s'\n%s", i, bad[i], g_log); ASSERT(0); } }
    memset(vc_slot, 0, VC_SLOT); go();                            /* an empty slot */
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-REFUSED not a whole known command") && strstr(g_log, "\nEND -\n"));
    /* 6 */
    memset(vc_slot, 0, VC_SLOT); memcpy(vc_slot, MARK, strlen(MARK)); go();      /* as built: the PC never filled it */
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-REFUSED no command in this payload, nothing called") && strstr(g_log, "\nEND -\n"));
    run(MARK "0000aa20 probe");
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-REFUSED no command in this payload"));
    memset(vc_slot, 'a', VC_SLOT); memcpy(vc_slot, "0000aa21 probe", 14); go();  /* no NUL in the 128 bytes */
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-REFUSED not a whole known command"));
    memset(vc_slot, 0, VC_SLOT); memcpy(vc_slot, "0000aa22 probe", 14); vc_slot[VC_SLOT - 1] = 'x'; go();  /* bytes after the NUL */
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-REFUSED not a whole known command"));
    { char l127[VC_SLOT]; memset(l127, 'x', VC_SLOT - 1); l127[VC_SLOT - 1] = 0; run(l127);     /* longest possible line */
      ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-REFUSED not a whole known command")); }
    run("0000aa23 kill CUSA08519 60000555 " REL);                  /* the slot works again after all that */
    ASSERT(n_kill == 1 && strstr(g_log, "RESULT VCTL-KILLED"));
    /* 7 */
    g_lib_ok = 0;
    run("0000aa30 launch CUSA08519 338610117 " REL);
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-NOLIB") && strstr(g_log, "\nEND 0000aa30\n"));
    g_lib_ok = 1; g_no_sl = 1;
    run("0000aa31 launch CUSA08519 338610117 " REL);              /* no exported function: no address to count from */
    ASSERT(CALLS == 0 && strstr(g_log, "RESULT VCTL-NOSYM") && strstr(g_log, "launch no"));
    g_no_sl = 0;
    printf("test_vctl: probe, launch / kill / appid by the launcher's distance, refused init, exported names, %d refused "
           "lines, empty / unfilled / unterminated slot, missing library and name: OK\n", nbad);
    return 0;
}
'''
OUT.mkdir(parents=True, exist_ok=True)
cf = OUT / "vctl_host.c"
cf.write_text(C, encoding="utf-8")
bc = OUT / "vctl_host.bc"
subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-w", "-emit-llvm", "-c", str(cf), "-o", str(bc)],
               check=True)
subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)

# the binary on disk is the one the build made from this source: both hashes and the slot offset are in a tracked file
lines = [ln.split() for ln in (ROOT / "tools" / "vctl" / "BUILD.sha256").read_text(encoding="ascii").splitlines() if ln.strip()]
assert [ln[1] for ln in lines] == ["vctl.c", "vctl.bin", "slot"] and all(len(ln) == 2 for ln in lines), lines
rec = {name: val for val, name in lines}
assert rec["vctl.c"] == hashlib.sha256(SRCP.read_bytes()).hexdigest(), "tools/vctl/BUILD.sha256 is of another vctl.c: run tools/vctl/build.ps1"
assert rec["slot"].isdigit(), rec["slot"]
slot = int(rec["slot"])
binp = ROOT / "build" / "vctl" / "vctl.bin"
if binp.exists():
    data = binp.read_bytes()
    assert hashlib.sha256(data).hexdigest() == rec["vctl.bin"], "build/vctl/vctl.bin is not the recorded build: run tools/vctl/build.ps1"
    assert data[:4] == bytes([0x55, 0x48, 0x89, 0xE5]), data[:4].hex()   # push rbp; mov rbp, rsp: the entry is at offset 0
    mark = b"@VCTL-COMMAND-SLOT@"
    assert data.count(mark) == 1 and data.find(mark) == slot, (data.count(mark), data.find(mark), slot)
    assert slot + 128 <= len(data) and data[slot:slot + 128] == mark + bytes(128 - len(mark))
    print(f"vctl.bin: {len(data)} bytes, entry at offset 0, sha256 {rec['vctl.bin'][:16]}... = the recorded build of this "
          f"source, command slot marker once at offset {slot}")
else:
    print("build/vctl/vctl.bin is not built here: binary hash and slot not checked")
