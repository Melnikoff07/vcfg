#!/usr/bin/env python3
"""C1 (beta18 field logs, TRIAGE-beta18.md): classic-<CUSA>.auto across a plugin update, checked statically on
classic/source/main.c.

CUSA16596 / CUSA11456 / CUSA11454 / CUSA00917 (Pro, 1440p / 4K) lost one launch after each update:
check_title_version_upgrade deleted the memo on any version change, the next start tried the canvas again, was refused
with CANVAS RES at frame 120 and wrote the same memo again.

1. The keep list (classic_memo_keeps_on_upgrade) is the Pro frame refusals CANVAS RES / NEO (a subset of the frame-120
   expression), matched as a whole tag at the start of the memo line, and only when the memo was written with neo=1
   and this start is neo=1 too. HDR PQ / FORMAT (the player's HDR setting) and base-PS4 memos retry once per update,
   so a memo is never kept for good after the display setting changed (review: base PS4 + HDR, HDR turned off).
2. Memory / GPU / late reasons (CANVAS LOWMEM, CANVAS GPU BUSY, SCANOUT_SHARE BOOT FAIL, PRO ...) are not kept.
3. classic_memo_write puts the reason first ("%s need=..."), so the prefix match sees it.
4. check_title_version_upgrade reads the memo and deletes it only when the reason is not kept; the version-dependent
   files (adapt, safe, late60 strike, ...) are still deleted unconditionally.
5. The way out of a kept memo: at frame INJECT_AFTER_FLIPS on a Pro, a CANVAS RES memo written for another size is
   deleted when this start's frame is 1920x1080 (classic_memo_res_stale, host-compiled), with one STAGE line.
"""
import pathlib
import re
import shutil
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
BUSY = (ROOT / "classic" / "source" / "busy_memo.h").read_text(encoding="utf-8").replace("\r\n", "\n")


def body(sig):
    i = SRC.index(sig)
    j = SRC.index("\n}\n", i)
    return SRC[i:j]


def keep_list():
    b = body("static int classic_memo_keeps_on_upgrade(const char *line, int neo)")
    m = re.search(r"keep\[\] = \{ (.*?) \};", b)
    assert m, "keep list"
    assert "strncmp(line, keep[i], strlen(keep[i])) == 0" in b, "prefix match on the whole tag"
    assert "if (!line || neo <= 0) return 0;" in b, "a base PS4 start keeps nothing"
    assert 'const char *t = strstr(line, " neo=1");' in b, "the memo's own console state"
    assert "if (!t || (t[6] != 0 && t[6] != '\\n' && t[6] != '\\r')) return 0;" in b, "neo=1 ends the line"
    return re.findall(r'"([^"]*)"', m.group(1))


def keeps(line, neo=1):   # the C helper, in Python
    i = line.find(" neo=1")
    if neo <= 0 or i < 0 or line[i + 6:i + 7] not in ("", "\n", "\r"):
        return False
    return any(line.startswith(k) for k in keep_list())


def test_keep_list_is_the_frame_refusals():
    fw = re.search(r"const char \*fwhy = (.*?);\n", SRC, re.S)
    assert fw, "the frame-120 refusal expression"
    frame_tags = set(re.findall(r'"(CANVAS [A-Z ]+)"', fw.group(1)))
    assert frame_tags == {"CANVAS HDR PQ", "CANVAS NEO", "CANVAS RES", "CANVAS FORMAT"}, frame_tags
    assert sorted(k.rstrip() for k in keep_list()) == ["CANVAS NEO", "CANVAS RES"], "only the Pro frame reasons"
    assert set(k.rstrip() for k in keep_list()) <= frame_tags
    assert all(k.endswith(" ") for k in keep_list()), "a whole tag, not a prefix of a longer reason"


def test_memo_line_starts_with_reason():
    w = body("static void classic_memo_write(const char *why, uint32_t fmt)")
    assert '"%s need=0x%zx free=0x%zx short=0x%zx (%u.%uMB) fmt=0x%08x %ux%u neo=%d\\n"' in w
    assert 'why ? why : "CANVAS LOWMEM"' in w
    # field lines (TRIAGE-beta18 C1) and the version-dependent reasons
    assert keeps("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 2560x1440 neo=1")
    assert keeps("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=1")
    assert keeps("CANVAS NEO need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 1920x1080 neo=1\n")
    # the console left Pro mode (or a base PS4): the update retries the canvas
    assert not keeps("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 2560x1440 neo=1", neo=0)
    assert not keeps("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 1280x720 neo=0", neo=0)
    assert not keeps("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 1280x720 neo=0", neo=1)
    assert not keeps("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 2560x1440 neo=10", neo=1)
    # display settings (HDR on/off): retried once per update, on a base PS4 and on a Pro
    assert not keeps("CANVAS HDR PQ need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x88740000 1920x1080 neo=0", neo=0)
    assert not keeps("CANVAS HDR PQ need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x88740000 2560x1440 neo=1")
    assert not keeps("CANVAS FORMAT need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 1920x1080 neo=1")
    gbm = re.search(r'#define GBM_WHY "([^"]+)"', BUSY).group(1)
    for why in ("CANVAS LOWMEM", gbm, "SCANOUT_SHARE BOOT FAIL", "PRO RES", "PRO", "CANVAS RESERVE", ""):
        assert not keeps(why + " need=0x1000 fmt=0x80000000 2560x1440 neo=1"), why
    assert not keeps("CANVAS RES"), "a truncated line without the separator is not trusted"
    assert not keeps("CANVAS RES need=0x0 free=0x0"), "a truncated line without neo= is not trusted"


