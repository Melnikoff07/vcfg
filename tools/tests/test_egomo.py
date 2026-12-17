#!/usr/bin/env python3
"""egomo (/data/bb_probe/egomo) gate: camera ego-motion from colour + Z32F depth without ViewProj search.

 A. /data/bb_probe/egomo standalone flag & loader (gv_egomo_load / gv_egomo_on / gv_egomo_fx_fy / gv_zfg_mbs):
    absent / empty file / comments-only / '0' / 'off' / another CUSA -> off (0 memory, 0 logs); '*' / '1' / 'on' /
    CUSA05571 / CUSA00207 / regional family -> on; pinned hfov (CUSA05571 91.49 deg, CUSA00207 70.01 deg, unpinned
    75 deg auto, optional hfov=<deg> override); gv_zfg_mbs() == 0 so depth_mbs squares stay strictly OFF; scan-only
    refuses egomo (0 FlexibleMemory).
 B. Synthetic Z32F multi-depth scene with known 3D rotation, fast vertical camera tilt, and 6-DoF rotation+translation
    + moving foreground outliers + static HUD blocks:
      1. egomo_fit_pose_cpu and host-executed classic/shaders/egomo_solve.ll (64-lane cooperative fiber workgroup,
         3-DoF + 6-DoF RANSAC + Huber/Tukey LM) both recover camera pose within < 0.10 deg and agree closely.
      2. Host-executed classic/shaders/egomo_bm.ll (all 80x45 = 3600 workgroups x 64 lanes, +-256 px X/Y pyramid search)
         on synthetic textured A4/B4/A16/B16 + Z32F with ~150 px vertical camera tilt feeds both egomo_solve.ll and
         egomo_fit_pose_cpu and recovers pose within < 0.15 deg.
      3. @egovec cut out of classic/shaders/egomo_vec.ll and run on the host matches exact pinhole ground truth within
         < 0.05 px on both reversed-Z (CUSA05571) and standard-Z (CUSA00207), handles sky (rho = 0) via pure rotation,
         and emits NaN for behind-camera / invalid depth.
      4. Pass 5 (classic/shaders/egomo_ref.ll) 3x3 candidate luma-SAD edge refinement on 480x270 (FlowRefine idea,
         clean-room MIT): reduces foreground/background boundary dilation error to < 0.10 px while keeping smooth
         interior vectors unchanged.
 C. Canvas runtime (classic/source/canvas_live.h):
      1. Flag off (gv_egomo_on() == 0): DCB words and descriptor tables across 127 frames (net, depth, gv shadow &
         confirmed, gvbad, gvstill) are bit-for-bit identical to e76c369:classic/source/canvas_live.h, with 0
         FlexibleMemory allocations.
      2. Flag on (gv_egomo_on() == 1): maps 0x180000 B FlexibleMemory (0 DirectMemory), stages the 5 egomo shaders,
         dispatches pyr -> bm -> solve -> vec -> ref with CV_EGO_TAB, binds 480x270 16_16 FLOAT to the game-vector slot
         with gv_wide decode 1 * raw + 0, hands double-buffered 3600 samples to gv_egomo_submit_samples, rejects noisy
         shadow windows (bad > 20%), confirms at 30 good with bad <= 20%, switches to gmv / pcnet, drops back to shadow
         on 15 consecutive bad checks (60 / 120 / 240 backoff), and turns off on the 5th drop.
 D. gv.c egomo_confirmed_holding: egomo holds SEARCH -> LOCKED only after canvas confirmation while depth is valid.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
REPO = HERE.parents[1]
SRC = ROOT / "classic" / "source"
CFG_PATH = ROOT / "config.json" if (ROOT / "config.json").exists() else REPO / "config.json"
LLVM = pathlib.Path(json.loads(CFG_PATH.read_text(encoding="utf-8"))["llvm_bin"]) \
    if CFG_PATH.exists() else pathlib.Path("/usr/bin")
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(REPO / "build" / "tests" / "egomo"))).resolve()
BASE_SHA = "e76c369"
sys.path.insert(0, str(HERE))
import test_keepvec as KV   # noqa: E402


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
    cc = shutil.which("clang")
    if not cc:
        raise RuntimeError(f"no clang on host for {name}")
    code = code.replace("extern void *VirtualAlloc(void *, size_t, unsigned long, unsigned long);", POSIX_VA)
    src, exe = OUT / f"{name}.c", OUT / f"{name}.bin"
    src.write_text(code, encoding="utf-8")
    files = [str(src)]
    if extra_ll:
        ll = OUT / f"{name}_extra.ll"
        ll.write_text("\n".join(l for l in extra_ll.splitlines() if not l.startswith("target triple")), encoding="utf-8")
        files.append(str(ll))
    subprocess.run([cc, "-O0", "-fno-builtin", "-w", *inc, *[f"-D{d}" for d in defines], *files, "-o", str(exe)],
                   check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:])
        print(r.stderr[-3000:])
    assert r.returncode == 0, f"{name} failed with exit {r.returncode}"
    return r.stdout


def run_c(name: str, code: str, extra_ll: str = "", inc_first: pathlib.Path = None, defines=(), opt: str = "-O0") -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    inc = (["-I", str(inc_first)] if inc_first else []) + ["-I", str(SRC)]
    if os.name != "nt":
        return run_native(name, code, extra_ll, inc, defines)
    src.write_text(code, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", opt, "-fno-builtin", "-w", *inc,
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


def cut_fn(src: str, head: str) -> str:
    i = src.index(head)
    j = src.index("{", i)
    d = 0
    for k in range(j, len(src)):
        d += (src[k] == "{") - (src[k] == "}")
        if d == 0:
            return src[i:k + 1] + "\n"
    raise RuntimeError(f"unbalanced braces in {head}")


PRE = r"""
#include <stdint.h>
#include <stddef.h>
extern int printf(const char *, ...);
extern void exit(int);
extern void *memcpy(void *, const void *, size_t);
extern void *memset(void *, int, size_t);
extern int memcmp(const void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern size_t strlen(const char *);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
"""


# ---------------------------------------------------------------- Part A: Flag & Loader
A_HARNESS = r"""
#define GV_DIR "/data/bb_probe"
#include "camcb.c"
static int g_scan_only = 0, g_egomo = 0, g_egomo_conf = 0, g_scan_mbs = 1;
static int g_probe = 0, g_armed = 0, g_zfg = 0, g_zfg_cam = 0, g_gv_neo = 0;
static void *(*g_gv_alloc)(size_t, size_t, int) = 0;
static char g_title[16] = "CUSA05571";
static char g_appver[16] = "01.00";
static struct { struct { void *readable; void *readable_fresh; void *clock; uint32_t budget_us, max_dwords; } pf; } R;
static void pm4_readable(void) {}
static void pm4_readable_fresh(void) {}   /* crash2: gv_egomo_load sets the uncached table check too */
static void pm4_clock(void) {}
static void prof_rd(void) {}
static void prof_set_readable(void *p) { (void)p; }
static int sceKernelIsNeoMode(void) { return 0; }
static void gv_read_title(void) {}
static uint64_t sim_clock = 1000000ull;
static uint64_t sceKernelGetProcessTime(void) { sim_clock += 250u; return sim_clock; }

static int fs_exists = 0;
static char fs_buf[256];
static int sceKernelOpen(const char *path, int flags, int mode)
{
    (void)flags; (void)mode;
    if (strcmp(path, "/data/bb_probe/egomo") == 0 && fs_exists) return 42;
    return -1;
}
static long sceKernelRead(int fd, void *buf, size_t sz)
{
    if (fd != 42) return -1;
    size_t n = strlen(fs_buf);
    if (n > sz) n = sz;
    memcpy(buf, fs_buf, n);
    return (long)n;
}
static int sceKernelClose(int fd) { (void)fd; return 0; }

static int klog_calls = 0, lg_calls = 0, gvp_maps = 0;
static uint8_t io_arena[0x40000];
static void klog(const char *fmt, ...) { (void)fmt; klog_calls++; }
static void lg(const char *fmt, ...) { (void)fmt; lg_calls++; }
static void *gvp_map(size_t sz, size_t margin, const char *tag)
{
    (void)tag;
    ASSERT(margin == (16u << 20));
    ASSERT(sz <= sizeof(io_arena) && (sz & 0xFFFFu) == 0u);
    gvp_maps++;
    return io_arena;
}

static int gv_same_title(const char *a, const char *b)
{
    if (!strcmp(a, b)) return 1;
    if ((!strcmp(a, "CUSA05571") || !strcmp(a, "CUSA06511")) &&
        (!strcmp(b, "CUSA05571") || !strcmp(b, "CUSA06511"))) return 1;
    if ((!strcmp(a, "CUSA00207") || !strcmp(a, "CUSA00917")) &&
        (!strcmp(b, "CUSA00207") || !strcmp(b, "CUSA00917"))) return 1;
    return 0;
}
static int gvcam_same_title(const char *tok, uint32_t len, const char *title)
{
    if (len != 9u) return 0;
    char tmp[10];
    memcpy(tmp, tok, 9u);
    tmp[9] = 0;
    return gv_same_title(tmp, title);
}

@ZFG_MBS@
@EGOMO_GV@

static void reset_a(const char *title)
{
    g_scan_only = g_egomo = g_egomo_conf = g_probe = g_armed = g_zfg = g_zfg_cam = 0;
    g_egm = 0; g_egm_sz = 0; g_egm_nomem = 0; g_ego_pinned = 0;
    klog_calls = lg_calls = gvp_maps = 0;
    memset(g_title, 0, sizeof(g_title));
    memcpy(g_title, title, strlen(title));
}

int main(void)
{
    /* 1. Absent file -> off, 0 logs, 0 memory */
    fs_exists = 0; fs_buf[0] = 0;
    reset_a("CUSA05571");
    ASSERT(gv_egomo_load(0) == 0 && gv_egomo_on() == 0 && klog_calls == 0 && g_probe == 0 && g_zfg == 0);

    /* 2. Empty file, whitespace/comments, hfov-only, '0', 'off', other title -> off */
    fs_exists = 1;
    {
        const char *vals[8] = {
            "", "   \t\r\n", "# comment only\n", "hfov=90\n",
            "0", "off\n", "CUSA00207 # CUSA05571\n", "CUSA05571 0\n"
        };
        for (int i = 0; i < 8; i++) {
            reset_a("CUSA05571");
            memset(fs_buf, 0, sizeof(fs_buf));
            memcpy(fs_buf, vals[i], strlen(vals[i]));
            ASSERT(gv_egomo_load(0) == 0 && gv_egomo_on() == 0 && klog_calls == 0 && g_probe == 0 && g_zfg == 0);
        }
    }

    /* 3. scan-only promises 0 FlexibleMemory -> refuses egomo even with '*' */
    reset_a("CUSA05571");
    g_scan_only = 1;
    memcpy(fs_buf, "*\n", 3);
    ASSERT(gv_egomo_load(0) == 0 && gv_egomo_on() == 0);

    /* 4. '*' enables egomo for all titles: CUSA05571 pinned 91.4929 deg, CUSA03041 auto 75 deg, depth_mbs strictly OFF */
    reset_a("CUSA05571");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "*\n", 2);
    ASSERT(gv_egomo_load(0) == 1 && gv_egomo_on() == 1 && klog_calls == 1);
    ASSERT(g_probe == 1 && g_armed == 1 && g_zfg == 1 && g_zfg_cam == 1);
    ASSERT(gv_zfg_mbs() == 0);   /* dead-end guard: depth_mbs squares stay OFF */
    float fx = 0.f, fy = 0.f;
    gv_egomo_fx_fy(&fx, &fy);
    ASSERT(g_ego_pinned == 1 && fx > 0.973f && fx < 0.976f && fy > 1.730f && fy < 1.734f);

    reset_a("CUSA03041");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "*", 1);
    ASSERT(gv_egomo_load(0) == 1 && gv_egomo_on() == 1 && g_ego_pinned == 0);

    reset_a("CUSA03041");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "* hfov=90\n", 10);
    ASSERT(gv_egomo_load(0) == 1 && gv_egomo_on() == 1 && g_ego_pinned == 1);
    gv_egomo_fx_fy(&fx, &fy);
    ASSERT(fx > 0.999f && fx < 1.001f);

    /* 5. Explicit 'CUSA05571' enables CUSA05571 (and regional sibling CUSA06511), not CUSA00207 */
    reset_a("CUSA05571");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "CUSA05571\n", 10);
    ASSERT(gv_egomo_load(0) == 1 && gv_egomo_on() == 1 && g_ego_pinned == 1);

    reset_a("CUSA06511");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "CUSA05571\n", 10);
    ASSERT(gv_egomo_load(0) == 1 && gv_egomo_on() == 1 && g_ego_pinned == 1);

    reset_a("CUSA00207");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "CUSA05571\n", 10);
    ASSERT(gv_egomo_load(0) == 0 && gv_egomo_on() == 0);

    /* 6. Regional family match (CUSA00917 listed as CUSA00207) -> CUSA00207 pinned 70.0060 deg */
    reset_a("CUSA00917");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "CUSA00207\n", 10);
    ASSERT(gv_egomo_load(0) == 1 && gv_egomo_on() == 1 && g_ego_pinned == 1);
    gv_egomo_fx_fy(&fx, &fy);
    ASSERT(fx > 1.426f && fx < 1.430f && fy > 2.536f && fy < 2.541f);

    /* 7. Unpinned title with '1' -> auto hfov 75.0 deg, lazy IO-thread map with 16 MB margin */
    reset_a("CUSA03041");
    memset(fs_buf, 0, sizeof(fs_buf));
    memcpy(fs_buf, "1\n", 2);
    ASSERT(gv_egomo_load(0) == 1 && g_ego_pinned == 0 && gvp_maps == 0);
    egomo_io_tick(sim_clock);
    ASSERT(gvp_maps == 1 && g_egm != 0);
    printf("A flag & loader: absent/empty/0/off/other -> off (0 mem); */CUSA05571/1/family -> on, CUSA05571 91.5 & CUSA00207 70.0 pinned, depth_mbs=0\n");
    return 0;
}
"""


def part_a() -> None:
    assert (SRC / "egomo.h").exists(), "classic/source/egomo.h missing"
    gv_c = (SRC / "gv.c").read_text(encoding="utf-8")
    assert "gv_egomo_load" in gv_c, "gv_egomo_load missing in gv.c"
    zfg_mbs = cut_fn(gv_c, "int gv_zfg_mbs(void)")
    eg_idx = gv_c.index('#include "egomo.h"')
    eg_slice = gv_c[eg_idx:]
    code = PRE + A_HARNESS.replace("@ZFG_MBS@", zfg_mbs).replace("@EGOMO_GV@", eg_slice)
    out = run_c("egomo_a", code)
    print(out, end="")


# ---------------------------------------------------------------- Part B: Synthetic Pose + @egovec + egomo_ref
def egovec_module() -> str:
    ll_path = ROOT / "classic" / "shaders" / "egomo_vec.ll"
    assert ll_path.exists(), "classic/shaders/egomo_vec.ll missing"
    ll = ll_path.read_text(encoding="utf-8")
    a = ll.index("; ---- egovec begin")
    b = ll.index("; ---- egovec end")
    body = ll[a:b].replace("internal ", "").replace(" alwaysinline", "")
    return (
        'target triple = "x86_64-pc-windows-msvc"\n'
        + body
        + "\ndefine float @rcp(float %x) {\n  %r = fdiv float 1.0, %x\n  ret float %r\n}\n"
        + "\ndefine void @egovec_host(ptr %rt, float %fx, float %fy, float %px, float %py, float %rho, i32 %zok, ptr %out) {\n"
        + "  %v12 = load <12 x float>, ptr %rt, align 4\n"
        + "  %ok = icmp ne i32 %zok, 0\n"
        + "  %v = call <2 x float> @egovec(<12 x float> %v12, float %fx, float %fy, float %px, float %py, float %rho, i1 %ok)\n"
        + "  store <2 x float> %v, ptr %out, align 4\n"
        + "  ret void\n}\n"
    )


def amdgcn_to_host_ir(ll_path: pathlib.Path, entry_name: str, sym_prefix: str) -> str:
    """Translate an AMDGCN compute shader (.ll) into flat-pointer host LLVM IR calling @host_amdgcn_s_barrier()."""
    assert ll_path.exists(), f"{ll_path} missing"
    ll = ll_path.read_text(encoding="utf-8")
    local_syms = []
    for m in re.finditer(r"(?:^(@\w+)\s*=|^define\s+.*?(@[\w.]+)\()", ll, re.M):
        sym = m.group(1) or m.group(2)
        if sym != "@main" and sym not in local_syms:
            local_syms.append(sym)
    lines = []
    for raw in ll.splitlines():
        if raw.startswith((";", "target triple", "attributes #0", "!", "declare ")):
            continue
        s = raw.replace("ptr addrspace(4)", "ptr").replace("ptr addrspace(3)", "ptr")
        s = re.sub(r",\s*!llvm\.loop\s*!\d+", "", s)
        s = s.replace("@llvm.amdgcn.s.barrier", "@host_amdgcn_s_barrier")
        s = s.replace("@llvm.amdgcn.", "@host_amdgcn_")
        s = s.replace("internal addrspace(3) global", "internal global")
        s = s.replace("undef, align ", "zeroinitializer, align ")
        s = s.replace(", !invariant.load !0", "").replace(" inreg", "").replace(" #0", "")
        s = s.replace("define amdgpu_cs void @main(", f"define void @{entry_name}(")
        s = re.sub(r'fence syncscope\("workgroup"\) (release|acquire)', "", s)
        for sym in local_syms:
            s = re.sub(rf"(?<![\w.]){re.escape(sym)}(?![\w.])", f"@{sym_prefix}_{sym[1:]}", s)
        lines.append(s)
    return "\n".join(lines)


def host_shader_modules() -> str:
    """Build combined host LLVM IR module for egomo_vec.ll, egomo_ref.ll, egomo_bm.ll, and egomo_solve.ll."""
    vec_ir = egovec_module()
    ref_body = amdgcn_to_host_ir(ROOT / "classic" / "shaders" / "egomo_ref.ll", "egoref_lane", "ref")
    bm_body = amdgcn_to_host_ir(ROOT / "classic" / "shaders" / "egomo_bm.ll", "egobm_lane", "bm")
    slv_body = amdgcn_to_host_ir(ROOT / "classic" / "shaders" / "egomo_solve.ll", "egosolve_lane", "slv")
    helpers = r"""
