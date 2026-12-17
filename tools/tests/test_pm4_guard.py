#!/usr/bin/env python3
"""Source tests for the pm4scan fault guards (crashfix CUSA29533, no toolchain needed).

1. Descriptor-table copies: pm4_snap_raw runs only under pm4_snap_safe (vcfg_probe_call); no pm4_snap macro is left.
2. The walker: every function that reads command-buffer memory in place (DCB / IB headers and bodies, chain and sync
   scans, LOAD_*_REG sources, camera-watch V# / pointers, the stop point) is reached only from pm4_walk_entry_raw,
   and the public pm4_walk_entry runs that under one vcfg_probe_call; a fault ends the entry PM4_ABORT_UNREADABLE.
3. pm4scan.h documents every cause of tables_gone.
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
PM = (SRC / "pm4scan.c").read_text(encoding="utf-8")
PH = (SRC / "pm4scan.h").read_text(encoding="utf-8")

# functions that dereference game memory (command buffers or pointers taken from them) after a readable() check
GAME_READERS = (
    "pm4_eff_chunk_sz", "pm4_chain_advance", "pm4_sync_level", "pm4_jump_level_ok", "on_load_regs",
    "on_load_sh_index", "cam_watch_step", "cam_watch_step_v2", "taa_table", "pm4_snap_safe",
)
KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "defined"}


def body(text: str, head: str) -> str:
    i = text.index(head)
    j = text.index("\n}\n", i)
    return text[i:j + 2]


def functions(text: str) -> dict[str, tuple[bool, str]]:
    """name -> (is_static, body) for every top-level function definition."""
    out: dict[str, tuple[bool, str]] = {}
    for m in re.finditer(r"^(static\s+)?[A-Za-z_][\w \t\*]*?\b(\w+)\(([^;{}]*?)\)\s*\{", text, re.M):
        name = m.group(2)
        if name in KEYWORDS:
            continue
        line_end = text.index("\n", m.end())
        if text[m.end():line_end].rstrip().endswith("}"):      # one-line function
            b = text[m.end():line_end]
        else:
            b = text[m.end():text.index("\n}\n", m.end())]
        out[name] = (bool(m.group(1)), b)
    return out


def callees(b: str, names) -> set[str]:
    return {n for n in re.findall(r"\b(\w+)\(", b) if n in names}


class TestPm4Guard(unittest.TestCase):
    def test_no_snap_macro(self) -> None:
        self.assertNotRegex(PM, r"#\s*define\s+pm4_snap\b")
        self.assertNotRegex(PM, r"#\s*undef\s+pm4_snap\b")
        self.assertNotRegex(PM, r"\bpm4_snap\(")              # the old name is gone; calls name the guarded one
        self.assertIn("static void pm4_snap_raw(uint32_t *dst, const uint32_t *src, uint32_t dw)", PM)
        raw_uses = [m.start() for m in re.finditer(r"\bpm4_snap_raw\(", PM)]
        self.assertEqual(len(raw_uses), 2)                     # the definition and pm4_snap_fn
        self.assertIn("static void pm4_snap_fn(void *a) { pm4_snap_arg_t *c = (pm4_snap_arg_t *)a; "
                      "pm4_snap_raw(c->d, c->s, c->dw); }", PM)
        calls = re.findall(r"\bpm4_snap_safe\(f, (\w+), (\w+), &(\w+)\)", PM)
        self.assertEqual(len(calls), 4)                        # every table read site, f passed explicitly

    def test_snap_safe(self) -> None:
        self.assertIn('#include "probe_guard.h"', PM)
        safe = body(PM, "static void pm4_snap_safe(")
        self.assertIn("if (vcfg_probe_call(pm4_snap_fn, &c)) return;", safe)
        self.assertIn("f->tables_gone++;", safe)
        self.assertIn("*dw = 0;", safe)                        # a faulted read: the caller uses 0 dwords of the copy
        rt = body(PM, "static uint32_t readable_table_dwords(pm4_frame_t *f, const uint32_t *tb)\n{")
        self.assertLess(rt.index("f->region_end(tb, f->user)"), rt.index("f->readable_fresh((const void *)s0"))

    def test_walk_entry_guarded(self) -> None:
        fn = functions(PM)
        self.assertTrue(fn["pm4_walk_entry_raw"][0])           # static: only reachable through the wrapper
        self.assertFalse(fn["pm4_walk_entry"][0])
        w = fn["pm4_walk_entry"][1]
        self.assertIn("if (f->abort || f->xskip_now || !dcb || !ndw) return pm4_walk_entry_raw(f, dcb, ndw, entry);", w)
        self.assertIn("if (vcfg_probe_call(pm4_walk_fn, &c)) return c.rc;", w)
        g = w.index("vcfg_probe_call(pm4_walk_fn, &c)")
        for s in ("f->tables_gone++;", "f->abort = PM4_ABORT_UNREADABLE;", "f->abort_at_dw = f->dwords;"):
            self.assertGreater(w.index(s), g)                  # the fault path
        self.assertNotIn("dcb[", w)                            # the wrapper itself reads nothing
        self.assertIn("c->rc = pm4_walk_entry_raw(c->f, c->dcb, c->ndw, c->entry);", fn["pm4_walk_fn"][1])
        # the no-read fast path: the raw walk returns before its first read for exactly those cases
        raw = fn["pm4_walk_entry_raw"][1]
        first_read = raw.index("f->readable(dcb, (size_t)ndw * 4u, f->user)")
        self.assertLess(raw.index("if (f->abort) return f->abort;"), first_read)
        self.assertLess(raw.index("if (f->xskip_now) return PM4_OK;"), first_read)
        self.assertLess(raw.index("if (!dcb || !ndw) return PM4_OK;"), first_read)

    def test_readers_only_under_walk_guard(self) -> None:
        fn = functions(PM)
        names = set(fn)
        for r in GAME_READERS:
            self.assertIn(r, names)
        graph = {n: callees(b, names) - {n} for n, (_, b) in fn.items()}
        callers_raw = {n for n, c in graph.items() if "pm4_walk_entry_raw" in c}
        self.assertEqual(callers_raw, {"pm4_walk_fn", "pm4_walk_entry"})
        # from every public function, without entering pm4_walk_entry_raw (guarded), no game reader is reachable
        for pub, (is_static, _) in fn.items():
            if is_static:
                continue
            seen, todo = set(), [pub]
            while todo:
                n = todo.pop()
                if n in seen or n == "pm4_walk_entry_raw":
                    continue
                seen.add(n)
                todo.extend(graph.get(n, ()))
            hit = seen & set(GAME_READERS)
            self.assertFalse(hit, f"{pub} reaches {sorted(hit)} outside the walk guard")
        # and the walk reaches all of them
        seen, todo = set(), ["pm4_walk_entry_raw"]
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(graph.get(n, ()))
        self.assertTrue(set(GAME_READERS) <= seen, sorted(set(GAME_READERS) - seen))

    def test_tables_gone_doc(self) -> None:
        self.assertNotIn("table reads refused by readable_fresh (cached yes, gone now)\n", PH)
        i = PH.index("uint32_t tables_gone;")
        doc = PH[PH.rindex("// crash2", 0, i):i]
        for s in ("readable_fresh", "pm4_snap_safe", "pm4_walk_entry", "PM4_ABORT_UNREADABLE"):
            self.assertIn(s, doc)


if __name__ == "__main__":
    unittest.main()
