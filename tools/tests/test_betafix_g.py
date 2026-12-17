#!/usr/bin/env python3
"""betafix G (SCANMISS class d): submit calls with more than PM4_MAX_ENTRY (64) entries reach the scan.

G1. Compiles the real gv.c + pm4scan.c with the test_gvstall.py host harness, runs a scan-only scan frame whose single
    flip call has N entries of 1-3 draws each and prints the published scan (calls, entries, draws, dwords, abort):
    N = 40 / 64 must print the same lines on fee26a0 and on this branch ('G-SAME', compared by the caller), N = 80 / 300
    must now be walked (before: the call returned before frame_begin, nothing walked).
G2. Static: the big-call path never touches tracking / splice / prepends and returns 0 (nothing rewritten).
"""
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gvstall as ts  # noqa: E402  (reads the sources; its main() is not run)

ROOT = HERE.parents[1]

G_MAIN = r"""
static void *g_arena; static uint8_t *g_ab;
static void scan_call(uint32_t n, uint32_t draws_each, const char *tag) {
    reset_env();
    strcpy(g_cur_title, "CUSA04294"); strcpy(g_cur_ver, "01.00");
    static void *dcbs[512]; static uint32_t szs[512];
    uint64_t vel_va = (uint64_t)(uintptr_t)(g_ab + (12u << 20)), z_va = (uint64_t)(uintptr_t)(g_ab + (14u << 20));
    for (uint32_t i = 0; i < n; i++) {
        uint32_t *d = (uint32_t *)(g_ab + (size_t)i * 0x8000u);
        uint32_t ndw = build_dcb(d, draws_each, vel_va, z_va);
        ASSERT(ndw * 4u <= 0x8000u);
        dcbs[i] = d; szs[i] = ndw * 4u;
    }
    gv_scan_only_start();
    for (int k = 0; k < 40 && g_scan_state != 1; k++) { gv_io_tick(); g_now += 1000000ull; }
    ASSERT(g_scan_state == 1);
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    ASSERT(gv_rewrite(n, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1) == 0);
    gv_frame_end();
    printf("%s: call of %u entries -> scan state %d, calls %u, entries %u, draws %u, dw %u, abort %d\n", tag, n,
           g_scan_state, g_scan.calls, g_scan.entries, g_scan.draws, g_scan.dwords, g_scan.abort);
}
static void big_then_small(void) {   /* review N1: a call over PM4_DEFER_MAX does not switch the frame to walk-at-submit */
    reset_env();
    strcpy(g_cur_title, "CUSA04294"); strcpy(g_cur_ver, "01.00");
    static void *dcbs[512]; static uint32_t szs[512];
    uint64_t vel_va = (uint64_t)(uintptr_t)(g_ab + (12u << 20)), z_va = (uint64_t)(uintptr_t)(g_ab + (14u << 20));
    for (uint32_t i = 0; i < 303; i++) {
        uint32_t *d = (uint32_t *)(g_ab + (size_t)i * 0x8000u);
        uint32_t ndw = build_dcb(d, 1, vel_va, z_va);
        dcbs[i] = d; szs[i] = ndw * 4u;
    }
    gv_scan_only_start();
    for (int k = 0; k < 40 && g_scan_state != 1; k++) { gv_io_tick(); g_now += 1000000ull; }
    ASSERT(g_scan_state == 1);
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    ASSERT(gv_rewrite(300, dcbs, szs, NULL, NULL, od, os, oc, ocs, 0) == 0);
    ASSERT(R.dq_off == 0);
    gv_rewrite(2, dcbs + 300, szs + 300, NULL, NULL, od, os, oc, ocs, 0);
    ASSERT(R.dq.n == 2u);                   /* the small call after the big one is kept for the flip again */
    gv_rewrite(1, dcbs + 302, szs + 302, NULL, NULL, od, os, oc, ocs, 1);
    gv_frame_end();
    printf("G3 big call then small call: small kept for the flip, scan entries %u draws %u\n", g_scan.entries, g_scan.draws);
    ASSERT(g_scan_state == 2 && g_scan.entries == 303u && g_scan.draws == 303u);
}
int main(void) {
    ASSERT(sceKernelMapFlexibleMemory(&g_arena, 16u << 20, 0x33, 0) == 0);
    g_ab = (uint8_t *)g_arena;
    scan_call(40, 3, "G-SAME");          /* <= 64 entries: the path before betafix */
    scan_call(64, 3, "G-SAME");
    scan_call(80, 3, "G-BIG");           /* > 64: walked now */
    ASSERT(g_scan_state == 2 && g_scan.entries == 80u && g_scan.draws == 240u);
    scan_call(300, 1, "G-BIG");          /* > PM4_DEFER_MAX (96): walked at the call */
    ASSERT(g_scan_state == 2 && g_scan.entries == 300u && g_scan.draws == 300u);
    printf("G1 calls of 80 and 300 entries walked by the scan (were invisible)\n");
    big_then_small();
    return 0;
}
"""


def main() -> None:
    body = ts.TEST_BODY[:ts.TEST_BODY.index("int main(void)")]
    out = ROOT / "build" / "tests" / "betafix_g"
    out.mkdir(parents=True, exist_ok=True)
    (out / "Common.h").write_text(ts.COMMON_H, encoding="utf-8")
    drv = out / "g_drv.c"
    drv.write_text(ts.PREAMBLE + "\n" + body + G_MAIN, encoding="utf-8")
    mode, cc, lli = ts.find_toolchain()
    src = ROOT / "classic" / "source"
    bc = out / "g_drv.bc"
    subprocess.run([cc, "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w", "-DGV_FIT=1", "-I", str(out),
                    "-I", str(src), "-I", str(ROOT / "overlay"), "-emit-llvm", "-c", str(drv), "-o", str(bc)], check=True)
    r = subprocess.run([lli, "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print("\n".join(ln for ln in r.stdout.splitlines() if ln.startswith(("G-", "G1", "G3"))))
    if r.returncode != 0:
        print(r.stderr[-2000:])
        raise SystemExit("test_betafix_g: FAILED")
    gv = (src / "gv.c").read_text(encoding="utf-8")
    big = gv[gv.index("static uint32_t gv_big_call("):gv.index("uint32_t gv_rewrite(")]
    assert "wrote[" not in big and "entry_cs" not in big and "prepend" not in big and "R.mode == PM4_FULL" in big
    assert "if (count > PM4_MAX_ENTRY) return gv_big_call(" in gv
    print("G2 static: big calls walked only on scan frames without tracking, never rewritten")
    print("test_betafix_g: OK")


if __name__ == "__main__":
    main()
