#!/usr/bin/env python3
"""scan_tail (/data/bb_probe/scan_tail, H1 a) and cv_fence0 (H1 b probe): host checks (no toolchain).

scan_tail puts canvas pool groups (code + depth, depth, or code) in the tail slack of our own scanout allocation,
past the nm registered surfaces, and shrinks the pool by the same bytes. Host-compiled from the real sources:
scan_tail_plan (main.c) and cv_addr with its state (canvas_live.h). For each layout (full, lite 1, lite 2, pc-lite)
and tail size: every group stays contiguous, lands wholly in the tail, the shrunk pool or the FlexibleMemory block,
never overlaps another group or the scanout surfaces, and the flag off gives every address of the build before.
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


HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
PLAN_DEFS
LITE_DEFS
#define CV_PCL_DEPTH 0x100u
#define CV_PCL_CODE 0x200u
#define CV_PCL_HIST 0x300u
static uint8_t *g_work; static int g_cv_lite; static void *g_cv_flex;
NP_STATE
CV_ADDR
TAIL_PLAN
static int fails;
#define CHECK(c) do { if (!(c)) { fails++; printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); } } while (0)
/* the function of the build before scan_tail (lite / full only) */
static uint64_t old_addr(uint32_t off)
{
    uint64_t pool = (uint64_t)(uintptr_t)g_work, flex = (uint64_t)(uintptr_t)g_cv_flex;
    if (!g_cv_lite) return pool + off;
    if (off < CV_WEIGHT_OFFSET) return pool + off;
    if (off < CV_HISTORY_OFFSET) return flex + (off - CV_WEIGHT_OFFSET);
    if (off < CV_CODE_OFFSET) return pool + CV_LITE_POOL_RING + (off - CV_HISTORY_OFFSET);
    if (off < CV_DEPTH_A_OFFSET) return flex + (CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET) + (off - CV_CODE_OFFSET);
    return pool + CV_WEIGHT_OFFSET + (off - CV_DEPTH_A_OFFSET);
}
static size_t base_need(int lite) { return lite == 1 ? CV_LITE_POOL_HIST : lite == 2 ? CV_LITE_POOL_RING : CV_POOL_BYTES; }
enum { NG = 6 };
static const uint32_t glo[NG] = { 0u, CV_WEIGHT_OFFSET, CV_HISTORY_OFFSET, CV_CODE_OFFSET, CV_DEPTH_A_OFFSET, CV_DEPTH_B_OFFSET };
static const uint32_t ghi[NG] = { CV_WEIGHT_OFFSET, CV_HISTORY_OFFSET, CV_CODE_OFFSET, CV_DEPTH_A_OFFSET, CV_DEPTH_B_OFFSET, CV_POOL_BYTES };
int main(void)
{
    static uint8_t mem[1];
    const uint64_t POOL = 0x10000000u, FLEX = 0x20000000u, SCAN = 0x40000000u;
    const size_t one = 0x900000u, nm = 1u;
    const size_t tails[] = { 0u, 0x8000u, 0x50000u, 0x78000u, 0x80000u, 0xD0000u, 0x100000u, 0x180000u };
    (void)mem;
    g_work = (uint8_t *)(uintptr_t)POOL; g_cv_flex = (void *)(uintptr_t)FLEX;
    for (int lite = 0; lite <= 2; lite++) {
        g_cv_lite = lite;
        g_cv_tail = 0u; g_cv_tail_lo = g_cv_tail_hi = g_cv_tail_cut = 0u;
        for (uint32_t off = 0; off < CV_POOL_BYTES; off += 0x100u) CHECK(cv_addr(off) == old_addr(off));   /* flag off */
        for (size_t ti = 0; ti < sizeof(tails) / sizeof(tails[0]); ti++) {
            size_t tail = tails[ti];
            uint32_t lo = 7u, hi = 9u, cut = scan_tail_plan(lite, tail, &lo, &hi);
            CHECK(cut == hi - lo && cut <= tail);
            CHECK(!cut || (hi == CV_POOL_BYTES || (lite == 0 && lo == CV_CODE_OFFSET && hi == CV_DEPTH_A_OFFSET)));
            uint32_t want = lite == 0 ? (tail >= 0xD0000u ? 0xD0000u : tail >= 0x80000u ? 0x80000u : tail >= 0x50000u ? 0x50000u : 0u)
                                      : (tail >= 0x80000u ? 0x80000u : 0u);
            CHECK(cut == want);
            const uint64_t T = SCAN + nm * one;
            g_cv_tail = cut ? T : 0u; g_cv_tail_lo = cut ? lo : 0u; g_cv_tail_hi = cut ? hi : 0u; g_cv_tail_cut = cut;
            size_t need = base_need(lite) - (g_cv_tail ? cut : 0u);
            uint64_t a0[NG], a1[NG];
            for (int g = 0; g < NG; g++) {
                a0[g] = cv_addr(glo[g]);
                a1[g] = cv_addr(ghi[g] - 1u) + 1u;
                CHECK(a1[g] - a0[g] == ghi[g] - glo[g]);   /* contiguous */
                for (uint32_t off = glo[g]; off < ghi[g]; off += 0x1000u) CHECK(cv_addr(off) == a0[g] + (off - glo[g]));
                int in_tail = a0[g] >= T && a1[g] <= T + tail;
                int in_pool = a0[g] >= POOL && a1[g] <= POOL + need;
                int in_flex = a0[g] >= FLEX && a1[g] <= FLEX + CV_LITE_FLEX_BYTES;
                if (lite == 2 && g == 2) { CHECK(!in_tail && !in_flex && a0[g] == POOL + need); continue; }   /* ring: no history group, past the pool as before */
                CHECK(in_tail + in_pool + in_flex == 1);
                CHECK(!(a0[g] < SCAN + nm * one && a1[g] > SCAN));   /* never on a registered surface */
                CHECK(in_tail == (cut && glo[g] >= lo && ghi[g] <= hi));
                CHECK(!(lite && in_flex != (g == 1 || g == 3)));
                CHECK(!(!lite && in_flex));
                if (g == 0) CHECK(a0[g] == POOL);   /* scratch never moves (CV_O reads g_work + offset) */
            }
            for (int a = 0; a < NG; a++)
                for (int b = a + 1; b < NG; b++) CHECK((lite == 2 && (a == 2 || b == 2)) || !(a0[a] < a1[b] && a0[b] < a1[a]));
            /* the pool is used to its last byte (no hole the shrink left) */
            uint64_t top = POOL;
            for (int g = 0; g < NG; g++) if (!(lite == 2 && g == 2) && a1[g] <= POOL + need && a0[g] >= POOL && a1[g] > top) top = a1[g];
            CHECK(top == POOL + need);
        }
    }
    g_cv_lite = 3;   /* pc-lite: no tail */
    { uint32_t lo, hi; CHECK(scan_tail_plan(3, 0x200000u, &lo, &hi) == 0u && lo == 0u && hi == 0u); }
    { uint32_t lo, hi; CHECK(scan_tail_plan(4, 0x200000u, &lo, &hi) == 0u); }
    printf("scan_tail: %d failures\n", fails);
    return fails != 0;
}
"""


