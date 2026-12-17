#!/usr/bin/env python3
"""LATE60 + LATE60b regression suite (host-compiled against real C slices of main.c, netpool.h, gv.c, vnotify.c).

Verifies late canvas ladder activation on sustained 60->30 fps drop (/data/bb_probe/late60):
1. Flag gating: missing /data/bb_probe/late60, '0', 'off', or unlisted CUSA preserves byte-for-byte
   native_60fps behavior (0 extra boot STAGE lines, 0 DM bytes, logs 'late canvas start disabled').
   Empty file, '1', '*', 'on', exact CUSA09171, or regional family enables late60.
2. Sustained 60->30 transition (>= 8 s = 16 consecutive 0.5 s windows in class 30) on CUSA09171
   (fmt 0x88000000, no per-game config so g_fg_off==1 after frame 120): stops scan-only under g_io_gate,
   runs the exact frame-120 vout_fg_ctx_init -> safe_try_activate path, activates Step 3 canvas_10bit in
   a separate top-index VideoOut group (base=15), clears g_fg_off, and sets g_inject_on=8.
3. Step 2 netpool deferral (CANVAS LOWMEM -> np_auto_step2_defer -> NP_HOLD -> netpool) on both
   SubmitAndFlip and decoupled VideoOutSubmitFlip paths, plus 30->60 bounce-back during NP_HOLD.
4. Late canvas failure (CANVAS LOWMEM without pool, CANVAS HDR PQ): skips Step 4 (never writes
   classic-<CUSA>.auto, never switches to classic), returns to Step 5 native + scan-only with 0 DM bytes.
5. Guards: bb_io g_io_gate trylock exclusion, single-shot re-entrancy guard across 30->60->30 menu trips
   (zero UnregisterBuffers / second RegisterBuffers), fps_lock=60 honored, and classic boot (CUSA10249
   cv_classic_title / classic-<CUSA>.auto, g_mbuf_state==1) 100% untouched.
6. Real gv.c gv_scan_only_stop(): resets active (1) and finished (2, g_scan_done=1) scan-only states under
   g_lock and restores gv_probe_load(alloc) for both unlisted and searched titles.
7. LATE60b items 1..4 (each verified independently and failing on 7c5407a before the fix):
   - Item 1: >= 8 s continuous class-30 streak (resets on cls!=30) and !g_mem_hibernating at trigger
     AND immediately before safe_try_activate.
   - Item 2: /data/bb_probe/late60-<CUSA>.strike written before activation, removed after ~600 good FG
     frames (and on clean non-activating refusal); plugin_load disables late60 with STAGE reason if strike exists.
   - Item 3: g_late60_req consumed via __atomic_exchange_n and race-safe under concurrent gnm + vout flip threads.
   - Item 4: late refusal after Step 2 netpool in real safe_refuse does NOT write netpool-<CUSA>.nopool
     while g_late60_active is set (normal frame-120 refusal still writes .nopool).
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def load_cfg(root: pathlib.Path) -> tuple[pathlib.Path | None, bool]:
    cand = root / "config.json"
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
          extra_defs: list[str] | None = None) -> str:
    llvm, use_win = load_cfg(root)
    extra_defs = extra_defs or []
    inc_dirs = [root / "classic" / "source", root / "overlay"]
    src_p = tmpdir / f"{name}.c"
    src_p.write_text(c_src, encoding="utf-8")
    incs: list[str] = []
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
        libs = ["-lm", "-lpthread"] if not sys.platform.startswith("win") else ["-lm"]
        subprocess.run([host_cc(), *flags, "-O1", "-fno-builtin", "-w", *extra_defs, *incs,
                        str(src_p), *libs, "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-4000:] + "\n" + r.stderr[-4000:] + "\n")
        raise AssertionError(f"{name} failed with exit {r.returncode}")
    return r.stdout


def between(src: str, a: str, b: str) -> str:
    s = src.find(a)
    assert s >= 0, f"missing start marker: {a!r}"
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


def build_common_harness(root: pathlib.Path) -> tuple[str, dict[str, bool]]:
    main_c = (root / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    cv_h = (root / "classic" / "source" / "canvas_live.h").read_text(encoding="utf-8")
    np_h = (root / "classic" / "source" / "netpool.h").read_text(encoding="utf-8")

    ladder_vars = between(main_c, "#define S14_KEEP", "#ifndef LADDER_CALL")
    safe_refuse_fn = between(main_c, "static void safe_refuse(const char *why)",
                             "static size_t safe_surface_stride(void)")
    np_strike_slice = between(np_h, "static void np_strike_path(",
                              "// plugin_load, before the canvas / classic choice:")
    np_step2_slice = between(main_c, "#ifdef VCFG_NETPOOL\nstatic int np_pool_present(void)",
                             "static void ladder_record_cv_shortfall(")
    safe_slice = between(main_c, "static void ladder_record_cv_shortfall(",
                         "static uint64_t g_pace_next = 0;")
    cfg_reload_fn = extract_fn(main_c, r"^static void cfg_reload_from_disk\(int force\)\n\{")
    tick_60 = between(main_c, "// 1.4: Auto-detect 60 fps games during warmup",
                      "        g_fps_win_t = now;")
    ladder_part = between(main_c, "#define AUTO_CANVAS_FILE ",
                          "// Shared FG context initializer")
    vout_fn = extract_fn(main_c, r"^static void vout_fg_ctx_init\(uint32_t handle, int from_vout\)\n\{")
    late60_fn = extract_fn(main_c, r"^static void late60_flip_step\(uint32_t handle, int from_vout\)\n\{")
    gnm_hook_slice = between(main_c, "#ifdef VCFG_NETPOOL\n    // netpool: the frame-120 set-up",
                             "    if (on_sub_hibernation_gate(g_flips))")
    vout_hook_slice = between(main_c, "    if (((vf == INJECT_AFTER_FLIPS",
                              "    if (on_sub_hibernation_gate(vf + g_flips))")
    io_gate_enter = between(main_c, "        g_cc_io_wakes++;\n        busy = 0;\n",
                            "        if (g_lgq_r != g_lgq_w)")
    boot_late60 = between(main_c, "        if (m == 8 && !g_bench_enabled && !g_canvas_mode)",
                          "        if (g_canvas_mode) {")
    cv_decide_slice = between(cv_h, "#define CV_10BIT_FILE ", "/* end canvas_10bit */")

    io_fn = extract_fn(main_c, r"^static void \*io_thread\(void \*arg\)\n\{")
    assert "__atomic_store_n(&g_io_gate, 0u, __ATOMIC_RELEASE);" in io_fn, "io_thread missing g_io_gate release"
    # 7c5407a: the profile HEADER flags list must record the late60 flag file. The list moved from io_thread into
    # prof_state_line (the profile's HEADER / STATE line, called from the io thread) - check it there.
    state_fn = extract_fn(main_c, r"^static size_t prof_state_line\(char \*h, size_t cap, const char \*kind\)\n\{")
    assert '"late60"' in state_fn, 'profile HEADER flags list (prof_state_line) missing "late60"'

    has_fg_note = "static void late60_note_good_fg_frame(" in main_c
    fg_note_fn = (extract_fn(main_c, r"^static void late60_note_good_fg_frame\(void\)\n\{")
                  if has_fg_note else "static void late60_note_good_fg_frame(void) {}\n")

    gnm_second = between(main_c, "                if (second_flip) {",
                         "                if (!pace_pre) {")
    vout_second = between(main_c, "                if (second_flip) {\n                    if (hold_mid_us > 0)",
                          "                if (!pace_pre) {\n                    if (g_cfg.fps_lock == 20) pace_hz(20);")
    has_gnm_fg_call = "late60_note_good_fg_frame();" in gnm_second
    has_vout_fg_call = "late60_note_good_fg_frame();" in vout_second
    has_atomic_req = "__atomic_exchange_n(&g_late60_req," in late60_fn

    meta = {
        "has_fg_note": has_fg_note,
        "has_gnm_fg_call": has_gnm_fg_call,
        "has_vout_fg_call": has_vout_fg_call,
        "has_atomic_req": has_atomic_req,
    }

    c_prefix = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#ifndef _WIN32
#include <pthread.h>
#include <sched.h>
#endif
#include "title_families.h"
#include "pace_policy.h"
#include "canvas_plan.h"
#define VN_HOST 1
static int g_vn_flag_mode = 0;
static uint64_t g_sim_now = 1000000ull;
static uint64_t vn_now(void) {{ return g_sim_now; }}
static int vn_host_flag(char *b, int cap) {{ (void)b; (void)cap; return g_vn_flag_mode; }}
static void vn_host_send(const char *m) {{ (void)m; }}
#include "vnotify.c"

#define VCFG_NETPOOL 1
#define NP_DIR "/data/bb_probe"
#define LOG_DIR "/data/bb_probe"
#define INJECT_AFTER_FLIPS 120u
#define VOV_NBUF 2u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)
#define GVL_ON 1u
#define GPU_SZ      0x70000u
#define GPU_SZ_BASE 0x50000u
#define WORK_SZ_8   0x1200000u
#define CV_POOL_BYTES      0x2080000u
#define CV_CTL_BYTES       0x10000u
#define CV_LIMIT           0x3200000u
#define CV_LITE_FLEX_BYTES 0x700000u
#define CV_LITE_FLEX_MARGIN 0x1000000u
#define CV_LITE_POOL_RING  0x11C0000u
#define CV_LITE_POOL_HIST  0x19C0000u
#define CV_720_SURFACE     0x384000u
#define CV_CODE_OFFSET     0x1FA0000u
#define CV_HISTORY_OFFSET  0x17A0000u
#define CV_NP_SCRATCH      1u
#define CV_NP_HISTORY      2u

#define ASSERT(c) do {{ if (!(c)) {{ fprintf(stderr, "ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)

typedef struct {{ uint32_t width, height, pitchInPixel, tilingMode, format; }} VoAttr;
typedef struct {{
    int framegen, mode, preset, sharpness, upscale, hud_protect, game_vectors, fps_lock, overlay,
        menu_opacity, below30, shallow_queue, shave_mode, reg_mode, present_copy, pace_order, vout_path, audio_fix;
}} fg_config_t;

/* Thread-safe virtual FS for host tests */
typedef struct {{ char path[128]; char data[512]; int used; }} vfile_t;
static vfile_t g_vfs[32];
static volatile uint32_t g_vfs_lock = 0;
static int g_memo_writes = 0;

static void vfs_acq(void) {{ while (__atomic_exchange_n(&g_vfs_lock, 1u, __ATOMIC_ACQUIRE)) {{}} }}
static void vfs_rel(void) {{ __atomic_store_n(&g_vfs_lock, 0u, __ATOMIC_RELEASE); }}

static void vfs_clear(void) {{ vfs_acq(); memset(g_vfs, 0, sizeof(g_vfs)); g_memo_writes = 0; vfs_rel(); }}
static void vfs_set_unlocked(const char *path, const char *data) {{
    for (int i = 0; i < 32; i++) {{
        if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) {{
            snprintf(g_vfs[i].data, sizeof(g_vfs[i].data), "%s", data ? data : "");
            return;
        }}
    }}
    for (int i = 0; i < 32; i++) {{
        if (!g_vfs[i].used) {{
            g_vfs[i].used = 1;
            snprintf(g_vfs[i].path, sizeof(g_vfs[i].path), "%s", path);
            snprintf(g_vfs[i].data, sizeof(g_vfs[i].data), "%s", data ? data : "");
            return;
        }}
    }}
    ASSERT(0 && "vfs full");
}}
static void vfs_set(const char *path, const char *data) {{ vfs_acq(); vfs_set_unlocked(path, data); vfs_rel(); }}
static void vfs_del(const char *path) {{
    vfs_acq();
    for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) g_vfs[i].used = 0;
    vfs_rel();
}}
static vfile_t *vfs_find(const char *path) {{
    vfs_acq();
    vfile_t *r = NULL;
    for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, path) == 0) {{ r = &g_vfs[i]; break; }}
    vfs_rel();
    return r;
}}

static int g_fail_strike_open = 0;
static int g_fail_strike_write = 0;

static int sceKernelOpen(const char *p, int flags, int mode) {{
    (void)mode;
    if (g_fail_strike_open && (flags & 0x200 /*O_CREAT*/) && strstr(p, "late60-") && strstr(p, ".strike"))
        return -13;
    vfs_acq();
    vfile_t *f = NULL;
    for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, p) == 0) {{ f = &g_vfs[i]; break; }}
    if (flags & 0x200 /*O_CREAT*/) {{
        if (strstr(p, "classic-") && strstr(p, ".auto")) g_memo_writes++;
        vfs_set_unlocked(p, "");
        for (int i = 0; i < 32; i++) if (g_vfs[i].used && strcmp(g_vfs[i].path, p) == 0) {{ f = &g_vfs[i]; break; }}
    }}
    int ret = f ? (int)(f - g_vfs) + 10 : -1;
    vfs_rel();
    return ret;
}}
static long sceKernelRead(int fd, void *buf, size_t cap) {{
    vfs_acq();
    if (fd < 10 || fd >= 42 || !g_vfs[fd - 10].used) {{ vfs_rel(); return -1; }}
    size_t n = strlen(g_vfs[fd - 10].data);
    if (n > cap) n = cap;
    memcpy(buf, g_vfs[fd - 10].data, n);
    vfs_rel();
    return (long)n;
}}
static long sceKernelWrite(int fd, const void *buf, size_t n) {{
    vfs_acq();
    if (fd < 10 || fd >= 42 || !g_vfs[fd - 10].used) {{ vfs_rel(); return -1; }}
    if (g_fail_strike_write == 1 && strstr(g_vfs[fd - 10].path, "late60-") && strstr(g_vfs[fd - 10].path, ".strike")) {{
        vfs_rel();
        return -28;
    }}
    if (g_fail_strike_write == 2 && strstr(g_vfs[fd - 10].path, "late60-") && strstr(g_vfs[fd - 10].path, ".strike") && n > 2u) {{
        vfs_rel();
        return 2L;
    }}
    size_t k = n < sizeof(g_vfs[fd - 10].data) - 1u ? n : sizeof(g_vfs[fd - 10].data) - 1u;
    memcpy(g_vfs[fd - 10].data, buf, k);
    g_vfs[fd - 10].data[k] = 0;
    vfs_rel();
    return (long)k;
}}
static int sceKernelClose(int fd) {{ (void)fd; return 0; }}
static int sceKernelUnlink(const char *p) {{ vfs_del(p); return 0; }}
static int g_real_usleep = 0;
static int g_count_io_gate_spin = 0;
static int g_flip_gate_acqs = 0;
static volatile uint32_t *g_io_gate_ptr = NULL;
static void sceKernelUsleep(unsigned us) {{
    if (g_count_io_gate_spin && g_io_gate_ptr) {{
        g_flip_gate_acqs++;
        __atomic_store_n(g_io_gate_ptr, 0u, __ATOMIC_RELEASE);
    }}
    if (g_real_usleep) usleep(us);
    else __atomic_add_fetch(&g_sim_now, (uint64_t)us, __ATOMIC_RELAXED);
}}
static uint64_t sceKernelGetProcessTime(void) {{ return __atomic_load_n(&g_sim_now, __ATOMIC_RELAXED); }}
#define LATE60_NOW_US() sceKernelGetProcessTime()

/* Redirect fopen(LOG_DIR "/inject", "r") to not read host filesystem; optional hook simulates libc heap alloc */
static void (*g_test_lib_alloc_cb)(void) = NULL;
static FILE *late60_fopen(const char *p, const char *m) {{
    (void)p; (void)m;
    if (g_test_lib_alloc_cb) g_test_lib_alloc_cb();
    return NULL;
}}
#define fopen late60_fopen

/* Simulated memory + VideoOut state */
static size_t g_sim_dm_total = 0x140000000ull;
static size_t g_sim_dm_free  = 0x010000000ull;
static size_t g_sim_flex_free = 0x04000000ull;
static size_t g_sim_dm_used = 0, g_sim_flex_used = 0;
static int g_fail_mbuf_alloc = 0;
static uint8_t g_arena[0x4000000];
static size_t g_arena_off = 0;

static size_t sceKernelGetDirectMemorySize(void) {{ return g_sim_dm_total; }}
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *out) {{ *out = g_sim_flex_free; return 0; }}
static int sceKernelIsNeoMode(void) {{ return 0; }}
static size_t dm_avail(size_t align) {{
    (void)align;
    return g_sim_dm_free > g_sim_dm_used ? (g_sim_dm_free - g_sim_dm_used) : 0u;
}}

static char g_logbuf[65536];
static size_t g_logn = 0;
static int g_stage_lines = 0;
static volatile uint32_t g_log_lock = 0;
static void lg(const char *fmt, ...) {{
    char b[512]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof(b), fmt, ap); va_end(ap);
    size_t k = strlen(b);
    while (__atomic_exchange_n(&g_log_lock, 1u, __ATOMIC_ACQUIRE)) {{}}
    if (g_logn + k + 1 < sizeof(g_logbuf)) {{ memcpy(g_logbuf + g_logn, b, k); g_logn += k; g_logbuf[g_logn] = 0; }}
    __atomic_store_n(&g_log_lock, 0u, __ATOMIC_RELEASE);
}}
static void np_logf(const char *fmt, ...) {{
    char b[512]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof(b), fmt, ap); va_end(ap);
    lg("%s\\n", b);
}}
#define STAGE(fmt, ...) do {{ __atomic_add_fetch(&g_stage_lines, 1, __ATOMIC_RELAXED); lg("STAGE: " fmt "\\n", ##__VA_ARGS__); }} while (0)

{cv_decide_slice}

/* Engine globals matching main.c */
static fg_config_t g_cfg, g_menu_edit;
static char g_title_id[16] = "CUSA09171";
static char g_inert_reason[80] = "";
static int g_inject_on = 8, g_canvas_mode = 1, g_fg_off = 0, g_detected_60fps = 0, g_bench_enabled = 0;
static int g_safe = 1, g_safe_done = 0, g_safe_never = 0, g_safe_early = 0, g_safe_active = 0;
static int g_adapt_early_crashes = 0, g_known_game = 0, g_menu_open = 0, g_dbg_hooks = 0;
static int g_mbuf_state = 0, g_ngame = 3, g_nbuf = 3, g_game_idx_hi = 3, g_work_garlic = 1, g_runtime_2buf = 0;
static int g_is_neo = 0, g_vout_fg_inited = 0, g_fmt_supported = 1, g_game_flip_rate = 0;
static uint32_t g_flips = 0, g_vo_submit_flips = 0;
static uint32_t g_t_is_neo = 0, g_t_dfmt = 10u, g_bw = 1920u, g_bh = 1080u, g_pitch = 1920u;
static int32_t g_tile_override = -1, g_tile_sweep = 0;
static uint64_t g_buf[16];
static int g_mbase = 0, g_nmid = 0, g_pcopy_avail = 0, g_pcopy_k = 1;
static int32_t g_ext_attr_slot = -1;
static int g_ext_nm = 0;
static void *g_ext_va[8];
static VoAttr g_attr = {{ 1920u, 1080u, 1920u, 0u, 0x80000000u }}, g_ext_attr;
static uint32_t g_osd_real_fps_x10 = 0, g_last_disk_hash = 0, g_dbg_alloc_fail = 0, g_dbg_allocs = 0;
static uint32_t g_avail_reserve_n = 0, g_cv_boot_reserve_n = 0;
static int g_mem_tight = 0, g_shave_n = 0, g_cv_reserve_off = 0, g_dm_no_flex = 0;
static int g_cv_lite = 0, g_cv_720 = 0;
static uint32_t g_cv_np = 0;
static uint64_t g_cv_np_base[4];
static int g_np_work = 0, g_np_deferred = 0;
static uint64_t g_np_hold_t0 = 0;
static int g_np_hold_over = 0;
static int g_opt_phase = 0, g_opt_early = 0, g_opt_marker = 0;
static int g_opt_notex = 0, g_opt_notpg = 0, g_opt_noanc = 0, g_opt_notp = 0, g_opt_nomf = 0, g_opt_nofgk = 0;
static void *g_dump_mem = 0;
static uint32_t g_dump_req = 0, g_dump_frame = 0;
static uint32_t g_gv_letters_base = 0;
static volatile int g_mem_hibernating = 0;

typedef struct {{ volatile int st; int on, forced; size_t size; char title[16]; uint64_t base; }} np_state_t;
enum {{ NP_OFF = 0, NP_WAIT = 1, NP_READY = 2, NP_FAIL = 3 }};
static np_state_t g_np;

{ladder_vars}

static void *g_dump_buf = 0, *g_pre_mem = 0, *g_pre_work = 0, *g_gpu = 0, *g_pre_gpu = 0, *g_pbuf = 0;
static void *cv_ctl = 0, *g_cv_flex = 0, *g_cv_hist = 0;
static long g_dump_phys = -1, g_pre_mem_phys = -1, g_pre_work_phys = -1, g_gpu_phys = -1, g_pre_gpu_phys = -1;
static long g_pbuf_phys = -1, cv_ctl_phys = -1, g_cv_hist_phys = -1;
static size_t g_dump_sz = 0, g_pre_size = 0, g_pre_work_sz = 0, g_gpu_sz = 0, g_pbuf_sz = 0, g_cv_hist_sz = 0;

static int g_sim_scan_only = 0, g_sim_scan_stops = 0, g_sim_stop_saw_gate = 0, g_sim_vout_saw_gate = 0;
static int g_sim_vout_inits = 0, g_flush_sleep_us = 0, g_reg_saw_strike = 0, g_safe_state_writes = 0;
static int g_sim_io_starts = 0, g_sim_gv_starts = 0, g_sim_mon_starts = 0, g_sim_gv_armed = 0;
static int g_reg_calls = 0, g_unreg_calls = 0, g_last_reg_base = -1, g_last_reg_nm = 0, g_np_starts = 0;

static void *sim_bump(size_t sz) {{
    size_t al = (sz + 0xFFFu) & ~(size_t)0xFFFu;
    size_t off = __atomic_fetch_add(&g_arena_off, al, __ATOMIC_RELAXED);
    if (off + al > sizeof(g_arena)) {{ __atomic_store_n(&g_arena_off, al, __ATOMIC_RELAXED); off = 0; }}
    return g_arena + off;
}}
static void *alloc_dm_range(long s, long e, size_t len, size_t align, int type, long *phys_out) {{
    (void)s; (void)e; (void)align; (void)type;
    if (dm_avail(align) < len) return NULL;
    g_sim_dm_used += len;
    if (phys_out) *phys_out = (long)(0x10000000ull + g_sim_dm_used);
    return sim_bump(len);
}}
static void *alloc_mbufs(size_t need) {{
    if (g_fail_mbuf_alloc) return NULL;
    return alloc_dm_range(0, (long)g_sim_dm_total, need, 0x200000u, 3, &g_pre_mem_phys);
}}
static void *alloc_flex_gpu(size_t len, size_t align) {{
    (void)align;
    if (g_sim_flex_free - g_sim_flex_used < len) return NULL;
    g_sim_flex_used += len;
    return sim_bump(len);
}}
static void *alloc_work_early(size_t wsz, int type) {{
    return alloc_dm_range(0, (long)g_sim_dm_total, wsz, 0x10000u, type, &g_pre_work_phys);
}}
static void *alloc_gv_dm(size_t len, size_t align, int type) {{
    long ph = -1;
    return alloc_dm_range(0, (long)g_sim_dm_total, len, align, type, &ph);
}}
static void free_dm_block(void **va, long *ph, size_t *sz, const char *tag) {{
    (void)tag;
    if (*va && *sz) {{
        if (*ph >= 0) {{ if (g_sim_dm_used >= *sz) g_sim_dm_used -= *sz; }}
        else {{ if (g_sim_flex_used >= *sz) g_sim_flex_used -= *sz; }}
    }}
    *va = NULL; *ph = -1; *sz = 0;
}}
static void release_early_dump(void) {{ free_dm_block(&g_dump_buf, &g_dump_phys, &g_dump_sz, "dump"); }}
static void release_early_mem(void) {{ free_dm_block(&g_pre_mem, &g_pre_mem_phys, &g_pre_size, "mem"); }}
static void release_early_work(void) {{
    if (g_np_work) {{ g_pre_work = NULL; g_pre_work_sz = 0; g_pre_work_phys = -1; g_np_work = 0; return; }}
    free_dm_block(&g_pre_work, &g_pre_work_phys, &g_pre_work_sz, "work");
}}
static void release_early_gpu(void) {{
    if (g_pre_gpu) free_dm_block(&g_pre_gpu, &g_pre_gpu_phys, &g_gpu_sz, "pre_gpu");
    if (g_gpu) free_dm_block(&g_gpu, &g_gpu_phys, &g_gpu_sz, "gpu");
}}
static void release_pbuf(void) {{ free_dm_block(&g_pbuf, &g_pbuf_phys, &g_pbuf_sz, "pbuf"); }}
static void shrink_early_mem_to_ex(size_t keep, int why) {{ (void)keep; (void)why; }}
static size_t total_shaved_bytes(void) {{ return 0; }}
static void canvas_lite_drop(void) {{
    if (g_cv_flex) {{
        if (g_sim_flex_used >= CV_LITE_FLEX_BYTES) g_sim_flex_used -= CV_LITE_FLEX_BYTES;
        g_cv_flex = NULL;
    }}
    g_cv_lite = 0;
}}
static void canvas_np_drop(void) {{ g_cv_np = 0; }}
static void canvas_work_free(const char *tag) {{ release_early_work(); (void)tag; }}
static int canvas_ctl_alloc(void) {{
    size_t sz = CV_CTL_BYTES;
    cv_ctl = alloc_dm_range(0, (long)g_sim_dm_total, sz, 0x10000u, 3, &cv_ctl_phys);
    return cv_ctl != NULL;
}}
static void canvas_close(void) {{
    if (cv_ctl) {{ size_t sz = CV_CTL_BYTES; free_dm_block(&cv_ctl, &cv_ctl_phys, &sz, "ctl"); }}
    g_cv_np = 0;
}}
static int canvas_ring_listed(void) {{ return 0; }}
static int canvas_720_flag(void) {{ return 0; }}
static int canvas_pcl_flag(void) {{ return 0; }}
static size_t safe_surface_stride(void) {{ return 0x7F8000u; }}
static size_t cv_pool_need(void) {{
    if (g_cv_lite == 1) return CV_LITE_POOL_RING;
    if (g_cv_lite == 2) return CV_LITE_POOL_HIST;
    return CV_POOL_BYTES;
}}
static int canvas_dm_fits(size_t one, size_t pool) {{
    size_t scan = (one + 0x1FFFFFu) & ~(size_t)0x1FFFFFu;
    size_t need = scan + pool + CV_CTL_BYTES + (g_sim_gv_armed ? GPU_SZ : GPU_SZ_BASE) + 0x400000u;
    return dm_avail(0x200000u) >= need;
}}
static int canvas_lite_choose(size_t one, int force_pcl) {{
    (void)force_pcl;
    if (g_sim_flex_free - g_sim_flex_used < CV_LITE_FLEX_BYTES + CV_LITE_FLEX_MARGIN) return 0;
    return canvas_dm_fits(one, CV_LITE_POOL_HIST) ? 2 : 0;
}}
static int canvas_np_choose(size_t one) {{
    (void)one;
    if (g_np.st != NP_READY || g_np.size < 0x2000000u) return 0;
    size_t scan = 0x800000u;
    if (dm_avail(0x200000u) < scan + CV_CTL_BYTES + GPU_SZ_BASE + 0x400000u) return 0;
    g_cv_np = CV_NP_SCRATCH | CV_NP_HISTORY;
    g_cv_np_base[0] = g_np.base;
    return 1;
}}
static void canvas_np_report(size_t one, int nm) {{ (void)one; (void)nm; }}

{np_strike_slice}

static void np_start(void) {{
    g_np_starts++;
    if (g_test_lib_alloc_cb) g_test_lib_alloc_cb();   /* simulate scePthreadCreate stack alloc inside libkernel */
    if (g_np.st == NP_OFF) g_np.st = NP_WAIT;
}}
#define NP_HOLD_US 3000000ull
static int NP_HOLD(void) {{
    if (!g_np.on) return 0;
    if (g_np.st == NP_READY || g_np.st == NP_FAIL || g_np_hold_over) return 0;
    if (!g_np_hold_t0) g_np_hold_t0 = g_sim_now;
    if (g_sim_now - g_np_hold_t0 >= NP_HOLD_US) {{ g_np_hold_over = 1; return 0; }}
    return 1;
}}

static int gv_armed(void) {{ return g_sim_gv_armed; }}
static int gv_scan_only_on(void) {{ return g_sim_scan_only == 1; }}
static void gv_scan_only_start(void) {{ if (!g_sim_scan_only) g_sim_scan_only = 1; }}
static void gv_scan_only_stop(void *(*alloc)(size_t, size_t, int)) {{
    (void)alloc;
    g_sim_stop_saw_gate = (__atomic_load_n(&g_io_gate, __ATOMIC_ACQUIRE) == 1u);
    __atomic_add_fetch(&g_sim_scan_stops, 1, __ATOMIC_RELAXED);
    g_sim_scan_only = 0;
}}
static void gv_set_letters(uint32_t l) {{ (void)l; }}
static void gv_set_display(const uint64_t *b, int n, uint32_t w, uint32_t h) {{ (void)b; (void)n; (void)w; (void)h; }}
static void gv_start(int on) {{ if (on) g_sim_gv_starts++; }}
static void io_start(void) {{ g_sim_io_starts++; }}
static void mon_start(void) {{ g_sim_mon_starts++; io_start(); }}
#define LADDER_IO_START() io_start()
#define LADDER_CALL(x) x

static int mbufs_ready(uint32_t h) {{ (void)h; return g_mbuf_state == 1; }}
static int fg_res_supported(uint32_t w, uint32_t h) {{ return w == 1920u && h == 1080u; }}
static int cusa10249_audio_fix(void) {{ return strcmp(g_title_id, "CUSA10249") == 0; }}
static int is_cusa06782(void) {{ return strcmp(g_title_id, "CUSA06782") == 0; }}
static void on_register_buffers_2buf(int ng, size_t one) {{ (void)ng; (void)one; }}
static int safe_one_group(uint32_t h, void *const *ext, int nm, int base, int32_t *slot) {{
    (void)h; (void)ext; (void)nm; (void)base; (void)slot; return 0;
}}
static int32_t sim_RegisterBuffers(int32_t h, int32_t start, void *const *addrs, int32_t num, const VoAttr *attr) {{
    (void)h; (void)addrs; (void)attr;
    if (g_test_lib_alloc_cb) g_test_lib_alloc_cb();
    char sp[96];
    snprintf(sp, sizeof(sp), LOG_DIR "/late60-%s.strike", g_title_id);
    g_reg_saw_strike = (vfs_find(sp) != NULL);
    __atomic_add_fetch(&g_reg_calls, 1, __ATOMIC_RELAXED);
    g_last_reg_base = start;
    g_last_reg_nm = num;
    return 1;
}}
static int32_t sceVideoOutUnregisterBuffers(int32_t h, int32_t idx) {{ (void)h; (void)idx; g_unreg_calls++; return 0; }}
static int32_t sim_SetFlipRate(int32_t h, int32_t rate) {{ (void)h; (void)rate; return 0; }}
#define HOOK_CONTINUE(fn, type, ...) sim_##fn(__VA_ARGS__)
#define sim_sceVideoOutRegisterBuffers sim_RegisterBuffers
#define sim_sceVideoOutSetFlipRate sim_SetFlipRate

static int read_mode_raw(void) {{ return 8; }}
static void flush_map_run(void) {{
    __atomic_add_fetch(&g_sim_vout_inits, 1, __ATOMIC_RELAXED);
    if (__atomic_load_n(&g_late60_active, __ATOMIC_ACQUIRE))
        g_sim_vout_saw_gate = (__atomic_load_n(&g_io_gate, __ATOMIC_ACQUIRE) == 1u);
    if (g_flush_sleep_us > 0) usleep((unsigned)g_flush_sleep_us);
}}
static void crash_load_modules(void) {{ ASSERT(!g_late60_active); }}
static void crash_handlers_install(void) {{ ASSERT(!g_late60_active); }}
static void safe_marker(int st) {{ (void)st; ASSERT(!g_late60_active); }}
static void safe_state_write(int st) {{ (void)st; g_safe_state_writes++; }}
static void tile_load(void) {{}}
static void save_adapt_ini(void) {{}}

{safe_refuse_fn}

static void cfg_defaults(fg_config_t *c) {{
    memset(c, 0, sizeof(*c));
    c->framegen = (g_known_game && !g_detected_60fps) ? 1 : 0;
    c->mode = 8;
    c->sharpness = 50;
    c->hud_protect = 1;
    c->game_vectors = 1;
    c->menu_opacity = 80;
}}
static int parse_ini_file(const char *path, fg_config_t *c, uint32_t *hash_io) {{
    vfile_t *f = vfs_find(path);
    if (!f) return 0;
    if (hash_io) *hash_io ^= (uint32_t)strlen(f->data) + 17u;
    if (strstr(f->data, "framegen=0")) c->framegen = 0;
    if (strstr(f->data, "framegen=1")) c->framegen = 1;
    if (strstr(f->data, "fps_lock=60")) c->fps_lock = 60;
    return 1;
}}
static int file_flags_ex(uint32_t *h) {{ (void)h; return -1; }}
static void apply_adapt_ini(fg_config_t *c, uint32_t *h) {{ (void)c; (void)h; }}
static void cfg_apply_live(const fg_config_t *c, const char *reason) {{
    (void)reason;
    g_cfg = *c;
    g_fg_off = !c->framegen;
}}

{cfg_reload_fn}
{np_step2_slice}
{safe_slice}
{ladder_part}
{vout_fn}
{late60_fn}
{fg_note_fn}

static void sim_tick_win(uint32_t n, uint32_t sm_rfps, uint32_t handle) {{
    double rfps = (double)sm_rfps / 10.0;
    g_sim_now += 500000ull;
    uint64_t now = g_sim_now, g_fps_win_t = 0;
    (void)g_fps_win_t;
    {{
{tick_60}
        g_fps_win_t = now;
    }}
}}

static void sim_sustained_30_wins(uint32_t *flip_io, uint32_t sm_rfps, uint32_t handle, int wins) {{
    for (int w = 0; w < wins; w++) {{
        *flip_io += 15u;
        sim_tick_win(*flip_io, sm_rfps, handle);
    }}
}}

static void sim_gnm_flip_hook(uint32_t handle) {{
#define on_sub_hibernation_gate(x) 0
{gnm_hook_slice}
    if (on_sub_hibernation_gate(g_flips)) {{}}
#undef on_sub_hibernation_gate
}}

static void sim_vout_flip_hook(uint32_t vf, int32_t handle) {{
#define on_sub_hibernation_gate(x) 0
{vout_hook_slice}
    if (on_sub_hibernation_gate(vf + g_flips)) {{}}
#undef on_sub_hibernation_gate
}}

static int sim_io_try_body(void) {{
    int busy = 0, g_lgq_r = 0, g_lgq_w = 0, g_cc_io_wakes = 0;
    (void)busy; (void)g_lgq_r; (void)g_lgq_w; (void)g_cc_io_wakes;
    for (int iter = 0; iter < 1; iter++) {{
{io_gate_enter}
        __atomic_store_n(&g_io_gate, 0u, __ATOMIC_RELEASE);
        return 1;
    }}
    return 0;
}}

static void reset_session(const char *title, uint32_t fmt, uint32_t dfmt, size_t dm_free, int classic_boot) {{
    memset(&g_vn, 0, sizeof(g_vn));
    g_vn_state = 1;
    g_fail_strike_open = 0;
    g_fail_strike_write = 0;
    g_count_io_gate_spin = 0;
    g_flip_gate_acqs = 0;
    g_io_gate_ptr = &g_io_gate;
    g_logn = 0; g_logbuf[0] = 0; g_stage_lines = 0;
    snprintf(g_title_id, sizeof(g_title_id), "%s", title);
    g_inert_reason[0] = 0;
    g_sim_dm_free = dm_free;
    g_sim_dm_used = 0;
    g_sim_flex_used = 0;
    g_fail_mbuf_alloc = 0;
    g_real_usleep = 0;
    g_flush_sleep_us = 0;
    g_mem_hibernating = 0;
    g_inject_on = 8;
    g_canvas_mode = classic_boot ? 0 : 1;
    g_fg_off = 0;
    g_detected_60fps = 0;
    g_bench_enabled = 0;
    g_safe = classic_boot ? 0 : 1;
    g_safe_done = 0; g_safe_never = 0; g_safe_early = classic_boot ? 0 : 1; g_safe_active = 0;
    g_adapt_early_crashes = 0;
    g_known_game = classic_boot ? 1 : vcfg_is_verified_family(title);
    g_menu_open = 0; g_dbg_hooks = 1;
    g_mbuf_state = classic_boot ? 1 : 0;
    g_ngame = 3; g_nbuf = classic_boot ? 6 : 3; g_game_idx_hi = 3;
    g_buf[0] = 0x100000; g_buf[1] = 0x900000; g_buf[2] = 0x1100000;
    for (int i = 3; i < 16; i++) g_buf[i] = 0;
    g_is_neo = 0; g_vout_fg_inited = 0; g_fmt_supported = 1; g_game_flip_rate = 0;
    g_flips = 0; g_vo_submit_flips = 0;
    g_t_dfmt = dfmt; g_bw = 1920u; g_bh = 1080u; g_pitch = 1920u;
    g_attr.format = fmt; g_cv_scanout_fmt = fmt; g_cv_10bit = 0;
    g_auto_canvas = auto_canvas_read_flag();
    g_auto_10bit_used = 0;
    g_ladder_canvas_boot = classic_boot ? 0 : 1;
    g_ladder_classic_boot = classic_boot ? 1 : 0;
    g_ladder_memo_boot = 0; g_ladder_wrote_memo = 0; g_ladder_memo_line[0] = 0;
    g_auto_np_tried = 0; g_auto_np_waiting = 0;
    g_ladder_notified = 0; g_ladder_inert_ik = -1;
    g_ladder_native60 = 0; g_ladder_60to30_logged = 0;
    g_late60_flag = 0; g_late60_done = 0; g_late60_req = 0; g_late60_active = 0; g_io_gate = 0;
    g_cv_lite = 0; g_cv_720 = 0; g_cv_np = 0; g_np_work = 0; g_np_deferred = 0;
    g_np_hold_t0 = 0; g_np_hold_over = 0;
    memset(&g_np, 0, sizeof(g_np));
    g_pre_mem = NULL; g_pre_work = NULL; g_gpu = NULL; g_pre_gpu = NULL; g_pbuf = NULL;
    cv_ctl = NULL; g_cv_flex = NULL; g_cv_hist = NULL;
    g_pre_size = g_pre_work_sz = g_gpu_sz = g_pbuf_sz = g_cv_hist_sz = 0;
    g_sim_scan_only = 0; g_sim_scan_stops = 0; g_sim_stop_saw_gate = 0; g_sim_vout_saw_gate = 0;
    g_sim_vout_inits = 0; g_reg_saw_strike = 0; g_safe_state_writes = 0;
    g_sim_io_starts = 0; g_sim_gv_starts = 0; g_sim_mon_starts = 0; g_sim_gv_armed = 0;
    g_reg_calls = 0; g_unreg_calls = 0; g_last_reg_base = -1; g_last_reg_nm = 0; g_np_starts = 0;
    g_last_disk_hash = 0;
    cfg_defaults(&g_cfg);

    /* Clear any previous static rate_class / low_fps_wins from earlier sessions */
    sim_tick_win(50, 600u, 1u);
    g_detected_60fps = 0;
    g_inert_reason[0] = 0;
    g_logn = 0; g_logbuf[0] = 0; g_stage_lines = 0;

    /* Execute real plugin_load late60 flag read snippet */
    int m = 8, has_memo = 0;
    (void)has_memo;
    int stages_before = g_stage_lines;
    {{
{boot_late60}
    }}
    if (!vfs_find(LATE60_FILE) && !classic_boot) {{
        ASSERT(g_stage_lines == stages_before);   /* 0 extra STAGE lines when flag file is absent */
    }}
}}
"""
    return c_prefix, meta


