#!/usr/bin/env python3
"""late60_flip_step (main.c, the late canvas set-up on the game's flip thread) EXECUTED on the host against stubs.

The real functions are taken from main.c: late60_flip_step, late60_strike_path / _read / _write / _clear and
late60_note_good_fg_frame. Stubbed: the kernel file calls (a one-directory fake file system), NP_HOLD (netpool hold),
np_loader_gone, gv_scan_only_stop, ladder_enter_scan_only, vout_fg_ctx_init (the frame-120 set-up: it can succeed,
fail an allocation, fail RegisterBuffers, or refuse because the game went back to 60 fps) and mbufs_ready.

S1 success: io gate taken -> strike written -> scan-only stopped -> set-up; strike kept until 600 good FG frames, then
   removed; io gate released; nothing runs without a request.
S2 allocation fails in the set-up (inject != 8): strike removed at once (no strike for a clean refusal), not active.
S3 RegisterBuffers fails (mid buffers not ready): the same.
S4 the game leaves 30 fps while the set-up waits for the pool (NP hold): the next step runs the set-up, which refuses
   (60 fps), strike removed; no second scan-only stop, the strike is not written twice.
S5 the strike file cannot be written: nothing is touched (no scan-only stop, no set-up), io gate released.
S6 frames during hibernation or a canvas fault do not count towards the 600 good frames.
"""
import json
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")


def fn(name: str) -> str:
    m = re.search(r"^static [^\n]*\b" + re.escape(name) + r"\([^\n]*\)\n\{", MAIN_C, re.M)
    assert m, f"main.c: no function {name}"
    end = MAIN_C.index("\n}\n", m.start())
    return MAIN_C[m.start():end + 3]


def define(name: str) -> str:
    m = re.search(r"^#define " + name + r"\s+(\S+)", MAIN_C, re.M)
    assert m, name
    return f"#define {name} {m.group(1)}\n"


PRELUDE = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define VCFG_NETPOOL 1
#define CV_WINDOW 1
#define LOG_DIR "/data/bb_probe"
#define __attribute__(x)
static char g_title_id[16] = "CUSA00001";
static char g_inert_reason[32];
static volatile int g_detected_60fps, g_mem_hibernating, g_late60_done, g_late60_req, g_late60_active, g_late60_np_hold,
    g_late60_in_own, g_late60_strike_armed;
