#!/usr/bin/env python3
"""camnet (cam_mv) gate: camera-derived motion vectors for the canvas game-vector path (CAMNET_OPUS.md).

 A. /data/bb_probe/cam_mv flag parsing (camcb.c cam_mv_flag_decide): absent / '0' / 'off' -> off, '*' / '1' / 'all' /
    'on' / the title's CUSA -> on, another CUSA -> off.
 B. Synthetic reprojection: the real camcb.c (cam_extract_vp_at + cam_mv_table: H = M_A * M_B^-1 in double, TAA jitter
    removed, scaled, rounded to float) and the real xcam8 per-cell math (the @camvec function cut out of
    classic/shaders/xcam8.ll and run on the host) give the expected screen motion of static world points, for the
    CUSA05571 camera (91.49 deg, infinite reversed Z, near 0.2), the CUSA00207 camera (70 deg, standard Z, near 0.05, the
    camera ~1.7e4 units from the origin), with TAA jitter, sky points (rotation only) and translation; a 40 deg jump is a
    cut, a camera-relative matrix is refused, a point behind camera A gives NaN (= no vector).
 C. Canvas runtime (the real canvas_live.h + the gv slices of test_keepvec, memory at fixed addresses so two builds can be
    compared word for word): with cam_mv off the DCB and the descriptor table of every frame (no vectors, depth, game
    vectors in the shadow and confirmed, bad checks) are identical to the 768fdb1 canvas_live.h. On: xcam8 is dispatched
    with its table (game depth T#, the camera target V#, H), the game-vector T# is the 480x270 16_16 FLOAT camera
    target with the gv_wide decode 1 * raw + 0, shadow until 30 good checks with good >= bad, then the vector order;
    15 bad checks in a row -> the shadow again; no capture / no depth -> the frame of the flag-off build.
 D. gv.c cam_confirmed_holding: with cam_mv the trusted camera counts for SEARCH -> LOCKED only after the canvas check
    confirmed it; without cam_mv as before.
"""
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"]) \
    if (ROOT / "config.json").exists() else pathlib.Path("/usr/bin")
OUT = ROOT / "build" / "tests" / "cammv"
BASE_SHA = "768fdb1"
sys.path.insert(0, str(HERE))
import test_keepvec as KV   # noqa: E402  (harness text and gv.c slices)


POSIX_VA = r"""
#include <sys/mman.h>
static void *VirtualAlloc(void *addr, size_t sz, unsigned long type, unsigned long prot)
{
    (void)type; (void)prot;
    void *p = mmap(addr, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    return p == MAP_FAILED ? 0 : p;
}
#define VirtualAlloc VirtualAlloc
"""


def run_native(name: str, code: str, extra_ll: str, inc: list, defines) -> str:
    """not Windows: the host clang builds an executable (the camvec .ll without a target triple), mmap for VirtualAlloc"""
    import shutil
    cc = shutil.which("clang")
    if not cc:
        print(f"SKIP {name}: no clang on this host")
        return "SKIP"
    code = code.replace("extern void *VirtualAlloc(void *, size_t, unsigned long, unsigned long);", POSIX_VA)
    src, exe = OUT / f"{name}.c", OUT / f"{name}.bin"
    src.write_text(code, encoding="utf-8")
    files = [str(src)]
    if extra_ll:
        ll = OUT / f"{name}_extra.ll"
        ll.write_text("\n".join(l for l in extra_ll.splitlines() if not l.startswith("target triple")), encoding="utf-8")
        files.append(str(ll))
    subprocess.run([cc, "-O0", "-fno-builtin", "-w", *inc, *[f"-D{d}" for d in defines], *files, "-o", str(exe), "-lm"],
                   check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:])
        print(r.stderr[-3000:])
    assert r.returncode == 0, f"{name} failed with exit {r.returncode}"
    return r.stdout


def run_c(name: str, code: str, extra_ll: str = "", inc_first: pathlib.Path = None, defines=()) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    inc = (["-I", str(inc_first)] if inc_first else []) + ["-I", str(SRC)]
    if os.name != "nt":
        return run_native(name, code, extra_ll, inc, defines)
    src.write_text(code, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", *inc,
                    *[f"-D{d}" for d in defines], "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    cmd = [str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll"]
    if extra_ll:
        ll = OUT / f"{name}_extra.ll"
        ll.write_text(extra_ll, encoding="utf-8")
        cmd.append(f"--extra-module={ll}")
    r = subprocess.run(cmd + [str(bc)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:])
        print(r.stderr[-3000:])
    assert r.returncode == 0, f"{name} failed with exit {r.returncode}"
    return r.stdout


# ---------------------------------------------------------------- A + B
PRE = r"""
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
"""

