#!/usr/bin/env python3
"""#84 (2026-12-09): a PS4 Pro canvas try under FG PATH AUTO whose game registers a scanout above 1080p starts classic
2.36 from RegisterBuffers in the same launch (before: frame 120 refused with CANVAS RES, FG only from the next launch).

A. prodiag.h pro_res_to_classic against an independent spec over Pro x AUTO x canvas try x canvas boot x pro_try x
   flips x output (1080p / 1440p / 1800p / 2160p / HDR PQ / 10-bit / unknown format / 3360x1890) x buffer count, with
   res_ok from the real fg_res.h fg_res_supported. The beta17 cases: CUSA11454 (2560x1440 8_8_8_8, 3 buffers) switches;
   CUSA03745 (3360x1890, a size neither engine serves) does not.
B. main.c wiring: the RegisterBuffers hook calls it for a primary set (startIndex == 0) under PRODIAG_ENABLED with the
   hook's own dfmt; pro_res_classic_now makes this start the classic ladder start of plugin_load (flags, deferred to
   frame 120 by reg_early_defer_apply, memo, strike + watchdog, FG off when the strike cannot be armed); np_start
   requests no pool for a launch that is no longer a canvas launch.
"""
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(cfg["llvm_bin"])
SRC = ROOT / "classic" / "source"
OUT = ROOT / "build" / "tests" / "pro_res_classic"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8")
NP_H = (SRC / "netpool.h").read_text(encoding="utf-8")
fails = []


def check(cond, what):
    if not cond:
        fails.append(what)
        print("FAIL:", what)


def run_c(name, src):
    OUT.mkdir(parents=True, exist_ok=True)
    c = OUT / f"{name}.c"
    bc = OUT / f"{name}.bc"
    c.write_text(src, encoding="utf-8", newline="\n")
    r = subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-I", str(SRC),
                        "-emit-llvm", "-c", str(c), "-o", str(bc)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-3000:])
        fails.append(f"{name}: compile failed")
        return ""
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        print(out[-3000:])
        fails.append(f"{name}: exit {r.returncode}")
    return out


# ---------------------------------------------------------------------------------------------------------------- A
OUTS = [  # name, w, h, dfmt, fmt, fg_res_supported
    ("1080p_8888", 1920, 1080, 10, 0x80000000, 1), ("1080p_hdrpq", 1920, 1080, 9, 0x88740000, 1),
    ("1440p_8888", 2560, 1440, 10, 0x80000000, 1), ("1440p_10bit", 2560, 1440, 9, 0x88000000, 1),
    ("1440p_hdrpq", 2560, 1440, 9, 0x88740000, 1), ("1800p", 3200, 1800, 10, 0x80000000, 1),
    ("2160p_8888", 3840, 2160, 10, 0x80000000, 1), ("2160p_hdrpq", 3840, 2160, 9, 0x88740000, 1),
    ("1890p", 3360, 1890, 10, 0x80000000, 0), ("1440p_nofmt", 2560, 1440, 0, 0x12000000, 1),
]


def spec(neo, auto, cv_try, boot, pro_try, flips, w, h, d, f, res_ok, nbuf):
    above = (w, h) != (1920, 1080)
    sdr = f != 0x88740000
    return int(neo > 0 and auto and cv_try and boot and not pro_try and flips == 0 and d != 0 and above and sdr and
               res_ok and 2 <= nbuf <= 8)


cases = []
for neo in (0, 1):
    for auto in (0, 1):
        for cv_try in (0, 1):
            for boot in (0, 1):
                for pro_try in (0, 1):
                    for flips in (0, 1):
                        for nbuf in (1, 2, 3, 8, 9):
                            for o in OUTS:
                                cases.append((neo, auto, cv_try, boot, pro_try, flips) + o + (nbuf,))
body = "".join(
    f'    if (pro_res_to_classic({n}, {a}, {t}, {b}, {p}, {fl}u, {w}u, {h}u, {d}u, 0x{f:08x}u, fg_res_supported({w}u, {h}u), {nb}) != '
    f'{spec(n, a, t, b, p, fl, w, h, d, f, r, nb)}) {{ printf("FAIL neo={n} auto={a} try={t} boot={b} pro_try={p} flips={fl} {nm} nbuf={nb}\\n"); bad = 1; }}\n'
    f'    if (fg_res_supported({w}u, {h}u) != {r}) {{ printf("FAIL res_ok {nm}\\n"); bad = 1; }}\n'
    for n, a, t, b, p, fl, nm, w, h, d, f, r, nb in cases)
