#!/usr/bin/env python3
"""Launcher log bundle (docs/telemetry/session-v1.md "Log bundle", GitHub issue #10, tester logs).

Host-compiled C, the real functions from launcher/src/main.c: bundle_build gives the header lines, the session JSON
and the logs of the asked game only, each file cut to its cap, 256 KB in all; private lines (user number, game name)
are left out and IPv4 addresses masked. probe.log goes in only when it names the asked game, else probe.prev.log
when that one does, else a note. The manual report and the crash upload filter their logs the same way. Source checks: the ask comes from the session answer ("bundle=1"), one per
start, inside the session time budget (else kept in bundle_pending), same auto_send gate, and the launcher no longer
logs the sceUserServiceGetInitialUser value; neither engine logs it or the game's name.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
LAU = ROOT / "launcher" / "src" / "main.c"


def read(p):
    return p.read_text(encoding="utf-8").replace("\r\n", "\n")


def fn(src, sig):
    i = src.index(sig)
    return src[i:src.index("\n}\n", i)] + "\n}\n"


C_MAIN = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <stdint.h>
#define VCFG_VERSION "2.37-beta20"
#define CFGDIR TMPDIR
%FNS%
int main(void)
{
    const char *sess = "{\"v\":1,\"cusa\":\"CUSA01234\",\"vcfg_ver\":\"2.37-beta21\",\"end\":\"exit\"}";
    Buf b = { malloc(BUNDLE_MAX_BYTES), 0, BUNDLE_MAX_BYTES };
    bundle_build(&b, "CUSA01234", "A1B2C3D4", sess, strlen(sess));
    fwrite(b.b, 1, b.n, stdout);
    free(b.b);
    return 0;
}
'''


C_REPORT = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <stdint.h>
%FNS%
int main(void)
{
    Buf b = { malloc(1 << 16), 0, 1 << 16 };
    bfile(&b, "plugin log", TMPDIR "/probe.log", 1 << 15);
    fwrite(b.b, 1, b.n, stdout);
    free(b.b);
    return 0;
}
'''


def run_report(tmp):
    """bfile, the manual report's and the crash upload's file reader: always filtered."""
    src = read(LAU)
    parts = [fn(src, "static unsigned char *read_all("), "typedef struct { char *b; size_t n, cap; } Buf;",
             fn(src, "static void bput("), fn(src, "static void bprintf("), fn(src, "static int bundle_line_private("),
             "static int bundle_digit(char c) { return c >= '0' && c <= '9'; }",
             fn(src, "static void bundle_mask_ipv4("), fn(src, "static int bundle_filter_put("),
             fn(src, "static void bfile(")]
    (tmp / "probe.log").write_text("ok line\npad poll: user 268435456 handle 3\nA21 title 'Some Game'\nhost 192.168.1.20 up\n")
    c = tmp / "r.c"
    c.write_text(C_REPORT.replace("%FNS%", "\n".join(parts)))
    exe = tmp / "r"
    cc = next(shutil.which(x) for x in ("cc", "gcc", "clang") if shutil.which(x))
    r = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", '-DTMPDIR="%s"' % tmp, str(c), "-o", str(exe)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = subprocess.run([str(exe)], capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.decode()


def check_report(t):
    assert "ok line" in t and "268435456" not in t and "Some Game" not in t, "private lines dropped"
    assert "(2 private lines left out)" in t and "host xxx.xxx.x.xx up" in t, "IPv4 masked"
    src = read(LAU)
    assert "bfile_ex" not in src and "int priv" not in fn(src, "static void bfile("), "no unfiltered reader left"
    assert 'bfile(&r, "plugin log, last game start"' in fn(src, "static void do_report(App *a)")
    i = src.index('bprintf(&b, "VCFG AUTO CRASH REPORT')
    crash = src[i:src.index("net_send_report(", i)]
    assert crash.count("bfile(&b, ") == 7, "crash upload reads its logs through the filter"


TITLED = "injection mode 1 (classic, title %s, flips 0)\n"


def run_c(tmp, probe_title=None, prev=None):
    """bundle_build for CUSA01234; probe.log names probe_title (None: no probe.log), prev is probe.prev.log's text."""
    tmp.mkdir()
    src = read(LAU)
    defs = "\n".join(re.findall(r"^#define BUNDLE_\w+ .*$", src, re.M))
    parts = [defs, fn(src, "static unsigned char *read_all("), "typedef struct { char *b; size_t n, cap; } Buf;",
             fn(src, "static void bput("), fn(src, "static void bprintf("), fn(src, "static int bundle_line_private("),
             "static int bundle_digit(char c) { return c >= '0' && c <= '9'; }",
             fn(src, "static void bundle_mask_ipv4("), fn(src, "static int bundle_filter_put("),
             fn(src, "static void bundle_file("), fn(src, "static int is_cusa_id("), fn(src, "static int probe_title("),
             fn(src, "static void bundle_json_str("), fn(src, "static void bundle_build(")]
    # an untitled CUSA id comes first: the title line decides
    probe = "scan saw CUSA01234 CUSA09999\n" + TITLED % probe_title if probe_title else ""
    probe += "".join("line %06d padding padding padding padding padding padding\n" % i for i in range(4000))
    probe += "pad poll: user 268435456 handle 3\nA21_OVERLAY ready 0x1 title 'Some Game'\nhost 192.168.1.20 up, v 2.37\n"
    if probe_title:
        (tmp / "probe.log").write_text(probe)
    if prev is not None:
        (tmp / "probe.prev.log").write_text(prev)
    (tmp / "trace-CUSA01234.txt").write_text("trace of asked game\n")
    (tmp / "trace-CUSA09999.txt").write_text("OTHER GAME TRACE\n")
    (tmp / "config-CUSA01234.ini").write_text("framegen=1\n")
    (tmp / "adapt-CUSA01234.ini").write_text("x" * 20000 + "\nlast=1\n")
    c = tmp / "b.c"
    c.write_text(C_MAIN.replace("%FNS%", "\n".join(parts)))
    cc = next(shutil.which(x) for x in ("cc", "gcc", "clang") if shutil.which(x))
    exe = tmp / "b"
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
           '-DTMPDIR="%s"' % tmp, str(c), "-o", str(exe)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        r = subprocess.run([x for x in cmd if not x.startswith("-fsanitize")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = subprocess.run([str(exe)], capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.decode()


def check_body(t):
    assert t.startswith("VCFG LOG BUNDLE\nTitle: CUSA01234\nVersion: 2.37-beta20\nConsole: A1B2C3D4\n"
                        "Plugin: 2.37-beta21\n"), t[:200]
    assert len(t.encode()) <= 256 << 10
    assert '"cusa":"CUSA01234"' in t, "session JSON"
    assert "--- probe.log (" in t and ", last part) ---" in t and "line 003999" in t and "line 000000" not in t
    assert "trace of asked game" in t and "OTHER GAME TRACE" not in t and "PREV OF SAME" not in t, "only the asked game"
    assert "--- boot-CUSA01234.txt: missing ---" in t
    assert "framegen=1" in t and "last=1" in t and t.count("x" * 8193) == 0, "adapt cut to 8 KB"
    assert "268435456" not in t and "Some Game" not in t and "(2 private lines left out)" in t
    assert "host xxx.xxx.x.xx up, v 2.37" in t, "IPv4 masked, versions kept"


def check_probe_choice(tmp):
    t = run_c(tmp / "other", "CUSA09999", "first SubmitAndFlip: x title=CUSA01234\nprev start of the asked game\n")
    assert "--- probe.log (" not in t and "line 003999" not in t, "another title's probe.log left out"
    assert "--- probe.prev.log (" in t and "prev start of the asked game" in t, "the asked game's prev log"
    t = run_c(tmp / "neither", "CUSA09999", "first SubmitAndFlip: x title=CUSA05555\nOTHER PREV\n")
    assert "--- probe.log is from another title, left out ---" in t and "line 003999" not in t and "OTHER PREV" not in t
    t = run_c(tmp / "untitled", None, "CUSA01234 only an untitled id\n")
    assert "--- probe.prev.log (" in t and "untitled id" in t, "first CUSA id when no title line"
    t = run_c(tmp / "none", None)
    assert "--- probe.log: missing ---" in t


def check_sources():
    src = read(LAU)
    send = fn(src, "static int net_send_payload(")
    assert "g_net_last_bundle = 0;" in send and 'strstr(rbody + 4, "bundle=1")' in send
    sess = fn(src, "static void send_pending_sessions(App *a)")
    assert sess.index("if (!a->net_telemetry || !a->telemetry_host[0]) return;") < sess.index("send_log_bundle(a)"), \
        "same auto_send gate as sessions and crashes"
    assert "if (rc == 0 && g_net_last_bundle && !asked) { bundle_ask(b, n); asked = 1; }" in sess
    assert "if (!net_down) send_log_bundle(a);\n    g_net_cap_ms = 0;" in sess, "inside the session budget"
    lb = fn(src, "static void send_log_bundle(App *a)")
    assert "net_now_ms() + BUNDLE_MIN_MS > g_net_cap_ms" in lb and "kept (time budget)" in lb
    assert '"bundle", "text/plain; charset=utf-8",\n                              a->console_id' in lb
    assert "#define BUNDLE_MAX_BYTES (256u << 10)" in src
    assert "#define BUNDLE_PENDING CFGDIR \"/bundle_pending\"" in src
    assert re.search(r'vlog\("[^"]*uid', src) is None, "the launcher never logs the user number"
    assert 'vlog("pad=%d\\n", pad);' in src
    for p in (ROOT / "classic" / "source" / "main.c", ROOT / "plugin" / "source" / "main.c"):
        assert "pad poll: user" not in read(p), p
    assert "title '%s'" not in read(ROOT / "classic" / "source" / "main.c")
    assert "title '%s'" not in read(ROOT / "plugin" / "source" / "a20_copy_impl.h")


def main():
    check_sources()
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="vcfg_bundle_"))
    try:
        check_body(run_c(tmp / "own", "CUSA01234", "first SubmitAndFlip: x title=CUSA01234\nPREV OF SAME\n"))
        check_probe_choice(tmp)
        check_report(run_report(tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("test_launcher_bundle: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
