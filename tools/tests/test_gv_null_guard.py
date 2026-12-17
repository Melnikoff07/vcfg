#!/usr/bin/env python3
"""H2 (stability 2026-12-10): g_live without GV memory.

The depth probe (gv_start's probe branch, gv_set_shaders' probe line) and the scan-only start set g_live with no GVW /
GVO memory by design (probe: memory only on a dump; scan-only: 0 bytes DirectMemory). gv_fill_table then wrote
GVO(GVO_SNAPL) / GVO(GVO_GSTAT) and built T# from g_gvw / GVO at NULL + offset, and gv_emit_after_gv8 emitted a
label write to GVO(GVO_SNAPL) with no guard. Both now return early when g_gvo or g_gvw is NULL.

Compiled on the host against the real gv.c (harness from test_pro_res_gv.py).
"""
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import test_pro_res_gv as prg  # noqa: E402

# canvas_boot's tail + frame120_and_emit from test_pro_res_gv (everything before its main)
PREFIX = prg.MECHANISM[:prg.MECHANISM.index("int main(void) {")]

BODY = PREFIX + r"""
static uint32_t tb[128];

/* a begun frame with a captured buffer, a snapshot request and the anchor letter: every GVO / GVW write of
   gv_fill_table is reachable */
static void arm_frame(void) {
    R.begun = 1;
    R.vcaptured = 1;
    g_snap_state = 1;
    gv_set_letters(GVL_ANCHOR);
    for (int i = 0; i < 128; i++) tb[i] = 0xDEADBEEFu;
}

static void check_no_mem_guard(const char *what) {
    ASSERT(g_live == 1 && g_gvo == NULL && g_gvw == NULL);
    arm_frame();
    gv_fill_table(tb, 7u, 1u);   /* was: NULL + GVO_SNAPL store, T# from NULL */
    /* the anchor experiment needs no GV memory: T# stays empty, tb[112] / R.gflags carry GVF_ANCHOR only, no GVO write */
    for (int i = 100; i < 124; i++) if (i != 112) ASSERT(tb[i] == 0u);
    ASSERT(tb[112] == GVF_ANCHOR && R.gflags == GVF_ANCHOR && (R.gflags & GVF_SNAP) == 0u);
    ASSERT(g_snap_state == 1);   /* the snapshot hand-off (GVO_SNAPL store) was not reached */
    ASSERT(gv_pass_active() == 0);
    /* without the anchor letter: all clear */
    gv_set_letters(0);
    gv_fill_table(tb, 7u, 1u);
    ASSERT(tb[112] == 0u && R.gflags == 0u && g_snap_state == 1);
    gv_set_letters(GVL_ANCHOR);
    R.gflags = GVF_SNAP;         /* a stale flag must not emit a label write to NULL + GVO_SNAPL */
    ASSERT(gv_emit_after_gv8(dcb, 7u, 1u) == dcb);
    R.gflags = 0;
    printf("%s ok\n", what);
}

int main(void) {
    /* A: canvas probe arming, gv_start probe branch + gv_set_shaders: live, no memory */
    canvas_boot();
    frame120_and_emit();
    check_no_mem_guard("probe");

    /* B: scan-only start: live, 0 bytes */
    gv_set_letters(0);
    g_started = 0; g_live = 0;
    ASSERT(gv_canvas_disarm() == 1);
    gv_scan_only_start();
    ASSERT(gv_scan_only_on() == 1);
    check_no_mem_guard("scan-only");

    /* C: with memory (classic GVL_ON arming) the table is still built and the snapshot label emitted */
    gv_scan_only_stop(NULL);
    g_started = 0; g_live = 0; g_armed = 0; R.begun = 0;
    ASSERT(gv_load(host_gv_alloc) == 1);
    gv_set_letters(GVL_ON);
    frame120_and_emit();
    ASSERT(g_live == 1 && g_gvo != NULL && g_gvw != NULL);
    R.vcaptured = 1;
    g_snap_state = 1;
    gv_fill_table(tb, 9u, 1u);
    ASSERT((R.gflags & GVF_VALID) && (R.gflags & GVF_SNAP) && tb[112] == R.gflags);
    ASSERT(gv_emit_after_gv8(dcb, 9u, 1u) > dcb);

    printf("GUARD_OK\n");
    return 0;
}
"""


def test_guard(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    out = prg.gv_harness(root, tmpdir, BODY, "gv_null_guard")
    assert "GUARD_OK" in out, out


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="vcfg_gv_null_guard_") as td:
        test_guard(ROOT, pathlib.Path(td))
    print("test_gv_null_guard: passed")


if __name__ == "__main__":
    main()
