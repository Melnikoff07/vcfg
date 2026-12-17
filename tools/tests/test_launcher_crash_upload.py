#!/usr/bin/env python3
"""Crash upload names the console and the plugin version (GitHub issue #10, tester logs).

- classic crash_sig_handler writes "  console_id: XXXXXXXX" (the launcher's VCFG ID, upper case) and
  "  plugin_version: <VCFG_TRACE_VERSION>" into crash-<CUSA>.txt, in the same write as BUILD and FAULT_ADDR;
- the launcher's crash upload header carries "Console: <VCFG ID>" and "Plugin: <version>" (from the crash file,
  else its own version with a "(launcher version)" label) and sends X-VCFG-Console;
- crash_plugin_version() (the real function, compiled for the host) reads the version from the crash file.
The server side (file name {ts}_{kind}_{cid}_{pluginver}_{digest}.txt) is tested in tools/telemetry_server/tests.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")
HOOKS = (ROOT / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8")


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, a
    e = src.find(b, s)
    assert e > s, b
    return src[s:e]


def check_sources() -> None:
    h = between(HOOKS, "static void crash_sig_handler(", "VM_QUERY(si_addr)")
    w = between(h, "crash_write_both(fd_c, fd_b,", ");\n")
    assert '"  BUILD: version=" VCFG_TRACE_VERSION' in w
    assert '"  console_id: %s\\n"' in w and '"  plugin_version: " VCFG_TRACE_VERSION "\\n"' in w
    assert w.index("BUILD: version=") < w.index("console_id:") < w.index("plugin_version:") < w.index("FAULT_ADDR")
    assert 'char cid_up[17] = "unknown";' in h and "g_vs.cid[k] - 32" in h, "upper-case VCFG ID, 'unknown' without one"

    crash = between(MAIN, "static void check_auto_send_crashes(App *a)", "\n}\n")
    assert "crash_plugin_version(cb, cn, pver, sizeof(pver));" in crash
    assert "crash_plugin_version(cb, cn, pver, sizeof(pver));\n        free(cb);" in crash, "read before the buffer is freed"
    assert '"VCFG AUTO CRASH REPORT\\nTitle: %s\\nVersion: %s\\nConsole: %s\\n"' in crash
    assert 'a->console_id[0] ? a->console_id : "unknown"' in crash
    assert 'bprintf(&b, "Plugin: %s\\n", pver);' in crash
    assert 'bprintf(&b, "Plugin: %s (launcher version)\\n", VCFG_VERSION);' in crash
    assert '"crash", a->console_id, b.b' in crash, "X-VCFG-Console on the crash upload"
    assert '"manual", a->console_id, r.b' in MAIN, "X-VCFG-Console on the manual upload"
    rep = between(MAIN, "static int net_send_report(", "\n}\n")
    assert "cid, NULL, body, len" in rep


C_MAIN = r"""
#include <stdio.h>
#include <string.h>
#include <stddef.h>
#define CHECK(x) do { if (!(x)) { printf("FAILED line %d: %s\n", __LINE__, #x); return 1; } } while (0)
%FN%
static const char *pv(const char *s) { static char o[32]; crash_plugin_version((const unsigned char *)s, strlen(s), o, sizeof(o)); return o; }
int main(void)
{
    CHECK(!strcmp(pv("\n=== CRASH SIGSEGV ===\n  BUILD: version=2.37-beta20 engine=classic\n  console_id: A1B2C3D4\n"
                     "  plugin_version: 2.37-beta21\n  FAULT_ADDR: x\n"), "2.37-beta21"));
    CHECK(!strcmp(pv("\n=== CRASH SIGSEGV ===\n  BUILD: version=2.37-beta16 engine=classic\n  FAULT_ADDR: x\n"), "2.37-beta16"));
    CHECK(!strcmp(pv("\n=== CRASH SIGSEGV ===\n  FAULT_ADDR: x\n"), ""));
    CHECK(!strcmp(pv("  plugin_version: ../../x\n"), ".."));                /* stops at the first char outside [0-9A-Za-z.-] */
    CHECK(!strcmp(pv("  plugin_version: 2.37_beta\n"), "2.37"));
    CHECK(strlen(pv("  plugin_version: 1234567890123456789012345678\n")) == 24);
    { char o[8]; const char *s = "  plugin_version: 2.37-beta20\n";
      crash_plugin_version((const unsigned char *)s, strlen(s), o, sizeof(o)); CHECK(!strcmp(o, "2.37-be")); }
    { const char s[] = "x\0y  plugin_version: 2.38\n"; char o[32];
      crash_plugin_version((const unsigned char *)s, sizeof(s) - 1, o, sizeof(o)); CHECK(!strcmp(o, "2.38")); }
    printf("OK\n");
    return 0;
}
"""


def run_c() -> None:
    cc = next((shutil.which(c) for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if not cc:
        print("test_launcher_crash_upload: no host C compiler, function check skipped")
        return
    fn = between(MAIN, "static void crash_plugin_version(", "\n}\n") + "\n}\n"
    with tempfile.TemporaryDirectory() as d:
        src = pathlib.Path(d) / "t.c"
        exe = pathlib.Path(d) / "t"
        src.write_text(C_MAIN.replace("%FN%", fn), encoding="utf-8")
        subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-o", str(exe),
                        str(src)], check=True)
        out = subprocess.run([str(exe)], capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout.strip() == "OK", out.stdout + out.stderr


def main() -> int:
    check_sources()
    run_c()
    print("test_launcher_crash_upload: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
