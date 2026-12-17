#!/usr/bin/env python3
"""late_dm (CUSA03173): alloc_mbufs reserve ladder and the profile flag, checked statically on plugin/source/main.c.

1. CUSA03173 is a builtin profile with late_dm = 1; every other builtin profile has late_dm = 0.
2. late_dm is parsed from the profile ini (profiles/<TID>.ini) like the other profile keys.
3. alloc_mbufs: late_dm titles walk the same reserve ladder as REF, 32/24/16/8 MiB (n = 4, so the 0 entry is never
   reached), then one last 4 MiB step, and never a 0 MiB reserve.
4. late_dm defers the GPU/work DirectMemory allocation out of plugin_load.
5. After the late_dm mbuf give-up the 0x220000 work DirectMemory is returned: alloc_dm_core keeps the physical base,
   only the late_dm give-up requests the retire, the submit thread detaches g_work, bb_io unmaps before it releases
   (release only after a successful unmap), and only an allowlist of functions touches g_work.
6. The test-only profile key mbuf_fail_test is off by default.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = (ROOT / "plugin" / "source" / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")


def func_body(name):
    m = re.search(r"^static void \*" + name + r"\([^)]*\)\n\{\n(.*?)\n\}\n", SRC, re.M | re.S)
    assert m, name
    return m.group(1)


def test_profile_flag():
    table = re.search(r"g_builtin_profiles\[\] = \{\n(.*?)\n\};", SRC, re.S).group(1)
    rows = re.findall(r'\{\s*"(CUSA\d+)",\s*([^}]*?)\s*\}', table)
    assert rows
    flags = {tid: [x.strip() for x in vals.split(",")][-1] for tid, vals in rows}
    assert flags.get("CUSA03173") == "1", flags
    for tid, flag in flags.items():
        if tid != "CUSA03173":
            assert flag == "0", (tid, flag)
    assert re.search(r'g_prof = \{ "DEFAULT",[^}]*, 0 \};', SRC)
    assert 'strcmp(key, "late_dm") == 0' in SRC


def test_ladder():
    body = func_body("alloc_mbufs")
    m = re.search(r"reserves\[\] = \{ GARLIC_SAFETY_RESERVE, 24ull << 20, 16ull << 20, 8ull << 20, 0 \};", body)
    assert m, "ladder 32/24/16/8/0"
    assert re.search(r"#define GARLIC_SAFETY_RESERVE\s+\(?32ull << 20\)?", SRC), "first step is 32 MiB"
    # late_dm (not late_ref) uses n = 4: entries 32/24/16/8, the trailing 0 is unreachable
    assert re.search(r"int n = late_ref \? 5 : \(\(is_ref \|\| late_dm\) \? 4 : 1\);", body)
    # last step: 4 MiB, after the loop
    loop_end = body.index("return p;")
    step = re.search(r"if \(late_dm && !is_ref\) \{\n\s*void \*p = alloc_dm_ex\(total, 0x200000, 3 /\*WC_GARLIC\*/, "
                     r"g_prof\.high_mem_alloc, 4ull << 20\);", body)
    assert step and step.start() > loop_end
    # no late_dm path with a zero reserve
    assert not re.search(r"late_dm[^\n]*alloc_dm_ex\([^\n]*, 0\);", body)


def test_deferred_gpu():
    assert "g_deferred_ref_gpu = (a22_runtime_title() || g_prof.late_dm);" in SRC


def any_body(name):
    """Body of any top-level function `name` (static or not, any return type)."""
    m = re.search(r"^(?:static )?[\w \t\*]+?\b" + name + r"\([^;{]*?\)\n\{\n(.*?)\n\}\n", SRC, re.M | re.S)
    assert m, name
    return m.group(1)


def functions_using(ident):
    """Names of the top-level functions whose body mentions `ident` as a whole word."""
    names = set()
    for m in re.finditer(r"^(?:static )?[\w \t\*]+?\b(\w+)\([^;{]*?\)\n\{\n(.*?)\n\}\n", SRC, re.M | re.S):
        if re.search(r"\b" + ident + r"\b", m.group(2)):
            names.add(m.group(1))
    return names


def test_work_phys_out():
    core = any_body("alloc_dm_core")
    assert re.search(r"static void \*alloc_dm_core\(size_t len, size_t align, int type, int high_mem, "
                     r"size_t min_free_after, long \*phys_out\)", SRC)
    # phys is published only after the successful map, right before the return
    mapped = core.index("sceKernelMapDirectMemory(")
    out = core.index("if (phys_out) *phys_out = phys;")
    assert mapped < out < core.rindex("return addr;")
    assert "return alloc_dm_core(len, align, type, high_mem, min_free_after, NULL);" in any_body("alloc_dm_ex")
    gi = any_body("gpu_init")
    assert "alloc_dm_core(WORK_SZ, 0x10000, 0, g_prof.high_mem_alloc, 0, &wphys)" in gi
    assert "g_work_phys = wphys; g_work_va = g_work;" in gi
    assert re.search(r"static long g_work_phys = -1;", SRC)
    # the early (plugin_load) work memory never records phys, so it is never released
    assert len(re.findall(r"(?<!long )g_work_phys = ", SRC)) == 1


def test_retire_request_only_in_late_dm_giveup():
    req = r"__atomic_store_n\(&g_work_retire, 1u, __ATOMIC_RELEASE\);"
    assert len(re.findall(req, SRC)) == 1
    body = any_body("ensure_mbufs_registered")
    m = re.search(r"lg\(\"mbufs lazy: late_dm gave up after %d attempts[^\n]*\n"
                  r"(?:\s*//[^\n]*\n)*\s*if \(g_prof\.late_dm && g_work_phys >= 0\)\n\s*" + req, body)
    assert m, "retire request must sit in the late_dm give-up branch"
    giveup = body.index('"INERT: NO DMEM 8MB"')
    assert giveup < m.start()
    # the submit thread detaches g_work right after tick(), before a20_try_submit
    fi = any_body("flip_inner")
    t = fi.index("tick(g_flips, handle, index, flipMode);")
    d = fi.index("g_work = NULL;")
    a = fi.index("a20_try_submit(")
    assert t < d < a
    assert re.search(r"__atomic_load_n\(&g_work_retire, __ATOMIC_ACQUIRE\) == 1u\) \{\n\s*g_work = NULL;\n"
                     r"\s*g_work_retire_flip = g_flips;\n\s*__atomic_store_n\(&g_work_retire, 2u, __ATOMIC_RELEASE\);", fi)


def test_munmap_before_release():
    io = any_body("io_thread")
    um = io.index("int um = sceKernelMunmap(g_work_va, WORK_SZ);")
    rel = io.index("if (um == 0) rr = sceKernelReleaseDirectMemory(g_work_phys, WORK_SZ);")
    assert um < rel
    assert len(re.findall(r"sceKernelReleaseDirectMemory\(g_work_phys", SRC)) == 1
    assert "late_dm: work DirectMemory returned va=%p phys=0x%lx len=0x220000 unmap=0x%08x release=0x%08x" in io
    blk = io[io.index("== 2u && g_handle >= 0"):rel]
    assert "wr_fs.gcQueueNum == 0" in blk and "wr_fs.flipPendingNum == 0" in blk and ">= 8u" in blk
    assert "2000000ull" in blk
    # both the 8-flip path and the 2 s fallback need an empty GC queue AND no pending flip: the two checks are
    # outside the "8 flips || 2 s" alternative, so the fallback cannot release while a flip still reads g_work
    cond = blk[blk.index("if (wr_st == 0 && wr_fs.gcQueueNum == 0"):blk.index("int um = ")]
    alt = cond.index("(wr_flips - g_work_retire_flip >= 8u ||")
    assert cond.index("wr_fs.gcQueueNum == 0") < alt and cond.index("wr_fs.flipPendingNum == 0") < alt
    assert cond.count("flipPendingNum") == 1 and cond.count("gcQueueNum") == 1
    assert re.search(r"wr_fs\.gcQueueNum == 0 && wr_fs\.flipPendingNum == 0 &&\s*\(wr_flips - g_work_retire_flip >= 8u "
                     r"\|\| \(work_ret_flip_t && wr_now - work_ret_flip_t >= 2000000ull\)\)\) \{", cond)
    assert "late_dm: work DirectMemory retained (unmap=0x%08x release=0x%08x); no retry this session" in io
    assert "int wr_st = sceVideoOutGetFlipStatus(g_handle, &wr_fs);" in blk


def test_release_deadline():
    # 10 s in state 2 without a release (GPU still busy): state 4, logged once, never checked again
    io = any_body("io_thread")
    assert re.search(r"uint64_t work_ret_t0 = 0;", io)
    blk = io[io.index("== 2u && g_handle >= 0"):io.index("if (!g_activation_done")]
    assert blk.index("if (!work_ret_t0) work_ret_t0 = wr_now;") < blk.index("int wr_st = ")
    dl = blk[blk.index("} else if (wr_now - work_ret_t0 >= 10000000ull) {"):]
    assert "__atomic_store_n(&g_work_retire, 4u, __ATOMIC_RELEASE);" in dl
    assert "late_dm: work DirectMemory retained (gpu busy 10 s: status=0x%08x gc=%d pending=%d); no retry this session" in dl
    # the deadline is the else of the release condition: it never fires once both conditions hold
    rel = blk.index("if (wr_st == 0 && wr_fs.gcQueueNum == 0 && wr_fs.flipPendingNum == 0 &&")
    assert rel < blk.index("int um = ") < blk.index("} else if (wr_now - work_ret_t0 >= 10000000ull) {")
    # the whole block runs only in state 2, so state 4 stops the checks
    assert "if (__atomic_load_n(&g_work_retire, __ATOMIC_ACQUIRE) == 2u && g_handle >= 0) {" in io
    assert len(re.findall(r"late_dm: work DirectMemory retained", SRC)) == 2
    assert "__atomic_store_n(&g_work_retire, 3u, __ATOMIC_RELEASE);" in io
    assert "__atomic_store_n(&g_work_retire, 4u, __ATOMIC_RELEASE);" in io


def test_work_reader_census():
    # Any new g_work user must be checked against the late_dm detach (g_work may become NULL on the submit thread).
    allowed = {"gpu_init", "build_dcb_flow", "build_dcb_post8", "build_dcb_flow8", "flip_inner"}
    assert functions_using("g_work") == allowed, functions_using("g_work")


def test_mbuf_fail_test_default_off():
    # test-only: every use of the key / global sits inside #ifdef VCFG_TEST_HOOKS, so a release build cannot read it
    assert "#ifdef VCFG_TEST_HOOKS\nstatic int g_mbuf_fail_test = 0;" in SRC
    assert 'strcmp(key, "mbuf_fail_test") == 0) g_mbuf_fail_test = (v != 0);\n#endif\n' in SRC
    assert '#ifdef VCFG_TEST_HOOKS\n                        else if (strcmp(key, "mbuf_fail_test") == 0) g_mbuf_fail_test = (v != 0);' in SRC
    # profile key and config ini (L2 seeds config-<CUSA>.ini) only; the config key latches on, never clears
    ini = any_body("parse_ini_file")
    assert '#ifdef VCFG_TEST_HOOKS\n                else if (strcmp(key, "mbuf_fail_test") == 0 && val) g_mbuf_fail_test = 1;\n#endif\n' in ini
    assert len(re.findall(r"(?<!int )g_mbuf_fail_test = ", SRC)) == 2
    assert SRC.count("g_mbuf_fail_test") == 4 and SRC.count("#ifdef VCFG_TEST_HOOKS") == 4
    body = func_body("alloc_mbufs")
    assert re.search(r"#ifdef VCFG_TEST_HOOKS\n    if \(g_mbuf_fail_test\) \{\n\s*lg\(\"STAGE mbuf_fail_test=1[^\n]*\n\s*return NULL;\n    \}\n#endif\n", body)
    assert "-DVCFG_TEST_HOOKS" not in (ROOT / "tools" / "docker-build" / "build_inner.sh").read_text(encoding="utf-8")


def test_no_stale_work_vsharps():
    t = (ROOT / "plugin" / "source" / "fg8_table.h").read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.search(r"static inline void fill_table8_wh\(.*?\n\}\n", t, re.S)
    assert m
    body = m.group(0)
    els = re.search(r"if \(work\) \{.*?\} else \{\n(.*?)\n    \}\n", body, re.S)
    assert els, "work == NULL branch"
    zeroed = set()
    for a, b in re.findall(r"for \(int i = (\d+); i < (\d+); i\+\+\) tb\[i\] = 0;", els.group(1)):
        zeroed |= set(range(int(a), int(b)))
    # every work V# written in the work branch is zeroed without work
    for off in re.findall(r"make_v\(tb \+ (\d+), WA\(", body):
        assert set(range(int(off), int(off) + 4)) <= zeroed, off
    assert zeroed == set(range(32, 76)) | set(range(80, 92)) | set(range(96, 100))
    # mon (+76) and stats (+92) slots untouched
    assert not zeroed & (set(range(76, 80)) | set(range(92, 96)))


def main():
    test_profile_flag()
    test_ladder()
    test_deferred_gpu()
    test_work_phys_out()
    test_retire_request_only_in_late_dm_giveup()
    test_munmap_before_release()
    test_work_reader_census()
    test_mbuf_fail_test_default_off()
    test_no_stale_work_vsharps()
    print("test_late_dm: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
