#!/usr/bin/env python3
"""avail_need (/data/bb_probe/avail_need): the late AvailableDirectMemorySize cut sized to the canvas rung (no toolchain).

The generic late branch of sceKernelAvailableDirectMemorySize_hook (debug_hooks.h) reports 8 MB less so the game leaves
one mid buffer. With the flag, on a netpool title (g_np.on), it keeps what the netpool rung that will be tried needs in
game DirectMemory: the rule of np_dm_fits (netpool.h) without a display reserve for the form np_fit takes (all groups,
all but the history, the history alone), the 2 MB-rounded scanout + max(the 4 MB margin, control + base + rest).
Host-compiled: avail_need_of / avail_need_rest (main.c) against np_fit for each form and rung (1080p linear, Neo tiled,
np720), at the need it fits and 64 KB below it does not. The hook compares the largest block outside the range (one
2 MB-grid block), not the sum. Without the flag (or without the netpool) the cut stays the flat 8 MB.
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"


def read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def between(s: str, a: str, b: str) -> str:
    i = s.index(a)
    return s[i:s.index(b, i)]


class TestAvailNeed(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = read("main.c")
        cls.hooks = read("debug_hooks.h")
        cls.np = read("netpool.h")
        cls.live = read("canvas_live.h")

    def test_hook_branch(self) -> None:
        hook = between(self.hooks, "int32_t sceKernelAvailableDirectMemorySize_hook(", "\n}\n")
        late = hook[hook.index("} else if (!g_pre_mem && g_cfg.shave_mode != 1"):]
        self.assertIn("size_t need = g_avail_need_fn ? g_avail_need_fn() : 0u;", late)
        self.assertIn("size_t base = need ? need : 0x800000u;", late)   # default: the flat 8 MB
        # avail_need: one block (the larger side); the default keeps the sum
        self.assertIn("size_t outside = need ? (out_lo > out_hi ? out_lo : out_hi) : out_lo + out_hi;", late)
        self.assertIn("if (outside < base) {", late)
        self.assertIn("size_t keep = (align > base) ? align : base;", late)
        self.assertIn('need ? "the canvas rung (avail_need)" : "1 mid buffer"', late)
        # the pointer is declared in the part the trace harnesses extract (HOOKS_CORE): NULL there, the flat 8 MB
        core = between(self.hooks, "static size_t dm_avail_range(", "static void debug_hooks_install(void)")
        self.assertIn("static size_t (*g_avail_need_fn)(void);", core)

    def test_flag_and_install(self) -> None:
        fn = between(self.main, "static size_t avail_need_bytes(void)\n{", "\n}\n")
        self.assertIn('sceKernelOpen(LOG_DIR "/avail_need", 0, 0)', fn)
        self.assertIn("if (!on || !g_np.on) return 0;", fn)
        # the form of the ready plan, NP_ALL before the pool is ready; a plan of no form: the flat 8 MB
        self.assertIn("size_t rest = avail_need_rest(pl ? pl->mask : NP_ALL);", fn)
        self.assertIn("if (rest == (size_t)-1) return 0;", fn)
        # scan_lin_want's rule once the surface is known, else the larger tiled size on a Neo
        self.assertIn("int lin = neo && g_attr.tilingMode == 0 && tile_idx_now() != 8u && g_inject_on == 8 && !g_cv_720 && !tiled;", fn)
        self.assertIn("one = surface_stride_ex(!lin);", fn)
        self.assertIn("if (!one) one = neo ? 0xA00000u : 0x800000u;", fn)
        self.assertIn("avail_need: on, the late AvailableDirectMemorySize cut is 0x%zx", fn)
        # the rule matches scan_lin_want
        lin = between(self.main, "static int scan_lin_want(void)\n{", "\n}\n")
        self.assertIn("if (!g_t_is_neo || g_attr.tilingMode != 0 || tidx == 8u || g_inject_on != 8 || g_cv_720) return 0;", lin)
        # set before the hooks go in
        i = self.main.index("g_avail_need_fn = avail_need_bytes;")
        self.assertLess(i, self.main.index("if (!g_bench_enabled) debug_hooks_install();", i))

    def test_need_matches_np_fit(self) -> None:
        cc = next((shutil.which(c) for c in ("clang", "cc", "gcc") if shutil.which(c)), None)
        if not cc:
            self.skipTest("no host C compiler")
        plan = read("canvas_plan.h")
        defs = "".join(m.group(0) + "\n" for m in re.finditer(r"^#define CV_[A-Z0-9_]+ [0-9]+u$", plan, re.M))
        ctl = re.search(r"^#define CV_CTL_BYTES (0x[0-9a-fA-F]+u)$", self.live, re.M).group(1)
        base = re.search(r"^#define GPU_SZ_BASE (0x[0-9a-fA-F]+u)$", self.main, re.M).group(1)
        lite = "".join(re.search(rf"^#define {n} .*$", self.live, re.M).group(0) + "\n"
                       for n in ("CV_LITE_POOL_RING", "CV_720_SURFACE"))
        np_defs = between(self.np, "#define NP_NG 5", "#define NP_ALIGN")
        plan_t = between(self.np, "typedef struct {\n    uint32_t mask;", "} NpPlan;") + "} NpPlan;\n"
        fit_in = between(self.np, "typedef struct {\n    uint64_t scan;", "/* the rule of main.c canvas_dm_fits")
        fits = between(self.np, "static int np_dm_fits(const NpFitIn *in, uint64_t rest)\n{", "\n}\n") + "\n}\n"
        fit = between(self.np, "static int np_fit(const NpPlan *p, const NpFitIn *in)\n{", "\n}\n") + "\n}\n"
        need_of = between(self.main, "static size_t avail_need_of(size_t one, size_t rest, int slim)\n{", "\n}\n") + "\n}\n"
        need_rest = between(self.main, "static size_t avail_need_rest(uint32_t mask)\n{", "\n}\n") + "\n}\n"
        src = (
            "#include <stdint.h>\n#include <stddef.h>\n#include <stdio.h>\n" + defs
            + f"#define CV_CTL_BYTES {ctl}\n#define GPU_SZ_BASE {base}\n#define NP_SLIM_MARGIN 0x40000u\n" + lite + np_defs + plan_t + fit_in + fits + fit
            + need_of + need_rest +
            "static int fits_at(uint32_t mask, size_t one, uint64_t free) {\n"
            "    NpPlan p = {0}; p.mask = mask;\n"
            "    NpFitIn in = {0};\n"
            "    in.scan = ((uint64_t)one + 0x1FFFFFu) & ~(uint64_t)0x1FFFFFu;\n"
            "    in.dm_big = in.dm_64k = free; in.own = CV_CTL_BYTES + GPU_SZ_BASE;\n"
            "    in.hist = CV_CODE_OFFSET - CV_HISTORY_OFFSET; in.lite_ring = CV_LITE_POOL_RING;\n"
            "    in.flex = 1ull << 32; in.lite_flex = 0x1000000u; in.flex_margin = 0x800000u;\n"
            "    return np_fit(&p, &in) != NP_FIT_NONE;\n}\n"
            "int main(void) {\n"
            "    const size_t ones[3] = {0x800000u, 0xA00000u, CV_720_SURFACE};\n"
            "    const uint32_t masks[3] = {NP_ALL, NP_ALL & ~(1u << NP_G_HISTORY), 1u << NP_G_HISTORY};\n"
            "    for (int m = 0; m < 3; ++m)\n"
            "        for (int i = 0; i < 3; ++i) {\n"
            "            size_t n = avail_need_of(ones[i], avail_need_rest(masks[m]), 0);\n"
            "            printf(\"0x%zx %d %d\\n\", n, fits_at(masks[m], ones[i], n), fits_at(masks[m], ones[i], n - 0x10000u));\n"
            "        }\n"
            "    printf(\"%d\\n\", avail_need_rest(1u << NP_G_SCRATCH) == (size_t)-1);\n"
            "    return 0;\n}\n"
        )
        with tempfile.TemporaryDirectory() as d:
            c = pathlib.Path(d) / "avail_need.c"
            c.write_text(src, encoding="utf-8")
            exe = pathlib.Path(d) / "avail_need"
            r = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", str(c), "-o",
                                str(exe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout.split("\n")
        # each form and rung fits at its need and not 64 KB below
        for line in out[:9]:
            self.assertTrue(line.endswith(" 1 0"), out)
        # all groups: 1080p linear 12 MB, Neo tiled 14 MB, np720 8 MB (as before)
        self.assertEqual([x.split()[0] for x in out[:3]], ["0xc00000", "0xe00000", "0x800000"])
        # all but the history / the history alone need more than all groups
        for i in range(3):
            self.assertGreater(int(out[3 + i].split()[0], 16), int(out[i].split()[0], 16))
            self.assertGreater(int(out[6 + i].split()[0], 16), int(out[i].split()[0], 16))
        self.assertEqual(out[9], "1")   # a plan of no form: the flat 8 MB


if __name__ == "__main__":
    unittest.main()
