#!/usr/bin/env python3
"""BETAFIX2 D: late canvas start (late60) on by default for base PS4 1920x1080 SDR (classic/source/main.c "late60 core",
"late60 flag core", vnotify.c VN_LADDER_LATE60), compiled on the host.

A. flag file: absent -> default (scope-gated); '0' / 'off' -> off (kill switch); '1' / 'on' / '*' / 'all' / empty / this
   CUSA -> forced; a CUSA list without this title -> off; plugin_load: a strike file or the default on a PS4 Pro -> off.
B. scope: the default fires only on base PS4 1920x1080 with an SDR scanout (8-bit, or 0x88000000 10-bit); PS4 Pro,
   1280x720, HDR10 PQ 0x88740000 or an unknown format: never by default, forced by the file.
C. state machine over ~0.5 s fps windows (tick): 60 -> 30 arms after 16 class-30 windows (8 s) and fires once;
   60 that stays 60 never arms; 30 <-> 60 flapping restarts the streak; memory hibernation / game allocating hold it
   (WAIT until quiet); kill switch and strike: nothing ever fires.
D. on-screen texts: the late start says what happened (FG started / could not start (reason)); the frame-120
   native_60fps text says when a drop to 30 will be tried; ASCII, <= 80 characters, once per session.
E. main.c wiring: tick, plugin_load, io_thread, ladder_finish_frame120, safe_refuse and the version upgrade use the
   core (static checks).
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CFG_PATH = ROOT / "config.json"
cfg = json.loads(CFG_PATH.read_text(encoding="utf-8")) if CFG_PATH.exists() else {}
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(cfg["llvm_bin"]) if "llvm_bin" in cfg else None
USE_WIN_LLI = sys.platform == "win32" and LLVM is not None and (LLVM / "clang.exe").exists()
OUT = ROOT / "build" / "tests" / "betafix2"

MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")


def between(text: str, a: str, b: str) -> str:
    i = text.find(a)
    if i < 0:
        raise SystemExit(f"test_betafix2: no '{a}' in main.c (late60 default not implemented)")
    j = text.find(b, i)
    if j < 0:
        raise SystemExit(f"test_betafix2: no '{b}' in main.c")
    return text[i:j + len(b)]


def defines() -> str:
    out = []
    for name in ("LATE60_MIN_30_WINS",):
        mm = re.search(r"^#define " + name + r"\s+\S+", MAIN_C, re.M)
        if not mm:
            raise SystemExit(f"test_betafix2: no #define {name}")
        out.append(mm.group(0))
    return "\n".join(out)


PROG = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#define VN_HOST 1
#include "vnotify.c"
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
uint64_t vn_now(void) { return 1000000; }
void vn_host_send(const char *t) { (void)t; }
int vn_host_flag(char *b, int cap) { (void)b; (void)cap; return 0; }
@DEFINES@
@CORE@
@FLAGCORE@

/* tick's late60 path, window by window: fps x10 as sm_rfps, the class test of tick, single shot (g_late60_done) */
typedef struct { int wins, done, fired_at, waits, scope; } sim_t;
static int sim_window(sim_t *s, int w, int flag, int scope_ok, unsigned fps10, int hib, int quiet)
{
    int cls = (fps10 >= 480u && fps10 <= 750u) ? 60 : (fps10 >= 120u && fps10 < 400u ? 30 : 0);
    s->wins = late60_win(s->wins, cls, fps10 / 10.0);
    if (s->done || cls != 30) return L60_NO;   /* tick: the trigger branch runs while the game is in the 30 class */
    int r = late60_fire_check(flag, scope_ok, s->wins, hib, quiet);
    if (r == L60_FIRE) { s->done = 1; s->fired_at = w; }
    if (r == L60_WAIT) s->waits++;
    if (r == L60_SCOPE) s->scope++;
    return r;
}
static sim_t run(int flag, int scope_ok, const unsigned *seq, int n, int hib_from, int hib_to, int busy_to)
{
    sim_t s; memset(&s, 0, sizeof(s)); s.fired_at = -1;
    for (int w = 0; w < n; w++) sim_window(&s, w, flag, scope_ok, seq[w], w >= hib_from && w < hib_to, w >= busy_to);
    return s;
}
static unsigned seq[400];
static int fill(int at, int n, unsigned fps10) { for (int i = 0; i < n; i++) seq[at + i] = fps10; return at + n; }

int main(void)
{
    /* A: the file */
    ASSERT(late60_decide(NULL, "CUSA00001") == LATE60_DEFAULT);
    ASSERT(late60_decide("0", "CUSA00001") == LATE60_OFF);
    ASSERT(late60_decide("0\n", "CUSA00001") == LATE60_OFF);
    ASSERT(late60_decide("OFF\r\n", "CUSA00001") == LATE60_OFF);
    ASSERT(late60_decide("1", "CUSA00001") == LATE60_FORCED);
    ASSERT(late60_decide("on", "CUSA00001") == LATE60_FORCED);
    ASSERT(late60_decide("", "CUSA00001") == LATE60_FORCED);
    ASSERT(late60_decide("# note\n", "CUSA00001") == LATE60_FORCED);
    ASSERT(late60_decide("CUSA00001", "CUSA00001") == LATE60_FORCED);
    ASSERT(late60_decide("CUSA00002", "CUSA00001") == LATE60_OFF);
    ASSERT(late60_boot_flag(LATE60_DEFAULT, 0, 0) == LATE60_DEFAULT);
    ASSERT(late60_boot_flag(LATE60_DEFAULT, 1, 0) == LATE60_OFF);     /* Pro: off by default */
    ASSERT(late60_boot_flag(LATE60_FORCED, 1, 0) == LATE60_FORCED);   /* Pro: the file may force it */
    ASSERT(late60_boot_flag(LATE60_DEFAULT, 0, 1) == LATE60_OFF);     /* strike */
    ASSERT(late60_boot_flag(LATE60_FORCED, 0, 1) == LATE60_OFF);
    ASSERT(late60_boot_flag(LATE60_OFF, 0, 0) == LATE60_OFF);
    printf("A flag: absent=default, '0'/'off'=off, '1'/on/empty/this CUSA=forced, other CUSA=off; Pro default off; strike off\n");

    /* B: scope */
    ASSERT(late60_scope_ok(0, 1920, 1080, 1, 10, 0x80000000u));
    ASSERT(late60_scope_ok(0, 1920, 1080, 1, 9, 0x88000000u));
    ASSERT(!late60_scope_ok(1, 1920, 1080, 1, 10, 0x80000000u));       /* Pro */
    ASSERT(!late60_scope_ok(0, 1280, 720, 1, 10, 0x80000000u));        /* 720p */
    ASSERT(!late60_scope_ok(0, 3840, 2160, 1, 10, 0x80000000u));
    ASSERT(!late60_scope_ok(0, 1920, 1080, 1, 9, 0x88740000u));        /* HDR10 PQ */
    ASSERT(!late60_scope_ok(0, 1920, 1080, 0, 0, 0x12345678u));        /* unsupported format */
    ASSERT(late60_gate(LATE60_DEFAULT, 1) && !late60_gate(LATE60_DEFAULT, 0));
    ASSERT(late60_gate(LATE60_FORCED, 0) && late60_gate(LATE60_FORCED, 1));
    ASSERT(!late60_gate(LATE60_OFF, 1));
    printf("B scope: default only base 1920x1080 SDR (8-bit / 0x88000000); Pro, 720p, 4K, HDR PQ, unknown fmt: off unless forced\n");

    /* C1: 60 (menu) -> 30 (gameplay): arms after 16 windows at 30 and fires once */
    int e = fill(0, 40, 599); e = fill(e, 60, 299);
    sim_t s = run(LATE60_DEFAULT, 1, seq, e, -1, -1, 0);
    ASSERT(s.done && s.fired_at == 40 + LATE60_MIN_30_WINS - 1);
    printf("C1 60 -> 30: fires at window %d (%d x 0.5 s at 30 fps), once\n", s.fired_at, LATE60_MIN_30_WINS);
    /* C2: 60 stays 60 (with 1-window hitches to 45 fps) -> never */
    e = 0; for (int i = 0; i < 50; i++) { e = fill(e, 7, 599); e = fill(e, 1, 450); }
    s = run(LATE60_DEFAULT, 1, seq, e, -1, -1, 0);
    ASSERT(!s.done && s.wins == 0);
    printf("C2 60 stays 60 (hitches to 45 fps): never arms over %d windows\n", e);
    /* C3: flapping 30 <-> 60 every 5 s (cutscene / menu) -> never; then a real 8 s at 30 -> fires */
    e = fill(0, 20, 599);
    for (int i = 0; i < 12; i++) { e = fill(e, LATE60_MIN_30_WINS - 6, 299); e = fill(e, 10, 599); }
    int flap_end = e;
    s = run(LATE60_DEFAULT, 1, seq, e, -1, -1, 0);
    ASSERT(!s.done);
    e = fill(e, LATE60_MIN_30_WINS + 4, 301);
    s = run(LATE60_DEFAULT, 1, seq, e, -1, -1, 0);
    ASSERT(s.done && s.fired_at == flap_end + LATE60_MIN_30_WINS - 1);
    int flap_fire = s.fired_at;
    /* a single window outside 12..40 fps (a 41 fps or a 10 fps hitch) restarts the streak */
    e = fill(0, 10, 599); e = fill(e, 10, 299); e = fill(e, 1, 100); e = fill(e, 10, 299);
    s = run(LATE60_DEFAULT, 1, seq, e, -1, -1, 0);
    ASSERT(!s.done && s.wins == 10);
    printf("C3 flapping 30<->60 (5 s at 30, 5 s at 60) x12: never; then 8 s at 30: fires at %d; a 10 fps hitch restarts\n", flap_fire);
    /* C4: memory hibernated (loading) and the game still allocating: no fire until both clear */
    e = fill(0, 10, 599); e = fill(e, 80, 299);
    s = run(LATE60_DEFAULT, 1, seq, e, 10, 40, 60);   /* hibernating windows 10..39, allocating until window 60 */
    ASSERT(s.done && s.fired_at == 60 && s.waits == 60 - 40);
    printf("C4 hibernation holds, allocations WAIT (%d windows), fires at the first quiet window %d\n", s.waits, s.fired_at);
    /* C5: kill switch ('0') and a strike: 60 -> 30 for a minute, nothing */
    e = fill(0, 20, 599); e = fill(e, 120, 299);
    s = run(late60_boot_flag(late60_decide("0", "CUSA00001"), 0, 0), 1, seq, e, -1, -1, 0);
    ASSERT(!s.done && !s.scope);
    s = run(late60_boot_flag(late60_decide(NULL, "CUSA00001"), 0, 1), 1, seq, e, -1, -1, 0);
    ASSERT(!s.done && !s.scope);
    printf("C5 kill switch '0' and strike file: never fires\n");
    /* C6: out of scope: default never, the file forces it */
    s = run(late60_boot_flag(LATE60_DEFAULT, 0, 0), 0, seq, e, -1, -1, 0);
    ASSERT(!s.done && s.scope > 0);
    s = run(late60_boot_flag(LATE60_DEFAULT, 1, 0), 0, seq, e, -1, -1, 0);   /* Pro: off at boot already */
    ASSERT(!s.done && !s.scope);
    s = run(late60_boot_flag(LATE60_FORCED, 0, 0), 0, seq, e, -1, -1, 0);
    ASSERT(s.done);
    printf("C6 Pro / 720p / HDR PQ: default never (SCOPE), '1' in late60 forces it\n");

    /* D: texts */
    char t[VN_LEN];
    const struct { uint32_t a, b; const char *s, *want; } L[] = {
        {1, 0, 0, "FG started"}, {1, 2, 0, "(lite)"}, {2, 0, 0, "external pool"}, {2, 10, 0, "10-bit FG started"},
        {3, 0, 0, "10-bit FG started"}, {0, 0, "CANVAS LOWMEM", "could not start (low memory)"},
        {0, 0, "CANVAS POOL", "low memory"}, {0, 0, "REGISTER FAILED", "could not start (unsupported)"}};
    for (unsigned i = 0; i < sizeof(L) / sizeof(L[0]); i++) {
        ASSERT(vn_format(t, sizeof(t), VN_LADDER_LATE60, L[i].a, L[i].b, L[i].s) > 0);
        ASSERT(strncmp(t, "VCFG: 30 fps now - ", 19) == 0 && strstr(t, L[i].want) && vn_utf8_chars(t) <= VN_MAX_CHARS);
        for (const char *p = t; *p; p++) ASSERT((unsigned char)*p < 128u);
        printf("D  late a=%u b=%u -> '%s'\n", L[i].a, L[i].b, t);
    }
    ASSERT(!strstr(t, "tight"));
    vn_format(t, sizeof(t), VN_LADDER_NATIVE_60, 1, 0, 0);
    ASSERT(strstr(t, "already 60 fps") && strstr(t, "drops to 30") && vn_utf8_chars(t) <= VN_MAX_CHARS);
    printf("D  native_60fps armed -> '%s'\n", t);
    vn_format(t, sizeof(t), VN_LADDER_NATIVE_60, 0, 0, 0);
    ASSERT(strcmp(t, "VCFG: already 60 fps - FG not needed") == 0);
    ASSERT(vn_once(VN_LADDER_LATE60) && !vn_fg_kind(VN_LADDER_LATE60) && VN_KINDS <= 32);
    printf("D late texts ASCII <= 80, once per session, not held by the FG search gate\n");
    return 0;
}
"""


