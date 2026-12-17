#!/usr/bin/env python3
"""#84 PROPATH + gv: a Pro canvas launch moved to classic 2.36 at RegisterBuffers gets the classic gv arming.

CUSA00557 (Pro, FG PATH AUTO, 3200x1800, force_fg = 1) crashed on flip 121 in gv_emit_eof (fault 0x59520): plugin_load
armed gv for the canvas (gv_probe_load: probe mode, GVO memory only at the first dump), pro_res_classic_now moved the
launch to classic, gv_start's probe branch set g_live with g_gvo NULL and the classic pass (build_dcb_flow8) wrote
GVO(GVO_TS + slot * 32) = NULL + 0x59500 + 0x20.

Compiled on the host against the real gv.c:
1. mechanism: probe arming + gv_start + gv_set_shaders leaves g_live = 1 with g_gvo NULL (why the classic pass faults).
2. fix: gv_canvas_disarm drops the probe / cam_cb arming, gv_load arms classic; gv_live implies GVO memory, and
   gv_emit_eof with a begun frame writes only into GVO memory (letters off: nothing; GVL_ON: the allocated GVO).
   gv_canvas_disarm refuses after gv_start and in scan-only.
3. static: pro_res_classic_now calls gv_canvas_disarm, then gv_load(alloc_gv_dm) under the boot's mode-8 rule;
   plugin_load records that rule.
"""
import pathlib
import re
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from test_late60 import extract_fn, run_c  # noqa: E402

TITLE = "CUSA00557"

STUBS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>

#define ASSERT(c) do { if (!(c)) { fprintf(stderr, "ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)

typedef struct { void *unk01; void *unk02; uint64_t offset; int32_t prot; int32_t unk04; unsigned isFlexibleMemory : 1; unsigned isDirectMemory : 1; unsigned isStack : 1; unsigned isPooledMemory : 1; unsigned isCommitted : 1; char name[32]; } OrbisKernelVirtualQueryInfo;
typedef struct { uint32_t mode; } OrbisKernelStat;
struct proc_info { char titleid[16]; char version[8]; };

static uint64_t g_now_us = 1000000ull;
static char g_cur_title[16] = "@TITLE@";
static size_t g_alloc_bytes = 0;

static int sys_sdk_proc_info(struct proc_info *pi) {
    memset(pi, 0, sizeof(*pi));
    snprintf(pi->titleid, sizeof(pi->titleid), "%s", g_cur_title);
    snprintf(pi->version, sizeof(pi->version), "01.00");
    return 0;
}
static uint64_t sceKernelGetProcessTime(void) { return g_now_us; }
static int sceKernelIsNeoMode(void) { return 1; }
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *out) { *out = 0x4000000u; return 0; }
static int sceKernelMapFlexibleMemory(void **addr, size_t len, int prot, int flags) {
    (void)prot; (void)flags;
    *addr = calloc(1, len);
    return *addr ? 0 : -1;
}
static int sceKernelMunmap(void *addr, size_t len) { (void)len; free(addr); return 0; }
static long sceKernelWrite(int fd, const void *b, size_t n) { (void)fd; (void)b; return (long)n; }
static int sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {
    (void)flags; (void)infoSize;
    uintptr_t a = (uintptr_t)addr;
    if (a < 0x100000u) return -1;
    memset(info, 0, sizeof(*info));
    info->unk01 = (void *)(a & ~(uintptr_t)0xFFFu);
    info->unk02 = (void *)((a & ~(uintptr_t)0xFFFu) + 0x100000u);
    info->unk04 = 0x13;
    info->isCommitted = 1;
    return 0;
}
static int sceKernelQueryMemoryProtection(void *addr, void **start, void **end, int32_t *prot) {
    uintptr_t a = (uintptr_t)addr;
    if (a < 0x100000u) return -1;
    *start = (void *)(a & ~(uintptr_t)0xFFFu);
    *end = (void *)((a & ~(uintptr_t)0xFFFu) + 0x100000u);
    *prot = 0x13;
    return 0;
}
static int sceKernelOpen(const char *p, int flags, int mode) {
    (void)flags; (void)mode;
    if (strstr(p, "param.sfo")) return -1;
    return open(p, O_RDONLY);
}
static long sceKernelRead(int fd, void *b, size_t n) { return (long)read(fd, b, n); }
static int sceKernelClose(int fd) { return close(fd); }
static int sceKernelUnlink(const char *p) { remove(p); return 0; }
static int sceKernelMkdir(const char *p, int m) { (void)p; (void)m; return 0; }
static int sceKernelStat(const char *p, OrbisKernelStat *st) {
    FILE *f = fopen(p, "rb");
    if (!f) return -1;
    fclose(f);
    if (st) st->mode = 1;
    return 0;
}
static int sceSystemServiceGetAppIdOfBigApp(void) { return 1; }
static int sceApplicationGetAppPackageInfoForCoredump(int app, char *tid, size_t tsz, char *ver, size_t vsz, void *u) {
    (void)app; (void)u;
    snprintf(tid, tsz, "%s", g_cur_title);
    snprintf(ver, vsz, "01.00");
    return 0;
}
static void klog(const char *fmt, ...) { (void)fmt; }
void lg(const char *fmt, ...) { (void)fmt; }
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)k; (void)a; (void)b; }
void vn_event_s(uint32_t k, const char *s) { (void)k; (void)s; }
void slog_printf(const char *fmt, ...) { (void)fmt; }
int  slog_enabled(void) { return 0; }
volatile int g_gv_cal_winner = -1, g_gv_cal_locked = 0;