class TestScanTail(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main = read("main.c")
        cls.live = read("canvas_live.h")
        cls.plan = read("canvas_plan.h")

    def test_flags(self) -> None:
        self.assertIn("static int g_scan_tail = 0;", self.main)
        fn = between(self.main, "static void scan_tail_note(void)\n{", "\n}\n")
        self.assertIn('sceKernelOpen(LOG_DIR "/scan_tail", 0, 0)', fn)
        self.assertIn('sceKernelOpen(LOG_DIR "/cv_fence0", 0, 0)', fn)
        self.assertEqual(len(re.findall(r"^\s+g_scan_tail = ", self.main, re.M)), 1, "set once, in scan_tail_note")
        self.assertEqual(len(re.findall(r"^\s+g_cv_fence0 = ", self.main, re.M)), 1, "set once, in scan_tail_note")
        i = self.main.index("    scan_tail_note();")
        self.assertLess(self.main.index("    np_slim_note();"), i)
        self.assertLess(i, self.main.index("if (!g_bench_enabled) debug_hooks_install();", i))

    def test_wiring(self) -> None:
        act = between(self.main, "static void safe_try_activate(uint32_t handle)", "static uint64_t g_pace_next = 0;")
        arm = act.index("    scan_tail_arm(m, nm, one);")
        self.assertLess(act.index("    if (!m) {"), arm, "after our scanout exists")
        self.assertLess(arm, act.index("cv_pool_need(), 0x10000u, 3, &g_pre_work_phys);"), "before the pool is sized")
        rel = between(self.main, "static void release_early_mem(void)", "static void canvas_work_free(")
        self.assertLess(rel.index("g_cv_tail = 0u;"), rel.index("free_dm_block(&g_pre_mem"), "the tail goes with the display")
        need = between(self.main, "static size_t cv_pool_need(void)\n{", "\n}\n")
        self.assertIn("need -= g_cv_tail ? g_cv_tail_cut : 0u;", need)
        armf = between(self.main, "static void scan_tail_arm(const uint8_t *m, int nm, size_t one)\n{", "\n}\n")
        for cond in ("m != (const uint8_t *)g_pre_mem", "g_pre_mem_phys < 0", "g_pre_work", "g_cv_np", "g_cv_lite > 2"):
            self.assertIn(cond, armf)
        self.assertIn('lg("scan_tail: mode %s', armf)
        loop = self.live[self.live.index("    for (uint32_t k = 0; !c236 && k < count; ++k) {"):]
        self.assertIn("if (k == wait || (k == 0u && g_cv_fence0)) {", loop[:2000])

    def test_layout(self) -> None:
        cc = next((shutil.which(c) for c in ("clang", "cc", "gcc") if shutil.which(c)), None)
        if not cc:
            self.skipTest("no host C compiler")
        plan_defs = "\n".join(re.findall(r"^#define CV_[A-Z0-9_]+ [0-9]+u$", self.plan, re.M))
        lite_defs = "\n".join(l for l in re.findall(r"^#define CV_LITE_(?:POOL_RING|POOL_HIST|FLEX_BYTES) .*$", self.live, re.M))
        np_state = between(self.live, "#ifndef VCFG_NP_STATE_DEFINED", "/* The CPU reads a few bytes")
        cv_addr = between(self.live, "static uint64_t cv_addr(uint32_t off)", "static uint8_t *cv_ptr")
        tail_plan = between(self.main, "__attribute__((unused)) static uint32_t scan_tail_plan(int lite, size_t tail, uint32_t *lo, uint32_t *hi)\n{", "\n}\n") + "\n}\n"
        src = (HARNESS.replace("PLAN_DEFS", plan_defs).replace("LITE_DEFS", lite_defs).replace("NP_STATE", np_state)
               .replace("CV_ADDR", cv_addr).replace("TAIL_PLAN", tail_plan))
        with tempfile.TemporaryDirectory() as td:
            c = pathlib.Path(td) / "t.c"
            exe = pathlib.Path(td) / "t"
            c.write_text(src, encoding="utf-8")
            r = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", str(c), "-o", str(exe)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-3000:])
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stdout[-3000:])
            self.assertIn("scan_tail: 0 failures", out.stdout)


if __name__ == "__main__":
    unittest.main()