def test_0_symbols_present(root: pathlib.Path) -> None:
    main_c = (root / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    gv_h = (root / "classic" / "source" / "gv.h").read_text(encoding="utf-8")
    gv_c = (root / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    for sym in ("LATE60_FILE", "late60_decide", "late60_read_flag", "late60_flip_step",
                "g_late60_flag", "g_late60_done", "g_late60_req", "g_late60_active", "g_io_gate",
                "g_late60_in_own", "g_late60_wait_logged"):
        assert sym in main_c, f"main.c missing late60 symbol: {sym}"
    assert "Detour_sceKernelMapFlexibleMemory" not in main_c, "main.c must not install new MapFlexibleMemory detour hook"
    assert "Detour_sceKernelMapNamedFlexibleMemory" not in main_c, "main.c must not install new MapNamedFlexibleMemory detour hook"
    assert "gv_scan_only_stop" in gv_h, "gv.h missing gv_scan_only_stop declaration"
    assert "void gv_scan_only_stop(" in gv_c, "gv.c missing gv_scan_only_stop implementation"


def test_1_late60_ladder_and_guards(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    c_prefix, _ = build_common_harness(root)
    c_src = c_prefix + """
int main(void) {
    /* 1. Flag token parser (late60_decide) */
    ASSERT(late60_decide(NULL, "CUSA09171") == 0);
    ASSERT(late60_decide("", "CUSA09171") == 1);
    ASSERT(late60_decide("   # comment only\\n  ; second comment\\n", "CUSA09171") == 1);
    ASSERT(late60_decide("0\\n", "CUSA09171") == 0);
    ASSERT(late60_decide("off\\n", "CUSA09171") == 0);
    ASSERT(late60_decide("OFF # disabled\\n", "CUSA09171") == 0);
    ASSERT(late60_decide("1\\n", "CUSA09171") == 1);
    ASSERT(late60_decide("*\\n", "CUSA09171") == 1);
    ASSERT(late60_decide("on\\n", "CUSA09171") == 1);
    ASSERT(late60_decide("CUSA00411 CUSA10249\\n", "CUSA09171") == 0);
    ASSERT(late60_decide("CUSA00411, CUSA09171\\n", "CUSA09171") == 1);
    ASSERT(late60_decide("CUSA08532\\n", "CUSA08519") == 1);   /* regional family match */

    /* 2. Default (no /data/bb_probe/late60): 60->30 stays native_60fps byte-for-byte */
    vfs_clear();
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    ASSERT(g_late60_flag == 0);
    g_flips = 100; sim_tick_win(100, 599u, 1u);
    ASSERT(g_detected_60fps == 1);
    g_flips = 120; sim_gnm_flip_hook(1u);
    ASSERT(g_inject_on == 0 && g_ladder_native60 == 1 && g_sim_scan_only == 1 && g_sim_dm_used == 0);
    sim_sustained_30_wins(&g_flips, 327u, 1u, 16);
    sim_gnm_flip_hook(1u);
    ASSERT(g_inject_on == 0 && g_reg_calls == 0 && g_sim_scan_stops == 0 && g_sim_dm_used == 0);
    ASSERT(strstr(g_logbuf, "late canvas start disabled") != NULL);

    /* 3. CUSA09171 with /data/bb_probe/late60: 59.9 fps menu -> dip ignored -> >=8s 32.7 fps -> Step 3 canvas_10bit */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    ASSERT(g_late60_flag == 1);
    g_flips = 100; sim_tick_win(100, 599u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    ASSERT(g_inject_on == 0 && g_fg_off == 1 && g_cfg.framegen == 0 && g_ladder_native60 == 1);
    /* Simulate scan-only having ALREADY finished 2 scans in the menu (g_scan_only == 2) */
    g_sim_scan_only = 2;

    /* Transient 1-window dip to 32.7 fps then back to 59.9 fps: must NOT fire */
    g_flips = 160; sim_tick_win(160, 327u, 1u); sim_gnm_flip_hook(1u);
    ASSERT(g_late60_req == 0 && g_late60_done == 0 && g_inject_on == 0);
    g_flips = 220; sim_tick_win(220, 599u, 1u); sim_gnm_flip_hook(1u);
    ASSERT(g_late60_req == 0 && g_late60_done == 0);

    /* Sustained 16-window (>=8.0 s) drop to 32.7 fps -> fires late canvas ladder! */
    sim_sustained_30_wins(&g_flips, 327u, 1u, 16);
    ASSERT(g_late60_req == 1 && g_late60_done == 1);
    sim_gnm_flip_hook(1u);
    ASSERT(g_late60_req == 0 && g_late60_active == 0);
    ASSERT(g_sim_scan_stops == 1 && g_sim_stop_saw_gate == 1 && g_sim_vout_saw_gate == 1);
    ASSERT(g_sim_scan_only == 0);
    ASSERT(g_inject_on == 8 && g_safe_active == 1 && g_mbuf_state == 1);
    ASSERT(g_cfg.framegen == 1 && g_fg_off == 0 && g_detected_60fps == 0);
    ASSERT(g_reg_calls == 1 && g_last_reg_base == 15 && g_last_reg_nm == 1 && g_unreg_calls == 0);
    ASSERT(strstr(g_logbuf, "starting late canvas ladder") != NULL);
    ASSERT(strstr(g_logbuf, "LADDER step 3 (canvas_10bit)") != NULL);

    /* Re-entrancy & 30 -> 60 -> 30 menu round-trip: never unregisters or re-runs ladder */
    g_flips += 30; sim_tick_win(g_flips, 599u, 1u); sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 327u, 1u, 16);
    sim_gnm_flip_hook(1u);
    ASSERT(g_reg_calls == 1 && g_unreg_calls == 0 && g_sim_scan_stops == 1 && g_inject_on == 8 && g_mbuf_state == 1);

    /* 4. Step 2 auto netpool deferral on decoupled VideoOutSubmitFlip path */
    vfs_clear();
    vfs_set(LATE60_FILE, "*\\n");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x01800000ull /* 24 MB DM: fits 8MB display+ctl+gpu with pool, not full 32MB pool */, 0);
    g_flips = 0;
    g_vo_submit_flips = 100; sim_tick_win(100, 600u, 1u);
    g_vo_submit_flips = 120; sim_vout_flip_hook(120, 1);
    ASSERT(g_inject_on == 0 && g_vout_fg_inited == 1 && g_ladder_native60 == 1);
    /* Advance clock past NP_HOLD_US to prove np_auto_step2_defer resets g_np_hold_t0 for late60 */
    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_vo_submit_flips, 300u, 1u, 16);
    sim_vout_flip_hook(g_vo_submit_flips, 1);
    /* First try saw CANVAS LOWMEM -> armed netpool and deferred */
    ASSERT(g_np.on == 1 && g_np_starts == 1 && g_np_deferred == 1 && g_late60_active == 1 && g_inject_on == 0 && g_reg_calls == 0);
    /* Next vout flip while pool still NP_WAIT: stays deferred, zero duplicate vout_fg_ctx_init calls */
    g_sim_now += 500000ull;
    g_vo_submit_flips++; sim_vout_flip_hook(g_vo_submit_flips, 1);
    ASSERT(g_np_deferred == 1 && g_late60_active == 1 && g_reg_calls == 0);
    /* Pool becomes ready -> next vout flip completes Step 2 netpool activation! */
    g_np.st = NP_READY; g_np.size = 0x2000000u; g_np.base = (uint64_t)(uintptr_t)sim_bump(0x100000u);
    g_vo_submit_flips++; sim_vout_flip_hook(g_vo_submit_flips, 1);
    ASSERT(g_np_deferred == 0 && g_late60_active == 0 && g_vout_fg_inited == 1);
    ASSERT(g_inject_on == 8 && g_cv_np != 0 && g_reg_calls == 1 && g_last_reg_base == 15);
    ASSERT(strstr(g_logbuf, "LADDER step 2 (netpool)") != NULL);

    /* 5. 30 -> 60 bounce-back during NP_HOLD deferral refuses 60FPS NATIVE without writing classic-.auto */
    vfs_clear();
    vfs_set(LATE60_FILE, "1");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    ASSERT(g_late60_active == 1 && g_np_deferred == 1);
    /* Bounce back to 60 fps while waiting on NP_HOLD */
    g_flips += 30; sim_tick_win(g_flips, 600u, 1u);
    ASSERT(g_detected_60fps == 1);
    g_np.st = NP_READY; g_np.size = 0x2000000u; g_np.base = (uint64_t)(uintptr_t)sim_bump(0x100000u);
    sim_gnm_flip_hook(1u);
    ASSERT(g_late60_active == 0 && g_inject_on == 0 && g_reg_calls == 0 && g_memo_writes == 0);
    ASSERT(g_sim_scan_only == 1 && g_sim_dm_used == 0);

    /* 6. Late canvas failure (CANVAS LOWMEM without pool & CANVAS HDR PQ): NO classic-.auto, Step 5 scan-only */
    vfs_clear();
    vfs_set(LATE60_FILE, "");   /* empty file = enabled for all */
    reset_session("CUSA09171", 0x80000000u, 10u, 0x00400000ull /* 4 MB DM, no pool */, 0);
    g_sim_flex_free = 0;         /* lite also impossible */
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    ASSERT(g_inject_on == 0 && g_reg_calls == 0 && g_memo_writes == 0 && g_ladder_wrote_memo == 0);
    ASSERT(vfs_find(LOG_DIR "/classic-CUSA09171.auto") == NULL);
    ASSERT(g_sim_scan_only == 1 && g_sim_dm_used == 0 && g_sim_flex_used == 0);
    ASSERT(strstr(g_logbuf, "LADDER step 5 (scan_only)") != NULL);
    {
        char nm[160] = {0};
        g_sim_now += 4000000ull;
        /* Pop frame-120 VN_LADDER_NATIVE_60 first, then verify VN_LADDER_SCAN_ONLY carries shortfall MB */
        ASSERT(vn_io_tick(g_sim_now, nm, sizeof(nm)) == 1);
        g_sim_now += 4000000ull;
        ASSERT(vn_io_tick(g_sim_now, nm, sizeof(nm)) == 1);
        ASSERT(strstr(nm, "VCFG: мало памяти (-") != NULL);
    }
    g_sim_flex_free = 0x04000000ull;

    /* Same for HDR PQ (0x88740000) late failure: no classic-.auto */
    vfs_clear();
    vfs_set(LATE60_FILE, "1");
    reset_session("CUSA09171", 0x88740000u, 9u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    ASSERT(g_inject_on == 0 && g_memo_writes == 0 && vfs_find(LOG_DIR "/classic-CUSA09171.nopool") == NULL);
    ASSERT(vfs_find(LOG_DIR "/classic-CUSA09171.auto") == NULL);
    ASSERT(strstr(g_logbuf, "LADDER step 5 (scan_only)") != NULL);

    /* 7. fps_lock=60 honored & classic boot (CUSA10249, g_mbuf_state==1) 100% untouched */
    vfs_clear();
    vfs_set(LATE60_FILE, "1");
    vfs_set(LOG_DIR "/config.ini", "fps_lock=60\\n");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    ASSERT(g_late60_req == 0 && g_inject_on == 0 && g_reg_calls == 0);

    /* Classic boot (CUSA10249 without netpool: g_ladder_classic_boot=1, g_canvas_mode=0, g_mbuf_state=1) */
    vfs_clear();
    vfs_set(LATE60_FILE, "1");
    reset_session("CUSA10249", 0x80000000u, 10u, 0x10000000ull, 1 /* classic_boot */);
    g_pre_mem = sim_bump(0x800000u); g_pre_mem_phys = 0x20000000L; g_pre_size = 0x800000u; g_sim_dm_used = 0x800000u;
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    ASSERT(g_inject_on == 8 && g_mbuf_state == 1 && g_pre_mem != NULL && g_sim_scan_only == 0);
    g_flips = 160; sim_tick_win(160, 300u, 1u); sim_gnm_flip_hook(1u);
    g_flips = 200; sim_tick_win(200, 300u, 1u); sim_gnm_flip_hook(1u);
    ASSERT(g_late60_req == 0 && g_late60_done == 0 && g_reg_calls == 0 && g_unreg_calls == 0);
    ASSERT(g_detected_60fps == 0 && g_fg_off == 0 && g_sim_gv_starts >= 1 && g_pre_mem != NULL);

    /* 8. bb_io g_io_gate trylock exclusion */
    __atomic_store_n(&g_io_gate, 1u, __ATOMIC_RELEASE);
    ASSERT(sim_io_try_body() == 0);   /* io_thread skipped tick while late60 holds gate */
    ASSERT(__atomic_load_n(&g_io_gate, __ATOMIC_ACQUIRE) == 1u);
    __atomic_store_n(&g_io_gate, 0u, __ATOMIC_RELEASE);
    ASSERT(sim_io_try_body() == 1);   /* io_thread runs normally once gate is released */
    ASSERT(__atomic_load_n(&g_io_gate, __ATOMIC_ACQUIRE) == 0u);

    printf("SUITE1_OK\\n");
    return 0;
}
"""
    out = run_c(root, tmpdir, "test_late60_suite1", c_src)
    assert "SUITE1_OK" in out


def test_2_gv_scan_only_stop_real_gvc(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    gv_dir = tmpdir / "bb_probe"
    (gv_dir / "profiles").mkdir(parents=True, exist_ok=True)
    gv_c = (root / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
    gv_mod = gv_c.replace('#include <Common.h>', '// host test')
    gv_mod = gv_mod.replace('#define GV_DIR      "/data/bb_probe"',
                            f'#define GV_DIR      "{gv_dir.as_posix()}"')
    gv_p = tmpdir / "gv_late60_host.inc"
    gv_p.write_text(gv_mod, encoding="utf-8")

    c_src = f"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>

#define ASSERT(c) do {{ if (!(c)) {{ fprintf(stderr, "ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)

typedef struct {{ void *unk01; void *unk02; uint64_t offset; int32_t prot; int32_t unk04; unsigned isFlexibleMemory : 1; unsigned isDirectMemory : 1; unsigned isStack : 1; unsigned isPooledMemory : 1; unsigned isCommitted : 1; char name[32]; }} OrbisKernelVirtualQueryInfo;
typedef struct {{ uint32_t mode; }} OrbisKernelStat;
struct proc_info {{ char titleid[16]; char version[8]; }};

static uint64_t g_now_us = 1000000ull;
static char g_cur_title[16] = "CUSA09171";
static size_t g_alloc_bytes = 0;

static int sys_sdk_proc_info(struct proc_info *pi) {{
    memset(pi, 0, sizeof(*pi));
    snprintf(pi->titleid, sizeof(pi->titleid), "%s", g_cur_title);
    snprintf(pi->version, sizeof(pi->version), "01.00");
    return 0;
}}
static uint64_t sceKernelGetProcessTime(void) {{ return g_now_us; }}
static int sceKernelIsNeoMode(void) {{ return 0; }}
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *out) {{ *out = 0x4000000u; return 0; }}
static int sceKernelMapFlexibleMemory(void **addr, size_t len, int prot, int flags) {{
    (void)prot; (void)flags;
    *addr = calloc(1, len);
    return *addr ? 0 : -1;
}}
static int sceKernelMunmap(void *addr, size_t len) {{ (void)len; free(addr); return 0; }}
static long sceKernelWrite(int fd, const void *b, size_t n) {{ (void)fd; (void)b; return (long)n; }}
static int sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {{
    (void)flags; (void)infoSize;
    uintptr_t a = (uintptr_t)addr;
    if (a < 0x100000u) return -1;
    memset(info, 0, sizeof(*info));
    info->unk01 = (void *)(a & ~(uintptr_t)0xFFFu);
    info->unk02 = (void *)((a & ~(uintptr_t)0xFFFu) + 0x100000u);
    info->unk04 = 0x13;
    info->isCommitted = 1;
    return 0;
}}
static int sceKernelQueryMemoryProtection(void *addr, void **start, void **end, int32_t *prot) {{
    uintptr_t a = (uintptr_t)addr;
    if (a < 0x100000u) return -1;
    *start = (void *)(a & ~(uintptr_t)0xFFFu);
    *end = (void *)((a & ~(uintptr_t)0xFFFu) + 0x100000u);
    *prot = 0x13;
    return 0;
}}
static int sceKernelOpen(const char *p, int flags, int mode) {{
    (void)flags; (void)mode;
    if (strstr(p, "param.sfo")) return -1;
    return open(p, O_RDONLY);
}}
static long sceKernelRead(int fd, void *b, size_t n) {{ return (long)read(fd, b, n); }}
static int sceKernelClose(int fd) {{ return close(fd); }}
static int sceKernelUnlink(const char *p) {{ remove(p); return 0; }}
static int sceKernelMkdir(const char *p, int m) {{ (void)p; (void)m; return 0; }}
static int sceKernelStat(const char *p, OrbisKernelStat *st) {{
    FILE *f = fopen(p, "rb");
    if (!f) return -1;
    fclose(f);
    if (st) st->mode = 1;
    return 0;
}}
static int sceSystemServiceGetAppIdOfBigApp(void) {{ return 1; }}
static int sceApplicationGetAppPackageInfoForCoredump(int app, char *tid, size_t tsz, char *ver, size_t vsz, void *u) {{
    (void)app; (void)u;
    snprintf(tid, tsz, "%s", g_cur_title);
    snprintf(ver, vsz, "01.00");
    return 0;
}}
static void klog(const char *fmt, ...) {{ (void)fmt; }}
void lg(const char *fmt, ...) {{ (void)fmt; }}
void vn_event(uint32_t k, uint32_t a, uint32_t b) {{ (void)k; (void)a; (void)b; }}
void vn_event_s(uint32_t k, const char *s) {{ (void)k; (void)s; }}
void slog_printf(const char *fmt, ...) {{ (void)fmt; }}
int  slog_enabled(void) {{ return 0; }}
volatile int g_gv_cal_winner = -1, g_gv_cal_locked = 0;

#include "pm4scan.c"
#include "gvcal.c"
#include "gvwide.c"
#define PROF_HOST 1
#include "profile.c"
#include "profile_pairs.c"
void prof_host_mid(void) {{}}
uint64_t prof_now(void) {{ return g_now_us; }}
int prof_flag_read(char *b, int cap) {{ (void)b; (void)cap; return -1; }}
int prof_open_file(const char *path, const char *old) {{ (void)path; (void)old; return -1; }}
int prof_write(int fd, const void *p, size_t n) {{ (void)fd; (void)p; return (int)n; }}
void prof_close(int fd) {{ (void)fd; }}

static void *host_gv_alloc(size_t len, size_t align, int type) {{
    (void)align; (void)type;
    g_alloc_bytes += len;
    void *p = calloc(1, len);
    return p;
}}

#define prof_write gv_prof_write_ini
#include "{gv_p.as_posix()}"

int main(void) {{
    uint64_t disp[3] = {{ 0x20000000ull, 0x20800000ull, 0x21000000ull }};
    gv_set_display(disp, 3, 1920, 1080);

    /* Case A: Unlisted title runs scan-only to completion (g_scan_only == 2, g_scan_done == 1), then stops */
    gv_scan_only_start();
    ASSERT(gv_scan_only_on() == 1 && gv_armed() == 1 && g_alloc_bytes == 0);
    g_scan_only = 2;
    g_scan_done = 1;
    g_sum_said = 2;
    g_live = 0;
    g_mvc_n = 2;
    g_sum_n = 2;

    gv_scan_only_stop(host_gv_alloc);
    ASSERT(g_scan_only == 0 && gv_scan_only_on() == 0);
    ASSERT(g_scan_done == 0 && g_sum_said == 0 && g_mvc_n == 0 && g_sum_n == 0);
    ASSERT(g_started == 0 && g_live == 0);
    ASSERT(gv_armed() == 0);   /* unlisted title -> GPU_SZ_BASE, not GPU_SZ */
    ASSERT(g_alloc_bytes == 0);

    /* Case B: Title listed in gv_scan (CUSA09171) stops scan-only and arms live canvas MV/Z search */
    {{
        FILE *f = fopen(GV_DIR "/gv_scan", "wb");
        ASSERT(f != NULL);
        fputs("*\\n", f);
        fclose(f);
    }}
    gv_scan_only_start();
    g_scan_only = 2;
    g_scan_done = 1;
    g_sum_said = 2;
    g_live = 0;

    gv_scan_only_stop(host_gv_alloc);
    ASSERT(g_scan_only == 0 && g_scan_done == 0 && g_sum_said == 0);
    ASSERT(gv_armed() == 1 && gv_mvfg_on() == 1 && gv_zfg_on() == 1);
    ASSERT(g_gv_alloc == host_gv_alloc && g_alloc_bytes == 0);

    /* Start live probe + set shaders as vout_fg_ctx_init + gpu_init do */
    static uint8_t fake_gpu[0x80000];
    gv_start(1);
    gv_set_shaders(fake_gpu, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    ASSERT(g_started == 1 && g_live == 1);

    printf("SUITE2_OK\\n");
    return 0;
}}
"""
    out = run_c(root, tmpdir, "test_late60_suite2", c_src)
    assert "SUITE2_OK" in out


def test_3_late60b_items_1_to_4(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    c_prefix, meta = build_common_harness(root)
    has_fg_calls = 1 if (meta["has_fg_note"] and meta["has_gnm_fg_call"] and meta["has_vout_fg_call"]) else 0
    has_atomic_req = 1 if meta["has_atomic_req"] else 0

    c_src = c_prefix + f"""
#define CHECK_ITEM(cond, item_id, msg) do {{ \\
    if (!(cond)) {{ \\
        fprintf(stderr, "FAIL [LATE60b-%d] line %d: %s\\n", (item_id), __LINE__, (msg)); \\
        return 0; \\
    }} \\
}} while (0)

/* Item 1: >= 8 s continuous class-30 (16 x 0.5 s windows; cls!=30 resets) + !g_mem_hibernating at trigger & before safe_try_activate */
static int check_item1_memory_8s_and_hibernation(void) {{
    /* 1a: < 8 s (2..15 windows = 1.0..7.5 s) and loading stalls (cls==0) must NOT trigger late60 */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 599u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_inject_on == 0 && g_ladder_native60 == 1, 1, "expected native_60fps at frame 120");

    /* 15 consecutive 0.5 s windows (7.5 s) in cls=30: still MUST NOT trigger! */
    for (int w = 1; w <= 15; w++) {{
        g_flips += 15u;
        sim_tick_win(g_flips, 327u, 1u);
        sim_gnm_flip_hook(1u);
        CHECK_ITEM(g_late60_req == 0 && g_late60_done == 0 && g_inject_on == 0 && g_reg_calls == 0,
                   1, "triggered before 8 s (< 16 windows in class 30)");
    }}

    /* A loading stall at 8.0 fps (cls == 0) breaks continuity and resets the 8 s streak! */
    g_flips += 4u;
    sim_tick_win(g_flips, 80u /* 8.0 fps -> cls == 0 */, 1u);
    sim_gnm_flip_hook(1u);
    for (int w = 1; w <= 15; w++) {{
        g_flips += 15u;
        sim_tick_win(g_flips, 327u, 1u);
        sim_gnm_flip_hook(1u);
        CHECK_ITEM(g_late60_req == 0 && g_late60_done == 0 && g_inject_on == 0,
                   1, "cls==0 loading stall failed to reset continuous 8 s streak");
    }}
    /* 16th consecutive cls==30 window (>= 8.0 s uninterrupted) triggers! */
    g_flips += 15u;
    sim_tick_win(g_flips, 327u, 1u);
    CHECK_ITEM(g_late60_req == 1 && g_late60_done == 1, 1, "failed to trigger at 16th consecutive cls==30 window (8.0 s)");
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_inject_on == 8 && g_reg_calls == 1, 1, "expected Step 3 canvas activation after 8 s");

    /* 1b: g_mem_hibernating == 1 at trigger moment holds off launch until hibernation clears */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    __atomic_store_n(&g_mem_hibernating, 1, __ATOMIC_RELEASE);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 20);
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_late60_req == 0 && g_late60_done == 0 && g_inject_on == 0 && g_reg_calls == 0 && g_sim_dm_used == 0,
               1, "triggered while g_mem_hibernating == 1");
    __atomic_store_n(&g_mem_hibernating, 0, __ATOMIC_RELEASE);
    g_flips += 15u; sim_tick_win(g_flips, 300u, 1u);
    CHECK_ITEM(g_late60_req == 1 && g_late60_done == 1, 1, "did not trigger after g_mem_hibernating cleared");
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_inject_on == 8 && g_reg_calls == 1, 1, "expected activation after hibernation cleared");

    /* 1c: g_mem_hibernating becomes 1 right before safe_try_activate (after g_late60_req armed) -> 0 DM bytes, refuses cleanly */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    CHECK_ITEM(g_late60_req == 1, 1, "expected g_late60_req == 1 before flip");
    __atomic_store_n(&g_mem_hibernating, 1, __ATOMIC_RELEASE);
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_inject_on == 0 && g_reg_calls == 0 && g_sim_dm_used == 0 && g_sim_scan_only == 1,
               1, "allocated DirectMemory or registered buffers when g_mem_hibernating == 1 before safe_try_activate");
    return 1;
}}