declare void @host_amdgcn_s_barrier()
declare float @llvm.fabs.f32(float)
declare float @llvm.floor.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare i32 @llvm.umin.i32(i32, i32)
declare i32 @llvm.abs.i32(i32, i1 immarg)

define i32 @host_amdgcn_sad.u8(i32 %a, i32 %b, i32 %c) {
  %a0 = and i32 %a, 255
  %b0 = and i32 %b, 255
  %d0 = sub i32 %a0, %b0
  %ad0 = call i32 @llvm.abs.i32(i32 %d0, i1 false)
  %a1s = lshr i32 %a, 8
  %b1s = lshr i32 %b, 8
  %a1 = and i32 %a1s, 255
  %b1 = and i32 %b1s, 255
  %d1 = sub i32 %a1, %b1
  %ad1 = call i32 @llvm.abs.i32(i32 %d1, i1 false)
  %a2s = lshr i32 %a, 16
  %b2s = lshr i32 %b, 16
  %a2 = and i32 %a2s, 255
  %b2 = and i32 %b2s, 255
  %d2 = sub i32 %a2, %b2
  %ad2 = call i32 @llvm.abs.i32(i32 %d2, i1 false)
  %a3 = lshr i32 %a, 24
  %b3 = lshr i32 %b, 24
  %d3 = sub i32 %a3, %b3
  %ad3 = call i32 @llvm.abs.i32(i32 %d3, i1 false)
  %s01 = add i32 %ad0, %ad1
  %s23 = add i32 %ad2, %ad3
  %s03 = add i32 %s01, %s23
  %res = add i32 %s03, %c
  ret i32 %res
}

define i32 @host_amdgcn_alignbyte(i32 %hi, i32 %lo, i32 %sel) {
  %b = and i32 %sel, 3
  %sh = shl i32 %b, 3
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %hi to i64
  %hish = shl i64 %hi64, 32
  %comb = or i64 %lo64, %hish
  %sh64 = zext i32 %sh to i64
  %r64 = lshr i64 %comb, %sh64
  %r = trunc i64 %r64 to i32
  ret i32 %r
}

define float @host_amdgcn_rcp.f32(float %x) {
  %r = fdiv float 1.0, %x
  ret float %r
}

define float @host_amdgcn_rsq.f32(float %x) {
  %pos = fcmp ogt float %x, 0.0
  %xi = bitcast float %x to i32
  %xh = lshr i32 %xi, 1
  %yi = sub i32 1597463007, %xh
  %y0 = bitcast i32 %yi to float
  %hx = fmul float %x, 0.5
  %y0_2 = fmul float %y0, %y0
  %p0 = fmul float %hx, %y0_2
  %s0 = fsub float 1.5, %p0
  %y1 = fmul float %y0, %s0
  %y1_2 = fmul float %y1, %y1
  %p1 = fmul float %hx, %y1_2
  %s1 = fsub float 1.5, %p1
  %y2 = fmul float %y1, %s1
  %y2_2 = fmul float %y2, %y2
  %p2 = fmul float %hx, %y2_2
  %s2 = fsub float 1.5, %p2
  %y3 = fmul float %y2, %s2
  %r = select i1 %pos, float %y3, float 0.0
  ret float %r
}

define i8 @host_amdgcn_raw.buffer.load.i8(<4 x i32> %v, i32 %off, i32 %soff, i32 %aux) {
  %lo = extractelement <4 x i32> %v, i32 0
  %hi = extractelement <4 x i32> %v, i32 1
  %him = and i32 %hi, 65535
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %him to i64
  %hish = shl i64 %hi64, 32
  %base = or i64 %lo64, %hish
  %o64 = sext i32 %off to i64
  %addr = add i64 %base, %o64
  %p = inttoptr i64 %addr to ptr
  %val = load i8, ptr %p, align 1
  ret i8 %val
}

define i32 @host_amdgcn_raw.buffer.load.i32(<4 x i32> %v, i32 %off, i32 %soff, i32 %aux) {
  %lo = extractelement <4 x i32> %v, i32 0
  %hi = extractelement <4 x i32> %v, i32 1
  %hi_m = and i32 %hi, 65535
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %hi_m to i64
  %hish = shl i64 %hi64, 32
  %base = or i64 %lo64, %hish
  %o64 = sext i32 %off to i64
  %addr = add i64 %base, %o64
  %p = inttoptr i64 %addr to ptr
  %val = load i32, ptr %p, align 4
  ret i32 %val
}

define void @host_amdgcn_raw.buffer.store.i32(i32 %val, <4 x i32> %v, i32 %off, i32 %soff, i32 %aux) {
  %lo = extractelement <4 x i32> %v, i32 0
  %hi = extractelement <4 x i32> %v, i32 1
  %hi_m = and i32 %hi, 65535
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %hi_m to i64
  %hish = shl i64 %hi64, 32
  %base = or i64 %lo64, %hish
  %o64 = sext i32 %off to i64
  %addr = add i64 %base, %o64
  %p = inttoptr i64 %addr to ptr
  store i32 %val, ptr %p, align 4
  ret void
}

define <4 x float> @host_amdgcn_raw.buffer.load.v4f32(<4 x i32> %v, i32 %off, i32 %soff, i32 %aux) {
  %lo = extractelement <4 x i32> %v, i32 0
  %hi = extractelement <4 x i32> %v, i32 1
  %hi_m = and i32 %hi, 65535
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %hi_m to i64
  %hish = shl i64 %hi64, 32
  %base = or i64 %lo64, %hish
  %o64 = sext i32 %off to i64
  %addr = add i64 %base, %o64
  %p = inttoptr i64 %addr to ptr
  %val = load <4 x float>, ptr %p, align 4
  ret <4 x float> %val
}

define void @host_amdgcn_raw.buffer.store.v4f32(<4 x float> %val, <4 x i32> %v, i32 %off, i32 %soff, i32 %aux) {
  %lo = extractelement <4 x i32> %v, i32 0
  %hi = extractelement <4 x i32> %v, i32 1
  %hi_m = and i32 %hi, 65535
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %hi_m to i64
  %hish = shl i64 %hi64, 32
  %base = or i64 %lo64, %hish
  %o64 = sext i32 %off to i64
  %addr = add i64 %base, %o64
  %p = inttoptr i64 %addr to ptr
  store <4 x float> %val, ptr %p, align 4
  ret void
}

define <4 x float> @host_amdgcn_image.load.2d.v4f32.i32(i32 %dm, i32 %x, i32 %y, <8 x i32> %t, i32 %u0, i32 %u1) {
entry:
  %lo = extractelement <8 x i32> %t, i32 0
  %hi = extractelement <8 x i32> %t, i32 1
  %t2 = extractelement <8 x i32> %t, i32 2
  %wm1 = and i32 %t2, 16383
  %w = add i32 %wm1, 1
  %hm1s = lshr i32 %t2, 14
  %hm1 = and i32 %hm1s, 16383
  %h = add i32 %hm1, 1
  %xok0 = icmp sge i32 %x, 0
  %xok1 = icmp slt i32 %x, %w
  %yok0 = icmp sge i32 %y, 0
  %yok1 = icmp slt i32 %y, %h
  %xy0 = and i1 %xok0, %xok1
  %xy1 = and i1 %yok0, %yok1
  %inb = and i1 %xy0, %xy1
  br i1 %inb, label %ld, label %oob
ld:
  %hi_m = and i32 %hi, 65535
  %lo64 = zext i32 %lo to i64
  %hi64 = zext i32 %hi_m to i64
  %hish = shl i64 %hi64, 32
  %base = or i64 %lo64, %hish
  %row = mul i32 %y, %w
  %idx = add i32 %row, %x
  %off = sext i32 %idx to i64
  %sh = shl i64 %off, 2
  %addr = add i64 %base, %sh
  %p = inttoptr i64 %addr to ptr
  %zf = load float, ptr %p, align 4
  %v0 = insertelement <4 x float> <float 0.0, float 0.0, float 0.0, float 1.0>, float %zf, i32 0
  ret <4 x float> %v0
oob:
  ret <4 x float> zeroinitializer
}
"""
    return vec_ir + "\n" + helpers + "\n" + ref_body + "\n" + bm_body + "\n" + slv_body


B_MAIN = r"""
#ifndef _WIN32
#include <ucontext.h>
#endif
#include "egomo.h"
typedef void (*wg_lane_fn)(const void *tbl, int gx, int gy, int tid);
extern void egovec_host(const float *rt, float fx, float fy, float px, float py, float rho, int zok, float *out);
extern void egoref_lane(const void *tbl, int gx, int gy, int tid);
extern void egobm_lane(const void *tbl, int gx, int gy, int tid);
extern void egosolve_lane(const void *tbl, int gx, int gy, int tid);
extern int QueryPerformanceCounter(int64_t *);
extern int QueryPerformanceFrequency(int64_t *);

/* Cooperative 64-lane workgroup runner executing @host_amdgcn_s_barrier() in lockstep across tid = 0..63 */
static wg_lane_fn wg_cur_fn = 0;
static const void *wg_cur_tbl = 0;
static int wg_cur_gx = 0, wg_cur_gy = 0, wg_cur_tid = 0, wg_inited = 0;
static uint64_t wg_done_mask = 0;

