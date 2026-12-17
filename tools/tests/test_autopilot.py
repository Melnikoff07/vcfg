#!/usr/bin/env python3
"""AUTOPILOT (dev builds, VCFG_DEV_REMOTE): classic/source/autopilot.h compiled with the host C compiler and driven
the way the IO thread drives it (one ap_step every 500 ms), plus static checks on classic/source/main.c:

1. menu at class 2: Cross every 2 s; 30 s without a class change: Options once, then Cross again;
2. class 3 or 4 held 20 s: gameplay (FG on or off), no tap after it;
3. a 10 s cutscene at class 3, then class 2: not gameplay; 5 min: giveup;
4. every autopilot use in main.c is inside #if VCFG_DEV_REMOTE; in a release build REM_AUTO is a no-op;
5. the log lines the host parser reads.
"""
import pathlib
import re
import shutil
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRCDIR = ROOT / "classic" / "source"
MAIN = (SRCDIR / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
HDR = (SRCDIR / "autopilot.h").read_text(encoding="utf-8")
TICK_MS = 500
NONE, CROSS, OPTIONS = 0, 1, 2
RUNNING, GAMEPLAY, GIVEUP = 0, 1, 2

DRIVER = r"""
#include <stdio.h>
#include "autopilot.h"
int main(void)
{
    ApState s = {0};
    unsigned el, cls, fg, since;
    while (scanf("%u %u %u %u", &el, &cls, &fg, &since) == 4) {
        ApOut o = ap_step(&s, el, cls, (int)fg, since);
        printf("%u %u %u\n", o.btn, o.state, ap_tap_logged(s.taps));
    }
    return 0;
}
"""
_EXE = None


def exe():
    global _EXE
    if _EXE is None:
        cc = next((shutil.which(c) for c in ("clang", "cc", "gcc") if shutil.which(c)), None)
        assert cc, "no host C compiler"
        d = tempfile.mkdtemp()
        src = pathlib.Path(d) / "ap.c"
        src.write_text(DRIVER)
        _EXE = pathlib.Path(d) / "ap"
        subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", f"-I{SRCDIR}", str(src), "-o", str(_EXE)],
                       check=True)
    return _EXE


def run(timeline, fg=lambda t: 1, until_ms=320_000):
    """timeline(t_ms) -> class. Returns [(t_ms, btn, state, logged)] for every tick until a final state."""
    ticks, prev, changed = [], None, 0
    for t in range(0, until_ms + 1, TICK_MS):
        c = timeline(t)
        if c != prev:
            prev, changed = c, t
        ticks.append((t, c, fg(t), t - changed))
    inp = "".join(f"{t} {c} {f} {s}\n" for t, c, f, s in ticks)
    out = subprocess.run([str(exe())], input=inp, capture_output=True, text=True, check=True).stdout.split("\n")
    res = []
    for (t, _, _, _), line in zip(ticks, out):
        b, st, lg = map(int, line.split())
        res.append((t, b, st, lg))
    return res


def taps(res, btn=None):
    return [t for t, b, _, _ in res if b != NONE and (btn is None or b == btn)]


def first_state(res, st):
    return next((t for t, _, s, _ in res if s == st), None)


def test_menu_taps_cross_every_2s():
    res = run(lambda t: 2, until_ms=29_500)
    cross = taps(res, CROSS)
    assert cross[:3] == [0, 2000, 4000], cross[:3]
    assert all(b - a == 2000 for a, b in zip(cross, cross[1:])), cross
    assert not taps(res, OPTIONS)


def test_stuck_30s_options_once_then_cross():
    res = run(lambda t: 2, until_ms=120_000)
    opt = taps(res, OPTIONS)
    assert opt == [30_000], opt
    after = [t for t in taps(res) if t > 30_000]
    assert after[0] == 32_000 and all(t not in opt for t in after)
    res2 = run(lambda t: 2 if t < 40_000 else 1 if t < 80_000 else 2, until_ms=120_000)
    assert taps(res2, OPTIONS) == [30_000, 70_000, 110_000], taps(res2, OPTIONS)