/* Item 2: /data/bb_probe/late60-<CUSA>.strike written before activation, removed after ~600 good FG frames, plugin_load disables if strike exists */
static int check_item2_strike_crash_loop_guard(void) {{
    const char *strike_p = LOG_DIR "/late60-CUSA09171.strike";

    /* 2a: Strike written BEFORE RegisterBuffers / activation and stays on disk at 0 FG frames */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 599u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 327u, 1u, 16);
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_inject_on == 8 && g_reg_calls == 1, 2, "expected late60 activation");
    CHECK_ITEM(g_reg_saw_strike == 1, 2, "late60-<CUSA>.strike was NOT written before RegisterBuffers / activation");
    CHECK_ITEM(vfs_find(strike_p) != NULL, 2, "late60-<CUSA>.strike missing right after activation");

    /* 2b: Simulate crash at FG frame 100 (before 600 good FG frames): strike remains -> next plugin_load disables late60 + STAGE reason */
    for (int f = 0; f < 100; f++) late60_note_good_fg_frame();
    CHECK_ITEM(vfs_find(strike_p) != NULL, 2, "late60-<CUSA>.strike removed too early at 100 FG frames");

    /* Relaunch WITHOUT clearing VFS: strike is present */
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    CHECK_ITEM(g_late60_flag == 0, 2, "plugin_load did NOT disable g_late60_flag when late60-<CUSA>.strike exists");
    CHECK_ITEM(strstr(g_logbuf, "STAGE:") != NULL && strstr(g_logbuf, "late60-CUSA09171.strike") != NULL,
               2, "plugin_load missing STAGE line explaining late60 strike disable reason");
    g_flips = 100; sim_tick_win(100, 599u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 327u, 1u, 20);
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_inject_on == 0 && g_reg_calls == 0, 2, "late60 activated despite late60-<CUSA>.strike");

    /* 2c: Healthy session reaches 600 good FG frames -> strike removed -> next launch enables late60 again */
    CHECK_ITEM({has_fg_calls} == 1, 2, "main.c missing late60_note_good_fg_frame() wiring on gnm_flip / vout_flip");
    vfs_del(strike_p);
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    CHECK_ITEM(g_late60_flag == 1, 2, "expected g_late60_flag == 1 after deleting strike");
    g_flips = 100; sim_tick_win(100, 599u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 327u, 1u, 16);
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(vfs_find(strike_p) != NULL, 2, "expected strike armed after activation");
    /* Hibernating frames must NOT count as good FG frames */
    __atomic_store_n(&g_mem_hibernating, 1, __ATOMIC_RELEASE);
    for (int f = 0; f < 50; f++) late60_note_good_fg_frame();
    __atomic_store_n(&g_mem_hibernating, 0, __ATOMIC_RELEASE);
    for (int f = 0; f < 599; f++) late60_note_good_fg_frame();
    CHECK_ITEM(vfs_find(strike_p) != NULL, 2, "strike removed at 599 good FG frames (expected 600)");
    late60_note_good_fg_frame();   /* 600th good FG frame */
    CHECK_ITEM(vfs_find(strike_p) == NULL, 2, "strike NOT removed after 600 good FG frames");
    reset_session("CUSA09171", 0x88000000u, 9u, 0x10000000ull, 0);
    CHECK_ITEM(g_late60_flag == 1, 2, "expected g_late60_flag == 1 on next launch after 600 good FG frames");

    /* Clean non-crash refusal (CANVAS LOWMEM) must NOT leave strike behind */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x00400000ull /* 4 MB -> CANVAS LOWMEM */, 0);
    g_sim_flex_free = 0;
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    g_sim_flex_free = 0x04000000ull;
    CHECK_ITEM(g_inject_on == 0 && vfs_find(strike_p) == NULL,
               2, "clean non-activating refusal left late60-<CUSA>.strike on disk");
    return 1;
}}

