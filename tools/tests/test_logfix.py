#!/usr/bin/env python3
"""LOGFIX regression suite (items 1..5, host-compiled against real C sources + profile_read.py).

1. Ladder exits native_60fps (main.c) and safe_refuse with inject==0 (main.c):
   - release DirectMemory and FlexibleMemory to 0 bytes and start both gv_scan_only_start() and io_start() (bb_io);
   - sustained 60->30 fps drop (low_fps_wins >= 2) after native_60fps logs 'LADDER: 60->30 seen' without calling gv_start.
2. MV_GATE diagnostic line (canvas_live.h + gv.c + scanlog.c + profile.c):
   - emitted to scan-*.txt and profile-*.bin when vector check is idle > 2 s and whenever the idle reason changes,
     reporting zread=0, target w/h, shadow, and cv_stop_why while keeping the 1920-width gate unchanged.
3. Early VERDICT checkpoint (gv.c + gvpairs.h + profile.c):
   - immediately writes SUMMARY + VERDICT and flushes profile-*.bin to disk (surviving abrupt PS-button exit with
     < 16 KB buffered and < 1 s elapsed) on: (a) V+Z confirmation in gvc_confirm, (b) 3 complete game scans with 0
     16_16 velocity candidates, (c) GIVE UP across all candidates, and (d) PAIRS done.
4. tools/profile_read.py DCB ring storage by entry index:
   - preserves per-(call, entry) DCB payloads without overwriting mem[addr] when multiple entries share a GPU ring VA
     (both on a deterministic 68 KB + 1 KB shared-VA profile and on wave3/profile-CUSA00411-01.38.bin).
5. Noise & provenance (canvas_live.h + overlay/vcfg_build.h + vcfg_trace.h + scanlog.c + profile.c):
   - 'NET pass:' is suppressed when g_log == 0 and emitted when g_log == 1;
   - build git-sha + boot nonce appear in line 1 of trace-*, line 1 of scan-*, and OPEN profile of profile-*.bin.
"""
import argparse
import importlib.util
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_ROOT = HERE.parents[1]


def load_cfg(root: pathlib.Path) -> tuple[pathlib.Path | None, bool]:
    for cand in (root / "config.json", DEFAULT_ROOT / "config.json"):
        if cand.exists():
            cfg = json.loads(cand.read_text(encoding="utf-8"))
            llvm = pathlib.Path(cfg["llvm_bin"]) if "llvm_bin" in cfg else None
            use_win = sys.platform == "win32" and llvm is not None and (llvm / "clang.exe").exists()
            return llvm, use_win
    return None, False


def host_cc() -> str:
    for c in ("clang", "cc", "gcc"):
        p = shutil.which(c)
        if p:
            return p
    raise AssertionError("no host C compiler found")


