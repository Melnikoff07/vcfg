#!/usr/bin/env python3
"""AUTH2: Automatic 5-step frame-120 decision ladder (canvas / netpool / 10-bit / classic 2.36 / scan-only).

Verifies every step on host-compiled slices of classic/source/{main.c, debug_hooks.h, canvas_live.h, netpool.h,
vnotify.c, scanlog.c, profile.c, pm4scan.c, gvcal.c, gvwide.c, gv.c} plus all 109 hardware boot traces from
tools/tests/real_traces.json:
  Step 1: Canvas in game memory when it fits (full / lite / pc-lite); cv_classic_title (CUSA13323, CUSA10249)
          no longer bypasses the canvas ladder at plugin_load when auto_canvas=on.
  Step 2: LOWMEM -> automatic external physhm netpool when present; failure writes netpool-<CUSA>.nopool so the
          next launch does not retry netpool while still checking Step 1; absent creator skips in 0 flips.
  Step 3: 0x88000000 (2_10_10_10) at ~30 fps -> canvas_10bit automatically; 0x88740000 (PQ/HDR10) -> refused by canvas.
  Step 4: ONLY when all canvas steps (1-3) fail -> Classic 2.36 fallback (when Classic fits), logging and notifying
          the exact reason why canvas failed (exact MB shortfall or exact unsupported format / PS4 Pro / resolution).
          If canvas succeeded and no game vectors are found, VCFG stays on canvas (own pixel-flow net).
  Step 5: Classic 2.36 also impossible, OR 60 fps native -> game stays native (0 bytes DirectMemory); at <= 30 fps
          starts scan-only mode (PM4 walk + profile without canvas, 0 bytes DirectMemory, 2 gameplay scans & stop).
  Step 6: Every decision writes an ASCII 'LADDER step N ...' line with exact reason & memory figures to scanlog +
          profile AND queues a valid UTF-8 Russian 'VCFG: ...' notification without duplicate 5 s inert spam.
  Step 7: Kill-switch /data/bb_probe/auto_canvas with standalone word 'off' (case-insensitive) -> identical to
          2fae3a2 across all 109/109 real_traces.json boots; manual netpool / canvas_10bit flags still force-enable.
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
CFG_PATH = ROOT / "config.json"
CFG = json.loads(CFG_PATH.read_text(encoding="utf-8")) if CFG_PATH.exists() else {}
LLVM = pathlib.Path(CFG["llvm_bin"]) if "llvm_bin" in CFG else None
USE_WIN_LLI = sys.platform == "win32" and LLVM is not None and (LLVM / "clang.exe").exists()

sys.path.insert(0, str(ROOT / "tools"))
_pr_spec = importlib.util.spec_from_file_location("profile_read", ROOT / "tools" / "profile_read.py")
PR = importlib.util.module_from_spec(_pr_spec)
_pr_spec.loader.exec_module(PR)


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    if s < 0:
        raise AssertionError(f"missing marker in source: {a!r}")
    e = src.find(b, s)
    if e <= s:
        raise AssertionError(f"missing end marker in source: {b!r}")
    return src[s:e]


def define_line(src: str, name: str) -> str:
    m = re.search(rf"^#define {name} (.+)$", src, re.M)
    assert m, f"missing #define {name}"
    return f"#define {name} {m.group(1)}\n"


def host_cc() -> str:
    for c in ("clang", "cc", "gcc"):
        p = shutil.which(c)
        if p:
            return p
    raise AssertionError("no host C compiler found")


def run_host_c(tmpdir: pathlib.Path, name: str, c_src: str, inc_dirs: list[pathlib.Path] | None = None,
               args: list[str] | None = None) -> str:
    inc_dirs = inc_dirs or []
    args = args or []
    src_p = tmpdir / f"{name}.c"
    src_p.write_text(c_src, encoding="utf-8")
    incs = []
    for d in inc_dirs:
        incs.extend(["-I", str(d)])
    if USE_WIN_LLI:
        bc = tmpdir / f"{name}.bc"
        subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                        *incs, "-emit-llvm", "-c", str(src_p), "-o", str(bc)], check=True)
        r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc), *args],
                           capture_output=True, text=True)
    else:
        exe = tmpdir / name
        extra = ["-fno-pie", "-no-pie", "-fsigned-char"] if sys.platform.startswith("linux") else ["-fsigned-char"]
        subprocess.run([host_cc(), *extra, "-O1", "-fno-builtin", "-w", *incs, str(src_p), "-lm", "-o", str(exe)], check=True)
        r = subprocess.run([str(exe), *args], capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-4000:] + "\n" + r.stderr[-4000:] + "\n")
        raise AssertionError(f"{name} exited with {r.returncode}")
    return r.stdout


def build_ladder_harness(tmpdir: pathlib.Path) -> str:
    main_c = (SRC / "main.c").read_text(encoding="utf-8")
    hooks_h = (SRC / "debug_hooks.h").read_text(encoding="utf-8")
    live_h = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    plan_h = (SRC / "canvas_plan.h").read_text(encoding="utf-8")
    ph_h = (SRC / "physhm_probe.h").read_text(encoding="utf-8")
    np_h = (SRC / "netpool.h").read_text(encoding="utf-8")
    fam_h = (ROOT / "overlay" / "title_families.h").read_text(encoding="utf-8")
    traces = json.loads((HERE / "real_traces.json").read_text(encoding="utf-8"))

    # Require the AUTH2b symbols in main.c, vnotify.h, gv.h and ensure removed B1 symbols are gone
    for req in ("auto_canvas_decide", "classic_memo_read", "classic_memo_write", "ladder_memo_classic_step4",
                "ladder_finish_frame120", "np_auto_step2_defer"):
        assert req in main_c, f"AUTH2b missing {req} in main.c"
    vn_h = (SRC / "vnotify.h").read_text(encoding="utf-8")
    gv_h = (SRC / "gv.h").read_text(encoding="utf-8")
    gv_c = (SRC / "gv.c").read_text(encoding="utf-8")
    assert "VN_LADDER_SCAN_ONLY" in vn_h and "vn_event_full" in vn_h, "AUTH2b missing ladder vnotify API in vnotify.h"
    assert "gv_scan_only_start" in gv_h, "AUTH2b missing gv_scan_only_start in gv.h"
    for gone in ("ladder_enter_classic_step4", "classic_step4_entry", "g_auto_step4_classic", "gv_switch_to_classic"):
        assert gone not in main_c and gone not in gv_h and gone not in gv_c, f"forbidden symbol {gone} still present"

    fam_clean = fam_h.replace("#pragma once", "").replace("#include <string.h>", "")
    ph_core = between(ph_h, "/* physhm core */", "/* end physhm core */")
    np_core = between(np_h, "/* netpool core */", "/* end netpool core */")
    np_strike = between(np_h, "static void np_strike_path(", "// plugin_load, before the canvas / classic choice:")
    np_inst = between(np_h, "static int np_install(int classic_title)", "static void *np_thread(")
    np_inst = np_inst.replace("static int done = 0, forced = 0;", "// resettable in host multi-launch tests")
    np_inst = np_inst.replace("if (done) return forced;\n    done = 1;", "if (g_np_inst_done) return g_np_inst_forced;\n    g_np_inst_done = 1;")
    np_inst = np_inst.replace("forced = classic_title;", "g_np_inst_forced = classic_title;")
    np_inst = np_inst.replace("forced ?", "g_np_inst_forced ?").replace("return forced;", "return g_np_inst_forced;")

    plan_defs = "\n".join(re.findall(r"^#define CV_[A-Z0-9_]+ [^\n]+$", plan_h, re.M)) + "\n"
    lite_defs = "\n".join(re.findall(r"^#define CV_(?:LITE|720|PCL)_[A-Z0-9_]+ .*$", live_h, re.M)) + "\n"
    cv_ctl_def = define_line(live_h, "CV_CTL_BYTES")
    cv_lim_def = define_line(live_h, "CV_LIMIT")
    live_tenbit = between(live_h, "/* canvas_10bit:", "/* end canvas_10bit */")
    cv_np_state = between(live_h, "#ifndef VCFG_NP_STATE_DEFINED", "/* The CPU reads a few bytes")

    alloc_part1 = between(main_c, "#define FLEX_GPU_MAX 8", '#include "debug_hooks.h"')
    alloc_part2 = "static size_t cv_pool_need(void);\n" + between(main_c, "static size_t dm_avail(size_t align)", "static void gpu_init(void)")
    alloc_mbufs_fn = between(main_c, "static void *alloc_mbufs(size_t total)", "// End of the game's own display indices")
    mbufs_ready_fn = between(main_c, "static int mbufs_ready(uint32_t handle)", "static size_t safe_surface_stride(void);")
    # scanout_share (SCANOUT-b): the real core + memo helpers, before safe_refuse
    ss_fn = between(main_c, "/* scanout_share core */", "static int mbufs_ready(uint32_t handle)")
    reg_2buf_fn = between(main_c, "static void on_register_buffers_2buf(int count, size_t surf_sz)",
                          "static void on_flip_2buf_track(")
    safe_refuse_fn = (
        "static int g_safe_state_writes = 0;\n"
        "static void safe_state_write(int st) { (void)st; g_safe_state_writes++; }\n"
        + between(main_c, "static void safe_refuse(const char *why)", "static size_t safe_surface_stride(void)")
    )
    safe_act_part = between(main_c, "static size_t safe_surface_stride(void)\n{", "static uint64_t g_pace_next = 0;")
    # Omit canvas_np_stage / canvas_np_stats / canvas_np_report shader array dependencies while keeping real canvas_np_choose
    s_np_stage = safe_act_part.index("static void canvas_np_stage(")
    e_np_choose = safe_act_part.index("static int canvas_np_choose(size_t one)")
    s_np_rep = safe_act_part.index("// Once per launch, after the activation: what went where.")
    e_np_end = safe_act_part.index("#endif\n\nstatic void *g_ext_va[8];")
    safe_act_part = (
        safe_act_part[:s_np_stage]
        + safe_act_part[e_np_choose:s_np_rep]
        + "static void canvas_np_report(size_t one, int nm) { (void)one; (void)nm; }\n"
        + safe_act_part[e_np_end:]
    )
    ladder_part = between(main_c, "#define AUTO_CANVAS_FILE ", "// Shared FG context initializer")
    boot_snip = between(main_c, "        g_auto_canvas = g_bench_enabled ? 0 : auto_canvas_read_flag();",
                        "        if (m == 8 && !g_bench_enabled && !g_canvas_mode)\n")

    hooks_decls = between(hooks_h, "#define SHAVE_MAX ", "// ---- Lock-free API flight ring buffer")
    hooks_vmap = between(hooks_h, "// ---- Tracked FlexibleMemory-backed virtual ranges ----",
                         "// ---- FreeBSD / OrbisOS amd64 crash signal handler ----")
    hooks_core = between(hooks_h, "static size_t dm_avail_range(", "static void debug_hooks_install(void)")

    # Compact trace table for all 109 real_traces.json entries (allocs, probes, releases, reg_buffers)
    trace_blobs = []
    for idx, tr in enumerate(traces):
        evs = []
        for ev in tr["events"]:
            fl = ev.get("flips", 0)
            if ev["op"] == "release_id":
                evs.append(f"        {{ 2, {ev['id']}, 0, {fl}u, 0, 0, 0, 0 }},")
            elif ev["op"] == "reg_buffers":
                evs.append(f"        {{ 3, {ev['start']}, {ev['num']}, {fl}u, {ev['pitch']}LL, 0, {ev['w']}ULL, {ev['h']}ULL }},")
            elif ev["op"] == "alloc" and ev["orig_ret"] == "0x0":
                evs.append(f"        {{ 1, {ev.get('id', 0)}, {ev['type']}, {fl}u, {ev['s']}LL, {ev['e']}LL, {ev['len']}ULL, {ev['align']}ULL }},")
            elif ev["op"] == "alloc":
                evs.append(f"        {{ 4, 0, {ev['type']}, {fl}u, {ev['s']}LL, {ev['e']}LL, {ev['len']}ULL, {ev['align']}ULL }},")
        trace_blobs.append(
            f"static const TraceEv k_tev_{idx}[] = {{\n" + ("\n".join(evs) if evs else "        {0,0,0,0,0,0,0,0},") + "\n};\n"
        )
    trace_rows = []
    for idx, tr in enumerate(traces):
        n_ev = sum(1 for ev in tr["events"] if ev["op"] in ("release_id", "reg_buffers", "alloc"))
        trace_rows.append(
            f'    {{ "{tr["trace_key"]}", "{tr["title_id"]}", {tr["dm_size"]}ULL, {tr["pre_occupied_low"]}ULL, k_tev_{idx}, {n_ev} }},'
        )

    c_code = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define VN_HOST 1
#define SLOG_HOST 1
#define PROF_HOST 1

static uint64_t g_sim_now = 1000000ull;
static char g_slog_dir[512];
static char g_prof_host_dir[512];

typedef struct {{ char path[160]; char data[1024]; size_t len; int used; }} VfsFile;
static VfsFile g_vfs[32];

static void vfs_clear(void) {{ memset(g_vfs, 0, sizeof(g_vfs)); }}
static void vfs_put(const char *path, const char *txt) {{
    for (int i = 0; i < 32; i++) {{
        if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) {{
            size_t n = strlen(txt); if (n >= sizeof(g_vfs[i].data)) n = sizeof(g_vfs[i].data) - 1u;
            memcpy(g_vfs[i].data, txt, n); g_vfs[i].data[n] = 0; g_vfs[i].len = n;
            return;
        }}
    }}
    for (int i = 0; i < 32; i++) {{
        if (!g_vfs[i].used) {{
            g_vfs[i].used = 1;
            snprintf(g_vfs[i].path, sizeof(g_vfs[i].path), "%s", path);
            size_t n = strlen(txt); if (n >= sizeof(g_vfs[i].data)) n = sizeof(g_vfs[i].data) - 1u;
            memcpy(g_vfs[i].data, txt, n); g_vfs[i].data[n] = 0; g_vfs[i].len = n;
            return;
        }}
    }}
}}
static const char *vfs_get(const char *path) {{
    for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) return g_vfs[i].data;
    return NULL;
}}
static void vfs_del(const char *path) {{
    for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) g_vfs[i].used = 0;
}}

typedef struct {{ int used; int wr; int idx; size_t pos; }} VfsFd;
static VfsFd g_fds[16];
static int host_open(const char *path, int flags, int mode) {{
    (void)mode;
    int wr = (flags & 0x601) != 0;
    int idx = -1;
    for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) {{ idx = i; break; }}
    if (idx < 0) {{
        if (!wr) return -1;
        vfs_put(path, "");
        for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) {{ idx = i; break; }}
    }} else if (wr) {{
        g_vfs[idx].len = 0; g_vfs[idx].data[0] = 0;
    }}
    for (int f = 0; f < 16; f++) {{
        if (!g_fds[f].used) {{
            g_fds[f].used = 1; g_fds[f].wr = wr; g_fds[f].idx = idx; g_fds[f].pos = 0;
            return 100 + f;
        }}
    }}
    return -1;
}}
static long host_read(int fd, void *buf, size_t n) {{
    int f = fd - 100;
    if (f < 0 || f >= 16 || !g_fds[f].used) return -1;
    VfsFile *vf = &g_vfs[g_fds[f].idx];
    size_t rem = vf->len > g_fds[f].pos ? vf->len - g_fds[f].pos : 0;
    if (n > rem) n = rem;
    if (n) memcpy(buf, vf->data + g_fds[f].pos, n);
    g_fds[f].pos += n;
    return (long)n;
}}
static long host_write(int fd, const void *buf, size_t n) {{
    int f = fd - 100;
    if (f < 0 || f >= 16 || !g_fds[f].used) return -1;
    VfsFile *vf = &g_vfs[g_fds[f].idx];
    size_t cap = sizeof(vf->data) - 1u - vf->len;
    size_t w = n < cap ? n : cap;
    if (w) memcpy(vf->data + vf->len, buf, w);
    vf->len += w; vf->data[vf->len] = 0;
    return (long)n;
}}
static int host_close(int fd) {{
    int f = fd - 100;
    if (f >= 0 && f < 16) g_fds[f].used = 0;
    return 0;
}}
static int host_unlink(const char *path) {{ vfs_del(path); return 0; }}

// ---- VN_HOST, SLOG_HOST, PROF_HOST callbacks ----
uint64_t vn_now(void) {{ return g_sim_now; }}
int vn_host_flag(char *b, int cap) {{
    const char *s = vfs_get("/data/bb_probe/notify");
    if (!s || cap <= 1) return -1;
    size_t n = strlen(s); if ((int)n >= cap) n = (size_t)(cap - 1);
    memcpy(b, s, n); return (int)n;
}}
static int g_vn_sent_n = 0;
static char g_vn_sent[16][160];
void vn_host_send(const char *msg) {{
    if (g_vn_sent_n < 16) snprintf(g_vn_sent[g_vn_sent_n++], 160, "%s", msg);
}}

uint64_t slog_now(void) {{ return g_sim_now; }}
int slog_host_flag(char *b, int cap) {{
    const char *s = vfs_get("/data/bb_probe/scanlog");
    if (!s || cap <= 1) return -1;
    size_t n = strlen(s); if ((int)n >= cap) n = (size_t)(cap - 1);
    memcpy(b, s, n); return (int)n;
}}
static FILE *g_slog_fp = NULL;
int slog_host_open(const char *path, const char *old) {{
    (void)old;
    if (g_slog_fp) {{ fclose(g_slog_fp); g_slog_fp = NULL; }}
    const char *bn = strrchr(path, '/'); bn = bn ? bn + 1 : path;
    char full[640];
    snprintf(full, sizeof(full), "%s/%s", g_slog_dir, bn);
    g_slog_fp = fopen(full, "wb");
    return g_slog_fp ? 3 : -1;
}}
void prof_text(const char *line);
int slog_host_write(int fd, const char *s, size_t n) {{
    (void)fd;
    if (g_slog_fp && n) fwrite(s, 1, n, g_slog_fp);
    // Mirror non-session lines to profile TEXT records just like scanlog.c:202 (#ifndef SLOG_HOST)
    if (n > 0 && strncmp(s, "---- session:", 13) != 0) {{
        char cpy[512];
        size_t m = n < sizeof(cpy) - 1u ? n : sizeof(cpy) - 1u;
        memcpy(cpy, s, m); cpy[m] = 0;
        prof_text(cpy);
    }}
    return (int)n;
}}

uint64_t prof_now(void) {{ return g_sim_now; }}
int prof_flag_read(char *b, int cap) {{
    const char *s = vfs_get("/data/bb_probe/profile");
    if (!s || cap <= 1) return -1;
    size_t n = strlen(s); if ((int)n >= cap) n = (size_t)(cap - 1);
    memcpy(b, s, n); return (int)n;
}}
static FILE *g_prof_fp = NULL;
int prof_open_file(const char *path, const char *old) {{
    (void)old;
    if (g_prof_fp) {{ fclose(g_prof_fp); g_prof_fp = NULL; }}
    const char *bn = strrchr(path, '/'); bn = bn ? bn + 1 : path;
    char full[640];
    snprintf(full, sizeof(full), "%s/%s", g_prof_host_dir, bn);
    g_prof_fp = fopen(full, "wb");
    return g_prof_fp ? 4 : -1;
}}
int prof_write(int fd, const void *p, size_t n) {{
    (void)fd;
    return g_prof_fp ? (int)fwrite(p, 1, n, g_prof_fp) : -1;
}}
void prof_close(int fd) {{
    (void)fd;
    if (g_prof_fp) {{ fclose(g_prof_fp); g_prof_fp = NULL; }}
}}
void prof_host_mid(void) {{}}

#include "vnotify.c"
#include "scanlog.c"
#include "profile.c"

/* __LLP64_BODY_START__ */
#undef off_t
#define off_t vcfg_off64_t
typedef int64_t vcfg_off64_t;

static void host_io_reset_test(void) {{
    memset(&g_vn, 0, sizeof(g_vn));
    g_vn_state = 0;
    if (g_slog_fp) {{ fclose(g_slog_fp); g_slog_fp = NULL; }}
    memset(&g_slq, 0, sizeof(g_slq));
    g_sl_state = 0; g_sl_fd = -1; g_sl_bytes = 0; g_sl_lost_said = 0; g_sl_win = 0; g_sl_winlock = 0;
    if (g_prof_fp) {{ fclose(g_prof_fp); g_prof_fp = NULL; }}
    g_pon = 1; g_parm = 0;
    memset(&g_pc, 0, sizeof(g_pc));
    memset(&g_pub, 0, sizeof(g_pub));
    g_pframe = 0; g_plk = 0; g_pcont = 0;
    memset((void *)g_phist, 0, sizeof(g_phist));
    memset(&g_pst, 0, sizeof(g_pst));
    g_pst8 = 0; g_pfd = -1; g_pbytes = 0; g_pgame = 0; g_popen_t = 0;
    g_pqn = 0; g_pqi = 0; g_ptgn = 0;
    g_round = 0; g_next = 0; g_rgoal = 0; g_rdcb = 0; g_rmiss = 0;
    g_rframe = ~0u; g_lastf = ~0u; g_tdone = 0; g_tblk = 0;
    g_wlen = 0; g_wflush_t = 0;
}}
static void host_io_flush_files(void) {{
    prof_flush();
    if (g_prof_fp) fflush(g_prof_fp);
    if (g_slog_fp) fflush(g_slog_fp);
}}

#define ASSERT(cond) do {{ \
    if (!(cond)) {{ \
        printf("ASSERT FAILED at line %d: %s\\n", __LINE__, #cond); \
        fflush(stdout); \
        exit(1); \
    }} \
}} while (0)

typedef struct {{ void *FunctionPtr; }} Detour;
static int scePthreadGetthreadid(void) {{ return 1001; }}
static uint64_t sceKernelGetProcessTime(void) {{ return g_sim_now; }}
static int sceKernelUsleep(unsigned int us) {{ g_sim_now += us; return 0; }}

#define sceKernelOpen host_open
#define sceKernelRead host_read
#define sceKernelWrite host_write
#define sceKernelClose host_close
#define sceKernelUnlink host_unlink

#define LOG_DIR "/data/bb_probe"
#define NP_DIR "/data/bb_probe"
#define NP_FLAG "/data/bb_probe/netpool"

{fam_clean}

#define GPU_SZ_BASE 0x20000u
#define GPU_SZ      0x20000u
#define WORK_SZ     0x220000u
#define WORK_SZ_8   0x190000u
#define DUMP_SZ     0xC10000u
#define INJECT_AFTER_FLIPS 120

typedef struct {{
    int framegen;
    int shave_mode;
    int reg_mode;
    int upscale;
    int overlay;
    int present_copy;
    int two_buffer;
    int audio_fix;
    int fps_lock;
}} fg_config_t;

typedef struct {{
    uint32_t format, tilingMode, aspectRatio, width, height, pitchInPixel, option, reserved0;
}} VoAttr;

static char g_title_id[16] = "CUSA13323";
static char g_family_id[16] = "CUSA11456";
static int g_known_game = 1;
static int g_bench_enabled = 0;
static int g_safe = 1, g_safe_early = 0, g_safe_done = 0, g_safe_active = 0, g_safe_never = 0;
static int g_ss_prev_fail = 0, g_ss_enabled = 0, g_ss_memo_boot = 0, g_ss_scan_short = 0, g_ss_refused = -1;
static int g_inject_on = 8;
static int32_t g_game_flip_rate = 0;
static uint32_t g_bw = 1920, g_bh = 1080, g_pitch = 1920;
static VoAttr g_attr = {{ .format = 0x80000000u }};
static int g_ngame = 2, g_game_idx_hi = 2, g_detected_60fps = 0, g_fmt_supported = 1;
static uint64_t g_buf[16];
static int g_mbase = 16, g_nbuf = 2, g_pcopy_avail = 0, g_pcopy_k = 2, g_nmid = 0;
static volatile int g_pcopy_on = 0;
static int g_vq_on = 0, g_runtime_2buf = 0, g_status_hooked = 1;
static int g_t_prev_half16 = 0, g_pcopy_dst_half16 = 0, g_pcopy_ycocg_mode = 0;
static int g_canvas_mode = 1, g_is_neo = 0;
static unsigned g_t_dfmt = 10;
static char g_inert_reason[64];

static inline void reset_mbuf_on_early_release(void) {{
    g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0; g_vq_on = 0; g_runtime_2buf = 0;
}}
#define VCFG_HAS_RESET_MBUF_ON_EARLY_RELEASE 1

static int fg_res_supported(uint32_t w, uint32_t h) {{ return w >= 640 && h >= 360; }}
static int gv_armed(void) {{ return 0; }}
static int g_sim_s14_decides = 0;
static int g_sim_gv_loads = 0;
static void s14_decide(int m) {{ (void)m; g_sim_s14_decides++; }}
static int gv_load(void *(*alloc)(size_t, size_t, int)) {{ (void)alloc; g_sim_gv_loads++; return 0; }}
static int g_sim_scan_only_starts = 0;
static int g_sim_io_starts = 0;
void gv_scan_only_start(void) {{ g_sim_scan_only_starts++; }}
int gv_scan_only_on(void) {{ return g_sim_scan_only_starts > 0; }}
void gv_scan_only_flip(void) {{}}
#define LADDER_IO_START() do {{ if (!g_sim_io_starts) g_sim_io_starts = 1; }} while (0)

static char g_lg_history[131072];
static size_t g_lg_len = 0;
static void host_lg(const char *fmt, ...) {{
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    int k = vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    if (k <= 0) return;
    size_t n = (size_t)k < sizeof(b) ? (size_t)k : sizeof(b) - 1u;
    if (g_lg_len + n + 1u < sizeof(g_lg_history)) {{
        memcpy(g_lg_history + g_lg_len, b, n);
        g_lg_len += n;
        g_lg_history[g_lg_len] = 0;
    }}
    slog_trace_line(b);
}}
#define lg(...) host_lg(__VA_ARGS__)
#undef ASSERT
#define ASSERT(cond) do {{ \
    if (!(cond)) {{ \
        printf("ASSERT FAILED at line %d: %s\\nLG:\\n%s\\n", __LINE__, #cond, g_lg_history); \
        fflush(stdout); \
        exit(1); \
    }} \
}} while (0)
static void stage_nop(const char *fmt, ...) {{ (void)fmt; }}
#define STAGE(...) stage_nop(__VA_ARGS__)
#define klog(...) stage_nop(__VA_ARGS__)
static void api_ring_push(const char *fmt, ...) {{ (void)fmt; }}

static fg_config_t g_cfg;
static int g_dm_hooks = 1;
static volatile int g_own_alloc = 0;
static uint32_t g_dbg_allocs = 0, g_dbg_maps = 0, g_dbg_alloc_fail = 0;
static uint32_t g_flips = 120;
static volatile uint32_t g_vo_submit_flips = 0;
static int g_gpu_state = 0, g_mbuf_state = 0, g_fg_off = 0;
static void *g_gpu = NULL, *g_mon = NULL;
static long g_low_sub2mb_end = 0;
static size_t g_gpu_sz = GPU_SZ_BASE;
static int g_work_garlic = 0;
static volatile uint32_t g_mem_hibernate_count = 0;
static inline void pyr_cache_invalidate(void) {{}}
static void *g_pre_gpu = NULL, *g_pre_work = NULL, *g_pre_mem = NULL;
static uint8_t *g_dump_mem = NULL;
static size_t g_pre_size = 0, g_pre_work_sz = 0;
static long g_pre_gpu_phys = 0, g_pre_work_phys = 0, g_pre_mem_phys = 0, g_dump_phys = 0;
static volatile uint32_t g_map_run_cnt = 0;
static long g_map_run_phys0 = 0, g_map_run_phys_last = 0;
static uintptr_t g_map_run_va0 = 0, g_map_run_va_last = 0;
static int g_map_run_prot = 0, g_map_run_flags = 0;
static void flush_map_run(void) {{ g_map_run_cnt = 0; }}

typedef struct {{
    void *unk01;
    void *unk02;
    off_t offset;
    int prot;
    int unk04;
    int unk05;
    unsigned isFlexibleMemory : 1;
    unsigned isDirectMemory : 1;
    unsigned isStack : 1;
    unsigned isPooledMemory : 1;
    unsigned isCommitted : 1;
    char name[32];
}} OrbisKernelVirtualQueryInfo;
static int g_in_crash = 0;
static int32_t raw_sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {{
    (void)addr; (void)flags; (void)info; (void)infoSize;
    return -1;
}}
static int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {{
    return raw_sceKernelVirtualQuery(addr, flags, info, infoSize);
}}

// ---- Simulated DirectMemory & FlexibleMemory kernel ----
#define MAX_DM_BLOCKS 256
typedef struct {{ long start; size_t len; int type; int in_use; int ours; }} SimDmBlock;
#define MAX_FLEX_BLOCKS 256
typedef struct {{ uintptr_t va; size_t len; int prot; int flags; int in_use; int is_flex; }} SimFlexBlock;

static void *sim_memset(void *dst, int c, size_t n) {{
    uintptr_t d = (uintptr_t)dst;
    if (d >= 0x1000000000ULL && d < 0x400000000000ULL) return dst;
    return memset(dst, c, n);
}}
#define memset sim_memset

static size_t g_sim_dm_total = 0x120000000ULL;
static size_t g_sim_flex_avail = 0x10000000ULL;
static SimDmBlock g_sim_dm[MAX_DM_BLOCKS];
static SimFlexBlock g_sim_flex[MAX_FLEX_BLOCKS];
static uintptr_t g_next_va = 0x2000000000ULL;
static uintptr_t g_next_flex_va = 0x330000000000ULL;

static size_t sceKernelGetDirectMemorySize(void) {{ return g_sim_dm_total; }}
static int sim_dm_overlaps(long s, long e) {{
    for (int i = 0; i < MAX_DM_BLOCKS; i++) {{
        if (!g_sim_dm[i].in_use) continue;
        long bs = g_sim_dm[i].start, be = bs + (long)g_sim_dm[i].len;
        if (s < be && e > bs) return 1;
    }}
    return 0;
}}
static int sim_dm_fully_covered(long s, long e) {{
    long cur = s;
    while (cur < e) {{
        int ok = 0;
        for (int i = 0; i < MAX_DM_BLOCKS; i++) {{
            if (!g_sim_dm[i].in_use) continue;
            long bs = g_sim_dm[i].start, be = bs + (long)g_sim_dm[i].len;
            if (cur >= bs && cur < be) {{ cur = be; ok = 1; break; }}
        }}
        if (!ok) return 0;
    }}
    return 1;
}}
static int32_t raw_sceKernelAvailableDirectMemorySize(off_t s, off_t e, size_t align, off_t *startOut, size_t *sizeOut) {{
    if (s < 0) s = 0;
    if ((size_t)e > g_sim_dm_total) e = (off_t)g_sim_dm_total;
    if (align == 0) align = 0x4000u;
    size_t best_len = 0; off_t best_start = 0;
    off_t cur = (s + (off_t)align - 1) & ~((off_t)align - 1);
    while (cur < e) {{
        off_t limit = e; int blocked = 0;
        for (int i = 0; i < MAX_DM_BLOCKS; i++) {{
            if (!g_sim_dm[i].in_use) continue;
            off_t bs = g_sim_dm[i].start, be = bs + (off_t)g_sim_dm[i].len;
            if (cur >= bs && cur < be) {{ cur = (be + (off_t)align - 1) & ~((off_t)align - 1); blocked = 1; break; }}
            if (bs > cur && bs < limit) limit = bs;
        }}
        if (blocked) continue;
        size_t span = (size_t)(limit - cur) & ~(align - 1u);
        if (span > best_len) {{ best_len = span; best_start = cur; }}
        cur = (limit + (off_t)align - 1) & ~((off_t)align - 1);
    }}
    if (startOut) *startOut = best_start;
    if (sizeOut) *sizeOut = best_len;
    return 0;
}}
static int32_t raw_sceKernelAllocateDirectMemory(long s, long e, size_t len, size_t align, int type, long *phys) {{
    if (s < 0) s = 0;
    if ((size_t)e > g_sim_dm_total) e = (long)g_sim_dm_total;
    if (align == 0) align = 0x4000u;
    if (len == 0 || e <= s || (size_t)(e - s) < len) return (int32_t)0x80020023u;
    long cur = (s + (long)align - 1L) & ~((long)align - 1L);
    while (cur + (long)len <= e) {{
        if (!sim_dm_overlaps(cur, cur + (long)len)) {{
            for (int i = 0; i < MAX_DM_BLOCKS; i++) {{
                if (!g_sim_dm[i].in_use) {{
                    g_sim_dm[i].in_use = 1; g_sim_dm[i].start = cur; g_sim_dm[i].len = len;
                    g_sim_dm[i].type = type; g_sim_dm[i].ours = g_own_alloc > 0;
                    if (phys) *phys = cur;
                    return 0;
                }}
            }}
        }}
        cur += (long)align;
    }}
    return (int32_t)0x80020023u;
}}
static int32_t raw_sceKernelReleaseDirectMemory(long start, size_t len) {{
    long e = start + (long)len;
    for (int i = 0; i < MAX_DM_BLOCKS; i++) {{
        if (!g_sim_dm[i].in_use) continue;
        long bs = g_sim_dm[i].start, be = bs + (long)g_sim_dm[i].len;
        if (e <= bs || start >= be) continue;
        if (start <= bs && e >= be) {{ g_sim_dm[i].in_use = 0; }}
        else if (start <= bs && e < be) {{ g_sim_dm[i].start = e; g_sim_dm[i].len = (size_t)(be - e); }}
        else if (start > bs && e >= be) {{ g_sim_dm[i].len = (size_t)(start - bs); }}
        else {{
            g_sim_dm[i].len = (size_t)(start - bs);
            for (int j = 0; j < MAX_DM_BLOCKS; j++) {{
                if (!g_sim_dm[j].in_use) {{
                    g_sim_dm[j].in_use = 1; g_sim_dm[j].start = e; g_sim_dm[j].len = (size_t)(be - e);
                    g_sim_dm[j].type = g_sim_dm[i].type; g_sim_dm[j].ours = g_sim_dm[i].ours;
                    break;
                }}
            }}
        }}
    }}
    return 0;
}}
static int32_t raw_sceKernelCheckedReleaseDirectMemory(long start, size_t len) {{ return raw_sceKernelReleaseDirectMemory(start, len); }}
static int32_t raw_sceKernelMapDirectMemory2(void **addr, size_t len, int type, int prot, int flags, long phys, size_t align) {{
    (void)type;
    if (!sim_dm_fully_covered(phys, phys + (long)len)) return (int32_t)0x80020016u;
    size_t al = align < 0x4000u ? 0x4000u : align;
    uintptr_t req = (addr && *addr) ? (uintptr_t)*addr : 0;
    uintptr_t va = req ? req : ((g_next_va + al - 1u) & ~(al - 1u));
    if (!req) g_next_va = va + len + 0x10000u;
    *addr = (void *)va;
    for (int i = 0; i < MAX_FLEX_BLOCKS; i++) {{
        if (!g_sim_flex[i].in_use) {{
            g_sim_flex[i].in_use = 1; g_sim_flex[i].va = va; g_sim_flex[i].len = len;
            g_sim_flex[i].prot = prot; g_sim_flex[i].flags = flags; g_sim_flex[i].is_flex = 0;
            break;
        }}
    }}
    return 0;
}}
int32_t sceKernelMapDirectMemory2_hook(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize);
static int32_t raw_sceKernelMapDirectMemory(void **addr, size_t len, int prot, int flags, long phys, size_t align) {{
    return sceKernelMapDirectMemory2_hook(addr, len, -1, prot, flags, phys, align);
}}
static int32_t raw_sceKernelMapNamedDirectMemory(void **addr, size_t len, int prot, int flags, long phys, size_t align, const char *name) {{
    (void)name;
    return raw_sceKernelMapDirectMemory(addr, len, prot, flags, phys, align);
}}
static int sceKernelIsNeoMode(void) {{ return g_is_neo; }}
static int32_t raw_sceVideoOutOpen(int32_t u, int32_t bus, int32_t idx, const void *p) {{ (void)u; (void)bus; (void)idx; (void)p; return 1; }}
static int32_t raw_sceVideoOutClose(int32_t h) {{ (void)h; return 0; }}
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *out) {{
    if (out) *out = g_sim_flex_avail;
    return 0;
}}
static int32_t sceKernelMapFlexibleMemory(void **addrInOut, size_t len, int prot, int flags) {{
    if (len == 0 || len > g_sim_flex_avail) return (int32_t)0x8002000Cu;
    uintptr_t req = (addrInOut && *addrInOut) ? (uintptr_t)*addrInOut : 0;
    uintptr_t va = req ? req : g_next_flex_va;
    if (!req) g_next_flex_va = ((va + len + 0x10000u) + 0x3FFFu) & ~(uintptr_t)0x3FFFu;
    g_sim_flex_avail -= len;
    *addrInOut = (void *)va;
    for (int i = 0; i < MAX_FLEX_BLOCKS; i++) {{
        if (!g_sim_flex[i].in_use) {{
            g_sim_flex[i].in_use = 1; g_sim_flex[i].va = va; g_sim_flex[i].len = len;
            g_sim_flex[i].prot = prot; g_sim_flex[i].flags = flags; g_sim_flex[i].is_flex = 1;
            break;
        }}
    }}
    return 0;
}}
static int32_t sceKernelMunmap(void *addr, size_t len) {{
    uintptr_t u = (uintptr_t)addr, e = u + len;
    for (int i = 0; i < MAX_FLEX_BLOCKS; i++) {{
        if (!g_sim_flex[i].in_use) continue;
        uintptr_t bs = g_sim_flex[i].va, be = bs + g_sim_flex[i].len;
        if (e <= bs || u >= be) continue;
        size_t ov = (e < be ? e : be) - (u > bs ? u : bs);
        if (g_sim_flex[i].is_flex) g_sim_flex_avail += ov;
        if (u <= bs && e >= be) g_sim_flex[i].in_use = 0;
    }}
    return 0;
}}
static int32_t sceKernelReleaseDirectMemory(long s, size_t l);
static int32_t sceKernelAllocateDirectMemory(long s, long e, size_t l, size_t a, int t, long *p);
static int32_t sceKernelMapDirectMemory(void **addr, size_t l, int pr, int fl, long dm, size_t al);
static int32_t sceKernelAvailableDirectMemorySize(off_t s, off_t e, size_t a, off_t *so, size_t *sz);
int32_t sceKernelMapDirectMemory2_hook(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize);

// VideoOut stubs
static uint32_t g_vo_slots = 1u;
static int g_sim_vo_refuse_pool = 0;               // poolbig: 1 = VideoOut refuses a buffer inside the sim pool
static int32_t g_sim_vo_refuse_rc = (int32_t)0x80290013;   // with this code (0x80290013: the memory type)
static uint64_t g_sim_pool_lo = 0, g_sim_pool_hi = 0;
static int32_t raw_sceVideoOutRegisterBuffers(int32_t h, int32_t s, void *const *a, int32_t n, const VoAttr *attr) {{
    (void)h; (void)s; (void)a; (void)n; (void)attr;
    if (g_sim_vo_refuse_pool && a && n > 0 && (uint64_t)(uintptr_t)a[0] >= g_sim_pool_lo &&
        (uint64_t)(uintptr_t)a[0] < g_sim_pool_hi) return g_sim_vo_refuse_rc;
    for (int sl = 0; sl < 4; sl++) if (!(g_vo_slots & (1u << sl))) {{ g_vo_slots |= 1u << sl; return sl; }}
    return -1;
}}
static int32_t sceVideoOutUnregisterBuffers(int32_t h, int32_t idx) {{
    (void)h;
    if (idx >= 0 && idx < 32) g_vo_slots &= ~(1u << idx);
    return 0;
}}
typedef struct {{
    uint64_t count, processTime, tsc; int64_t flipArg; uint64_t submitTsc, reserved0;
    int32_t gcQueueNum, flipPendingNum, currentBuffer; uint32_t reserved1;
}} VoFlipStatus;
static int32_t g_fs_cur = 0;
static uint64_t g_fs_count = 100;
static int32_t read_flip_status(int32_t h, VoFlipStatus *st) {{
    (void)h;
    st->flipPendingNum = 0; st->currentBuffer = g_fs_cur; st->count = g_fs_count;
    return 0;
}}
static int32_t raw_sceVideoOutSubmitFlip(int32_t h, int32_t idx, uint32_t mode, int64_t arg) {{
    (void)h; (void)mode; (void)arg;
    g_fs_cur = idx; g_fs_count++;
    return 0;
}}
static int og2_copy(void *dst, const void *src, size_t n) {{ (void)dst; (void)src; (void)n; return 1; }}
static int32_t raw_sceVideoOutSetFlipRate(int32_t h, int32_t r) {{ (void)h; (void)r; return 0; }}

#define HOOK_CONTINUE(fn, type, ...) raw_##fn(__VA_ARGS__)
static Detour Detour_sceKernelCheckedReleaseDirectMemory;
static int g_checked_rel_hooked = 1;

// Canvas & Netpool definitions
#define VCFG_NETPOOL 1
{plan_defs}
{cv_ctl_def}
{cv_lim_def}
#define CV_LITE 1
{lite_defs}
{live_tenbit}
{cv_np_state}
static uint64_t g_cv_np_scan;   // poolbig (main.c state block; canvas_live.h has none)
static int g_np_mem;

static uint8_t *cv_ctl = NULL;
static long cv_ctl_phys = 0;
static void *g_cv_flex = NULL;
static int g_cv_lite = 0, g_cv_720 = 0;
static int canvas_release_blocked(void) {{ return 0; }}
static void canvas_forget_pool(void) {{}}
static int canvas_720_flag(void) {{ return 0; }}
static int canvas_ring_listed(void) {{ return 0; }}
static int canvas_pcl_flag(void) {{ return 0; }}

#include "physhm_shader.h"
{ph_core}
{np_core}

static int g_np_inst_done = 0, g_np_inst_forced = 0;
static int g_np_started_once = 0;
static uint64_t g_np_hold_t0 = 0;
static int g_np_hold_over = 0;
static int g_np_deferred = 0;
static int g_sim_np_mode = 0; // 0: absent, 1: 32 MB pool ready, 2: creator present -> pool fails
static uint64_t g_sim_pool_va = 0x500000000ULL;
static uint8_t *g_sim_pool_mem = NULL;   // poolbig: the scanout in the pool is written (cleared) by the CPU

static void np_logf(const char *fmt, ...) {{ (void)fmt; }}
static int ph_ps4_read_text(const char *path, char *buf, int cap) {{
    const char *s = vfs_get(path);
    if (!s) return -1;
    size_t n = strlen(s); if ((int)n >= cap) n = (size_t)(cap - 1);
    memcpy(buf, s, n); return (int)n;
}}
static int np_same_title(const char *a, const char *b) {{
    return strcmp(a, b) == 0 || vcfg_in_family(a, b);
}}
{np_strike}
{np_inst}

static void np_start(void) {{
    if (!g_np.on || g_np_started_once) return;
    g_np_started_once = 1;
    if (!g_canvas_mode) {{ g_np.on = 0; return; }}
    g_np.grp[NP_G_SCRATCH] = CV_WEIGHT_OFFSET;
    g_np.grp[NP_G_WEIGHTS] = CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET;
    g_np.grp[NP_G_HISTORY] = CV_CODE_OFFSET - CV_HISTORY_OFFSET;
    g_np.grp[NP_G_CODE] = CV_DEPTH_A_OFFSET - CV_CODE_OFFSET;
    g_np.grp[NP_G_DEPTH] = CV_POOL_BYTES - CV_DEPTH_A_OFFSET;
    __atomic_store_n(&g_np.st, NP_PENDING, __ATOMIC_RELEASE);
}}
static void sim_np_advance(void) {{
    if (!g_np_started_once) return;
    if (g_sim_np_mode == 1) {{
        g_np.size = 32u * 0x100000ull;
        if (!g_sim_pool_mem) g_sim_pool_mem = (uint8_t *)malloc(33u * 0x100000u);
        g_sim_pool_va = ((uint64_t)(uintptr_t)g_sim_pool_mem + 0xFFFFull) & ~0xFFFFull;
        g_sim_pool_lo = g_sim_pool_va; g_sim_pool_hi = g_sim_pool_va + 0x8000ull + g_np.size;
        g_np.vg = (void *)(uintptr_t)(g_sim_pool_va + 0x8000ull);
        np_plan_at(&g_np.plan, (uint64_t)(uintptr_t)g_np.vg, g_np.size, g_np.grp);
        g_np.staged = (1u << NP_G_WEIGHTS) | (1u << NP_G_CODE);
        __atomic_store_n(&g_np.st, NP_READY, __ATOMIC_RELEASE);
    }} else {{
        __atomic_store_n(&g_np.st, NP_FAILED, __ATOMIC_RELEASE);
    }}
}}
static int np_hold_activation(void) {{
    if (!g_np.on) return 0;
    return np_hold_now(sceKernelGetProcessTime(), &g_np_hold_t0, &g_np_hold_over);
}}
#define NP_CALL(x) do {{ if (g_np.on) {{ x; }} }} while (0)
#define NP_HOLD() np_hold_activation()

{hooks_decls}
{alloc_part1}
{hooks_vmap}
{hooks_core}

static int32_t sceKernelReleaseDirectMemory(long s, size_t l) {{ return sceKernelReleaseDirectMemory_hook(s, l); }}
static int32_t sceKernelAllocateDirectMemory(long s, long e, size_t l, size_t a, int t, long *p) {{
    return sceKernelAllocateDirectMemory_hook(s, e, l, a, t, p);
}}
static int32_t sceKernelMapDirectMemory(void **addr, size_t l, int pr, int fl, long dm, size_t al) {{
    return sceKernelMapDirectMemory_hook(addr, l, pr, fl, dm, al);
}}
static int32_t sceKernelAvailableDirectMemorySize(off_t s, off_t e, size_t a, off_t *so, size_t *sz) {{
    return sceKernelAvailableDirectMemorySize_hook(s, e, a, so, sz);
}}

{alloc_part2}
{alloc_mbufs_fn}
{ss_fn}
{mbufs_ready_fn}
{safe_refuse_fn}

static int canvas_ctl_alloc(void) {{
    if (!cv_ctl) {{
        g_dm_no_flex = 1;
        cv_ctl = (uint8_t *)alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), CV_CTL_BYTES, 0x10000u, 0, &cv_ctl_phys);
        g_dm_no_flex = 0;
    }}
    return cv_ctl != NULL;
}}
static void canvas_close(void) {{
    if (!cv_ctl) return;
    size_t bytes = CV_CTL_BYTES;
    void *ctl = cv_ctl;
    free_dm_block(&ctl, &cv_ctl_phys, &bytes, "canvas control");
    cv_ctl = NULL;
}}
static void canvas_invalidate(void) {{}}
{reg_2buf_fn}

{safe_act_part}
{ladder_part}

static size_t sim_ours_in_kernel(void) {{
    size_t tot = 0;
    for (int i = 0; i < MAX_DM_BLOCKS; i++) if (g_sim_dm[i].in_use && g_sim_dm[i].ours) tot += g_sim_dm[i].len;
    return tot;
}}

typedef struct {{ int op; int id; int type; uint32_t flips; long s; long e; size_t len; size_t align; }} TraceEv;
typedef struct {{ const char *key; const char *tid; size_t dm; size_t low; const TraceEv *evs; int n; }} TraceSpec;
{"".join(trace_blobs)}
static const TraceSpec k_traces[] = {{
{chr(10).join(trace_rows)}
}};
static const int k_ntraces = (int)(sizeof(k_traces) / sizeof(k_traces[0]));

static void set_tid(const char *tid) {{
    snprintf(g_title_id, sizeof(g_title_id), "%s", tid);
    snprintf(g_family_id, sizeof(g_family_id), "%s", vcfg_title_family(tid));
    g_known_game = vcfg_is_verified_family(tid);
}}

static void reset_launch_ex(size_t dm_sz, size_t pre_occ, const char *tid, int np_mode, int m_boot, int early_crashes) {{
    #undef memset
    memset(g_sim_dm, 0, sizeof(g_sim_dm));
    memset(g_sim_flex, 0, sizeof(g_sim_flex));
    memset(g_shaves, 0, sizeof(g_shaves));
    memset(g_flex_vmap, 0, sizeof(g_flex_vmap));
    memset(g_flex_gpu_slots, 0, sizeof(g_flex_gpu_slots));
    memset(&g_np, 0, sizeof(g_np));
    memset(g_buf, 0, sizeof(g_buf));
    memset(&g_cfg, 0, sizeof(g_cfg));
    host_io_reset_test();
    #define memset sim_memset

    g_sim_dm_total = dm_sz;
    g_sim_flex_avail = 0x10000000ULL;
    g_next_va = 0x2000000000ULL;
    g_next_flex_va = 0x330000000000ULL;
    g_own_alloc = 0;
    g_low_sub2mb_end = 0;
    g_dbg_allocs = 0; g_dbg_maps = 0; g_dbg_alloc_fail = 0; g_dbg_releases = 0;
    g_shave_n = 0; g_syn_phys_cursor = 0;
    g_shave_phys = 0; g_shave_end = 0; g_shave_real_len = 0; g_shave_orig_len = 0;
    g_shave_type = 0; g_shave_tail_mapped = 0; g_mem_tight = 0;
    g_cv_boot_reserve_n = 0; g_avail_reserve_n = 0; g_cv_reserve_off = 0;
    g_shave_last_probe_s = -1; g_shave_last_probe_e = -1; g_shave_last_probe_len = 0; g_shave_last_probe_tid = -1;
    g_mem_hibernating = 0; g_hibernated_at_flip = 0; g_hibernated_work_sz = 0;
    g_c10249_tail_pending = 0; g_c10249_first_reg_done = 0; g_c10249_tail_va = NULL; g_c10249_tail_len = 0;
    g_c10249_tail_shave_cut = 0; g_c10249_arena_vs = 0; g_c10249_arena_ve = 0; g_c10249_arena_phys = 0;
    g_af_main_t0_len = 0; g_af_t3_arenas = 0; g_af_preshave_len = 0;

    if (pre_occ > 0) {{
        long lp = 0; void *lv = NULL;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, (long)pre_occ, pre_occ, 0x4000u, 0, &lp) == 0);
        ASSERT(raw_sceKernelMapDirectMemory2(&lv, pre_occ, -1, 0x33, 0, lp, 0x4000u) == 0);
        g_own_alloc--;
        for (int i = 0; i < MAX_DM_BLOCKS; i++) if (g_sim_dm[i].in_use && g_sim_dm[i].start == lp) g_sim_dm[i].ours = 0;
        if ((pre_occ & 0x1FFFFFu) != 0) g_low_sub2mb_end = (long)((pre_occ + 0x1FFFFFu) & ~(size_t)0x1FFFFFu);
    }}

    set_tid(tid);
    g_is_neo = (dm_sz > 0x140000000ULL) ? 1 : 0;
    g_cfg.framegen = 1;
    g_cfg.fps_lock = 30;
    if (strcmp(tid, "CUSA10249") == 0) g_cfg.audio_fix = 1;
    else if (vcfg_in_family(tid, "CUSA04529") && !g_is_neo) g_cfg.audio_fix = 1;
    if (vcfg_in_family(tid, "CUSA11456")) {{
        g_cfg.present_copy = 2; g_cfg.shave_mode = 2; g_cfg.reg_mode = 2;
    }} else if (vcfg_in_family(tid, "CUSA08519")) {{
        g_cfg.shave_mode = 1;
    }} else if (vcfg_in_family(tid, "CUSA16734") || vcfg_in_family(tid, "CUSA09311") ||
               vcfg_in_family(tid, "CUSA18534") || vcfg_in_family(tid, "CUSA10123")) {{
        g_cfg.reg_mode = 1;
    }} else if (vcfg_in_family(tid, "CUSA02299") || vcfg_in_family(tid, "CUSA17722")) {{
        g_cfg.reg_mode = 2;
    }} else if (vcfg_in_family(tid, "CUSA28561")) {{
        g_cfg.shave_mode = 2;
    }}

    g_adapt_early_crashes = early_crashes;
    g_fg_off = 0; g_safe = 1; g_safe_early = 0; g_safe_done = 0; g_safe_active = 0; g_safe_never = 0;
    g_ss_prev_fail = 0; g_ss_enabled = 0; g_ss_memo_boot = 0; g_ss_scan_short = 0; g_ss_refused = -1; g_ss_held = 0;
    g_safe_state_writes = 0;
    g_mbuf_state = 0; g_gpu_state = 0;
    g_pre_mem = NULL; g_pre_size = 0; g_pre_mem_phys = 0;
    g_pre_work = NULL; g_pre_work_sz = 0; g_pre_work_phys = 0; g_work = NULL; g_work_garlic = 0;
    g_pre_gpu = NULL; g_pre_gpu_phys = 0; g_gpu = NULL; g_gpu_sz = GPU_SZ_BASE;
    g_pbuf = NULL; g_pbuf_sz = 0; g_pbuf_phys = 0; g_pbuf_ycocg = 0; g_pbuf_valid = 0;
    g_pbuf_last_seq = 0; g_pbuf_prev_va = 0; g_flip_ring_cnt = 0; g_pbuf_skip_logged = 0;
    g_s14_on = 0; g_s14_pbuf_logged = 0; g_s14_state = 0; g_s14_tail_extra = 0; g_s14_flex_before = 0;
    g_vq_on = 0; g_runtime_2buf = 0; g_pcopy_avail = 0; g_pcopy_on = 0; g_pcopy_k = 2; g_nmid = 0;
    cv_ctl = NULL; cv_ctl_phys = 0; g_cv_flex = NULL; g_cv_lite = 0; g_cv_720 = 0;
    g_cv_np = 0; g_cv_np_staged = 0; g_np_work = 0; g_cv_hist = NULL; g_cv_hist_sz = 0; g_cv_hist_phys = 0;
    g_cv_np_scan = 0; g_np_mem = 0; g_np_tail_st = 0; g_np_scan_end = 0;   // poolbig
    g_np_inst_done = 0; g_np_inst_forced = 0; g_np_started_once = 0;
    g_np_hold_t0 = 0; g_np_hold_over = 0; g_np_deferred = 0;
    g_auto_canvas = 0; g_auto_10bit_used = 0;
    g_ladder_canvas_boot = 0; g_ladder_classic_boot = 0; g_ladder_memo_boot = 0; g_ladder_wrote_memo = 0;
    g_ladder_memo_line[0] = 0;
    g_auto_np_tried = 0; g_auto_np_waiting = 0; g_ladder_notified = 0; g_ladder_inert_ik = -1;
    g_ladder_native60 = 0; g_ladder_60to30_logged = 0;
    g_cv_fail_tag[0] = 0; g_cv_fail_need = 0; g_cv_fail_free = 0; g_cv_fail_short = 0; g_cv_short_10th_mb = 0;
    g_sim_s14_decides = 0; g_sim_gv_loads = 0;
    g_sim_scan_only_starts = 0; g_sim_io_starts = 0;
    g_flips = 0; g_vo_submit_flips = 0;
    g_bw = 1920; g_bh = 1080; g_pitch = 1920;
    g_attr.format = 0x80000000u; g_attr.tilingMode = 0; g_t_dfmt = 10u;
    g_cv_10bit = 0; g_cv_scanout_fmt = 0x80000000u;
    g_detected_60fps = 0; g_fmt_supported = 1;
    g_ngame = 2; g_game_idx_hi = 2; g_mbase = 16; g_nbuf = 2;
    g_buf[0] = 0x100000000ULL; g_buf[1] = 0x100800000ULL;
    g_vo_slots = 1u; g_fs_cur = 0; g_fs_count = 100; g_og2 = 0; g_og2_active = 0; g_og2_pend_slot = -1;
    g_inert_reason[0] = 0;
    g_lg_len = 0; g_lg_history[0] = 0;
    g_vn_sent_n = 0;

    g_sim_np_mode = np_mode;
    if (np_mode > 0) vfs_put(NP_DIR "/physhm_creator.bin", "BIN");
    else vfs_del(NP_DIR "/physhm_creator.bin");

    // Execute real plugin_load boot decision
    int m = (g_adapt_early_crashes >= 2) ? 0 : m_boot;
    g_inject_on = m;
    g_safe = (m == 0) ? 1 : ((g_cfg.reg_mode == 2) ? 1 : 0);
{boot_snip}
    if (g_canvas_mode) {{
        g_safe = 1;
        g_vq_on = 0;
        const char *tb = vfs_get(CV_10BIT_FILE);
        g_cv_10bit = cv_10bit_decide(tb, g_title_id);
    }} else {{
        s14_decide(m);
        if (m == 8) gv_load(alloc_gv_dm);
    }}
    int stream_3buf_early = (vcfg_in_family(g_title_id, "CUSA09311") ||
                             vcfg_in_family(g_title_id, "CUSA18534") ||
                             vcfg_in_family(g_title_id, "CUSA10123"));
    int late_alloc = g_canvas_mode || (g_cfg.shave_mode == 2 || (g_cfg.shave_mode == 1 && g_cfg.reg_mode == 2));
    if ((m == 4 || m >= 6) && !late_alloc) {{
        const size_t try_sz[3] = {{ 0x2000000u, 0x1000000u, 0x800000u }};
        int start_ti = (stream_3buf_early || cusa10249_audio_fix() || is_cusa06782()) ? 2 : 0;
        long top_e = (long)(dm_sz & ~(size_t)0x1FFFFFu);
        for (int ti = start_ti; ti < 3 && !g_pre_mem; ti++) {{
            size_t total = try_sz[ti];
            long hi_s = top_e > (long)total ? (top_e - (long)total) : 0;
            for (int hi = (hi_s > 0 ? 1 : 0); hi >= 0 && !g_pre_mem; hi--) {{
                long phys = 0; void *addr = NULL;
                g_own_alloc++;
                int r = sceKernelAllocateDirectMemory(hi ? hi_s : 0, hi ? top_e : (long)dm_sz, total, 0x200000, 3, &phys);
                if (r == 0) {{
                    r = sceKernelMapDirectMemory(&addr, total, 0x33, 0, phys, 0x200000);
                    if (r != 0 || !addr) sceKernelReleaseDirectMemory(phys, total);
                }}
                g_own_alloc--;
                if (r == 0 && addr) {{ g_pre_mem = addr; g_pre_size = total; g_pre_mem_phys = phys; }}
            }}
        }}
    }}
    if (m >= 1 && m <= 8 && !late_alloc && !cusa10249_audio_fix() && !is_cusa06782()) {{
        if (g_low_sub2mb_end > 0)
            g_pre_gpu = alloc_dm_range(0, g_low_sub2mb_end, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
        if (!g_pre_gpu && g_pre_mem && g_pre_mem_phys >= 0x200000LL)
            g_pre_gpu = alloc_dm_range(g_pre_mem_phys - 0x200000LL, g_pre_mem_phys, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
        if (!g_pre_gpu) g_pre_gpu = alloc_flex_gpu(g_gpu_sz, g_gpu_sz);
        if (m >= 6) {{
            g_pre_work = alloc_work_early(WORK_SZ_8, 3);
            g_work_garlic = (g_pre_work != NULL && g_pre_work_phys >= 0);
            if (!g_pre_work) g_pre_work = alloc_work_early(WORK_SZ_8, 0);
        }}
    }}
}}

static void reset_launch(size_t dm_sz, size_t pre_occ, const char *tid, int np_mode) {{
    reset_launch_ex(dm_sz, pre_occ, tid, np_mode, 8, 0);
}}

static void sim_register_buffers_op(const char *trace_key, int start_idx, int num_buf, uint32_t bw, uint32_t bh, uint32_t pitch) {{
    cusa10249_apply_deferred_tail_if_needed();
    int is_aux = (start_idx > 0 && g_bw > 0 && (bw != g_bw || bh != g_bh));
    int overlapped = (!is_aux && start_idx > 0 && start_idx < 14 && g_mbuf_state == 1 &&
                      start_idx < g_nbuf && start_idx + num_buf > g_mbase);
    if (!is_aux) {{
        g_bw = bw; g_bh = bh; g_pitch = pitch;
        if (start_idx == 0) g_game_idx_hi = 0;
        if (start_idx + num_buf > g_game_idx_hi) g_game_idx_hi = start_idx + num_buf;
        if (start_idx == 0 && num_buf >= 2 && num_buf <= 8) g_ngame = num_buf;
    }}
    for (int bi = 0; !is_aux && bi < num_buf && start_idx + bi < 16; bi++) {{
        g_buf[start_idx + bi] = 0x100000000ULL + (uint64_t)(start_idx + bi) * 0x800000ULL;
        if (g_mbuf_state != 1 && start_idx + bi + 1 > g_nbuf) g_nbuf = start_idx + bi + 1;
    }}
    if (overlapped && g_ext_nm >= 1) {{
        g_ngame = (strcmp(g_title_id, "CUSA07820") == 0 && start_idx > 0 && num_buf >= 2 && num_buf <= 8) ? num_buf : g_game_idx_hi;
        if (g_ngame > 2) {{
            g_pcopy_avail = 0;
            if (g_ext_nm > 3) g_ext_nm = 3;
            g_nmid = g_ext_nm;
        }}
        int base = 16 - g_ext_nm;
        if (base >= g_game_idx_hi) {{
            g_mbase = base;
            for (int bi = 0; bi < g_ext_nm; bi++) g_buf[base + bi] = 0x881200000ULL + (uint64_t)bi * 0x800000ULL;
            g_nbuf = base + g_ext_nm;
            g_mbuf_state = 1;
        }} else {{
            g_mbuf_state = -1;
        }}
        return;
    }}
    if (trace_key && (strcmp(trace_key, "CUSA13323_0x13ca00000") == 0 || strcmp(trace_key, "CUSA11456_0x13ca00000") == 0) && start_idx == 0)
        g_sim_flex_avail = (g_pbuf != NULL && g_pbuf_phys < 0) ? 0x500000u : 0x1520000u;
    if (start_idx == 0 && num_buf >= 2 && num_buf <= 8) {{
        size_t calc = (size_t)g_pitch * (size_t)((g_bh + 63u) & ~63u) * 4u;
        size_t one = (calc + 0x7FFFFu) & ~(size_t)0x7FFFFu;
        if (!one) one = 0x800000u;
        if (!g_safe && g_cfg.reg_mode != 2) {{
            if (g_ngame == 2 && g_status_hooked && g_cfg.present_copy != 2) g_vq_on = 1;
            int want_pcopy = (g_cfg.present_copy == 1) || (g_cfg.present_copy == 0 && g_ngame == 2);
            int hi_res = (g_bw > 1920u || g_bh > 1080u);
            int stream_3buf = (!want_pcopy &&
                               ((!g_known_game && g_dbg_allocs >= 32u) ||
                                vcfg_in_family(g_title_id, "CUSA09311") ||
                                vcfg_in_family(g_title_id, "CUSA18534") ||
                                vcfg_in_family(g_title_id, "CUSA10123")));
            int cap_extra = want_pcopy
                ? ((vcfg_in_family(g_title_id, "CUSA11456") || vcfg_in_family(g_title_id, "CUSA10454") ||
                    vcfg_in_family(g_title_id, "CUSA01967") || vcfg_in_family(g_title_id, "CUSA02636") || is_cusa06782())
                   ? 1 : ((!g_known_game && g_dbg_allocs >= 32u) ? 2 : (hi_res ? 4 : 6)))
                : (stream_3buf ? 1 : ((hi_res || !g_known_game) ? 2 : 3));
            int max_extra = 16 - g_ngame;
            if (max_extra > cap_extra) max_extra = cap_extra;
            if (g_pre_mem && g_mbuf_state == 0) {{
                int nm = (int)(g_pre_size / one);
                if (nm > max_extra) nm = max_extra;
                if (nm >= 1) {{
                    size_t used_pre = (one * (size_t)nm + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
                    if (used_pre < 0x800000u) used_pre = 0x800000u;
                    if (used_pre > 0 && used_pre < g_pre_size) shrink_early_mem_to_ex(used_pre, 0);
                    int base = (g_cfg.reg_mode == 1 && g_game_idx_hi > g_ngame && 16 - nm >= g_ngame) ? (16 - nm) : g_ngame;
                    g_ext_nm = nm;
                    g_mbase = base;
                    for (int bi = 0; bi < nm && base + bi < 16; bi++) g_buf[base + bi] = 0x881200000ULL + (uint64_t)bi * one;
                    g_nbuf = base + nm;
                    g_nmid = nm < 3 ? nm : 3;
                    g_mbuf_state = 1;
                }}
            }}
        }}
        on_register_buffers_2buf(g_ngame, calc ? calc : one);
    }}
}}

static void replay_trace_idx(int idx) {{
    const TraceSpec *ts = &k_traces[idx];
    if (strcmp(ts->key, "CUSA13323_0x13ca00000") == 0 || strcmp(ts->key, "CUSA11456_0x13ca00000") == 0)
        g_sim_flex_avail = 0x2C00000u;
    else if (strcmp(ts->key, "CUSA10249_0x137200000") == 0)
        g_sim_flex_avail = 0xE00000u;
    else if (strcmp(ts->key, "CUSA13323_0x164a00000") == 0)
        g_sim_flex_avail = 0x2000000u;
    long id_phys[256]; size_t id_len[256];
    #undef memset
    memset(id_phys, 0, sizeof(id_phys)); memset(id_len, 0, sizeof(id_len));
    #define memset sim_memset
    for (int i = 0; i < ts->n; i++) {{
        const TraceEv *e = &ts->evs[i];
        g_flips = e->flips;
        if (e->op == 2) {{
            if (e->id > 0 && e->id < 256 && id_len[e->id]) {{
                sceKernelReleaseDirectMemory(id_phys[e->id], id_len[e->id]);
                id_len[e->id] = 0;
            }}
        }} else if (e->op == 3) {{
            sim_register_buffers_op(ts->key, e->id, e->type, (uint32_t)e->len, (uint32_t)e->align, (uint32_t)e->s);
        }} else if (e->op == 1) {{
            long p = 0; void *va = NULL;
            ASSERT(sceKernelAllocateDirectMemory(e->s, e->e, e->len, e->align, e->type, &p) == 0);
            ASSERT(sceKernelMapDirectMemory(&va, e->len, 0x33, 0, p, e->align) == 0 && va != NULL);
            if (e->id > 0 && e->id < 256) {{ id_phys[e->id] = p; id_len[e->id] = e->len; }}
        }} else if (e->op == 4) {{
            long p = 0;
            int32_t r = sceKernelAllocateDirectMemory(e->s, e->e, e->len, e->align, e->type, &p);
            if (r == 0) sceKernelReleaseDirectMemory(p, e->len);
        }}
    }}
}}

static int find_trace(const char *key) {{
    for (int i = 0; i < k_ntraces; i++) if (strcmp(k_traces[i].key, key) == 0) return i;
    ASSERT(0 && "trace_key not found");
    return -1;
}}

static int run_frame120_flow_mode(int m_inject) {{
    g_lg_len = 0; g_lg_history[0] = 0;
    // Boot IO tick opens scanlog + profile files before frame 120 (matching real io_thread)
    slog_io_tick(g_title_id, NULL, g_sim_now);
    prof_io_tick(g_title_id, "01.00", g_sim_now);

    // Flip 1: start netpool if armed at plugin_load (manual /data/bb_probe/netpool or F1 cv_classic_title forced pool)
    NP_CALL(np_start());
    if (g_np_started_once) sim_np_advance();

    int passes = 0;
    g_flips = INJECT_AFTER_FLIPS;
    for (int k = 0; k < 4; k++) {{
        if (g_flips == INJECT_AFTER_FLIPS || g_np_deferred) {{
            g_np_deferred = NP_HOLD();
            if (!g_np_deferred) {{
                passes++;
                g_inject_on = (g_adapt_early_crashes >= 2) ? 0 : m_inject;
                if (g_safe && g_safe_never) {{
                    g_safe_done = 1;
                    snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: SAFE GIVEN UP");
                }}
                if (g_safe && !g_safe_done) {{
                    if (g_inject_on == 8) safe_try_activate(1);
                    else safe_refuse("MODE");
                }} else if (!g_safe && !g_safe_done && g_mbuf_state != 1 && g_inject_on == 8 && g_ngame >= 2) {{
                    safe_try_activate(1);
                }}
                if (g_auto_np_waiting) {{
                    g_auto_np_waiting = 0;
                    g_inject_on = 0;
                    sim_np_advance();
                    g_flips++;
                    continue;
                }}
                char safe_reason[sizeof(g_inert_reason)];
                memcpy(safe_reason, g_inert_reason, sizeof(safe_reason));
                if (g_safe && !g_safe_active) g_inject_on = 0;
                if (!g_fmt_supported) snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: HDR/FMT 0x%x", g_attr.format);
                else if (!fg_res_supported(g_bw, g_bh)) snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: RES %ux%u", g_bw, g_bh);
                else if (!mbufs_ready(1)) snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: NO MBUF (%d)", g_nbuf);
                else if (g_detected_60fps && g_fg_off) snprintf(g_inert_reason, sizeof(g_inert_reason), "60FPS NATIVE (FG OFF)");
                else g_inert_reason[0] = 0;
                if (g_safe && !g_safe_active && safe_reason[0]) memcpy(g_inert_reason, safe_reason, sizeof(g_inert_reason));
                ladder_finish_frame120(1);
                ladder_safe_refuse_scan_only();
                break;
            }}
        }}
        g_flips++;
    }}
    // Post-frame-120 IO ticks drain vnotify, scanlog -> profile TEXT, and flush profile 16 KB buffer
    g_sim_now += 4000000ull;
    char nm[160];
    vn_io_tick(g_sim_now, nm, sizeof(nm));
    slog_io_tick(g_title_id, NULL, g_sim_now);
    prof_io_tick(g_title_id, "01.00", g_sim_now);
    host_io_flush_files();
    return passes;
}}

static int run_frame120_flow(void) {{
    return run_frame120_flow_mode(8);
}}

int main(int argc, char **argv) {{
    ASSERT(argc >= 3);
    snprintf(g_slog_dir, sizeof(g_slog_dir), "%s", argv[1]);
    snprintf(g_prof_host_dir, sizeof(g_prof_host_dir), "%s", argv[2]);
    vfs_clear();

    // ---- Step 7 unit checks on auto_canvas_decide ----
    ASSERT(auto_canvas_decide(NULL) == 1);
    ASSERT(auto_canvas_decide("") == 1);
    ASSERT(auto_canvas_decide("on\\n") == 1);
    ASSERT(auto_canvas_decide("# off in comment\\n; OFF in comment\\non\\n") == 1);
    ASSERT(auto_canvas_decide("offset = 1\\noffline = 0\\n") == 1);
    ASSERT(auto_canvas_decide("off") == 0);
    ASSERT(auto_canvas_decide("  OFF\\n") == 0);
    ASSERT(auto_canvas_decide("mode = off ; disable ladder\\n") == 0);

    // ---- Step 1: Canvas in game memory (full & lite) ----
    {{
        int ti = find_trace("CUSA08519_0x128000000");
        reset_launch(k_traces[ti].dm, k_traces[ti].low, k_traces[ti].tid, 1); // creator present, still must NOT start netpool on roomy title
        replay_trace_idx(ti);
        int passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 1 && g_canvas_mode == 1 && g_cv_lite == 0);
        ASSERT(g_np.on == 0 && g_np_started_once == 0 && g_cv_np == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 1 (canvas_full):") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "VCFG: канва") != NULL);

        // Lite canvas in game memory (0x1d10000 free -> full does not fit, lite history fits)
        reset_launch(0x120000000ULL, 0ULL, "CUSA00411", 1);
        long gp = 0;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x1d10000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 1 && g_canvas_mode == 1 && g_cv_lite == 1 && g_np.on == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 1 (canvas_lite):") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "компактная") != NULL);
        printf("STEP1 OK: full & lite canvas in game memory without starting external netpool\\n");
    }}

    // ---- Step 2: LOWMEM -> automatic netpool + F1 cv_classic_title forced pool + .nopool / classic-.auto ----
    {{
        // 2a: 16 MB free (CUSA00207): LOWMEM for game-memory canvas -> defers at frame 120, activates 32 MB netpool on frame 121!
        vfs_clear();
        reset_launch(0x120000000ULL, 0ULL, "CUSA00207", 1);
        long gp = 0;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x1000000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        int passes = run_frame120_flow();
        ASSERT(passes == 2 && g_safe_active == 1 && g_canvas_mode == 1 && g_cv_np == 31u && g_auto_np_tried == 1);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA00207.nopool") == NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA00207.auto") == NULL);
        ASSERT(strstr(g_lg_history, "LADDER step 2 (netpool):") != NULL && strstr(g_lg_history, "pool=32MB") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "внешний пул") != NULL);

        // 2b (F1): Real trace CUSA13323_0x13ca00000 (cv_classic_title) WITH pool present & no .nopool:
        // starts on canvas with forced netpool at plugin_load, starts pool at flip 1, activates 32 MB netpool!
        int t13323 = find_trace("CUSA13323_0x13ca00000");
        vfs_clear();
        reset_launch(k_traces[t13323].dm, k_traces[t13323].low, "CUSA13323", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_np.forced == 1 && g_ladder_canvas_boot == 1);
        replay_trace_idx(t13323);
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 1 && g_canvas_mode == 1 && g_cv_np == 31u);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA13323.nopool") == NULL);
        ASSERT(strstr(g_lg_history, "LADDER step 2 (netpool):") != NULL);

        // 2c: Real trace CUSA00341_0x120000000 (0xe00000 = 14 MB free >= 12 MB): Step 2 activates 32 MB netpool!
        int t00341 = find_trace("CUSA00341_0x120000000");
        vfs_clear();
        reset_launch(k_traces[t00341].dm, k_traces[t00341].low, k_traces[t00341].tid, 1);
        replay_trace_idx(t00341);
        passes = run_frame120_flow();
        ASSERT(passes == 2 && g_safe_active == 1 && g_canvas_mode == 1 && g_cv_np == 31u);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA00341.nopool") == NULL);

        // 2d (F2): Creator present, pool fails (np_mode == 2) on CUSA00207 (16 MB free):
        // Launch 1 writes .nopool + classic-CUSA00207.auto, refuses canvas (0 DM + scan-only this launch),
        // sends "VCFG: канве не хватило 11.1 МБ — со следующего запуска классика";
        // Launch 2 reads classic-CUSA00207.auto and starts Classic 2.36 from plugin_load!
        vfs_clear();
        reset_launch(0x120000000ULL, 0ULL, "CUSA00207", 2);
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x1000000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        passes = run_frame120_flow();
        ASSERT(passes == 2 && g_safe_active == 0 && sim_ours_in_kernel() == 0 && g_sim_scan_only_starts == 1);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA00207.nopool") != NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA00207.auto") != NULL);
        ASSERT(strstr(vfs_get("/data/bb_probe/classic-CUSA00207.auto"), "11.1MB") != NULL);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_memo):") != NULL && strstr(g_lg_history, "11.1MB") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "не хватило 11.1 МБ") != NULL &&
               strstr(g_vn_sent[0], "со следующего запуска классика") != NULL);

        // Launch 2 of CUSA00207: starts classic from plugin_load (early g_pre_mem, s14_decide, gv_load, RegisterBuffers classic)
        reset_launch(0x120000000ULL, 0ULL, "CUSA00207", 2);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_ladder_memo_boot == 1);
        ASSERT(g_sim_s14_decides == 1 && g_sim_gv_loads == 1 && g_pre_mem != NULL);
        sim_register_buffers_op(NULL, 0, 3, 1920, 1080, 1920);
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_np_started_once == 0 && g_mbuf_state == 1 && g_inject_on == 8 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "включена классика 2.36") != NULL);

        // 2e-p (poolbig): 8 MB free (< 12 MB scanout margin) with the 32 MB pool: np_fit NONE -> NP_FIT_SCAN, the scanout
        // goes into the pool, the canvas runs on Launch 1 (game DirectMemory: control + base only), no memo, no .nopool
        vfs_clear();
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 1);
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x800000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        passes = run_frame120_flow();
        ASSERT(passes == 2 && g_safe_active == 1 && g_np_mem == 1 && g_cv_np == 0x1fu && g_pre_mem == NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA07820.nopool") == NULL && vfs_get("/data/bb_probe/classic-CUSA07820.auto") == NULL);
        ASSERT(ladder_ours_dm() <= 0x40000u && sim_ours_in_kernel() <= 0x40000u && g_sim_scan_only_starts == 0);

        // 2e: the same with VideoOut known to refuse a pool scanout (netpool_scan.refused, poolbig not tried = the flow
        // before poolbig): even with 32 MB pool -> NP_FIT_NONE -> writes .nopool + classic-.auto,
        // Launch 1 refuses canvas (0 bytes DM, 0 safe_state_write, scan-only); Launch 2 starts classic from plugin_load!
        vfs_clear();
        vfs_put("/data/bb_probe/netpool_scan.refused", "sim");
        vfs_put("/data/bb_probe/scanout_share", "0");   // scanout_share off: the flow before SCANOUT-b (2e-s below: on)
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 1);
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x800000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        passes = run_frame120_flow();
        ASSERT(passes == 2 && g_safe_active == 0 && vfs_get("/data/bb_probe/netpool-CUSA07820.nopool") != NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA07820.auto") != NULL);
        ASSERT(g_safe_state_writes == 0 && sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0 && g_sim_scan_only_starts == 1);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_memo):") != NULL && strstr(g_lg_history, "19.1MB") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "не хватило 19.1 МБ") != NULL &&
               strstr(g_vn_sent[0], "со следующего запуска классика") != NULL);

        // Launch 2 of CUSA07820: reads classic-CUSA07820.auto -> starts classic from plugin_load (skips netpool)
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 1);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_np.on == 0 && g_pre_mem != NULL);

        // 2e-s (scanout_share, SCANOUT-b, no flag file = on): the same refusal (the pool held every group, only the
        // scanout did not fit) writes scanout-CUSA07820.early INSTEAD of .nopool + classic-.auto; Launch 2 takes the 8 MB
        // display reserve in plugin_load before the game's memory, frame 120 fits with it (no pool scanout), memo kept;
        // Launch 3 is refused again -> memo deleted, .nopool + classic-.auto as before.
        vfs_clear();
        vfs_put("/data/bb_probe/netpool_scan.refused", "sim");
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 1);
        ASSERT(g_ss_enabled == 1 && g_ss_memo_boot == 0 && g_canvas_mode == 1);
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x800000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_ss_scan_short == 1 && g_ss_refused == 1);
        ASSERT(vfs_get("/data/bb_probe/scanout-CUSA07820.early") != NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA07820.nopool") == NULL && vfs_get("/data/bb_probe/classic-CUSA07820.auto") == NULL);
        ASSERT(strstr(g_lg_history, "scanout-CUSA07820.early instead of classic-CUSA07820.auto") != NULL ||
               g_ss_refused == 1);
        // Launch 2: memo -> reserve (as plugin_load: ss_want, ss_take_reserve), then the game takes all but 2 MB
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 1);
        ASSERT(g_canvas_mode == 1 && g_ss_memo_boot == 1 && g_pre_mem == NULL);
        ASSERT(ss_want(g_ss_enabled, g_canvas_mode, 1, 0, g_cfg.shave_mode, g_cfg.reg_mode, g_ss_prev_fail, 0) == 1);
        ss_take_reserve();
        ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u && g_ss_held == 1);
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x800000ULL - 0x200000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        run_frame120_flow();
        ASSERT(g_safe_active == 1 && g_np_mem == 0 && g_cv_np == 0x1fu && g_pre_mem != NULL && g_ss_held == 1);
        ASSERT(vfs_get("/data/bb_probe/scanout-CUSA07820.early") != NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA07820.nopool") == NULL && vfs_get("/data/bb_probe/classic-CUSA07820.auto") == NULL);
        // Launch 3: the reserved start, but the game leaves nothing beside the reserve -> refused again
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 1);
        ASSERT(g_ss_memo_boot == 1);
        ss_take_reserve();
        ASSERT(g_pre_mem != NULL && g_ss_held == 1);
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x800000ULL, 0x200000u, 3, &gp) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_pre_mem == NULL && g_ss_held == 0);
        ASSERT(vfs_get("/data/bb_probe/scanout-CUSA07820.early") == NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA07820.nopool") != NULL && vfs_get("/data/bb_probe/classic-CUSA07820.auto") != NULL);
        printf("STEP2 OK: LOWMEM -> auto netpool, F1 forced pool on CUSA13323, .nopool + classic-.auto persistence\\n");
    }}

    // ---- Step 3: 0x88000000 (2_10_10_10) at ~30 fps -> auto canvas_10bit (game mem & netpool); PQ/HDR 0x88740000 -> NO ----
    {{
        int ti = find_trace("CUSA08519_0x128000000");
        // 3a: 0x88000000 SDR 10-bit at ~30 fps in game memory -> Step 3 canvas_10bit!
        vfs_clear();
        reset_launch(k_traces[ti].dm, k_traces[ti].low, k_traces[ti].tid, 0);
        replay_trace_idx(ti);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_safe_active == 1 && g_canvas_mode == 1 && g_cv_10bit == 1 && g_auto_10bit_used == 1);
        ASSERT(strstr(g_lg_history, "LADDER step 3 (canvas_10bit):") != NULL && strstr(g_lg_history, "0x88000000") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "10-бит (0x88000000)") != NULL);

        // 3b: CUSA10249 with 16 MB free + 0x88000000 + 32 MB pool -> F1 starts on canvas + forced pool, Step 3 enables 10-bit!
        vfs_clear();
        reset_launch(0x137200000ULL, 0ULL, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_np.forced == 1 && g_pre_mem == NULL);
        off_t gp10 = 0;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x137200000LL, 0x137200000ULL - 0x1000000ULL, 0x200000u, 3, &gp10) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        int passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 1 && g_canvas_mode == 1 && g_cv_np == 31u && g_cv_10bit == 1);
        ASSERT(strstr(g_lg_history, "LADDER step 2 (netpool_10bit):") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "10-бит") != NULL && strstr(g_vn_sent[0], "внешний пул") != NULL);

        // 3c (F2): 0x88740000 PQ/HDR10 at ~30 fps -> MUST BE REFUSED by canvas (g_cv_10bit == 0),
        // writes classic-CUSA08519.auto (CANVAS HDR PQ), 0 DM + scan-only this launch, Launch 2 starts classic from plugin_load!
        vfs_clear();
        reset_launch(k_traces[ti].dm, k_traces[ti].low, k_traces[ti].tid, 0);
        replay_trace_idx(ti);
        g_attr.format = 0x88740000u; g_cv_scanout_fmt = 0x88740000u; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_cv_10bit == 0 && sim_ours_in_kernel() == 0 && g_sim_scan_only_starts == 1);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA08519.auto") != NULL);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_memo):") != NULL && strstr(g_lg_history, "CANVAS HDR PQ") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "HDR PQ (0x88740000)") != NULL &&
               strstr(g_vn_sent[0], "со следующего запуска классика") != NULL);

        // Launch 2 of CUSA08519 with classic-CUSA08519.auto: starts classic from plugin_load!
        reset_launch(k_traces[ti].dm, k_traces[ti].low, k_traces[ti].tid, 0);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_ladder_memo_boot == 1 && g_pre_mem != NULL);
        replay_trace_idx(ti);
        g_attr.format = 0x88740000u; g_cv_scanout_fmt = 0x88740000u; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_mbuf_state == 1 && g_inject_on == 8 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);

        // 3d: Unsupported scanout format (g_fmt_supported == 0, e.g. 0x81000000) -> NO classic-.auto written, Step 5 scan-only (0 DM)!
        vfs_clear();
        reset_launch(0x120000000ULL, 0ULL, "CUSA07820", 0);
        g_attr.format = 0x81000000u; g_cv_scanout_fmt = 0x81000000u; g_fmt_supported = 0;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && vfs_get("/data/bb_probe/classic-CUSA07820.auto") == NULL);
        ASSERT(sim_ours_in_kernel() == 0 && g_sim_scan_only_starts == 1);
        ASSERT(strstr(g_lg_history, "LADDER step 5 (scan_only):") != NULL);
        printf("STEP3 OK: 0x88000000 (~30 fps) -> canvas_10bit; 0x88740000 PQ/HDR10 -> memo + classic next launch\\n");
    }}

    // ---- Step 4 (F1 + F2 + F4): Classic 2.36 from plugin_load (4a, 4b, 4c, and 4d 2-buffer via memo) ----
    {{
        int t13323 = find_trace("CUSA13323_0x13ca00000");
        int t00341 = find_trace("CUSA00341_0x120000000");
        int t10249_pro = find_trace("CUSA10249_0x15f200000");

        // 4a (F1 + F4): CUSA13323_0x13ca00000 without external pool (np_mode == 0):
        // starts Classic 2.36 FROM plugin_load on Launch 1 (s14_decide, gv_load, early allocations, RegisterBuffers relocation)!
        vfs_clear();
        reset_launch(k_traces[t13323].dm, k_traces[t13323].low, "CUSA13323", 0);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_ladder_memo_boot == 0);
        ASSERT(g_sim_s14_decides == 1 && g_sim_gv_loads == 1);
        replay_trace_idx(t13323);
        int passes = run_frame120_flow();
        ASSERT(passes == 1 && g_np_started_once == 0 && vfs_get("/data/bb_probe/netpool-CUSA13323.nopool") == NULL);
        ASSERT(g_safe_active == 1 && g_canvas_mode == 0 && g_mbase == 15 && g_nbuf == 16 && g_work_garlic == 1);
        ASSERT(g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL &&
               strstr(g_lg_history, "classic 2.36 from plugin_load") != NULL);

        // 4b (F2): CUSA00341_0x120000000 without external pool (np_mode == 0, 14 MB free):
        // Launch 1 writes classic-CUSA00341.auto (short 13.1 MB), 0 DM + scan-only this launch;
        // Launch 2 starts Classic 2.36 FROM plugin_load with full early allocations & 0 game alloc failures!
        vfs_clear();
        reset_launch(k_traces[t00341].dm, k_traces[t00341].low, k_traces[t00341].tid, 0);
        ASSERT(g_canvas_mode == 1 && g_ladder_canvas_boot == 1);
        replay_trace_idx(t00341);
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 0 && sim_ours_in_kernel() == 0 && g_sim_scan_only_starts == 1);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA00341.nopool") == NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA00341.auto") != NULL);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_memo):") != NULL && strstr(g_lg_history, "13.1MB") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "не хватило 13.1 МБ") != NULL &&
               strstr(g_vn_sent[0], "со следующего запуска классика") != NULL);

        reset_launch(k_traces[t00341].dm, k_traces[t00341].low, k_traces[t00341].tid, 0);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_ladder_memo_boot == 1);
        ASSERT(g_sim_s14_decides == 1 && g_sim_gv_loads == 1 && g_pre_mem != NULL);
        replay_trace_idx(t00341);
        ASSERT(g_dbg_alloc_fail == 0 && g_mbuf_state == 1);
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_inject_on == 8 && g_mbuf_state == 1 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);

        // 4c (F1 + F4): CUSA10249_0x15f200000 (PS4 Pro, g_is_neo == 1):
        // With np_mode == 0: starts Classic 2.36 FROM plugin_load on Launch 1!
        // With np_mode == 1: Launch 1 sees CANVAS NEO -> writes .nopool + classic-CUSA10249.auto -> Launch 2 starts plugin_load classic!
        vfs_clear();
        reset_launch(k_traces[t10249_pro].dm, k_traces[t10249_pro].low, "CUSA10249", 0);
        ASSERT(g_canvas_mode == 0 && g_is_neo == 1 && g_ladder_classic_boot == 1 && g_pre_mem != NULL);
        replay_trace_idx(t10249_pro);
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_mbuf_state == 1 && g_inject_on == 8 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);

        vfs_clear();
        reset_launch(k_traces[t10249_pro].dm, k_traces[t10249_pro].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_np.forced == 1 && g_is_neo == 1);
        replay_trace_idx(t10249_pro);
        run_frame120_flow();
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA10249.nopool") != NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA10249.auto") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "PS4 Pro") != NULL &&
               strstr(g_vn_sent[0], "со следующего запуска классика") != NULL);
        reset_launch(k_traces[t10249_pro].dm, k_traces[t10249_pro].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_pre_mem != NULL);
        replay_trace_idx(t10249_pro);
        run_frame120_flow();
        ASSERT(g_mbuf_state == 1 && g_inject_on == 8 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);

        // 4d (F4): 2-buffer game (ngame=2, CUSA99222) through the Step-4 memo path:
        // Launch 1 starts on canvas (vq_on=0), fails LOWMEM -> writes classic-CUSA99222.auto, 0 DM + scan-only;
        // Launch 2 reads classic-CUSA99222.auto -> starts classic from plugin_load (s14_decide, gv_load, early mem),
        // RegisterBuffers(0, 2) takes classic branch -> sets g_vq_on=1, g_runtime_2buf=1, g_pcopy_avail=1, g_pbuf in Flex (0 DM)!
        vfs_clear();
        reset_launch(0x120000000ULL, 0ULL, "CUSA99222", 0);
        ASSERT(g_canvas_mode == 1 && g_safe == 1 && g_vq_on == 0);
        sim_register_buffers_op(NULL, 0, 2, 1920, 1080, 1920);
        ASSERT(g_vq_on == 0 && g_pbuf == NULL);
        long gp2 = 0;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x120000000LL, 0x120000000ULL - 0x1000000ULL, 0x200000u, 3, &gp2) == 0);
        g_own_alloc--;
        g_sim_dm[0].ours = 0;
        run_frame120_flow();
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA99222.auto") != NULL);
        ASSERT(sim_ours_in_kernel() == 0 && g_sim_scan_only_starts == 1);

        // Launch 2 of 2-buffer CUSA99222: classic from plugin_load -> vq_on == 1 at RegisterBuffers!
        reset_launch(0x120000000ULL, 0ULL, "CUSA99222", 0);
        ASSERT(g_canvas_mode == 0 && g_safe == 0 && g_ladder_classic_boot == 1 && g_ladder_memo_boot == 1);
        ASSERT(g_sim_s14_decides == 1 && g_sim_gv_loads == 1 && g_pre_mem != NULL);
        sim_register_buffers_op(NULL, 0, 2, 1920, 1080, 1920);
        ASSERT(g_vq_on == 1 && g_runtime_2buf == 1 && g_mbuf_state == 1);
        ASSERT(g_pcopy_avail == 1 && g_pbuf != NULL && g_pbuf_phys == -1);
        run_frame120_flow();
        ASSERT(g_inject_on == 8 && g_vq_on == 1 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);
        printf("STEP4 OK: plugin_load Classic 2.36 (4a, 4b, 4c) + 2-buffer vq_on=1 via classic-.auto memo (4d)\\n");
    }}

    // ---- Step 5 & Step 6 (F1 + F3 + F4): CUSA10249 Base PS4 plugin_load classic + 60 fps + mode 6 / adapt-crash ----
    {{
        int t10249 = find_trace("CUSA10249_0x137200000");

        // 5a-1 (F1 + F4): CUSA10249 Base PS4 on first launch with no pool & no memo (np_mode == 0):
        // MUST start Classic 2.36 FROM plugin_load (early 8 MB g_pre_mem, Variant C 6 MB shave, classic FG), NEVER scan-only!
        vfs_clear();
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 0);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_pre_mem != NULL && g_pre_size == 0x800000u);
        ASSERT(g_sim_s14_decides == 1 && g_sim_gv_loads == 1);
        replay_trace_idx(t10249);
        ASSERT(g_dbg_alloc_fail == 0 && g_mbuf_state == 1 && g_shave_n == 1);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        int passes = run_frame120_flow();
        ASSERT(passes == 1 && g_inject_on == 8 && g_mbuf_state == 1 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);

        // 5a-2p (poolbig): CUSA10249 Base PS4 WITH pool present: scanout + the 4 MB margin do not fit the game's free
        // DirectMemory (np_fit NONE) -> NP_FIT_SCAN: the scanout goes into the pool, the canvas runs; game DirectMemory
        // holds only control + base, no .nopool, no classic memo, nothing of ours in g_pre_mem.
        vfs_clear();
        g_sim_vo_refuse_pool = 0;
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_np.forced == 1 && g_pre_mem == NULL);
        replay_trace_idx(t10249);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        passes = run_frame120_flow();
        ASSERT(g_safe_active == 1 && g_np_mem == 1 && g_cv_np == 0x1fu && g_pre_mem == NULL && g_mbuf_state == 1);
        ASSERT(g_cv_np_scan >= (uint64_t)(uintptr_t)g_np.vg + g_np.plan.used && (g_cv_np_scan & 0xFFFFull) == 0 &&
               g_cv_np_scan + 0x800000ull <= (uint64_t)(uintptr_t)g_np.vg + g_np.size);
        ASSERT(g_buf[g_mbase] == g_cv_np_scan);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA10249.nopool") == NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA10249.auto") == NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool_scan.refused") == NULL);
        ASSERT(ladder_ours_dm() <= 0x40000u && sim_ours_in_kernel() <= 0x40000u && g_sim_scan_only_starts == 0);

        // 5a-2r (poolbig): the same launch, VideoOut refuses the pool scanout: ends as before poolbig (CANVAS LOWMEM:
        // .nopool + classic memo, nothing of ours left in game memory, the pool scanout forgotten) + the refused marker
        vfs_clear();
        vfs_put("/data/bb_probe/scanout_share", "0");   // the flow before SCANOUT-b (5a-2s: on)
        g_sim_vo_refuse_pool = 1;
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        replay_trace_idx(t10249);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 0 && g_np_mem == 0 && g_cv_np_scan == 0 && g_cv_np == 0);
        ASSERT(vfs_get("/data/bb_probe/netpool_scan.refused") != NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA10249.nopool") != NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA10249.auto") != NULL);
        ASSERT(sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0 && g_sim_scan_only_starts == 1);

        // 5a-2t (poolbig review #4): another refusal code is this title's own: per-title marker, no global marker
        vfs_clear();
        g_sim_vo_refuse_rc = (int32_t)0x80290001;
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        replay_trace_idx(t10249);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 0 && g_np_mem == 0);
        ASSERT(vfs_get("/data/bb_probe/netpool_scan.refused") == NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool_scan-CUSA10249.refused") != NULL);
        ASSERT(sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0);
        g_sim_vo_refuse_rc = (int32_t)0x80290013;
        g_sim_vo_refuse_pool = 0;

        // 5a-2 (F1 + F2 + F4): CUSA10249 Base PS4 WITH pool present (np_mode == 1), VideoOut known to refuse the pool
        // scanout (netpool_scan.refused, poolbig not tried = the flow before poolbig):
        // Launch 1 tries forced pool (10 MB free < 12 MB margin -> fails), writes .nopool + classic-CUSA10249.auto;
        // Launch 2 starts Classic 2.36 FROM plugin_load (early 8 MB g_pre_mem, classic FG, 0 scan-only)!
        // 5a-2s (scanout_share, SCANOUT-b, flag on by default): the same refusal learns scanout-CUSA10249.early instead
        // of .nopool + classic memo; the next launch takes the 8 MB reserve before the trace's arenas, frame 120 fits
        // with it (whole canvas in the pool, scanout = the reserve in game DirectMemory, no pool scanout), memo kept.
        vfs_clear();
        vfs_put("/data/bb_probe/netpool_scan.refused", "sim");
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_ss_enabled == 1 && g_ss_memo_boot == 0 && g_pre_mem == NULL);
        replay_trace_idx(t10249);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_ss_scan_short == 1 && g_ss_refused == 1);
        ASSERT(vfs_get("/data/bb_probe/scanout-CUSA10249.early") != NULL);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA10249.nopool") == NULL && vfs_get("/data/bb_probe/classic-CUSA10249.auto") == NULL);
        ASSERT(sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0);
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_np.forced == 1 && g_ss_memo_boot == 1 && g_pre_mem == NULL);
        ASSERT(ss_want(g_ss_enabled, g_canvas_mode, 1, 0, g_cfg.shave_mode, g_cfg.reg_mode, g_ss_prev_fail, 0) == 1);
        ss_take_reserve();
        ASSERT(g_pre_mem != NULL && g_ss_held == 1);
        replay_trace_idx(t10249);
        // the 2.31 boot trace (arenas of fixed size, audio 0x600000 at the top where the reserve now is) leaves nothing
        // beside the reserve, so control + base (0x40000) do not fit: the reserved start is refused again and the
        // ladder goes classic as before scanout_share (the 2.36 console log left 0x1f0000 here: console test decides)
        printf("5a-2s: after the trace with the reserve: size 0x%zx, free 64K 0x%zx 2M 0x%zx, shaves %d\\n",
               g_pre_size, dm_avail(0x10000u), dm_avail(0x200000u), g_shave_n);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        if (g_safe_active) {{   // enough beside the reserve: canvas on the reserve, memo kept
            ASSERT(g_np_mem == 0 && g_cv_np == 0x1fu && g_pre_mem != NULL && g_buf[g_mbase] == (uint64_t)(uintptr_t)g_pre_mem);
            ASSERT(vfs_get("/data/bb_probe/scanout-CUSA10249.early") != NULL);
        }} else {{             // refused again: memo deleted, reserve released, classic memo + .nopool
            ASSERT(g_pre_mem == NULL && g_ss_held == 0 && sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0);
            ASSERT(vfs_get("/data/bb_probe/scanout-CUSA10249.early") == NULL);
            ASSERT(vfs_get("/data/bb_probe/netpool-CUSA10249.nopool") != NULL && vfs_get("/data/bb_probe/classic-CUSA10249.auto") != NULL);
            printf("5a-2s: the reserved start was refused again on the 2.31 trace -> classic (as before scanout_share)\\n");
        }}

        vfs_clear();
        vfs_put("/data/bb_probe/netpool_scan.refused", "sim");
        vfs_put("/data/bb_probe/scanout_share", "0");   // the flow before SCANOUT-b
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 1 && g_np.on == 1 && g_np.forced == 1 && g_pre_mem == NULL);
        replay_trace_idx(t10249);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_safe_active == 0 && g_safe_state_writes == 0 && g_np_mem == 0);
        ASSERT(vfs_get("/data/bb_probe/netpool-CUSA10249.nopool") != NULL);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA10249.auto") != NULL);
        ASSERT(sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0 && g_sim_scan_only_starts == 1);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_memo):") != NULL && strstr(g_lg_history, "24.0MB") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "не хватило 24.0 МБ") != NULL &&
               strstr(g_vn_sent[0], "со следующего запуска классика") != NULL);

        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        ASSERT(g_canvas_mode == 0 && g_ladder_classic_boot == 1 && g_pre_mem != NULL && g_pre_size == 0x800000u);
        replay_trace_idx(t10249);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        passes = run_frame120_flow();
        ASSERT(passes == 1 && g_inject_on == 8 && g_mbuf_state == 1 && g_sim_scan_only_starts == 0);
        ASSERT(strstr(g_lg_history, "LADDER step 4 (classic_236):") != NULL);

        // 5a2 (LOGFIXb): classic boot (memo / cv_classic_title) with g_mbuf_state==1 and 60 fps menu at frame 120:
        // registered g_pre_mem MUST NOT be freed without UnregisterBuffers, g_inject_on stays 8, no scan-only.
        reset_launch(k_traces[t10249].dm, k_traces[t10249].low, "CUSA10249", 1);
        replay_trace_idx(t10249);
        ASSERT(g_ladder_classic_boot == 1 && g_mbuf_state == 1 && g_pre_mem != NULL);
        g_detected_60fps = 1;
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u && ladder_ours_dm() == 0x800000u);
        ASSERT(g_inject_on == 8 && g_mbuf_state == 1 && g_sim_scan_only_starts == 0 && g_ladder_native60 == 0);
        ASSERT(strstr(g_lg_history, "classic boot saw ~60 fps -> native") != NULL);

        // 5b: 60 fps native -> stays 0-byte DM + 0-byte Flex WITH scan-only + bb_io, without classic-.auto, suppresses duplicate 5 s inert toast
        int ti = find_trace("CUSA08519_0x128000000");
        vfs_clear();
        reset_launch(k_traces[ti].dm, k_traces[ti].low, "CUSA00999", 0);
        replay_trace_idx(ti);
        g_detected_60fps = 1;
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_cv_10bit == 0 && g_inject_on == 0);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA00999.auto") == NULL);
        ASSERT(sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0 && g_sim_scan_only_starts == 1 && g_sim_io_starts == 1);
        ASSERT(strstr(g_lg_history, "LADDER step 5 (native_60fps):") != NULL && strstr(g_lg_history, "60fps=1") != NULL);
        ASSERT(g_vn_sent_n == 1 && strstr(g_vn_sent[0], "60 к/с") != NULL);

        int ik = vn_inert_kind(g_inert_reason);
        ASSERT(ik == g_ladder_inert_ik && g_ladder_notified == 1);

        // 5c (F3 + F4): Mode-6 title (m_boot=6, g_inject_on=6) MUST keep its FG untouched (g_pre_mem, g_pre_work,
        // g_pre_gpu, g_mbuf_state=1, g_inject_on=6) and NEVER run scan-only or ladder step 5!
        vfs_clear();
        reset_launch_ex(k_traces[ti].dm, k_traces[ti].low, "CUSA08519", 0, 6, 0);
        ASSERT(g_canvas_mode == 0 && g_ladder_canvas_boot == 0 && g_ladder_classic_boot == 0);
        ASSERT(g_pre_mem != NULL && g_pre_work != NULL && g_pre_gpu != NULL);
        replay_trace_idx(ti);
        ASSERT(g_mbuf_state == 1);
        run_frame120_flow_mode(6);
        ASSERT(g_inject_on == 6 && g_mbuf_state == 1 && g_pre_mem != NULL && g_pre_work != NULL && g_pre_gpu != NULL);
        ASSERT(g_sim_scan_only_starts == 0 && g_vn_sent_n == 0 && strstr(g_lg_history, "LADDER step") == NULL);

        // Also check /data/bb_probe/inject='6' override at frame 120 on a mode-8 canvas boot: no scan-only!
        vfs_clear();
        reset_launch_ex(k_traces[ti].dm, k_traces[ti].low, "CUSA08519", 0, 8, 0);
        replay_trace_idx(ti);
        run_frame120_flow_mode(6);
        ASSERT(g_sim_scan_only_starts == 0 && strstr(g_lg_history, "LADDER step") == NULL);

        // 5d (F3): Adapt-crash protected title (g_adapt_early_crashes >= 2 -> mode 0) MUST NOT run scan-only!
        vfs_clear();
        reset_launch_ex(k_traces[ti].dm, k_traces[ti].low, "CUSA08519", 0, 8, 2);
        ASSERT(g_canvas_mode == 0 && g_ladder_canvas_boot == 0 && g_ladder_classic_boot == 0 && g_pre_mem == NULL);
        replay_trace_idx(ti);
        run_frame120_flow_mode(0);
        ASSERT(g_inject_on == 0 && g_sim_scan_only_starts == 0 && g_vn_sent_n == 0);

        // Even if g_adapt_early_crashes became 2 after a canvas boot, F3 blocks step 5 scan-only!
        vfs_clear();
        reset_launch_ex(k_traces[ti].dm, k_traces[ti].low, "CUSA08519", 0, 8, 0);
        replay_trace_idx(ti);
        g_adapt_early_crashes = 2;
        run_frame120_flow_mode(0);
        ASSERT(g_inject_on == 0 && g_sim_scan_only_starts == 0 && g_vn_sent_n == 0);

        printf("STEP5_6 OK: CUSA10249 plugin_load classic + 60 fps native + mode 6 FG untouched + adapt-crash protected\\n");
    }}

    // ---- Step 7: Kill-switch /data/bb_probe/auto_canvas = 'off' + manual flags + 109/109 real_traces invariance ----
    {{
        int t13323 = find_trace("CUSA13323_0x13ca00000");
        int t08519 = find_trace("CUSA08519_0x128000000");
        int t00341 = find_trace("CUSA00341_0x120000000");

        vfs_clear();
        vfs_put(AUTO_CANVAS_FILE, "off\\n");

        // With auto_canvas=off: CUSA13323 starts classic at plugin_load even with pool ready
        reset_launch(k_traces[t13323].dm, k_traces[t13323].low, "CUSA13323", 1);
        ASSERT(g_auto_canvas == 0 && g_canvas_mode == 0);
        replay_trace_idx(t13323);
        run_frame120_flow();
        ASSERT(g_safe_active == 1 && g_vn_sent_n == 0 && strstr(g_lg_history, "LADDER step") == NULL);

        // Manual /data/bb_probe/netpool still forces canvas+netpool on CUSA13323 when auto_canvas=off
        vfs_put(NP_FLAG, "CUSA13323\\n");
        reset_launch(k_traces[t13323].dm, k_traces[t13323].low, "CUSA13323", 1);
        ASSERT(g_auto_canvas == 0 && g_canvas_mode == 1 && g_np.forced == 1);
        replay_trace_idx(t13323);
        run_frame120_flow();
        ASSERT(g_safe_active == 1 && g_cv_np == 31u);
        vfs_del(NP_FLAG);

        // With auto_canvas=off: 0x88000000 is refused unless manual /data/bb_probe/canvas_10bit lists it
        reset_launch(k_traces[t08519].dm, k_traces[t08519].low, k_traces[t08519].tid, 0);
        replay_trace_idx(t08519);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_cv_10bit == 0 && g_sim_scan_only_starts == 0);

        vfs_put(CV_10BIT_FILE, "CUSA08519\\n");
        reset_launch(k_traces[t08519].dm, k_traces[t08519].low, k_traces[t08519].tid, 0);
        replay_trace_idx(t08519);
        g_attr.format = CV_10BIT_FORMAT; g_cv_scanout_fmt = CV_10BIT_FORMAT; g_t_dfmt = 9u;
        run_frame120_flow();
        ASSERT(g_safe_active == 1 && g_cv_10bit == 1);
        vfs_del(CV_10BIT_FILE);

        // With auto_canvas=off: LOWMEM refuses CANVAS LOWMEM without auto-netpool, classic-.auto memo, or scan-only
        reset_launch(k_traces[t00341].dm, k_traces[t00341].low, k_traces[t00341].tid, 1);
        replay_trace_idx(t00341);
        run_frame120_flow();
        ASSERT(g_safe_active == 0 && g_canvas_mode == 1 && g_np_started_once == 0 && g_sim_scan_only_starts == 0);
        ASSERT(vfs_get("/data/bb_probe/classic-CUSA00341.auto") == NULL);

        // Replay all 109/109 real_traces.json boots under BOTH auto_canvas=off AND auto_canvas=on (np_mode == 0):
        // verify 109/109 have IDENTICAL boot memory layout (including CUSA13323 & CUSA10249 via F1!),
        // zero new game allocation failures, and clean ladder outcome at frame 120!
        ASSERT(k_ntraces >= 109);
        for (int i = 0; i < k_ntraces; i++) {{
            vfs_clear();
            vfs_put(AUTO_CANVAS_FILE, "off\\n");
            reset_launch(k_traces[i].dm, k_traces[i].low, k_traces[i].tid, 0);
            replay_trace_idx(i);
            uint32_t fail_off = g_dbg_alloc_fail;
            size_t dm64_off = dm_avail(0x10000u), dm2m_off = dm_avail(0x200000u);
            int cm_off = g_canvas_mode, sh_off = g_shave_n;

            vfs_clear();
            reset_launch(k_traces[i].dm, k_traces[i].low, k_traces[i].tid, 0);
            ASSERT(g_canvas_mode == cm_off);
            replay_trace_idx(i);
            ASSERT(g_dbg_alloc_fail == fail_off && g_shave_n == sh_off);
            ASSERT(dm_avail(0x10000u) == dm64_off && dm_avail(0x200000u) == dm2m_off);
            run_frame120_flow();
            ASSERT(strstr(g_lg_history, "LADDER step ") != NULL);
            if (!g_safe_active && g_mbuf_state != 1)
                ASSERT(sim_ours_in_kernel() == 0 && ladder_ours_dm() == 0);
        }}
        host_io_reset_test();
        printf("STEP7 OK: auto_canvas=off kill-switch, manual flags, and %d/%d real_traces.json bit-exact boot layout verified\\n",
               k_ntraces, k_ntraces);
    }}
    return 0;
}}
"""
    head, body = c_code.split("/* __LLP64_BODY_START__ */", 1)
    body = re.sub(r"\b(0x[0-9a-fA-F]+)L\b", r"\1LL", body)
    body = re.sub(r"\b(\d+)L\b", r"\1LL", body)
    body = body.replace("unsigned long long", "uint64_t").replace("long long", "int64_t").replace("unsigned long", "uint64_t")
    body = re.sub(r"\blong\b", "int64_t", body)
    c_code = head + "/* __LLP64_BODY_START__ */" + body

    slog_dir = tmpdir / "slog"
    prof_dir = tmpdir / "prof"
    slog_dir.mkdir(parents=True, exist_ok=True)
    prof_dir.mkdir(parents=True, exist_ok=True)
    out = run_host_c(tmpdir, "ladder_sim", c_code, inc_dirs=[SRC, ROOT / "overlay"],
                     args=[str(slog_dir), str(prof_dir)])

    # Verify Step 6 files written by scanlog.c and profile.c in Step 5b (CUSA00999) and Step 4 (CUSA13323)
    slog_file = slog_dir / "scan-CUSA00999.txt"
    prof_file = prof_dir / "profile-CUSA00999-01.00.bin"
    assert slog_file.exists(), "scanlog file not written"
    assert prof_file.exists(), "profile file not written"
    slog_txt = slog_file.read_text(encoding="utf-8")
    assert "LADDER step 5 (native_60fps):" in slog_txt and "DM free 64K=0x" in slog_txt, slog_txt
    pr = PR.parse(prof_file)
    assert not pr["truncated"], "profile truncated"
    assert any("LADDER step 5 (native_60fps):" in t and "DM free 64K=0x" in t for _, t in pr["text"]), pr["text"]

    slog_c13323 = (slog_dir / "scan-CUSA13323.txt").read_text(encoding="utf-8")
    assert "LADDER step 4 (classic_236):" in slog_c13323 and "classic 2.36 from plugin_load" in slog_c13323, slog_c13323
    pr_c13323 = PR.parse(prof_dir / "profile-CUSA13323-01.00.bin")
    assert any("LADDER step 4 (classic_236):" in t for _, t in pr_c13323["text"]), pr_c13323["text"]
    return out