#ifndef _WIN32
static volatile int g_race_go = 0;
static volatile int g_race_ready = 0;
static void *race_gnm_worker(void *arg) {{
    (void)arg;
    __atomic_add_fetch(&g_race_ready, 1, __ATOMIC_ACQ_REL);
    while (!__atomic_load_n(&g_race_go, __ATOMIC_ACQUIRE)) {{}}
    late60_flip_step(1u, 0);
    return NULL;
}}
static void *race_vout_worker(void *arg) {{
    (void)arg;
    __atomic_add_fetch(&g_race_ready, 1, __ATOMIC_ACQ_REL);
    while (!__atomic_load_n(&g_race_go, __ATOMIC_ACQUIRE)) {{}}
    usleep(50);   /* hit late60_flip_step while gnm thread is inside flush_map_run */
    late60_flip_step(1u, 1);
    return NULL;
}}
#endif

/* Item 3: g_late60_req taken via __atomic_exchange_n + race-safe across concurrent gnm & vout flip threads */
static int check_item3_atomic_req_two_threads(void) {{
#ifndef _WIN32
    for (int iter = 0; iter < 32; iter++) {{
        vfs_clear();
        vfs_set(LATE60_FILE, "CUSA09171\\n");
        reset_session("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
        g_flips = 100; sim_tick_win(100, 600u, 1u);
        g_flips = 120; sim_gnm_flip_hook(1u);
        g_sim_vout_inits = 0;
        g_sim_scan_stops = 0;
        g_reg_calls = 0;
        g_real_usleep = 1;
        g_flush_sleep_us = 300;
        sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
        __atomic_store_n(&g_late60_done, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&g_late60_req, 1, __ATOMIC_RELEASE);

        g_race_go = 0;
        g_race_ready = 0;
        pthread_t t1, t2;
        ASSERT(pthread_create(&t1, NULL, race_gnm_worker, NULL) == 0);
        ASSERT(pthread_create(&t2, NULL, race_vout_worker, NULL) == 0);
        while (__atomic_load_n(&g_race_ready, __ATOMIC_ACQUIRE) < 2) sched_yield();
        __atomic_store_n(&g_race_go, 1, __ATOMIC_RELEASE);
        pthread_join(t1, NULL);
        pthread_join(t2, NULL);
        g_real_usleep = 0;
        g_flush_sleep_us = 0;

        CHECK_ITEM(g_sim_scan_stops == 1 && g_sim_vout_inits == 1 && g_reg_calls == 1,
                   3, "concurrent gnm + vout late60_flip_step executed activation more than once");
    }}
#endif
    CHECK_ITEM({has_atomic_req} == 1, 3, "late60_flip_step does NOT consume g_late60_req via __atomic_exchange_n");
    return 1;
}}

/* Item 4: Late refusal after Step 2 netpool in real safe_refuse must NOT write netpool-<CUSA>.nopool under g_late60_active */
static int check_item4_late_netpool_refuse_no_nopool(void) {{
    const char *nopool_p = NP_DIR "/netpool-CUSA09171.nopool";

    /* 4a: Late60 Step 2 netpool armed -> pool fails (NP_FAIL -> CANVAS LOWMEM) -> NO .nopool written */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_np.on == 1 && g_auto_np_tried == 1 && g_np_deferred == 1 && g_late60_active == 1,
               4, "expected Step 2 netpool deferral under late60");
    g_np.st = NP_FAIL;
    g_flips++; sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_late60_active == 0 && g_inject_on == 0, 4, "expected late60 refusal after NP_FAIL");
    CHECK_ITEM(vfs_find(nopool_p) == NULL, 4, "safe_refuse wrote netpool-<CUSA>.nopool during late60 NP_FAIL refusal");

    /* 4b: Late60 Step 2 netpool armed -> NP_READY, but alloc_mbufs fails (NO DISPLAY MEM) -> NO .nopool written */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    sim_gnm_flip_hook(1u);
    g_np.st = NP_READY; g_np.size = 0x2000000u; g_np.base = (uint64_t)(uintptr_t)sim_bump(0x100000u);
    g_fail_mbuf_alloc = 1;
    g_flips++; sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_late60_active == 0 && g_inject_on == 0, 4, "expected late60 refusal on NO DISPLAY MEM");
    CHECK_ITEM(vfs_find(nopool_p) == NULL, 4, "safe_refuse wrote netpool-<CUSA>.nopool during late60 NO DISPLAY MEM refusal");

    /* 4c: Normal frame-120 (g_late60_active == 0) Step 2 netpool failure STILL writes .nopool! */
    vfs_clear();
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_session("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_flips = 100; sim_tick_win(100, 300u, 1u);   /* 30 fps at frame 120 */
    g_flips = 120; sim_gnm_flip_hook(1u);
    CHECK_ITEM(g_np.on == 1 && g_auto_np_tried == 1 && g_np_deferred == 1 && g_late60_active == 0,
               4, "expected normal frame-120 Step 2 netpool deferral");
    g_np.st = NP_FAIL;
    g_flips = 121; sim_gnm_flip_hook(1u);
    CHECK_ITEM(vfs_find(nopool_p) != NULL, 4, "normal frame-120 Step 2 netpool refusal failed to write .nopool");
    return 1;
}}