CA = r'''
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "prodiag.h"
#include "fg_res.h"
int main(void) {
    int bad = 0;
''' + body + r'''
    /* beta17 bundle C8C8F7, boot-CUSA11454: RegisterBuffers start=0 num=3, 2560x1440 fmt=0x80000000, frame 0 */
    if (!pro_res_to_classic(1, 1, 1, 1, 0, 0u, 2560u, 1440u, 10u, 0x80000000u, fg_res_supported(2560u, 1440u), 3)) {
        printf("FAIL CUSA11454\n"); bad = 1;
    }
    /* beta17 bundle 309E7A, CUSA03745: 3360x1890 - no engine serves it, the start stays as it was */
    if (pro_res_to_classic(1, 1, 1, 1, 0, 0u, 3360u, 1890u, 10u, 0x80000000u, fg_res_supported(3360u, 1890u), 3)) {
        printf("FAIL CUSA03745\n"); bad = 1;
    }
    printf(bad ? "A: FAILED\n" : "A: OK\n");
    return bad;
}
'''
outA = run_c("pro_res_a", CA)
check("A: OK" in outA, f"A: pro_res_to_classic over {len(cases)} inputs + the two beta17 sessions")


# ---------------------------------------------------------------------------------------------------------------- B
def func(src, sig):
    i = src.index(sig)
    j = src.index("\n}\n", i)
    return src[i:j]


hook = func(MAIN_C, "int32_t sceVideoOutRegisterBuffers_hook(")
call = re.search(r"if \(g_is_neo > 0\) prodiag_log_reg\(handle, startIndex, bufferNum, addresses, attr\);\s*"
                 r"if \(startIndex == 0 &&\s*pro_res_to_classic\(g_is_neo, g_pro_auto, g_pro_cv_try, g_canvas_mode && "
                 r"g_ladder_canvas_boot, g_pro_try, g_flips,\s*g_bw, g_bh, dfmt, attr->format, fg_res_supported\(g_bw, g_bh\), "
                 r"bufferNum\)\)\s*pro_res_classic_now\(attr->format\);\s*#endif", hook)
check(call is not None, "B: the hook calls pro_res_to_classic for a primary set, Pro only, under PRODIAG_ENABLED")
check(hook.index("pro_res_classic_now(") < hook.index("if (g_safe && attr && startIndex == 0"), "B: decided before g_ngame and the non-safe extension path")
fn = func(MAIN_C, "static void pro_res_classic_now(uint32_t fmt)")
for k in ("g_canvas_mode = 0;", "g_pro_cv_try = 0;", "g_pro_cls = 1;", 'g_pro_strike_kind = "pro_cls";',
          "g_ladder_canvas_boot = 0;", "g_ladder_classic_boot = 1;", "g_cls_auto = g_auto_route;",
          "reg_early_defer_apply();", "g_safe = 1;", "g_vq_on = 0;", "classic_memo_write(g_cv_fail_tag, fmt);",
          'pro_try_strike_write("armed: classic did not reach the good-frame mark")', "g_pro_try_strike_armed, 1",
          "g_pro_try_active, 1", "memset(&g_pro_wd, 0, sizeof(g_pro_wd));", "g_pro_cls_off = 2;"):
    check(k in fn, f"B: pro_res_classic_now has {k}")
check(fn.index("g_pro_cls_off = 2;") > fn.index("} else {"), "B: FG off only when the strike cannot be armed")
check('"CANVAS RES"' in fn, "B: the memo carries the frame-120 reason (classic_memo_res_check reads it)")
pre = MAIN_C[:MAIN_C.index("static void pro_res_classic_now(uint32_t fmt)")]
check(pre.rstrip().endswith("the next launch on classic from plugin_load, as the frame-120 refusal would.") and
      pre[pre.rindex("#ifdef"):].startswith("#ifdef PRODIAG_ENABLED"), "B: pro_res_classic_now is under PRODIAG_ENABLED")
nps = func(NP_H, "static void np_start(void)")
check(re.search(r"if \(!g_canvas_mode\) \{\s*g_np\.on = 0;", nps) is not None, "B: np_start requests no pool for a classic launch")
sta = func(MAIN_C, "static void safe_try_activate(uint32_t handle)")
check("if (g_is_neo > 0 && g_pro_cls_off && !g_canvas_mode) {" in sta, "B: frame 120 refuses a classic start whose strike failed")

if fails:
    print(f"test_pro_res_classic: {len(fails)} FAILED")
    sys.exit(1)
print("test_pro_res_classic: all checks passed")
