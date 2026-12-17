#!/usr/bin/env python3
"""Canvas stops are visible in the log (review item 7 of CODE_REVIEW, 6b3fe7b).

Runs the real canvas_live.h (canvas_build, canvas_harvest, canvas_submit_error) with the mock GPU of
test_canvas_runtime.py (same stubs, the log is recorded) and checks:
 1. scanout format / size / pitch change after activation (HDR on, other mode): the canvas keeps returning 0 as before,
    one log line per episode, again at most every 30 s while it lasts, and one line when the canvas runs again;
 2. frames skipped because the previous canvas frame is still on the GPU are counted in the PASSES line
    (gpu_busy_skips); a canvas frame that does not finish for 90 frames is logged once;
 3. a submit failure no longer stops the canvas for good when it is safe to retry: the failed frame finished on the
    GPU (its label arrived), after a pause (2, 4, 8 s), at most 3 times per session; a failed frame that never finishes,
    or a 4th failure, stops it for the session with one log line.
"""
import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
RT = (ROOT / "tools" / "tests" / "test_canvas_runtime.py").read_text(encoding="utf-8")
MAIN = (SRC / "main.c").read_text(encoding="utf-8")
DESC = (SRC / "fg8_table.h").read_text(encoding="utf-8")


def macro(name: str) -> str:
    lines = MAIN.splitlines()
    i = next(i for i, line in enumerate(lines) if line.startswith("#define " + name + "("))
    out = [lines[i]]
    while out[-1].endswith("\\"):
        i += 1
        out.append(lines[i])
    return "\n".join(out) + "\n"


PRE = RT[RT.index("pre=r'''") + len("pre=r'''"):RT.index("\n'''\n    checks=r'''")]
LG_STUB = "static void lg(const char *msg,...) {(void)msg;}"
assert LG_STUB in PRE
PRE = PRE.replace(LG_STUB, r"""
extern char *strstr(const char *, const char *);
static const char *lg_fmt[8192]; static unsigned lg_n;
static void lg(const char *msg,...) { if (lg_n < 8192u) lg_fmt[lg_n++] = msg; }
static unsigned lg_count(const char *needle) {
    unsigned n = 0;
    for (unsigned i = 0; i < lg_n; i++) n += strstr(lg_fmt[i], needle) != 0;
    return n;
}""")