int main(void) {{
    int ok1 = check_item1_memory_8s_and_hibernation();
    if (ok1) printf("PASS [LATE60b-1]\\n");
    int ok2 = check_item2_strike_crash_loop_guard();
    if (ok2) printf("PASS [LATE60b-2]\\n");
    int ok3 = check_item3_atomic_req_two_threads();
    if (ok3) printf("PASS [LATE60b-3]\\n");
    int ok4 = check_item4_late_netpool_refuse_no_nopool();
    if (ok4) printf("PASS [LATE60b-4]\\n");
    if (!(ok1 && ok2 && ok3 && ok4)) return 1;
    printf("SUITE3_OK\\n");
    return 0;
}}
"""
    out = run_c(root, tmpdir, "test_late60_suite3_late60b", c_src)
    assert "SUITE3_OK" in out


def test_4_late60c_items_1_to_3(root: pathlib.Path, tmpdir: pathlib.Path) -> None:
    main_c = (root / "classic" / "source" / "main.c").read_text(encoding="utf-8")
    hooks_h = (root / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8")
    c_prefix, _ = build_common_harness(root)

    hooks_decls = between(hooks_h, "#define SHAVE_MAX ", "// ---- Lock-free API flight ring buffer")
    alloc_hook_fn = extract_fn(hooks_h, r"^int32_t sceKernelAllocateDirectMemory_hook\(")
    main_alloc_hook_fn = extract_fn(hooks_h, r"^int32_t sceKernelAllocateMainDirectMemory_hook\(")
    valve_fn = extract_fn(hooks_h, r"^static void valve_hibernate_and_drain_gpu\(void\)\n\{")
    batch_slice = between(hooks_h, "typedef struct {\n    void *start;",
                          "static Detour Detour_sceKernelVirtualQuery;")

    has_late60c_alloc = "// ---- late60 game-allocation quiescence" in main_c
    late60c_alloc_slice = (
        between(main_c, "// ---- late60 game-allocation quiescence", '#include "debug_hooks.h"')
        if has_late60c_alloc else ""
    )

    c_src = c_prefix + f"""