#include "pm4scan.c"
#include "gvcal.c"
#include "gvwide.c"
#include "camcb.c"
#define PROF_HOST 1
#include "profile.c"
#include "profile_pairs.c"
void prof_host_mid(void) {}
uint64_t prof_now(void) { return g_now_us; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; return -1; }
int prof_write(int fd, const void *p, size_t n) { (void)fd; (void)p; return (int)n; }
void prof_close(int fd) { (void)fd; }

static void *host_gv_alloc(size_t len, size_t align, int type) {
    (void)align; (void)type;
    g_alloc_bytes += len;
    return calloc(1, len);
}

#define prof_write gv_prof_write_ini
#include "@GV_INC@"

static uint8_t fake_gpu[0x80000];
static uint32_t dcb[4096];

static void write_flag(const char *name, const char *text) {
    char p[512];
    snprintf(p, sizeof(p), GV_DIR "/%s", name);
    FILE *f = fopen(p, "wb");
    ASSERT(f != NULL);
    fputs(text, f);
    fclose(f);
}

/* plugin_load's canvas arming (main.c: m == 8 && g_canvas_mode), as on the CUSA00557 console (mv_fg, gv_scan, cam_cb) */
static void canvas_boot(void) {
    write_flag("mv_fg", "@TITLE@ mv=08c2610000\n");
    write_flag("depth_fg", "@TITLE@\n");
    write_flag("gv_scan", "*\n");
    write_flag("cam_cb", "*\n");
    uint64_t disp[2] = { 0x20000000ull, 0x20800000ull };
    gv_set_display(disp, 2, 3200, 1800);
    gv_probe_load(host_gv_alloc);
    gv_cam_load(host_gv_alloc);
    gv_cam_mv_load();
    gv_egomo_load(host_gv_alloc);
    ASSERT(g_probe == 1 && g_armed == 1 && g_gvo == NULL && g_alloc_bytes == 0);
}