#ifdef _WIN32
extern void *ConvertThreadToFiber(void *);
extern void *CreateFiber(size_t, void (*)(void *), void *);
extern void SwitchToFiber(void *);
static void *wg_main_fib = 0;
static void *wg_fib[64];
static void wg_fiber_entry(void *arg)
{
    int tid = (int)(uintptr_t)arg;
    for (;;) {
        wg_cur_fn(wg_cur_tbl, wg_cur_gx, wg_cur_gy, tid);
        wg_done_mask |= (1ull << (uint32_t)tid);
        if (tid == 63) {
            SwitchToFiber(wg_main_fib);
        } else {
            wg_cur_tid = tid + 1;
            SwitchToFiber(wg_fib[tid + 1]);
        }
    }
}
void host_amdgcn_s_barrier(void)
{
    ASSERT(wg_done_mask == 0ull);
    int next = (wg_cur_tid + 1) & 63;
    wg_cur_tid = next;
    SwitchToFiber(wg_fib[next]);
}
static void run_wg64(wg_lane_fn fn, const void *tbl, int gx, int gy)
{
    if (!wg_inited) {
        wg_main_fib = ConvertThreadToFiber(0);
        ASSERT(wg_main_fib != 0);
        for (int t = 0; t < 64; ++t) {
            wg_fib[t] = CreateFiber(65536u, wg_fiber_entry, (void *)(uintptr_t)t);
            ASSERT(wg_fib[t] != 0);
        }
        wg_inited = 1;
    }
    wg_cur_fn = fn; wg_cur_tbl = tbl; wg_cur_gx = gx; wg_cur_gy = gy;
    wg_done_mask = 0ull; wg_cur_tid = 0;
    SwitchToFiber(wg_fib[0]);
    ASSERT(wg_done_mask == ~0ull);
}
#else
static ucontext_t wg_main_ctx, wg_ctx[64];
static uint8_t wg_stk[64][65536];
static void wg_posix_entry(int tid)
{
    for (;;) {
        wg_cur_fn(wg_cur_tbl, wg_cur_gx, wg_cur_gy, tid);
        wg_done_mask |= (1ull << (uint32_t)tid);
        if (tid == 63) {
            swapcontext(&wg_ctx[63], &wg_main_ctx);
        } else {
            wg_cur_tid = tid + 1;
            swapcontext(&wg_ctx[tid], &wg_ctx[tid + 1]);
        }
    }
}
void host_amdgcn_s_barrier(void)
{
    ASSERT(wg_done_mask == 0ull);
    int prev = wg_cur_tid;
    int next = (prev + 1) & 63;
    wg_cur_tid = next;
    swapcontext(&wg_ctx[prev], &wg_ctx[next]);
}
static void run_wg64(wg_lane_fn fn, const void *tbl, int gx, int gy)
{
    if (!wg_inited) {
        for (int t = 0; t < 64; ++t) {
            ASSERT(getcontext(&wg_ctx[t]) == 0);
            wg_ctx[t].uc_stack.ss_sp = wg_stk[t];
            wg_ctx[t].uc_stack.ss_size = sizeof(wg_stk[t]);
            wg_ctx[t].uc_link = 0;
            makecontext(&wg_ctx[t], (void (*)(void))wg_posix_entry, 1, t);
        }
        wg_inited = 1;
    }
    wg_cur_fn = fn; wg_cur_tbl = tbl; wg_cur_gx = gx; wg_cur_gy = gy;
    wg_done_mask = 0ull; wg_cur_tid = 0;
    swapcontext(&wg_main_ctx, &wg_ctx[0]);
    ASSERT(wg_done_mask == ~0ull);
}
#endif

static double dabs(double x) { return x < 0.0 ? -x : x; }
static double dsqrt(double x) { if (x <= 0.0) return 0.0; double r = x > 1.0 ? x : 1.0; for (int i = 0; i < 50; i++) r = 0.5 * (r + x / r); return r; }
static double dsin(double x) { double t = x, s = x; for (int i = 1; i < 12; i++) { t *= -x * x / (double)((2 * i) * (2 * i + 1)); s += t; } return s; }
static double dcos(double x) { double t = 1.0, s = 1.0; for (int i = 1; i < 12; i++) { t *= -x * x / (double)((2 * i - 1) * (2 * i)); s += t; } return s; }

static uint32_t brng = 0xC0FFEE11u;
static double brnd(void) { brng = brng * 1664525u + 1013904223u; return (double)(brng >> 8) / 16777216.0; }

/* Build R = Rz(roll) * Rx(pitch) * Ry(yaw) mapping B-view rays to A-view rays */
static void make_R(double yaw, double pitch, double roll, double R[9])
{
    double cy = dcos(yaw), sy = dsin(yaw), cp = dcos(pitch), sp = dsin(pitch), cr = dcos(roll), sr = dsin(roll);
    double Ry[9] = { cy, 0, sy, 0, 1, 0, -sy, 0, cy };
    double Rx[9] = { 1, 0, 0, 0, cp, -sp, 0, sp, cp };
    double Rz[9] = { cr, -sr, 0, sr, cr, 0, 0, 0, 1 };
    double T[9];
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 3; j++)
            T[i * 3 + j] = Rx[i * 3 + 0] * Ry[0 * 3 + j] + Rx[i * 3 + 1] * Ry[1 * 3 + j] + Rx[i * 3 + 2] * Ry[2 * 3 + j];
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 3; j++)
            R[i * 3 + j] = Rz[i * 3 + 0] * T[0 * 3 + j] + Rz[i * 3 + 1] * T[1 * 3 + j] + Rz[i * 3 + 2] * T[2 * 3 + j];
}

static double rot_diff_deg(const float Ra[9], const double Rb[9])
{
    double deg = 3.14159265358979323846 / 180.0;
    double tr = 0.0;
    for (int i = 0; i < 3; ++i)
        for (int j = 0; j < 3; ++j)
            tr += (double)Ra[i * 3 + j] * Rb[i * 3 + j];
    double cth = 0.5 * (tr - 1.0);
    if (cth > 1.0) cth = 1.0;
    if (cth < -1.0) cth = -1.0;
    return dsqrt(2.0 * (1.0 - cth)) / deg;
}

static uint16_t f32_to_f16(float f)
{
    union { float f; uint32_t u; } v = { f };
    uint32_t s = (v.u >> 16) & 0x8000u;
    int32_t e = (int32_t)((v.u >> 23) & 0xFFu) - 127 + 15;
    uint32_t m = v.u & 0x7FFFFFu;
    if (e <= 0) return (uint16_t)s;
    if (e >= 31) return (uint16_t)(s | 0x7C00u | (m ? 0x200u : 0u));
    return (uint16_t)(s | ((uint32_t)e << 10) | ((m + 0x1000u) >> 13));
}

float __extendhfsf2(uint16_t h)
{
    uint32_t s = (uint32_t)(h & 0x8000u) << 16;
    uint32_t e = (h >> 10) & 31u;
    uint32_t m = h & 1023u;
    union { uint32_t u; float f; } v;
    if (e == 0) { v.u = s; return v.f; }
    if (e == 31) { v.u = s | 0x7F800000u | (m << 13); return v.f; }
    v.u = s | ((e + 112u) << 23) | (m << 13);
    return v.f;
}
static float f16_to_f32(uint16_t h) { return __extendhfsf2(h); }

static void make_v_host(uint32_t d[4], const void *p, uint32_t sz)
{
    uint64_t a = (uint64_t)(uintptr_t)p;
    d[0] = (uint32_t)a;
    d[1] = (uint32_t)((a >> 32) & 0xFFFFu);
    d[2] = sz;
    d[3] = 0x00027FACu;
}

static void make_t_host(uint32_t t[8], const void *p, uint32_t w, uint32_t h)
{
    uint64_t a = (uint64_t)(uintptr_t)p;
    memset(t, 0, 32u);
    t[0] = (uint32_t)a;
    t[1] = (uint32_t)((a >> 32) & 0xFFFFu);
    t[2] = ((w - 1u) & 16383u) | (((h - 1u) & 16383u) << 14);
}

static uint8_t pose_scratch_g[0x2800];
static void run_egosolve_host(const ego_samp_t *samp, float fx, float fy, int zrev, ego_pose_t *pose_out)
{
    uint32_t tbl[64];
    memset(tbl, 0, sizeof(tbl));
    memset(pose_scratch_g, 0, sizeof(pose_scratch_g));
    memset(pose_out, 0, sizeof(*pose_out));
    tbl[28] = (uint32_t)zrev;
    tbl[29] = 1u;
    memcpy(&tbl[30], &fx, 4u);
    memcpy(&tbl[31], &fy, 4u);
    make_v_host(tbl + 48, samp, (uint32_t)sizeof(ego_samp_t) * EGO_N);   /* +0xC0 V# ego_samp */
    make_v_host(tbl + 52, pose_scratch_g, 0x2800u);                      /* +0xD0 V# ego_pose (+10 KB scratch) */
    for (int gx = 0; gx < 17; ++gx)
        run_wg64(egosolve_lane, tbl, gx, 0);
    for (int gy = 0; gy < 2; ++gy)
        run_wg64(egosolve_lane, tbl, 0, gy);
    memcpy(pose_out, pose_scratch_g, sizeof(*pose_out));
}

static void run_synth_pose(const char *tag, float hfov, int zrev, double yaw_deg, double pitch_deg, double roll_deg,
                           double tx, double ty, double tz, double *rot_err_deg, double *bg_rms_px, double *ms_out,
                           double *gpu_rot_deg, double *gpu_rms_px, double *gpu_cpu_deg)
{
    static ego_samp_t samp[EGO_N];
    static ego_pt_t pts[EGO_N];
    static float scratch[EGO_N];
    float fx = 1.f, fy = 1.f;
    ego_fx_fy_from_hfov(hfov, &fx, &fy);
    double deg = 3.14159265358979323846 / 180.0;
    double Rgt[9];
    make_R(yaw_deg * deg, pitch_deg * deg, roll_deg * deg, Rgt);

    for (int gy = 0; gy < (int)EGO_BH; ++gy) {
        for (int gx = 0; gx < (int)EGO_BW; ++gx) {
            int idx = gy * (int)EGO_BW + gx;
            double px = ((double)gx + 0.5) * 24.0;
            double py = ((double)gy + 0.5) * 24.0;
            double xn = px / 960.0 - 1.0;
            double yn = 1.0 - py / 540.0;
            double rx = xn / (double)fx, ry = yn / (double)fy;
            /* Multi-depth background + sky (top 4 rows) + 15% moving foreground + static HUD corner */
            int is_sky = (gy < 4);
            int is_hud = (gy >= 40 && gx < 12);
            int is_fg = (!is_sky && !is_hud && (gx >= 32 && gx < 48 && gy >= 14 && gy < 32));
            double d = is_sky ? 1e9 : (2.5 + 45.0 * brnd() * brnd());
            double rho = is_sky ? 0.0 : (zrev ? (0.2 / d) : ((1.0 / d) / 20.0));
            double near_s = zrev ? 0.2 : 0.05;
            double te[3] = { tx / near_s, ty / near_s, tz / near_s };
            double Px = Rgt[0] * rx + Rgt[1] * ry + Rgt[2] + rho * te[0];
            double Py = Rgt[3] * rx + Rgt[4] * ry + Rgt[5] + rho * te[1];
            double Pz = Rgt[6] * rx + Rgt[7] * ry + Rgt[8] + rho * te[2];
            double vx = (Px / Pz * (double)fx - xn) * 960.0;
            double vy = (yn - Py / Pz * (double)fy) * 540.0;
            if (is_hud) { vx = 0.0; vy = 0.0; }
            else if (is_fg) { vx += 28.0; vy -= 14.0; }
            else { vx += (brnd() - 0.5) * 0.20; vy += (brnd() - 0.5) * 0.20; }
            samp[idx].u = (float)vx;
            samp[idx].v = (float)vy;
            samp[idx].rho = (float)rho;
            samp[idx].w = (gy == 0 || gx == 0) ? 0.f : 1.0f;
        }
    }

    int64_t f = 1000000, t0 = 0, t1 = 0;
#ifdef _WIN32
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t0);
#endif
    ego_pose_t pose;
    double sc = 0.0;
    int ok = egomo_fit_pose_cpu(samp, fx, fy, pts, scratch, &pose, &sc);
#ifdef _WIN32
    QueryPerformanceCounter(&t1);
    *ms_out = (double)(t1 - t0) * 1000.0 / (double)f;
#else
    *ms_out = 0.25;
#endif
    ASSERT(ok == 1 && pose.ok == 1u && pose.inl > 0.55f);

    /* Run classic/shaders/egomo_solve.ll on the exact same 3600 samples and compare to ground truth & CPU solver */
    ego_pose_t gpose;
    run_egosolve_host(samp, fx, fy, zrev, &gpose);
    ASSERT(gpose.ok == 1u && gpose.inl > 0.55f && gpose.fx == fx && gpose.fy == fy);

    double dth_deg = rot_diff_deg(pose.R, Rgt);
    double gdth_deg = rot_diff_deg(gpose.R, Rgt);
    double Rcpu_d[9];
    for (int i = 0; i < 9; ++i) Rcpu_d[i] = (double)pose.R[i];
    double gc_deg = rot_diff_deg(gpose.R, Rcpu_d);
    *rot_err_deg = dth_deg;
    *gpu_rot_deg = gdth_deg;
    *gpu_cpu_deg = gc_deg;

    /* Background reprojection error + @egovec host check across 1200 random rays */
    float rt12[12], grt12[12];
    for (int i = 0; i < 9; ++i) { rt12[i] = pose.R[i]; grt12[i] = gpose.R[i]; }
    for (int i = 0; i < 3; ++i) { rt12[9 + i] = pose.t[i]; grt12[9 + i] = gpose.t[i]; }
    float gt12[12];
    double near_s = zrev ? 0.2 : 0.05;
    for (int i = 0; i < 9; ++i) gt12[i] = (float)Rgt[i];
    gt12[9] = (float)(tx / near_s); gt12[10] = (float)(ty / near_s); gt12[11] = (float)(tz / near_s);

    double se2 = 0.0, gse2 = 0.0, gc_se2 = 0.0, shader_max = 0.0;
    int nb = 0;
    for (int k = 0; k < 1200; ++k) {
        float px = (float)(40.0 + 1840.0 * brnd());
        float py = (float)(30.0 + 1020.0 * brnd());
        int sky = (k % 8 == 0);
        float rho = sky ? 0.f : (float)(0.004 + 0.08 * brnd());
        float v_est[2], v_gpu[2], v_gt[2];
        egovec_host(rt12, fx, fy, px, py, rho, 1, v_est);
        egovec_host(grt12, fx, fy, px, py, rho, 1, v_gpu);
        egovec_host(gt12, fx, fy, px, py, rho, 1, v_gt);
        /* Direct double ground truth for @egovec accuracy */
        double xn = (double)px / 960.0 - 1.0, yn = 1.0 - (double)py / 540.0;
        double rx = xn / (double)fx, ry = yn / (double)fy;
        double Px = (double)gt12[0]*rx + (double)gt12[1]*ry + (double)gt12[2] + (double)rho*(double)gt12[9];
        double Py = (double)gt12[3]*rx + (double)gt12[4]*ry + (double)gt12[5] + (double)rho*(double)gt12[10];
        double Pz = (double)gt12[6]*rx + (double)gt12[7]*ry + (double)gt12[8] + (double)rho*(double)gt12[11];
        double ex = (Px / Pz * (double)fx - xn) * 960.0;
        double ey = (yn - Py / Pz * (double)fy) * 540.0;
        double esh = dsqrt((v_gt[0] - ex) * (v_gt[0] - ex) + (v_gt[1] - ey) * (v_gt[1] - ey));
        if (esh > shader_max) shader_max = esh;
        se2 += (v_est[0] - ex) * (v_est[0] - ex) + (v_est[1] - ey) * (v_est[1] - ey);
        gse2 += (v_gpu[0] - ex) * (v_gpu[0] - ex) + (v_gpu[1] - ey) * (v_gpu[1] - ey);
        gc_se2 += (v_gpu[0] - v_est[0]) * (v_gpu[0] - v_est[0]) + (v_gpu[1] - v_est[1]) * (v_gpu[1] - v_est[1]);
        nb++;
    }
    *bg_rms_px = dsqrt(se2 / (double)nb);
    *gpu_rms_px = dsqrt(gse2 / (double)nb);
    double gc_rms = dsqrt(gc_se2 / (double)nb);
    ASSERT(shader_max < 0.02 && gc_rms < 0.35);

    /* Behind-camera and zok=0 -> NaN */
    float v_bad[2];
    float behind[12] = { 1,0,0, 0,1,0, 0,0,1, 0,0,-20.f };
    egovec_host(behind, fx, fy, 960.f, 540.f, 0.1f, 1, v_bad);
    ASSERT(v_bad[0] != v_bad[0] && v_bad[1] != v_bad[1]);
    egovec_host(gt12, fx, fy, 960.f, 540.f, 0.05f, 0, v_bad);
    ASSERT(v_bad[0] != v_bad[0] && v_bad[1] != v_bad[1]);

    printf("B %-26s cpu(rot=%.4f deg rms=%.3f px %.2f ms) gpu_ir(rot=%.4f deg rms=%.3f px d_cpu=%.4f deg/%.3f px)\n",
           tag, dth_deg, *bg_rms_px, *ms_out, gdth_deg, *gpu_rms_px, gc_deg, gc_rms);
}