/* Extra kernel / hook plumbing so real AllocateDirectMemory_hook, BatchMap_hook & FlexMap hooks compile and run */
typedef struct {{ void *StubPtr; void *FunctionPtr; void *HookPtr; }} Late60Detour;
#define Detour Late60Detour
static int g_vcfg_hook_installs = 0;
static void *vcfg_hook_install(Detour *d, uint64_t fn_ptr, void *hk, const char *name) {{
    (void)name;
    d->FunctionPtr = (void *)(uintptr_t)fn_ptr;
    d->HookPtr = hk;
    d->StubPtr = (void *)(uintptr_t)fn_ptr;
    g_vcfg_hook_installs++;
    return d->StubPtr;
}}
static void Detour_RestoreFunction(Detour *d) {{
    if (d) {{ d->HookPtr = NULL; d->StubPtr = NULL; }}
}}
static int scePthreadGetthreadid(void) {{ return 2001; }}
static int g_in_batch_tids[16];
static int tid_guard_active(volatile int *arr, int tid) {{
    for (int i = 0; i < 16; i++) if (arr[i] == tid) return 1;
    return 0;
}}
static int tid_guard_enter(volatile int *arr, int tid) {{
    for (int i = 0; i < 16; i++) if (arr[i] == 0) {{ arr[i] = tid; return i; }}
    return -1;
}}
static void tid_guard_leave(volatile int *arr, int slot) {{
    if (slot >= 0 && slot < 16) arr[slot] = 0;
}}
typedef struct {{
    void *unk01, *unk02;
    off_t offset;
    int prot, unk04, unk05;
    unsigned isFlexibleMemory : 1, isDirectMemory : 1, isStack : 1, isPooledMemory : 1, isCommitted : 1;
    char name[32];
}} OrbisKernelVirtualQueryInfo;
static int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {{
    (void)addr; (void)flags; (void)info; (void)infoSize;
    return -1;
}}
static void api_ring_push(const char *fmt, ...) {{ (void)fmt; }}

static int32_t sim_sceKernelAllocateDirectMemory(long s, long e, size_t len, size_t align, int type, long *phys) {{
    (void)s; (void)e; (void)align; (void)type;
    if (len == 0 || dm_avail(align) < len) return (int32_t)0x80020023u;
    if (phys) *phys = 0x20000000L;
    return 0;
}}
static int32_t sim_sceKernelBatchMap(void *entries, int numEntries, int *numOut, int flags) {{
    (void)entries; (void)flags;
    if (numOut) *numOut = numEntries;
    return 0;
}}
static int32_t sim_sceKernelBatchMap2(void *entries, int numEntries, int *numOut, int flags) {{
    return sim_sceKernelBatchMap(entries, numEntries, numOut, flags);
}}
static int g_fail_game_flex_map = 0;
static int32_t sim_sceKernelMapFlexibleMemory(void **addr, size_t len, int32_t prot, int flags) {{
    (void)prot; (void)flags;
    if (g_fail_game_flex_map || len == 0 || (g_sim_flex_free - g_sim_flex_used) < len) return (int32_t)0x8002000Cu;
    if (addr) *addr = (void *)(uintptr_t)0x3300000000ULL;
    return 0;
}}
static int32_t sim_sceKernelMapNamedFlexibleMemory(void **addr, size_t len, int32_t prot, int32_t flags, const char *name) {{
    (void)name;
    return sim_sceKernelMapFlexibleMemory(addr, len, prot, (int)flags);
}}
static int32_t sceKernelMapFlexibleMemory(void **addr, size_t len, int32_t prot, int flags) {{
    return sim_sceKernelMapFlexibleMemory(addr, len, prot, flags);
}}
static int32_t sceKernelMapNamedFlexibleMemory(void **addr, size_t len, int32_t prot, int32_t flags, const char *name) {{
    return sim_sceKernelMapNamedFlexibleMemory(addr, len, prot, flags, name);
}}