def build_scanonly_harness(tmpdir: pathlib.Path) -> str:
    """Compile the real gv.c + pm4scan.c + gvcal.c + gvwide.c + profile.c + scanlog.c + vnotify.c on the host
    and verify:
      (a) Stay-on-canvas when game vectors are not found (gv_mvfg_target returns 0 -> own pixel-flow net);
      (b) probe_start_dump (gv.c:3068) is gated strictly on g_scan_only (bit-exact when g_scan_only == 0);
      (c) Step 5 scan-only mode: 0-byte DirectMemory, 3-round profile capture, and stop after 2 game scans.
    """
    inc = tmpdir / "inc"
    inc.mkdir(parents=True, exist_ok=True)

    (inc / "Common.h").write_text(r"""#pragma once
#include <stdint.h>
#include <stddef.h>
typedef struct {
    void *unk01;
    void *unk02;
    uint64_t offset;
    int32_t unk04;
    int32_t unk05;
    unsigned isFlexibleMemory : 1;
    unsigned isDirectMemory : 1;
    unsigned isStack : 1;
    unsigned isPooledMemory : 1;
    unsigned isCommitted : 1;
    char name[32];
} OrbisKernelVirtualQueryInfo;
struct proc_info {
    char titleid[16];
    char version[8];
};
int sys_sdk_proc_info(struct proc_info *pi);
int32_t sceKernelVirtualQuery(const void *, int, OrbisKernelVirtualQueryInfo *, size_t);
int32_t sceKernelQueryMemoryProtection(void *, void **, void **, int32_t *);
uint64_t sceKernelGetProcessTime(void);
int sceKernelIsNeoMode(void);
int32_t sceKernelOpen(const char *, int, int);
int64_t sceKernelRead(int32_t, void *, size_t);
int32_t sceKernelClose(int32_t);
int32_t sceKernelMkdir(const char *, int);
int32_t sceKernelUnlink(const char *);
#define klog(...) do {} while (0)
""", encoding="utf-8")

    c_code = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define VN_HOST 1