def test_gameplay_after_20s_at_30fps_with_fg():
    for cls in (3, 4):
        res = run(lambda t: 2 if t < 10_000 else cls)
        g = first_state(res, GAMEPLAY)
        assert g == 30_000, (cls, g)
        assert not [t for t in taps(res) if t >= g], "no tap after gameplay"
        assert all(s == GAMEPLAY for t, _, s, _ in res if t >= g)
        assert first_state(res, GIVEUP) is None


def test_fg_off_is_still_gameplay():
    for cls in (3, 4):
        res = run(lambda t: 2 if t < 10_000 else cls, fg=lambda t: 0)
        assert first_state(res, GAMEPLAY) == 30_000, cls
        assert not [t for t in taps(res) if t >= 30_000], "no tap after gameplay"
        assert first_state(res, GIVEUP) is None
    res = run(lambda t: 4, fg=lambda t: 0)                 # class 4 from the start, FG off: held 20 s -> gameplay
    assert first_state(res, GAMEPLAY) == 20_000
    res2 = run(lambda t: 2 if t < 10_000 else 3, fg=lambda t: int(t >= 50_000))
    assert first_state(res2, GAMEPLAY) == 30_000


def test_class3_10s_then_change_keeps_running():
    res = run(lambda t: 3 if 10_000 <= t < 20_000 else 2, fg=lambda t: 0, until_ms=60_000)
    assert first_state(res, GAMEPLAY) is None
    assert taps(res)[-1] >= 58_000


def test_cutscene_is_not_gameplay():
    res = run(lambda t: 3 if 10_000 <= t < 20_000 else 2, until_ms=60_000)
    assert first_state(res, GAMEPLAY) is None
    assert taps(res)[-1] >= 58_000