AB_MAIN = r"""
#include "camcb.c"
extern void camvec_host(const float *h, float px, float py, float z, float *out);
static double sq(double x) { return x * x; }
static double dabs(double x) { return x < 0 ? -x : x; }
static double dsqrt(double x) { double r = x > 1 ? x : 1; for (int i = 0; i < 60; i++) r = .5 * (r + x / r); return r; }
static double dsin(double x) { double t = x, s = x; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i) * (2 * i + 1)); s += t; } return s; }
static double dcos(double x) { double t = 1, s = 1; for (int i = 1; i < 12; i++) { t *= -x * x / ((2 * i - 1) * (2 * i)); s += t; } return s; }

/* world -> view (x right, y up, z forward) from a camera at c with yaw / pitch; then the projection of the title */
typedef struct { double fx, fy, za, zb; int inf; double jx, jy; } proj_t;
static void make_vp(const proj_t *pr, double yaw, double pitch, const double c[3], int camrel, double M[16])
{
    double cy = dcos(yaw), sy = dsin(yaw), cp = dcos(pitch), sp = dsin(pitch);
    double f[3] = { sy * cp, sp, cy * cp };                    /* forward */
    double r[3] = { cy, 0, -sy };                              /* right */
    double u[3] = { -sy * sp, cp, -cy * sp };                  /* up = f x r (left handed y up) */
    double V[16] = { r[0], r[1], r[2], 0, u[0], u[1], u[2], 0, f[0], f[1], f[2], 0, 0, 0, 0, 1 };
    for (int i = 0; i < 3; i++) V[i * 4 + 3] = camrel ? 0 : -(V[i * 4] * c[0] + V[i * 4 + 1] * c[1] + V[i * 4 + 2] * c[2]);
    double P[16] = { pr->fx, 0, pr->jx, 0, 0, pr->fy, pr->jy, 0, 0, 0, pr->inf ? 0 : pr->za, pr->zb, 0, 0, 1, 0 };
    for (int i = 0; i < 4; i++)
        for (int j = 0; j < 4; j++) {
            double s = 0; for (int k = 0; k < 4; k++) s += P[i * 4 + k] * V[k * 4 + j]; M[i * 4 + j] = s;
        }
}
static void words_of(const double M[16], uint32_t w[16]) { for (int i = 0; i < 16; i++) { float f = (float)M[i]; memcpy(&w[i], &f, 4); } }
/* clip of a world point (w = 0: a direction, the sky) */
static void clip(const double M[16], const double X[4], double o[4]) { for (int i = 0; i < 4; i++) o[i] = M[i*4]*X[0] + M[i*4+1]*X[1] + M[i*4+2]*X[2] + M[i*4+3]*X[3]; }
static double px_of(double xn) { return (xn + 1) * 960.0; }
static double py_of(double yn) { return (1 - yn) * 540.0; }

static uint32_t rng = 12345u;
static double rnd(void) { rng = rng * 1664525u + 1013904223u; return (double)(rng >> 8) / 16777216.0; }

/* one camera pair: n random static points in front of B (and some sky), expected motion = proj_A(X) - proj_B(X) with the
   unjittered matrices; the input pixel / depth as the game's jittered render: depth z of B, pixel = jittered position */
static double run_pair(const char *tag, const proj_t *pr, double yawA, double pitchA, const double cA[3], double yawB,
                       double pitchB, const double cB[3], double dmin, double dmax, int sky, double *max_err)
{
    double MA[16], MB[16], MAu[16], MBu[16];
    make_vp(pr, yawA, pitchA, cA, 0, MA); make_vp(pr, yawB, pitchB, cB, 0, MB);
    uint32_t wA[16], wB[16];
    words_of(MA, wA); words_of(MB, wB);
    /* the truth is what the game renders with: its float matrices (large world coordinates lose precision there,
       for the game as for us); the unjittered pair: rows 0 / 1 minus the known jitter times row 3 */
    for (int i = 0; i < 16; i++) { float a, b; memcpy(&a, &wA[i], 4); memcpy(&b, &wB[i], 4); MA[i] = a; MB[i] = b; }
    for (int i = 0; i < 16; i++) { MAu[i] = MA[i]; MBu[i] = MB[i]; }
    for (int c = 0; c < 4; c++) {
        MAu[c] -= pr->jx * MA[12 + c]; MAu[4 + c] -= pr->jy * MA[12 + c];
        MBu[c] -= pr->jx * MB[12 + c]; MBu[4 + c] -= pr->jy * MB[12 + c];
    }
    cam_vp_t va, vb;
    ASSERT(cam_extract_vp_at(wA, 16, 0, CAM_LAYOUT_ROW, &va));
    ASSERT(cam_extract_vp_at(wB, 16, 0, CAM_LAYOUT_ROW, &vb));
    float h[16];
    double ang = 0;
    ASSERT(cam_mv_table(&va, &vb, h, &ang) == CAM_MV_OK);
    double emax = 0, esum = 0; int n = 0, nsky = 0;
    for (int k = 0; k < 4000; k++) {
        double xn = rnd() * 1.9 - .95, yn = rnd() * 1.9 - .95;
        int is_sky = sky && (k % 5 == 0);
        double d = dmin + (dmax - dmin) * rnd() * rnd();
        /* world point on the B ray through (xn, yn) at view distance d (unjittered ray) */
        double rB[3] = { xn / pr->fx, yn / pr->fy, 1 };
        double X[4];
        double cyB = dcos(yawB), syB = dsin(yawB), cpB = dcos(pitchB), spB = dsin(pitchB);
        double f[3] = { syB * cpB, spB, cyB * cpB }, r[3] = { cyB, 0, -syB }, u[3] = { -syB * spB, cpB, -cyB * spB };
        for (int i = 0; i < 3; i++) X[i] = r[i] * rB[0] + u[i] * rB[1] + f[i] * rB[2];
        if (is_sky) X[3] = 0;
        else { for (int i = 0; i < 3; i++) X[i] = cB[i] + X[i] * d; X[3] = 1; }
        double cb[4], ca[4], cbj[4], cau[4];
        clip(MBu, X, cb); clip(MAu, X, cau); clip(MB, X, cbj);
        if (!(cau[3] > 1e-6) || !(cb[3] > 1e-6)) continue;
        double z = cbj[2] / cbj[3];                       /* the game's depth value */
        if (pr->inf && is_sky) z = 0;
        double pxB = px_of(cbj[0] / cbj[3]), pyB = py_of(cbj[1] / cbj[3]);   /* the jittered raster position */
        double exp_x = px_of(cau[0] / cau[3]) - px_of(cb[0] / cb[3]), exp_y = py_of(cau[1] / cau[3]) - py_of(cb[1] / cb[3]);
        if (dabs(exp_x) > 1000 || dabs(exp_y) > 1000) continue;
        float v[2];
        camvec_host(h, (float)pxB, (float)pyB, (float)z, v);
        double e = dsqrt(sq(v[0] - exp_x) + sq(v[1] - exp_y));
        if (e > emax) emax = e;
        esum += e; n++; nsky += is_sky;
    }
    printf("B %-34s rot %5.2f deg, %d points (%d sky): |v - expected| mean %.4f max %.4f px\n", tag, ang, n, nsky, esum / n, emax);
    *max_err = emax;
    return esum / n;
}

int main(void)
{
    /* A: flag */
    ASSERT(cam_mv_flag_decide(0, "CUSA05571", 0) == 0);
    ASSERT(cam_mv_flag_decide("", "CUSA05571", 0) == 0);
    ASSERT(cam_mv_flag_decide("0", "CUSA05571", 0) == 0);
    ASSERT(cam_mv_flag_decide("off\n", "CUSA05571", 0) == 0);
    ASSERT(cam_mv_flag_decide("*", "CUSA05571", 0) == 1);
    ASSERT(cam_mv_flag_decide("1\n", "CUSA00207", 0) == 1);
    ASSERT(cam_mv_flag_decide("on", "CUSA00207", 0) == 1);
    ASSERT(cam_mv_flag_decide("CUSA00207, CUSA05571\n", "CUSA05571", 0) == 1);
    ASSERT(cam_mv_flag_decide("CUSA00207 # CUSA05571", "CUSA05571", 0) == 0);
    ASSERT(cam_mv_flag_decide("CUSA00207 0", "CUSA00207", 0) == 0);
    printf("A flag: absent / 0 / off -> off; * / 1 / on / listed title -> on; another title, a comment -> off\n");

    /* B: reprojection */
    double mx, worst = 0;
    proj_t p5571 = { 0.974278, 1.732050, 0, 0.2000080, 1, -2.60e-4, 4.63e-4 };
    proj_t p207 = { 1.427989, 2.538648, 1.0000167, -0.0500677, 0, 0, 0 };
    proj_t p207j = p207; p207j.jx = 3.1e-4; p207j.jy = -2.2e-4;
    double c0[3] = { 120.0, 14.0, -310.0 }, c1[3] = { 120.3, 14.0, -309.6 };
    run_pair("CUSA05571 cam: yaw 9.8 deg + move", &p5571, 0.20 + 0.171, 0.05, c0, 0.20, 0.03, c1, 1.5, 300, 1, &mx); if (mx > worst) worst = mx;
    ASSERT(mx < 0.75);   /* jitter of B (0.25 / 0.25 px) and the jittered depth only */
    proj_t p5571u = p5571; p5571u.jx = p5571u.jy = 0;
    run_pair("CUSA05571 cam, no jitter", &p5571u, 0.35, -0.02, c0, 0.31, 0.0, c1, 1.0, 500, 1, &mx); if (mx > worst) worst = mx;
    ASSERT(mx < 0.02);
    double f0[3] = { -5904.2, 3491.4, 17158.1 }, f1[3] = { -5904.0, 3491.4, 17158.6 };
    run_pair("CUSA00207 cam: far world, yaw 9.84", &p207, 1.2 - 0.1717, -0.14, f0, 1.2, -0.13, f1, 0.6, 2000, 0, &mx); if (mx > worst) worst = mx;
    ASSERT(mx < 0.05);
    run_pair("CUSA00207 cam + jitter, slow pan", &p207j, 0.51, 0.02, c0, 0.50, 0.02, c1, 0.3, 80, 0, &mx); if (mx > worst) worst = mx;
    ASSERT(mx < 0.75);
    run_pair("CUSA00207 cam, static camera", &p207, 0.5, 0.1, c0, 0.5, 0.1, c0, 0.3, 80, 0, &mx);
    ASSERT(mx < 0.01);
    {   /* cut, camera-relative, point behind A */
        double MA[16], MB[16]; uint32_t wA[16], wB[16]; cam_vp_t va, vb; float h[16];
        make_vp(&p207, 0.0, 0.0, c0, 0, MA); make_vp(&p207, 0.70, 0.0, c0, 0, MB);
        words_of(MA, wA); words_of(MB, wB);
        ASSERT(cam_extract_vp_at(wA, 16, 0, CAM_LAYOUT_ROW, &va) && cam_extract_vp_at(wB, 16, 0, CAM_LAYOUT_ROW, &vb));
        ASSERT(cam_mv_table(&va, &vb, h, 0) == CAM_MV_CUT);
        make_vp(&p207, 0.0, 0.0, c0, 1, MA); make_vp(&p207, 0.05, 0.0, c0, 1, MB);
        words_of(MA, wA); words_of(MB, wB);
        ASSERT(cam_extract_vp_at(wA, 16, 0, CAM_LAYOUT_ROW, &va) && cam_extract_vp_at(wB, 16, 0, CAM_LAYOUT_ROW, &vb));
        ASSERT(cam_mv_table(&va, &vb, h, 0) == CAM_MV_CAMREL);
        double bA[3] = { 3, 1, 7 }, bB[3] = { 3, 1, 17 };   /* camera A 10 units ahead of camera B (not at the origin: camrel) */
        make_vp(&p5571u, 0.0, 0.0, bB, 0, MA); make_vp(&p5571u, 0.0, 0.0, bA, 0, MB);   /* A at bB, B at bA */
        words_of(MA, wA); words_of(MB, wB);
        ASSERT(cam_extract_vp_at(wA, 16, 0, CAM_LAYOUT_ROW, &va) && cam_extract_vp_at(wB, 16, 0, CAM_LAYOUT_ROW, &vb));
        ASSERT(cam_mv_table(&va, &vb, h, 0) == CAM_MV_OK);
        float v[2];
        camvec_host(h, 960.5f, 540.5f, (float)(0.2000080 / 2.0), v);   /* a point 2 units ahead of B: behind A */
        ASSERT(v[0] != v[0] && v[1] != v[1]);
        camvec_host(h, 960.0f, 540.0f, (float)(0.2000080 / 50.0), v);  /* 50 units ahead on the axis: in front of both */
        ASSERT(dabs(v[0]) < 0.01 && dabs(v[1]) < 0.01);
    }
    printf("B cut (40 deg) refused, camera-relative refused, a point behind camera A -> NaN; worst error %.4f px\n", worst);
    return 0;
}
"""


