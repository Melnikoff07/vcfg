#!/usr/bin/env python3
"""Static check: CUSA11456 family reg_mode=1 deferral (field CUSA13323 s1r1).

The RegisterBuffers hook defers early display buffers to the late path for this boot only when the largest
free block cannot hold them plus FAMILY_POST_REG_DM; it forces shave_mode=2 unless shave2_failed, never
writes config-*.ini, and leaves a regdefer-<title> marker the launcher shows.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN_C = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
LAUNCHER = ROOT / "launcher" / "src"


def func_body(src: str, sig: str) -> str:
    start = src.find(sig)
    assert start >= 0, f"missing: {sig}"
    end = src.find("\n}", start)
    return src[start:end]


def main() -> None:
    m = re.search(r"#define FAMILY_POST_REG_DM (0x[0-9a-fA-F]+)u", MAIN_C)
    assert m, "FAMILY_POST_REG_DM missing"
    # Field demand 0x46000000 + 0x7400000 + 0x4000000; biased high, never below it.
    assert int(m.group(1), 16) >= 0x50C00000, "FAMILY_POST_REG_DM below the measured field demand"

    check = func_body(MAIN_C, "static int reg_early_must_defer(")
    assert 'if (!vcfg_in_family(g_title_id, "CUSA11456")) return 0;' in check, "check must be family-only"
    assert "mbufs_total + FAMILY_POST_REG_DM" in check and "fr < need" in check
    assert "dm_avail(" in check
    assert "canvas_release_blocked()" in check and check.find("canvas_release_blocked()") < check.find("dm_avail("), "4: no deferral when releases are blocked"

    apply = func_body(MAIN_C, "static void reg_early_defer_apply(")
    assert "g_cfg.reg_mode = 2;" in apply
    assert "if (!g_adapt_shave2_failed) g_cfg.shave_mode = 2;" in apply, "B: shave 2 must respect shave2_failed"
    assert "g_reg_deferred = 1;" in apply and "g_user_reg_mode = g_cfg.reg_mode;" in apply and "g_user_shave_mode = g_cfg.shave_mode;" in apply, "1: user values saved"
    assert apply.find("g_user_reg_mode") < apply.find("g_cfg.reg_mode = 2;"), "1: save before forcing"
    assert "before any flip" in MAIN_C[MAIN_C.find("static void reg_early_defer_apply(") - 400:MAIN_C.find("static void reg_early_defer_apply(")], "5: safety comment"
    live = func_body(MAIN_C, "static void cfg_apply_live(")
    assert "if (g_reg_deferred) {" in live and "slim.reg_mode = 2;" in live and "g_user_reg_mode = slim.reg_mode;" in live, "1: hot reload keeps forced runtime"
    assert "if (!g_adapt_shave2_failed) slim.shave_mode = 2;" in live
    save = func_body(MAIN_C, "static void cfg_save_game_ini(")
    assert "if (g_reg_deferred) { c.reg_mode = g_user_reg_mode; c.shave_mode = g_user_shave_mode; }" in save, "1: ini gets the user values"
    assert "g_menu_edit.reg_mode = g_user_reg_mode;" in MAIN_C, "1: menu shows the user values"
    assert "config-" not in apply and "save_" not in apply, "deferral must not persist any config"

    marker = func_body(MAIN_C, "static void reg_defer_marker(")
    assert 'LOG_DIR "/regdefer-%s"' in marker
    assert "sceKernelUnlink(path)" in marker and "sceKernelOpen(path, 0x601" in marker

    hook = MAIN_C[MAIN_C.find("int32_t sceVideoOutRegisterBuffers_hook("):]
    pos = hook.find("reg_early_must_defer(")
    assert pos > 0, "hook does not call the check"
    assert hook.find("if (max_extra > cap_extra) max_extra = cap_extra;") < pos < hook.find("if (one && g_pre_mem)")
    blk = hook[pos:hook.find("return rd;", pos)]
    assert 'lg("reg_mode=%d deferred: free=0x%zx need=0x%zx\\n"' in blk, "deferral log line missing"
    assert blk.find("deferred: free") < blk.find("reg_early_defer_apply();"), "log before reg_mode changes"
    for s in ("reg_defer_marker(1,", "g_safe = 1;", "g_mbuf_state = 0;", "HOOK_CONTINUE(sceVideoOutRegisterBuffers"):
        assert s in blk, f"deferral block misses {s}"
    assert "if (g_mbuf_state != 1)" not in blk, "keeps test_real_traces REG_FALLBACK_BLOCK extraction intact"
    assert "reg_defer_marker(0, rd_free" not in hook, "3: marker is not cleared in the hook any more"
    load = MAIN_C[MAIN_C.find("    load_early_adapt_cfg();\r\n    "):] if "\r\n" in MAIN_C else MAIN_C[MAIN_C.find("    load_early_adapt_cfg();\n    "):]
    assert 'vcfg_in_family(g_title_id, "CUSA11456")) reg_defer_marker(0, 0, 0);' in load[:400], "3: marker cleared once at plugin_load"

    app_h = (LAUNCHER / "app.h").read_text(encoding="utf-8")
    l_main = (LAUNCHER / "main.c").read_text(encoding="utf-8")
    app_c = (LAUNCHER / "app.c").read_text(encoding="utf-8")
    assert "int reg_deferred;" in app_h
    assert 'CFGDIR "/regdefer-%s"' in l_main and "d->reg_deferred = file_exists(path);" in l_main
    assert app_c.count("g->dev.reg_deferred") == 2 and "reg_deferred && g->dev.reg_mode" not in app_c, "2: note on the tile and on 01 GAMES, any reg_mode"
    m2 = re.search(r'"(EARLY REG DEFERRED)"', app_c)
    assert m2 and len(m2.group(1)) <= 21, "2: tile string"
    print("test_reg_defer_family: PASS")


if __name__ == "__main__":
    main()