static volatile uint32_t g_io_gate, g_late60_fg_good, g_vout_fg_inited;
static int g_safe_done, g_ladder_native60, g_np_deferred, g_inject_on, g_canvas_mode = 1, cv_fault, g_late60_flag = 2;
static uint32_t g_last_disk_hash;
/* call log: G gate taken, W strike written, X scan-only stopped, V set-up, U strike removed, E scan-only entered */
static char seq[64]; static int nseq;
static void ev(char c) { if (nseq < 63) seq[nseq++] = c; seq[nseq] = 0; }
static void STAGE(const char *f, ...) { (void)f; }
/* fake file system: one strike file */
static int strike_on, fail_open, fail_write, gate_seen;
static int sceKernelOpen(const char *p, int fl, int mode) {
    (void)mode; if (!strstr(p, ".strike")) return -1;
    if (fl == 0) return strike_on ? 3 : -1;
    if (fail_open) return -1;
    gate_seen = g_io_gate; strike_on = 1; ev('W'); return 3;
}
static long sceKernelWrite(int fd, const void *b, size_t n) { (void)fd; (void)b; return fail_write ? -1 : (long)n; }
static int sceKernelClose(int fd) { (void)fd; return 0; }
static int sceKernelUnlink(const char *p) { if (strstr(p, ".strike") && strike_on) { strike_on = 0; ev('U'); } return 0; }
static void sceKernelUsleep(int us) { (void)us; ASSERT(!"io gate held by someone else"); }
/* netpool hold */
static int hold_left, loader_gone;
static int np_hold_stub(void) { return hold_left > 0 ? (hold_left--, 1) : 0; }
#define NP_HOLD() np_hold_stub()
static int np_loader_gone(void) { return loader_gone; }
static void *alloc_gv_dm(size_t len, size_t align, int type) { (void)len; (void)align; (void)type; return 0; }
static int scan_only_on = 1;
static void gv_scan_only_stop(void *(*a)(size_t, size_t, int)) { (void)a; ASSERT(scan_only_on); scan_only_on = 0; ev('X'); }
static void ladder_enter_scan_only(void) { scan_only_on = 1; ev('E'); }
/* the frame-120 set-up: 0 ok, 1 allocation fails, 2 RegisterBuffers fails; refuses on 60 fps */
static int setup_mode, mbufs_ok;
static int mbufs_ready(uint32_t h) { (void)h; return mbufs_ok; }
static void vout_fg_ctx_init(uint32_t h, int from_vout) {
    (void)h; (void)from_vout; ev('V');
    ASSERT(g_io_gate == 1u && g_late60_active == 1 && g_late60_strike_armed == 1);
    if (g_detected_60fps || setup_mode == 1) { g_inject_on = 0; mbufs_ok = 0; ladder_enter_scan_only(); return; }
    g_inject_on = 8; mbufs_ok = setup_mode != 2;
    if (setup_mode == 2) { g_inject_on = 0; ladder_enter_scan_only(); }
}
"""

MAIN = r"""
static void reset(int mode) {
    nseq = 0; seq[0] = 0; strike_on = fail_open = fail_write = gate_seen = 0; hold_left = 0; loader_gone = 0;
    scan_only_on = 1; setup_mode = mode; mbufs_ok = 0; g_inject_on = 0; g_detected_60fps = 0; g_io_gate = 0;
    g_late60_done = 1; g_late60_req = 1; g_late60_active = 0; g_late60_np_hold = 0; g_late60_in_own = 0;
    g_late60_strike_armed = 0; g_late60_fg_good = 0; g_np_deferred = 0; cv_fault = 0; g_mem_hibernating = 0;
    g_ladder_native60 = 1; g_safe_done = 1;
}
int main(void)
{
    /* S0: no request, nothing */
    reset(0); g_late60_req = 0; late60_flip_step(1, 0); ASSERT(nseq == 0 && g_io_gate == 0u);
    /* S1 */
    reset(0); late60_flip_step(1, 0);
    ASSERT(!strcmp(seq, "WXV") && gate_seen == 1);
    ASSERT(g_io_gate == 0u && g_late60_in_own == 0 && g_late60_req == 0 && g_late60_active == 0);
    ASSERT(strike_on && g_late60_strike_armed && g_inject_on == 8 && !g_detected_60fps && g_ladder_native60 == 0);
    for (int i = 0; i < 599; i++) late60_note_good_fg_frame();
    ASSERT(strike_on);
    late60_note_good_fg_frame();
    ASSERT(!strike_on && !g_late60_strike_armed && !strcmp(seq, "WXVU"));
    late60_flip_step(1, 0); ASSERT(!strcmp(seq, "WXVU"));   /* single shot: no request, nothing more */
    printf("S1 success: gate -> strike -> scan-only stop -> set-up; strike removed after 600 good FG frames: %s\n", seq);
    /* S2 */
    reset(1); late60_flip_step(1, 0);
    ASSERT(!strcmp(seq, "WXVEU") && !strike_on && !g_late60_strike_armed && g_late60_active == 0 && g_io_gate == 0u && scan_only_on);
    printf("S2 allocation fails: strike removed at once, back to scan-only: %s\n", seq);
    /* S3 */
    reset(2); late60_flip_step(1, 0);
    ASSERT(!strcmp(seq, "WXVEU") && !strike_on && g_late60_active == 0 && g_io_gate == 0u && scan_only_on);
    printf("S3 RegisterBuffers fails: the same: %s\n", seq);
    /* S4: the set-up waits for the pool; meanwhile the game goes back to 60 (tick sets g_detected_60fps) */
    reset(0); hold_left = 2;
    late60_flip_step(1, 0);
    ASSERT(!strcmp(seq, "WX") || !strcmp(seq, "X"));
    ASSERT(g_late60_np_hold == 1 && g_np_deferred == 1 && g_late60_active == 1 && g_io_gate == 0u);
    late60_flip_step(1, 0);                  /* still holding: nothing */
    int n_hold = nseq;
    g_detected_60fps = 1;                    /* tick: late60_active && class 60 */
    late60_flip_step(1, 0);                  /* the hold ends: the set-up runs and refuses */
    ASSERT(nseq > n_hold && strchr(seq, 'V') && !strike_on && g_late60_active == 0 && g_late60_np_hold == 0 && scan_only_on);
    { int w = 0; for (int i = 0; seq[i]; i++) w += seq[i] == 'W'; ASSERT(w == 1); }
    { int x = 0; for (int i = 0; seq[i]; i++) x += seq[i] == 'X'; ASSERT(x == 1); }
    printf("S4 game back to 60 during the pool wait: set-up refuses, strike removed, one strike write, one stop: %s\n", seq);
    /* S4b: the pool helper is unreachable (betafix2 C): no wait at all */
    reset(0); hold_left = 5; loader_gone = 1; late60_flip_step(1, 0);
    ASSERT(!strcmp(seq, "WXV") && g_late60_np_hold == 0);
    printf("S4b pool helper unreachable: no hold, set-up at once: %s\n", seq);
    /* S5 */
    reset(0); fail_open = 1; late60_flip_step(1, 0);
    ASSERT(nseq == 0 && scan_only_on && g_late60_active == 0 && g_io_gate == 0u && g_late60_in_own == 0);
    reset(0); fail_write = 1; late60_flip_step(1, 0);
    ASSERT(!strcmp(seq, "WU") && scan_only_on && g_late60_active == 0 && g_io_gate == 0u);
    printf("S5 strike not writable: nothing touched, scan-only goes on: %s\n", seq);
    /* S6 */
    reset(0); late60_flip_step(1, 0);
    g_mem_hibernating = 1; for (int i = 0; i < 700; i++) late60_note_good_fg_frame();
    g_mem_hibernating = 0; cv_fault = 1; for (int i = 0; i < 700; i++) late60_note_good_fg_frame();
    ASSERT(strike_on && g_late60_fg_good == 0u);
    cv_fault = 0; for (int i = 0; i < 600; i++) late60_note_good_fg_frame();
    ASSERT(!strike_on);
    printf("S6 hibernation / canvas fault frames do not count; 600 good ones remove the strike\n");
    printf("late60_step: all passed\n");
    return 0;
}
"""


def main() -> None:
    body = "".join(define(n) for n in ("LATE60_GOOD_FG_FRAMES",))
    for name in ("late60_strike_path", "late60_strike_read", "late60_strike_write", "late60_strike_clear",
                 "late60_flip_step", "late60_note_good_fg_frame"):
        body += fn(name) + "\n"
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    out = pathlib.Path(tempfile.mkdtemp(prefix="late60_step_"))
    src = out / "t.c"
    src.write_text(PRELUDE + body + MAIN, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    bc = out / "t.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-w", "-fno-builtin",
                    "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    print(r.stdout.decode("utf-8", "replace"), end="")
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[-3000:])
        raise SystemExit(f"test_late60_step: exit {r.returncode}")
    print("test_late60_step: OK")


if __name__ == "__main__":
    main()