def camvec_module() -> str:
    ll = (ROOT / "classic" / "shaders" / "xcam8.ll").read_text(encoding="utf-8")
    a = ll.index("; ---- camvec begin")
    b = ll.index("; ---- camvec end")
    body = ll[a:b].replace("internal ", "").replace(" alwaysinline", "")
    return ('target triple = "x86_64-pc-windows-msvc"\n' + body +
            "\ndefine float @rcp(float %x) {\n  %r = fdiv float 1.0, %x\n  ret float %r\n}\n"
            "\ndefine void @camvec_host(ptr %h, float %px, float %py, float %z, ptr %out) {\n"
            "  %hv = load <16 x float>, ptr %h, align 4\n"
            "  %v = call <2 x float> @camvec(<16 x float> %hv, float %px, float %py, float %z)\n"
            "  store <2 x float> %v, ptr %out, align 4\n  ret void\n}\n")


def part_ab() -> None:
    out = run_c("cammv_ab", PRE + "extern void *memcpy(void *, const void *, size_t);\n"
                "extern void *memset(void *, int, size_t);\n" + AB_MAIN, camvec_module())
    print(out, end="")


# ---------------------------------------------------------------- C
FIXED = r"""
extern void *VirtualAlloc(void *, size_t, unsigned long, unsigned long);
static uint8_t *fixed_alloc(uint64_t at, size_t n)
{
    uint8_t *p = (uint8_t *)VirtualAlloc((void *)at, n, 0x3000, 0x04);
    ASSERT(p == (uint8_t *)at);
    return p;
}
"""