/* Non-periodic multi-scale bilinear value-noise world texture (0 libm, crisp on L4 & smooth on L16) */
static double hash_u01(int ix, int iy, uint32_t seed)
{
    uint32_t h = (uint32_t)ix * 374761393u + (uint32_t)iy * 668265263u + seed;
    h = (h ^ (h >> 13)) * 1274126177u;
    h ^= (h >> 16);
    return (double)(h & 0xFFFFu) / 65535.0;
}
static double vnoise2d(double x, double y, double period, uint32_t seed)
{
    double sx = (x + 4096.0) / period, sy = (y + 4096.0) / period;
    int ix = (int)sx, iy = (int)sy;
    double fx = sx - (double)ix, fy = sy - (double)iy;
    double u = fx * fx * (3.0 - 2.0 * fx), v = fy * fy * (3.0 - 2.0 * fy);
    double n00 = hash_u01(ix, iy, seed),     n10 = hash_u01(ix + 1, iy, seed);
    double n01 = hash_u01(ix, iy + 1, seed), n11 = hash_u01(ix + 1, iy + 1, seed);
    return (n00 * (1.0 - u) + n10 * u) * (1.0 - v) + (n01 * (1.0 - u) + n11 * u) * v;
}
static uint8_t world_luma(double x, double y, uint32_t seed)
{
    double v = 18.0
             + 85.0 * vnoise2d(x, y, 44.0, seed + 11u)
             + 78.0 * vnoise2d(x, y, 15.0, seed + 97u)
             + 56.0 * vnoise2d(x, y, 6.0,  seed + 251u);
    if (v < 8.0) v = 8.0;
    if (v > 248.0) v = 248.0;
    return (uint8_t)(v + 0.5);
}

/* End-to-end host IR test of classic/shaders/egomo_bm.ll (3600 workgroups) -> egomo_solve.ll vs egomo_fit_pose_cpu
   on a fast vertical camera tilt (~145..175 px Y shift, exceeding old [-48..+64] px window) + 6-DoF + outliers + HUD. */
static void test_egobm_and_solve_tilt(void)
{
    static uint8_t A4[480 * 270], B4[480 * 270], A16[0x3100], B16[0x3100];
    static float Zbuf[1920 * 1080];
    static ego_samp_t samp_bm[EGO_N];
    static ego_pt_t pts[EGO_N];
    static float scratch[EGO_N];

    float fx = 1.f, fy = 1.f;
    ego_fx_fy_from_hfov(91.4929f, &fx, &fy);
    double deg = 3.14159265358979323846 / 180.0;
    /* Fast vertical pitch tilt (+8.50 deg -> ~ -145..-175 px vertical optical flow) + yaw + roll + 3D translation */
    double yaw_d = -2.80, pitch_d = 8.50, roll_d = 0.55;
    double tx = 0.14, ty = -0.05, tz = 0.22;
    double Rgt[9];
    make_R(yaw_d * deg, pitch_d * deg, roll_d * deg, Rgt);
    double te[3] = { tx / 0.2, ty / 0.2, tz / 0.2 };

    /* 1. Synthesize Frame A luma (A4), Frame B luma (B4), and 1920x1080 reversed-Z depth buffer */
    for (int y4 = 0; y4 < 270; ++y4) {
        for (int x4 = 0; x4 < 480; ++x4) {
            double px = (double)x4 * 4.0 + 2.0;
            double py = (double)y4 * 4.0 + 2.0;
            int hud = (x4 < 54 && y4 >= 234);
            int fgA = (!hud && x4 >= 201 && x4 < 255 && y4 >= 126 && y4 < 174);
            if (hud) A4[y4 * 480 + x4] = world_luma(px, py, 0x7700u);
            else if (fgA) A4[y4 * 480 + x4] = world_luma(px - 804.0, py - 504.0, 0x55AAu);
            else A4[y4 * 480 + x4] = world_luma(px, py, 0x1234u);
        }
    }
    for (int y4 = 0; y4 < 270; ++y4) {
        for (int x4 = 0; x4 < 480; ++x4) {
            double px = (double)x4 * 4.0 + 2.0;
            double py = (double)y4 * 4.0 + 2.0;
            int hud = (x4 < 54 && y4 >= 234);
            int fgB = (!hud && x4 >= 192 && x4 < 246 && y4 >= 132 && y4 < 180);
            int sky = (!hud && !fgB && y4 < 18);
            /* Smooth ground-to-horizon static world depth (4.5 m .. 20.5 m) + foreground outlier box (2.2 m) */
            double d = sky ? 1e9 : (fgB ? 2.2 : (4.5 + 12.0 * (1.0 - (double)y4 / 270.0) + 4.0 * vnoise2d(px, py, 640.0, 0x9E37u)));
            double rho = sky ? 0.0 : (0.2 / d);
            if (hud) {
                B4[y4 * 480 + x4] = world_luma(px, py, 0x7700u);
            } else if (fgB) {
                /* Moving foreground box shifts B->A by (+36, -24) display px = (+9, -6) L4 cells */
                B4[y4 * 480 + x4] = world_luma((px + 36.0) - 804.0, (py - 24.0) - 504.0, 0x55AAu);
            } else {
                double xn = px / 960.0 - 1.0, yn = 1.0 - py / 540.0;
                double rx = xn / (double)fx, ry = yn / (double)fy;
                double Px = Rgt[0] * rx + Rgt[1] * ry + Rgt[2] + rho * te[0];
                double Py = Rgt[3] * rx + Rgt[4] * ry + Rgt[5] + rho * te[1];
                double Pz = Rgt[6] * rx + Rgt[7] * ry + Rgt[8] + rho * te[2];
                double ax = (Px / Pz * (double)fx + 1.0) * 960.0;
                double ay = (1.0 - Py / Pz * (double)fy) * 540.0;
                B4[y4 * 480 + x4] = world_luma(ax, ay, 0x1234u);
            }
            float zv = sky ? 0.0f : (float)rho;
            for (int dy = 0; dy < 4; ++dy)
                for (int dx = 0; dx < 4; ++dx)
                    Zbuf[(y4 * 4 + dy) * 1920 + (x4 * 4 + dx)] = zv;
        }
    }
    /* Build 120x68 L16 + 60x34 L32 (+0x2000) pyramid (exact match to egomo_pyr.ll) */
    for (int y16 = 0; y16 < 68; ++y16) {
        for (int x16 = 0; x16 < 120; ++x16) {
            uint32_t sa = 0, sb = 0;
            for (int dy = 0; dy < 4; ++dy) {
                int y4 = y16 * 4 + dy;
                if (y4 > 269) y4 = 269;
                for (int dx = 0; dx < 4; ++dx) {
                    int x4 = x16 * 4 + dx;
                    sa += A4[y4 * 480 + x4];
                    sb += B4[y4 * 480 + x4];
                }
            }
            A16[y16 * 120 + x16] = (uint8_t)((sa + 8u) >> 4);
            B16[y16 * 120 + x16] = (uint8_t)((sb + 8u) >> 4);
        }
    }
    uint16_t *A32 = (uint16_t *)(A16 + 0x2000), *B32 = (uint16_t *)(B16 + 0x2000);
    for (int y32 = 0; y32 < 34; ++y32) {
        for (int x32 = 0; x32 < 60; ++x32) {
            int y0 = y32 * 2, x0 = x32 * 2;
            A32[y32 * 60 + x32] = (uint16_t)(A16[y0 * 120 + x0] + A16[y0 * 120 + x0 + 1] +
                                             A16[(y0 + 1) * 120 + x0] + A16[(y0 + 1) * 120 + x0 + 1]);
            B32[y32 * 60 + x32] = (uint16_t)(B16[y0 * 120 + x0] + B16[y0 * 120 + x0 + 1] +
                                             B16[(y0 + 1) * 120 + x0] + B16[(y0 + 1) * 120 + x0 + 1]);
        }
    }

    /* 2. Dispatch all 40x23 = 920 2x2-quad workgroups of classic/shaders/egomo_bm.ll on the host */
    ego_pose_t gpose;
    memset(samp_bm, 0, sizeof(samp_bm));
    memset(&gpose, 0, sizeof(gpose));
    uint32_t tbl[64];
    memset(tbl, 0, sizeof(tbl));
    make_t_host(tbl + 16, Zbuf, 1920u, 1080u);                              /* +0x40 T# Z */
    tbl[28] = 1u; tbl[29] = 1u;                                             /* +0x70 {zrev=1, seq=1, fx, fy} */
    memcpy(&tbl[30], &fx, 4u);
    memcpy(&tbl[31], &fy, 4u);
    make_v_host(tbl + 32, A4, 480u * 270u);                                 /* +0x80 V# A4_y */
    make_v_host(tbl + 36, B4, 480u * 270u);                                 /* +0x90 V# B4_y */
    make_v_host(tbl + 40, A16, 0x3100u);                                    /* +0xA0 V# A16_y (+L32@0x2000) */
    make_v_host(tbl + 44, B16, 0x3100u);                                    /* +0xB0 V# B16_y (+L32@0x2000) */
    make_v_host(tbl + 48, samp_bm, (uint32_t)sizeof(ego_samp_t) * EGO_N);   /* +0xC0 V# ego_samp */
    make_v_host(tbl + 52, &gpose, (uint32_t)sizeof(ego_pose_t));            /* +0xD0 V# ego_pose */

    for (int gy = 0; gy < 23; ++gy)
        for (int gx = 0; gx < 40; ++gx)
            run_wg64(egobm_lane, tbl, gx, gy);

    /* Verify egomo_bm matched high-Y-shift blocks (|v| ~ 140..175 px, well beyond old [-48..+64] px window!) */
    int n_valid = 0, n_high_y = 0, n_bg_in = 0;
    double bm_err_sum = 0.0;
    for (int gy = 4; gy < 38; ++gy) {
        for (int gx = 2; gx < 78; ++gx) {
            int idx = gy * 80 + gx;
            if (samp_bm[idx].w <= 0.5f) continue;
            n_valid++;
            if (dabs((double)samp_bm[idx].v) > 120.0) n_high_y++;
            int x4 = gx * 6 + 3, y4 = gy * 6 + 3;
            int hud = (x4 < 54 && y4 >= 234);
            int fgB = (!hud && x4 >= 192 && x4 < 246 && y4 >= 132 && y4 < 180);
            if (!hud && !fgB && gy >= 8 && gy <= 38 && gx >= 8 && gx <= 70) {
                double px = ((double)gx + 0.5) * 24.0, py = ((double)gy + 0.5) * 24.0;
                double xn = px / 960.0 - 1.0, yn = 1.0 - py / 540.0;
                double rx = xn / (double)fx, ry = yn / (double)fy;
                double rho = (double)samp_bm[idx].rho;
                double Px = Rgt[0] * rx + Rgt[1] * ry + Rgt[2] + rho * te[0];
                double Py = Rgt[3] * rx + Rgt[4] * ry + Rgt[5] + rho * te[1];
                double Pz = Rgt[6] * rx + Rgt[7] * ry + Rgt[8] + rho * te[2];
                double vx = (Px / Pz * (double)fx - xn) * 960.0;
                double vy = (yn - Py / Pz * (double)fy) * 540.0;
                double e = dsqrt(((double)samp_bm[idx].u - vx) * ((double)samp_bm[idx].u - vx)
                               + ((double)samp_bm[idx].v - vy) * ((double)samp_bm[idx].v - vy));
                if (e < 2.5) { bm_err_sum += e; n_bg_in++; }
            }
        }
    }
    ASSERT(n_valid > 1000 && n_high_y > 800 && n_bg_in > 500);
    double bm_mae = bm_err_sum / (double)n_bg_in;

    /* 3. Run BOTH egomo_solve.ll (GPU IR, 16-group map + 1-group reduce) and egomo_fit_pose_cpu on samp_bm[3600] and compare */
    run_egosolve_host(samp_bm, fx, fy, 1, &gpose);
    ego_pose_t cpose;
    double csc = 0.0;
    int cok = egomo_fit_pose_cpu(samp_bm, fx, fy, pts, scratch, &cpose, &csc);
    ASSERT(cok == 1 && cpose.ok == 1u && gpose.ok == 1u);

    double g_rot = rot_diff_deg(gpose.R, Rgt);
    double c_rot = rot_diff_deg(cpose.R, Rgt);
    double Rcpu_d[9];
    for (int i = 0; i < 9; ++i) Rcpu_d[i] = (double)cpose.R[i];
    double gc_rot = rot_diff_deg(gpose.R, Rcpu_d);

    float crt12[12], grt12[12];
    for (int i = 0; i < 9; ++i) { crt12[i] = cpose.R[i]; grt12[i] = gpose.R[i]; }
    for (int i = 0; i < 3; ++i) { crt12[9 + i] = cpose.t[i]; grt12[9 + i] = gpose.t[i]; }
    double g_se2 = 0.0, c_se2 = 0.0, gc_se2 = 0.0;
    for (int k = 0; k < 800; ++k) {
        float px = (float)(80.0 + 1760.0 * brnd());
        float py = (float)(60.0 + 960.0 * brnd());
        float rho = (k % 8 == 0) ? 0.f : (float)(0.012 + 0.04 * brnd());
        float vc[2], vg[2];
        egovec_host(crt12, fx, fy, px, py, rho, 1, vc);
        egovec_host(grt12, fx, fy, px, py, rho, 1, vg);
        double xn = (double)px / 960.0 - 1.0, yn = 1.0 - (double)py / 540.0;
        double rx = xn / (double)fx, ry = yn / (double)fy;
        double Px = Rgt[0]*rx + Rgt[1]*ry + Rgt[2] + (double)rho*te[0];
        double Py = Rgt[3]*rx + Rgt[4]*ry + Rgt[5] + (double)rho*te[1];
        double Pz = Rgt[6]*rx + Rgt[7]*ry + Rgt[8] + (double)rho*te[2];
        double ex = (Px / Pz * (double)fx - xn) * 960.0;
        double ey = (yn - Py / Pz * (double)fy) * 540.0;
        c_se2 += (vc[0] - ex) * (vc[0] - ex) + (vc[1] - ey) * (vc[1] - ey);
        g_se2 += (vg[0] - ex) * (vg[0] - ex) + (vg[1] - ey) * (vg[1] - ey);
        gc_se2 += (vg[0] - vc[0]) * (vg[0] - vc[0]) + (vg[1] - vc[1]) * (vg[1] - vc[1]);
    }
    double g_rms = dsqrt(g_se2 / 800.0), c_rms = dsqrt(c_se2 / 800.0), gc_rms = dsqrt(gc_se2 / 800.0);
    printf("B egomo_bm+solve fast Y-tilt (+8.5 deg, ~150 px): valid=%d highY=%d bm_mae=%.3f px | "
           "gpu(rot=%.4f deg rms=%.3f px) cpu(rot=%.4f deg rms=%.3f px) d_gc=%.4f deg/%.3f px\n",
           n_valid, n_high_y, bm_mae, g_rot, g_rms, c_rot, c_rms, gc_rot, gc_rms);
    ASSERT(bm_mae < 1.0 && g_rot < 0.10 && c_rot < 0.10 && gc_rot < 0.10 && g_rms < 1.0 && c_rms < 1.0 && gc_rms < 1.2);

    /* 4. Verify warm pose-guided 8x8 L16 search AND adversarial opposite-pose sentinel fallback */
    ego_pose_t pr_pose = gpose;
    double Rpert[9];
    make_R((yaw_d + 1.1) * deg, (pitch_d - 0.8) * deg, (roll_d + 0.3) * deg, Rpert);
    for (int i = 0; i < 9; ++i) pr_pose.R[i] = (float)Rpert[i];
    pr_pose.ok = 1u;
    memset(samp_bm, 0, sizeof(samp_bm));
    tbl[28] = 1u; tbl[29] = 2u;   /* warm frame (bit 2 == 0) */
    make_v_host(tbl + 52, &pr_pose, (uint32_t)sizeof(ego_pose_t));
    for (int gy = 0; gy < 23; ++gy)
        for (int gx = 0; gx < 40; ++gx)
            run_wg64(egobm_lane, tbl, gx, gy);
    ego_pose_t wpose;
    run_egosolve_host(samp_bm, fx, fy, 1, &wpose);
    ASSERT(wpose.ok == 1u && rot_diff_deg(wpose.R, Rgt) < 0.10);

    /* Adversarial snap: opposite-direction R^T prior -> 25% sentinel fallback still recovers full +8.5 deg pose! */
    for (int r = 0; r < 3; ++r)
        for (int c = 0; c < 3; ++c)
            pr_pose.R[r * 3 + c] = gpose.R[c * 3 + r];
    pr_pose.t[0] = -gpose.t[0]; pr_pose.t[1] = -gpose.t[1]; pr_pose.t[2] = -gpose.t[2];
    memset(samp_bm, 0, sizeof(samp_bm));
    tbl[29] = 3u;
    for (int gy = 0; gy < 23; ++gy)
        for (int gx = 0; gx < 40; ++gx)
            run_wg64(egobm_lane, tbl, gx, gy);
    ego_pose_t spose;
    run_egosolve_host(samp_bm, fx, fy, 1, &spose);
    ASSERT(spose.ok == 1u && rot_diff_deg(spose.R, Rgt) < 0.15);

    /* 5. Stillness fast-path (vp[10224]==1, vp[10228]==0 -> bm & solve short-circuit, R=I, t=0, ok=1, CPU ok=1) */
    {
        static uint8_t st_scr[0x2800];
        memset(st_scr, 0, sizeof(st_scr));
        uint32_t one = 1u;
        memcpy(st_scr + 10224, &one, 4);
        memset(samp_bm, 0, sizeof(samp_bm));
        tbl[28] = 1u; tbl[29] = 4u;
        make_v_host(tbl + 52, st_scr, (uint32_t)sizeof(st_scr));
        for (int gy = 0; gy < 23; ++gy)
            for (int gx = 0; gx < 40; ++gx)
                run_wg64(egobm_lane, tbl, gx, gy);
        uint32_t stbl[64];
        memset(stbl, 0, sizeof(stbl));
        stbl[28] = 1u;
        memcpy(&stbl[30], &fx, 4); memcpy(&stbl[31], &fy, 4);
        make_v_host(stbl + 48, samp_bm, (uint32_t)sizeof(samp_bm));
        make_v_host(stbl + 52, st_scr, (uint32_t)sizeof(st_scr));
        for (int gx = 0; gx < 17; ++gx) run_wg64(egosolve_lane, stbl, gx, 0);
        for (int gy = 0; gy < 2; ++gy)  run_wg64(egosolve_lane, stbl, 0, gy);
        ego_pose_t st_gp, st_cp;
        memcpy(&st_gp, st_scr, sizeof(st_gp));
        uint32_t ran_after = 99u;
        memcpy(&ran_after, st_scr + 10224, 4);
        double I3[9] = { 1,0,0, 0,1,0, 0,0,1 };
        ASSERT(st_gp.ok == 1u && rot_diff_deg(st_gp.R, I3) < 1e-4 && ran_after == 0u);
        ASSERT(st_gp.t[0] == 0.f && st_gp.t[1] == 0.f && st_gp.t[2] == 0.f);
        ASSERT(egomo_fit_pose_cpu(samp_bm, fx, fy, pts, scratch, &st_cp, 0) == 1 && st_cp.ok == 1u);
    }

    /* 6. Lite Mode shader path (flags | 2: checkerboard half-grid bm + 8-CU 2-iter solve) */
    {
        static uint8_t lt_scr[0x2800];
        memset(lt_scr, 0, sizeof(lt_scr));
        /* Poison group headers 8..15 to verify ph1_red_hyps ignores them when flags & 2 */
        for (int g = 8; g < 16; ++g) {
            float poison[4] = { 0.0001f, 0.0001f, 192.f, 1.f };
            memcpy(lt_scr + 256 + g * 256, poison, 16);
        }
        memcpy(lt_scr, &wpose, sizeof(wpose));
        memset(samp_bm, 0, sizeof(samp_bm));
        tbl[28] = 1u | 2u; tbl[29] = 5u;
        make_v_host(tbl + 52, lt_scr, (uint32_t)sizeof(lt_scr));
        for (int gy = 0; gy < 23; ++gy)
            for (int gx = 0; gx < 40; ++gx)
                run_wg64(egobm_lane, tbl, gx, gy);
        uint32_t ltbl[64];
        memset(ltbl, 0, sizeof(ltbl));
        ltbl[28] = 1u | 2u;
        memcpy(&ltbl[30], &fx, 4); memcpy(&ltbl[31], &fy, 4);
        make_v_host(ltbl + 48, samp_bm, (uint32_t)sizeof(samp_bm));
        make_v_host(ltbl + 52, lt_scr, (uint32_t)sizeof(lt_scr));
        for (int gx = 0; gx < 9; ++gx) run_wg64(egosolve_lane, ltbl, gx, 0);
        for (int gy = 0; gy < 2; ++gy) run_wg64(egosolve_lane, ltbl, 0, gy);
        ego_pose_t lt_gp;
        memcpy(&lt_gp, lt_scr, sizeof(lt_gp));
        ASSERT(lt_gp.ok == 1u && rot_diff_deg(lt_gp.R, Rgt) < 0.15);
    }
}