A0 = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#ifndef LATE60_OFF
#define LATE60_OFF 0
#define LATE60_FORCED 1
#define LATE60_DEFAULT 2
#endif
@FLAG@
int main(void)
{
    /* behaviour on any tree: no flag file = late start on (scope-gated later); '0' = off */
    ASSERT(late60_decide(NULL, "CUSA00001") != 0);
    ASSERT(late60_decide("0", "CUSA00001") == 0 && late60_decide("off", "CUSA00001") == 0);
    printf("A0 no late60 file -> late start on by default; '0' / 'off' -> off\n");
    return 0;
}
"""


def compile_run(src_text: str, stem: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / (stem + ".c")
    src.write_text(src_text, encoding="utf-8")
    if USE_WIN_LLI:
        bc = OUT / (stem + ".bc")
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                        "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    else:
        exe = OUT / stem
        cc = shutil.which("clang") or shutil.which("cc")
        assert cc, "no host C compiler found"
        subprocess.run([cc, "-O0", "-fno-builtin", "-w", "-I", str(SRC), str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0:
        print(out[-6000:])
        print(r.stderr.decode("utf-8", "replace")[-3000:])
        raise SystemExit(f"test_betafix2 {stem}: exit {r.returncode}")
    return out


def run_a0() -> str:
    i = MAIN_C.index("static int late60_ci_eq(")
    j = MAIN_C.index("\n}\n", MAIN_C.index("late60_decide(const char *txt, const char *title)")) + 3
    return compile_run(A0.replace("@FLAG@", MAIN_C[i:j]), "bf2_a0")


def run_prog() -> str:
    core = between(MAIN_C, "/* late60 core", "/* end late60 core */")
    flag = between(MAIN_C, "static int late60_ci_eq(", "/* end late60 flag core */")
    src_text = PROG.replace("@DEFINES@", defines()).replace("@CORE@", core).replace("@FLAGCORE@", flag)
    return compile_run(src_text, "bf2")


def func(name: str) -> str:
    i = MAIN_C.index(name)
    j = MAIN_C.find("\n}\n", i)
    return MAIN_C[i:j]


def part_e() -> None:
    m = MAIN_C
    tick = func("static void tick(uint32_t n, uint32_t handle, uint32_t index, uint32_t mode)")
    assert "g_late60_30_wins = late60_win(g_late60_30_wins, cls, rfps);" in tick
    assert "g_late60_30_wins++" not in tick, "the streak only through late60_win"
    assert re.search(r"int l60 = late60_fire_check\(g_late60_flag,\s*late60_scope_ok\(g_is_neo > 0, g_bw, g_bh, g_fmt_supported, g_t_dfmt, lfmt\)", tick)
    assert tick.index("l60 == L60_SCOPE") < tick.index("fg_auto_reenable_allowed(g_cfg.fps_lock)) {") < tick.index("l60 == L60_FIRE")
    assert "__atomic_exchange_n(&g_late60_done, 1, __ATOMIC_ACQ_REL) == 0" in tick, "single shot"
    assert "g_late60_flag = late60_boot_flag(l60d, g_is_neo, l60s);" in m
    assert "if (fd < 0) return late60_decide(NULL, g_title_id);" in m
    io = func("static void *io_thread(void *arg)")
    assert "late60_pend" in io and "np_told || late60_pend ||" in io
    lad = func("static void ladder_finish_frame120(uint32_t handle)")
    assert lad.count("vn_event(VN_LADDER_LATE60,") == 3 and lad.count("vn_event_full(VN_LADDER_LATE60, 0u, 0u, cf)") == 3
    assert "vn_event(VN_LADDER_NATIVE_60, late_on ? 1u : 0u, 0);" in lad
    assert "late60 failed" in lad and "late60 after native_60fps" in lad
    sr = func("static void safe_refuse(const char *why)")
    assert 'strcmp(why, "60FPS NATIVE") == 0)) ? 0 : ss_on_refuse(why)' in sr, ".early kept on a 60 fps refusal"
    up = func("static void check_title_version_upgrade(void)")
    assert 'LOG_DIR "/late60-%s.strike"' in up, "a new plugin version clears the strike"
    # strike: written before the set-up, cleared after 600 good FG frames or when the set-up gave no FG
    st = func("static void late60_flip_step(uint32_t handle, int from_vout)")
    assert st.index("late60_strike_write()") < st.index("vout_fg_ctx_init(handle, from_vout);")
    assert "late60_strike_clear();" in st and "late60_strike_clear();" in func("static void late60_note_good_fg_frame(void)")
    for name in ("main.c", "vnotify.c"):
        b = (SRC / name).read_bytes()
        assert all(c < 128 for c in b), f"{name}: non-ASCII"
    print("E main.c: tick / plugin_load / io_thread / ladder / safe_refuse / version upgrade use the late60 core")


def main() -> None:
    print(run_a0(), end="")
    print(run_prog(), end="")
    part_e()
    print(run_late60_test_switch(), end="")
    print("test_betafix2: OK")


SWITCH = r"""
#include <stdint.h>
#include <stdio.h>
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define INJECT_AFTER_FLIPS 120
static int g_late60_test, g_detected_60fps, g_game_flip_rate, nlog;
static char g_inert_reason[32];
static void lg(const char *f, ...) { (void)f; nlog++; }
static int fg_forced(void) { return 0; }   /* FORCEFG: force_fg = 0 (test_forcefg covers 1) */
static void win(uint32_t n, double rfps)
{
@LINE@
}
int main(void)
{
    /* the console run auto-20261127-170801-CUSA08519: SetFlipRate(1) before frame 1, 24 flips/s menu, flag on */
    g_late60_test = 1; g_game_flip_rate = 1;
    win(50, 24.1); ASSERT(!g_detected_60fps);              /* before frame 60: nothing */
    win(72, 24.2); ASSERT(g_detected_60fps && nlog == 1);  /* a window between frames 60 and 120 latches it */
    win(96, 24.2); ASSERT(nlog == 1);                      /* once */
    g_detected_60fps = 0; nlog = 0; g_game_flip_rate = 0; win(130, 30.0); ASSERT(!g_detected_60fps);   /* after 120: no */
    g_late60_test = 0; g_game_flip_rate = -1; win(80, 30.0); ASSERT(!g_detected_60fps && !nlog);      /* flag off: no */
    printf("G late60_test switch (dev): flip rate 1, 24 fps menu -> native_60fps latch in frames 60..120, once\n");
    return 0;
}
"""


def run_late60_test_switch() -> str:
    """The dev switch line of tick, compiled as it is (it is inside #if VCFG_DEV_REMOTE in main.c)."""
    lines = [ln for ln in MAIN_C.split("\n") if ln.strip().startswith("if (g_late60_test && n >= 60")]
    assert len(lines) == 1, "the late60_test line in tick"
    i = MAIN_C.index(lines[0])
    assert MAIN_C.rfind("#if VCFG_DEV_REMOTE", 0, i) > MAIN_C.rfind("#endif", 0, i), "dev build only"
    line = lines[0]
    if not line.rstrip().endswith("}"):   # the statement continues on the next line
        line += "\n" + MAIN_C[i + len(lines[0]) + 1:].split("\n", 1)[0]
    return compile_run(SWITCH.replace("@LINE@", line), "bf2_switch")


if __name__ == "__main__":
    main()