C_STUBS = r"""
/* cam_mv host environment (main.c / gv.c side) */
static int cam_on = 0, cam_cap_ok = 0, cam_conf_calls = 0, cam_conf_last = -1, cam_caps = 0;
static float cam_h[16];
int gv_cam_mv_on(void) { return cam_on; }
static uint32_t cam_static = 0;   /* F1: captures with unchanged matrix bytes */
static int own_mode = 0;          /* gmv_stats block 1 own flow: 0 none, 1 animation (small, every way), 2 pan (8, 0) */
uint32_t gv_cam_mv_static(void) { return cam_static; }
static float cv_sinf(float x) { while (x > 3.14159265f) x -= 6.2831853f; float t = x, s = x; for (int i = 1; i < 10; i++) { t *= -x * x / (float)((2 * i) * (2 * i + 1)); s += t; } return s; }
static float cv_cosf(float x) { return cv_sinf(x + 1.5707963f); }
int gv_cam_mv_capture(uint32_t seq, float h[16]) { (void)seq; cam_caps++; if (!cam_cap_ok) return 0; memcpy(h, cam_h, 64); return 1; }
void gv_cam_mv_confirm(int on) { cam_conf_calls++; cam_conf_last = on; }
static uint32_t g_xcam_off = 0x1B800u;
#define XCAM8_RSRC1 0x002C01C4u
#define XCAM8_RSRC2 0x00000184u
static uint8_t *camflex;
static void *alloc_flex_gpu(size_t sz, size_t al) { (void)al; return sz <= 480u * 270u * 4u ? camflex : 0; }
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *p) { *p = 64u << 20; return 0; }
"""