/* Globals/stubs referenced by real AllocateDirectMemory_hook & handle_game_batch_map */
static volatile int g_own_alloc = 0;
static int g_gpu_state = 0;
static volatile uint32_t g_mem_hibernate_count = 0;
static size_t dm_avail_range(long s, long e, size_t align, off_t *start_out) {{
    (void)s; (void)e;
    if (start_out) *start_out = 0;
    return dm_avail(align);
}}
static void claim_late_pre_mem_8mb(long s, long e) {{ (void)s; (void)e; }}
static int yield_early_dm_in_range(long s, long e, size_t a) {{ (void)s; (void)e; (void)a; return 0; }}
static int relocate_early_mem_outside(long s, long e) {{ (void)s; (void)e; return 0; }}
static void shrink_early_mem_to(size_t keep) {{ (void)keep; }}
static void a10249_log_budget(const char *t) {{ (void)t; }}
static void record_shave_entry(long p, size_t rl, size_t ol, int t) {{ (void)p; (void)rl; (void)ol; (void)t; }}
static int32_t map_shaved_flex_tail(void *w, size_t t, long c, int p, int ty, uintptr_t vs, uintptr_t ve, long ap) {{
    (void)w; (void)t; (void)c; (void)p; (void)ty; (void)vs; (void)ve; (void)ap; return -1;
}}
static int32_t map_flex_at_va(void *w, size_t l, int p) {{ (void)w; (void)l; (void)p; return -1; }}
static void record_flex_vmap_ex(void *v, size_t l, long p, int pr, int t, uintptr_t vs, uintptr_t ve, long ap) {{
    (void)v; (void)l; (void)p; (void)pr; (void)t; (void)vs; (void)ve; (void)ap;
}}
static int32_t shave_game_alloc(long s, long e, size_t len, size_t align, int type, long *phys, int bp, int dp) {{
    (void)s; (void)e; (void)len; (void)align; (void)type; (void)phys; (void)bp; (void)dp;
    return (int32_t)0x80020023u;
}}

#define g_mem_hibernating g_hooks_dup_mem_hibernating
#define g_shave_n g_hooks_dup_shave_n
#define g_mem_tight g_hooks_dup_mem_tight
#define g_cv_boot_reserve_n g_hooks_dup_cv_boot_reserve_n
#define g_avail_reserve_n g_hooks_dup_avail_reserve_n
#define g_cv_reserve_off g_hooks_dup_cv_reserve_off
#define cusa10249_audio_fix hooks_dup_cusa10249_audio_fix
#define is_cusa06782 hooks_dup_is_cusa06782
{hooks_decls}
#undef is_cusa06782
#undef cusa10249_audio_fix
#undef g_cv_reserve_off
#undef g_avail_reserve_n
#undef g_cv_boot_reserve_n
#undef g_mem_tight
#undef g_shave_n
#undef g_mem_hibernating

{late60c_alloc_slice}

{valve_fn}
static int hibernate_work_dm(long s, long e, size_t eff_align) {{
    if (!g_pre_work || g_pre_work_phys < 0) return 0;
    (void)s; (void)e; (void)eff_align;
    valve_hibernate_and_drain_gpu();
    return 1;
}}
{alloc_hook_fn}
{main_alloc_hook_fn}
{batch_slice}

static void sim_internal_lib_alloc(void) {{
    void *va = NULL;
    (void)sceKernelMapFlexibleMemory(&va, 0x4000u, 0x3, 0);
    (void)sceKernelMapNamedFlexibleMemory(&va, 0x10000u, 0x3, 0, "ScePthreadStack");
    OrbisBatchMapEntry be;
    memset(&be, 0, sizeof(be));
    be.length = 0x4000u;
    be.protection = 0x33u;
    be.operation = 3; /* simulate libkernel/libSceVideoOut internal BatchMap(MAP_FLEXIBLE) */
    int out_n = 0;
    g_batch_map_hooked = 1;
    (void)sceKernelBatchMap_hook(&be, 1, &out_n, 0);
}}

static void reset_suite4(const char *title, uint32_t fmt, uint32_t dfmt, size_t dm_free, int classic_boot) {{
    g_vcfg_hook_installs = 0;
    g_fail_game_flex_map = 0;
    g_test_lib_alloc_cb = NULL;
#if {1 if has_late60c_alloc else 0}
    g_late60_last_alloc_us = 0;
    g_late60_alloc_cnt = 0;
    g_late60_wait_logged = 0;
    g_late60_wait_checks = 0;
    g_late60_wait_t_us = 0;
    g_late60_np_hold = 0;
    g_late60_in_own = 0;
#endif
    reset_session(title, fmt, dfmt, dm_free, classic_boot);
}}

#define CHECK_C(cond, item_id, msg) do {{ \\
    if (!(cond)) {{ \\
        fprintf(stderr, "FAIL [LATE60c-%d] line %d: %s\\n", (item_id), __LINE__, (msg)); \\
        return 0; \\
    }} \\
}} while (0)

/* LATE60c Item 1: native60/scan-only holds 0 DM bytes so g_mem_hibernating is always 0;
 * existing game DM / BatchMap(op==3) hooks (AllocateDirectMemory ok/fail, AllocateMainDirectMemory,
 * BatchMap / BatchMap2 op==3 MAP_FLEXIBLE) must hold off late60 until >= 8.0 s since the last
 * game allocation, including right before safe_try_activate, with ZERO new detour hooks installed. */
static int check_late60c_item1_game_alloc_quiescence(void) {{
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    CHECK_C(g_late60_flag == 1 && g_vcfg_hook_installs == 0, 1, "expected 0 new detour hooks even when g_late60_flag == 1");
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    CHECK_C(g_inject_on == 0 && g_ladder_native60 == 1 && g_sim_scan_only == 1, 1, "expected native60/scan-only at f:120");
    CHECK_C(g_pre_mem == NULL && g_pre_work == NULL && g_mem_hibernating == 0, 1, "expected 0 plugin DM bytes in scan-only");

    /* 1a: 30 fps loading screen lasting 12.0 s (24 x 0.5 s windows > 8 s) while the game allocates
     * via DirectMemory (success + failed 0x80020023 probe), MainDirectMemory, BatchMap(op=3), and BatchMap2(op=3).
     * Note g_mem_hibernating stays 0 throughout because g_pre_mem == NULL and g_pre_work == NULL! */
    for (int w = 1; w <= 24; w++) {{
        if (w == 4) {{
            long phys = 0;
            int32_t r = sceKernelAllocateDirectMemory_hook(0, (long)g_sim_dm_total, 0x400000u, 0x200000u, 3, &phys);
            CHECK_C(r == 0 && g_mem_hibernating == 0, 1, "expected r==0 and g_mem_hibernating==0 in scan-only");
        }} else if (w == 10) {{
            /* Failed game allocation (0x80020023): exercises valve path with 0 plugin DM -> g_mem_hibernating STILL 0! */
            long phys = 0;
            int32_t r = sceKernelAllocateDirectMemory_hook(0, (long)g_sim_dm_total, 0x80000000ull, 0x200000u, 3, &phys);
            CHECK_C((uint32_t)r == 0x80020023u && g_mem_hibernating == 0, 1, "expected 0x80020023 and g_mem_hibernating==0");
        }} else if (w == 14) {{
            OrbisBatchMapEntry be;
            memset(&be, 0, sizeof(be));
            be.length = 0x10000u;
            be.protection = 0x33u;
            be.operation = 3; /* MAP_FLEXIBLE */
            int out_n = 0;
            g_batch_map_hooked = 1;
            sceKernelBatchMap_hook(&be, 1, &out_n, 0);
        }} else if (w == 18) {{
            long phys = 0;
            sceKernelAllocateMainDirectMemory_hook(0x100000u, 0x10000u, 0, &phys);
        }} else if (w == 22) {{
            OrbisBatchMapEntry be2;
            memset(&be2, 0, sizeof(be2));
            be2.length = 0x40000u;
            be2.protection = 0x33u;
            be2.operation = 3; /* MAP_FLEXIBLE via BatchMap2 */
            int out_n = 0;
            g_batch_map2_hooked = 1;
            sceKernelBatchMap2_hook(&be2, 1, &out_n, 0);
        }}
        g_flips += 15u;
        sim_tick_win(g_flips, 300u, 1u);
        sim_gnm_flip_hook(1u);
        CHECK_C(g_late60_req == 0 && g_late60_done == 0 && g_inject_on == 0 && g_reg_calls == 0,
                1, "late60 activated mid-loading (< 8 s since last game memory allocation)!");
    }}

    /* 1b: Loading allocations stopped before w=22 tick (w=22,23,24 = 3 x 0.5 s = 1.5 s elapsed at w=24).
     * Next 12 windows (1.5 s + 6.0 s = 7.5 s < 8.0 s) with PRT BatchMap(op=0) remaps MUST NOT trigger,
     * and PRT op=0 MUST NOT starve activation once 8.0 s is reached on the 13th window! */
    for (int w = 1; w <= 12; w++) {{
        OrbisBatchMapEntry prt;
        memset(&prt, 0, sizeof(prt));
        prt.length = 0x10000u;
        prt.protection = 0x33u;
        prt.operation = 0; /* MAP_DIRECT (PRT tile remap inside existing arena) */
        int out_n = 0;
        g_batch_map_hooked = 1;
        sceKernelBatchMap_hook(&prt, 1, &out_n, 0);

        g_flips += 15u;
        sim_tick_win(g_flips, 300u, 1u);
        sim_gnm_flip_hook(1u);
        CHECK_C(g_late60_req == 0 && g_late60_done == 0 && g_inject_on == 0,
                1, "late60 triggered before full 8.0 s elapsed after last game allocation");
    }}
    /* Window +13 brings elapsed time since w=22 game allocation to 16 x 0.5 s = 8.0 s -> MUST trigger & activate! */
    g_flips += 15u;
    sim_tick_win(g_flips, 300u, 1u);
    CHECK_C(g_late60_req == 1 && g_late60_done == 1, 1, "late60 failed to trigger once >= 8.0 s elapsed without game allocs");
    sim_gnm_flip_hook(1u);
    CHECK_C(g_inject_on == 8 && g_reg_calls == 1, 1, "expected canvas activation after >= 8.0 s alloc quiescence");

    /* 1c: Game allocates right BEFORE safe_try_activate (after g_late60_req = 1 was armed) -> MUST refuse with 0 DM bytes! */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    CHECK_C(g_late60_req == 1, 1, "expected g_late60_req == 1 before pre-activate alloc race");
    {{
        long phys = 0;
        sceKernelAllocateMainDirectMemory_hook(0x100000u, 0x10000u, 0, &phys);
    }}
    sim_gnm_flip_hook(1u);
    CHECK_C(g_inject_on == 0 && g_reg_calls == 0 && g_sim_dm_used == 0 && g_sim_scan_only == 1 &&
            vfs_find(LOG_DIR "/late60-CUSA09171.strike") == NULL,
            1, "safe_try_activate failed to refuse when game allocated right before activation");
    return 1;
}}

/* LATE60c Item 2: Failed strike write (fd < 0 or failed/short write) must emit STAGE 'late60 strike_write_fail'
 * and MUST NOT start late60 (0 DM bytes, 0 RegisterBuffers, stays native + scan-only). */
static int check_late60c_item2_strike_write_fail(void) {{
    /* 2a: sceKernelOpen fails (fd < 0) */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_vout_flip_hook(120u, 1u);
    CHECK_C(g_inject_on == 0 && g_vout_fg_inited == 1 && g_sim_scan_only == 1, 2, "expected vout native60/scan-only at f:120");

    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    CHECK_C(g_late60_req == 1, 2, "expected g_late60_req == 1");
    g_fail_strike_open = 1;
    g_flips++;
    sim_vout_flip_hook(g_flips, 1u);
    CHECK_C(strstr(g_logbuf, "STAGE:") != NULL && strstr(g_logbuf, "late60 strike_write_fail") != NULL,
            2, "missing STAGE line 'late60 strike_write_fail' when strike open returns fd < 0");
    CHECK_C(g_inject_on == 0 && g_reg_calls == 0 && g_sim_dm_used == 0 && g_late60_strike_armed == 0 &&
            g_vout_fg_inited == 1 && g_sim_scan_only == 1,
            2, "late60 started despite failed strike open (fd < 0)!");
    /* Subsequent vout flip must ALSO stay native + scan-only and NOT accidentally enter vout_fg_ctx_init! */
    g_flips++;
    sim_vout_flip_hook(g_flips, 1u);
    CHECK_C(g_inject_on == 0 && g_reg_calls == 0 && g_sim_dm_used == 0,
            2, "subsequent flip entered vout_fg_ctx_init after strike_write_fail");

    /* 2b: sceKernelWrite fails / short write */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    g_fail_strike_write = 1;
    g_flips++;
    sim_gnm_flip_hook(1u);
    CHECK_C(strstr(g_logbuf, "late60 strike_write_fail") != NULL,
            2, "missing STAGE line 'late60 strike_write_fail' when sceKernelWrite fails");
    CHECK_C(g_inject_on == 0 && g_reg_calls == 0 && g_sim_dm_used == 0 &&
            vfs_find(LOG_DIR "/late60-CUSA09171.strike") == NULL,
            2, "late60 started or left partial .strike file after failed sceKernelWrite");
    return 1;
}}