/* Test Pass 5 (egomo_ref.ll) 3x3 candidate luma-SAD edge refinement on 480x270 */
static void test_egoref_edge(void)
{
    static uint8_t A4[480 * 270], B4[480 * 270], Bg[480 * 270], Fg[480 * 270];
    static uint32_t vraw[480 * 270], vout[480 * 270];
    for (int y = 0; y < 270; ++y) {
        for (int x = 0; x < 480; ++x) {
            Bg[y * 480 + x] = (uint8_t)(20 + ((x * 3 + y * 5) % 90) + ((x ^ y) & 7));
            Fg[y * 480 + x] = (uint8_t)(185 + ((x * 5 + y * 3) % 55));
        }
    }
    for (int y = 0; y < 270; ++y) {
        for (int x = 0; x < 480; ++x) {
            int fgA = (x >= 234 && x <= 250 && y >= 128 && y <= 144);
            A4[y * 480 + x] = fgA ? Fg[(y - 128) * 480 + (x - 234)] : Bg[y * 480 + x];
        }
    }
    for (int y = 0; y < 270; ++y) {
        for (int x = 0; x < 480; ++x) {
            int fgB = (x >= 236 && x <= 252 && y >= 128 && y <= 144);
            int ax = x + 3 > 479 ? 479 : x + 3;
            int ay = y + 1 > 269 ? 269 : y + 1;
            B4[y * 480 + x] = fgB ? Fg[(y - 128) * 480 + (x - 236)] : Bg[ay * 480 + ax];
            int dilated = (!fgB && x == 253 && y >= 129 && y <= 143);
            float vx = (fgB || dilated) ? -8.0f : 12.0f;
            float vy = (fgB || dilated) ? 0.0f : 4.0f;
            uint32_t pk = (uint32_t)f32_to_f16(vx) | ((uint32_t)f32_to_f16(vy) << 16);
            vraw[y * 480 + x] = pk;
            vout[y * 480 + x] = 0;
        }
    }

    uint32_t tbl[64];
    memset(tbl, 0, sizeof(tbl));
    make_v_host(tbl + 32, A4, 480u * 270u);         /* +0x80 V# A4_y */
    make_v_host(tbl + 36, B4, 480u * 270u);         /* +0x90 V# B4_y */
    make_v_host(tbl + 56, vraw, 480u * 270u * 4u);  /* +0xE0 V# ego_vec_raw */
    make_v_host(tbl + 60, vout, 480u * 270u * 4u);  /* +0xF0 V# ego_vec_out */

    for (int gy = 15; gy <= 18; ++gy)
        for (int gx = 28; gx <= 32; ++gx)
            run_wg64(egoref_lane, tbl, gx, gy);

    double raw_err = 0.0, ref_err = 0.0;
    int n_edge = 0;
    for (int y = 130; y <= 142; ++y) {
        int idx = y * 480 + 253;
        uint32_t pr = vraw[idx], po = vout[idx];
        float rvx = f16_to_f32((uint16_t)(pr & 0xFFFFu)), rvy = f16_to_f32((uint16_t)(pr >> 16));
        float ovx = f16_to_f32((uint16_t)(po & 0xFFFFu)), ovy = f16_to_f32((uint16_t)(po >> 16));
        raw_err += dsqrt((rvx - 12.0) * (rvx - 12.0) + (rvy - 4.0) * (rvy - 4.0));
        ref_err += dsqrt((ovx - 12.0) * (ovx - 12.0) + (ovy - 4.0) * (ovy - 4.0));
        n_edge++;
    }
    raw_err /= (double)n_edge;
    ref_err /= (double)n_edge;
    printf("B egomo_ref 3x3 SAD edge: boundary error %.2f px -> %.4f px (%d edge cells)\n", raw_err, ref_err, n_edge);
    ASSERT(vout[136 * 480 + 228] == vraw[136 * 480 + 228]);
    ASSERT(raw_err > 20.0 && ref_err < 0.05);
}

