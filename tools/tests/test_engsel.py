#!/usr/bin/env python3
"""ENGSEL (2026-11-29): the launcher's FG path (06 BETA, R2: AUTO / NEW / CLASSIC 2.36) and the plugin's start decision.

A. The start decision of plugin_load as a model over every input (mode 8 or not, bench, PS4 Pro, Pro try, listed
   classic title, netpool flag lists the title, pool present, .nopool, classic-<title>.auto present, auto_canvas),
   composed from the real fgpath.h helpers in plugin_load's order, against the 2983c40 decision (written out below from
   main.c of 2983c40, plugin_load lines "int np_canvas = 0;" .. "g_ladder_classic_boot = 1"). AUTO must give the same
   outputs (canvas, classic boot, memo boots / read, np_install called, forced pool armed, netpool on) on every input.
   The decision table of the report is printed from the same run.
   BETAFIX4 A changed AUTO on purpose (ad02e06 plugin_load np_yield, busy_memo.h gbm_pool_yields, compiled here): a title
   off the classic list with classic-<title>.auto AND .nopool skips the pool, so the memo boots classic. AUTO == 2983c40
   everywhere except there; there the decision equals 2983c40's for the same start without the pool flag, with no
   np_install call (classic boots when the flag listed the title). NEW ignores the yield, CLASSIC is unaffected.
   PROPATH (2026-11-29): on a PS4 Pro the FG PATH is honoured; fgp_pro_start picks the start (AUTO: canvas try, classic
   after its strike pro_try-<t>.strike or a classic-<t>.auto, FG off after the classic strike pro_cls-<t>.strike; NEW:
   canvas; CLASSIC: classic, FG off after the classic strike). The two strike files are inputs too: a base PS4 start
   must not depend on them, and AUTO on a base PS4 is still 2983c40 + the BETAFIX4 yield = 08ccfa5 on every input.
B. Static: plugin_load uses the helpers exactly in that order and form (so the model is the code); the busy-memo rule
   writes nothing under NEW; the LADDER line names a non-AUTO choice; cfg_defaults sets fg_path / pro_try; the key is
   parsed, copied at start and kept by the in-game menu save.
C. Launcher: fg_path round trip vcfg_launcher.ini -> App -> config-<CUSA>.ini -> the plugin's own key parser; R2 on 06 BETA
   cycles AUTO -> NEW -> CLASSIC -> AUTO; save writes it to both files; the advisor names a CLASSIC choice.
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
OUT = ROOT / "build" / "tests" / "engsel"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8")
KV_H = (SRC / "ini_kv.h").read_text(encoding="utf-8") + "\n"   # ini_parse_kv_int lives here, shared with the fuzz harness
LMAIN = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")
LAPP = (ROOT / "launcher" / "src" / "app.c").read_text(encoding="utf-8")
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


def func(src, sig):
    i = src.index(sig)
    return src[i:src.index("\n}\n", i)]


# ---------------------------------------------------------------------------------------------------------------- A
CA = r'''
#include <stdio.h>
#include <string.h>
#include "fgpath.h"
#include "busy_memo.h"   /* gbm_pool_yields: BETAFIX4 A, the real helper */
typedef struct { int canvas, classic_boot, memo_boots, has_memo, np_install, forced_arm, np_on, fp, cv_try, pro_cls, pro_off; } Out;
typedef struct { int m8, bench, neo, pro_try, cls, listed, pool, nopool, memo, autoc, cvs, clss; } In;

/* np_install (netpool.h): the flag lists the title -> on; a listed classic title with .nopool -> off; returns forced */
static int np_install_model(const In *x, int classic_title, int *np_on)
{
    if (!x->listed) return 0;
    if (classic_title && x->nopool) return 0;
    *np_on = 1;
    return classic_title;
}

/* 2983c40 main.c plugin_load, written out */
static Out decide_base(const In *x)
{
    Out o; memset(&o, 0, sizeof(o));
    int m = x->m8 ? 8 : 0, np_canvas = 0;
    if (m == 8 && !x->bench) { o.np_install = 1; np_canvas = np_install_model(x, x->neo > 0 ? 0 : x->cls, &o.np_on); }
    o.canvas = m == 8 && !x->bench && (!x->cls || np_canvas);
    if (x->neo <= 0 && m == 8 && !x->bench && !np_canvas && x->autoc && x->cls && x->pool && !x->nopool) {
        o.forced_arm = 1; o.np_on = 1; np_canvas = 1; o.canvas = 1;
    }
    o.memo_boots = x->neo <= 0 && x->autoc && m == 8 && !x->bench && !x->cls && !o.np_on;
    o.has_memo = o.memo_boots ? x->memo : 0;
    if (o.has_memo) o.canvas = 0;
    if (x->neo > 0 && m == 8 && !x->bench) {
        if (x->pro_try) o.canvas = 0; else { o.canvas = 1; o.has_memo = 0; }
    }
    o.classic_boot = x->autoc && m == 8 && !x->bench && !o.canvas;
    return o;
}

/* HEAD plugin_load: the fgpath.h helpers in its order; yield_on 0 = the same without BETAFIX4's np_yield */
static int g_yield_on = 1, g_last_yield;
static Out decide_head(const In *x, int want)
{
    Out o; memset(&o, 0, sizeof(o));
    int m = x->m8 ? 8 : 0, np_canvas = 0;
    int fp = fgp_effective(want, x->neo, m, x->bench, 0);
    o.fp = fp;
    /* PROPATH: the Pro start (plugin_load: the trial flag needs no classic strike; fp_np for the netpool / canvas helpers) */
    int trial = x->neo > 0 && x->pro_try && !x->clss, fp_np = fp, pp = 0;
    if (x->neo > 0 && m == 8 && !x->bench) {
        pp = trial ? FGP_PRO_CLASSIC : fgp_pro_start(fp, x->cvs, x->clss, fp == FGP_AUTO ? x->memo : 0, 0);
        o.cv_try = pp == FGP_PRO_CANVAS;
        o.pro_cls = !trial && pp != FGP_PRO_CANVAS;
        o.pro_off = pp == FGP_PRO_OFF;
        if (pp != FGP_PRO_CANVAS) fp_np = FGP_CLASSIC;
    }
    int np_yield = g_yield_on && fp == FGP_AUTO && m == 8 && !x->bench && x->neo <= 0 && x->autoc &&
                   gbm_pool_yields(x->memo, x->nopool, x->cls);
    g_last_yield = np_yield;
    if (!np_yield && fgp_np_install_ok(m, x->bench, fp_np)) { o.np_install = 1; np_canvas = np_install_model(x, x->neo > 0 ? 0 : x->cls, &o.np_on); }
    o.canvas = fgp_canvas_mode(m, x->bench, x->cls, np_canvas, fp_np);
    if (fgp_force_pool(x->neo, m, x->bench, np_canvas, x->autoc, x->cls, 1, 0, fp_np) && x->pool && (fp == FGP_NEW || !x->nopool)) {
        o.forced_arm = 1; o.np_on = 1; np_canvas = 1; o.canvas = 1;
    }
    int base_boots = x->neo <= 0 && x->autoc && m == 8 && !x->bench && !x->cls && !o.np_on;
    o.memo_boots = fgp_memo_boots(base_boots, fp);
    o.has_memo = o.memo_boots ? x->memo : 0;
    if (o.has_memo) o.canvas = 0;
    if (x->neo > 0 && m == 8 && !x->bench) {
        if (trial) o.canvas = 0;
        else if (o.pro_cls) { o.canvas = 0; o.has_memo = 0; }
        else { o.canvas = 1; o.has_memo = 0; if (fp == FGP_AUTO) o.memo_boots = 1; }
    }
    o.classic_boot = x->autoc && m == 8 && !x->bench && !o.canvas;
    return o;
}

static const char *path_of(const Out *o, int m8, int bench) { return !m8 || bench ? "none" : o->canvas ? "canvas" : "classic"; }

/* GOVBUSY6: the busy memo's files (main.c busy_memo_write: classic-.auto always, .nopool when gbm_busy_nopool(np_on))
   fed into the next start under AUTO. Sessions on the canvas: listed title + pool (forced arm), unlisted + the kit's
   pool flag, unlisted + auto step 2 (the pool armed at frame 120: np_on in the session, not at the next boot), unlisted
   without a pool. Each must come out classic */
static int busy_next_start_classic(void)
{
    struct { const char *name; int cls, listed, pool, step2; } c[] = {
        { "listed title + pool", 1, 0, 1, 0 }, { "unlisted + kit pool flag", 0, 1, 1, 0 },
        { "unlisted + auto step 2", 0, 0, 1, 1 }, { "unlisted, no pool", 0, 0, 0, 0 } };
    int bad = 0;
    for (unsigned i = 0; i < sizeof(c) / sizeof(c[0]); i++) {
        In s = { 1, 0, 0, 0, c[i].cls, c[i].listed, c[i].pool, 0, 0, 1, 0, 0 };
        Out so = decide_head(&s, FGP_AUTO);
        int np_on = so.np_on || c[i].step2;   /* step 2 arms the pool at frame 120 (g_auto_np_tried) */
        In nx = s;
        nx.memo = 1;
        nx.nopool = gbm_busy_nopool(np_on);
        Out no = decide_head(&nx, FGP_AUTO);
        int ok = so.canvas && !no.canvas && no.classic_boot;
        printf("busy memo, %s: session %s, files .auto%s -> next start %s%s\n", c[i].name, so.canvas ? "canvas" : "classic",
               nx.nopool ? " + .nopool" : "", no.canvas ? "canvas" : "classic", ok ? "" : "  <-- WRONG");
        if (!ok) bad++;
        /* the old writer (2983c40..cb5f788): .nopool only with forced || auto step 2 */
        In ox = s; ox.memo = 1; ox.nopool = np_on && (so.forced_arm || c[i].cls || c[i].step2);
        Out oo = decide_head(&ox, FGP_AUTO);
        printf("    old writer: .auto%s -> next start %s\n", ox.nopool ? " + .nopool" : "", oo.canvas ? "canvas" : "classic");
    }
    return bad;
}

int main(void)
{
    if (busy_next_start_classic()) { printf("GOVBUSY6: a busy memo that does not make the next start classic\n"); return 1; }
    int bad = 0, n = 0, honoured_new = 0, honoured_cls = 0, n_yield = 0, n_yield_diff = 0, n_pro = 0;
    for (int b = 0; b < 4096; b++) {
        In x = { b & 1, (b >> 1) & 1, (b >> 2) & 1, (b >> 3) & 1, (b >> 4) & 1, (b >> 5) & 1, (b >> 6) & 1, (b >> 7) & 1, (b >> 8) & 1, (b >> 9) & 1,
                 (b >> 10) & 1, (b >> 11) & 1 };
        if (x.pro_try && !x.neo) continue;
        if (!x.neo && (x.cvs || x.clss)) {   /* PROPATH: a base PS4 never reads the Pro strike files */
            In z = x; z.cvs = z.clss = 0;
            for (int v = 0; v <= 2; v++) { Out p = decide_head(&x, v), q = decide_head(&z, v);
                if (memcmp(&p, &q, sizeof(p))) { printf("FAIL base depends on a Pro strike at %d\n", b); bad = 1; } }
            continue;
        }
        if (x.neo) {   /* PROPATH: the Pro table, from the rule written out here (not from fgpath.h) */
            if (x.m8 && !x.bench) {
                n_pro++;
                int trial = x.pro_try && !x.clss;
                for (int v = 0; v <= 2; v++) {
                    Out p = decide_head(&x, v);
                    int want_canvas, want_off = 0;
                    if (trial) want_canvas = 0;
                    else if (v == FGP_NEW) want_canvas = 1;
                    else if (x.clss) { want_canvas = 0; want_off = 1; }
                    else if (v == FGP_CLASSIC) want_canvas = 0;
                    else want_canvas = !(x.cvs || x.memo);
                    if (p.canvas != want_canvas || p.pro_off != want_off || p.fp != v || p.cv_try != (want_canvas && !trial) ||
                        p.pro_cls != (!trial && !want_canvas) || p.has_memo ||
                        (!want_canvas && (p.np_install || p.np_on)) || (want_canvas && v == FGP_AUTO && !p.memo_boots) ||
                        p.classic_boot != (x.autoc && !want_canvas)) { printf("FAIL Pro value %d at input %d\n", v, b); bad = 1; }
                }
            } else {   /* no pipeline / bench: AUTO for every value, as on a base PS4 */
                Out h0 = decide_head(&x, 0);
                for (int v = 1; v <= 2; v++) { Out p = decide_head(&x, v); p.fp = 0;
                    if (memcmp(&h0, &p, sizeof(p))) { printf("FAIL Pro not-honoured at %d\n", b); bad = 1; } }
            }
            continue;
        }
        n++;
        Out r = decide_base(&x), h = decide_head(&x, FGP_AUTO);
        int y = g_last_yield;
        h.fp = 0;
        if (!y) {
            if (memcmp(&r, &h, sizeof(r))) { printf("FAIL AUTO differs at input %d\n", b); bad = 1; }
        } else {   /* BETAFIX4 A: the start decides as 2983c40 without the pool flag, np_install not called */
            n_yield++;
            In nl = x; nl.listed = 0;
            Out e = decide_base(&nl); e.np_install = 0;
            if (memcmp(&e, &h, sizeof(e))) { printf("FAIL yield case at input %d\n", b); bad = 1; }
            if (!x.memo || !x.nopool || x.cls || x.neo || x.bench || !x.m8 || !x.autoc) { printf("FAIL yield outside its case %d\n", b); bad = 1; }
            if (h.canvas || !h.has_memo || !h.classic_boot || h.np_on) { printf("FAIL yield does not boot classic at %d\n", b); bad = 1; }
            if (x.listed) { n_yield_diff++; if (!r.canvas || r.has_memo) { printf("FAIL 2983c40 expected canvas at %d\n", b); bad = 1; } }
            else if (memcmp(&r, &h, sizeof(r)) && (r.np_install != 1 || h.np_install != 0)) { printf("FAIL unlisted yield at %d\n", b); bad = 1; }
        }
        /* NEW ignores the yield, CLASSIC is unaffected by it */
        for (int v = FGP_NEW; v <= FGP_CLASSIC; v++) {
            g_yield_on = 1; Out with = decide_head(&x, v);
            g_yield_on = 0; Out without = decide_head(&x, v);
            g_yield_on = 1;
            if (memcmp(&with, &without, sizeof(with))) { printf("FAIL value %d depends on the yield at %d\n", v, b); bad = 1; }
        }
        /* an unknown value read from the file is AUTO too */
        Out u = decide_head(&x, 7); u.fp = 0;
        if (memcmp(&h, &u, sizeof(h))) { printf("FAIL value 7 is not AUTO at input %d\n", b); bad = 1; }
        Out nw = decide_head(&x, FGP_NEW), cl = decide_head(&x, FGP_CLASSIC);
        int plain = x.m8 && !x.bench;   /* neo is handled above */
        if (plain) {
            honoured_new++; honoured_cls++;
            if (!nw.canvas || nw.memo_boots || nw.has_memo || nw.fp != FGP_NEW) { printf("FAIL NEW not canvas at %d\n", b); bad = 1; }
            if (x.cls && x.pool && x.autoc && !nw.np_on) { printf("FAIL NEW listed title with a pool not on the pool at %d\n", b); bad = 1; }
            if (cl.canvas || cl.np_install || cl.np_on || cl.memo_boots || cl.fp != FGP_CLASSIC) { printf("FAIL CLASSIC at %d\n", b); bad = 1; }
            if (x.autoc && !cl.classic_boot) { printf("FAIL CLASSIC ladder boot at %d\n", b); bad = 1; }
        } else {
            nw.fp = cl.fp = 0;   /* not honoured: exactly AUTO (HEAD's AUTO, yield included) */
            if (memcmp(&h, &nw, sizeof(h)) || memcmp(&h, &cl, sizeof(h))) { printf("FAIL not-honoured != AUTO at %d\n", b); bad = 1; }
        }
    }
    /* the report table: plain base PS4 start (mode 8, auto_canvas on) unless the row says otherwise */
    const char *rows[] = { "nothing on disk, canvas title", "classic-<t>.auto present", ".nopool present (listed, pool)",
                           "listed classic title, no pool", "listed classic title, pool", "PS4 Pro", "bench",
                           "memo + .nopool, pool flag lists it", "memo + .nopool, not listed",
                           "Pro, nothing on disk", "Pro, classic-<t>.auto (canvas failed)", "Pro, canvas strike pro_try-",
                           "Pro, classic strike pro_cls-", "Pro, both strikes", "Pro, flag 'classic' (dev trial)" };
    In ins[15] = { { 1, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0 }, { 1, 0, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0 }, { 1, 0, 0, 0, 1, 1, 1, 1, 0, 1, 0, 0 },
                   { 1, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0 }, { 1, 0, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0 }, { 1, 0, 1, 0, 0, 0, 0, 0, 1, 1, 0, 0 },
                   { 1, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0 }, { 1, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0 }, { 1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0, 0 },
                   { 1, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0 }, { 1, 0, 1, 0, 0, 1, 1, 0, 1, 1, 0, 0 }, { 1, 0, 1, 0, 0, 1, 1, 0, 0, 1, 1, 0 },
                   { 1, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 1 }, { 1, 0, 1, 0, 0, 1, 1, 0, 1, 1, 1, 1 }, { 1, 0, 1, 1, 0, 1, 1, 0, 0, 1, 0, 0 } };
    for (int i = 0; i < 15; i++) {
        Out a = decide_head(&ins[i], 0), nw = decide_head(&ins[i], 1), cl = decide_head(&ins[i], 2);
        printf("ROW | %-38s | AUTO %-7s%s%s | NEW %-7s%s%s | CLASSIC %-7s%s%s\n", rows[i],
               path_of(&a, ins[i].m8, ins[i].bench), a.pro_off ? " FG off" : "", a.np_on ? "+pool" : "",
               path_of(&nw, ins[i].m8, ins[i].bench), nw.pro_off ? " FG off" : "", nw.fp != 1 ? " (AUTO)" : nw.np_on ? "+pool" : "",
               path_of(&cl, ins[i].m8, ins[i].bench), cl.pro_off ? " FG off" : "", cl.fp != 2 ? " (AUTO)" : "");
    }
    if (n_yield != 4 || n_yield_diff != 2) { printf("FAIL yield case count %d / %d\n", n_yield, n_yield_diff); bad = 1; }
    if (n_pro != 2048 / 8 * 2) { printf("FAIL Pro input count %d\n", n_pro); bad = 1; }
    printf("A: %d base inputs, AUTO == 2983c40 except the BETAFIX4 yield (%d inputs, %d of them change the path: listed -> classic); "
           "NEW/CLASSIC honoured on %d / %d plain starts, independent of the yield; base independent of the Pro strikes; "
           "%d Pro starts x 3 values as the PROPATH rule: %s\n", n, n_yield, n_yield_diff, honoured_new,
           honoured_cls, n_pro, bad ? "FAILED" : "OK");
    return bad;
}
'''
outA = run_c("engsel_a", CA)
print(outA.strip())
check("OK" in outA.splitlines()[-1] if outA.strip() else False, "A: decision model")

# effective value: reasons
CE = r'''
#include <stdio.h>
#include "fgpath.h"
int main(void) {
    const char *w; int bad = 0;
    if (fgp_effective(1, 0, 8, 0, &w) != 1 || w) bad = 1;
    if (fgp_effective(2, 0, 8, 0, &w) != 2 || w) bad = 1;
    if (fgp_effective(0, 1, 8, 0, &w) != 0 || w) bad = 1;           /* AUTO asked: no reason */
    if (fgp_effective(2, 1, 8, 0, &w) != 2 || w) bad = 1;           /* Pro: honoured since PROPATH (was AUTO, ENGSEL) */
    if (fgp_effective(1, 1, 8, 0, &w) != 1 || w) bad = 1;
    if (fgp_effective(1, 0, 8, 1, &w) != 0 || !w) bad = 1;          /* bench */
    if (fgp_effective(2, 0, 0, 0, &w) != 0 || !w) bad = 1;          /* no mode 8 pipeline */
    if (fgp_effective(-1, 0, 8, 0, &w) != 0 || w) bad = 1;
    printf(bad ? "E: FAILED\n" : "E: OK\n");
    return bad;
}
'''
check("E: OK" in run_c("engsel_e", CE), "A: fgp_effective reasons")

CP = r'''
#include <stdio.h>
#include <string.h>
#include "fgpath.h"
int main(void)
{
    const char *w; int bad = 0;
    if (fgp_pin_classic(FGP_NEW, 1, 1, &w) != FGP_CLASSIC || !w || strcmp(w, "title pinned to classic")) bad = 1;
    if (fgp_pin_classic(FGP_NEW, 0, 1, &w) != FGP_NEW || w) bad = 1;       /* base PS4: unchanged */
    if (fgp_pin_classic(FGP_NEW, 1, 0, &w) != FGP_NEW || w) bad = 1;       /* not pinned */
    if (fgp_pin_classic(FGP_AUTO, 1, 1, &w) != FGP_AUTO || w) bad = 1;
    if (fgp_pin_classic(FGP_CLASSIC, 1, 1, &w) != FGP_CLASSIC || w) bad = 1;
    printf(bad ? "P: FAILED\n" : "P: OK\n");
    return bad;
}
'''
check("P: OK" in run_c("engsel_pin", CP), "A: fgp_pin_classic drops NEW only on a Pro pinned title")
# #81: base PS4 classic default for the CUSA18723 family (cv_base_classic_title): AUTO only, base PS4 only
CB = r"""
#include <stdio.h>
#include <string.h>
#include "fgpath.h"
int main(void)
{
    const char *w; int bad = 0;
    if (fgp_base_classic(FGP_AUTO, 0, 1, &w) != FGP_CLASSIC || !w ||
        strcmp(w, "title defaults to classic 2.36 on a base PS4")) bad = 1;
    if (fgp_base_classic(FGP_AUTO, 1, 1, &w) != FGP_AUTO || w) bad = 1;         /* PS4 Pro: unchanged */
    if (fgp_base_classic(FGP_AUTO, 0, 0, &w) != FGP_AUTO || w) bad = 1;         /* not listed */
    if (fgp_base_classic(FGP_NEW, 0, 1, &w) != FGP_NEW || w) bad = 1;           /* launcher NEW wins */
    if (fgp_base_classic(FGP_CLASSIC, 0, 1, &w) != FGP_CLASSIC || w) bad = 1;   /* launcher CLASSIC: no reason */
    printf(bad ? "BC: FAILED\n" : "BC: OK\n");
    return bad;
}
"""
check("BC: OK" in run_c("engsel_base", CB), "A: fgp_base_classic turns AUTO into CLASSIC only on a base PS4 listed title")
_dh0 = (SRC / "debug_hooks.h").read_text(encoding="utf-8")
_i_bct = _dh0.index("static inline int __attribute__((unused)) cv_base_classic_title(void)")
BCT = r"""
#include <stdio.h>
#include <string.h>
#include "../../overlay/title_families.h"
static const char *g_title_id;
""" + _dh0[_i_bct:_dh0.index("\n}\n", _i_bct) + 3] + r"""
int main(void)
{
    static const char *const on[] = { "CUSA18723", "CUSA18742", "CUSA28863", "CUSA08519", "CUSA03041", "CUSA08532",
                                      "CUSA08568", "CUSA17419", "CUSA17416", "CUSA18007", "CUSA16490", "CUSA16596" };
    static const char *const off[] = { "CUSA16734", "CUSA16725", "CUSA18278", "CUSA16579", "CUSA13801", "CUSA05571", "" };
    int bad = 0;
    for (unsigned i = 0; i < sizeof(on) / sizeof(on[0]); i++) { g_title_id = on[i]; bad |= !cv_base_classic_title(); }
    for (unsigned i = 0; i < sizeof(off) / sizeof(off[0]); i++) { g_title_id = off[i]; bad |= cv_base_classic_title(); }
    printf(bad ? "BCT: FAILED\n" : "BCT: OK\n");
    return bad;
}
"""
check("BCT: OK" in run_c("engsel_base_list", BCT),
      "A: the base PS4 classic default lists four more titles; CUSA16596 without the rest of its family")
_m0 = MAIN_C.replace("\r\n", "\n")
_i_pin = _m0.find("fgp_pin_classic(g_cfg.fg_path, g_is_neo, cv_pro_classic_pin_title(), &fgp_pin_why)")
_i_base = _m0.find("fg_want = fgp_base_classic(fg_want, g_is_neo, m == 8 && !g_bench_enabled && cv_base_classic_title(), &fgp_base_why);")
_i_eff = _m0.find("int fp = fgp_effective(fg_want, g_is_neo, m, g_bench_enabled, &fgp_why);")
check(0 <= _i_pin < _i_base < _i_eff, "B: plugin_load applies the base PS4 classic default after the pin, before fgp_effective")
check(_m0.count("cv_base_classic_title()") == 1, "B: cv_base_classic_title used once (plugin_load)")
check("if (g_fgp_want != FGP_AUTO && !g_fgp_base)" in func(_m0, "static void ladder_finish_frame120(uint32_t handle)"),
      "B: the LADDER line has no [fg_path CLASSIC honoured] prefix for the built-in base PS4 default")
check("g_fgp_base = fgp_base_why != 0;" in _m0, "B: g_fgp_base set from the base PS4 default only")
_dh = (SRC / "debug_hooks.h").read_text(encoding="utf-8")
check('strcmp(g_title_id, "CUSA13801") == 0' in _dh.split("cv_pro_classic_pin_title")[1][:120], "A: CUSA13801 is pinned to classic on Pro")
check("fgp_pin_classic(g_cfg.fg_path, g_is_neo, cv_pro_classic_pin_title(), &fgp_pin_why)" in MAIN_C.replace("\r\n", "\n"), "B: plugin_load applies the pin before fgp_effective")
check("fg_path NEW ignored: %s" in MAIN_C.replace("\r\n", "\n"), "B: the pin is logged")

# ---------------------------------------------------------------------------------------------------------------- B
MAIN_C = MAIN_C.replace("\r\n", "\n")   # main.c is CRLF in the repo
pl = MAIN_C[MAIN_C.index("int fp = fgp_effective(fg_want, g_is_neo, m, g_bench_enabled, &fgp_why);"):]
pl = pl[:pl.index("g_late60_done = 0;")]
order = ["int pp = g_pro_try ? FGP_PRO_CLASSIC : fgp_pro_start(fp, pro_cv_struck, pro_cls_struck, memo_now, &pw);",
         "if (pp != FGP_PRO_CANVAS) { fp_np = FGP_CLASSIC; g_pro_strike_kind = \"pro_cls\"; }",
         "int np_yield = fp == FGP_AUTO && m == 8 && !g_bench_enabled && g_is_neo <= 0 && g_auto_canvas &&\n"
         "                       gbm_pool_yields(classic_memo_read(0, 0), np_strike_read(), cv_classic_title());",
         "        if (!np_yield && fgp_np_install_ok(m, g_bench_enabled, fp_np)) np_canvas = np_install((g_is_neo > 0) ? 0 : cv_classic_title());\n",
         "g_canvas_mode = fgp_canvas_mode(m, g_bench_enabled, cv_classic_title(), np_canvas, fp_np);",
         "if (fgp_force_pool(g_is_neo, m, g_bench_enabled, np_canvas, g_auto_canvas, cls_title, 1, 0, fp_np) &&\n"
         "            np_pool_present() && (fp == FGP_NEW || !np_strike_read())) {",
         "g_memo_boots = classic_memo_boots(g_is_neo, g_auto_canvas, m, g_bench_enabled, cls_title, np_armed);",
         "g_memo_boots = fgp_memo_boots(g_memo_boots, fp);",
         "int has_memo = g_memo_boots ? classic_memo_read(g_ladder_memo_line, sizeof(g_ladder_memo_line)) : 0;",
         "if (has_memo) g_canvas_mode = 0;",
         "if (g_is_neo > 0 && m == 8 && !g_bench_enabled) {\n            if (g_pro_try) {",
         "g_ladder_classic_boot = 1;"]
pos = -1
for o in order:
    i = pl.find(o)
    check(i > pos, f"B: plugin_load step in order: {o[:60]}")
    pos = max(pos, i)
check("static int classic_memo_boots(int neo, int auto_canvas, int m, int bench, int cls_title, int np_armed)\n{\n"
      "    return neo <= 0 && auto_canvas && m == 8 && !bench && !cls_title && !np_armed;" in MAIN_C, "B: classic_memo_boots as in the model")
io = MAIN_C[MAIN_C.index("int d = gbm_decide(n, s_busy_memo"):]
io = io[:io.index("#if defined(CV_C236)")]
check("if (d == GBM_WRITE && g_fgp == FGP_NEW)" in io and io.index("g_fgp == FGP_NEW") < io.index("busy_memo_write()"),
      "B: NEW writes no busy memo")
lad = func(MAIN_C, "static void ladder_finish_frame120(uint32_t handle)")
check("if (g_fgp_want != FGP_AUTO && !g_fgp_base)" in lad and lad.count("step, tag, fgp_pre, why,") == 2, "B: the LADDER line names a non-AUTO choice")
check('"classic 2.36 from plugin_load (launcher FG path CLASSIC 2.36)"' in lad, "B: ladder reason for CLASSIC")
check("c->fg_path        = 0;" in func(MAIN_C, "static void cfg_defaults(fg_config_t *c)") and
      "c->pro_try        = 0;" in func(MAIN_C, "static void cfg_defaults(fg_config_t *c)"), "B: cfg_defaults sets fg_path / pro_try")
check('else if (strcmp(key, "fg_path") == 0) c->fg_path = (val == 1 || val == 2) ? val : 0;' in MAIN_C, "B: key parsed")
check("g_cfg.fg_path       = c.fg_path;" in func(MAIN_C, "static void load_early_adapt_cfg(void)"), "B: copied before plugin_load decides")
sv = func(MAIN_C, "static void cfg_save_game_ini(void)")
check('if (c.fg_path) fprintf(f, "fg_path = %d\\n", c.fg_path);' in sv and 'if (c.pro_try) fprintf(f, "pro_try = 1\\n");' in sv,
      "B: the in-game menu save keeps the launcher keys")

# ---------------------------------------------------------------------------------------------------------------- C
core = LMAIN[LMAIN.index("/* pro try core */"):LMAIN.index("/* end pro try core */")]
ini_int = func(LMAIN, "static int ini_int(const char *text, const char *key, int def)") + "\n}\n"
kv = func(KV_H, "static int ini_parse_kv_int(") + "\n}\n"
CC = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
''' + ini_int + core + kv + r'''
static int plugin_reads(const char *text) {   /* the plugin: key / value per line, the parse rule of parse_ini_file_ex */
    int v = 0; char line[128];
    for (const char *p = text; *p;) {
        size_t n = 0; while (p[n] && p[n] != '\n' && n + 1 < sizeof(line)) { line[n] = p[n]; n++; }
        line[n] = 0; p += n; if (*p == '\n') p++;
        char key[32] = {0}; int val = 0;
        if (ini_parse_kv_int(line, key, sizeof(key), &val) && !strcmp(key, "fg_path")) v = (val == 1 || val == 2) ? val : 0;
    }
    return v;
}
int main(void) {
    int bad = 0;
    for (int v = 0; v < 3; v++) {
        char li[768] = "fg=1\ndark_theme=1\npro_try=0\n";
        fg_path_append(li, sizeof(li), v);
        if (fg_path_from_ini(li) != v) { printf("FAIL launcher ini %d\n", v); bad = 1; }
        char gc[768] = "framegen=1\nmanual_mode=0\nbelow30=0\nshallow_queue=0\n";
        pro_try_append(gc, sizeof(gc), 0);
        fg_path_append(gc, sizeof(gc), fg_path_from_ini(li));
        if (plugin_reads(gc) != v) { printf("FAIL config -> plugin %d\n", v); bad = 1; }
    }
    if (fg_path_from_ini("") || fg_path_from_ini(NULL) || fg_path_from_ini("fg_path=5\n")) { printf("FAIL defaults\n"); bad = 1; }
    if (fg_path_next(0) != 1 || fg_path_next(1) != 2 || fg_path_next(2) != 0 || fg_path_next(9) != 0) { printf("FAIL cycle\n"); bad = 1; }
    char full[24] = "0123456789abcdef"; fg_path_append(full, sizeof(full), 2);
    if (strcmp(full, "0123456789abcdef")) { printf("FAIL bounded\n"); bad = 1; }
    printf(bad ? "C: FAILED\n" : "C: OK\n");
    return bad;
}
'''
check("C: OK" in run_c("engsel_c", CC), "C: launcher round trip")
ls = func(LMAIN, "static void load_settings(App *a)")
check("a->fg_path = fg_path_from_ini(t);" in ls, "C: load_settings")
ss = func(LMAIN, "static void save_settings(App *a)")
check(ss.count("fg_path_append(buf, sizeof(buf), a->fg_path);") == 2, "C: save_settings writes both files")
check("if (b & PAD_R2) return ACT_FG_PATH_CYCLE;" in func(LAPP, "int app_input(App *a, uint32_t b)"), "C: R2 on 06 BETA")
check("else if (act == ACT_FG_PATH_CYCLE) do_fg_path_cycle(a);" in LMAIN, "C: dispatched")
check("fg_path_next(a->fg_path)" in func(LMAIN, "static void do_fg_path_cycle(App *a)"), "C: cycles")
check('strstr(line, "[fg_path CLASSIC honoured]")' in LMAIN and '"[fg_path %s %s%s] "' in MAIN_C, "C: advisor reads the plugin's tag")

if fails:
    print(f"test_engsel: {len(fails)} FAILED")
    sys.exit(1)
print("test_engsel: all checks passed")
