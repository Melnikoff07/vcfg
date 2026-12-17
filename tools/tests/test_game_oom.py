#!/usr/bin/env python3
"""Source tests for the GAME OOM fixes in debug_hooks.h (field RCA 2026-12-06, no toolchain needed).

1. A crash is a GAME_OOM only when all hold: the last refused AllocDM to the game was 16 MB or more, the crash comes
   within 50 ms of it, SIGSEGV code=2 (SEGV_ACCERR), and the fault lies in a prot=0 anon region. SELF-ADAPT then
   keeps the shave; otherwise only a crash within 10 s of a refusal stamped after the first flip keeps it.
2. Every 0x80020023 returned to the game counts in g_dbg_alloc_fail, also while another thread holds g_own_alloc.
3. The plugin does not release its display reserve for a refused game chunk (removed after review).
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source" / "debug_hooks.h"


def func_body(src: str, sig: str) -> str:
    i = src.index(sig)
    j = src.index("\n{", i)
    depth, k = 0, j + 1
    while True:
        c = src[k]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
        k += 1


class TestGameOom(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.src = SRC.read_text(encoding="utf-8")
        cls.hook = func_body(cls.src, "int32_t sceKernelAllocateDirectMemory_hook(long s, long e, size_t len, size_t align, "
                                      "int type, long *phys)\n{")
        i = cls.src.index("    g_crash_game_oom = 0;")
        cls.cls_blk = cls.src[i:cls.src.index("// Crash-driven self-adaptation", i)]

    # ---- 1: crash classification, SELF-ADAPT keeps the shave ----
    def test_classification_needs_all_conditions(self) -> None:
        blk = self.cls_blk
        self.assertIn("#define GAME_OOM_CRASH_WINDOW_US 50000ull", self.src)
        self.assertIn("#define GAME_OOM_MIN_LEN         0x1000000u", self.src)
        cond = blk[blk.index("if (sig == 11"):blk.index("g_crash_game_oom = 1;")]
        for c in ("sig == 11", "si_code == 2", "oom_len >= GAME_OOM_MIN_LEN", "us - oom_us <= GAME_OOM_CRASH_WINDOW_US",
                  "sceKernelVirtualQuery((const void *)si_addr", "vq_oom.unk04 == 0", "!vq_oom.isFlexibleMemory",
                  "!vq_oom.isDirectMemory", 'strncmp(vq_oom.name, "anon", 4) == 0'):
            self.assertIn(c, cond)
        self.assertNotIn("||", cond)
        self.assertNotIn("SAME_FRAME", self.src)
        self.assertNotIn("g_game_oom_flip", cond)   # the flips stamp is SELF-ADAPT's keep-2 input, not the classification
        self.assertIn('"  GAME_OOM: last AllocDM fail at', blk)

    def test_classification_after_si_fields(self) -> None:
        h = func_body(self.src, "static void crash_sig_handler(int sig, void *info, void *uctx)\n{")
        self.assertLess(h.index("uintptr_t si_addr = "), h.index("g_crash_game_oom = 0;"))
        self.assertLess(h.index("uint64_t us = sceKernelGetProcessTime();"), h.index("g_crash_game_oom = 0;"))
        self.assertLess(h.index("g_crash_game_oom = 1;"), h.index("char tp_mod[64]"))

    def test_self_adapt_keeps_shave(self) -> None:
        src = self.src
        # GAME OOM is ENOMEM-class: it takes the shave-2 ENOMEM branch (keep 2/2, PR #1), not the 2->0 rollback.
        a = src.index("} else if (g_cfg.shave_mode == 2 && g_dbg_alloc_fail > 0 &&")
        b = src.index("} else if (g_cfg.shave_mode == 2) {")
        self.assertLess(a, b)
        branch = src[a:b]
        cond = branch[:branch.index(") {\n")]
        self.assertIn("(g_crash_game_oom || (g_game_oom_us && us >= g_game_oom_us &&", cond)
        self.assertIn("us - g_game_oom_us <= GAME_OOM_KEEP2_WINDOW_US && g_game_oom_flips > 0", cond)
        self.assertIn("#define GAME_OOM_KEEP2_WINDOW_US 10000000ull", src)
        self.assertIn("enomem_keep2 = 1;", branch)
        self.assertIn('(enomem_keep2 && g_crash_game_oom) ? "game OOM " : ""', src)   # "SELF-ADAPT: game OOM crash"
        self.assertNotRegex(branch, r"next_shave\s*=\s*0")

    def test_oom_stamp_same_clock(self) -> None:
        h = self.hook
        helper = func_body(self.src, "static inline void game_oom_stamp(uint64_t len, int desc_probe)\n{")
        self.assertIn("g_game_oom_len = len;", helper)
        self.assertIn("g_game_oom_us = sceKernelGetProcessTime();", helper)
        self.assertIn("g_game_oom_flips = g_flips > g_vo_submit_flips ? g_flips : g_vo_submit_flips;", helper)
        self.assertNotIn("g_game_oom_us = ", h)   # the hook stamps only through the helper
        # AllocDM hook: normal branch (a descending-size probe is no OOMADAPT refusal) and own_alloc branch
        self.assertEqual(h.count("game_oom_stamp(len, desc_probe);"), 1)
        self.assertEqual(h.count("game_oom_stamp(len, oom_own_desc_probe(scePthreadGetthreadid(), s, e, len));"), 1)
        self.assertNotIn("game_oom_stamp(len, 0);", h)
        self.assertIn("desc_probe = is_desc_probe;", h)
        self.assertEqual(h[h.index("void *caller = __builtin_return_address(0);   // once"):].count("__builtin_return_address(0)"), 1)
        p = h.index('api_ring_push("AllocDM(len=0x%zx al=0x%zx ty=%d) = 0x%08x phys=0x%lx c=%p"')
        self.assertLess(p, h.index("game_oom_stamp(len, desc_probe);"))
        self.assertNotIn("g_api_ring_last_us", self.src)

    def test_no_reserve_release_for_game_oom(self) -> None:
        for gone in ("game_oom_release_reserve", "g_game_oom_retry", "g_game_oom_rel_"):
            self.assertNotIn(gone, self.src)

    # ---- 2: every ENOMEM to the game counts ----
    def test_alloc_fail_counted_during_own_alloc(self) -> None:
        h = self.hook
        i = h.index("} else if ((uint32_t)r == 0x80020023u && g_self_mod_e > g_self_mod_s &&")
        br = h[i:]
        self.assertIn("__atomic_add_fetch(&g_dbg_alloc_fail, 1u", br)
        self.assertIn("(game, own_alloc=%d)", br)
        self.assertIn("game_oom_stamp(len, oom_own_desc_probe(scePthreadGetthreadid(), s, e, len));", br)
        inst = func_body(self.src, "static void debug_hooks_install(void)\n{")
        self.assertIn("g_self_mod_s = g_crash_mods[i].base0;", inst)
        self.assertLess(inst.index("crash_load_modules();"), inst.index("g_self_mod_s = "))
        self.assertIn("caller-check disabled", inst)

    # ---- OOMADAPT (stability 2026-12-10, flag /data/bb_probe/oom_adapt) ----
    def test_oom_adapt_flag_branch(self) -> None:
        src = self.src
        self.assertIn("#define OOM_ADAPT_WINDOW_US 30000000ull", src)
        helper = func_body(src, "static inline void game_oom_stamp(uint64_t len, int desc_probe)\n{")
        # probes and passive starts (safe state 2) do not count
        big = helper[helper.index("if (len >= GAME_OOM_MIN_LEN && !desc_probe && !g_safe_never) {"):]
        self.assertIn("g_oom_big_us = g_game_oom_us;", big)
        self.assertIn("__atomic_add_fetch(&g_oom_big_fail, 1u", big)   # only refusals of 16 MB+ count
        self.assertIn("#define OOM_ADAPT_MIN_BIG_FAILS 8u", src)
        self.assertNotIn("OOM_ADAPT_MIN_FAILS", src)
        self.assertIn("int oom_win = big_us && us >= big_us && us - big_us <= OOM_ADAPT_WINDOW_US;", src)
        a = src.index("        if (g_oom_adapt_on && (sig == 11 || sig == 4 || sig == 10)")
        b = src.index('} else if (vcfg_in_family(g_title_id, "CUSA11456") &&')
        self.assertLess(src.index("    if (is_tp_fault) {"), a)   # a third-party PRX fault skips it
        self.assertLess(a, b)                                       # first rule of the chain, flag-gated
        branch = src[a:b]
        cond = branch[:branch.index(") {\n")]
        # beta19 field: SIGILL / SIGBUS too, and a crash long after the last big refusal once 8+ big ones were refused
        # (size probes below 16 MB do not count)
        for c in ("g_oom_adapt_on", "(sig == 11 || sig == 4 || sig == 10)",
                  "(oom_win || g_oom_big_fail >= OOM_ADAPT_MIN_BIG_FAILS)",
                  '!vcfg_in_family(g_title_id, "CUSA11456")', '!VCFG_TITLE_IS(g_title_id, "CUSA06782")'):
            self.assertIn(c, cond)
        # shave_mode=0 alone is ignored by load_adapt_ini: the rollback needs shave2_failed = 1
        self.assertIn("shave2_failed = 1\\n%s%s", branch)
        self.assertIn("shave_mode = 0\\nreg_mode = 0", branch)
        self.assertIn("int second = g_adapt_oom_adapt > 0;", branch)
        # the 2nd one: FG off under its own key (oom_fg_off_expire clears it), not early_crashes
        self.assertIn("g_adapt_oom_fg_off = 1;", branch)
        self.assertIn("ADAPT_OOM_FG_OFF_KEYS, g_adapt_oom_safe_prev", branch)
        self.assertIn("int fg_off = adapt_fg_forced_off();", branch)
        self.assertNotIn("g_adapt_early_crashes = ec;", branch)
        self.assertIn("adapt_written = 1;", branch)
        self.assertIn('"  SELF-ADAPT: oom_adapt: %s %s (last refusal len=0x%zx', branch)
        self.assertIn('"%llu ms after a refused AllocDM of 16 MB+"', branch)
        self.assertIn('"after %u refused AllocDM of 16 MB+"', branch)

    def test_oom_adapt_default_on(self) -> None:
        # default on again now that the FG-off verdict expires (oom_fg_off_expire): no file or any text = on, a first
        # line starting with "0" = off; exactly one boot line either way
        main = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
        self.assertIn('int oom_ad = boot_flag_read(LOG_DIR "/oom_adapt", 1);', main)   # no file: on
        self.assertIn("__atomic_store_n(&g_oom_adapt_on, oom_ad ? 1 : 0, __ATOMIC_RELEASE);", main)
        self.assertEqual(main.count('STAGE("oom_adapt: %s", oom_ad ? "ON (default)" : "OFF");'), 1)
        self.assertEqual(len(re.findall(r'STAGE\("oom_adapt: (?:ON|OFF)', main)), 0)
        # valve_flex stays opt-in
        self.assertIn('g_valve_flex_on = boot_flag_on(LOG_DIR "/valve_flex");', main)

    def test_oom_adapt_fg_off_expiry(self) -> None:
        main = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
        flip = func_body(main, "static void oom_adapt_flip(uint32_t n)\n{")
        self.assertIn("if (n == INJECT_AFTER_FLIPS + 600) oom_fg_off_expire();", flip)   # the healthy-session mark
        # both flip counters, so an FG-off start (no save_adapt_ini) clears it too
        self.assertIn("g_flips++;\n    oom_adapt_flip(g_flips);", main)
        self.assertIn("uint32_t vf = ++g_vo_submit_flips;\n    oom_adapt_flip(vf);", main)
        exp = func_body(main, "static void oom_fg_off_expire(void)\n{")
        for k in ('"oom_fg_off"', '"oom_safe_prev"', '"framegen"', "safe_state_write(prev);", "sceKernelUnlink(sp);"):
            self.assertIn(k, exp)
        # the test flag: forces OOM_ADAPT_MIN_BIG_FAILS big refusals and a write fault
        self.assertIn('g_oom_adapt_test = boot_flag_on(LOG_DIR "/oom_adapt_test");', main)
        # dev builds only: global, reader, injection and boot line all inside #if VCFG_DEV_REMOTE
        dev = "#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE\n"
        for k in ("static int g_oom_adapt_test = 0;", 'g_oom_adapt_test = boot_flag_on(LOG_DIR "/oom_adapt_test");',
                  "__atomic_store_n(&g_oom_big_fail, OOM_ADAPT_MIN_BIG_FAILS, __ATOMIC_RELEASE);",
                  'STAGE("oom_adapt_test: ON ('):
            i = main.index(k)
            self.assertGreater(main.rfind(dev, 0, i), main.rfind("#endif", 0, i), k)
        self.assertEqual(main.count("g_oom_adapt_test"), main[main.index(dev):].count("g_oom_adapt_test"))
        # one text for the step-2 keys, one helper for "FG forced off by the adapt file"
        self.assertEqual(main.count('"oom_fg_off = 1\\noom_safe_prev = %d\\n"'), 1)
        self.assertNotIn('"oom_fg_off = 1', self.src)
        self.assertNotIn("g_adapt_early_crashes >= 2 || g_adapt_oom_fg_off", main.replace(
            "return g_adapt_early_crashes >= 2 || g_adapt_oom_fg_off;", ""))
        # expiry: this session's safe state follows the restored one; the safe state goes back before the ini rewrite
        self.assertIn("__atomic_store_n(&g_safe_st_boot, prev, __ATOMIC_RELEASE);", exp)
        self.assertLess(exp.index("safe_state_write(prev);"), exp.index("0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/"))
        self.assertLess(exp.index("__atomic_store_n(&g_safe_st_boot"), exp.index("g_adapt_oom_fg_off = 0;"))
        self.assertIn("__atomic_store_n(&g_oom_big_fail, OOM_ADAPT_MIN_BIG_FAILS, __ATOMIC_RELEASE);", flip)

    def test_self_bounds_vquery_fallback(self) -> None:
        # field logs: the module list at plugin load holds only eboot.bin / libSceFios2 / libc, never our PRX
        inst = func_body(self.src, "static void debug_hooks_install(void)\n{")
        i_list, i_vq = inst.index("g_self_mod_s = g_crash_mods[i].base0;"), inst.index("sceKernelVirtualQuery((const void *)self, 0, &self_vq")
        i_off, i_set = inst.index("caller-check disabled"), inst.index("vcfg_probe_set_self(g_self_mod_s, g_self_mod_e, g_self_data_s, g_self_data_e);")
        self.assertLess(i_list, i_vq)
        self.assertLess(i_vq, i_off)
        self.assertLess(i_off, i_set)
        vq = inst[inst.index("if (g_self_mod_e <= g_self_mod_s) {"):i_off]
        for c in ("uintptr_t self = (uintptr_t)&debug_hooks_install;", "(uintptr_t)self_vq.unk01 <= self",
                  "self < (uintptr_t)self_vq.unk02", "g_self_mod_s = (uintptr_t)self_vq.unk01;",
                  "g_self_mod_e = (uintptr_t)self_vq.unk02;", 'self_src = "vquery";'):
            self.assertIn(c, vq)
        self.assertNotIn("vcfg_classic", inst)   # no lookup by the PRX file name
        self.assertIn('STAGE("own module bounds 0x%lx..0x%lx (src=%s)"', inst[i_off:i_set])


if __name__ == "__main__":
    unittest.main()