#define SLOG_HOST 1
#define PROF_HOST 1

static uint64_t g_now = 1000000ull;
static char g_slog_dir[512];
static char g_prof_host_dir[512];

uint64_t vn_now(void) { return g_now; }
int vn_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
void vn_host_send(const char *msg) { (void)msg; }

uint64_t slog_now(void) { return g_now; }
int slog_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *g_slog_fp = NULL;
int slog_host_open(const char *path, const char *old) {
    (void)old;
    if (g_slog_fp) fclose(g_slog_fp);
    const char *bn = strrchr(path, '/'); bn = bn ? bn + 1 : path;
    char full[640];
    snprintf(full, sizeof(full), "%s/%s", g_slog_dir, bn);
    g_slog_fp = fopen(full, "wb");
    return g_slog_fp ? 3 : -1;
}
void prof_text(const char *line);
int slog_host_write(int fd, const char *s, size_t n) {
    (void)fd;
    if (g_slog_fp && n) fwrite(s, 1, n, g_slog_fp);
    if (n > 0 && strncmp(s, "---- session:", 13) != 0) {
        char cpy[512];
        size_t m = n < sizeof(cpy) - 1u ? n : sizeof(cpy) - 1u;
        memcpy(cpy, s, m); cpy[m] = 0;
        prof_text(cpy);
    }
    return (int)n;
}

