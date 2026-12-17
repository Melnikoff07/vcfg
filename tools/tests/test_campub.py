#!/usr/bin/env python3
"""CAMPUB: the camera path (CAMPROD + CAMCAP rounds 12 / 12b / 12c) in the public build, for titles without game vectors.

 A. camcb.c pure rules: cam_vec_mode (the tier's camvec mode of /data/bb_probe/camvec: no file = 1, '0' / 'off' = 0, the
    dev modes 2 / 3 / 5, a CUSA list = 1) and cam_pub_choose (when the IO thread sets the path up: decided default /
    forced, no strike, no other owner of the camera, cam_cb armed, not scan-only, the no-vector state, the scope).
 B. main.c's CAMPUB core, compiled as it is (vstrike_*, camvec_decide on late60's parser, the strike arm / drop / good-frame
    counter, camvec_scope_now on late60_scope_ok) + camvec_boot: absent -> default; '0' -> off; '1' / the title's CUSA /
    '2' -> forced; a list without the title -> off; a strike on the disk -> struck (off, nothing armed); 600 good FG frames
    remove the strike, hibernation / canvas-fault frames do not count; the scope: FG live on the canvas, base PS4 1920x1080
    SDR unless forced.
 C. camcap.h's CAMPUB block, compiled as it is (gv_campub_set, campub_io_tick, campub_lost) on stubs: a title WITH vectors
    never sets g_camrun, maps nothing, writes no strike; a no-vector title in scope: strike first, then the DirectMemory
    blocks, then g_camrun = 1, once; a refused strike or refused DirectMemory: g_camrun stays 0 (the strike removed when
    nothing was mapped); the session's trust loss: one line, one notice, once.
 D. vector titles byte-identical: the 2.36 tier session of test_c236tier (own flow, trusted game vectors, vectors lost and
    back) compiled with CV_CAMCAP 1 (the public build since CAMPUB) and the camera path not chosen (gv_camvec_allowed 0)
    gives the same canvas DCB words, canvas tables and log as without CV_CAMCAP (the public build before CAMPUB).
 E. wiring (read in the sources): CV_CAMCAP in every build, alloc_gv_dm_only handed to gv only through gv_campub_set,
    GV_SET_DM_ONLY still the dev arming at load, nothing of the path at plugin load in a public build, the CAMPROD gates
    unchanged (g_camrun && gvcam_no_vectors()), the vote's mailbox off .bss, the strike deleted by a new version.
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_cammv as T   # noqa: E402

SRC = T.SRC
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8").replace("\r\n", "\n")
CAMCAP_H = (SRC / "camcap.h").read_text(encoding="utf-8")


def between(src: str, a: str, b: str) -> str:
    i = src.index(a)
    return src[i:src.index(b, i)]


A_MAIN = r"""
#include "camcb.c"
int main(void)
{
    ASSERT(cam_vec_mode(NULL) == 1u && cam_vec_mode("1\n") == 1u && cam_vec_mode(" CUSA08519\n") == 1u);
    ASSERT(cam_vec_mode("on") == 1u && cam_vec_mode("*") == 1u && cam_vec_mode("") == 1u);
    ASSERT(cam_vec_mode("0") == 0u && cam_vec_mode("off\n") == 0u && cam_vec_mode(" 0 ") == 0u);
    ASSERT(cam_vec_mode("2") == 2u && cam_vec_mode("3\n") == 3u && cam_vec_mode("5 ") == 5u && cam_vec_mode("25") == 1u);
    /* decided, struck, owned, camcb, scan_only, novec, scope */
    ASSERT(cam_pub_choose(CAM_PUB_DEFAULT, 0, 0, 1, 0, 1, 1) && cam_pub_choose(CAM_PUB_FORCED, 0, 0, 1, 0, 1, 1));
    ASSERT(!cam_pub_choose(CAM_PUB_OFF, 0, 0, 1, 0, 1, 1));       /* the kill switch */
    ASSERT(!cam_pub_choose(CAM_PUB_DEFAULT, 1, 0, 1, 0, 1, 1));   /* a strike */
    ASSERT(!cam_pub_choose(CAM_PUB_DEFAULT, 0, 1, 1, 0, 1, 1));   /* camcap / cam_mv / the dev camprod_load own it */
    ASSERT(!cam_pub_choose(CAM_PUB_DEFAULT, 0, 0, 0, 0, 1, 1));   /* no camera search (cam_cb) */
    ASSERT(!cam_pub_choose(CAM_PUB_DEFAULT, 0, 0, 1, 1, 1, 1));   /* scan-only: FG never runs */
    ASSERT(!cam_pub_choose(CAM_PUB_DEFAULT, 0, 0, 1, 0, 0, 1));   /* game vectors (search on or trusted) */
    ASSERT(!cam_pub_choose(CAM_PUB_DEFAULT, 0, 0, 1, 0, 1, 0));   /* out of scope / FG not live */
    ASSERT(!cam_pub_choose(7, 0, 0, 1, 0, 1, 1));
    printf("A rules: camvec mode (no file 1, '0' off, dev 2/3/5, CUSA 1); the set-up only for default / forced, no strike, "
           "no other owner, cam_cb, not scan-only, no vectors, in scope\n");
    return 0;
}
"""

B_PRE = r"""
#include <string.h>
#include <stdio.h>
#define LOG_DIR "/data/bb_probe"
#define CV_WINDOW 1
static char g_title_id[16] = "CUSA08519";
static volatile int g_mem_hibernating = 0, cv_fault = 0;
static int g_canvas_mode = 1, g_is_neo = 0, g_fmt_supported = 1, g_live = 1;
static uint32_t g_bw = 1920u, g_bh = 1080u, g_t_dfmt = 10u, g_cv_scanout_fmt = 0u;
static struct { uint32_t format; } g_attr = { 0x80000000u };
static int stage_n = 0; static char stage_last[300];
#define STAGE(...) do { snprintf(stage_last, sizeof(stage_last), __VA_ARGS__); stage_n++; } while (0)
static int fg_live = 1;
static int fg_live_now(void) { return fg_live; }
/* a one-file disk */
static char disk_name[96]; static int disk_has = 0, disk_fail = 0, fd_open = 0;
static char disk_txt[256], strike_txt[64]; static int camvec_file = 0;
static int sceKernelOpen(const char *p, int flags, int mode)
{
    (void)mode;
    if (!strcmp(p, LOG_DIR "/camvec")) return camvec_file ? 50 : -1;
    if (flags & 0x200) { if (disk_fail) return -1; strcpy(disk_name, p); disk_has = 1; fd_open = 1; return 7; }
    return (disk_has && !strcmp(p, disk_name)) ? 7 : -1;
}
static long sceKernelRead(int fd, void *b, size_t n)
{
    const char *s = fd == 50 ? disk_txt : fd == 7 ? strike_txt : NULL;
    if (!s) return -1;
    size_t l = strlen(s); if (l > n) l = n; memcpy(b, s, l); return (long)l;
}
static long sceKernelWrite(int fd, const void *b, size_t n)
{ if (fd == 7) { size_t l = n < sizeof(strike_txt) - 1 ? n : sizeof(strike_txt) - 1; memcpy(strike_txt, b, l); strike_txt[l] = 0; } return (long)n; }
static void put_strike(const char *s) { strcpy(disk_name, "/data/bb_probe/camvec-CUSA08519.strike"); disk_has = 1; strcpy(strike_txt, s); }
static int sceKernelClose(int fd) { (void)fd; fd_open = 0; return 0; }
static int sceKernelUnlink(const char *p) { if (disk_has && !strcmp(p, disk_name)) disk_has = 0; return 0; }
static int pub_got = -9, struck_got = -9; static void *dm_got; static int (*scope_got)(int); static int (*arm_got)(void); static void (*drop_got)(void);
static void gv_campub_set(int d, int s, void *(*dm)(size_t, size_t, int), int (*sc)(int), int (*arm)(void), void (*drop)(void))
{ pub_got = d; struck_got = s; dm_got = (void *)dm; scope_got = sc; arm_got = arm; drop_got = drop; }
static void *alloc_gv_dm_only(size_t a, size_t b, int c) { (void)a; (void)b; (void)c; return 0; }
"""

B_MAIN = r"""
static void boot(const char *txt) { camvec_file = txt != NULL; if (txt) strcpy(disk_txt, txt); camvec_boot(); }
int main(void)
{
    /* the flag (late60's parser) */
    ASSERT(camvec_decide(NULL, g_title_id) == LATE60_DEFAULT && camvec_decide("0\n", g_title_id) == LATE60_OFF);
    ASSERT(camvec_decide("off", g_title_id) == LATE60_OFF && camvec_decide("1", g_title_id) == LATE60_FORCED);
    ASSERT(camvec_decide("CUSA08519\n", g_title_id) == LATE60_FORCED && camvec_decide("CUSA00001 CUSA00002", g_title_id) == LATE60_OFF);
    ASSERT(camvec_decide("2\n", g_title_id) == LATE60_FORCED && camvec_decide("5", g_title_id) == LATE60_FORCED);
    ASSERT(camvec_decide("", g_title_id) == LATE60_FORCED && camvec_decide("*", g_title_id) == LATE60_FORCED);
    /* plugin load */
    boot(NULL); ASSERT(pub_got == 2 && struck_got == 0 && dm_got == (void *)alloc_gv_dm_only && scope_got && arm_got && drop_got);
    ASSERT(!disk_has);                                   /* nothing written at load */
    boot("0\n"); ASSERT(pub_got == 0 && struck_got == 0);
    boot("CUSA08519"); ASSERT(pub_got == 1);
    boot("CUSA11111"); ASSERT(pub_got == 0);
    /* the strike: armed by gv before the set-up (count 1), read at the next load */
    boot(NULL);
    ASSERT(arm_got() == 1 && disk_has && !strcmp(disk_name, "/data/bb_probe/camvec-CUSA08519.strike") && g_camvec_strike_armed);
    ASSERT(!strcmp(strike_txt, "camvec 1\n"));
    /* CAMPUB2: one leftover (a quick quit or a crash) -> the next session tries again and writes 2 */
    g_camvec_strike_armed = 0;
    boot(NULL); ASSERT(pub_got == 2 && struck_got == 0 && g_camvec_leftover == 1);
    ASSERT(arm_got() == 1 && !strcmp(strike_txt, "camvec 2\n") && strstr(stage_last, "(count 2)") && strstr(stage_last, "trying again"));
    /* a second leftover in a row -> off for the title / version */
    g_camvec_strike_armed = 0;
    boot(NULL); ASSERT(pub_got == 2 && struck_got == 1);
    boot("0"); ASSERT(pub_got == 0 && struck_got == 0);     /* (a kill switch does not even look) */
    /* an old-format / unknown strike text counts as 1 */
    const char *old[] = { "", "camvec\n", "late60\n", "x", "camvec 0\n" };
    for (int i = 0; i < 5; i++) { put_strike(old[i]); boot(NULL); ASSERT(struck_got == 0 && g_camvec_leftover == 1); }
    put_strike("camvec 7\n"); boot(NULL); ASSERT(struck_got == 1);
    ASSERT(vstrike_count("camvec 2\n") == 2 && vstrike_count("camvec 12") == 12 && vstrike_count("") == 1 && vstrike_count(NULL) == 1);
    /* a session without a leftover writes 1 again (the counter starts over once the file was removed) */
    disk_has = 0; boot(NULL); ASSERT(g_camvec_leftover == 0 && arm_got() == 1 && !strcmp(strike_txt, "camvec 1\n"));
    /* 600 good FG frames remove it; hibernation and canvas-fault frames do not count */
    g_mem_hibernating = 1; for (int i = 0; i < 700; i++) camvec_note_good_fg_frame();
    g_mem_hibernating = 0; cv_fault = 1; for (int i = 0; i < 700; i++) camvec_note_good_fg_frame();
    ASSERT(disk_has && g_camvec_fg_good == 0u);
    cv_fault = 0; for (int i = 0; i < 599; i++) camvec_note_good_fg_frame();
    ASSERT(disk_has);
    camvec_note_good_fg_frame();
    ASSERT(!disk_has && !g_camvec_strike_armed && strstr(stage_last, "600 good FG frames"));
    for (int i = 0; i < 700; i++) camvec_note_good_fg_frame();   /* not armed: nothing */
    /* a refused set-up drops it; a failed write refuses */
    ASSERT(arm_got() == 1 && disk_has); drop_got(); ASSERT(!disk_has && !g_camvec_strike_armed);
    disk_fail = 1; ASSERT(arm_got() == 0 && !disk_has && !g_camvec_strike_armed); disk_fail = 0;
    /* the scope: FG live on the canvas; base PS4 1920x1080 SDR unless forced */
    ASSERT(scope_got(0) && scope_got(1));
    g_is_neo = 1; ASSERT(!scope_got(0) && scope_got(1)); g_is_neo = 0;
    g_bw = 3840u; ASSERT(!scope_got(0) && scope_got(1)); g_bw = 1920u;
    g_t_dfmt = 9u; g_cv_scanout_fmt = 0x88740000u; ASSERT(!scope_got(0));   /* HDR10 PQ */
    g_cv_scanout_fmt = 0x88000000u; ASSERT(scope_got(0)); g_t_dfmt = 10u; g_cv_scanout_fmt = 0u;
    fg_live = 0; ASSERT(!scope_got(0) && !scope_got(1)); fg_live = 1;
    g_canvas_mode = 0; ASSERT(!scope_got(1)); g_canvas_mode = 1;
    printf("B main.c: flag absent -> default, '0' -> off, '1' / CUSA / '2' -> forced, list without the title -> off; "
           "strike written by gv before the set-up (count 1); one leftover -> tried again, count 2; two in a row -> off; "
           "old-format text = 1; removed after 600 good FG frames "
           "(hibernation / canvas faults do not count) or by a refused set-up; scope = FG live on the canvas + base PS4 "
           "1920x1080 SDR unless forced\n");
    return 0;
}
"""


def part_a() -> None:
    print(T.run_c("campub_a", T.PRE + A_MAIN), end="")


def part_b() -> None:
    core = between(MAIN_C, "/* CAMPUB core */", "/* end CAMPUB core */")
    boot = T.cut(MAIN_C, "static void camvec_boot(void)")
    l60 = (between(MAIN_C, "#define LATE60_OFF ", "#define LATE60_DEFAULT") +
           MAIN_C[MAIN_C.index("#define LATE60_DEFAULT"):].split("\n", 1)[0] + "\n" +
           "#define LATE60_GOOD_FG_FRAMES 600u\n" +
           T.cut(MAIN_C, "static int __attribute__((unused)) late60_scope_ok(") +
           T.cut(MAIN_C, "static int late60_ci_eq(") + T.cut(MAIN_C, "static int late60_title_match(") +
           T.cut(MAIN_C, "static int __attribute__((unused)) late60_decide("))
    assert "LATE60_GOOD_FG_FRAMES 600u" in MAIN_C
    print(T.run_c("campub_b", T.PRE + B_PRE + l60 + core + boot + B_MAIN), end="")


C_PRE = r"""
#include <string.h>
#include <stdio.h>
#include "camcb.c"
static char g_title[16] = "CUSA08519";
static int g_camrun = 0, g_camcap = 0, g_cammv = 0, g_camcb = 1, g_scan_only = 0, g_zfg = 0, g_zfg_cam = 0, novec = 0;
static int gvcam_no_vectors(void) { return novec; }
static void *(*g_gv_dm_only)(size_t, size_t, int) = NULL;
static void *g_camvec_blk = NULL;
typedef struct { int x; } camtrust_mb_t;
static camtrust_mb_t *volatile g_ctm = NULL;
static int prealloc_n = 0, dm_ok = 1, arm_ok = 1, arm_n = 0, drop_n = 0, scope_ok = 1, vn_n = 0, say_n = 0;
static char said[400];
static camtrust_mb_t mb; static char blk[16];
static void camprod_prealloc(void) { prealloc_n++; if (dm_ok && g_gv_dm_only) { g_camvec_blk = blk; g_ctm = &mb; } }
static void gvcam_say(const char *s) { strncpy(said, s, sizeof(said) - 1); say_n++; }
static void klog(const char *f, ...) { (void)f; }
enum { VN_CAM_LOST = 27 };
static void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k == VN_CAM_LOST) vn_n++; }
static void *dm_fn(size_t a, size_t b, int c) { (void)a; (void)b; (void)c; return 0; }
static int arm_fn(void) { arm_n++; return arm_ok; }
static void drop_fn(void) { drop_n++; }
static int scope_fn(int forced) { return forced || scope_ok; }
"""

C_MAIN = r"""
static void reset(void)
{
    memset(&CP, 0, sizeof(CP)); g_camrun = 0; g_camvec_blk = NULL; g_ctm = NULL; g_gv_dm_only = NULL; g_zfg = 0;
    prealloc_n = arm_n = drop_n = vn_n = 0; dm_ok = arm_ok = scope_ok = 1;
}
int main(void)
{
    /* 1. a title WITH vectors (the search runs, or its vectors are trusted): 10 min of IO ticks -> nothing at all */
    reset(); novec = 0; gv_campub_set(CAM_PUB_DEFAULT, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    for (int i = 0; i < 6000; i++) campub_io_tick();
    ASSERT(!g_camrun && !prealloc_n && !arm_n && !g_gv_dm_only && !g_zfg);
    /* 2. no vectors, default, out of scope (Pro / 4K / HDR / FG not live) -> nothing */
    reset(); novec = 1; scope_ok = 0; gv_campub_set(CAM_PUB_DEFAULT, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    for (int i = 0; i < 100; i++) campub_io_tick();
    ASSERT(!g_camrun && !prealloc_n && !arm_n);
    /* ... forced: the scope is ignored (FG live still needed: scope_fn models that) */
    reset(); novec = 1; scope_ok = 0; gv_campub_set(CAM_PUB_FORCED, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    campub_io_tick(); ASSERT(g_camrun && strstr(said, "forced"));
    /* 3. the kill switch and the strike */
    reset(); novec = 1; gv_campub_set(CAM_PUB_OFF, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    for (int i = 0; i < 100; i++) campub_io_tick();
    ASSERT(!g_camrun && !prealloc_n && !arm_n);
    reset(); novec = 1; gv_campub_set(CAM_PUB_DEFAULT, 1, dm_fn, scope_fn, arm_fn, drop_fn);
    for (int i = 0; i < 100; i++) campub_io_tick();
    ASSERT(!g_camrun && !prealloc_n && !arm_n);
    /* 4. a no-vector title in scope: the strike, then the blocks, then g_camrun; once */
    reset(); novec = 0; gv_campub_set(CAM_PUB_DEFAULT, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    for (int i = 0; i < 50; i++) campub_io_tick();
    ASSERT(!g_camrun);
    novec = 1;                                   /* the search gave up */
    campub_io_tick();
    ASSERT(g_camrun == 1 && arm_n == 1 && prealloc_n == 1 && g_gv_dm_only == dm_fn && g_zfg == 1 && g_zfg_cam == 1);
    ASSERT(strstr(said, "CAMPUB: camera path on for CUSA08519 (default)") != NULL);
    for (int i = 0; i < 50; i++) campub_io_tick();
    ASSERT(arm_n == 1 && prealloc_n == 1);
    /* 5. another owner (camcap, cam_mv, the dev camprod_load): nothing */
    reset(); novec = 1; g_camcap = 1; gv_campub_set(CAM_PUB_DEFAULT, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    campub_io_tick(); ASSERT(!arm_n && !prealloc_n && !g_camrun); g_camcap = 0;
    /* 6. the strike cannot be written -> off, nothing mapped */
    reset(); novec = 1; arm_ok = 0; gv_campub_set(CAM_PUB_DEFAULT, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    campub_io_tick(); campub_io_tick();
    ASSERT(!g_camrun && arm_n == 1 && !prealloc_n && strstr(said, "could not be written"));
    /* 7. DirectMemory refused -> off, the strike removed, the tier as before */
    reset(); novec = 1; dm_ok = 0; gv_campub_set(CAM_PUB_DEFAULT, 0, dm_fn, scope_fn, arm_fn, drop_fn);
    campub_io_tick(); campub_io_tick();
    ASSERT(!g_camrun && arm_n == 1 && prealloc_n == 1 && drop_n == 1 && strstr(said, "DirectMemory refused"));
    /* 8. the session's trust loss: one line, one notice */
    reset(); int s0 = say_n;
    campub_lost(); campub_lost(); campub_lost();
    ASSERT(vn_n == 1 && say_n == s0 + 1 && strstr(said, "camera motion off for this session"));
    printf("C camcap.h: a vector title never sets g_camrun / maps / arms (6000 ticks); out of scope, '0', a strike, another "
           "owner: nothing; a no-vector title in scope: strike -> blocks -> g_camrun once; strike or DirectMemory refused: "
           "off (strike removed when nothing was mapped); trust lost: one line, one notice\n");
    return 0;
}
"""


def part_c() -> None:
    blk = between(CAMCAP_H, "// ---- CAMPUB:", "void gv_camcap_load(void)")
    print(T.run_c("campub_c", T.PRE + C_PRE + blk + C_MAIN), end="")


STUBS_D = r"""
int gv_camvec_allowed(void) { return 0; }   /* the camera path not chosen (a title with vectors, or not yet) */
void *gv_camvec_block(void) { return 0; }
int gv_camvec_pair(uint32_t seq, int zrev, float h[16]) { (void)seq; (void)zrev; (void)h; return 0; }
uint32_t gv_camvec_pair_gen(void) { return 0; }
uint32_t gv_camvec_mode(const char *b) { (void)b; return 1u; }
void gv_cv_route(int kind, uint32_t cvm, uint32_t *pend, int *vote) { (void)kind; (void)cvm; *pend = 0; *vote = 0; }
void gv_camcap_check(const volatile float *zs, uint32_t n, uint32_t gw, float cell) { (void)zs; (void)n; (void)gw; (void)cell; }
void gv_camtrust_harvest(uint32_t gen, const volatile float *cam1, const volatile float *fc, const volatile uint8_t *l2,
                         const volatile uint8_t *l2p) { (void)gen; (void)cam1; (void)fc; (void)l2; (void)l2p; }
int gv_camraw_on(void) { return 0; }
void gv_camraw_seq(uint32_t seq) { (void)seq; }
void gv_camraw_harvest(uint32_t seq, const volatile uint8_t *l2, const volatile uint16_t *zb, const volatile float *fc)
{ (void)seq; (void)l2; (void)zb; (void)fc; }
"""


def part_d() -> None:
    import subprocess
    import test_c236tier as TC
    src_path = TC.build(1)                                    # the stock build (CV_CAMCAP 0): writes OUT/c236_1.c
    base = (TC.OUT / "c236_1.c").read_text(encoding="utf-8")
    assert "#define CV_CAMCAP" not in base, "the stock tier harness compiles without CV_CAMCAP"
    import re
    sh = (SRC / "shaders.h").read_text(encoding="utf-8")
    defs = "".join(m.group(0) + "\n" for m in re.finditer(r"#define (CV8|ME3C|ME1C|ME3R)_(NWORDS|RSRC1|RSRC2) \S+", sh))
    assert defs.count("#define") == 12, defs
    shd = defs + "".join(f"static const uint32_t {n}_code[{n.upper()}_NWORDS] = {{ 0xBF810000u }};\n"
                         for n in ("cv8", "me3c", "me1c", "me3r"))
    k = base.index('#include "canvas_live.h"')
    i = base.index("int main(")
    cam = "#define CV_CAMCAP 1\n" + base[:k] + shd + base[k:i] + STUBS_D + base[i:]
    c_path, bc_path = TC.OUT / "c236_cam.c", TC.OUT / "c236_cam.bc"
    c_path.write_text(cam, encoding="utf-8")
    subprocess.run([str(TC.LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                    "-I", str(TC.SRC), "-emit-llvm", "-c", str(c_path), "-o", str(bc_path)], check=True)
    s0 = TC.run(src_path, ["scenario"]).strip()
    s1 = TC.run(bc_path, ["scenario"]).strip()
    assert s0.startswith("SCENARIO frames "), s0[:200]
    print("D without CV_CAMCAP:", s0[:160])
    print("D CV_CAMCAP 1, path not chosen:", s1[:160])
    assert s0 == s1, "a title that never takes the camera path must give the same DCBs, tables and log"
    print("D vector titles: the tier session (own flow, trusted vectors, lost and back) gives identical DCB words, canvas "
          "tables and log with the camera path compiled in and not chosen")


def part_e() -> None:
    mc, cc = MAIN_C, CAMCAP_H
    ct = (SRC / "c236tier.h").read_text(encoding="utf-8")
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    cb = (SRC / "camcb.c").read_text(encoding="utf-8")
    j = mc.index("#define CV_CAMCAP 1")
    assert "#if defined(VCFG_DEV_REMOTE)" not in mc[j - 400:j], "CV_CAMCAP in every build"
    dm = mc.index("static void *alloc_gv_dm_only(")
    assert "#if defined(VCFG_DEV_REMOTE)" not in mc[dm - 300:dm], "alloc_gv_dm_only in every build"
    assert "#define GV_SET_DM_ONLY() ((void)0)" in mc, "a public build sets no DirectMemory allocator at load"
    assert "gv_campub_set(pub, struck, alloc_gv_dm_only, camvec_scope_now, camvec_strike_arm, camvec_strike_drop);" in mc
    assert mc.index("gv_camcap_load(); gv_camraw_load(); }") < mc.index("camvec_boot();   // CAMPUB")
    assert 'LOG_DIR "/camvec-%s.strike", g_title_id);   // CAMPUB crash guard: a new version retries' in mc
    up = mc.index('LOG_DIR "/late60-%s.strike", g_title_id);   // late60 crash guard: a new version retries')
    assert 0 < mc.index('LOG_DIR "/camvec-%s.strike", g_title_id);   // CAMPUB crash guard') - up < 200, 'deleted by a new version'
    assert 'vstrike_write("camvec", g_camvec_leftover + 1)' in mc and 'int struck = left >= 2;' in mc
    assert mc.count("camvec_note_good_fg_frame();") == 2 and mc.count("late60_note_good_fg_frame();") == 2
    # nothing at plugin load in a public build: gv_campub_set only stores and logs
    st = T.cut(cc, "void gv_campub_set(")
    for bad in ("camprod_prealloc", "g_gv_dm_only", "g_camrun", "arm(", "g_zfg"):
        assert bad not in st, bad
    tk = T.cut(cc, "static void campub_io_tick(void)")
    assert tk.index("CP.arm()") < tk.index("camprod_prealloc();") < tk.index("__atomic_store_n(&g_camrun, 1, __ATOMIC_RELEASE);")
    assert "if (g_live) campub_io_tick();" in gv
    # the CAMPROD gates are the ones a public build had (g_camrun was 0 there, it stays 0 until the path is chosen)
    for m in ("#define GVCAM_RULES() (g_camcap ? !g_camcap_r2 : (g_camrun && gvcam_no_vectors()))",
              "#define CF_RUN() (g_cammv || (g_camrun && gvcam_no_vectors()))",
              "int pick = cam_mem_pick(fq, fa, sz, margin, g_camrun && gvcam_no_vectors());"):
        assert m in gv, m
    assert "int gv_camvec_allowed(void) { return g_camcap || g_camrun; }" in cc
    assert ct.count("gv_camvec_allowed()") == 3
    assert "if (cvm && !cv_c236_cv_code) cv_c236_cv_init();" in ct, "a path chosen after the tier set-up gets its code"
    assert "static camtrust_mb_t *volatile g_ctm = NULL;" in cc and "#define CTM (*g_ctm)" in cc, "the mailbox off .bss"
    assert "#if 1   /* CAMTRUST" in cb
    assert 'why = "camera not run: FG off (scan-only)";' in (SRC / "gvcam.h").read_text(encoding="utf-8")
    print("E wiring: CV_CAMCAP + alloc_gv_dm_only in every build, the allocator reaches gv only through gv_campub_set, "
          "nothing at load, strike -> blocks -> g_camrun, CAMPROD gates unchanged, mailbox in DirectMemory, a new version "
          "deletes the strike")


def main() -> None:
    part_a()
    part_b()
    part_c()
    part_e()
    part_d()
    print("test_campub: all checks passed")


if __name__ == "__main__":
    main()