/* LATE60c Item 3: During netpool hold (up to 6 s), flip thread must NOT take g_io_gate on every frame;
 * take g_io_gate ONLY when g_late60_req is actually set. */
static int check_late60c_item3_no_io_gate_during_netpool_hold(void) {{
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);

    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    CHECK_C(g_late60_req == 1, 3, "expected initial g_late60_req == 1");

    /* Initial req frame: g_late60_req IS 1 -> flip thread MUST take g_io_gate once and arm Step 2 netpool hold */
    g_count_io_gate_spin = 1;
    g_flip_gate_acqs = 0;
    __atomic_store_n(&g_io_gate, 1u, __ATOMIC_RELEASE);   /* simulate io_thread holding g_io_gate */
    g_flips++;
    sim_gnm_flip_hook(1u);
    CHECK_C(g_flip_gate_acqs == 1, 3, "expected flip thread to take g_io_gate when g_late60_req == 1");
    CHECK_C(g_np.on == 1 && g_np_deferred == 1 && g_late60_active == 1 && g_late60_req == 0,
            3, "expected Step 2 netpool hold armed with g_late60_req == 0");

    /* Run 120 flip frames during netpool hold (~2.0 s < NP_HOLD_US, g_late60_req == 0):
     * flip thread MUST take g_io_gate ZERO times! */
    g_flip_gate_acqs = 0;
    for (int f = 0; f < 120; f++) {{
        __atomic_store_n(&g_io_gate, 1u, __ATOMIC_RELEASE);   /* io_thread busy polling netpool */
        g_sim_now += 16667ull;
        g_flips++;
        sim_gnm_flip_hook(1u);
    }}
    __atomic_store_n(&g_io_gate, 0u, __ATOMIC_RELEASE);
    CHECK_C(g_flip_gate_acqs == 0,
            3, "flip thread acquired g_io_gate during netpool hold frames while g_late60_req == 0!");

    /* External netpool becomes ready -> next flip finishes hold, takes g_io_gate once, and activates Step 2! */
    g_np.st = NP_READY;
    g_np.size = 0x2000000u;
    g_np.base = (uint64_t)(uintptr_t)sim_bump(0x100000u);
    __atomic_store_n(&g_io_gate, 1u, __ATOMIC_RELEASE);
    g_flips++;
    sim_gnm_flip_hook(1u);
    g_count_io_gate_spin = 0;
    CHECK_C(g_flip_gate_acqs == 1 && g_inject_on == 8 && g_cv_np != 0 && g_late60_active == 0,
            3, "failed to resume and activate Step 2 netpool after hold finished");
    return 1;
}}

static int count_substr_c(const char *hay, const char *needle) {{
    int n = 0;
    size_t k = strlen(needle);
    if (!k) return 0;
    const char *p = hay;
    while ((p = strstr(p, needle)) != NULL) {{ n++; p += k; }}
    return n;
}}

/* LATE60d BLOCK-1a: when game continuously allocates every < 8 s in 30 fps, emit STAGE
 * "late60 wait: game allocating (last N ms ago)" once at >= 16 wins and a counter every 30 s. */
static int check_late60d_block1a_wait_log(void) {{
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);

    /* Allocate every 3.0 s (every 6 windows of 0.5 s) so quiet window never reaches 8.0 s */
    for (int w = 1; w <= 15; w++) {{
        if ((w % 6) == 1) {{
            long phys = 0;
            sceKernelAllocateDirectMemory_hook(0, (long)g_sim_dm_total, 0x100000u, 0x10000u, 3, &phys);
        }}
        g_flips += 15u;
        sim_tick_win(g_flips, 300u, 1u);
    }}
    CHECK_C(count_substr_c(g_logbuf, "STAGE: late60 wait: game allocating (last ") == 0,
            4, "logged late60 wait before 16 sustained 30 fps windows");

    /* Window 16: must log initial STAGE once ("late60 wait: game allocating (last N ms ago)") */
    g_flips += 15u;
    sim_tick_win(g_flips, 300u, 1u);
    CHECK_C(count_substr_c(g_logbuf, "STAGE: late60 wait: game allocating (last ") == 1 &&
            strstr(g_logbuf, "ms ago)") != NULL,
            4, "missing initial STAGE 'late60 wait: game allocating (last N ms ago)' at window 16");

    /* Next 59 windows (+29.5 s < 30.0 s) with continuous allocations: 0 extra STAGE lines */
    for (int w = 1; w <= 59; w++) {{
        if ((w % 6) == 0) {{
            long phys = 0;
            sceKernelAllocateDirectMemory_hook(0, (long)g_sim_dm_total, 0x100000u, 0x10000u, 3, &phys);
        }}
        g_flips += 15u;
        sim_tick_win(g_flips, 300u, 1u);
    }}
    CHECK_C(count_substr_c(g_logbuf, "STAGE: late60 wait: game allocating (last ") == 1,
            4, "spammed STAGE wait lines before 30 s interval elapsed");

    /* Window +60 (+30.0 s since initial wait log): periodic 30 s counter MUST fire once */
    g_flips += 15u;
    sim_tick_win(g_flips, 300u, 1u);
    CHECK_C(count_substr_c(g_logbuf, "STAGE: late60 wait: game allocating (last ") == 2 &&
            strstr(g_logbuf, "wait_wins=61") != NULL && strstr(g_logbuf, "allocs=") != NULL,
            4, "missing 30 s periodic counter STAGE line with allocs and wait_wins");

    /* Stop game allocations -> after >= 8.0 s quiet, late60 must still activate cleanly */
    for (int w = 1; w <= 16; w++) {{
        g_flips += 15u;
        sim_tick_win(g_flips, 300u, 1u);
        sim_gnm_flip_hook(1u);
    }}
    CHECK_C(g_inject_on == 8 && g_reg_calls == 1, 4, "failed to activate once game stopped allocating after wait logs");
    return 1;
}}

/* LATE60d BLOCK-1b: internal libc/libkernel memory calls during fopen / np_start / RegisterBuffers
 * inside late60_flip_step + vout_fg_ctx_init MUST NOT self-sabotage Step 2 (< 6 s NP_HOLD < 8 s)
 * with 'GAME ALLOCATING', while real external game DM/BatchMap allocations during NP_HOLD MUST abort. */
static int check_late60d_block1b_no_self_sabotage(void) {{
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_test_lib_alloc_cb = sim_internal_lib_alloc;   /* active on every fopen, np_start, RegisterBuffers */

    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    CHECK_C(g_late60_in_own == 0 && g_late60_last_alloc_us == 0, 5, "f:120 vout_fg_ctx_init poisoned g_late60_last_alloc_us");

    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    CHECK_C(g_late60_req == 1, 5, "expected g_late60_req == 1");

    /* Pass 1: vout_fg_ctx_init calls fopen + np_auto_step2_defer -> np_start -> sim_internal_lib_alloc */
    g_flips++;
    sim_gnm_flip_hook(1u);
    CHECK_C(g_np.on == 1 && g_np_deferred == 1 && g_late60_np_hold == 1 && g_late60_in_own == 0,
            5, "expected Step 2 NP_HOLD armed with g_late60_in_own == 0");
    CHECK_C(g_late60_last_alloc_us == 0, 5, "own fopen/np_start allocations stamped g_late60_last_alloc_us!");

    /* NP_HOLD lasts only 1.0 s (< 6 s < 8 s), then pool becomes ready -> Pass 2 MUST succeed (no self-sabotage!) */
    for (int f = 0; f < 60; f++) {{
        g_sim_now += 16667ull;
        g_flips++;
        sim_gnm_flip_hook(1u);
    }}
    g_np.st = NP_READY;
    g_np.size = 0x2000000u;
    g_np.base = (uint64_t)(uintptr_t)sim_bump(0x100000u);
    g_flips++;
    sim_gnm_flip_hook(1u);
    CHECK_C(g_inject_on == 8 && g_cv_np != 0 && g_late60_in_own == 0 &&
            strstr(g_inert_reason, "GAME ALLOCATING") == NULL,
            5, "Step 2 self-sabotaged with GAME ALLOCATING after < 8 s NP_HOLD!");

    /* Converse check: if the GAME allocates DM/BatchMap DURING NP_HOLD (g_late60_in_own == 0), Pass 2 MUST refuse! */
    vfs_clear();
    vfs_set(LATE60_FILE, "CUSA09171\\n");
    vfs_set(NP_DIR "/physhm-d.ready", "1");
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x01800000ull, 0);
    g_test_lib_alloc_cb = sim_internal_lib_alloc;
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    g_sim_now += 10000000ull;
    sim_sustained_30_wins(&g_flips, 300u, 1u, 16);
    g_flips++;
    sim_gnm_flip_hook(1u);
    CHECK_C(g_late60_np_hold == 1 && g_late60_in_own == 0, 5, "expected NP_HOLD armed");
    {{
        long phys = 0;
        g_sim_now += 500000ull;
        sceKernelAllocateDirectMemory_hook(0, (long)g_sim_dm_total, 0x200000u, 0x200000u, 3, &phys);
    }}
    g_np.st = NP_READY;
    g_np.size = 0x2000000u;
    g_np.base = (uint64_t)(uintptr_t)sim_bump(0x100000u);
    g_sim_now += 500000ull;
    g_flips++;
    sim_gnm_flip_hook(1u);
    CHECK_C(g_inject_on == 0 && g_cv_np == 0 && g_late60_in_own == 0 &&
            strstr(g_inert_reason, "GAME ALLOCATING") != NULL &&
            vfs_find(LOG_DIR "/late60-CUSA09171.strike") == NULL,
            5, "external game allocation during NP_HOLD failed to abort Step 2 with GAME ALLOCATING");
    g_test_lib_alloc_cb = NULL;
    return 1;
}}

/* Bitwise no-flag equivalence check: without /data/bb_probe/late60, 0 extra hooks, 0 alloc timestamps, 0 extra STAGE lines */
static int check_late60c_no_flag_equivalence(void) {{
    vfs_clear();
    reset_suite4("CUSA09171", 0x80000000u, 10u, 0x10000000ull, 0);
    CHECK_C(g_late60_flag == 0 && g_vcfg_hook_installs == 0, 0, "installed extra hooks when late60 flag is absent");
    long phys = 0;
    sceKernelAllocateDirectMemory_hook(0, (long)g_sim_dm_total, 0x400000u, 0x200000u, 3, &phys);
    OrbisBatchMapEntry be;
    memset(&be, 0, sizeof(be));
    be.length = 0x10000u;
    be.protection = 0x33u;
    be.operation = 3;
    int out_n = 0;
    g_batch_map_hooked = 1;
    sceKernelBatchMap_hook(&be, 1, &out_n, 0);
#if {1 if has_late60c_alloc else 0}
    CHECK_C(g_late60_last_alloc_us == 0 && g_late60_alloc_cnt == 0, 0, "recorded game alloc when g_late60_flag == 0");
#endif
    g_flips = 100; sim_tick_win(100, 600u, 1u);
    g_flips = 120; sim_gnm_flip_hook(1u);
    int stages_at_120 = g_stage_lines;
    for (int w = 0; w < 24; w++) {{
        g_flips += 15u;
        sim_tick_win(g_flips, 300u, 1u);
        sim_gnm_flip_hook(1u);
    }}
    CHECK_C(g_stage_lines == stages_at_120 && g_inject_on == 0 && g_late60_req == 0 && g_late60_done == 0,
            0, "behavior without late60 flag diverged from 0f99b03");
    return 1;
}}

int main(void) {{
    int ok1 = check_late60c_item1_game_alloc_quiescence();
    if (ok1) printf("PASS [LATE60c-1]\\n");
    int ok2 = check_late60c_item2_strike_write_fail();
    if (ok2) printf("PASS [LATE60c-2]\\n");
    int ok3 = check_late60c_item3_no_io_gate_during_netpool_hold();
    if (ok3) printf("PASS [LATE60c-3]\\n");
    int ok4 = check_late60d_block1a_wait_log();
    if (ok4) printf("PASS [LATE60d-1a]\\n");
    int ok5 = check_late60d_block1b_no_self_sabotage();
    if (ok5) printf("PASS [LATE60d-1b]\\n");
    int ok0 = check_late60c_no_flag_equivalence();
    if (ok0) printf("PASS [LATE60c-noflag]\\n");
    if (!(ok1 && ok2 && ok3 && ok4 && ok5 && ok0)) return 1;
    printf("SUITE4_OK\\n");
    return 0;
}}
"""
    out = run_c(root, tmpdir, "test_late60_suite4_late60c", c_src)
    assert "SUITE4_OK" in out


def main() -> None:
    test_0_symbols_present(ROOT)
    with tempfile.TemporaryDirectory(prefix="vcfg_late60_") as td:
        tmpdir = pathlib.Path(td)
        test_4_late60c_items_1_to_3(ROOT, tmpdir)
        test_3_late60b_items_1_to_4(ROOT, tmpdir)
        test_1_late60_ladder_and_guards(ROOT, tmpdir)
        test_2_gv_scan_only_stop_real_gvc(ROOT, tmpdir)
    print("test_late60: all 5 suites passed")


if __name__ == "__main__":
    main()
