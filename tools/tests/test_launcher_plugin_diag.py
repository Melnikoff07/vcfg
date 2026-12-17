#!/usr/bin/env python3
"""Source-level checks: launcher plugin_state diagnostics (beta18 -> beta17 rollback) and the netpool AUTOSTART hint."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UC = (ROOT / "launcher/src/update_client.c").read_text(encoding="utf-8")
UH = (ROOT / "launcher/src/update_client.h").read_text(encoding="utf-8")
MAIN = (ROOT / "launcher/src/main.c").read_text(encoding="utf-8")
PH = (ROOT / "classic/source/physhm_probe.h").read_text(encoding="utf-8")


def _fn(src, name):
    i = src.index("int " + name + "(")
    return src[i:src.index("\n}\n", i)]


def test_diag_declared_and_greppable():
    assert "int vcfg_update_active_set_diag(" in UH and "vcfg_update_diag_line" not in UH + UC + MAIN
    fn = _fn(UC, "vcfg_update_active_set_diag")
    for what in ("plugin_state: ", "vcfg_plugins.ver=", "ver.old=", "ver.new=", "manual rollback", "first mismatch",
                 "vcfg_plugins.ver absent", "vcfg_plugins.ver.old", "vcfg_plugins.ver.new", "pushed dev set"):
        assert what in fn, what


def test_diag_changes_nothing():
    fn = _fn(UC, "vcfg_update_active_set_diag")
    for bad in ("upd_unlink", "upd_rename", "upd_write", "fopen", "remove("):
        assert bad not in fn


def test_diag_shares_the_active_set_scan():
    # one scan answers both: the ok check delegates, and the mismatch search reuses cached digests (no second hash)
    fn = _fn(UC, "vcfg_update_active_set_ok")
    assert "vcfg_update_active_set_diag(env, 1, NULL, 0)" in fn
    d = _fn(UC, "vcfg_update_active_set_diag")
    assert d.count("upd_scan(") == 1 and "upd_dg_match(&s.dg[LOC_LIVE]" in d
    for bad in ("sha256", "upd_hash", "upd_file_digest"):
        assert bad not in d


def test_launcher_logs_diag_once_after_plugin_state():
    u = _fn(MAIN, "upd_active_set_ok")
    assert "vcfg_update_active_set_diag(&env, dev == 0, g_upd_diag, sizeof(g_upd_diag))" in u
    assert "OTA off in this build" in u
    assert "int upd_ok = upd_active_set_ok(dev);" in _fn(MAIN, "plugin_state")
    assert MAIN.count("vcfg_update_active_set_diag(") == 1
    j = MAIN.index("a->plugin_state = plugin_state();\n    // diagnostics only")
    i = MAIN.index('vlog("plugin_state=%d dev=%d dev_plugins=%s package=%s; %s\\n"', j)
    blk = MAIN[j:MAIN.index(";\n", i) + 2]
    assert i - j < 300 and "do_install" not in blk
    for what in ("g_dev_state", "g_dev_other", "path_state(DEVFILE)", "g_upd_diag"):
        assert what in blk, what
    for bad in ("upd_make_env", "active_set", "VcfgUpdateEnv"):
        assert bad not in blk, bad


def test_netpool_autostart_hint():
    m = re.search(r'ph_log\(o, "AUTOSTART HINT: ([^"]+)"', PH)
    assert m and "BinLoader" in m.group(1) and "9090" not in m.group(1)  # port comes from PH_D_PORT
    assert "if (rc == -2 && ph_conn_refused(m))\n        ph_log(o, \"AUTOSTART HINT: nothing listens" in PH, "errno 61 wording only for ECONNREFUSED"
    assert "else if (rc == -2)   // SO_ERROR other than 61, or no answer in 2 s" in PH
    hints = re.findall(r'ph_log\(o, "AUTOSTART HINT: ([^"]+)"', PH)
    assert len(hints) == 2 and "errno 61" in hints[0] and "errno" not in hints[1], hints
    # retry logic untouched: the result mapping is still the same
    assert "*res = rc == 0 ? PH_SEND_SENT : rc == -2 ? PH_SEND_NOCONN : PH_SEND_FAILED;" in PH