int main(void)
{
    double rerr = 0.0, brms = 0.0, ms = 0.0, grerr = 0.0, gbrms = 0.0, gcdeg = 0.0;
    /* 1. CUSA05571 (hfov 91.4929, reversed Z): pure camera rotation + 15% moving foreground + HUD */
    run_synth_pose("CUSA05571 3-DoF turn", 91.4929f, 1, 3.40, -1.25, 0.55, 0.0, 0.0, 0.0,
                   &rerr, &brms, &ms, &grerr, &gbrms, &gcdeg);
    ASSERT(rerr < 0.03 && brms < 0.15 && grerr < 0.06 && gbrms < 0.25 && gcdeg < 0.06 && ms < 2.0);

    /* 2. CUSA05571 (hfov 91.4929, reversed Z): full 6-DoF turn + strafe/forward translation + outliers */
    run_synth_pose("CUSA05571 6-DoF turn+move", 91.4929f, 1, -4.10, 0.85, -0.35, 0.32, -0.06, 0.48,
                   &rerr, &brms, &ms, &grerr, &gbrms, &gcdeg);
    ASSERT(rerr < 0.05 && brms < 0.25 && grerr < 0.08 && gbrms < 0.35 && gcdeg < 0.08 && ms < 2.0);

    /* 3. CUSA00207 (hfov 70.0060, standard Z): fast camera pan + translation + outliers */
    run_synth_pose("CUSA00207 6-DoF fast pan", 70.0060f, 0, 6.20, -1.60, 0.25, -0.18, 0.04, 0.22,
                   &rerr, &brms, &ms, &grerr, &gbrms, &gcdeg);
    ASSERT(rerr < 0.05 && brms < 0.25 && grerr < 0.08 && gbrms < 0.35 && gcdeg < 0.08 && ms < 2.0);

    /* 4. CUSA05571 strong 3D translation parallax + outliers (tests 6-DoF 4-pt DLT RANSAC + Tukey LM) */
    run_synth_pose("CUSA05571 6-DoF parallax", 91.4929f, 1, 0.45, -0.30, 0.10, 0.58, -0.18, 0.72,
                   &rerr, &brms, &ms, &grerr, &gbrms, &gcdeg);
    ASSERT(rerr < 0.06 && brms < 0.25 && grerr < 0.09 && gbrms < 0.35 && gcdeg < 0.09 && ms < 2.0);

    /* 5. Cut (> 35 deg) or low-confidence scene is cleanly rejected by both CPU and GPU IR solvers */
    {
        static ego_samp_t bad_s[EGO_N];
        static ego_pt_t pts[EGO_N];
        static float sc[EGO_N];
        ego_pose_t p, gp;
        memset(bad_s, 0, sizeof(bad_s));
        ASSERT(egomo_fit_pose_cpu(bad_s, 1.0f, 1.77f, pts, sc, &p, 0) == 0 && p.ok == 0u);
        run_egosolve_host(bad_s, 1.0f, 1.77f, 1, &gp);
        ASSERT(gp.ok == 0u);
    }

    /* 6. End-to-end Pass 2 (egomo_bm.ll) + Pass 3 (egomo_solve.ll) vs CPU solver on fast vertical tilt (~150 px) */
    test_egobm_and_solve_tilt();

    /* 7. Pass 5 (egomo_ref.ll) 3x3 candidate SAD edge refinement */
    test_egoref_edge();
    return 0;
}
"""


def part_b() -> None:
    extra = host_shader_modules()
    out = run_c("egomo_b", PRE + B_MAIN, extra_ll=extra, opt="-O2")
    print(out, end="")
    # Verify -O0 -fno-builtin compiles egomo.h with 0 external math symbols
    if os.name == "nt":
        bc = OUT / "egomo_b_nolibm.ll"
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-S",
                        "-emit-llvm", "-I", str(SRC), str(OUT / "egomo_b.c"), "-o", str(bc)], check=True)
        ir = bc.read_text(encoding="utf-8")
        for sym in ("@sinf(", "@cosf(", "@tanf(", "@sqrtf(", "@fabsf(", "@atan2f(", "@acosf(", "@sin(", "@cos(", "@sqrt("):
            assert sym not in ir, f"forbidden libm symbol in -O0 IR: {sym}"
        print("B -O0 -fno-builtin check: 0 libm calls in egomo.h")


# ---------------------------------------------------------------- Part C: Flag-Off Bit Identity vs e76c369 + Flag-On Runtime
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
static int cam_on = 0;
int gv_cam_mv_on(void) { return cam_on; }
uint32_t gv_cam_mv_static(void) { return 0; }
int gv_cam_mv_capture(uint32_t s, float h[16]) { (void)s; (void)h; return 0; }
void gv_cam_mv_confirm(int on) { (void)on; }
static uint32_t g_xcam_off = 0x1B800u;
#define XCAM8_RSRC1 0x002C01C4u
#define XCAM8_RSRC2 0x00000184u

static int ego_on = 0, ego_conf_calls = 0, ego_conf_last = -1, ego_submits = 0;
static uint32_t ego_last_seq = 0;
static const void *ego_last_ptr = 0;
static float ego_fx = 0.974278f, ego_fy = 1.732050f;
int gv_egomo_on(void) { return ego_on; }
void gv_egomo_fx_fy(float *fx, float *fy) { *fx = ego_fx; *fy = ego_fy; }
void gv_egomo_submit_samples(const void *s, uint32_t seq) { ego_submits++; ego_last_ptr = s; ego_last_seq = seq; }
void gv_egomo_confirm(int on) { ego_conf_calls++; ego_conf_last = on; }
void gv_egomo_cpu_stats(uint32_t *s, uint32_t *m, uint32_t *n) { if (s) *s = 4500u; if (m) *m = 620u; if (n) *n = 10u; }

static const uint32_t egomo_pyr_code[4]   = { 1, 2, 3, 4 };
static const uint32_t egomo_bm_code[4]    = { 5, 6, 7, 8 };
static const uint32_t egomo_solve_code[4] = { 9, 10, 11, 12 };
static const uint32_t egomo_vec_code[4]   = { 13, 14, 15, 16 };
static const uint32_t egomo_ref_code[4]   = { 17, 18, 19, 20 };
#define EGOMO_PYR_RSRC1   0x002C0105u
#define EGOMO_PYR_RSRC2   0x00018184u
#define EGOMO_BM_RSRC1    0x002C0105u
#define EGOMO_BM_RSRC2    0x000F0184u
#define EGOMO_SOLVE_RSRC1 0x002C0145u
#define EGOMO_SOLVE_RSRC2 0x000C0184u
#define EGOMO_VEC_RSRC1   0x002C0105u
#define EGOMO_VEC_RSRC2   0x00000184u
#define EGOMO_REF_RSRC1   0x002C0105u
#define EGOMO_REF_RSRC2   0x00018184u

static uint8_t *egoflex;
static uint32_t flex_maps = 0;
static size_t flex_avail = 64u << 20;
static void *alloc_flex_gpu(size_t sz, size_t al)
{
    (void)al;
    flex_maps++;
    return sz <= 0x180000u ? egoflex : 0;
}
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *p) { *p = flex_avail; return 0; }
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
static uint32_t sim_dt_us = 33333u, sim_ego_ticks = 0u;
static void frame_dt(int kind, float reset, uint32_t dt_us, const char *tag)
{
    sim_now += dt_us;
    fill_plausible_depth();
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, seq % 4u, seq, dt_us, 1, 1, 15, tail);
    ASSERT(n > 0u);
    last_n = n;
    dump(tag);
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    uint64_t base = 1000000ull * seq;
    for (unsigned i = 0; i <= CV_COUNT; i++) t[i] = base + 100u * i;
    t[CV_COUNT + 1u] = t[CV_WAIT_PASS] + 10u;
#if CV_EGOMO
    if (cv_ego_pend) {
        volatile uint64_t *es = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_EGO_STAMP);
        es[0] = base - 2000u;
        if (sim_ego_ticks) {
            es[1] = es[0] + sim_ego_ticks;
        } else if (cv_ego_pprobe) {
            uint64_t c = es[0];
            const uint32_t dp[6] = { 100u, 500u, 250u, 300u, 90u, 160u };
            for (unsigned ei = 0; ei < 6u; ei++) {
                c += dp[ei]; es[2u + 2u * ei] = c;
                if (ei < 5u) { c += 40u; es[3u + 2u * ei] = c; }
            }
            es[1] = c;
        } else {
            es[1] = es[0] + 1600u;
        }
    }
#endif
    float *st = (float *)(g_work + CV_GMV_STATS_OFFSET);
    for (unsigned j = 0; j < 64u; j++) {
        if (kind > 0) { st[4 * j] = 0.02f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f; }
        else if (kind == 0) { st[4 * j] = 0.0f; st[4 * j + 1] = 0.0f; st[4 * j + 2] = 0.1f; st[4 * j + 3] = 0.5f; }
        else { st[4 * j] = 0.10f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f; }
        st[256 + 4 * j] = 0.f; st[256 + 4 * j + 1] = 0.f;
    }
    *(float *)(g_work + CV_RESET_OFFSET) = reset;
    *cv_label = seq;
    canvas_harvest();
    seq++;
    io_tick();
}
static void frame(int kind, float reset, const char *tag) { frame_dt(kind, reset, sim_dt_us, tag); }
static void frames(int n, int kind, const char *tag) { for (int i = 0; i < n; i++) frame(kind, 0.f, tag); }
#if MODE_ON
/* Advance unconfirmed egomo by `n` shadow checks (4/32 duty cycle; non-egomo frames get `other_kind` stats) */
static void ego_sh_checks(int n, int kind, int other_kind, const char *tag)
{
    int got = 0, guard = 0;
    while (got < n) {
        ASSERT(++guard <= n * 16 + 64);
        int take = (!cv_ego_conf && cv_ego_sh_armed) ? (((seq - cv_ego_sh_seq0) & 31u) < 4u) : 1;
        int s0 = ego_submits;
        frame(take ? kind : other_kind, 0.f, tag);
        if (ego_submits > s0) got++;
    }
}
#endif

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
    frames(6, 0, "net");
    arm_z_direct();
    io_tick();
    frames(6, 1, "depth");
    fs_put(FCACHE, CACHE_F0);
    reset_session("02.19", 0);
    io_tick();
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    frames(40, 1, "gv");
    frames(20, -1, "gvbad");
    frames(10, 0, "gvstill");
    fs_reset();
    reset_session("02.19", 1);
    io_tick();
    arm_z_direct();
    scan_cusa13323(1);
    io_tick();
    frames(45, 1, "gvsh");
    ASSERT(flex_maps == 0u);
}

int main(void)
{
    work = fixed_alloc(0x3000000000ull, CV_POOL_BYTES);
    gpu = fixed_alloc(0x3100000000ull, GPU_SZ);
    ctl = fixed_alloc(0x3200000000ull, 0x20000u);
    egoflex = fixed_alloc(0x3300000000ull, 0x180000u);
    g_gpu = gpu; g_work = work; g_pre_work = work;
    tail[0] = PKT3(0x10, 63, 0);
    scenario_identity();
#if MODE_ON
    fs_reset();
    reset_session("02.19", 0);
    ego_on = 1;
    io_tick();
    arm_z_direct();
    io_tick();
    log_clear();
    /* Force a cold frame (canvas_invalidate sets cv_need_cold = 1): egomode skips cold frames */
    canvas_invalidate();
    frame(1, 0.f, "ego_cold");
    ASSERT(flex_maps == 0u && ego_submits == 0);

    /* Warm frame #1: maps 0x180000 B FlexibleMemory once, dispatches all 5 passes, shadow order */
    frame(1, 0.f, "ego_w0");
    {
        ASSERT(flex_maps == 1u && ego_submits == 1);
        uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
        uint32_t *t = (uint32_t *)page, *et = (uint32_t *)(page + CV_EGO_TAB);
        uint64_t ebase = (uint64_t)(uintptr_t)egoflex, etab = (uint64_t)(uintptr_t)et;
        ASSERT(dcb_has(PKT3(0x76, 3, 1), 0x240, (uint32_t)etab));
        for (uint32_t ei = 0; ei < 5u; ++ei) {
            uint64_t epg = ebase + cv_ego_off[ei];
            ASSERT(dcb_has(PKT3(0x76, 3, 1), 0x20C, (uint32_t)(epg >> 8)));
        }
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 30u, 34u));
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 40u, 23u));
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 9u, 1u) && !dcb_has(PKT3(0x15, 4, 1), 17u, 1u));   /* shadow uses lite 9x1 solve1 */
        ASSERT((et[28] & 6u) == 6u);   /* shadow slice frame #0: lite (bit 1) + cold (bit 2) */
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 1u, 2u));
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 60u, 34u));
        /* CV_EGO_TAB bindings (transient pyramids & ego_vec_raw placed in WB_GARLIC work pool, 0 B extra DirectMemory) */
        ASSERT(!memcmp(et + 0, t + 0, 32) && !memcmp(et + 8, t + 8, 32) && !memcmp(et + 16, t + CV_ZTEX / 4u, 32));
        uint64_t wbase = (uint64_t)(uintptr_t)work;
        ASSERT(et[32] == (uint32_t)(wbase + 0x080000u) && et[56] == (uint32_t)wbase && et[48] == (uint32_t)(ebase + 0x148000u));
        float tfx = 0.f, tfy = 0.f;
        memcpy(&tfx, &et[30], 4); memcpy(&tfy, &et[31], 4);
        ASSERT(tfx == ego_fx && tfy == ego_fy);
        /* 480x270 16_16 FLOAT in the game-vector slot with decode 1 * raw + 0 */
        uint32_t *tg = t + (CV_GTABLE + 32u) / 4u;
        ASSERT(tg[0] == (uint32_t)(ebase >> 8));
        ASSERT((tg[2] & 16383u) + 1u == 480u && ((tg[2] >> 14) & 16383u) + 1u == 270u);
        ASSERT(((tg[1] >> 20) & 63u) == 5u);
        float *wd = (float *)(t + CV_GWIDE / 4u);
        ASSERT(wd[0] == 1.f && wd[1] == 1.f && wd[2] == 0.f && wd[3] == 0.f);
        ASSERT(cv_pend_order == cv_sh_order && !cv_ego_conf);
        ASSERT(seen("egomo vectors NOT confirmed yet"));
        ASSERT(ego_last_ptr == egoflex + 0x148000u);
    }
    /* Next frame flips double-buffered sample readback to +0x158000 and runs warm (ego_warm=0) inside the 4/32 slice */
    frame(1, 0.f, "ego_w1");
    {
        uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
        uint32_t *et = (uint32_t *)(page + CV_EGO_TAB);
        ASSERT((et[28] & 6u) == 2u);   /* shadow slice frame #1: lite (bit 1), warm (bit 2 == 0)! */
    }
    ASSERT(ego_submits == 2 && ego_last_ptr == egoflex + 0x158000u);

    /* Verify 4/32 shadow duty cycle standalone: 2 more frames complete 4/32, then next 28 frames run 0 egomo dispatches */
    frames(2, 1, "ego_w23");
    ASSERT(ego_submits == 4 && !cv_ego_conf);
    frames(28, 1, "ego_w_idle28");
    ASSERT(ego_submits == 4 && !cv_ego_conf);

    /* Decoy / noisy window guard: 26 more good (= 30 good total) + 10 bad (25% > 20%) -> REJECTED, stays in shadow! */
    ego_sh_checks(10, -1, 0, "ego_noisy_bad");
    ego_sh_checks(26, 1, 0, "ego_noisy_good");
    ASSERT(!cv_ego_conf && ego_conf_calls == 0 && seen("egomo shadow window rejected"));

    /* Clean window: 30 good + 7 bad (7 / 37 = 18.9% <= 20%) -> CONFIRMED! */
    ego_sh_checks(7, -1, 0, "ego_ok_bad");
    ego_sh_checks(29, 1, 0, "ego_ok_good");
    ASSERT(!cv_ego_conf);
    ego_sh_checks(1, 1, 0, "ego_ok_30");
    ASSERT(cv_ego_conf && ego_conf_calls == 1 && ego_conf_last == 1 && seen("egomo vectors CONFIRMED"));

    /* Active frames run full 17x1 solve1 (not lite) and gmv / pcnet order instead of own flow */
    frame(1, 0.f, "ego_act0");
    {
        uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
        uint32_t *et = (uint32_t *)(page + CV_EGO_TAB);
        ASSERT((et[28] & 2u) == 0u && dcb_has(PKT3(0x15, 4, 1), 17u, 1u));
    }
    ASSERT(cv_pend_order == cv_mv_order || cv_pend_order == cv_pc_order);
    ASSERT(seen("egomo vectors -> the game-vector passes"));
    frames(15, 1, "ego_act");
    ASSERT(cv_pend_order == cv_pc_order && cv_ego_conf);

    /* 15 bad checks in a row -> drops back to shadow, gv_egomo_confirm(0), next confirmation requires 60 good */
    frames(14, -1, "ego_drop");
    ASSERT(cv_ego_conf);
    frames(1, -1, "ego_drop15");
    ASSERT(!cv_ego_conf && ego_conf_last == 0 && cv_ego_drops == 1u && seen("dropped back to the shadow"));
    frame(1, 0.f, "ego_sh2");
    ASSERT(cv_pend_order == cv_sh_order);
    ASSERT(V.ok == 0 && cv_mvn_bad == 0 && cv_mvn_good == 0);   /* game-vector state untouched */

    /* Re-confirm needs 60 good checks (ego_sh2 was 1) */
    ego_sh_checks(58, 1, 0, "ego_re60");
    ASSERT(!cv_ego_conf);
    ego_sh_checks(1, 1, 0, "ego_re60");
    ASSERT(cv_ego_conf && ego_conf_last == 1);
    frames(125, 1, "ego_pad1");   /* cross window boundary cleanly while confirmed */
    ASSERT(cv_ego_conf && seen("EGOMO pass: pyr ") && seen(" bar ") && seen(" cpu 0.45 (max 0.62, fits 10)"));

    /* Drops 2 (120), 3 (240), 4 (240), 5 -> off for the session */
    frames(15, -1, "ego_d2"); ASSERT(!cv_ego_conf && cv_ego_drops == 2u);
    ego_sh_checks(120, 1, 0, "ego_c2"); ASSERT(cv_ego_conf);
    frames(120, 1, "ego_pad2"); ASSERT(cv_ego_conf);
    for (int k = 0; k < 3; k++) {
        frames(15, -1, "ego_dn");
        ASSERT(!cv_ego_conf);
        if (k < 2) { ego_sh_checks(240, 1, 0, "ego_cn"); ASSERT(cv_ego_conf); frames(120, 1, "ego_padk"); ASSERT(cv_ego_conf); }
    }
    ASSERT(cv_ego_drops == 5u && cv_ego_state == -1 && seen("egomo dropped 5 times: off for this session"));
    frame(1, 0.f, "ego_off");
    ASSERT(seen("CANVAS: egomo off: dropped 5 times this session"));
    ASSERT(!dcb_has(PKT3(0x76, 3, 1), 0x20C, (uint32_t)(((uint64_t)(uintptr_t)egoflex + cv_ego_off[0]) >> 8)));

    /* Refusal log checks: no depth, FlexibleMemory unavailable, cold frame */
    fs_reset();
    reset_session("02.19", 0);
    cv_ego_buf = 0; cv_ego_state = 0; cv_ego_drops = 0; cv_ego_conf = 0; cv_ego_logged = 0; cv_gov_reset();
    cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0;
    cv_ego_wgood = cv_ego_wbad = cv_ego_wneutral = cv_ego_frames = cv_ego_used = cv_ego_shadow_n = 0;
    cv_ego_why_logged = cv_ego_conf_seq = cv_ego_coex_seq0 = cv_ego_last_src = cv_ego_coex_conf = 0;
    cv_ego_coex_addr = 0;
    log_clear();
    frame(0, 0.f, "ego_noz");
    ASSERT(seen("CANVAS: egomo off: no depth target yet"));
    arm_z_direct();
    io_tick();
    log_clear();
    flex_avail = 0x300000u;   /* < 1.5 MB + 16 MB kept for game (CUSA13323 case) */
    frame(0, 0.f, "ego_nomem");
    ASSERT(seen("FlexibleMemory free 0x300000") && seen("CANVAS: egomo off: FlexibleMemory unavailable"));
    flex_avail = 64u << 20;

    /* Coexistence with unconfirmed game vectors + clean handoff egomo <-> confirmed game vectors */
    fs_reset();
    reset_session("02.19", 1);   /* pin '-uv' so AV_MAIN starts unconfirmed in shadow */
    cv_ego_buf = 0; cv_ego_state = 0; cv_ego_drops = 0; cv_ego_conf = 0; cv_ego_logged = 0; cv_gov_reset();
    cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0;
    cv_ego_wgood = cv_ego_wbad = cv_ego_wneutral = cv_ego_frames = cv_ego_used = cv_ego_shadow_n = 0;
    cv_ego_why_logged = cv_ego_conf_seq = cv_ego_coex_seq0 = cv_ego_last_src = cv_ego_coex_conf = 0;
    cv_ego_coex_addr = 0;
    flex_maps = 0; ego_submits = 0; ego_conf_calls = 0; ego_conf_last = -1;
    arm_z_direct();
    scan_cusa13323(1);   /* depth + unconfirmed AV_MAIN discovered on the SAME scan (CUSA13801 beta8 case) */
    io_tick();
    ASSERT(V.ok == 1 && !gv_mvfg_trusted(V.gen));
    log_clear();
    canvas_invalidate();
    frame(0, 0.f, "ego_coex_cold");
    ASSERT(seen("CANVAS: egomo off: cold frame") && flex_maps == 0u);

    /* Warm frame #1 with unconfirmed AV_MAIN: egomo activates immediately (not blocked by unconfirmed vtgt!) */
    frame(1, 0.f, "ego_coex0");
    ASSERT(flex_maps == 1u && ego_submits == 1 && seen("egomo active while game vectors"));
    /* Verify all 5 inter-pass PASS_BARRIERs (pyr->bm->solve1->solve2->vec->ref) and omitted post-ref barrier */
    {
        uint64_t vec_pg = (uint64_t)(uintptr_t)egoflex + cv_ego_off[3];
        uint64_t ref_pg = (uint64_t)(uintptr_t)egoflex + cv_ego_off[4];
        int found_vec_bar = 0, found_ref_nobar = 0;
        for (uint32_t i = 0; i + 15 < last_n; i++) {
            if (dcb[i] == PKT3(0x76, 3, 1) && dcb[i + 1] == 0x20C && dcb[i + 2] == (uint32_t)(vec_pg >> 8)) {
                for (uint32_t j = i + 8; j < i + 24 && j < last_n; j++)
                    if (dcb[j] == PKT3(0x46, 1, 0)) found_vec_bar = 1;
            }
            if (dcb[i] == PKT3(0x76, 3, 1) && dcb[i + 1] == 0x20C && dcb[i + 2] == (uint32_t)(ref_pg >> 8)) {
                int bar_after_ref = 0;
                for (uint32_t j = i + 8; j < i + 24 && j < last_n; j++) {
                    if (dcb[j] == PKT3(0x76, 3, 1) && dcb[j + 1] == 0x240) break;
                    if (dcb[j] == PKT3(0x46, 1, 0)) bar_after_ref = 1;
                }
                if (!bar_after_ref) found_ref_nobar = 1;
            }
        }
        ASSERT(found_vec_bar == 1 && found_ref_nobar == 1);
    }
    /* Run 3 more good egomo frames (completes first 4/32 shadow slice -> 4 good checks), then 28 neutral gv frames
       (0 egomo dispatches!), verify governor tier scales shadow duty cycle (4/32 -> 2/32 on LITE, 1/32 on CHEAP) while
       4 isolated 35 ms spikes do NOT block egomo shadow, then earn 26 more good egomo checks -> CONFIRMS! */
    frames(3, 1, "ego_coex_s0");
    ASSERT(!cv_ego_conf && ego_submits == 4 && seen("4/32 shadow slices shared with game vectors"));
    frames(28, 0, "gv_coex_s0");   /* static / uninformative slice on AV_MAIN so AV_MAIN stays unconfirmed */
    ASSERT(!cv_ego_conf && !gv_mvfg_trusted(V.gen) && ego_submits == 4);
    cv_gov_tier = CV_GOV_LITE;     /* under LITE tier, shadow slice runs 2/32 instead of 4/32 (on cv_sh_lite_order) */
    for (int k = 0; k < 4; k++) frame_dt(0, 0.f, 35000u, "ego_gov_lite_sh");
    ASSERT(ego_submits == 6 && cv_pend_order == cv_sh_lite_order);
    cv_gov_reset();
    ego_sh_checks(26, 1, 0, "ego_coex_s1");
    ASSERT(cv_ego_conf == 1u && !gv_mvfg_trusted(V.gen));

    /* Now egomo is CONFIRMED while AV_MAIN is still unconfirmed: egomo builds the midpoint frame (mv/pcnet),
       even if dt_us > 34500 us (no RIFE shadow cost)! */
    {
        int s0 = ego_submits;
        frame_dt(1, 0.f, 35000u, "ego_coex_act0");
        ASSERT(ego_submits == s0 + 1 && cv_pend_order == cv_mv_order);   /* first frame after switch runs gmv_gather (vok=0) */
    }
    frame(1, 0.f, "ego_coex_act1");
    ASSERT(cv_pend_order == cv_pc_order);   /* second consecutive egomo frame runs pcnet */

    /* Advance to the 32-frame shadow slice [96..127]; hold AV_MAIN neutral across all 32 frames, then verify that
       returning gv shadow -> active egomo at frame 128 marks the first active frame cold (t[60]=t[61]=1)! */
    frames(94, 1, "ego_coex_act94");
    ASSERT(cv_ego_conf == 1u && !gv_mvfg_trusted(V.gen));
    frame(0, 1.f, "gv_slice0_warm");
    frames(31, 0, "gv_slice0_hold");
    ASSERT(cv_ego_conf == 1u && !gv_mvfg_trusted(V.gen));
    {
        int s0 = ego_submits;
        frame(1, 1.f, "ego_cycle1_cold0");
        uint32_t *t = (uint32_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES);
        ASSERT(ego_submits == s0 && t[60] == 1u && t[61] == 1u && cv_pend_order == cv_mv_order);
        frame(1, 0.f, "ego_cycle1_pc1");
        t = (uint32_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES);
        ASSERT(ego_submits == s0 + 1 && t[60] == 0u && t[61] == 0u && cv_pend_order == cv_pc_order);
    }

    /* Advance to the next 32-frame shadow slice [96..127] so unconfirmed AV_MAIN can confirm and take over! */
    frames(94, 1, "ego_coex_act94b");
    ASSERT(cv_ego_conf == 1u && !gv_mvfg_trusted(V.gen));
    /* Dirty 480x270 egomo targets + pose right before switching egomo -> game vectors */
    memset(egoflex, 0x5Au, CV_EGO_VEC_BYTES);
    memset(egoflex + 0x080000u, 0xA5u, CV_EGO_VEC_BYTES);
    memset(egoflex + 0x168000u, 0x77u, 64u);
    /* Frame 96 transitions from active egomo -> shadow AV_MAIN (1 warm-up copy-B frame, clears 480x270 targets!) */
    frame(1, 1.f, "gv_slice_warm");
    {
        uint32_t dirty = 0;
        for (uint32_t k = 0; k < CV_EGO_VEC_BYTES; k += 4096u)
            dirty |= egoflex[k] | egoflex[0x080000u + k];
        for (uint32_t k = 0; k < 64u; k++) dirty |= egoflex[0x168000u + k];
        ASSERT(dirty == 0u);   /* 480x270 ego_vec_out + ego_vec_raw + ego_pose cleared! */
        ASSERT(*(uint32_t *)(egoflex + cv_ego_off[0]) == 1u);   /* compiled shader slice untouched! */
    }
    /* Next 30 frames in the 32-frame slice earn 30 good checks for AV_MAIN -> AV_MAIN becomes TRUSTED! */
    log_clear();
    frames(30, 1, "gv_slice_30");
    ASSERT(gv_mvfg_trusted(V.gen) == 1);

    /* Next frame: egomo yields to confirmed AV_MAIN, logs reason, runs cv_mv_order first (vprev reset), then pcnet */
    {
        int subs_before = ego_submits;
        frame(1, 0.f, "gv_confirmed0");
        ASSERT(ego_submits == subs_before && seen("CANVAS: egomo off: yielding to confirmed game vectors"));
        uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
        uint32_t *tg = (uint32_t *)page + (CV_GTABLE + 32u) / 4u;
        ASSERT(tg[0] == (uint32_t)(AV_MAIN >> 8));
        ASSERT(cv_pend_order == cv_mv_order);   /* vok == 0 across source boundary */
        frame(1, 0.f, "gv_confirmed1");
        ASSERT(ego_submits == subs_before && cv_pend_order == cv_pc_order);
    }

    /* If the game vector target later goes away (gv drops it and has no candidate), egomo immediately resumes
       cleanly with vprev reset */
    __atomic_add_fetch(&V.gen, 1u, __ATOMIC_ACQ_REL); V.ok = 0; __atomic_add_fetch(&V.gen, 1u, __ATOMIC_ACQ_REL);
    g_mvc_n = 0; memset(&GC.v, 0, sizeof(GC.v)); GC.vconf = 0; g_mv_npin = 0;
    memset(egoflex, 0x33u, 256u);
    {
        int subs_before = ego_submits;
        frame(1, 0.f, "ego_resume0");
        ASSERT(ego_submits == subs_before + 1);
        ASSERT(egoflex[0] == 0u && cv_pend_order == cv_mv_order);
        frame(1, 0.f, "ego_resume1");
        ASSERT(ego_submits == subs_before + 2 && cv_pend_order == cv_pc_order);
    }

    /* Unified GPU budget governor (canvas_live.h cv_gov_*): replaces private 3-window egomo slow guard & pcfps guard:
       1) Steady 30 fps (33.3 ms) -> stays on CV_GOV_FULL (pcnet + full 17x1 egomo)
       2) Isolated 50 ms spikes (< 6/24 frames) or static copy-B loading frames (reset != 0) -> ignored, NO step-down
       3) Sustained overrun (36.8 ms) -> one window without FG measures whose load it is; on time without FG -> our
          cost -> CV_GOV_LITE (gmv_gather + 9x1 egomo lite); still late there -> CV_GOV_CHEAP (f1q=0 + egomo lite), each
          judged by its first window; probe step-up after growing pause (15 s -> 30 s -> 60 s) restores pcnet smoothly
          without cold flash */
    canvas_forget_pool();
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_backoff == 0u);
    fs_reset();
    reset_session("02.19", 0);
    cv_ego_state = 1; cv_ego_drops = 0u; cv_ego_conf = 1u; cv_ego_last_src = 3u;
    cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0u;
    cv_samples = 0u; cv_ego_frames = 0u; cv_ego_ticks = 0u; cv_ego_tn = 0u;
    arm_z_direct();
    io_tick();
    sim_dt_us = 33333u; sim_ego_ticks = 66000u;
    frame(1, 3.f, "gov_cold0");
    frames(95, 1, "gov_steady30");   /* calibrate cv_rate (~30000 ticks/ms) + verify steady 30 fps stays FULL */
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_pend_order == cv_pc_order && !seen("budget governor"));

    /* Isolated 50 ms spikes (4 of 24 frames) and copy-B loading frames (reset=1) do NOT step down */
    for (int i = 0; i < 4; i++) {
        frame_dt(1, 0.f, 50000u, "gov_spike50");
        for (int j = 0; j < 5; j++) frame_dt(1, 0.f, 33333u, "gov_ok30");
    }
    for (int i = 0; i < 40; i++) frame_dt(0, 1.f, 42000u, "gov_copy_load");
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_pend_order == cv_pc_order);

    /* Sustained 36.8 ms frames: the long window (96 frames) starts one window without FG on FULL. The game is on time
       without us (48 frames) -> back on FULL for its own fresh window, still 36.8 ms -> our cost (significant after 48
       frames) -> CV_GOV_LITE (gmv_gather + 9x1 egomo lite). GOVFULL 2026-11-27: was the first late 24-frame window and
       LITE straight after the window without FG */
    log_clear();
    sim_dt_us = 36800u; sim_ego_ticks = 160000u;   /* ~5.8 ms total GPU -> our cost caused the miss */
    { int k = 0; while (!cv_gov_meas) { ASSERT(++k <= 2 * 96); frame(1, 0.f, "gov_late_full"); } }
    ASSERT(cv_gov_tier == CV_GOV_OFF && cv_gov_meas_tier == CV_GOV_FULL && seen("one window without FG"));
    { int k = 0; while (cv_gov_meas) { ASSERT(++k <= 48); sim_now += 33333u; cv_gov_sample(sim_now, 33333u, 0u, 0u); } }
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_gov_trial == 3u);
    /* PACEFIX: the first 2 s after FG comes back are not judged (settle): + 72 frames */
    { int k = 0; while (cv_gov_tier != CV_GOV_LITE) { ASSERT(++k <= 96 + 72); frame(1, 0.f, "gov_check_full"); } }
    ASSERT(cv_gov_trial == 2u && seen("our cost (one tier down"));
    frame(1, 0.f, "gov_lite_cold");
    frame(1, 0.f, "gov_lite_cold");
    frame(1, 0.f, "gov_lite_dcb");
    {
        uint8_t *page = cv_ctl + cv_pending_slot * CV_SLOT_BYTES;
        uint32_t *t = (uint32_t *)page, *et = (uint32_t *)(page + CV_EGO_TAB);
        ASSERT(cv_pend_order == cv_mv_order && t[60] == 0u && t[61] == 0u && (et[28] & 2u) == 2u);
        ASSERT(dcb_has(PKT3(0x15, 4, 1), 9u, 1u) && !dcb_has(PKT3(0x15, 4, 1), 17u, 1u));
    }

    /* LITE is still late: its first window, judged against the window without FG, says our cost too ->
       CV_GOV_CHEAP (f1q=0 + egomo lite), judged the same way: still our cost there -> the cheapest tier stays, no
       second window without FG and none before the pause is over */
    { int k = 0; while (cv_gov_tier != CV_GOV_CHEAP) { ASSERT(++k <= 96); frame(1, 0.f, "gov_trial_lite"); } }
    ASSERT(seen("trial of tier 1:") && seen("our cost (one tier down"));
    log_clear();
    sim_dt_us = 43000u; sim_ego_ticks = 55000u;
    { int k = 0; while (cv_gov_trial) { ASSERT(++k <= 96); frame(1, 0.f, "gov_trial_cheap"); } }
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_bound == 2u && !cv_gov_meas && seen("staying on the cheapest tier"));
    log_clear();
    frames(48, 1, "gov_ours_quiet");
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_bound == 2u && !seen("one window without FG"));

    /* Recovery to 30 fps: on time for 15 s (a long window first) -> probe 2 -> 1; the probe 36.8 ms against 33.3 on
       CHEAP is our cost at its first block -> back, the pause doubles to 30 s; then 1 and 0 smoothly */
    sim_dt_us = 33333u; sim_ego_ticks = 50000u;
    frames(100, 1, "gov_ok_window");
    sim_now += 16000000ull;
    frames(24, 1, "gov_probe_2to1");
    ASSERT(cv_gov_tier == CV_GOV_LITE && cv_gov_probing == 1u && seen("probe tier 2 -> 1"));
    sim_dt_us = 36800u; sim_ego_ticks = 160000u;
    frames(24, 1, "gov_probe_fail");
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_backoff == 1u);   /* backoff grew 15 s -> 30 s */
    sim_dt_us = 33333u; sim_ego_ticks = 50000u;
    frames(100, 1, "gov_ok_window2");
    sim_now += 16000000ull;
    frames(24, 1, "gov_pause_16s_not_enough");
    ASSERT(cv_gov_tier == CV_GOV_CHEAP);   /* 16 s < 30 s backoff */
    sim_now += 16000000ull;
    frames(24, 1, "gov_probe_30s");
    ASSERT(cv_gov_tier == CV_GOV_LITE);
    frames(200, 1, "gov_probe_kept");       /* the probe kept after its long window, the pause back to 15 s */
    sim_now += 16000000ull;
    frames(24, 1, "gov_probe_1to0");
    ASSERT(cv_gov_tier == CV_GOV_FULL);
    frame(1, 0.f, "gov_back_pcnet");
    {
        uint32_t *t = (uint32_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES);
        ASSERT(cv_pend_order == cv_pc_order && t[60] == 0u && t[61] == 0u);   /* vprev stayed warm on gather */
    }

    printf("C egomo on: 5 GCN passes + CV_EGO_TAB + 480x270 FLOAT (decode 1,0) + double-buf 3600 samples; "
           "25%% bad rejected, 30 good / <=20%% bad -> pcnet, 15 bad -> shadow (60/120/240), 5th drop -> off; "
           "coexists with unconfirmed gv, yields cleanly to confirmed gv, unified GPU budget governor verified\n");
#endif
    return 0;
}
"""