def run_c(root: pathlib.Path, tmpdir: pathlib.Path, name: str, c_src: str,
          extra_defs: list[str] | None = None, inc_dirs: list[pathlib.Path] | None = None) -> str:
    llvm, use_win = load_cfg(root)
    extra_defs = extra_defs or []
    inc_dirs = inc_dirs or [root / "classic" / "source", root / "overlay"]
    src_p = tmpdir / f"{name}.c"
    src_p.write_text(c_src, encoding="utf-8")
    incs = []
    for d in inc_dirs:
        incs.extend(["-I", str(d)])
    if use_win and llvm is not None:
        bc = tmpdir / f"{name}.bc"
        subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                        *extra_defs, *incs, "-emit-llvm", "-c", str(src_p), "-o", str(bc)], check=True)
        r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc)],
                           capture_output=True, text=True)
    else:
        exe = tmpdir / name
        flags = ["-fno-pie", "-no-pie", "-fsigned-char"] if sys.platform.startswith("linux") else ["-fsigned-char"]
        subprocess.run([host_cc(), *flags, "-O1", "-fno-builtin", "-w", *extra_defs, *incs,
                        str(src_p), "-lm", "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-4000:] + "\n" + r.stderr[-4000:] + "\n")
        raise AssertionError(f"{name} failed with exit {r.returncode}")
    return r.stdout


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, f"missing marker: {a!r}"
    e = src.find(b, s)
    assert e > s, f"missing end marker: {b!r}"
    return src[s:e]


def extract_fn(src: str, pattern: str) -> str:
    m = re.search(pattern, src, re.M)
    assert m, f"function pattern not found: {pattern}"
    pos = src.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (src[end] == "{") - (src[end] == "}")
        end += 1
    return src[m.start():end] + "\n"


def canvas_macros(root: pathlib.Path) -> str:
    main_c = (root / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    desc_h = (root / "classic" / "source" / "fg8_table.h").read_text(encoding="utf-8")

    def macro(name: str) -> str:
        lines = main_c.splitlines()
        i = next(i for i, ln in enumerate(lines) if ln.startswith("#define " + name + "("))
        out = [lines[i]]
        while out[-1].endswith("\\"):
            i += 1
            out.append(lines[i])
        return "\n".join(out) + "\n"

    t_slice = desc_h[desc_h.index("static inline void make_t_ex"):desc_h.index("static inline void fill_pcopy8_table")]
    return (
        '#include "canvas_plan.h"\n'
        "#define SLOT0 0x1000u\n"
        "#define SLOT_SZ 0x1000u\n"
        + macro("PKT3")
        + t_slice
        + macro("PASS_BARRIER")
        + macro("SET_PASS")
    )


def load_profile_read(root: pathlib.Path):
    spec = importlib.util.spec_from_file_location(f"profile_read_{ abs(hash(str(root))) }",
                                                  root / "tools" / "profile_read.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ----------------------------------------------------------------------------------------------------------
# 1. Ladder exits native_60fps + safe_refuse(inject==0) + 60->30 seen
# ----------------------------------------------------------------------------------------------------------
def test_1_ladder_exits_and_60to30(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    main_c = (root / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    ladder_vars = between(main_c, "#define S14_KEEP", "#ifndef LADDER_CALL")
    ladder_part = between(main_c, "#define AUTO_CANVAS_FILE ", "// Shared FG context initializer")
    vout_fn = extract_fn(main_c, r"^static void vout_fg_ctx_init\(uint32_t handle, int from_vout\)\n\{")
    tick_60 = between(main_c, "// 1.4: Auto-detect 60 fps games during warmup",
                      "        g_fps_win_t = now;")
    has_sr_helper = "ladder_safe_refuse_scan_only" in ladder_part

    c_src = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vnotify.h"

#define LOG_DIR "/data/bb_probe"
#define INJECT_AFTER_FLIPS 120u
#define VOV_NBUF 2u
#define CV_CTL_BYTES 0x20000u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)
#define GVL_ON 1u
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)

typedef struct {{ int framegen, mode, preset, sharpness, upscale, hud_protect, game_vectors, fps_lock, overlay, menu_opacity, below30, shallow_queue; }} fg_config_t;
static fg_config_t g_cfg = {{ 1, 8, 0, 50, 0, 1, 1, 0, 0, 80, 0, 0 }};
static char g_title_id[16] = "CUSA00207";
static char g_inert_reason[80] = "";
static int g_inject_on = 8, g_canvas_mode = 1, g_fg_off = 0, g_detected_60fps = 0, g_bench_enabled = 0;
static int g_safe = 1, g_safe_done = 0, g_safe_never = 0, g_safe_early = 0, g_safe_active = 0;
static int g_adapt_early_crashes = 0, g_known_game = 0, g_menu_open = 0, g_dbg_hooks = 0;
static int g_mbuf_state = 0, g_ngame = 3, g_nbuf = 3, g_game_idx_hi = 3, g_work_garlic = 1;
static int g_is_neo = 0, g_vout_fg_inited = 0, g_fmt_supported = 1;
static int g_game_flip_rate = 0;
static uint32_t g_t_is_neo = 0, g_t_dfmt = 10u, g_bw = 1920u, g_bh = 1080u, g_pitch = 1920u;
static int32_t g_tile_override = -1, g_tile_sweep = 0;
static uint64_t g_buf[16];
static uint32_t g_osd_real_fps_x10 = 0, g_cv_scanout_fmt = 0x80000000u;
static int g_cv_lite = 0;
static struct {{ uint32_t format, tilingMode; }} g_attr = {{ 0x80000000u, 0u }};

{ladder_vars}

static void *g_dump_buf = 0, *g_pre_mem = 0, *g_pre_work = 0, *g_gpu = 0, *g_pre_gpu = 0, *g_pbuf = 0, *cv_ctl = 0;
static long g_dump_phys = 0, g_pre_mem_phys = 0, g_pre_work_phys = 0, g_gpu_phys = 0, g_pre_gpu_phys = 0, g_pbuf_phys = 0, cv_ctl_phys = 0;
static size_t g_dump_sz = 0, g_pre_size = 0, g_pre_work_sz = 0, g_gpu_sz = 0, g_pbuf_sz = 0;
static size_t sim_dm_held = 0, sim_flex_held = 0;
static int sim_scan_only = 0, sim_io_starts = 0, sim_gv_starts = 0, sim_mon_starts = 0;
static char logbuf[32768];
static size_t logn = 0;

static void lg(const char *fmt, ...) {{
    char b[512]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof(b), fmt, ap); va_end(ap);
    size_t k = strlen(b);
    if (logn + k + 1 < sizeof(logbuf)) {{ memcpy(logbuf + logn, b, k); logn += k; logbuf[logn] = 0; }}
}}
#define STAGE(...) do {{}} while (0)
static void free_dm_block(void **va, long *ph, size_t *sz, const char *tag) {{
    (void)tag;
    if (*va && *sz) {{
        if (*ph < 0) sim_flex_held -= *sz;
        else sim_dm_held -= *sz;
    }}
    *va = 0; *ph = 0; *sz = 0;
}}
static void release_early_dump(void) {{ free_dm_block(&g_dump_buf, &g_dump_phys, &g_dump_sz, "dump"); }}
static void release_early_mem(void) {{ free_dm_block(&g_pre_mem, &g_pre_mem_phys, &g_pre_size, "mem"); }}
static void release_early_work(void) {{ free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, "work"); }}
static void release_early_gpu(void) {{ free_dm_block(&g_gpu, &g_gpu_phys, &g_gpu_sz, "gpu"); }}
static void release_pbuf(void) {{ free_dm_block(&g_pbuf, &g_pbuf_phys, &g_pbuf_sz, "pbuf"); }}
static void canvas_lite_drop(void) {{ sim_flex_held = 0; }}
static void canvas_close(void) {{}}
static int gv_scan_only_on(void) {{ return sim_scan_only > 0; }}
static void gv_scan_only_start(void) {{ if (!sim_scan_only) sim_scan_only = 1; }}
static void io_start(void) {{ sim_io_starts++; }}
#define LADDER_IO_START() io_start()
#define LADDER_CALL(x) x
static size_t dm_avail(size_t align) {{ (void)align; return 0x8000000u; }}
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *out) {{ *out = 0x4000000u; return 0; }}
static int mbufs_ready(uint32_t h) {{ (void)h; return g_mbuf_state == 1; }}
static int fg_res_supported(uint32_t w, uint32_t h) {{ return w == 1920u && h == 1080u; }}
static int fg_auto_reenable_allowed(int lock) {{ return !lock; }}
static void gv_set_letters(uint32_t l) {{ (void)l; }}
static uint32_t g_gv_letters_base = 0;
static void gv_start(int on) {{ if (on) sim_gv_starts++; }}
static void gv_set_display(const uint64_t *b, int n, uint32_t w, uint32_t h) {{ (void)b; (void)n; (void)w; (void)h; }}
static void mon_start(void) {{ sim_mon_starts++; io_start(); }}
static int sceKernelOpen(const char *p, int f, int m) {{ (void)p; (void)f; (void)m; return -1; }}
static long sceKernelRead(int fd, void *b, size_t n) {{ (void)fd; (void)b; (void)n; return -1; }}
static int sceKernelClose(int fd) {{ (void)fd; return 0; }}
static int sceKernelUnlink(const char *p) {{ (void)p; return 0; }}
static int sceKernelMkdir(const char *p, int m) {{ (void)p; (void)m; return 0; }}
static long sceKernelWrite(int fd, const void *b, size_t n) {{ (void)fd; (void)b; return (long)n; }}
static int sceKernelIsNeoMode(void) {{ return 0; }}
void vn_event(uint32_t k, uint32_t a, uint32_t b) {{ (void)k; (void)a; (void)b; }}
void vn_event_full(uint32_t k, uint32_t a, uint32_t b, const char *s) {{ (void)k; (void)a; (void)b; (void)s; }}
int vn_inert_kind(const char *r) {{ return r && r[0] ? 1 : 0; }}
static int read_mode_raw(void) {{ return g_inject_on; }}
static int g_opt_phase = 0, g_opt_early = 0, g_opt_marker = 0;
static void flush_map_run(void) {{}}
static void crash_load_modules(void) {{}}
static void crash_handlers_install(void) {{}}
static void cfg_reload_from_disk(int init) {{ (void)init; }}
static void safe_marker(int st) {{ (void)st; }}
static void tile_load(void) {{}}
static void save_adapt_ini(void) {{}}
static int sim_refuse_case = 0;
static void safe_refuse(const char *why) {{
    snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: SAFE %s", why);
    g_safe_done = 1; g_safe_active = 0; g_inject_on = 0;
    release_early_mem();
    release_early_work();
    release_early_gpu();
}}
static void safe_try_activate(uint32_t h) {{
    (void)h;
    if (sim_refuse_case == 1) {{ safe_refuse("64HZ"); return; }}
}}

{ladder_part}

{vout_fn}

static void sim_tick_rate(uint32_t n, uint32_t prev_rfps, uint32_t cur_rfps) {{
    uint32_t handle = 1u, g_last_disk_hash = 0u;
    (void)g_last_disk_hash;
    double rfps = (double)cur_rfps / 10.0;
    uint32_t sm_rfps = prev_rfps ? (prev_rfps + cur_rfps) / 2u : cur_rfps;
    __atomic_store_n(&g_osd_real_fps_x10, sm_rfps, __ATOMIC_RELEASE);
    {tick_60}
}}

int main(void) {{
    /* 1a: native_60fps exit -> 0 DM, 0 Flex, scan-only + io_start */
    g_auto_canvas = 1; g_ladder_canvas_boot = 1; g_canvas_mode = 1;
    g_pre_work = (void *)0x1000; g_pre_work_phys = 0x1000; g_pre_work_sz = 0x100000; sim_dm_held = 0x100000;
    g_gpu = (void *)0x2000; g_gpu_phys = -1; g_gpu_sz = 0x20000; sim_flex_held = 0x20000;
    sim_tick_rate(90, 600, 600);
    ASSERT(g_detected_60fps == 1);
    g_inject_on = 0; g_safe = 1; g_safe_done = 1; g_safe_active = 0;
    vout_fg_ctx_init(1, 0);
    ASSERT(sim_dm_held == 0 && sim_flex_held == 0);
    ASSERT(sim_scan_only == 1 && sim_io_starts >= 1 && sim_mon_starts == 0);

    /* 1c: sustained 60->30 fps drop after native_60fps -> logs '60->30 seen', never calls gv_start */
    sim_gv_starts = 0;
    sim_tick_rate(130, 300, 300);
    sim_tick_rate(131, 300, 300);
    ASSERT(sim_gv_starts == 0);
    ASSERT(strstr(logbuf, "60->30 seen") != NULL);

    /* 1b: safe_refuse exit when g_ladder_canvas_boot == 0 (e.g. classic boot / non-canvas safe_refuse with inject==0) */
    sim_scan_only = 0; sim_io_starts = 0; logn = 0; logbuf[0] = 0;
    g_vout_fg_inited = 0; g_detected_60fps = 0; g_inert_reason[0] = 0;
    g_auto_canvas = 1; g_ladder_canvas_boot = 0; g_ladder_classic_boot = 0; g_ladder_notified = 0;
    g_canvas_mode = 0; g_mbuf_state = 0; g_inject_on = 8; g_safe = 1; g_safe_done = 0; g_safe_active = 0;
    g_pre_mem = (void *)0x3000; g_pre_mem_phys = 0x3000; g_pre_size = 0x800000; sim_dm_held = 0x800000;
    sim_refuse_case = 1;
    vout_fg_ctx_init(1, 0);
    ASSERT(g_inject_on == 0 && sim_dm_held == 0 && sim_flex_held == 0);
    ASSERT({1 if has_sr_helper else 0} && sim_scan_only == 1 && sim_io_starts >= 1);

    /* 1d: g_ladder_classic_boot + g_mbuf_state==1 + g_detected_60fps==1 -> registered g_pre_mem stays intact,
       g_inject_on stays 8 (no scan-only, no UnregisterBuffers hazard), and on 60->30 drop classic 2.36 activates */
    sim_scan_only = 0; sim_io_starts = 0; sim_gv_starts = 0; sim_mon_starts = 0;
    sim_refuse_case = 0; logn = 0; logbuf[0] = 0;
    g_vout_fg_inited = 0; g_detected_60fps = 0; g_inert_reason[0] = 0;
    g_auto_canvas = 1; g_ladder_canvas_boot = 0; g_ladder_classic_boot = 1;
    g_ladder_native60 = 0; g_ladder_60to30_logged = 0; g_ladder_notified = 0;
    g_canvas_mode = 0; g_mbuf_state = 1; g_inject_on = 8; g_known_game = 1;
    g_safe = 0; g_safe_done = 0; g_safe_active = 0;
    g_pre_mem = (void *)0x4000; g_pre_mem_phys = 0x4000; g_pre_size = 0x1800000; sim_dm_held = 0x1800000;
    g_pre_work = (void *)0x5000; g_pre_work_phys = 0x5000; g_pre_work_sz = 0x220000; sim_dm_held += 0x220000;
    g_gpu = (void *)0x6000; g_gpu_phys = 0x6000; g_gpu_sz = 0x20000; sim_dm_held += 0x20000;
    sim_tick_rate(90, 600, 600);
    ASSERT(g_detected_60fps == 1 && g_mbuf_state == 1 && g_ladder_classic_boot == 1);
    vout_fg_ctx_init(1, 0);
    ASSERT(g_pre_mem != NULL && g_pre_work != NULL && g_gpu != NULL && sim_dm_held == 0x1A40000);
    ASSERT(g_inject_on == 8 && g_mbuf_state == 1 && sim_scan_only == 0 && g_ladder_native60 == 0);
    ASSERT(strstr(logbuf, "classic boot saw ~60 fps -> native") != NULL);
    /* Direct guard check: ladder_enter_scan_only() must immediately return when g_mbuf_state == 1 */
    ladder_enter_scan_only();
    ASSERT(g_pre_mem != NULL && g_inject_on == 8 && sim_scan_only == 0 && sim_dm_held == 0x1A40000);
    /* Menu 60 -> gameplay 30 fps drop: classic 2.36 FG auto-enables */
    sim_tick_rate(130, 300, 300);
    sim_tick_rate(131, 300, 300);
    ASSERT(g_detected_60fps == 0 && sim_gv_starts == 1);
    ASSERT(strstr(logbuf, "FrameGen auto-enabled") != NULL && strstr(logbuf, "late canvas start disabled") == NULL);

    /* 1e: classic boot refused with !g_detected_60fps && g_mbuf_state != 1 -> releases memory + enters scan-only */
    sim_scan_only = 0; sim_io_starts = 0; logn = 0; logbuf[0] = 0;
    g_vout_fg_inited = 0; g_detected_60fps = 0; snprintf(g_inert_reason, sizeof(g_inert_reason), "INERT: NO MBUF");
    g_auto_canvas = 1; g_ladder_canvas_boot = 0; g_ladder_classic_boot = 1; g_ladder_notified = 0;
    g_canvas_mode = 0; g_mbuf_state = -1; g_inject_on = 8; g_safe = 0; g_safe_done = 0; g_safe_active = 0;
    g_pre_mem = (void *)0x7000; g_pre_mem_phys = 0x7000; g_pre_size = 0x800000; sim_dm_held = 0x800000;
    g_pre_work = 0; g_pre_work_phys = 0; g_pre_work_sz = 0;
    g_gpu = 0; g_gpu_phys = 0; g_gpu_sz = 0;
    vout_fg_ctx_init(1, 0);
    ASSERT(g_inject_on == 0 && sim_dm_held == 0 && sim_scan_only == 1 && sim_io_starts >= 1);
    printf("1 ok\\n");
    return 0;
}}
"""
    out = run_c(root, tmpdir, "t1_ladder", c_src)
    assert "1 ok" in out


# ----------------------------------------------------------------------------------------------------------
# 2. MV_GATE line in scan-*.txt and profile-*.bin on >2s idle & reason change (1920 gate unchanged)
# ----------------------------------------------------------------------------------------------------------
def test_2_mv_gate_idle_reason(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    gv_h = (root / "classic" / "source" / "gv.h").read_text(encoding="utf-8")
    gv_c = (root / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    cv_h = (root / "classic" / "source" / "canvas_live.h").read_text(encoding="utf-8")
    assert "GV_HAS_MV_GATE" in gv_h and "gv_mv_gate_diag" in gv_c, "missing GV_HAS_MV_GATE / gv_mv_gate_diag"
    zfg_fn = extract_fn(gv_c, r"^int gv_zfg_target\([^\n]+\)\n\{")
    diag_fn = extract_fn(gv_c, r"^void gv_mv_gate_diag\([^\n]+\)\n\{")
    cv_tick_fn = extract_fn(cv_h, r"^static void canvas_mv_gate_io_tick\([^\n]+\)\n\{")
    assert "__atomic_load_n(&Z.ok" in diag_fn, "MV_GATE must read Z.ok via __atomic_load_n"
    assert "__atomic_load_n(&cv_fault" in cv_tick_fn, "MV_GATE must read cv_fault via __atomic_load_n"

    prof_bin = tmpdir / "profile_mvgate.bin"
    c_src = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "pm4scan.h"

#define SLOG_HOST 1
#define SLOG_WITH_PROF 1
#define PROF_HOST 1
#define GV_HAS_MV_GATE 1
#define GPU_SZ 0x20000u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)
#define PROT_GPU_READ 0x10
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)

static uint64_t sim_us = 1000000ull;
static uint64_t sceKernelGetProcessTime(void) {{ return sim_us; }}
static uint64_t sceKernelGetDirectMemorySize(void) {{ return 0x10000000ull; }}
static void sceKernelUsleep(unsigned n) {{ sim_us += n; }}

#include "profile.h"
#include "scanlog.c"
#include "profile.c"

void prof_host_mid(void) {{}}
uint64_t slog_now(void) {{ return sim_us; }}
int slog_host_flag(char *b, int cap) {{ (void)b; (void)cap; return -1; }}
static char scan_file[65536];
static size_t scan_n = 0;
int slog_host_open(const char *path, const char *old) {{ (void)path; (void)old; scan_n = 0; scan_file[0] = 0; return 4; }}
int slog_host_write(int fd, const char *s, size_t n) {{
    (void)fd;
    if (scan_n + n + 1 < sizeof(scan_file)) {{ memcpy(scan_file + scan_n, s, n); scan_n += n; scan_file[scan_n] = 0; }}
    return (int)n;
}}
uint64_t prof_now(void) {{ return sim_us; }}
int prof_flag_read(char *b, int cap) {{ (void)b; (void)cap; return -1; }}
static FILE *pfo = 0;
int prof_open_file(const char *path, const char *old) {{
    (void)path; (void)old;
    pfo = fopen("{str(prof_bin).replace(chr(92), '/')}", "wb");
    return pfo ? 5 : -1;
}}
int prof_write(int fd, const void *p, size_t n) {{ (void)fd; return (int)fwrite(p, 1, n, pfo); }}
void prof_close(int fd) {{ (void)fd; if (pfo) fclose(pfo); pfo = 0; }}

static void lg(const char *fmt, ...) {{
    char b[512]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof(b), fmt, ap); va_end(ap);
    slog_trace_line(b);
}}

/* Real gv_zfg_target + gv_mv_gate_diag from gv.c to verify 1920 gate stays untouched */
#define GVC_REQ_Z_UNREADABLE 8u
static volatile uint32_t g_gvc_req = 0;
static int g_zfg = 1, g_mvfg = 1, g_scan_done = 0, g_gv_neo = 0;
static uint32_t g_dw = 1920, g_dh = 1080;
static struct {{ volatile uint32_t gen; int ok, zrev, seeded, mem_good; uint64_t addr, mem_addr; uint32_t w, h, mem_frames; pm4_desc_t d; }} Z;
static struct {{ volatile uint32_t gen; int ok, wide, seeded; uint64_t addr; uint32_t w, h; pm4_desc_t d; }} V;
static int mem_ok_canvas(uintptr_t a, size_t n, int prot) {{ (void)a; (void)n; (void)prot; return 1; }}
static int mk_t_target(uint32_t t[8], uint64_t a, const pm4_desc_t *d, uint32_t w, uint32_t h) {{
    (void)a; (void)d; (void)w; (void)h;
    for (int i = 0; i < 8; i++) t[i] = 0x55000000u + (uint32_t)i;
    return 1;
}}
{zfg_fn}
{diag_fn}

static int gv_zfg_on(void) {{ return g_zfg; }}
static void gv_zfg_invalid(uint32_t gen) {{}}
static void gv_zfg_stale(uint32_t gen, int on) {{ (void)gen; (void)on; }}
static void gv_zfg_good(void) {{}}
static int gv_mvfg_on(void) {{ return g_mvfg; }}
static int gv_mvfg_target(uint32_t t[8], uint64_t *a, uint32_t *bytes, uint32_t *gen, float *scale) {{
    if (!V.ok) return 0;
    for (int i = 0; i < 8; i++) t[i] = 0x66000000u + (uint32_t)i;
    *a = V.addr; *bytes = 1920u * 1088u * 4u; *gen = 2u; *scale = 1.0f;
    return 1;
}}
static void gv_mvfg_invalid(void) {{}}
static void gv_mvfg_good(void) {{}}
static int gv_mvfg_seeded(void) {{ return 0; }}

static uint32_t g_t_dfmt = 10u, g_hud_packed = 0x00007f1au, g_bw = 1920, g_bh = 1080, g_gpu_sz = GPU_SZ;
static int g_t_is_neo = 0, g_t6_bit_override = -1, g_is_neo = 0, g_mem_hibernating = 0, g_canvas_mode = 1, g_inject_on = 8;
{canvas_macros(root)}
static int g_ngame = 2, g_runtime_2buf = 0, g_mbase = 15, g_dm_no_flex = 0;
static char g_title_id[16] = "CUSA00411";
static uint32_t g_flip_ring_hist[8], g_flip_ring_cnt = 0;
static uint64_t g_buf[16];
static size_t g_pre_size = 0xa00000u, g_pre_work_sz = CV_POOL_BYTES;
static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];
static uint8_t *g_gpu = gpu, *g_work = work;
static void *g_pre_work = work;
static void *alloc_dm_range(long a, long b, size_t n, size_t al, int t, long *ph) {{
    (void)a; (void)b; (void)al; (void)t; *ph = 1; return n == sizeof(ctl) ? ctl : 0;
}}
static void free_dm_block(void **p, long *a, size_t *b, const char *tag) {{ (void)tag; *p = 0; *a = 0; *b = 0; }}
static size_t cv_pool_need(void);
static int32_t insert_wait_flip_done(uint32_t *p, unsigned n, int32_t h, uint32_t idx) {{
    (void)n; (void)h; (void)idx; p[0] = PKT3(0x10, 6, 0); for (unsigned i = 1; i < 7; i++) p[i] = 0; return 0;
}}
#include "canvas_live.h"
static size_t cv_pool_need(void) {{ return CV_POOL_BYTES; }}

static int count_sub(const char *s, const char *sub) {{
    int c = 0; const char *p = s;
    while ((p = strstr(p, sub)) != 0) {{ c++; p += strlen(sub); }}
    return c;
}}

int main(void) {{
    /* Verify 1920 width gate in gv_zfg_target was NOT relaxed */
    Z.ok = 1; Z.addr = 0x8b0000000ull; Z.w = 1024; Z.h = 1080;
    Z.d.depth = 1; Z.d.fmt = 3; Z.d.pitch = 1024; Z.d.alloc_h = 1088; Z.d.tile = 14;
    V.ok = 1; V.addr = 0x8c0000000ull; V.w = 1920; V.h = 1080;
    uint32_t tz[8], bz = 0, gz = 0; int rz = 0;
    ASSERT(gv_zfg_target(tz, &Z.addr, &bz, &rz, &gz) == 0);

    prof_io_tick("CUSA00411", "01.38", sim_us);
    slog_io_tick("CUSA00411", "01.38", sim_us);

    uint32_t tail[64] = {{ PKT3(0x10, 63, 0) }}, *d = 0;
    uint64_t b = 0x123400000ull, mid = 0x125000000ull;
    ASSERT(canvas_build(&d, b, mid, 1920, 8, 0, 1, 33333, 1, 1, 15, tail) > 0);
    canvas_mv_gate_io_tick(sim_us);   /* latch initial idle reason timestamp */

    /* <= 2 s: must NOT emit MV_GATE */
    sim_us += 1500000ull;
    canvas_mv_gate_io_tick(sim_us);
    slog_io_tick("CUSA00411", "01.38", sim_us);
    ASSERT(count_sub(scan_file, "MV_GATE") == 0);

    /* > 2 s: emits MV_GATE once with zread=0, z=1024x1080, shadow=0, cv_stop_why=0 */
    sim_us += 700000ull;
    canvas_mv_gate_io_tick(sim_us);
    slog_io_tick("CUSA00411", "01.38", sim_us);
    ASSERT(count_sub(scan_file, "MV_GATE") == 1);
    ASSERT(strstr(scan_file, "zread=0") && strstr(scan_file, "z=1024x1080") &&
           strstr(scan_file, "shadow=0") && strstr(scan_file, "cv_stop_why=0(running)"));

    /* Unchanged reason: no duplicate */
    sim_us += 3000000ull;
    canvas_mv_gate_io_tick(sim_us);
    slog_io_tick("CUSA00411", "01.38", sim_us);
    ASSERT(count_sub(scan_file, "MV_GATE") == 1);

    /* Reason changes (pitch < 1920 -> cv_stop_why=2): latches new reason, then emits after > 2 s */
    (void)canvas_build(&d, b, mid, 1280, 8, 1, 2, 33333, 1, 1, 15, tail);
    canvas_mv_gate_io_tick(sim_us);
    sim_us += 2100000ull;
    canvas_mv_gate_io_tick(sim_us);
    slog_io_tick("CUSA00411", "01.38", sim_us);
    ASSERT(count_sub(scan_file, "MV_GATE") == 2);
    ASSERT(strstr(scan_file, "cv_stop_why=2(scanout pitch changed)") != 0);

    /* Reason changes to cv_fault via atomic store/load */
    __atomic_store_n(&cv_stop_why, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&cv_fault, 1, __ATOMIC_RELEASE);
    canvas_mv_gate_io_tick(sim_us);
    sim_us += 2100000ull;
    canvas_mv_gate_io_tick(sim_us);
    slog_io_tick("CUSA00411", "01.38", sim_us);
    prof_flush_now();
    if (pfo) fflush(pfo);
    ASSERT(count_sub(scan_file, "MV_GATE") == 3);
    ASSERT(strstr(scan_file, "reason=cv_fault") != 0);
    printf("2 ok\\n");
    return 0;
}}
"""
    out = run_c(root, tmpdir, "t2_mvgate", c_src)
    assert "2 ok" in out
    PR = load_profile_read(root)
    pr = PR.parse(prof_bin)
    mv_lines = [t for _, t in pr["text"] if "MV_GATE" in t]
    assert (
        len(mv_lines) == 3
        and any("z=1024x1080" in t and "zread=0" in t for t in mv_lines)
        and any("reason=cv_fault" in t for t in mv_lines)
    ), mv_lines


# ----------------------------------------------------------------------------------------------------------
# 3. Early VERDICT checkpoints (a) V+Z confirm, (b) 3x0-cand scans, (c) GIVE UP, (d) PAIRS done
# ----------------------------------------------------------------------------------------------------------
def test_3_early_verdict_checkpoints(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    prof_h = (root / "classic" / "source" / "profile.h").read_text(encoding="utf-8")
    gv_c = (root / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    gvp_h = (root / "classic" / "source" / "gvpairs.h").read_text(encoding="utf-8")
    assert "prof_flush_now" in prof_h and "VERDICT" in gv_c and "PAIRS_DONE" in gvp_h, "missing early VERDICT hooks"

    decls = between(gv_c, "#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = between(gv_c, "#define PD_DIR", "static const char *pdz_name")
    gvc_block = between(gv_c, "// ---- gvcache: IO thread", "// ---- gvcache end")
    gvs_block = between(gv_c, "// ---- gv_scan and the SUMMARY lines", "// gv_mvfg_target for a wide target")
    probe_zero_snip = between(gv_c, "    if ((uint32_t)g_mvc_n > g_sum_cmax) g_sum_cmax = (uint32_t)g_mvc_n;",
                              "    if (g_gvwide) mvw_scan_log(f);")
    gvp_done_snip = between(gvp_h, "    if (!ev && GQ.kept >= GQ.cfg.n && fdone && !GQ.fw_on",
                            "    if (__atomic_load_n(&GP.want, __ATOMIC_ACQUIRE) > 0)")

    p_a = tmpdir / "prof_a.bin"
    p_b = tmpdir / "prof_b.bin"
    p_c = tmpdir / "prof_c.bin"
    p_d = tmpdir / "prof_d.bin"

    c_src = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "pm4scan.h"
#include "gvwide.h"
#include "vnotify.h"

#define PROF_HOST 1
#define GV_DIR "/data/bb_probe"
#define GV_PROF_DIR GV_DIR "/profiles"
#define PROT_GPU_READ 0x10
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)

static uint64_t sim_now = 1000000ull;
static uint64_t sceKernelGetProcessTime(void) {{ return sim_now; }}

#include "profile.c"
#include "profile_pairs.c"

void prof_host_mid(void) {{}}
uint64_t prof_now(void) {{ return sim_now; }}
int prof_flag_read(char *b, int cap) {{ (void)b; (void)cap; return -1; }}
static const char *cur_prof_path = 0;
static FILE *pfo = 0;
int prof_open_file(const char *path, const char *old) {{
    (void)path; (void)old;
    pfo = fopen(cur_prof_path, "wb");
    return pfo ? 3 : -1;
}}
int prof_write(int fd, const void *p, size_t n) {{
    (void)fd;
    int w = (int)fwrite(p, 1, n, pfo);
    fflush(pfo);   /* models sceKernelWrite hitting OS page cache immediately while g_wbuf stays in user RAM */
    return w;
}}
void prof_close(int fd) {{ (void)fd; if (pfo) fclose(pfo); pfo = 0; }}

static void reset_profile_session(const char *out_path, const char *title, const char *ver) {{
    if (pfo) {{ fclose(pfo); pfo = 0; }}
    g_pon = 1; g_pst8 = 0; g_pfd = -1; g_wlen = 0; g_pbytes = 0; g_popen_t = 0; g_round = 0; g_parm = 0;
    g_pflush_req = 0;
    cur_prof_path = out_path;
    sim_now += 1000ull;
    prof_io_tick(title, ver, sim_now);
    /* Advance < 100 ms so periodic 1 s flush in prof_io_tick NEVER fires: only explicit prof_flush_now() writes! */
    sim_now += 50000ull;
}}

static void lg(const char *fmt, ...) {{ (void)fmt; }}
void vn_event(uint32_t k, uint32_t a, uint32_t b) {{ (void)k; (void)a; (void)b; }}
const char *pm4_fmt_name(uint32_t d, uint32_t f) {{ (void)d; (void)f; return "fmt"; }}
const char *pm4_num_name(uint32_t n) {{ return n == 7 ? "FLOAT" : "num"; }}
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *t, uint32_t *p) {{ (void)r; (void)t; (void)p; return 0; }}
static char g_title[16] = "CUSA00207", g_appver[8] = "01.00";
static uint32_t g_dw = 1920, g_dh = 1080;
static int g_gv_neo = 0;
static int mem_ok(uintptr_t a, size_t n, int prot) {{ (void)a; (void)n; (void)prot; return 1; }}
#define mem_ok_canvas mem_ok
static pm4_frame_t g_scan;
static pm4_resume_t g_scan_rs;
static int gvc_fs_read(const char *p, char *b, int c) {{ (void)p; (void)b; (void)c; return -1; }}
static int gvc_fs_write(const char *p, const char *t) {{ (void)p; (void)t; return 1; }}
static void gvc_fs_unlink(const char *p) {{ (void)p; }}

#include "gvwide.c"
{decls}
{pstruct}
static int mk_t_target(uint32_t t[8], uint64_t a, const pm4_desc_t *d, uint32_t w, uint32_t h) {{
    (void)a; (void)d; (void)w; (void)h;
    for (int i = 0; i < 8; i++) t[i] = 1u;
    return 1;
}}
{gvc_block}
static volatile uint32_t g_tr_gen = 0, g_tr_ok = 0, g_lock = 0;
static int g_scan_state = 0;
static struct {{ pm4_resume_t rs; }} R;
void pm4_resume_abort(pm4_resume_t *r) {{ (void)r; }}
void pm4_resume_policy(pm4_resume_t *r, uint32_t p, uint32_t g) {{ (void)r; (void)p; (void)g; }}
{gvs_block}

static void sim_probe_zero_check(pm4_frame_t *f) {{
{probe_zero_snip}
}}

/* Minimal PAIRS done context using real gvp_tick done block */
static struct {{ volatile int want; uint32_t ncap, full, hunt; pp_grid_t grid; }} GP;
static struct {{ volatile int st; }} GPS[2];
static struct {{ pp_cfg_t cfg; int off, done, stuck, init, fw_on; uint32_t kept, scenes, probes; }} GQ;
static void gvp_say(const char *s) {{ prof_text(s); }}
static void gvp_summary(const char *tag) {{ char b[96]; snprintf(b, sizeof(b), "PAIRS summary (%s): kept %u", tag, GQ.kept); gvp_say(b); }}
static void gvp_fclose(const char *w) {{ (void)w; }}
static void gvp_free_all(void) {{}}
static int gvp_gpu_idle(void) {{ return 1; }}
static void sim_gvp_done_tick(void) {{
    int ev = 0, fdone = !GQ.cfg.full || GQ.scenes >= GQ.cfg.scenes;
{gvp_done_snip}
}}

int main(void) {{
    /* (a) V+Z confirmation in gvc_confirm -> immediate SUMMARY + VERDICT + flush without prof_end or 1s wait */
    strcpy(g_title, "CUSA08519"); strcpy(g_appver, "01.32");
    reset_profile_session("{str(p_a).replace(chr(92), '/')}", g_title, g_appver);
    memset(&GC, 0, sizeof(GC)); GC.init = 1;
    g_mvfg = 1; g_zfg = 1; g_mvsearch = 1; g_gvscan = 0; g_sum_said = 0; g_sum_found_req = 0; g_verdict_req = 0;
    V.ok = 1; V.addr = 0x8c2610000ull; V.d.fmt = 5; V.d.num = 7; V.w = 1920; V.h = 1080; V.d.pitch = 1920; V.d.alloc_h = 1088; V.d.tile = 14;
    Z.ok = 1; Z.addr = 0x8a2710000ull; Z.d.depth = 1; Z.d.fmt = 3; Z.w = 1920; Z.h = 1080; Z.d.pitch = 1920; Z.d.alloc_h = 1088; Z.d.tile = 14;
    g_gvc_vgood = GVC_CONFIRM; g_gvc_zgood = GVC_CONFIRM;
    gvc_confirm();
    gvs_tick(sim_now);
    ASSERT(g_wlen == 0);   /* flushed immediately to OS without waiting 1 s or 16 KB! */

    /* (b) 3 complete game scans with 0 16_16 candidates (< 8 min) -> immediate SUMMARY + VERDICT + flush, Z stays on */
    strcpy(g_title, "CUSA00207"); strcpy(g_appver, "01.00");
    reset_profile_session("{str(p_b).replace(chr(92), '/')}", g_title, g_appver);
    memset(&GC, 0, sizeof(GC));
    V.ok = 0; Z.ok = 1; ZC.ok = 1;
    g_mvsearch = 1; g_gvscan = 1; g_scan_min = 8; g_scan_done = 0; g_scan_only = 0; g_probe_diag = 0;
    g_mvc_n = 0; g_sum_cmax = 0; g_sum_said = 0; g_zero_cand_scans = 0; g_verdict_req = 0;
    memset(&g_scan, 0, sizeof(g_scan)); g_scan.draws = 180; g_scan.abort = 0; g_scan_rs.result = 1;
    for (int s = 0; s < 3; s++) {{ P.scans++; sim_probe_zero_check(&g_scan); }}
    gvs_tick(sim_now);
    ASSERT(g_wlen == 0 && !g_scan_done && Z.ok == 1);

    /* (c) GIVE UP across all candidates -> immediate SUMMARY + VERDICT + flush */
    strcpy(g_title, "CUSA05571"); strcpy(g_appver, "01.04");
    reset_profile_session("{str(p_c).replace(chr(92), '/')}", g_title, g_appver);
    g_sum_said = 0; g_scan_done = 0; g_gvscan = 1; g_mvw_gaveup = 1; g_verdict_req = 4u;
    gvs_tick(sim_now);
    ASSERT(g_wlen == 0 && g_scan_done == 1);
    g_mvw_gaveup = 0;

    /* (d) PAIRS done -> immediate SUMMARY + VERDICT + flush */
    strcpy(g_title, "CUSA13323"); strcpy(g_appver, "02.19");
    reset_profile_session("{str(p_d).replace(chr(92), '/')}", g_title, g_appver);
    memset(&GQ, 0, sizeof(GQ)); pp_cfg_default(&GQ.cfg);
    GQ.kept = GQ.cfg.n; GQ.probes = 9;
    sim_gvp_done_tick();
    ASSERT(g_wlen == 0 && GQ.off == 1);
    if (pfo) {{ fclose(pfo); pfo = 0; }}
    printf("3 ok\\n");
    return 0;
}}
"""
    out = run_c(root, tmpdir, "t3_verdict", c_src)
    assert "3 ok" in out
    PR = load_profile_read(root)
    for path, sum_tok, ver_tok in (
        (p_a, "SUMMARY CUSA08519 ver 01.32 FOUND", "VERDICT CUSA08519 ver 01.32 CONFIRMED_VZ"),
        (p_b, "SUMMARY CUSA00207 ver 01.00 NONE: 0 velocity candidates in 3 complete game scans",
         "VERDICT CUSA00207 ver 01.00 ZERO_CAND_3SCANS"),
        (p_c, "SUMMARY CUSA05571 ver 01.04 NONE: every decode of every candidate failed",
         "VERDICT CUSA05571 ver 01.04 GIVE_UP"),
        (p_d, "SUMMARY CUSA13323 ver 02.19 PAIRS_DONE: kept 5/5",
         "VERDICT CUSA13323 ver 02.19 PAIRS_DONE"),
    ):
        pr = PR.parse(path)
        assert pr["end"] is None, "test must simulate abrupt PS-button exit without END record"
        texts = [t for _, t in pr["text"]]
        assert any(sum_tok in t for t in texts), f"missing {sum_tok!r} in {texts}"
        assert any(ver_tok in t for t in texts), f"missing {ver_tok!r} in {texts}"


# ----------------------------------------------------------------------------------------------------------
# 4. tools/profile_read.py DCB ring overwrite fix + wave3 CUSA00411 profile replay
# ----------------------------------------------------------------------------------------------------------
def _build_dcb_words(rt_addr: int, draws: int, min_dwords: int) -> bytes:
    """Build valid PM4 words binding a 1920x1080 16_16 FLOAT CB0 at rt_addr and issuing `draws` DRAW_INDEX_AUTO."""
    w: list[int] = []
    # Pad first with a big Type-3 NOP so the draws live past the 64 KB mark when min_dwords > 16384!
    if min_dwords > 64:
        pad_n = min_dwords - 64
        w.append(0xC0001000 | ((pad_n - 1) << 16))
        w.extend([0] * pad_n)
    # SET_CONTEXT_REG CB_COLOR0_BASE (reg 0x318 -> off 0x318) .. CB_COLOR0_VIEW..ATTRIB..DCC_BASE (15 regs)
    cb = [0] * 15
    cb[0] = (rt_addr >> 8) & 0xFFFFFFFF          # BASE
    cb[1] = ((1920 // 8 - 1) & 0x3FFF)           # PITCH
    cb[2] = ((1920 * 1088 // 64 - 1) & 0x3FFFFF) # SLICE
    cb[3] = 0                                    # VIEW
    cb[4] = (5 << 2) | (7 << 8)                  # INFO: fmt=5 (16_16), num=7 (FLOAT)
    cb[5] = 14                                   # ATTRIB: tile=14
    w.append(0xC0006900 | (15 << 16))
    w.append(0x00000318)
    w.extend(cb)
    # SET_CONTEXT_REGCB_TARGET_MASK (0x08E) + CB_SHADER_MASK (0x08F)
    w.extend([0xC0026900, 0x0000008E, 0x0000000F, 0x0000000F])
    # PA_SC_AA_CONFIG (0x2F8) = 0
    w.extend([0xC0016900, 0x000002F8, 0x00000000])
    # PA_SC_VPORT_SCISSOR_0_TL / BR (0x094): 0,0 .. 1920,1080
    w.extend([0xC0026900, 0x00000094, 0x00000000, (1080 << 16) | 1920])
    for _ in range(draws):
        w.extend([0xC0012D00, 3, 0x00000002])    # DRAW_INDEX_AUTO (3 verts)
    return struct.pack(f"<{len(w)}I", *w)


def _pack_prof_rec(rtype: int, payload: bytes) -> bytes:
    pad = (4 - (len(payload) & 3)) & 3
    return struct.pack("<II", rtype, len(payload) + pad) + payload + (b"\x00" * pad)


def _find_wave3_cusa00411(root: pathlib.Path) -> pathlib.Path | None:
    env = os.environ.get("VCFG_WAVE3", "")
    cands = []
    if env:
        cands.append(pathlib.Path(env) / "profile-CUSA00411-01.38.bin")
    for base in (root, DEFAULT_ROOT, root.parent, DEFAULT_ROOT.parent):
        cands.append(base / "np11" / "speed" / "wave3" / "profile-CUSA00411-01.38.bin")
    cands.append(pathlib.Path("/home/melnikoff/vcfg-pipeline/runtime/research/np11/speed/wave3/profile-CUSA00411-01.38.bin"))
    for p in cands:
        if p.exists():
            return p
    return None


def test_4_profile_read_dcb_ring_no_overwrite(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    PR = load_profile_read(root)
    # 4a: synthetic v2 profile where call 0 (68 KB, 40 draws across 64 KB boundary) and call 1 (1 KB, 5 draws)
    # share the exact GPU ring VA 0x0884419000 (mirrors CUSA00411 call=17 53140 B + call=55 1044 B).
    ring_va = 0x0884419000
    rt_va = 0x0882000000
    dcb0 = _build_dcb_words(rt_va, draws=40, min_dwords=17000)   # > 68 KB, crosses 0x0884420000!
    dcb1 = _build_dcb_words(rt_va, draws=5, min_dwords=200)      # ~1 KB at the same ring_va!

    buf = bytearray(b"VCFGPRF2")
    buf += _pack_prof_rec(1, struct.pack("<Q", 1000) + b"OPEN profile v2 title CUSA00411 ver 01.38")
    sub = struct.pack("<IIII", 0, 10, 2, 0)
    sub += struct.pack("<QIHH", ring_va, len(dcb0), 0, 0)
    sub += struct.pack("<QIHH", ring_va, len(dcb1), 1, 0)
    buf += _pack_prof_rec(2, sub)
    for call_idx, dcb in ((0, dcb0), (1, dcb1)):
        ch = struct.pack("<QIIIHHI", ring_va, 0, 10, 0, call_idx, 0, len(dcb) // 4) + dcb + struct.pack("<I", 0)
        buf += _pack_prof_rec(3, ch)

    syn_path = tmpdir / "syn_ring.bin"
    syn_path.write_bytes(bytes(buf))
    pr_syn = PR.parse(syn_path)
    syn_rbin = tmpdir / "syn_replay.bin"
    PR.replay_file(pr_syn, 0, syn_rbin)
    assert syn_rbin.stat().st_size >= len(dcb0) + len(dcb1), (
        f"replay_file overwrote shared GPU ring VA ({syn_rbin.stat().st_size} < {len(dcb0) + len(dcb1)})"
    )
    out_syn = PR.replay(pr_syn, 0, 0, out_dir=tmpdir / "replay_syn")
    m_syn = re.search(r"frame:\s+(\d+) calls,\s+(\d+) entries,.*?,\s+(\d+) draws,.*abort (\d+)", out_syn)
    assert m_syn, out_syn
    assert (int(m_syn.group(1)), int(m_syn.group(2)), int(m_syn.group(3)), int(m_syn.group(4))) == (2, 2, 45, 0), out_syn

    # 4b: real wave3/profile-CUSA00411-01.38.bin replay check when present
    w3 = _find_wave3_cusa00411(root)
    if w3 is not None:
        pr_w3 = PR.parse(w3)
        assert hasattr(PR, "round_entries"), "profile_read.py missing round_entries()"
        ents0 = PR.round_entries(pr_w3, 0)
        lens_419 = [len(e["data"]) for e in ents0 if e["addr"] == 0x0884419000]
        assert lens_419 == [53140, 1044], f"expected both [53140, 1044] at 0x0884419000, got {lens_419}"
        out_w3 = PR.replay(pr_w3, 0, 0, out_dir=tmpdir / "replay_w3")
        m_w3 = re.search(r"frame:\s+(\d+) calls,\s+(\d+) entries,.*?,\s+(\d+) draws,.*?,\s+(\d+) dw,.*bad packets (\d+), abort (\d+)",
                         out_w3)
        assert m_w3, out_w3
        calls, entries, draws, dwords, badpkt, abort = (int(m_w3.group(i)) for i in range(1, 7))
        assert entries == 71 and draws == 3943 and dwords == 541195 and badpkt == 0 and abort == 0, out_w3


# ----------------------------------------------------------------------------------------------------------
# 5. Noise ('NET pass:' gated by g_log) + provenance (git-sha + boot nonce in trace-*, scan-*, profile-*)
# ----------------------------------------------------------------------------------------------------------
def test_5_noise_and_provenance(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    assert (root / "overlay" / "vcfg_build.h").exists(), "missing overlay/vcfg_build.h"
    trace_p = tmpdir / "trace-CUSA00411.txt"
    prof_p = tmpdir / "prof_test.bin"
    log_dir_str = str(tmpdir).replace("\\", "/")

    c_src = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SLOG_HOST 1
#define SLOG_WITH_PROF 1
#define PROF_HOST 1
#define LOG_DIR "{log_dir_str}"
#define VCFG_TRACE_VERSION "2.36"
#define VCFG_ENGINE "canvas"
#define GPU_SZ 0x20000u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)

typedef struct {{ uint64_t Size; char VersionString[32]; uint32_t Version; }} OrbisKernelSwVersion;
int32_t sceKernelGetSystemSwVersion(OrbisKernelSwVersion *v) {{ strcpy(v->VersionString, "09.00"); return 0; }}
static char g_title_id[16] = "CUSA00411";

static uint64_t sim_us = 2000000ull;
static uint64_t sceKernelGetProcessTime(void) {{ return sim_us += 500ull; }}
static uint64_t sceKernelGetDirectMemorySize(void) {{ return 0x10000000ull; }}
static void sceKernelUsleep(unsigned n) {{ sim_us += n; }}
static int sceKernelMkdir(const char *p, int m) {{ (void)p; (void)m; return 0; }}

#include "vcfg_trace.h"
#include "profile.h"
#include "scanlog.c"
#include "profile.c"

void prof_host_mid(void) {{}}
uint64_t slog_now(void) {{ return sim_us; }}
int slog_host_flag(char *b, int cap) {{ (void)b; (void)cap; return -1; }}
static char scan_buf[16384];
static size_t scan_len = 0;
int slog_host_open(const char *path, const char *old) {{ (void)path; (void)old; scan_len = 0; scan_buf[0] = 0; return 4; }}
int slog_host_write(int fd, const char *s, size_t n) {{
    (void)fd;
    if (scan_len + n + 1 < sizeof(scan_buf)) {{ memcpy(scan_buf + scan_len, s, n); scan_len += n; scan_buf[scan_len] = 0; }}
    return (int)n;
}}
uint64_t prof_now(void) {{ return sim_us; }}
int prof_flag_read(char *b, int cap) {{ (void)b; (void)cap; return -1; }}
static FILE *pfo = 0;
int prof_open_file(const char *path, const char *old) {{
    (void)path; (void)old;
    pfo = fopen("{str(prof_p).replace(chr(92), '/')}", "wb");
    return pfo ? 5 : -1;
}}
int prof_write(int fd, const void *p, size_t n) {{ (void)fd; return (int)fwrite(p, 1, n, pfo); }}
void prof_close(int fd) {{ (void)fd; if (pfo) fclose(pfo); pfo = 0; }}

static int g_log = 0;
#define CV_HAVE_G_LOG 1
static char cv_logs[32768];
static size_t cv_logn = 0;
static void lg(const char *fmt, ...) {{
    char b[512]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof(b), fmt, ap); va_end(ap);
    size_t k = strlen(b);
    if (cv_logn + k + 1 < sizeof(cv_logs)) {{ memcpy(cv_logs + cv_logn, b, k); cv_logn += k; cv_logs[cv_logn] = 0; }}
}}

static int gv_zfg_on(void) {{ return 0; }}
static int gv_zfg_target(uint32_t t[8], uint64_t *a, uint32_t *b, int *r, uint32_t *g) {{ (void)t;(void)a;(void)b;(void)r;(void)g; return 0; }}
static void gv_zfg_invalid(uint32_t gen) {{}}
static void gv_zfg_stale(uint32_t gen, int on) {{ (void)gen; (void)on; }}
static void gv_zfg_good(void) {{}}
static int gv_mvfg_on(void) {{ return 0; }}
static int gv_mvfg_target(uint32_t t[8], uint64_t *a, uint32_t *b, uint32_t *g, float *s) {{ (void)t;(void)a;(void)b;(void)g;(void)s; return 0; }}
static void gv_mvfg_invalid(void) {{}}
static void gv_mvfg_good(void) {{}}
static int gv_mvfg_seeded(void) {{ return 0; }}
static uint32_t g_t_dfmt = 10u, g_hud_packed = 0x00007f1au, g_bw = 1920, g_bh = 1080, g_gpu_sz = GPU_SZ;
static int g_t_is_neo = 0, g_t6_bit_override = -1, g_is_neo = 0, g_mem_hibernating = 0, g_canvas_mode = 1, g_inject_on = 8;
{canvas_macros(root)}
static int g_ngame = 2, g_runtime_2buf = 0, g_mbase = 15, g_dm_no_flex = 0;
static uint32_t g_flip_ring_hist[8], g_flip_ring_cnt = 0;
static uint64_t g_buf[16];
static size_t g_pre_size = 0xa00000u, g_pre_work_sz = CV_POOL_BYTES;
static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];
static uint8_t *g_gpu = gpu, *g_work = work;
static void *g_pre_work = work;
static void *alloc_dm_range(long a, long b, size_t n, size_t al, int t, long *ph) {{
    (void)a; (void)b; (void)al; (void)t; *ph = 1; return n == sizeof(ctl) ? ctl : 0;
}}
static void free_dm_block(void **p, long *a, size_t *b, const char *tag) {{ (void)tag; *p = 0; *a = 0; *b = 0; }}
static size_t cv_pool_need(void);
static int32_t insert_wait_flip_done(uint32_t *p, unsigned n, int32_t h, uint32_t idx) {{
    (void)n; (void)h; (void)idx; p[0] = PKT3(0x10, 6, 0); for (unsigned i = 1; i < 7; i++) p[i] = 0; return 0;
}}
#include "canvas_live.h"
static size_t cv_pool_need(void) {{ return CV_POOL_BYTES; }}

static void run_window(uint32_t *seq_io, uint32_t *tail) {{
    uint32_t *d = 0;
    uint64_t b = 0x123400000ull, mid = 0x125000000ull;
    for (uint32_t i = 0; i < CV_WINDOW; i++) {{
        uint32_t seq = (*seq_io)++;
        uint32_t slot = seq % 4u;
        sim_us += 16000ull;
        ASSERT(canvas_build(&d, b, mid, 1920, 8, slot, seq, 33333, 1, 1, 15, tail) > 0);
        ASSERT(cv_label != 0);
        *cv_label = seq;
        *(volatile float *)(g_work + CV_O(RESET)) = 0.f;
        uint64_t *st = (uint64_t *)(ctl + slot * CV_SLOT_BYTES + CV_STAMPS);
        uint64_t g0 = (uint64_t)seq * 100000ull;
        for (uint32_t k = 0; k < CV_COUNT + 2u; k++) st[k] = g0 + (uint64_t)k * 100ull;
        canvas_harvest();
    }}
}}

int main(void) {{
    /* 5a: NET pass suppressed under g_log == 0, emitted under g_log == 1 (pass ticks still zeroed) */
    uint32_t tail[64] = {{ PKT3(0x10, 63, 0) }}, seq = 1;
    g_log = 0; cv_logn = 0; cv_logs[0] = 0;
    run_window(&seq, tail);
    ASSERT(strstr(cv_logs, "PASSES ms:") != 0);
    ASSERT(strstr(cv_logs, "NET pass:") == 0);
    ASSERT(cv_pass_ticks[0] == 0);

    g_log = 1; cv_logn = 0; cv_logs[0] = 0;
    run_window(&seq, tail);
    ASSERT(strstr(cv_logs, "PASSES ms:") != 0);
    ASSERT(strstr(cv_logs, "NET pass:") != 0);

    /* 5b: git-sha + matching boot nonce in line 1 of trace-*, line 1 of scan-*, and OPEN profile */
    vcfg_trace("hello\\n");
    vcfg_trace_flush();

    slog_put("GVP scan 1: ok");
    slog_io_tick("CUSA00411", "01.38", sim_us);
    prof_io_tick("CUSA00411", "01.38", sim_us);
    prof_flush_now();
    if (pfo) {{ fclose(pfo); pfo = 0; }}

    printf("SCAN1:%s", scan_buf);
    return 0;
}}
"""
    out = run_c(root, tmpdir, "t5_prov", c_src, extra_defs=["-DVCFG_GIT_SHA=abc1234"])
    scan_line1 = out[out.index("SCAN1:") + 6:].splitlines()[0]
    trace_line1 = trace_p.read_text(encoding="utf-8").splitlines()[0]
    PR = load_profile_read(root)
    pr = PR.parse(prof_p)
    prof_open = pr["text"][0][1]

    m_tr = re.search(r"\bgit[= ]abc1234 boot[= ]([0-9a-f]{8})\b", trace_line1)
    m_sc = re.search(r"\bgit[= ]abc1234 boot[= ]([0-9a-f]{8})\b", scan_line1)
    m_pr = re.search(r"\bgit[= ]abc1234 boot[= ]([0-9a-f]{8})\b", prof_open)
    assert m_tr and m_sc and m_pr, (trace_line1, scan_line1, prof_open)
    assert m_tr.group(1) == m_sc.group(1) == m_pr.group(1) and m_tr.group(1) != "00000000"


TESTS = {
    1: ("ladder exits (native_60fps + safe_refuse) & 60->30 seen", test_1_ladder_exits_and_60to30),
    2: ("MV_GATE >2s idle reason diagnostic (scan-* + profile)", test_2_mv_gate_idle_reason),
    3: ("early VERDICT checkpoints (a..d) + immediate profile flush", test_3_early_verdict_checkpoints),
    4: ("profile_read.py DCB entry-indexed replay (ring VA reuse + CUSA00411)", test_4_profile_read_dcb_ring_no_overwrite),
    5: ("NET pass under g_log + git-sha & boot nonce provenance", test_5_noise_and_provenance),
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=pathlib.Path, default=DEFAULT_ROOT)
    ap.add_argument("--only", type=int, choices=sorted(TESTS))
    args = ap.parse_args()
    root = args.root.resolve()
    t0 = time.monotonic()
    ids = [args.only] if args.only else sorted(TESTS)
    with tempfile.TemporaryDirectory(prefix="vcfg_logfix_") as td:
        tmpdir = pathlib.Path(td)
        for k in ids:
            label, fn = TESTS[k]
            s0 = time.monotonic()
            fn(root, tmpdir)
            print(f"[{k}/5] PASS ({time.monotonic() - s0:.2f}s): {label}")
    print(f"test_logfix: OK ({len(ids)} checks in {time.monotonic() - t0:.2f}s)")


if __name__ == "__main__":
    main()