CHECKS = r"""
#include "canvas_live.h"
/* main.c's cv_pool_need (canvas lite), as in the checks of test_canvas_runtime.py */
static size_t cv_pool_need(void) { return g_cv_lite == 1 ? CV_LITE_POOL_HIST : g_cv_lite == 2 ? CV_LITE_POOL_RING : CV_POOL_BYTES; }
#define CHECK(x) do { if (!(x)) { printf("cvfix canvas check line %d failed: %s\n", __LINE__, #x); return __LINE__; } } while (0)
static uint32_t tail[64], *dcb;
static const uint64_t B = 0x123400000ull, MID = 0x125000000ull;
static uint32_t seq = 1;
static uint32_t build(uint32_t pitch) {
    simulated_us += 33333u;
    return canvas_build(&dcb, B, MID, pitch, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
}
/* the GPU finished canvas frame s: increasing timestamps (GPU ticks) and the label */
static void fin(uint32_t s) {
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    uint64_t base = 1000000ull * s;
    for (unsigned i = 0; i <= CV_COUNT; i++) t[i] = base + 100u * i;
    t[CV_COUNT + 1u] = t[CV_WAIT_PASS] + 10u;
    *(float *)(g_work + CV_RESET_OFFSET) = 0.f;
    *cv_label = s;
}
static int frame_ok(void) { uint32_t n = build(1920); if (n) { fin(seq); } seq++; return n != 0; }
int main(void) {
    tail[0] = PKT3(0x10, 63, 0);
    CHECK(frame_ok());
    CHECK(frame_ok());

    /* 1. HDR switch after activation: dfmt 9 */
    g_t_dfmt = 9u;
    for (int i = 0; i < 10; i++) { CHECK(!build(1920)); seq++; }
    printf("dfmt 9 for 10 frames: %u log lines\n", lg_count("CANVAS: native frames since"));
    CHECK(lg_count("CANVAS: native frames since") == 1u);
    simulated_us += 31000000u;
    CHECK(!build(1920)); seq++;
    CHECK(lg_count("CANVAS: native frames since") == 2u);
    g_t_dfmt = 10u;
    CHECK(frame_ok());
    CHECK(lg_count("CANVAS: running again") == 1u);
    CHECK(!build(1792)); seq++;                               /* pitch change: a new episode */
    CHECK(!build(1792)); seq++;
    CHECK(lg_count("CANVAS: native frames since") == 3u);
    CHECK(frame_ok());
    CHECK(lg_count("CANVAS: running again") == 2u);

    /* 2. GPU busy skips in the PASSES line */
    unsigned passes0 = lg_count("PASSES ms: mode ");
    for (int i = 0; i < 200 && lg_count("PASSES ms: mode ") == passes0; i++) {
        CHECK(build(1920));
        uint32_t s = seq++;
        if (i % 3 == 0) { CHECK(!build(1920)); seq++; }       /* previous canvas frame still on the GPU */
        fin(s);
    }
    printf("PASSES lines %u, with gpu_busy_skips %u\n", lg_count("PASSES ms: mode ") - passes0, lg_count("gpu_busy_skips"));
    CHECK(lg_count("PASSES ms: mode ") > passes0);
    CHECK(lg_count("gpu_busy_skips") >= 1u);
    CHECK(build(1920));                                       /* a canvas frame that does not finish */
    uint32_t stuck = seq++;
    for (int i = 0; i < 120; i++) { CHECK(!build(1920)); seq++; }
    CHECK(lg_count("still on the GPU") == 1u);
    fin(stuck);
    CHECK(frame_ok());

    /* 3a. submit failure, the failed frame never finishes: native for the session */
    CHECK(build(1920));
    seq++;
    canvas_submit_error((int32_t)0x80020001);
    CHECK(cv_fault);
    simulated_us += 5000000u;
    CHECK(!build(1920)); seq++;
    simulated_us += 100000000u;
    CHECK(!build(1920)); seq++;
    printf("submit failure, frame never finished: %u give-up lines\n", lg_count("no retry after the submit failure"));
    CHECK(lg_count("no retry after the submit failure") == 1u && lg_count("CANVAS: retry") == 0u);
    fin(cv_pending_seq);                                      /* test only: start over */
    cv_fault = 0;
    CHECK(frame_ok());

    /* 3b. submit failure, the frame finished: retry after 2, 4, 8 s, at most 3 times */
    for (unsigned k = 0; k < 4u; k++) {
        CHECK(build(1920));
        uint32_t s = seq++;
        canvas_submit_error((int32_t)0x80020001);
        fin(s);
        CHECK(!build(1920)); seq++;                           /* no retry before the pause */
        simulated_us += (2000000u << k) + 100000u;
        uint32_t n = build(1920);
        printf("submit failure %u, frame finished: %s\n", k + 1u, n ? "retried" : "native");
        if (k < 3u) { CHECK(n); fin(seq); }
        else CHECK(!n);
        seq++;
    }
    CHECK(lg_count("CANVAS: retry") == 3u && lg_count("no retry after the submit failure") == 2u);
    simulated_us += 600000000u;
    CHECK(!build(1920));
    printf("cvfix canvas (item 7): all checks passed\n");
    return 0;
}
"""


def main() -> None:
    code = macro("PKT3") + PRE + DESC[DESC.index("static inline void make_t_ex"):DESC.index("static inline void fill_pcopy8_table")]
    code += macro("PASS_BARRIER") + macro("SET_PASS") + CHECKS
    out = ROOT / "build" / "tests" / "cvfix"
    out.mkdir(parents=True, exist_ok=True)
    src = out / "cvfix_canvas.c"
    src.write_text(code, encoding="utf-8")
    llvm = pathlib.Path(json.loads((ROOT / "config.json").read_text())["llvm_bin"])
    bc = out / "cvfix_canvas.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-I", str(SRC),
                    "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)


if __name__ == "__main__":
    main()