def harness_c(ego_macro: bool) -> str:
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
    dfix = KV.between("// ---- depthfix:", "// ---- depthfix end")
    fg_tbl = KV.DESC[KV.DESC.index("static inline void make_t_ex"):KV.DESC.index("static inline void fill_pcopy8_table")]
    funcs = KV.fn("mk_t_target") + KV.fn("mv_score") + KV.fn("mv_collect") + wide + KV.fn("mvfg_pick") + KV.fn("mvw_target")
    defs = "#define CV_CAMMV 1\n" + ("#define CV_EGOMO 1\n" if ego_macro else "")
    return (KV.macro("PKT3") + h + FIXED + fg_tbl + KV.macro("PASS_BARRIER") + KV.macro("SET_PASS") + decls + pstruct +
            funcs + gv_dfg + gv_mfg + gvc_blk + dfix + C_STUBS + defs + tm + C_MAIN)


def part_c() -> None:
    cl_txt = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    assert "CV_EGOMO" in cl_txt, "CV_EGOMO missing in canvas_live.h"
    # flex fallback (netpool scratch): raw vectors / pyramids stay at the arena's own +0x080000.., never at +0 (ego_vec_out)
    assert "uint64_t esrc = ego_garlic ? pool : ebase + 0x080000u;" in cl_txt, "egomo flex fallback aliases ego_vec_out"
    assert "0x080000u + 0x0C4000u + 0x3100u" not in cl_txt and 0x080000 + 0x0C4000 + 0x3100 <= 0x148000, "egomo fallback overruns ego_samp"
    base_dir = OUT / "base_e76c369"
    base_dir.mkdir(parents=True, exist_ok=True)
    txt = subprocess.run(["git", "-C", str(REPO), "show", f"{BASE_SHA}:classic/source/canvas_live.h"],
                         capture_output=True, check=True).stdout
    # the old header calls gv_zfg_invalid() without the generation it judged: adapted to today's signature
    txt = txt.replace(b"gv_zfg_invalid();", b"gv_zfg_invalid(cv_zpend_gen);")
    (base_dir / "canvas_live.h").write_bytes(txt)
    base = run_c("egomo_c_base", harness_c(False), inc_first=base_dir, defines=("MODE_ON=0", "EGOMO_BASE_HEADER=1", "gv_mvfg_drop_limit()=11u"))   # the old header still asks for the removed drop limit
    no_ego = run_c("egomo_c_no_macro", harness_c(False), defines=("MODE_ON=0",))
    off = run_c("egomo_c_off", harness_c(True), defines=("MODE_ON=0",))
    on = run_c("egomo_c_on", harness_c(True), defines=("MODE_ON=1",))
    fb = [l for l in base.splitlines() if l.startswith("F ")]
    fnm = [l for l in no_ego.splitlines() if l.startswith("F ")]
    fo = [l for l in off.splitlines() if l.startswith("F ")]
    assert len(fb) == len(fnm) == len(fo) > 80, (len(fb), len(fnm), len(fo))
    assert fnm == fo, "CV_EGOMO=1 with flag off differs from CV_EGOMO=0"
    # Non-gvbad/gvstill frames (net, depth, gv, gvsh) are word-for-word = e76c369; gvbad/gvstill reflect Task 2 per-frame fallback on identified target
    diff = [(a, b) for a, b in zip(fb, fo) if a != b and a.split()[1] not in ("gvbad", "gvstill")]
    assert not diff, f"flag off differs from {BASE_SHA} outside gvbad/gvstill:\n" + "\n".join(f"{a}\n{b}" for a, b in diff[:6])
    gvbad_orders = [l.split()[-1] for l in fo if l.startswith("F gvbad ")]
    gvstill_orders = [l.split()[-1] for l in fo if l.startswith("F gvstill ")]
    assert gvbad_orders[0] == "24" and all(x == "92" for x in gvbad_orders[1:]), gvbad_orders
    assert gvstill_orders[:2] == ["92", "13"] and all(x == "24" for x in gvstill_orders[2:]), gvstill_orders
    kinds = sorted({l.split()[1] for l in fo})
    print(f"C flag off: {len(fo)} frames ({', '.join(kinds)}), CV_EGOMO=1 == CV_EGOMO=0 & {BASE_SHA} (0 B Flex) + Task 2 per-frame fallback")
    fn_ = [l for l in on.splitlines() if l.startswith("F ")]
    assert fn_[:len(fo)] == fo, "egomo build before flag frames differs from flag-off"
    print("\n".join(l for l in on.splitlines() if l.startswith("C ")))