/* frame 120 (gv_start) + gpu_init (gv_set_shaders), then the classic pass's end-of-frame emit with a begun frame */
static void frame120_and_emit(void) {
    gv_start(1);
    gv_set_shaders(fake_gpu, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    ASSERT(g_started == 1);
    R.begun = 1;
}
"""

MECHANISM = r"""
int main(void) {
    canvas_boot();
    frame120_and_emit();
    /* the classic pass would now emit into GVO(GVO_TS + slot * 32) */
    ASSERT(g_live == 1 && g_gvo == NULL);
    ASSERT((uintptr_t)GVO(GVO_TS + 1u * 32u) == 0x59520u);
    /* gv_emit_eof must not touch GVO memory when g_gvo is NULL: returns p unchanged (was the CUSA00557 fault 0x59520) */
    ASSERT(gv_emit_eof(dcb, 1u, 1u) == dcb);
    printf("MECH_OK\n");
    return 0;
}
"""

FIXED = r"""
static void check_emit(void) {
    ASSERT(!g_live || g_gvo != NULL);
    uint32_t *p = gv_emit_eof(dcb, 1u, 1u);
    ASSERT(p >= dcb && p < dcb + 4096);
}

int main(void) {
    /* A: letters off (the CUSA00557 classic: no 'v'): no live gv, the emit returns untouched */
    canvas_boot();
    ASSERT(g_camcb == 1);
    ASSERT(gv_canvas_disarm() == 1);
    ASSERT(g_probe == 0 && g_armed == 0 && g_live == 0 && g_camcb == 0 && g_cammv == 0 && g_mvfg == 0 && g_zfg == 0);
    ASSERT(gv_canvas_disarm() == 0);   /* nothing armed: a no-op */
    ASSERT(gv_load(host_gv_alloc) == 1 && g_armed == 1 && g_probe == 0);
    frame120_and_emit();
    ASSERT(g_live == 0);
    check_emit();
    ASSERT(gv_canvas_disarm() == 0 && g_started == 1);   /* after gv_start: refused */

    /* B: GVL_ON: classic arming takes GVO memory before g_live, the emit writes into it */
    g_started = 0; g_live = 0; g_armed = 0; R.begun = 0;
    canvas_boot();
    ASSERT(gv_canvas_disarm() == 1);
    ASSERT(gv_load(host_gv_alloc) == 1);
    gv_set_letters(GVL_ON);
    frame120_and_emit();
    ASSERT(g_live == 1 && g_gvo != NULL && g_alloc_bytes > 0);
    check_emit();
    ASSERT(*(volatile uint64_t *)GVO(GVO_TS + 1u * 32u) == 0u);   /* the EOP target is GVO memory (the GPU writes it) */

    /* C: scan-only owns the probe state: refused */
    gv_set_letters(0);
    g_started = 0; g_live = 0;
    gv_scan_only_start();
    ASSERT(gv_scan_only_on() == 1 && gv_canvas_disarm() == 0);

    printf("FIXED_OK\n");
    return 0;
}
"""


def gv_harness(root: pathlib.Path, tmpdir: pathlib.Path, body: str, name: str) -> str:
    gv_dir = tmpdir / f"{name}_data" / "bb_probe"
    (gv_dir / "profiles").mkdir(parents=True, exist_ok=True)
    gv_c = (root / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    gv_mod = gv_c.replace('#include <Common.h>', '// host test')
    gv_mod = gv_mod.replace('#define GV_DIR      "/data/bb_probe"', f'#define GV_DIR      "{gv_dir.as_posix()}"')
    assert gv_mod.count(gv_dir.as_posix()) == 1, "GV_DIR define not found in gv.c"
    gv_p = tmpdir / f"{name}_gv.inc"
    gv_p.write_text(gv_mod, encoding="utf-8")
    src = STUBS.replace("@TITLE@", TITLE).replace("@GV_INC@", gv_p.as_posix()) + body
    return run_c(root, tmpdir, name, src)


def test_1_mechanism(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    assert "MECH_OK" in gv_harness(root, tmpdir, MECHANISM, "pro_res_gv_mech")


def test_2_disarm_then_classic(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    gv_h = (root / "classic" / "source" / "gv.h").read_text(encoding="utf-8")
    assert re.search(r"^int\s+gv_canvas_disarm\(void\);", gv_h, re.M), "gv.h: gv_canvas_disarm missing"
    assert "FIXED_OK" in gv_harness(root, tmpdir, FIXED, "pro_res_gv_fixed")


def test_3_static_main(root: pathlib.Path) -> None:
    main_c = (root / "classic" / "source" / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
    fn = extract_fn(main_c, r"^static void pro_res_classic_now\(uint32_t fmt\)")
    d = fn.find("gv_canvas_disarm();")
    lo = fn.find("if (g_gv_boot_m8 && !g_pro_cls_off) gv_load(alloc_gv_dm);")
    assert d > 0, "pro_res_classic_now: gv_canvas_disarm() missing"
    assert lo > d, "pro_res_classic_now: gv_load(alloc_gv_dm) under the boot's mode-8 rule missing after the disarm"
    assert fn.find("g_pro_cls_off = 2;") < lo, "the classic arming must follow the strike decision (g_pro_cls_off)"
    boot = main_c.find("g_gv_boot_m8 = m == 8 && !g_bench_enabled;")
    canvas_arm = main_c.find("gv_probe_load(alloc_gv_dm);")
    assert 0 < boot < canvas_arm, "plugin_load: g_gv_boot_m8 not recorded before the canvas gv arming"


def main() -> None:
    test_3_static_main(ROOT)
    with tempfile.TemporaryDirectory(prefix="vcfg_pro_res_gv_") as td:
        tmpdir = pathlib.Path(td)
        test_1_mechanism(ROOT, tmpdir)
        test_2_disarm_then_classic(ROOT, tmpdir)
    print("test_pro_res_gv: all 3 suites passed")


if __name__ == "__main__":
    main()