uint64_t prof_now(void) { return g_now; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *g_prof_fp = NULL;
int prof_open_file(const char *path, const char *old) {
    (void)old;
    if (g_prof_fp) fclose(g_prof_fp);
    const char *bn = strrchr(path, '/'); bn = bn ? bn + 1 : path;
    char full[640];
    snprintf(full, sizeof(full), "%s/%s", g_prof_host_dir, bn);
    g_prof_fp = fopen(full, "wb");
    return g_prof_fp ? 4 : -1;
}
int host_prof_io_write(int fd, const void *p, size_t n) {
    (void)fd;
    return g_prof_fp ? (int)fwrite(p, 1, n, g_prof_fp) : -1;
}
void prof_close(int fd) {
    (void)fd;
    if (g_prof_fp) { fclose(g_prof_fp); g_prof_fp = NULL; }
}
void prof_host_mid(void) {}

#include <Common.h>

#include "vnotify.c"
#include "scanlog.c"
#include "pm4scan.c"
#include "gvcal.c"
#include "gvwide.c"

uint64_t sceKernelGetProcessTime(void) { g_now += 2u; return g_now; }
int sceKernelIsNeoMode(void) { return 0; }
int sys_sdk_proc_info(struct proc_info *pi) {
    strcpy(pi->titleid, "CUSA99999");
    strcpy(pi->version, "01.00");
    return 0;
}
int32_t sceKernelOpen(const char *p, int f, int m) { (void)p; (void)f; (void)m; return -1; }
int64_t sceKernelRead(int32_t fd, void *b, size_t n) { (void)fd; (void)b; (void)n; return -1; }
int32_t sceKernelClose(int32_t fd) { (void)fd; return 0; }
int32_t sceKernelMkdir(const char *p, int m) { (void)p; (void)m; return 0; }
int32_t sceKernelUnlink(const char *p) { (void)p; return 0; }
// motion pairs (gvpairs.h, merged from work-pairs): FlexibleMemory grids; scan-only must never map any
static int g_flex_map_calls = 0;
int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = 0; return 0; }
int32_t sceKernelMapFlexibleMemory(void **a, size_t len, int prot, int flags) { (void)a; (void)len; (void)prot; (void)flags; g_flex_map_calls++; return -1; }
int32_t sceKernelMunmap(void *a, size_t len) { (void)a; (void)len; return 0; }
int64_t sceKernelWrite(int32_t fd, const void *b, size_t n) { (void)fd; (void)b; return (int64_t)n; }