C_MAIN = r"""
static uint64_t fnv(const void *p, size_t n)
{
    const uint8_t *b = (const uint8_t *)p; uint64_t h = 1469598103934665603ull;
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 1099511628211ull; }
    return h;
}
static uint32_t last_n;
static void dump(const char *tag)
{
    uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
    printf("F %s seq %u n %u dcb %016llx tab %016llx order %u\n", tag, seq, last_n, (unsigned long long)fnv(dcb, last_n * 4u),
           (unsigned long long)fnv(page, CV_TABLE_BYTES), cv_pend_count);
}
/* run_frame of test_keepvec with the DCB / table dump */
static void frame(int kind, float reset, const char *tag)
{
    sim_now += 33333u;
    fill_plausible_depth();
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    ASSERT(n > 0u);
    last_n = n;
    dump(tag);
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    uint64_t base = 1000000ull * seq;
    for (unsigned i = 0; i <= CV_COUNT; i++) t[i] = base + 100u * i;
    t[CV_COUNT + 1u] = t[CV_WAIT_PASS] + 10u;
    float *st = (float *)(g_work + CV_GMV_STATS_OFFSET);
    for (unsigned j = 0; j < 64u; j++) {
        if (kind == 2) { st[4 * j] = 0.05f; st[4 * j + 1] = 0.05f; st[4 * j + 2] = 0.1f; st[4 * j + 3] = 0.5f; }   /* frozen */
        else if (kind > 0) { st[4 * j] = 0.02f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f; }
        else if (kind == 0) { st[4 * j] = 0.0f; st[4 * j + 1] = 0.0f; st[4 * j + 2] = 0.1f; st[4 * j + 3] = 0.5f; }
        else { st[4 * j] = 0.10f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f; }
        float ox = 0.f, oy = 0.f;
        if (own_mode == 1) { float a = (float)j * 2.399963f; ox = 3.f * cv_cosf(a); oy = 3.f * cv_sinf(a); }   /* every way */
        else if (own_mode == 2) { ox = 8.f + 0.3f * (float)(j % 3); oy = 0.2f * (float)(j % 5) - 0.4f; }      /* one pan */
        st[256 + 4 * j] = ox; st[256 + 4 * j + 1] = oy;
    }
    *(float *)(g_work + CV_RESET_OFFSET) = reset;
    *cv_label = seq;
    canvas_harvest();
    seq++;
    io_tick();
}
static void frames(int n, int kind, const char *tag) { for (int i = 0; i < n; i++) frame(kind, 0.f, tag); }

static int dcb_has(uint32_t a, uint32_t b, uint32_t c)
{
    for (uint32_t i = 0; i + 2 < last_n; i++) if (dcb[i] == a && dcb[i + 1] == b && dcb[i + 2] == c) return 1;
    return 0;
}

static void scenario_identity(void)
{
    fs_reset();
    reset_session("02.19", 0);
    io_tick();
    frames(6, 0, "net");                 /* no depth, no vectors: the net order */
    arm_z_direct();
    io_tick();
    frames(6, 1, "depth");               /* depth read, no vector target */
    fs_put(FCACHE, CACHE_F0);
    reset_session("02.19", 0);
    io_tick();
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    frames(40, 1, "gv");                 /* game vectors: the shadow, then confirmed */
    frames(20, -1, "gvbad");
    frames(10, 0, "gvstill");
    fs_reset();                          /* game vectors without gvcache: the shadow until 30 good checks */
    reset_session("02.19", 1);
    io_tick();
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    frames(45, 1, "gvsh");
}

int main(void)
{
    work = fixed_alloc(0x3000000000ull, CV_POOL_BYTES);
    gpu = fixed_alloc(0x3100000000ull, GPU_SZ);
    ctl = fixed_alloc(0x3200000000ull, 0x20000u);
    camflex = fixed_alloc(0x3300000000ull, 480u * 270u * 4u);
    g_gpu = gpu; g_work = work; g_pre_work = work;
    tail[0] = PKT3(0x10, 63, 0);
    scenario_identity();
#if MODE_ON
    /* ---- cam_mv on ---- */
    for (int i = 0; i < 16; i++) cam_h[i] = (i % 5 == 0) ? 1.f : 0.f;
    cam_h[3] = 0.01f;
    fs_reset();
    reset_session("02.19", 0);
    cam_on = 1; cam_cap_ok = 1;
    io_tick();
    arm_z_direct();
    io_tick();
    log_clear();
    frame(1, 0.f, "cam0");
    {   /* xcam8 dispatch, its table, the camera target in the game-vector slot, decode 1 * raw + 0 */
        uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
        uint32_t *t = (uint32_t *)page, *ct = (uint32_t *)(page + CV_CAM_TAB);
        uint64_t cpg = (uint64_t)(uintptr_t)(g_gpu + g_xcam_off), ctab = (uint64_t)(uintptr_t)ct;
        ASSERT(dcb_has(PKT3(0x76, 3, 1), 0x20C, (uint32_t)(cpg >> 8)));
        ASSERT(dcb_has(PKT3(0x76, 3, 1), 0x240, (uint32_t)ctab));
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 60u, 34u));
        ASSERT(dcb_has(0x212, XCAM8_RSRC1, XCAM8_RSRC2));
        ASSERT(!memcmp(ct, t + CV_ZTEX / 4u, 32));
        ASSERT(ct[8] == (uint32_t)(uintptr_t)camflex && ct[12] == 1u);
        ASSERT(!memcmp(ct + 16, cam_h, 64));
        uint32_t *tg = t + (CV_GTABLE + 32u) / 4u;
        ASSERT(tg[0] == (uint32_t)((uint64_t)(uintptr_t)camflex >> 8));
        ASSERT((tg[2] & 16383u) + 1u == 480u && ((tg[2] >> 14) & 16383u) + 1u == 270u);
        ASSERT(((tg[1] >> 20) & 63u) == 5u);
        float *wd = (float *)(t + CV_GWIDE / 4u);
        ASSERT(wd[0] == 1.f && wd[1] == 1.f && wd[2] == 0.f && wd[3] == 0.f);
        ASSERT(t[CV_GTABLE / 4u] == 1u);
        ASSERT(cv_pend_order == cv_sh_order);   /* not confirmed: the shadow */
        ASSERT(seen("cam_mv camera vectors NOT confirmed yet"));
        ASSERT(!seen("game vectors 0") && V.ok == 0);
    }
    frames(28, 1, "cam_sh");
    ASSERT(!cv_cam_conf && cv_pend_order == cv_sh_order && cam_conf_calls == 0);
    frames(1, 1, "cam_sh");              /* the 30th good check */
    ASSERT(cv_cam_conf && cam_conf_calls == 1 && cam_conf_last == 1 && seen("cam_mv camera vectors CONFIRMED"));
    frame(1, 0.f, "cam_on");
    ASSERT(cv_pend_order != cv_sh_order && (cv_pend_order == cv_mv_order || cv_pend_order == cv_pc_order));
    ASSERT(seen("cam_mv camera vectors -> the game-vector passes"));
    frames(5, 1, "cam_on");
    ASSERT(cv_pend_order == cv_pc_order);   /* A's camera vectors valid (vprev) + depth A: pcnet vq */
    frames(14, -1, "cam_bad");
    ASSERT(cv_cam_conf);
    frames(1, -1, "cam_bad");            /* 15 bad in a row */
    ASSERT(!cv_cam_conf && cam_conf_last == 0 && seen("dropped back to the shadow"));
    frame(1, 0.f, "cam_sh2");
    ASSERT(cv_pend_order == cv_sh_order);
    ASSERT(V.ok == 0 && cv_mv_off == 0 && cv_mvn_bad == 0 && cv_mvn_good == 0);   /* game-vector state untouched */
    /* the camera does not give a pair this frame / no depth: the frame of the flag-off build (no xcam8, no T# swap) */
    cam_cap_ok = 0;
    frame(1, 0.f, "cam_nocap");
    ASSERT(!dcb_has(PKT3(0x76, 3, 1), 0x20C, (uint32_t)((uint64_t)(uintptr_t)(g_gpu + g_xcam_off) >> 8)));
    ASSERT(cv_pend_order != cv_sh_order && cv_pend_order != cv_pc_order && cv_pend_order != cv_mv_order);
    printf("C cam_mv on: xcam8 + table + 480x270 FLOAT target in the game-vector slot (decode 1, 0); shadow -> confirmed "
           "after 30 good (gv told), pcnet on A's camera vectors, 15 bad -> shadow (gv told), no capture -> own flow\n");
    /* ---- CAMNET-b ---- */
    cam_cap_ok = 1;
    frames(58, 1, "b_back");                 /* after one drop a new confirmation needs 60 good checks (cam_sh2 was 1) */
    ASSERT(!cv_cam_conf);
    frames(1, 1, "b_back");
    ASSERT(cv_cam_conf && cam_conf_last == 1);
    log_clear();
    /* F1: a still camera (matrix bytes unchanged) over animated cells (grass / water: own flow small and every way):
       shadow probes every 15th frame, never a frozen verdict, stays confirmed */
    cam_static = 100; own_mode = 1;
    frames(200, 2, "f1_still");
    ASSERT(cv_cam_conf && cv_cam_drops == 1u && !seen("frozen-vector checks"));
    /* the matrix changes (a real camera), the image pans: no frozen verdict either */
    cam_static = 0; own_mode = 2;
    frames(100, 2, "f1_live");
    ASSERT(cv_cam_conf && !seen("frozen-vector checks"));
    /* Z1: a frozen matrix while the own flow shows one coherent pan: bad -> shadow */
    cam_static = 100; own_mode = 2;
    for (int i = 0; i < 400 && cv_cam_conf; i++) frame(2, 0.f, "b_frozen");
    ASSERT(!cv_cam_conf && cam_conf_last == 0 && cv_cam_drops == 2u && seen("frozen-vector checks"));
    cam_static = 0; own_mode = 0;
    frames(119, 1, "b_back2");               /* 120 after the 2nd drop */
    ASSERT(!cv_cam_conf);
    frames(1, 1, "b_back2");
    ASSERT(cv_cam_conf);
    cam_cap_ok = 0; log_clear();             /* Z3a: no camera frame for a whole window -> no longer confirmed */
    int calls = cam_conf_calls;
    frames(200, 1, "b_nocam");
    ASSERT(!cv_cam_conf && cam_conf_last == 0 && cam_conf_calls == calls + 1 && seen("no camera frame in a whole window"));
    ASSERT(cv_cam_drops == 2u);
    cam_cap_ok = 1;
    for (int k = 0; k < 3; k++) {            /* Z3b: drops 3, 4, 5 (240 good each) -> off for the session */
        frames(240, 1, "b_cycle");
        ASSERT(cv_cam_conf);
        frames(15, -1, "b_cycle");
        ASSERT(!cv_cam_conf);
    }
    ASSERT(cv_cam_drops == 5u && cv_cam_state == -1 && seen("off for this session"));
    frame(1, 0.f, "b_off");
    ASSERT(!dcb_has(PKT3(0x76, 3, 1), 0x20C, (uint32_t)((uint64_t)(uintptr_t)(g_gpu + g_xcam_off) >> 8)));
    printf("C CAMNET-b: re-confirm needs 60 / 120 / 240 good, frozen vectors -> bad -> shadow, a confirmed camera without "
           "camera frames for a window is unconfirmed (gv told), the 5th drop turns cam_mv off\n");
#endif
    return 0;
}
"""