def test_upgrade_keeps_memo_by_reason():
    up = body("static void check_title_version_upgrade(void)")
    i = up.index('LOG_DIR "/classic-%s.auto"')
    blk = up[up.rindex("{", 0, i):up.index("\n    }\n", i)]
    assert "sceKernelOpen(p, 0 /*O_RDONLY*/, 0)" in blk and "sceKernelRead(mfd, mb, sizeof(mb) - 1)" in blk
    assert "if (!(mn > 0 && classic_memo_keeps_on_upgrade(mb, g_is_neo))) sceKernelUnlink(p);" in blk
    m = re.search(r"char mb\[(\d+)\]", blk)
    w = re.search(r"char p\[96\], line\[(\d+)\];", body("static void classic_memo_write(const char *why, uint32_t fmt)"))
    assert m and w and int(m.group(1)) >= int(w.group(1)), "the buffer holds the whole memo line (neo= is last)"
    assert "g_is_neo = sceKernelIsNeoMode() ? 1 : 0;\n    g_t_is_neo = (uint32_t)g_is_neo;\n    check_title_version_upgrade();" in SRC, \
        "g_is_neo is known when the version check runs"
    # no other unconditional unlink of the memo
    assert up.count('"/classic-%s.auto"') == 1
    assert SRC.index("static int classic_memo_keeps_on_upgrade") < SRC.index("static void check_title_version_upgrade")
    for f in ("adapt-%s.ini", "safe-%s.state", "late60-%s.strike", "camvec-%s.strike"):
        j = up.index('"/' + f + '"')
        assert up[j:j + 120].split("\n")[1].strip() == "sceKernelUnlink(p);", f


def test_res_memo_cleared_when_output_changes():
    fn = body("static int classic_memo_res_stale(const char *line, int neo, uint32_t w, uint32_t h)") + "\n}\n"
    cases = [
        # (memo line, neo, w, h, stale)
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=1", 1, 1920, 1080, 1),
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 2560x1440 neo=1\n", 1, 1920, 1080, 1),
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=1", 1, 3840, 2160, 0),
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=1", 1, 2560, 1440, 0),
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=1", 0, 1920, 1080, 0),
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 1280x720 neo=0", 1, 1920, 1080, 0),
        ("CANVAS NEO need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=1", 1, 1920, 1080, 0),
        ("CANVAS HDR PQ need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x88740000 3840x2160 neo=1", 1, 1920, 1080, 0),
        ("CANVAS RES need=0x0 free=0x0 short=0x0 (0.0MB) fmt=0x80000000 3840x2160 neo=10", 1, 1920, 1080, 0),
        ("CANVAS RES need=0x0 free=0x0", 1, 1920, 1080, 0),
        ("CANVAS RES neo=1", 1, 1920, 1080, 0),
        ("CANVAS RES need=0x0 fmt=0x80000000 0x0 neo=1", 1, 1920, 1080, 0),
        ("CANVAS RES need=0x0 fmt=0x80000000 junk neo=1", 1, 1920, 1080, 0),
    ]
    drv = ["#include <stdio.h>", "#include <stdint.h>", "#include <string.h>", fn, "int main(void)", "{"]
    for line, neo, w, h, _ in cases:
        esc = line.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        drv.append(f'    printf("%d\\n", classic_memo_res_stale("{esc}", {neo}, {w}u, {h}u));')
    drv += ['    printf("%d\\n", classic_memo_res_stale(0, 1, 1920u, 1080u));', "    return 0;", "}"]
    cc = next((shutil.which(c) for c in ("clang", "cc", "gcc") if shutil.which(c)), None)
    assert cc, "no host C compiler"
    with tempfile.TemporaryDirectory() as d:
        src = pathlib.Path(d) / "res.c"
        src.write_text("\n".join(drv) + "\n")
        exe = pathlib.Path(d) / "res"
        subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)], check=True)
        out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.split()
    assert out == [str(c[4]) for c in cases] + ["0"], out

    fc = body("static void vout_fg_ctx_init(uint32_t handle, int from_vout)")
    assert "    if (g_is_neo > 0) classic_memo_res_check();\n" in fc, "checked at frame INJECT_AFTER_FLIPS on a Pro"
    ck = body("static void classic_memo_res_check(void)")
    assert "classic_memo_read(line, sizeof(line))" in ck and "classic_memo_res_stale(line, g_is_neo, g_bw, g_bh)" in ck
    assert ck.count("sceKernelUnlink(p)") == 1 and ck.count("STAGE(") == 1
    m = re.search(r"char line\[(\d+)\]", ck)
    assert m and int(m.group(1)) >= 160, "the whole memo line as classic_memo_read keeps it"


def main():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(name, "OK")
    print("test_memo_upgrade: OK")


if __name__ == "__main__":
    main()
