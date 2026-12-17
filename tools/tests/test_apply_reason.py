#!/usr/bin/env python3
"""Session key apply_reason (docs/telemetry/session-v1.md "Apply reasons", GitHub issue #10, tester logs).

Host-compiled C (overlay/vcfg_session.h, POSIX I/O):
- vs_reason_from_inert maps each engine's inert text to a token ([A-Z0-9_], at most 32 chars); the #84 size
  3360x1890 gives RES_REJECT_3360X1890;
- vs_reason_load takes the launcher's token file only when it holds one valid token;
- the JSON carries apply_reason, and the launcher's token fills it only when the engine set none.
The launcher's plugin_reason_of (the real function) maps plugin_state's answer to a token. Sources: both engines set
the key in ses_collect, the launcher writes the file at start, after an update, a rollback and a health offer.
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
HDR = ROOT / "overlay" / "vcfg_session.h"
CLS = ROOT / "classic" / "source" / "main.c"
PRO = ROOT / "plugin" / "source" / "main.c"
LAU = ROOT / "launcher" / "src" / "main.c"
TOKEN = re.compile(r"^[A-Z0-9_]{1,32}$")


def read(p):
    return p.read_text(encoding="utf-8").replace("\r\n", "\n")


def body(src, sig):
    i = src.index(sig)
    return src[i:src.index("\n}\n", i)]


def cc():
    for c in ("clang", "cc", "gcc"):
        if shutil.which(c):
            return shutil.which(c)
    raise AssertionError("no host C compiler found")


def build_run(tmp, name, src, args=(), inc=()):
    c = tmp / (name + ".c")
    c.write_text(src, encoding="utf-8")
    exe = tmp / name
    cmd = [cc(), "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-fsanitize=address,undefined",
           *inc, str(c), "-o", str(exe)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:   # no sanitizer runtime on this host: plain build
        r = subprocess.run([x for x in cmd if not x.startswith("-fsanitize")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return [ln.split("\t") for ln in r.stdout.splitlines()]


INERT = [
    ("INERT: RES 3360x1890", 3360, 1890, "RES_REJECT_3360X1890"),        # #84, Pro engine and classic non-safe
    ("INERT: SAFE RES 3360x1890", 3360, 1890, "RES_REJECT_3360X1890"),
    ("INERT: SAFE PRO RES", 3360, 1890, "RES_REJECT_3360X1890"),
    ("INERT: SAFE CANVAS RES", 0, 0, "RES_REJECT"),
    ("INERT: SAFE PRO RES HDR", 1920, 1080, "PRO_RES_HDR"),
    ("INERT: NO MBUF (3)", 1920, 1080, "NO_MBUF"),
    ("INERT: SAFE CANVAS LOWMEM", 1920, 1080, "LOWMEM"),
    ("SAFE MODE (CRASH #2)", 1920, 1080, "CRASH_GUARD_FG_OFF"),
    ("INERT: SAFE NO DISPLAY MEM", 1920, 1080, "NO_DISPLAY_MEM"),
    ("INERT: SAFE CANVAS FORMAT", 1920, 1080, "CANVAS_FORMAT"),
    ("INERT: SAFE GIVEN UP", 1920, 1080, "GIVEN_UP"),
    ("FG60 hold -- x", -1, -1, "FG60_HOLD_X"),
    ("INERT: abcdefghijklmnopqrstuvwxyz0123456789", 0, 0, "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"),
    ("", 1920, 1080, ""),
]

C_HDR = r'''
#include <stdlib.h>
#define VS_REASON_PATH REASON_PATH
#include "vcfg_session.h"
int main(int argc, char **argv)
{
    char out[33];
    for (int i = 1; i + 2 < argc; i += 3) {
        vs_reason_from_inert(out, argv[i], atoi(argv[i + 1]), atoi(argv[i + 2]));
        printf("inert\t%s\n", out);
    }
    vs_reason_load(VS_REASON_PATH, out);
    printf("load\t%s\n", out);
    vs_reason_load(VS_REASON_PATH ".missing", out);
    printf("missing\t%s\n", out);
    VcfgSession s;
    char buf[VS_JSON_MAX];
    vs_init(&s);
    vs_str(s.cusa, sizeof(s.cusa), "CUSA01234");
    vs_str(s.boot, sizeof(s.boot), "fedcba9876543210");
    vs_str(s.end, sizeof(s.end), "running");
    vs_str(g_vs.launcher_reason, sizeof(g_vs.launcher_reason), "OTA_UPDATED");
    vs_fill_rt(&s, 0);
    printf("json_launcher\t%s\n", vs_json(&s, buf, sizeof(buf)) > 0 ? buf : "ERR");
    vs_init(&s);
    vs_str(s.cusa, sizeof(s.cusa), "CUSA01234");
    vs_str(s.boot, sizeof(s.boot), "fedcba9876543210");
    vs_str(s.end, sizeof(s.end), "running");
    vs_str(s.apply_reason, sizeof(s.apply_reason), "NO_MBUF");
    vs_fill_rt(&s, 0);
    printf("json_engine\t%s\n", vs_json(&s, buf, sizeof(buf)) > 0 ? buf : "ERR");
    return 0;
}
'''


def test_header(tmp):
    args = []
    for t, w, h, _ in INERT:
        args += [t, str(w), str(h)]
    rows = {}
    for content, want in (("PKG_OVER_LIVE\n", "PKG_OVER_LIVE"), ("ROLLBACK_USER", "ROLLBACK_USER"), ("", ""),
                          ("bad token\n", ""), ("A" * 33 + "\n", ""), ("OK\r\n", "OK")):
        rp = tmp / "plugin_reason"
        rp.write_text(content, encoding="utf-8")
        out = build_run(tmp, "hdr", C_HDR, args, ["-I", str(ROOT / "overlay"), '-DREASON_PATH="%s"' % rp])
        rows = {}
        for r in out:
            rows.setdefault(r[0], []).append(r[1] if len(r) > 1 else "")
        assert rows["load"] == [want], (content, rows["load"])
        assert rows["missing"] == [""]
    got = rows["inert"]
    for (t, _, _, want), g in zip(INERT, got):
        assert g == want, (t, g, want)
        assert g == "" or TOKEN.match(g), g
    jl = json.loads(rows["json_launcher"][0])
    assert jl["apply_reason"] == "OTA_UPDATED", jl
    je = json.loads(rows["json_engine"][0])
    assert je["apply_reason"] == "NO_MBUF", "the engine's reason wins over the launcher's"


C_LAU = r'''
#include <stdio.h>
#include <stddef.h>
%FN%
int main(void)
{
    const char *r[] = {
        plugin_reason_of(1, 2, 0, 0), plugin_reason_of(0, 1, 0, 0), plugin_reason_of(0, 1, 1, 0),
        plugin_reason_of(0, 0, 0, 0), plugin_reason_of(0, 2, 0, 0), plugin_reason_of(0, 2, -1, 0),
        plugin_reason_of(0, 2, 0, 1), plugin_reason_of(0, 3, 1, 0), plugin_reason_of(0, 4, -2, 0) };
    for (int i = 0; i < 9; i++) printf("%s\n", r[i] ? r[i] : "-");
    return 0;
}
'''


def test_launcher(tmp):
    src = read(LAU)
    fn = body(src, "static const char *plugin_reason_of(") + "\n}\n"
    out = [r[0] for r in build_run(tmp, "lau", C_LAU.replace("%FN%", fn))]
    assert out == ["-", "-", "DEV_PUSH", "PLUGIN_INSTALL", "PKG_OVER_LIVE", "DEV_PUSH_BAD", "DEV_PUSH_OTHER",
                   "PLUGIN_INI_REPAIR", "PLUGIN_UNCHECKED"], out
    for tok in re.findall(r'plugin_reason_set\("([^"]+)"\)', src) + [t for t in out if t != "-"]:
        assert TOKEN.match(tok), tok
    assert '#define REASONFILE CFGDIR "/plugin_reason"' in src
    assert '#define VS_REASON_PATH "/data/bb_probe/plugin_reason"' in read(HDR)
    start = src[src.index("    a->turned_off = is_off();\n"):src.index("check_auto_send_crashes(a);\n    send_pending_sessions(a);")]
    assert "plugin_reason_set(plugin_reason_of(a->turned_off, a->plugin_state, g_dev_state, g_dev_other));" in start
    assert 'plugin_reason_set("OTA_UPDATED");' in body(src, "static void do_update_install(App *a, Canvas *c, uint32_t *back)")
    assert 'plugin_reason_set("ROLLBACK_USER");' in body(src, "static void do_update_rollback(App *a)")
    assert 'plugin_reason_set("UPDATE_HEALTH_BAD");' in body(src, "static void upd_health_check(App *a)")
    setf = body(src, "static void plugin_reason_set(const char *tok)")
    assert 'vlog("plugin_reason=%s\\n", tok);' in setf, "the app log names the reason"


def test_engines():
    cls = body(read(CLS), "static void ses_collect(VcfgSession *s, uint64_t now_us)\n{")
    for tok in ("UNSUPPORTED_TITLE", "CRASH_GUARD_FG_OFF", "SAFE_GIVEN_UP", "PRO_CLASSIC_STRIKE", "RES_REJECT_%uX%u",
                "PRO_RES_TO_CLASSIC", "FG_PIN_CLASSIC", "FG_BASE_CLASSIC"):
        assert '"%s"' % tok in cls, tok
    assert "vs_reason_from_inert(ar, inert, s->w, s->h);" in cls
    assert cls.index("vs_reason_from_inert(ar, inert") < cls.index('"FG_BASE_CLASSIC"'), "a not-running reason wins"
    assert cls.index("UNSUPPORTED_TITLE") < cls.index("RES_REJECT_") < cls.index("vs_reason_from_inert")
    assert "vs_str(s->apply_reason, sizeof(s->apply_reason), ar);" in cls
    pro = body(read(PRO), "static void ses_collect(VcfgSession *s, uint64_t now_us)\n{")
    assert pro.index('"CRASH_GUARD_FG_OFF"') < pro.index('"UNSUPPORTED_TITLE"') < pro.index("vs_reason_from_inert(")
    assert "vs_str(s->apply_reason, sizeof(s->apply_reason), ar);" in pro
    hdr = read(HDR)
    assert 'vs_j_s(&j, "apply_reason", s->apply_reason, 32);' in hdr
    assert "vs_reason_load(VS_REASON_PATH, g_vs.launcher_reason);" in body(hdr, "static inline void vs_start(")
    doc = read(ROOT / "docs" / "telemetry" / "session-v1.md")
    assert "| `apply_reason` |" in doc and "### Apply reasons" in doc
    for tok in ("UNSUPPORTED_TITLE", "RES_REJECT_3360X1890", "PRO_RES_TO_CLASSIC", "FG_PIN_CLASSIC", "FG_BASE_CLASSIC", "CRASH_GUARD_FG_OFF",
                "NO_MBUF", "LOWMEM", "PKG_OVER_LIVE", "ROLLBACK_USER"):
        assert "`%s`" % tok in doc, tok


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="vcfg_apply_reason_"))
    try:
        test_header(tmp)
        test_launcher(tmp)
        test_engines()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("test_apply_reason: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