def harness(on: bool) -> str:
    h = KV.HARNESS
    for a, b in (("static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];",
                  "static uint8_t *work, *gpu, *ctl;"),
                 ("static uint8_t *g_gpu = gpu, *g_work = work;", "static uint8_t *g_gpu, *g_work;"),
                 ("static void *g_pre_work = work;", "static void *g_pre_work;"),
                 ("return n == sizeof(ctl) ? ctl : 0;", "return n == 0x20000u ? ctl : 0;")):
        assert a in h, a
        h = h.replace(a, b)
    tm = KV.TEST_MAIN[:KV.TEST_MAIN.index("int main(void)")]
    decls = KV.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = KV.between("#define PD_DIR", "static const char *pdz_name")
    wide = KV.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    gv_dfg = KV.between("// ---- depth_fg:", "void gv_scan_gate")
    gv_mfg = KV.between("int gv_mvfg_target(", "int gv_scan_only_on(")
    gvc_blk = KV.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    fg_tbl = KV.DESC[KV.DESC.index("static inline void make_t_ex"):KV.DESC.index("static inline void fill_pcopy8_table")]
    funcs = KV.fn("mk_t_target") + KV.fn("mv_score") + KV.fn("mv_collect") + wide + KV.fn("mvfg_pick") + KV.fn("mvw_target")
    return (KV.macro("PKT3") + h + FIXED + fg_tbl + KV.macro("PASS_BARRIER") + KV.macro("SET_PASS") + decls + pstruct +
            funcs + gv_dfg + gv_mfg + gvc_blk + C_STUBS + ("#define CV_CAMMV 1\n" if on else "") + tm + C_MAIN)