def test_giveup_after_5_min():
    res = run(lambda t: 2 if (t // 10_000) % 2 else 1)
    assert first_state(res, GIVEUP) == 300_000
    assert not [t for t in taps(res) if t >= 300_000]
    assert first_state(res, GAMEPLAY) is None


def test_tap_log_rate_limit():
    res = run(lambda t: 2, until_ms=299_500)
    logged = [i + 1 for i, (_, b, _, lg) in enumerate([r for r in res if r[1] != NONE]) if lg]
    n = len(taps(res))
    assert logged == [k for k in range(1, n + 1) if k <= 20 or k % 30 == 0], logged


def dev_guard_violations(src, pattern):
    """Code lines matching pattern that are not inside a '#if VCFG_DEV_REMOTE' (or '#if defined(...) && ...') branch;
    comments are not code."""
    stack, bad = [], []
    for no, line in enumerate(src.split("\n"), 1):
        d = line.strip()
        m = re.match(r"#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)", d)
        if m:
            kw, cond = m.group(1), m.group(2).strip()
            dev = kw == "if" and re.fullmatch(
                r"VCFG_DEV_REMOTE|defined\(VCFG_DEV_REMOTE\)\s*&&\s*VCFG_DEV_REMOTE(\s*/\*.*\*/|\s*//.*)?", cond) is not None
            if kw in ("if", "ifdef", "ifndef"):
                stack.append(dev)
            elif kw in ("elif", "else"):
                stack[-1] = False
            else:
                stack.pop()
            continue
        code = re.sub(r"/\*.*?\*/", "", line.split("//")[0])
        if re.search(pattern, code) and not any(stack):
            bad.append((no, line.strip()))
    return bad


AP_USE = r"\b(ap_\w+|g_ap_\w*|AP_[A-Z_]+|ApState|ApOut|remote_auto|REM_MODE_AUTO)\b|autopilot|AUTOPILOT"


def test_autopilot_only_in_dev_builds():
    bad = dev_guard_violations(MAIN, AP_USE)
    assert not bad, bad
    assert '#include "autopilot.h"' in MAIN
    assert dev_guard_violations("#if 0\nap_step();\n#endif\n#if VCFG_DEV_REMOTE\n#else\nap_x;\n#endif\n", AP_USE) == \
        [(2, "ap_step();"), (6, "ap_x;")], "the checker itself"
    rel = re.search(r"#define REM_PLAY\(handle, pkts, count\) remote_play.*?\n#else\n(.*?)#endif", MAIN, re.S)
    assert rel and "#define REM_AUTO(pkts, count) ((void)(pkts))\n" in rel.group(1), "release REM_AUTO is a no-op"
    step = MAIN[MAIN.index("static void pad_menu_step("):]
    step = step[:step.index("\n}\n")]
    assert step.index("REM_PLAY(handle, pkts, count);") < step.index("REM_AUTO(pkts, count);"), "after a replay, real pad otherwise"


def test_pad_bits_match_main():
    for name, ap in (("PAD_CROSS", "AP_PAD_CROSS"), ("PAD_OPTIONS", "AP_PAD_OPTIONS")):
        a = re.search(rf"#define {name}\s+(0x[0-9a-fA-F]+)u", MAIN).group(1)
        b = re.search(rf"#define {ap}\s+(0x[0-9a-fA-F]+)u", HDR).group(1)
        assert int(a, 16) == int(b, 16), (name, a, b)


def test_log_lines():
    for fmt in ('"AUTOPILOT: start title=%s\\n", g_title_id', '"AUTOPILOT: tap %s t=%u\\n"',
                '"AUTOPILOT: gameplay t=%u class=%u fg=%d\\n"', '"AUTOPILOT: giveup t=%u class=%u\\n"'):
        assert fmt in MAIN, fmt
    assert '"options" : "cross"' in MAIN
    cmd = MAIN[MAIN.index('} else if (!strcmp(cmd, "auto")) {'):]
    assert MAIN.index('strcmp(arg, g_title_id) != 0') < MAIN.index('!strcmp(cmd, "auto")'), "title check first"
    assert "if (!hooked)" in cmd[:400] and "if (mode)" in cmd[:200]
    stop = MAIN[MAIN.index('} else if (!strcmp(cmd, "stop")) {'):MAIN.index('} else if (!strcmp(cmd, "play")) {')]
    quit_ = MAIN[MAIN.index('} else if (!strcmp(cmd, "quit")) {'):]
    assert "ap_end();" in stop and "ap_end();" in quit_[:200]


def test_tap_command_and_sync_dev_line():
    tap = MAIN[MAIN.index('} else if (!strcmp(cmd, "tap")) {'):MAIN.index('} else if (!strcmp(cmd, "auto")) {')]
    assert "if (mode)" in tap[:200] and "if (!hooked)" in tap[:500], "tap: busy / unhooked refusals"
    assert "AP_PAD_CROSS" in tap and "AP_PRESS_MS * 1000ull" in tap and "g_ap_once = 1;" in tap
    assert tap.index("g_ap_until") < tap.index("g_rem_mode"), "the press is armed before the mode is switched on"
    assert '"REMOTE: tap started' in tap
    tick = MAIN[MAIN.index("static void ap_io_tick("):MAIN.index("static void shot_io_tick(uint64_t now);")]
    assert tick.index("if (g_ap_once)") < tick.index("ap_step("), "a tap never runs the autopilot step"
    assert 'ap_end(); lg("REMOTE: tap done\\n");' in tick
    assert "g_ap_once = 0;" in MAIN[MAIN.index("static void ap_end("):MAIN.index("static void ap_io_tick(")]
    # the one-shot dev line goes straight to the log, not through the 32-slot queue
    i = MAIN.index("REMOTE: dev build, remote control on for")
    assert "lg_write(db);" in MAIN[i:i + 400] and 'lg("REMOTE: dev build' not in MAIN


def main():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(name, "OK")
    print("test_autopilot: OK")


if __name__ == "__main__":
    main()
