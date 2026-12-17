#!/usr/bin/env python3
"""Source tests for the IO-thread probe guard and the inert-FG profile gate (no toolchain needed).

1. prof_copy / prof_i_hash_live read game memory only under vcfg_probe_copy / vcfg_probe_call.
2. crash_sig_handler hands SIGSEGV / SIGBUS to vcfg_probe_recover first; it longjmps only for an armed slot of this thread,
   and only when si_addr looks like the vanished-game-page race (>= 0x10000, outside the plugin's own module); each
   recovered fault is recorded (addr, RIP, tid) in the handler and logged from the IO thread.
3. The profile copier stops (prof_stop) once the LADDER rules FG inert this boot.
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"


def rd(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def body(text: str, head: str) -> str:
    i = text.index(head)
    j = text.index("\n}\n", i)
    return text[i:j + 2]


class TestProbeGuard(unittest.TestCase):
    def test_prof_copy_reads_guarded(self) -> None:
        pc = body(rd("profile.c"), "static int prof_copy(")
        self.assertIn("!g_prd(src, (size_t)n0 * 4u) || !prof_pcopy(g_stage, src, (size_t)n0 * 4u)", pc)
        self.assertIn("!g_prd(src + o, (size_t)n * 4u) || !prof_pcopy(g_stage, src + o, (size_t)n * 4u)", pc)
        self.assertIn("!g_prd(src + o, (size_t)n * 4u) || !vcfg_probe_call(prof_cmp_fn, &cs)", pc)
        self.assertNotIn("memcpy(", pc)          # every copy of src goes through the guard
        self.assertNotRegex(pc, r"\bsrc\[")      # no direct reads of the game buffer

    def test_hash_live_guarded(self) -> None:
        p = rd("profile.c")
        hl = body(p, "static uint32_t prof_i_hash_live(")
        self.assertIn("vcfg_probe_call(prof_i_hash_fn, &c)", hl)
        self.assertIn('#include "probe_guard.h"', p)

    def test_handler_recovers_first(self) -> None:
        h = body(rd("debug_hooks.h"), "static void crash_sig_handler(")
        i = h.index("vcfg_probe_recover(sig, info, uctx);")
        self.assertLess(i, h.index("g_in_crash"))
        self.assertLess(i, h.index("flush_map_run()"))

    def test_recover_only_armed_slot(self) -> None:
        g = rd("probe_guard.c")
        rec = body(g, "void vcfg_probe_recover(int sig, const void *info, const void *uctx)")
        self.assertIn("if (sig != 10 /*SIGBUS*/ && sig != 11 /*SIGSEGV*/) return;", rec)
        self.assertRegex(rec, r"g_pg\[i\]\.tid, __ATOMIC_ACQUIRE\) == tid\) slot = i;")
        self.assertIn("if (tid <= 0) return;", rec)
        self.assertIn("__builtin_longjmp(g_pg[slot].jb, 1);", rec)
        self.assertEqual(rec.count("__builtin_longjmp("), 1)
        call = body(g, "__attribute__((noinline)) int vcfg_probe_call(")
        call = body(g, "__attribute__((noinline)) int vcfg_probe_call(")
        sj = call.index("__builtin_setjmp(s->jb)")
        arm = call.index("__atomic_store_n(&s->tid, tid, __ATOMIC_RELEASE)")
        fn = call.index("fn(arg);", arm)
        off = call.index("__atomic_store_n(&s->tid, 0, __ATOMIC_RELEASE);", fn)
        self.assertLess(sj, arm)                 # armed only after the jump buffer is set
        self.assertLess(arm, fn)
        self.assertLess(fn, off)                 # disarmed right after the read
        # the slot is only reserved (-1, never matches a tid) while setjmp runs
        self.assertIn("&z, -1, 0, __ATOMIC_ACQ_REL", call)
        hdr = rd("probe_guard.h")
        self.assertRegex(hdr, r"defined\(__OPENORBIS__\) && !defined\(PROF_HOST\)")

    def test_recover_only_race_like_faults(self) -> None:
        g = rd("probe_guard.c")
        rec = body(g, "void vcfg_probe_recover(int sig, const void *info, const void *uctx)")
        jmp = rec.index("__builtin_longjmp(")
        self.assertIn("#define PG_MIN_ADDR 0x10000u", g)
        # si_addr read the same way crash_sig_handler reads it; no siginfo -> 0 -> not recovered
        si = rec.index("uintptr_t addr = info ? *(const uintptr_t *)((const uint8_t *)info + 0x18) : 0;")
        null = rec.index("if (addr < PG_MIN_ADDR) return;")
        own = rec.index("if (se > ss && addr >= ss && addr < se) return;")
        self.assertLess(si, null)
        self.assertLess(null, jmp)               # NULL-page faults fall through to the crash report
        self.assertLess(own, jmp)                # faults in the plugin's own module too
        # bounds come from debug_hooks_install's self-module lookup; unknown (0, 0) skips only that check
        dh = body(rd("debug_hooks.h"), "static void debug_hooks_install(void)\n{")
        self.assertIn("        vcfg_probe_set_self(g_self_mod_s, g_self_mod_e, g_self_data_s, g_self_data_e);", dh)
        self.assertLess(dh.index("g_self_mod_e = g_crash_mods[i].end0;"), dh.index("vcfg_probe_set_self("))
        # same source as the GAME OOM caller check, including the VirtualQuery fallback (module list lacks our PRX)
        self.assertLess(dh.index("g_self_mod_e = (uintptr_t)self_vq.unk02;"), dh.index("vcfg_probe_set_self("))
        self.assertLess(dh.index("caller-check disabled"), dh.index("vcfg_probe_set_self("))
        hdr = rd("probe_guard.h")
        self.assertIn("void vcfg_probe_recover(int sig, const void *info, const void *uctx);", hdr)
        self.assertIn("static inline void vcfg_probe_recover(int sig, const void *info, const void *uctx)", hdr)

    def test_recovered_faults_recorded_signal_safe(self) -> None:
        g = rd("probe_guard.c")
        rec = body(g, "void vcfg_probe_recover(int sig, const void *info, const void *uctx)")
        jmp = rec.index("__builtin_longjmp(")
        k = rec.index("uint32_t k = __atomic_fetch_add(&g_pg_nrec, 1u, __ATOMIC_RELAXED);")
        self.assertLess(k, jmp)
        self.assertIn("if (k < VCFG_PROBE_NREC) {", rec)
        self.assertIn("((const uint64_t *)uctx)[28]", rec)            # RIP as crash_sig_handler reads it
        self.assertIn("g_pg_rec[k].tid = tid;", rec)
        self.assertLess(rec.index("g_pg_rec[k].addr = addr;"), rec.index("__atomic_store_n(&g_pg_rec[k].ready, 1, __ATOMIC_RELEASE);"))
        for bad in ("printf", "malloc", "lg(", "while (__atomic_exchange"):   # no locks / heap / formatting in the handler
            self.assertNotIn(bad, rec)
        fmt = body(g, "size_t vcfg_probe_fault_fmt(char *out, size_t cap, unsigned *cursor)")
        self.assertIn("if (!__atomic_load_n(&g_pg_rec[c].ready, __ATOMIC_ACQUIRE)) break;", fmt)
        self.assertIn("c < VCFG_PROBE_NREC && c < n", fmt)
        self.assertIn("#define VCFG_PROBE_NREC 8", rd("probe_guard.h"))
        m = rd("main.c")
        i = m.index("if (vcfg_probe_fault_fmt(pgl, sizeof(pgl), &pg_cur)) lg(\"%s\\n\", pgl);")
        self.assertIn("static unsigned pg_cur = 0;", m[i - 300:i])
        self.assertLess(i, m.index("// Periodic jobs: by wake-up count as before"))

    def test_profile_copier_off_when_inert(self) -> None:
        m = rd("main.c")
        i = m.index("g_ladder_tag_last = tag;   // PROTRY line")
        self.assertNotIn('!strcmp(tag, "classic_refused")', m[i:i + 400])   # flag set at the tag assignment sites
        for tag, n in (("classic_refused", 2), ("scan_only", 1), ("classic_memo", 1)):
            sites = re.findall(r'tag = "%s";\r?\n\s*__atomic_store_n\(&g_prof_fg_none, 1, __ATOMIC_RELEASE\)' % tag, m)
            self.assertEqual(len(sites), n, tag)
        j = m.index("if (__atomic_load_n(&g_prof_fg_none, __ATOMIC_ACQUIRE)) {")
        io = m[j:j + 600]
        self.assertIn("prof_stop(pwhy)", io)
        self.assertIn('lg("prof_stop: %s\\n", pwhy)', io)
        self.assertLess(io.index("prof_stop("), io.index("} else if (!gv_search_locked()) {"))
        self.assertLess(io.index("} else if (!gv_search_locked()) {"), io.index("prof_io_tick("))
        p = rd("profile.c")
        k = p.index("void prof_stop(const char *why)")
        self.assertIn("#ifndef PROF_I_EVR", p[k - 400:k])
        ps = body(p, "void prof_stop(const char *why)")
        self.assertIn("prof_i_quiesce_core();", ps)   # takes g_plk like prof_i_quiesce
        self.assertIn("__atomic_store_n(&g_pon, 0, __ATOMIC_RELEASE)", body(p, "static void prof_i_quiesce_core(void)"))
        self.assertIn("g_pst8 = 2;", ps)
        self.assertIn("void prof_stop(const char *why);", rd("profile.h"))

    def test_game_reads_census(self) -> None:
        """No raw memcpy from a game va at the fixed sites (probe-copy only)."""
        raw = re.compile(r"memcpy\([^;]*\(const (?:void|uint32_t) \*\)\(uintptr_t\)")
        g = rd("gv.c")
        for head in ("static void late_submit(", "static void late_flip("):
            b = body(g, head)
            self.assertIn("vcfg_probe_copy(", b)
            self.assertNotIn("memcpy(", b)
        cf = rd("camfollow.h")
        for name, txt in (("camfollow.h", cf), ("gvcam.h", rd("gvcam.h")), ("camcap.h", rd("camcap.h")), ("camraw.h", rd("camraw.h"))):
            self.assertIsNone(raw.search(txt), name)
            self.assertIn("vcfg_probe_copy(", txt, name)
        self.assertIn("static uint32_t s_cf_alt[1024];", cf)
        self.assertIn("cam_refind_at(aw, andw", cf)
        self.assertIn("const uint32_t *aw = s_cf_alt;", cf)
        gc = rd("gvcam.h")
        self.assertIn("cam_detect_vp(s_gc_alt, ab / 4u", gc)
        self.assertIn("memcpy(dst, s_gc_alt, ab);", gc)


if __name__ == "__main__":
    unittest.main()