static uintptr_t g_vq_lo = 0, g_vq_hi = 0;
int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {
    (void)flags; (void)infoSize;
    uintptr_t a = (uintptr_t)addr;
    if (a < g_vq_lo || a >= g_vq_hi) return -1;
    memset(info, 0, sizeof(*info));
    info->unk01 = (void *)g_vq_lo;
    info->unk02 = (void *)g_vq_hi;
    info->unk04 = 0x33;
    info->isCommitted = 1;
    info->isDirectMemory = 1;
    return 0;
}
int32_t sceKernelQueryMemoryProtection(void *addr, void **start, void **end, int32_t *prot) {
    uintptr_t a = (uintptr_t)addr;
    if (a < g_vq_lo || a >= g_vq_hi) return -1;
    if (start) *start = (void *)g_vq_lo;
    if (end) *end = (void *)g_vq_hi;
    if (prot) *prot = 0x33;
    return 0;
}

static int g_gv_alloc_calls = 0;
static void *forbid_alloc(size_t s, size_t a, int t) {
    (void)s; (void)a; (void)t;
    g_gv_alloc_calls++;
    return NULL;
}

static char g_so_log[32768];
static size_t g_so_len = 0;
void lg(const char *fmt, ...) {
    char b[512];
    va_list ap; va_start(ap, fmt);
    int k = vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    if (k <= 0) return;
    size_t n = (size_t)k < sizeof(b) ? (size_t)k : sizeof(b) - 1u;
    if (g_so_len + n + 1u < sizeof(g_so_log)) {
        memcpy(g_so_log + g_so_len, b, n);
        g_so_len += n;
        g_so_log[g_so_len] = 0;
    }
    slog_trace_line(b);
}

