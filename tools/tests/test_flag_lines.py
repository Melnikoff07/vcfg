#!/usr/bin/env python3
"""FLAGLINE: one "FLAG <name>=<value> read" boot line per present flag file of the nine named ones (main.c flags_note).

On the Slim (logs 20261211-slim-beta20) np720, avail_need and ring_* printed nothing when their rung did not run, so a
run could not tell "flag read" from "flag not read". plugin_load now writes one boot line for each of the nine flag
files in /data/bb_probe (k_boot_flags) that is present.
Host-compiled: flag_line_fmt (main.c) on empty, "1", blank-padded, long and binary texts. Source checks: the table
names exactly the nine flags, each has its own reader in the plugin, flags_note runs in plugin_load before the first
flag reader. L2: run_jobs.py passes the job key l2.flags to run_game.sh as --flag, and run_game.sh refuses a bad name.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
L2 = ROOT / "tools" / "pipeline" / "l2"
FLAGS = ["np720", "np_slim", "avail_need", "ring_auto", "ring_prefer", "classic_lean", "gov_depth", "oom_adapt",
         "scan_tail"]


def read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def between(s: str, a: str, b: str) -> str:
    i = s.index(a)
    return s[i:s.index(b, i)]


class TestFlagLines(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = read("main.c")

    def test_table_and_readers(self) -> None:
        table = between(self.main, "static const char *const k_boot_flags[] = {", "};")
        self.assertEqual(re.findall(r'"([a-z0-9_]+)"', table), FLAGS)
        plugin = "".join(read(n) for n in ("main.c", "canvas_live.h", "debug_hooks.h", "netpool.h"))
        for f in FLAGS:   # each flag keeps its own reader (the line is only a log)
            self.assertIn(f'LOG_DIR "/{f}"', plugin, f)
        note = between(self.main, "static void flags_note(void)", "\n}\n")
        self.assertIn('STAGE("%s", line);', note)   # boot-<CUSA>.txt (boot_stage), at most one line per flag
        self.assertEqual(note.count("STAGE("), 1)
        self.assertIn("if (fd < 0) continue;", note)   # absent file: no line

    def test_called_first_in_plugin_load(self) -> None:
        load = self.main[self.main.index("plugin_load enter: title=%s"):]
        i = load.index("flags_note();")
        for reader in ("np_slim_note();", "debug_hooks_install();", 'boot_flag_on(LOG_DIR "/gov_depth")',
                       "g_classic_lean = classic_lean_read();"):
            self.assertLess(i, load.index(reader), reader)
        self.assertEqual(self.main.count("flags_note();"), 1)

    def test_line_format(self) -> None:
        cc = next((shutil.which(c) for c in ("clang", "cc", "gcc") if shutil.which(c)), None)
        if not cc:
            self.skipTest("no host C compiler")
        fmt = between(self.main, "static int flag_line_fmt(", "\n}\n") + "\n}\n"
        cases = [("np720", ""), ("gov_depth", "1"), ("oom_adapt", "  0 \r\nrest"), ("scan_tail", "\n\n"),
                 ("ring_auto", "abcdefghijklmnopqrstuvwxyz"), ("np_slim", "a\x01b\x7fc"), ("ring_prefer", "on\t \n")]
        def lit(t: str) -> str:   # a C string literal, octal escapes for everything outside the printable range
            return "".join(ch if 0x20 <= ord(ch) < 0x7f and ch not in '"\\' else f"\\{ord(ch):03o}" for ch in t)
        body = "".join(f'    one("{n}", "{lit(t)}", {len(t)});\n' for n, t in cases)
        src = ("#include <stdio.h>\n#include <string.h>\n" + fmt +
               "static void one(const char *n, const char *t, long k) {\n"
               "    char out[64];\n    int r = flag_line_fmt(out, sizeof(out), n, t, k);\n"
               "    printf(\"%s|%d\\n\", out, r == (int)strlen(out));\n}\n"
               "int main(void) {\n" + body +
               "    one(\"avail_need\", \"x\", -1);\n    return 0;\n}\n")
        with tempfile.TemporaryDirectory() as d:
            c = pathlib.Path(d) / "flag_line.c"
            c.write_text(src, encoding="utf-8")
            exe = pathlib.Path(d) / "flag_line"
            r = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(c), "-o", str(exe)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout.splitlines()
        self.assertEqual(out, [
            "FLAG np720=(empty) read|1",
            "FLAG gov_depth=1 read|1",
            "FLAG oom_adapt=0 read|1",
            "FLAG scan_tail=(empty) read|1",
            "FLAG ring_auto=abcdefghijklmno read|1",
            "FLAG np_slim=a?b?c read|1",
            "FLAG ring_prefer=on read|1",
            "FLAG avail_need=(empty) read|1",   # a failed read (n < 0)
        ])

    def test_run_jobs_flags_passthrough(self) -> None:
        sys.path.insert(0, str(L2))
        try:
            import run_jobs  # pyright: ignore[reportMissingImports]
        finally:
            sys.path.remove(str(L2))
        self.assertEqual(run_jobs.flag_args({}), [])
        self.assertEqual(run_jobs.flag_args({"flags": ["np720", "gov_depth=1"]}),
                         ["--flag", "np720", "--flag", "gov_depth=1"])
        for bad in ("np720", [""], [1]):
            with self.assertRaises(SystemExit):
                run_jobs.flag_args({"flags": bad})
        with tempfile.TemporaryDirectory() as d:
            game = pathlib.Path(d) / "g"
            game.mkdir()
            (game / "eboot.bin").write_bytes(b"")
            job = {"name": "t", "prx": {}, "assert": [], "titles": [{"title": "CUSA00000"}],
                   "l2": {"game": "g", "seconds": 5, "neo": True, "flags": ["np720", "gov_depth=1"]}}
            old = os.environ.get("VCFG_L2_INPUTS")
            os.environ["VCFG_L2_INPUTS"] = d
            try:
                args, skip = run_jobs.resolve(job, pathlib.Path(d) / "t.json")
            finally:
                if old is None:
                    del os.environ["VCFG_L2_INPUTS"]
                else:
                    os.environ["VCFG_L2_INPUTS"] = old
        self.assertIsNone(skip)
        self.assertEqual(args[-5:], ["--neo", "--flag", "np720", "--flag", "gov_depth=1"])

    def test_run_game_refuses_bad_flag_name(self) -> None:
        if not (shutil.which("bash") and shutil.which("git")):
            self.skipTest("needs bash and git")
        for bad in ("../x", "Np720", "a/b=1", "=1"):
            r = subprocess.run(["bash", str(L2 / "run_game.sh"), "--title", "CUSA00000", "--game", "/nonexistent",
                                "--flag", bad], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("--flag: bad name", r.stdout)


if __name__ == "__main__":
    unittest.main()