def part_c() -> None:
    base_dir = OUT / "base"
    base_dir.mkdir(parents=True, exist_ok=True)
    txt = subprocess.run(["git", "-C", str(ROOT), "show", f"{BASE_SHA}:classic/source/canvas_live.h"], capture_output=True,
                         check=True).stdout
    (base_dir / "canvas_live.h").write_bytes(txt)
    base = run_c("cammv_c_base", harness(False), inc_first=base_dir, defines=("MODE_ON=0",))
    off = run_c("cammv_c_off", harness(True), defines=("MODE_ON=0",))
    on = run_c("cammv_c_on", harness(True), defines=("MODE_ON=1",))
    if "SKIP" in (base, off, on):
        print("C SKIP: no host compiler")
        return
    fb = [l for l in base.splitlines() if l.startswith("F ")]
    fo = [l for l in off.splitlines() if l.startswith("F ")]
    assert len(fb) == len(fo) > 80, (len(fb), len(fo))
    diff = [(a, b) for a, b in zip(fb, fo) if a != b]
    assert not diff, "flag off differs from 768fdb1:\n" + "\n".join(f"{a}\n{b}" for a, b in diff[:6])
    kinds = sorted({l.split()[1] for l in fb})
    print(f"C flag off: {len(fb)} frames ({', '.join(kinds)}), DCB + descriptor table word for word = {BASE_SHA} canvas_live.h")
    fn_ = [l for l in on.splitlines() if l.startswith("F ")]
    assert fn_[:len(fb)] == fb, "cam_mv on, before the flag frames: differs from the base"
    nocap = [l for l in fn_ if l.split()[1] == "cam_nocap"]
    assert nocap
    print("\n".join(l for l in on.splitlines() if l.startswith("C ")))


