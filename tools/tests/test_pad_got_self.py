#!/usr/bin/env python3
"""pad_got_patch (plugin/source/main.c and classic/source/main.c) never patches our own module.

The loop scans the RW segments of every loaded module for the scePadRead* addresses and swaps them for the
got_pad_*_wrap wrappers. Its name skip list still says "bb_probe" (the old module name); the modules are now
vcfg16 / vcfg_classic51 / vcfg_alt_16, so the name check no longer matches us. Patching our own data makes
g_orig_pad_* point at the wrappers, which then call themselves (CUSA03173 crash, beta16).

Static check, both plugins: before any segment scan, a module whose segments contain &g_orig_pad_state is skipped
(by address, so a rename cannot bring the bug back).
"""
import os
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()

for rel in ("plugin/source/main.c", "classic/source/main.c"):
    src = (ROOT / rel).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    body = src[src.index("static int pad_got_patch(void)"):]
    body = body[:body.index("\n}\n")]
    m = re.search(r"uintptr_t (\w+) = \(uintptr_t\)&g_orig_pad_state;", body)
    assert m, f"{rel}: pad_got_patch does not take the address of g_orig_pad_state"
    self_addr = m.group(1)
    loop = body[body.index("for (size_t mi = 0; mi < nmods; mi++)"):]
    scan = loop.index("(info.segmentInfo[si].prot & 3) != 3")
    own = re.search(r"if \((\w+)\) continue;", loop[:scan])
    assert own, f"{rel}: no module skip before the RW segment scan"
    pre = loop[:own.start()]
    assert re.search(rf"{self_addr} >= \w+ && {self_addr} - \w+ < info\.segmentInfo\[si\]\.size\) {own.group(1)} = 1;",
                     pre), f"{rel}: the skip does not test whether our own address lies in the module's segments"
    print(f"ok {rel}: pad_got_patch skips the module holding &g_orig_pad_state")