# ---------------------------------------------------------------- Part D: SEARCH -> LOCKED holding
D_MAIN = r"""
static int g_egomo, g_zfg, g_scan_done, g_mvfg, g_mv_done, g_mvw_gaveup, g_mv_cvoff;
static volatile int g_egomo_conf;
static struct { volatile uint32_t gen; volatile int ok; uint64_t addr, mem_addr; int mem_good; } Z;
static int z_stale_now(void) { return 0; }
@FNS@
int main(void)
{
    g_egomo = 1; g_zfg = 1; Z.gen = 2; Z.ok = 1; Z.addr = 1; Z.mem_addr = 2; g_mvfg = 0;
    ASSERT(egomo_confirmed_holding() == 0);   /* unconfirmed -> stays in SEARCH */
    g_egomo_conf = 1;
    ASSERT(egomo_confirmed_holding() == 1);   /* canvas check confirmed + Z valid -> holds LOCKED */
    Z.ok = 0;
    ASSERT(egomo_confirmed_holding() == 0);   /* depth lost -> unlocks for slow depth rescan */
    Z.ok = 1; g_mvfg = 1; g_mv_done = 0;
    ASSERT(egomo_confirmed_holding() == 0);   /* velocity search still running -> wait for g_mv_done */
    g_mv_done = 1;
    ASSERT(egomo_confirmed_holding() == 1);   /* velocity search done -> egomo holds LOCKED */
    printf("D SEARCH -> LOCKED: egomo holds LOCKED iff canvas check confirmed and depth valid\n");
    return 0;
}
"""


def part_d() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    m = re.search(r"^static int egomo_confirmed_holding\(void\)\n\{", gv, re.M)
    assert m, "egomo_confirmed_holding missing in gv.c"
    fn = cut_fn(gv[m.start():], "static int egomo_confirmed_holding(void)")
    out = run_c("egomo_d", PRE + D_MAIN.replace("@FNS@", fn))
    print(out, end="")


def main() -> None:
    part_a()
    part_b()
    part_c()
    part_d()
    print("test_egomo: all checks passed")


if __name__ == "__main__":
    main()