# ---------------------------------------------------------------- D
D_MAIN = r"""
static int g_camcb, g_zfg, g_scan_done, g_mvfg, g_mv_done, g_mvw_gaveup, g_mv_cvoff, g_cammv;
static volatile int g_cammv_conf;
static struct { int trusted_any; } GCAM;
static struct { volatile uint32_t gen; volatile int ok; uint64_t addr, mem_addr; int mem_good; } Z;
static int z_stale_now(void) { return 0; }
@FNS@
int main(void)
{
    g_camcb = 1; GCAM.trusted_any = 1; g_zfg = 1; Z.gen = 2; Z.ok = 1; Z.addr = 1; Z.mem_addr = 2; g_mvfg = 1; g_mv_done = 1;
    ASSERT(cam_confirmed_holding() == 1);       /* no cam_mv: as before */
    g_cammv = 1;
    ASSERT(cam_confirmed_holding() == 0);       /* cam_mv: not before the canvas check */
    g_cammv_conf = 1;
    ASSERT(cam_confirmed_holding() == 1);
    GCAM.trusted_any = 0;
    ASSERT(cam_confirmed_holding() == 0);
    printf("D SEARCH -> LOCKED: with cam_mv the trusted camera counts only after the canvas check confirms it\n");
    return 0;
}
"""


def part_d() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    m = re.search(r"^static int cam_confirmed_holding\(void\)\n\{", gv, re.M)
    assert m, "cam_confirmed_holding"
    pos, depth = gv.index("{", m.start()) + 1, 1
    while depth:
        depth += (gv[pos] == "{") - (gv[pos] == "}")
        pos += 1
    out = run_c("cammv_d", PRE + D_MAIN.replace("@FNS@", gv[m.start():pos]))
    print(out, end="")


E_MAIN = r"""
#include <stdio.h>
#include "pm4scan.c"
static int g_cammv = 1, g_lock_dummy;
static volatile uint32_t g_lock;
static volatile int g_cammv_conf = 1;
typedef struct { pm4_frame_t pf; pm4_defer_t dq; } camfol_mem_t;
static camfol_mem_t mem, *g_cfm = &mem;
static struct { int dead, said_dead; } CF;
static char lastlog[256];
static void lg(const char *f, ...) { strncpy(lastlog, f, 255); }
static void gvcam_say(const char *s) { (void)s; }
static int camfol_on(void) { return !CF.dead; }
@FNS@
int main(void)
{
    static uint32_t cmd[4][8];
    void *d[3] = { cmd[0], cmd[1], cmd[2] };
    uint32_t sz[3] = { 32, 32, 32 };
    for (int i = 0; i < 200; i++) {          /* 200 submits without a frame end (FG skipped): the list stays bounded */
        cmd[3][0] = (uint32_t)i;
        camfol_defer_locked(3, d, sz);
        ASSERT(mem.dq.n <= PM4_DEFER_MAX && mem.dq.n >= 3u);
    }
    camfol_die("test");
    ASSERT(CF.dead && g_cammv_conf == 0 && strstr(lastlog, "no longer counts for LOCKED"));
    printf("E follow: the command buffer list stays <= %u entries without frame ends, a dead follow clears the LOCKED vote\n",
           PM4_DEFER_MAX);
    return 0;
}
"""


def cut(src: str, head: str) -> str:
    i = src.index(head)
    j = src.index("{", i)
    d = 0
    for k in range(j, len(src)):
        d += (src[k] == "{") - (src[k] == "}")
        if d == 0:
            return src[i:k + 1] + "\n"
    raise RuntimeError(head)


def part_e() -> None:
    cf = (SRC / "camfollow.h").read_text(encoding="utf-8")
    fns = cut(cf, "static void camfol_die(") + cut(cf, "static void camfol_defer_locked(")
    out = run_c("cammv_e", PRE + "#include <string.h>\n#include <stdarg.h>\n" + E_MAIN.replace("@FNS@", fns))
    print(out, end="")
    main_c = (SRC / "main.c").read_text(encoding="utf-8")
    vo = main_c[main_c.index("int32_t sceVideoOutSubmitFlip_hook("):]
    vo = vo[:vo.index("\n}\n")]
    tail = vo[vo.rindex("int32_t vr = HOOK_CONTINUE(sceVideoOutSubmitFlip"):]
    assert "gv_cam_mv_flip();" in tail, "the flip without gv_frame_end must end the follow's frame"
    assert "(++CF.rewalk % 30u) == 0u" in cf and "CF.va_ovr" in cf, "periodic re-resolve of a static camera CB"
    print("E static: the FG-skipped VideoOut flip ends the follow's frame; a static camera CB is re-resolved every 30 captures")


def main() -> None:
    part_ab()
    part_c()
    part_d()
    part_e()
    print("test_cammv: all checks passed")


if __name__ == "__main__":
    main()
