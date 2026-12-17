#!/usr/bin/env python3
"""BETAFIX4 A: a late60 start refused for memory writes the classic fallback, and the next start boots classic 2.36.

busy_memo.h gbm_late_decide / gbm_pool_yields and main.c classic_memo_boots, compiled on the host:
1. decide: late60 + LOWMEM -> write; not on a PS4 Pro, not in bench, not without auto_canvas, not for a format
   refusal, not for a frame-120 refusal (that path writes its own memo as before).
2. the next start (console 2026-11-27 CUSA05952: the launcher kit's netpool flag '*' arms the pool for every title,
   and an armed pool makes plugin_load ignore classic-<title>.auto): memo + .nopool on a title off the classic list ->
   the pool yields -> classic_memo_boots(np_armed = 0) = 1 -> classic. Without the .nopool, or on a classic-list
   title (np_install honours .nopool there already), nothing changes.
3. main.c wiring: the late branch of ladder_memo_classic_step4 writes classic-.auto, the .nopool only with the pool
   on, one notice (VN_LADDER_CLASSIC, a once-kind), then refuses as before (one shot: g_late60_done); plugin_load
   asks gbm_pool_yields before np_install, only on a base PS4 with auto_canvas outside bench.
"""
import json
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")

PROG = r"""
#include <stdint.h>
#include <stdio.h>
#include "busy_memo.h"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
@BOOTS@
int main(void)
{
    /* 1. decide (neo, bench, auto_canvas, late60, lowmem) */
    ASSERT(gbm_late_decide(0, 0, 1, 1, 1));
    ASSERT(!gbm_late_decide(1, 0, 1, 1, 1));      /* PS4 Pro */
    ASSERT(!gbm_late_decide(0, 1, 1, 1, 1));      /* bench */
    ASSERT(!gbm_late_decide(0, 0, 0, 1, 1));      /* auto_canvas off */
    ASSERT(!gbm_late_decide(0, 0, 1, 1, 0));      /* not a memory refusal */
    ASSERT(!gbm_late_decide(0, 0, 1, 0, 1));      /* frame 120: its own path */
    printf("1 late LOWMEM -> fallback; not Pro / bench / auto off / format refusal / frame-120\n");
    /* 2. the next start: neo 0, auto 1, m 8, bench 0 */
    int cls = 0, memo = 1, nopool = 1, np_flag = 1;
    int yields = gbm_pool_yields(memo, nopool, cls);
    int np_armed = np_flag && !yields;
    ASSERT(yields && classic_memo_boots(0, 1, 8, 0, cls, np_armed));
    ASSERT(!classic_memo_boots(0, 1, 8, 0, cls, 1));                       /* before: the armed pool hid the memo */
    ASSERT(!gbm_pool_yields(1, 0, 0) && !gbm_pool_yields(0, 1, 0) && !gbm_pool_yields(1, 1, 1));
    ASSERT(!classic_memo_boots(1, 1, 8, 0, 0, 0));                         /* never on a Pro */
    printf("2 next start: memo + .nopool -> pool yields -> classic 2.36; else unchanged; never on Pro\n");
    return 0;
}
"""


def fn(name: str) -> str:
    m = re.search(r"^static int " + name + r"\([^\n]*\)\n\{", MAIN_C, re.M)
    assert m, name
    return MAIN_C[m.start():MAIN_C.index("\n}\n", m.start()) + 3]


def run() -> str:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    llvm = pathlib.Path(cfg["llvm_bin"])
    out = pathlib.Path(tempfile.mkdtemp(prefix="betafix4_"))
    src = out / "t.c"
    src.write_text(PROG.replace("@BOOTS@", fn("classic_memo_boots")), encoding="utf-8")
    bc = out / "t.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function", "-fno-builtin", "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)],
                   check=True)
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    if r.returncode != 0:
        print(r.stdout.decode("utf-8", "replace"))
        raise SystemExit(f"test_betafix4: exit {r.returncode}")
    return r.stdout.decode("utf-8", "replace")


def static_checks() -> None:
    m = MAIN_C
    s4 = m[m.index("static void ladder_memo_classic_step4(const char *why)"):]
    s4 = s4[:s4.index("\n}\n")]
    late = s4[s4.index("if (g_late60_active) {"):s4.index("if (ss_on_refuse(")]
    assert late.index("g_late60_fallback && g_late60_fallback(fmt)") < late.index("safe_refuse("), "the fallback, then the refusal"
    w = m[m.index("static int late60_fallback_write(uint32_t fmt)"):]
    w = w[:w.index("\n}\n")]
    # PROPATH (owner 2026-11-29, rule (c)): was gbm_late_decide(g_is_neo, ...) - "never on a PS4 Pro", because a Pro never
    # booted classic from a memo. FG PATH AUTO on a Pro now falls back to classic from classic-<title>.auto, so the late
    # memo is written there too; NEW / CLASSIC on a Pro and every base PS4 keep the old argument value.
    assert "gbm_late_decide(g_is_neo > 0 && !g_pro_auto, g_bench_enabled, g_auto_canvas, 1, strstr(g_cv_fail_tag, \"LOWMEM\") != NULL)" in w
    assert "g_pro_auto = fp == FGP_AUTO;" in m and m.count("g_pro_auto = ") == 2, "g_pro_auto: reset, then only in the Pro block"
    i_memo, i_np, i_vn = (w.index("classic_memo_write(g_cv_fail_tag, fmt);"), w.index("np_strike_write(GBM_LATE_WHY)"),
                          w.index("vn_event_full(VN_LADDER_CLASSIC,"))
    assert i_memo < i_np < i_vn, "memo, .nopool, notice"
    assert "if (g_np.on) { np_strike_write(GBM_LATE_WHY); nopool = 1; }" in w, ".nopool only with the pool on"
    assert "g_late60_fallback = late60_fallback_write;" in m
    pl = m[m.index("plugin_load(s32 argc"):]
    i_y, i_inst = pl.index("gbm_pool_yields(classic_memo_read(0, 0), np_strike_read(), cv_classic_title())"), pl.index("np_install(")
    # PROPATH: the helpers see fp_np (= fp, CLASSIC only for a Pro start that runs classic) - was fp
    assert i_y < i_inst and "!np_yield && fgp_np_install_ok(m, g_bench_enabled, fp_np)) np_canvas = np_install(" in pl   # merged with ENGSEL's gate
    assert "int fp_np = fp;" in pl and "if (pp != FGP_PRO_CANVAS) { fp_np = FGP_CLASSIC;" in pl and pl.count("fp_np = FGP_CLASSIC") == 1
    assert "int np_yield = fp == FGP_AUTO && m == 8 && !g_bench_enabled && g_is_neo <= 0 && g_auto_canvas &&" in pl   # AUTO only (ENGSEL)
    vn = (SRC / "vnotify.c").read_text(encoding="utf-8")
    assert "(k >= VN_LADDER_CV_GAME && k <= VN_LADDER_SCAN_ONLY)" in vn, "VN_LADDER_CLASSIC is a once-kind"
    print("3 main.c: late branch memo -> .nopool (pool on) -> notice -> refusal; plugin_load gate before np_install")


def main() -> None:
    print(run(), end="")
    static_checks()
    print("test_betafix4: OK")


if __name__ == "__main__":
    main()