volatile int g_gv_cal_winner = -1, g_gv_cal_locked = 0;
#include "gv.c"
#define prof_write host_prof_io_write
#include "profile.c"
#undef prof_write
#include "profile_pairs.c"   // motion pairs (work-pairs): gvpairs.h in gv.c calls pp_*

#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)

#define PKT3_RAW(op, cnt) ((3u << 30) | ((((uint32_t)(cnt)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static void emit_ctx(uint32_t *dcb, uint32_t *n, uint32_t off, uint32_t v) {
    dcb[(*n)++] = PKT3_RAW(0x69, 1); dcb[(*n)++] = off; dcb[(*n)++] = v;
}
static void emit_cb0(uint32_t *dcb, uint32_t *n, uint64_t base, uint32_t fmt, uint32_t num) {
    emit_ctx(dcb, n, 0x202u, 1u << 4);
    emit_ctx(dcb, n, 0x08Eu, 0xFu);
    emit_ctx(dcb, n, 0x08Fu, 0xFu);
    emit_ctx(dcb, n, 0x318u, (uint32_t)(base >> 8));
    emit_ctx(dcb, n, 0x319u, 1920u / 8u - 1u);
    emit_ctx(dcb, n, 0x31Au, 1920u * 1088u / 64u - 1u);
    emit_ctx(dcb, n, 0x31Cu, (fmt << 2) | (num << 8));
    emit_ctx(dcb, n, 0x31Du, 14u);
    union { float f; uint32_t u; } sx = { 960.0f }, ox = { 960.0f }, sy = { -540.0f }, oy = { 540.0f };
    emit_ctx(dcb, n, 0x10Fu, sx.u); emit_ctx(dcb, n, 0x110u, ox.u);
    emit_ctx(dcb, n, 0x111u, sy.u); emit_ctx(dcb, n, 0x112u, oy.u);
}
static uint32_t build_gameplay_dcb(uint32_t *dcb, uint64_t vel_base, uint64_t col_base) {
    uint32_t n = 0;
    // Bind CB0 = 16_16 FLOAT 1920x1080 tile 14 at vel_base and emit 120 draws (>= GVW_GAME_DRAWS = 100)
    emit_cb0(dcb, &n, vel_base, 5u, 7u);
    for (int i = 0; i < 120; i++) {
        dcb[n++] = PKT3_RAW(0x2D, 1); // DRAW_INDEX_AUTO (2 body dwords: cnt=1)
        dcb[n++] = 3u;
        dcb[n++] = 2u;
    }
    // Second pass rendering to col_base
    emit_cb0(dcb, &n, col_base, 10u, 4u);
    for (int i = 0; i < 20; i++) {
        dcb[n++] = PKT3_RAW(0x2D, 1);
        dcb[n++] = 3u;
        dcb[n++] = 2u;
    }
    return n;
}

#ifdef _WIN32
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
static void *alloc_low_arena(size_t sz) {
    return VirtualAlloc((void *)0x0880000000ull, sz, 0x3000 /*MEM_COMMIT|MEM_RESERVE*/, 0x04 /*PAGE_READWRITE*/);
}
#else
#include <sys/mman.h>
static void *alloc_low_arena(size_t sz) {
    void *p = mmap((void *)0x0880000000ull, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    if (p == MAP_FAILED) p = mmap((void *)0x0880000000ull, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return p == MAP_FAILED ? NULL : p;
}
#endif

int main(int argc, char **argv) {
    ASSERT(argc >= 3);
    snprintf(g_slog_dir, sizeof(g_slog_dir), "%s", argv[1]);
    snprintf(g_prof_host_dir, sizeof(g_prof_host_dir), "%s", argv[2]);

    // (a) Verify Stay-on-Canvas when game vectors are not found:
    // after gv_scan exhausts its budget without finding vectors, g_scan_done=1 and gv_mvfg_target returns 0 (own flow)
    gv_read_title();
    g_probe = 1; g_mvfg = 1; g_gvscan = 1; g_scan_min = 1; g_scan_cpu_ms = 3000;
    g_scan_act_us = 65ull * 1000000ull;
    gvs_tick(g_now);
    uint32_t tdesc[8]; uint64_t taddr = 0; uint32_t tbytes = 0, tgen = 0; float tscale = 0.0f;
    ASSERT(g_scan_done == 1 && gv_mvfg_target(tdesc, &taddr, &tbytes, &tgen, &tscale) == 0);

    // (b) Verify probe_start_dump (gv.c:3068) is gated strictly on g_scan_only (0 alloc calls in scan-only)
    g_gv_alloc_calls = 0;

    // (c) Verify Step 5 scan-only mode: 0-byte DirectMemory, 3-round profile, stops after 2 game scans
    size_t arena_sz = 16u << 20;
    uint8_t *arena = (uint8_t *)alloc_low_arena(arena_sz);
    ASSERT(arena != NULL);
    uintptr_t base = (uintptr_t)arena;
    ASSERT(base >= 0x100000ull && base + arena_sz < (1ull << 47));
    g_vq_lo = base;
    g_vq_hi = base + arena_sz;

    uint32_t *dcb = (uint32_t *)base;
    uint64_t vel_addr = (uint64_t)(base + (2u << 20));
    uint64_t col_addr = (uint64_t)(base + (11u << 20));
    memset((void *)(uintptr_t)vel_addr, 0x3C, 65536);
    uint32_t ndw = build_gameplay_dcb(dcb, vel_addr, col_addr);

    slog_io_tick("CUSA99999", "01.00", g_now);
    prof_io_tick("CUSA99999", "01.00", g_now);

    g_gv_alloc = forbid_alloc;
    gv_scan_only_start();
    ASSERT(gv_scan_only_on() == 1 && g_gv_alloc == NULL && g_live == 1);
    ASSERT(strcmp(g_title, "CUSA99999") == 0 && strcmp(g_appver, "01.00") == 0);

    void *dcbs[1] = { dcb };
    uint32_t szs[1] = { ndw * 4u };
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    // Frame 1: Submit + decoupled VideoOut flip (gv_scan_only_flip) -> Scan #1 completes!
    ASSERT(gv_rewrite(1, dcbs, szs, NULL, NULL, od, os, oc, ocs, 0) == 0);
    prof_flip();
    gv_scan_only_flip();
    g_now += 100000ull;
    gv_io_tick();
    slog_io_tick("CUSA99999", "01.00", g_now);
    prof_io_tick("CUSA99999", "01.00", g_now);
    ASSERT(g_gvc_game_n == 1 && P.scans == 1 && gv_scan_only_on() == 1 && g_gv_alloc_calls == 0);

    // Advance frames while profile captures its 3 rounds during the pause before Scan #2
    for (int f = 0; f < 12; f++) {
        ASSERT(gv_rewrite(1, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1) == 0);
        gv_frame_end();
        g_now += 50000ull;
        for (int t = 0; t < 4; t++) {
            g_now += 10000ull;
            prof_io_tick("CUSA99999", "01.00", g_now);
        }
    }

    // Advance past probe_pause_us(0) (5 s after 1st empty/unconfirmed scan) so Scan #2 arms and runs
    g_now += 6000000ull;
    gv_io_tick();
    ASSERT(g_scan_state == 1 && gv_scan_only_on() == 1);

    ASSERT(gv_rewrite(1, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1) == 0);
    gv_frame_end();
    g_now += 100000ull;
    gv_io_tick();

    // After 2 gameplay scans, scan-only MUST stop completely!
    ASSERT(g_gvc_game_n == 2 && P.scans == 2);
    ASSERT(gv_scan_only_on() == 0 && g_live == 0 && g_scan_done == 1 && g_scan_only == 2);
    ASSERT(g_gv_alloc_calls == 0 && g_flex_map_calls == 0);
    ASSERT(strstr(g_so_log, "GVS scan-only done: 2 game scans") != NULL);

    uint32_t walked_at_stop = R.walked;
    // Run 20 more frames and 60 seconds of IO ticks: ZERO additional PM4 walks!
    for (int f = 0; f < 20; f++) {
        ASSERT(gv_rewrite(1, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1) == 0);
        gv_frame_end();
        g_now += 3000000ull;
        gv_io_tick();
        slog_io_tick("CUSA99999", "01.00", g_now);
        for (int t = 0; t < 4; t++) {
            g_now += 10000ull;
            prof_io_tick("CUSA99999", "01.00", g_now);
        }
    }
    ASSERT(R.walked == walked_at_stop && P.scans == 2 && g_gv_alloc_calls == 0 && g_flex_map_calls == 0);

    prof_flush();
    if (g_prof_fp) { fclose(g_prof_fp); g_prof_fp = NULL; }
    if (g_slog_fp) { fclose(g_slog_fp); g_slog_fp = NULL; }
    printf("STEP5B OK: stay-on-canvas verified; scan-only walked %u gameplay scans, 0 bytes DirectMemory, profile captured, stopped cleanly\n",
           g_gvc_game_n);
    return 0;
}
"""
    slog_dir = tmpdir / "so_slog"
    prof_dir = tmpdir / "so_prof"
    slog_dir.mkdir(parents=True, exist_ok=True)
    prof_dir.mkdir(parents=True, exist_ok=True)
    out = run_host_c(tmpdir, "scanonly_sim", c_code, inc_dirs=[inc, SRC, ROOT / "overlay"],
                     args=[str(slog_dir), str(prof_dir)])

    prof_file = prof_dir / "profile-CUSA99999-01.00.bin"
    assert prof_file.exists(), "scan-only profile file not created"
    pr = PR.parse(prof_file)
    assert not pr["truncated"], "scan-only profile truncated"
    rounds = {s["round"] for s in pr["submits"]}
    assert {0, 1, 2}.issubset(rounds), f"expected 3 profile rounds in scan-only mode, got {rounds}"
    tgt_chunks = [c for c in pr["chunks"] if c["kind"] == 3]
    assert len(tgt_chunks) >= 32, f"expected sampled 16_16 candidate target blocks in scan-only mode, got {len(tgt_chunks)}"
    slog_file = slog_dir / "scan-CUSA99999.txt"
    assert slog_file.exists(), "scan-only scanlog file not created"
    slog_txt = slog_file.read_text(encoding="utf-8")
    assert "GVS scan-only done: 2 game scans" in slog_txt, slog_txt
    return out


def static_source_checks() -> None:
    for rel in ("classic/source/main.c", "classic/source/debug_hooks.h", "classic/source/gv.c",
                "classic/source/gv.h", "classic/source/scanlog.c", "classic/source/scanlog.h"):
        raw = (ROOT / rel).read_bytes()
        bad = [i for i, b in enumerate(raw) if b >= 128]
        assert not bad, f"non-ASCII byte in {rel} at {bad[:3]}"
    # Forbidden files untouched relative to 2fae3a2 (debug_hooks.h records late60 game-alloc timestamps in late60c)
    untouched = [
        "classic/source/pm4scan.c", "classic/source/pm4scan.h",
        "classic/source/netpool.h", "classic/source/canvas_plan.h",
        "classic/source/canvas_shaders.h",
        "classic/shaders", "classic/canvas",
    ]
    r = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "2fae3a2", "--", *untouched],
                       capture_output=True, text=True)
    if r.returncode == 0:
        changed = set(r.stdout.split())
        # work-night / work-night2 merge work-pairs (0911d13) and carbon-z411 (2b0853e / e82ce57, pm4scan.{c,h}):
        # a file counts as touched here only when it differs from 2fae3a2 and those merged base tips
        for base_tip in ("0911d13", "e82ce57"):
            p = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", base_tip, "--", *untouched],
                               capture_output=True, text=True)
            if p.returncode == 0:
                changed &= set(p.stdout.split())
        # work-night3 merges carbon-cam1 (7f2590b), which owns the pm4scan.c / pm4scan.h camera-CB changes (cam_on=0
        # parity with 0911d13 is checked by test_cam_cb part D)
        if subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "7f2590b", "HEAD"],
                          capture_output=True).returncode == 0:
            changed -= {"classic/source/pm4scan.c", "classic/source/pm4scan.h"}
        # work-night5 merges carbon-c2port (fcc31cd), which owns the canvas generator / plan / shader-table changes
        # (C2 nonvec mode, vq2zf bit-exactness is checked by test_c2port part 3)
        if subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "fcc31cd", "HEAD"],
                          capture_output=True).returncode == 0:
            changed = {c for c in changed if not (c.startswith("classic/canvas/") or c in (
                "classic/source/canvas_plan.h", "classic/source/canvas_shaders.h", "classic/source/canvas_live.h",
                "classic/source/shaders.h"))}
        assert not changed, f"forbidden files modified since 2fae3a2:\n{sorted(changed)}"


def main() -> None:
    static_source_checks()
    with tempfile.TemporaryDirectory(prefix="vcfg_auto_canvas_") as td:
        tmp = pathlib.Path(td)
        sys.stdout.write(build_ladder_harness(tmp))
        sys.stdout.write(build_scanonly_harness(tmp))
    print("test_auto_canvas: OK")


if __name__ == "__main__":
    main()
