#!/usr/bin/env python3
"""Native host test harness for VCFG launcher (Advisor, settings, plugins.ini, uninstall).

Compiles the file/config/Advisor/install/uninstall logic from launcher/src/main.c
into a native shared library using the configured LLVM clang toolchain, redirecting
console paths (/data/..., /app0/...) into an isolated temporary directory per test.
"""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
MAIN_C = ROOT / "launcher" / "src" / "main.c"
APP_C = ROOT / "launcher" / "src" / "app.c"
APP_H = ROOT / "launcher" / "src" / "app.h"
UI_H = ROOT / "launcher" / "src" / "ui.h"
CONFIG_JSON = ROOT / "config.json"
FALLBACK_TOOLCHAINS = Path("/home/melnikoff/vcfg-pipeline/toolchains.json")

# Constants from launcher/src/app.h
ENGINE_NEW = 0
ENGINE_CLASSIC = 1
ENGINE_CLASSIC_BB = 2
ENGINE_CLASSIC_ALT = 3

SEL_AUTO = 0
SEL_CLASSIC = 1
SEL_ALT = 2
SEL_NEW = 3

BUF_AUTO = 0
BUF_2BUF = 1
BUF_STD = 2

TAB_GAMES = 0
TAB_DEFAULTS = 1
TAB_OVERLAY = 2
TAB_INSTALL = 3
TAB_DEV = 4
TAB_BETA = 5
TAB_COUNT = 6

ACT_NONE = 0
ACT_SAVE_EXIT = 1
ACT_INSTALL = 2
ACT_REMOVE = 3
ACT_SAVE = 4
ACT_DEBUG = 5
ACT_REPORT = 6
ACT_CLEAN = 7
ACT_RESET_DEV = 8
ACT_LAUNCH = 9
ACT_APPLY_ADVICE = 10
ACT_TELEMETRY_TOGGLE = 11
ACT_BETA_SEND = 12

DIAG_NONE = 0
DIAG_OK = 1
DIAG_OOM_BOOT = 2
DIAG_REG_CONFLICT = 3
DIAG_2BUF_NEEDED = 4
DIAG_FLIP_STALL = 5
DIAG_BOOT_EARLY = 6
DIAG_INERT = 7


class Settings(ctypes.Structure):
    _fields_ = [
        ("fg", ctypes.c_int),
        ("preset", ctypes.c_int),
        ("sharp", ctypes.c_int),
        ("enhance", ctypes.c_int),
        ("overlay", ctypes.c_int),
        ("b30", ctypes.c_int),
        ("shq", ctypes.c_int),
    ]


class DevCfg(ctypes.Structure):
    _fields_ = [
        ("manual_mode", ctypes.c_int),
        ("shave_mode", ctypes.c_int),
        ("reg_mode", ctypes.c_int),
        ("pace_order", ctypes.c_int),
        ("post_mid", ctypes.c_int),
        ("fps_lock", ctypes.c_int),
        ("tile_mode", ctypes.c_int),
        ("safe_state", ctypes.c_int),
        ("has_adapt", ctypes.c_int),
        ("has_crash", ctypes.c_int),
        ("reg_deferred", ctypes.c_int),
        ("diag_kind", ctypes.c_int),
        ("rec_row", ctypes.c_int),
        ("rec_mask", ctypes.c_int),
        ("rec_applied", ctypes.c_int),
        ("had_watchdog", ctypes.c_int),
        ("rec_manual", ctypes.c_int),
        ("rec_eng_sel", ctypes.c_int),
        ("rec_buf_sel", ctypes.c_int),
        ("rec_shave_mode", ctypes.c_int),
        ("rec_reg_mode", ctypes.c_int),
        ("rec_pace_order", ctypes.c_int),
        ("rec_post_mid", ctypes.c_int),
        ("rec_fps_lock", ctypes.c_int),
        ("rec_tile_mode", ctypes.c_int),
        ("diag_cause", ctypes.c_char * 64),
        ("diag_stage", ctypes.c_char * 64),
        ("diag_advice", ctypes.c_char * 64),
        ("diag_detail", ctypes.c_char * 192),
        ("step1", ctypes.c_char * 64),
        ("step2", ctypes.c_char * 64),
        ("step3", ctypes.c_char * 64),
        ("log_tail", (ctypes.c_char * 80) * 4),
        ("n_tail", ctypes.c_int),
    ]


class Game(ctypes.Structure):
    _fields_ = [
        ("id", ctypes.c_char * 12),
        ("title", ctypes.c_char * 64),
        ("version", ctypes.c_char * 16),
        ("engine", ctypes.c_int),
        ("def_buf", ctypes.c_int),
        ("installed", ctypes.c_int),
        ("testing", ctypes.c_int),
        ("experimental", ctypes.c_int),
        ("eng_sel", ctypes.c_int),
        ("buf_sel", ctypes.c_int),
        ("icon", ctypes.c_void_p),
        ("iw", ctypes.c_int),
        ("ih", ctypes.c_int),
        ("s", Settings),
        ("dev", DevCfg),
    ]


class App(ctypes.Structure):
    _fields_ = [
        ("games", Game * 512),
        ("ngames", ctypes.c_int),
        ("tab", ctypes.c_int),
        ("sel", ctypes.c_int),
        ("detail", ctypes.c_int),
        ("row", ctypes.c_int),
        ("defaults", Settings),
        ("overlay_pos", ctypes.c_int),
        ("overlay_detail", ctypes.c_int),
        ("overlay_opacity", ctypes.c_int),
        ("menu_combo", ctypes.c_uint32),
        ("rec", ctypes.c_int),
        ("rec_prev", ctypes.c_uint32),
        ("rec_peak", ctypes.c_uint32),
        ("rec_msg", ctypes.c_char * 64),
        ("plugin_state", ctypes.c_int),
        ("debug_log", ctypes.c_int),
        ("net_telemetry", ctypes.c_int),
        ("telemetry_host", ctypes.c_char * 64),
        ("telemetry_port", ctypes.c_int),
        ("dark_theme", ctypes.c_int),
        ("dev_expand", ctypes.c_int),
        ("version", ctypes.c_char * 16),
        ("status", ctypes.c_char * 128),
        ("log", (ctypes.c_char * 96) * 6),
        ("nlog", ctypes.c_int),
        ("dirty", ctypes.c_int),
        ("clean_armed", ctypes.c_int),
        ("turned_off", ctypes.c_int),
        ("beta_state", ctypes.c_int),
        ("beta_msg", ctypes.c_char * 96),
        ("f", ctypes.c_void_p),
        ("lang", ctypes.c_int),
        ("update_never_check", ctypes.c_int),
        ("upd_prompt", ctypes.c_int),
        ("upd_busy", ctypes.c_int),
        ("upd_pct", ctypes.c_int),
        ("upd_cur_ver", ctypes.c_char * 32),
        ("upd_new_ver", ctypes.c_char * 32),
        ("upd_size_kb", ctypes.c_uint32),
        ("upd_changelog_en", ctypes.c_char * 160),
        ("upd_changelog_ru", ctypes.c_char * 160),
        ("upd_msg", ctypes.c_char * 128),
        ("update_host", ctypes.c_char * 64),
        ("update_port", ctypes.c_int),
        ("update_path", ctypes.c_char * 64),
        ("upd_can_rollback", ctypes.c_int),
        ("upd_prev_ver", ctypes.c_char * 32),
        ("pro_try", ctypes.c_int),
        ("fg_path", ctypes.c_int),
        ("console_id", ctypes.c_char * 12),
    ]


def _find_clang() -> str:
    for cfg_path in (CONFIG_JSON, FALLBACK_TOOLCHAINS):
        if cfg_path.exists():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            llvm_bin = cfg.get("llvm_bin")
            if llvm_bin:
                for name in ("clang.exe", "clang"):
                    cand = Path(llvm_bin) / name
                    if cand.exists():
                        return str(cand)
    found = shutil.which("clang")
    if not found:
        raise RuntimeError("clang not found")
    return found


def _extract_launcher_core_c() -> str:
    src = MAIN_C.read_text(encoding="utf-8")
    start_marker = "#define W 1920"
    end_marker = "// ---- debug log switch and bug report ----"
    s_idx = src.find(start_marker)
    e_idx = src.find(end_marker)
    if s_idx < 0 or e_idx < 0 or e_idx <= s_idx:
        raise RuntimeError("Failed to slice launcher/src/main.c markers")
    core_slice = src[s_idx:e_idx]

    sum_start = src.find("typedef struct { char *b; size_t n, cap; } Buf;", e_idx)
    sum_end = src.find("// Every trace-<TITLE>[.prev].txt", sum_start)
    if sum_start < 0 or sum_end < 0:
        raise RuntimeError("Failed to slice summarize block from launcher/src/main.c")
    summarize_slice = src[sum_start:sum_end]

    net_start = src.find("// ---- resilient HTTP uploader ----", e_idx)
    net_end = src.find("// ---- end resilient HTTP uploader ----", net_start)
    if net_start < 0 or net_end < 0:
        raise RuntimeError("Failed to slice resilient HTTP uploader block from launcher/src/main.c")
    net_slice = src[net_start:net_end]

    beta_start = src.find("// ---- BETA: one-button PKZIP packer", e_idx)
    beta_end = src.find("// ---- video ----", beta_start)
    if beta_start < 0 or beta_end < 0:
        raise RuntimeError("Failed to slice BETA zip packer block from launcher/src/main.c")
    beta_slice = src[beta_start:beta_end]

    startup_start = src.find("    load_settings(a);\n    a->debug_log = file_exists(")
    startup_end = src.find("    check_auto_send_crashes(a);", startup_start)
    if startup_start < 0 or startup_end < 0:
        raise RuntimeError("Failed to slice startup block from launcher/src/main.c")
    startup_slice = src[startup_start:startup_end]

    act_start = src.find("            if (act == ACT_INSTALL)")
    act_end = src.find("            else if (act == ACT_LAUNCH)", act_start)
    if act_start < 0 or act_end < 0:
        raise RuntimeError("Failed to slice act dispatch block from launcher/src/main.c")
    act_slice = src[act_start:act_end]

    app_c_src = (
        APP_C.read_text(encoding="utf-8")
        .replace('#include "app.h"', "")
        .replace('#include "../../overlay/menu_combo.h"', "")
    )
    return f"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <stdarg.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>
#ifdef _WIN32
#include <direct.h>
#include <io.h>
typedef ptrdiff_t ssize_t;
#define harness_mkdir(p) _mkdir(p)
static struct tm *gmtime_r(const time_t *t, struct tm *out)
{{
    gmtime_s(out, t);
    return out;
}}
struct dirent {{ char d_name[260]; }};
typedef struct {{ intptr_t h; struct _finddata_t fd; int first; struct dirent ent; }} DIR;
static DIR *win_opendir(const char *path)
{{
    char pat[1024];
    snprintf(pat, sizeof(pat), "%s/*", path);
    DIR *d = (DIR *)calloc(1, sizeof(DIR));
    if (!d) return NULL;
    d->h = _findfirst(pat, &d->fd);
    if (d->h == -1) {{ free(d); return NULL; }}
    d->first = 1;
    return d;
}}
static struct dirent *readdir(DIR *d)
{{
    if (!d) return NULL;
    if (d->first) d->first = 0;
    else if (_findnext(d->h, &d->fd) != 0) return NULL;
    snprintf(d->ent.d_name, sizeof(d->ent.d_name), "%s", d->fd.name);
    return &d->ent;
}}
static int closedir(DIR *d)
{{
    if (!d) return -1;
    _findclose(d->h);
    free(d);
    return 0;
}}
#define host_raw_opendir win_opendir
#define host_raw_rmdir   _rmdir
#define open  _open
#define read  _read
#define close _close
#define strdup _strdup
#define HARNESS_EXPORT __declspec(dllexport)
#else
#include <dirent.h>
#include <unistd.h>
#define harness_mkdir(p) mkdir((p), 0777)
#define host_raw_opendir opendir
#define host_raw_rmdir   rmdir
#define HARNESS_EXPORT
#endif

#include "{APP_H.as_posix()}"
#include "{(ROOT / 'overlay' / 'menu_combo.h').as_posix()}"
#include "{(ROOT / 'overlay' / 'title_families.h').as_posix()}"

static char g_drawn_texts[65536];
static size_t g_drawn_len;

int text_width(Face *f, const char *s, int tracking)
{{
    (void)f; (void)tracking;
    return s ? (int)strlen(s) * 8 : 0;
}}

int draw_text(Canvas *c, Face *f, int x, int baseline, const char *s, uint32_t color, int tracking)
{{
    (void)c; (void)f; (void)x; (void)baseline; (void)color; (void)tracking;
    if (!s || !*s) return 0;
    size_t l = strlen(s);
    if (g_drawn_len + l + 2 < sizeof(g_drawn_texts)) {{
        memcpy(g_drawn_texts + g_drawn_len, s, l);
        g_drawn_len += l;
        g_drawn_texts[g_drawn_len++] = '\\n';
        g_drawn_texts[g_drawn_len] = 0;
    }}
    return (int)l * 8;
}}

void fill_rect(Canvas *c, int x, int y, int w, int h, uint32_t color) {{ (void)c; (void)x; (void)y; (void)w; (void)h; (void)color; }}
void fill_round(Canvas *c, int x, int y, int w, int h, int r, uint32_t color) {{ (void)c; (void)x; (void)y; (void)w; (void)h; (void)r; (void)color; }}
void stroke_rect(Canvas *c, int x, int y, int w, int h, int t, uint32_t color) {{ (void)c; (void)x; (void)y; (void)w; (void)h; (void)t; (void)color; }}
void dashed_rect(Canvas *c, int x, int y, int w, int h, int t, int dash, uint32_t color) {{ (void)c; (void)x; (void)y; (void)w; (void)h; (void)t; (void)dash; (void)color; }}
void hatch(Canvas *c, int x, int y, int w, int h, int r, uint32_t a, uint32_t b, int period) {{ (void)c; (void)x; (void)y; (void)w; (void)h; (void)r; (void)a; (void)b; (void)period; }}
void blit_scaled(Canvas *c, const uint8_t *rgba, int sw, int sh, int x, int y, int w, int h, int r) {{ (void)c; (void)rgba; (void)sw; (void)sh; (void)x; (void)y; (void)w; (void)h; (void)r; }}
void draw_button(Canvas *c, int kind, int x, int cy, int size, uint32_t color) {{ (void)c; (void)kind; (void)x; (void)cy; (void)size; (void)color; }}

{app_c_src}

static char g_test_root[512];
static char g_outside_removed[512];

static const char *test_map_path(const char *path, char *buf, size_t cap)
{{
    if (!path) return NULL;
    if (g_test_root[0] && path[0] == '/') {{
        snprintf(buf, cap, "%s%s", g_test_root, path);
        return buf;
    }}
    return path;
}}

static void test_mkdir_p(const char *path)
{{
    char tmp[1024];
    snprintf(tmp, sizeof(tmp), "%s", path);
    for (char *p = tmp + 1; *p; p++) {{
        if (*p == '/' || *p == '\\\\') {{
            char ch = *p;
            *p = 0;
            harness_mkdir(tmp);
            *p = ch;
        }}
    }}
    harness_mkdir(tmp);
}}

static FILE *test_fopen(const char *path, const char *mode)
{{
    char buf[1024];
    const char *mpath = test_map_path(path, buf, sizeof(buf));
    if (mode && (strchr(mode, 'w') || strchr(mode, 'a'))) {{
        char dir[1024];
        snprintf(dir, sizeof(dir), "%s", mpath);
        char *slash = strrchr(dir, '/');
        if (slash && slash != dir) {{
            *slash = 0;
            test_mkdir_p(dir);
        }}
    }}
    return fopen(mpath, mode);
}}

static int test_remove(const char *path)
{{
    if (path && strncmp(path, "/data/", 6) != 0 && strncmp(path, "/app0/", 6) != 0) {{
        snprintf(g_outside_removed, sizeof(g_outside_removed), "%s", path);
    }}
    char buf[1024];
    return remove(test_map_path(path, buf, sizeof(buf)));
}}

static int test_rmdir(const char *path)
{{
    if (path && strncmp(path, "/data/", 6) != 0 && strncmp(path, "/app0/", 6) != 0) {{
        snprintf(g_outside_removed, sizeof(g_outside_removed), "%s", path);
    }}
    char buf[1024];
    return host_raw_rmdir(test_map_path(path, buf, sizeof(buf)));
}}

static int test_rename(const char *oldp, const char *newp)
{{
    char b1[1024], b2[1024];
    const char *m1 = test_map_path(oldp, b1, sizeof(b1));
    const char *m2 = test_map_path(newp, b2, sizeof(b2));
#ifdef _WIN32
    remove(m2);
#endif
    return rename(m1, m2);
}}

static DIR *test_opendir(const char *path)
{{
    char buf[1024];
    return host_raw_opendir(test_map_path(path, buf, sizeof(buf)));
}}

static int sceKernelMkdir(const char *path, int mode)
{{
    (void)mode;
    char buf[1024];
    test_mkdir_p(test_map_path(path, buf, sizeof(buf)));
    return 0;
}}

static unsigned char *stbi_load(const char *p, int *w, int *h, int *ch, int req)
{{
    (void)p; (void)w; (void)h; (void)ch; (void)req;
    return NULL;
}}

typedef struct {{
    size_t Size;
    char VersionString[32];
}} OrbisKernelSwVersion;

static int sceKernelGetSystemSwVersion(OrbisKernelSwVersion *sw)
{{
    if (!sw) return -1;
    snprintf(sw->VersionString, sizeof(sw->VersionString), "11.00");
    return 0;
}}

#define VCFG_FILE_STAT_OVERRIDE 1
static int beta_file_stat(const char *path, int64_t *out_mtime, size_t *out_size)
{{
    char buf[1024];
    struct stat st;
    if (stat(test_map_path(path, buf, sizeof(buf)), &st) != 0) return -1;
    if (out_mtime) *out_mtime = (int64_t)st.st_mtime;
    if (out_size) *out_size = st.st_size > 0 ? (size_t)st.st_size : 0u;
    return 0;
}}

#define VCFG_NET_SYS_OVERRIDES 1
static struct {{
    uint64_t now_ms;
    size_t max_send_chunk;
    int eagain_every;
    int eintr_every;
    int stall_after_calls;
    int wait_advance_ms;
    size_t recv_chunk;
    char resp[512];
    size_t resp_len;
    size_t resp_off;
    int send_calls;
    int recv_calls;
    int nonblock_set;
    uint8_t *tx_buf;
    size_t tx_len;
    size_t tx_cap;
}} g_mnet;

static uint64_t net_now_ms(void) {{ return g_mnet.now_ms; }}
static int net_socket_tcp(void) {{ return 42; }}
static void net_close_sock(int s) {{ (void)s; }}
static void net_set_nonblock(int s, int nb) {{ (void)s; g_mnet.nonblock_set = nb; }}
static int net_connect_ipv4(int s, const char *host, int port) {{ (void)s; (void)host; (void)port; return 1; }}
static int net_finish_connect(int s) {{ (void)s; return 0; }}
static int net_wait_io(int s, int for_write, int wait_ms)
{{
    (void)s; (void)for_write;
    int adv = g_mnet.wait_advance_ms > 0 ? g_mnet.wait_advance_ms : wait_ms;
    if (adv > wait_ms) adv = wait_ms;
    if (adv < 1) adv = 1;
    g_mnet.now_ms += (uint64_t)adv;
    if (g_mnet.stall_after_calls > 0 && g_mnet.send_calls >= g_mnet.stall_after_calls) return 0;
    return 1;
}}
static ssize_t net_send_once(int s, const void *buf, size_t len, int *out_retry)
{{
    (void)s;
    g_mnet.send_calls++;
    if (g_mnet.stall_after_calls > 0 && g_mnet.send_calls >= g_mnet.stall_after_calls) {{
        if (out_retry) *out_retry = 1;
        return -1;
    }}
    if (g_mnet.eintr_every > 0 && (g_mnet.send_calls % g_mnet.eintr_every) == 0) {{
        g_mnet.now_ms += 1;
        if (out_retry) *out_retry = 2;
        return -1;
    }}
    if (g_mnet.eagain_every > 0 && (g_mnet.send_calls % g_mnet.eagain_every) == 0) {{
        if (out_retry) *out_retry = 1;
        return -1;
    }}
    if (out_retry) *out_retry = 0;
    size_t nw = (g_mnet.max_send_chunk > 0 && len > g_mnet.max_send_chunk) ? g_mnet.max_send_chunk : len;
    if (g_mnet.tx_len + nw > g_mnet.tx_cap) {{
        size_t nc = g_mnet.tx_cap ? g_mnet.tx_cap * 2 : (64u << 10);
        while (nc < g_mnet.tx_len + nw) nc *= 2;
        uint8_t *nb = (uint8_t *)realloc(g_mnet.tx_buf, nc);
        if (!nb) return -1;
        g_mnet.tx_buf = nb;
        g_mnet.tx_cap = nc;
    }}
    memcpy(g_mnet.tx_buf + g_mnet.tx_len, buf, nw);
    g_mnet.tx_len += nw;
    return (ssize_t)nw;
}}
static ssize_t net_recv_once(int s, void *buf, size_t len, int *out_retry)
{{
    (void)s;
    g_mnet.recv_calls++;
    if (g_mnet.eagain_every > 0 && (g_mnet.recv_calls % 2) == 1) {{
        if (out_retry) *out_retry = 1;
        return -1;
    }}
    if (out_retry) *out_retry = 0;
    if (g_mnet.resp_off >= g_mnet.resp_len) return 0;
    size_t rem = g_mnet.resp_len - g_mnet.resp_off;
    size_t nr = rem < len ? rem : len;
    if (g_mnet.recv_chunk > 0 && nr > g_mnet.recv_chunk) nr = g_mnet.recv_chunk;
    memcpy(buf, g_mnet.resp + g_mnet.resp_off, nr);
    g_mnet.resp_off += nr;
    return (ssize_t)nr;
}}

static Fonts g_test_fonts;
static App *g_present_app;
static char g_prog_log[65536];
static size_t g_prog_len;

static void present(const uint32_t *px)
{{
    (void)px;
    if (!g_present_app) return;
    char line[320];
    int n = snprintf(line, sizeof(line), "%s | %s\\n", g_present_app->beta_msg, g_present_app->status);
    if (n > 0 && g_prog_len + (size_t)n + 1 < sizeof(g_prog_log)) {{
        memcpy(g_prog_log + g_prog_len, line, (size_t)n);
        g_prog_len += (size_t)n;
        g_prog_log[g_prog_len] = 0;
    }}
}}

#define fopen test_fopen
#define remove test_remove
#define rmdir test_rmdir
#define rename test_rename
#define opendir test_opendir

#define VCFG_VERSION "{(ROOT / 'VERSION').read_text(encoding='utf-8').strip()}"
static uint32_t fnv1a_buf(const void *data, size_t len)
{{
    const uint8_t *p = (const uint8_t *)data;
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < len; i++) h = (h ^ p[i]) * 16777619u;
    return h ? h : 1u;
}}

{core_slice}

{net_slice}

{summarize_slice}

{beta_slice}

static char g_sum_buf[4096];
HARNESS_EXPORT const char *harness_summarize(const char *id, const char *which, const char *t)
{{
    g_sum_buf[0] = 0;
    Buf r = {{ g_sum_buf, 0, sizeof(g_sum_buf) }};
    summarize(&r, id, which, t);
    return g_sum_buf;
}}

HARNESS_EXPORT int harness_build_beta_zip(const char *cid, const char *out_zip_path, int *out_diag, char *csv_out, size_t csv_cap, char *name_out, size_t name_cap)
{{
    ZipPkg zp;
    int rc = build_beta_zip(CFGDIR, cid, "11.00", &zp, out_diag, csv_out, csv_cap, name_out, name_cap);
    if (rc != 0) return rc;
    int wrc = write_all(out_zip_path, zp.buf, zp.len);
    free(zp.buf);
    return wrc ? -99 : 0;
}}

HARNESS_EXPORT void harness_sync_bb_kit(App *a) {{ sync_bb_kit(a); }}

static void do_debug_toggle(App *a) {{ (void)a; }}
static void do_telemetry_toggle(App *a) {{ (void)a; }}
static void do_report(App *a) {{ (void)a; }}

HARNESS_EXPORT void harness_startup(App *a)
{{
{startup_slice}
}}

HARNESS_EXPORT void harness_dispatch_act(App *a, int act)
{{
{act_slice}
}}

#undef fopen
#undef remove
#undef rmdir
#undef rename
#undef opendir

HARNESS_EXPORT void harness_mock_net_reset(size_t max_send_chunk, int eagain_every, int eintr_every,
                                           int stall_after_calls, int wait_advance_ms, size_t recv_chunk,
                                           const char *resp_str)
{{
    free(g_mnet.tx_buf);
    memset(&g_mnet, 0, sizeof(g_mnet));
    g_mnet.now_ms = 1000ULL;
    g_mnet.max_send_chunk = max_send_chunk;
    g_mnet.eagain_every = eagain_every;
    g_mnet.eintr_every = eintr_every;
    g_mnet.stall_after_calls = stall_after_calls;
    g_mnet.wait_advance_ms = wait_advance_ms;
    g_mnet.recv_chunk = recv_chunk;
    if (resp_str) {{
        snprintf(g_mnet.resp, sizeof(g_mnet.resp), "%s", resp_str);
        g_mnet.resp_len = strlen(g_mnet.resp);
    }}
    g_prog_len = 0;
    g_prog_log[0] = 0;
}}

HARNESS_EXPORT void harness_do_beta_send(App *a)
{{
    g_test_fonts.logo.px = 124;
    g_test_fonts.title.px = 37;
    g_test_fonts.mono.px = 25;
    g_test_fonts.num.px = 80;
    g_test_fonts.big.px = 150;
    a->f = &g_test_fonts;
    a->tab = TAB_BETA;
    g_present_app = a;
    uint32_t dummy_fb[1] = {{ 0 }};
    Canvas c = {{ NULL, 1920, 1080, 1920 }};
    do_beta_send(a, &c, dummy_fb);
    g_present_app = NULL;
}}

HARNESS_EXPORT const uint8_t *harness_tx_data(void) {{ return g_mnet.tx_buf; }}
HARNESS_EXPORT size_t harness_tx_len(void) {{ return g_mnet.tx_len; }}
HARNESS_EXPORT const char *harness_prog_log(void) {{ return g_prog_log; }}
HARNESS_EXPORT uint64_t harness_net_elapsed_ms(void) {{ return g_mnet.now_ms >= 1000ULL ? (g_mnet.now_ms - 1000ULL) : 0ULL; }}
HARNESS_EXPORT int harness_net_nonblock_set(void) {{ return g_mnet.nonblock_set; }}

HARNESS_EXPORT const char *harness_draw_screen(App *a, int tab, int detail, int dev_expand)
{{
    g_test_fonts.logo.px = 124;
    g_test_fonts.title.px = 37;
    g_test_fonts.mono.px = 25;
    g_test_fonts.num.px = 80;
    g_test_fonts.big.px = 150;
    a->f = &g_test_fonts;
    a->tab = tab;
    a->detail = detail;
    a->dev_expand = dev_expand;
    g_drawn_len = 0;
    g_drawn_texts[0] = 0;
    Canvas c = {{ NULL, 1920, 1080, 1920 }};
    app_draw(&c, a);
    return g_drawn_texts;
}}

HARNESS_EXPORT void harness_set_root(const char *root)
{{
    snprintf(g_test_root, sizeof(g_test_root), "%s", root ? root : "");
    g_outside_removed[0] = 0;
}}

HARNESS_EXPORT const char *harness_outside_removed(void)
{{
    return g_outside_removed;
}}

HARNESS_EXPORT void harness_init_app(App *a)
{{
    memset(a, 0, sizeof(*a));
    a->defaults = SETTINGS_DEFAULT;
    a->overlay_pos = 4;
    a->overlay_opacity = 80;
    a->menu_combo = MENU_COMBO_DEFAULT;
    a->dark_theme = 1;
    a->net_telemetry = 1;
    snprintf(a->telemetry_host, sizeof(a->telemetry_host), "62.60.230.108");
    a->telemetry_port = 8765;
    for (int i = 0; i < NSUP; i++) {{
        Game *g = &a->games[a->ngames++];
        snprintf(g->id, sizeof(g->id), "%s", k_sup[i].id);
        g->engine = k_sup[i].engine;
        g->def_buf = auto_2buf(g->id) ? BUF_2BUF : BUF_STD;
        g->testing = k_sup[i].testing;
        g->installed = 1;
        g->s = a->defaults;
        if (g->testing) g->s.fg = 0;
    }}
}}

HARNESS_EXPORT int harness_add_game(App *a, const char *id, int experimental)
{{
    for (int i = 0; i < a->ngames; i++) {{
        if (!strcmp(a->games[i].id, id)) {{
            a->games[i].installed = 1;
            a->sel = i;
            return i;
        }}
    }}
    int idx = a->ngames++;
    Game *g = &a->games[idx];
    memset(g, 0, sizeof(*g));
    snprintf(g->id, sizeof(g->id), "%s", id);
    const Supported *sup = sup_for_title(id);
    g->engine = sup ? sup->engine : (auto_alt(id) ? ENGINE_CLASSIC_ALT : ENGINE_CLASSIC);
    g->def_buf = auto_2buf(id) ? BUF_2BUF : BUF_STD;
    g->testing = sup ? sup->testing : 0;
    g->experimental = sup ? 0 : experimental;
    g->installed = 1;
    g->s = a->defaults;
    if (g->testing) g->s.fg = 0;
    a->sel = idx;
    return idx;
}}

HARNESS_EXPORT void harness_refresh_dev_status(Game *g) {{ refresh_dev_status(g); }}
HARNESS_EXPORT void harness_load_settings(App *a) {{ load_settings(a); }}
HARNESS_EXPORT void harness_save_settings(App *a) {{ save_settings(a); }}
HARNESS_EXPORT void harness_do_apply_advice(App *a) {{ do_apply_advice(a); }}
HARNESS_EXPORT void harness_do_reset_dev(App *a) {{ do_reset_dev(a); }}
HARNESS_EXPORT void harness_do_install(App *a) {{ do_install(a); }}
HARNESS_EXPORT void harness_do_clean(App *a) {{ do_clean(a); }}
HARNESS_EXPORT int  harness_do_ini(App *a, int install) {{ return do_ini(a, install); }}
HARNESS_EXPORT int  harness_plugin_state(void) {{ return plugin_state(); }}
HARNESS_EXPORT int  harness_is_off(void) {{ return is_off(); }}
HARNESS_EXPORT void harness_set_off(int on) {{ set_off(on); }}

HARNESS_EXPORT char *harness_ini_update(App *a, const char *old_ini, int install)
{{
    build_map(a);
    size_t outn = 0;
    return ini_update(old_ini, install, &outn);
}}

HARNESS_EXPORT void harness_seen_reset(int ok) {{ g_nseen = 0; g_seen_full = 0; g_seen_ok = ok ? 7 : 0; }}
HARNESS_EXPORT void harness_seen_listing(int which, int listed, int err) {{ seen_listing(which, listed, err); }}
HARNESS_EXPORT void harness_seen_add(const char *id) {{ seen_add(id); }}
HARNESS_EXPORT const char *harness_ini_events(void) {{ return g_ini_ev; }}
HARNESS_EXPORT void harness_set_log(const char *path)
{{
    if (g_log) fclose(g_log);
    g_log = path ? fopen(path, "w") : NULL;
}}

HARNESS_EXPORT void harness_free(void *p) {{ free(p); }}
"""


class LauncherHarness:
    def __init__(self) -> None:
        self._build_dir = tempfile.TemporaryDirectory(prefix="vcfg_launcher_lib_")
        c_path = Path(self._build_dir.name) / "launcher_harness.c"
        ext = ".dll" if os.name == "nt" else ".so"
        so_path = Path(self._build_dir.name) / f"liblauncher_harness{ext}"
        c_path.write_text(_extract_launcher_core_c(), encoding="utf-8")
        clang = _find_clang()
        cmd = [clang, "-shared", "-O2", "-Wall", "-Wextra", "-Wno-unused-function", "-Wno-unused-variable"]
        if os.name == "nt":
            cmd += ["--target=x86_64-pc-windows-msvc", "-D_CRT_SECURE_NO_WARNINGS", "-D_CRT_NONSTDC_NO_DEPRECATE"]
        else:
            cmd += ["-fPIC"]
        cmd += [str(c_path), "-o", str(so_path)]
        subprocess.run(cmd, check=True)
        self.lib = ctypes.CDLL(str(so_path))
        self.lib.harness_set_root.argtypes = [ctypes.c_char_p]
        self.lib.harness_set_root.restype = None
        self.lib.harness_outside_removed.argtypes = []
        self.lib.harness_outside_removed.restype = ctypes.c_char_p
        self.lib.harness_init_app.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_init_app.restype = None
        self.lib.harness_add_game.argtypes = [ctypes.POINTER(App), ctypes.c_char_p, ctypes.c_int]
        self.lib.harness_add_game.restype = ctypes.c_int
        self.lib.harness_refresh_dev_status.argtypes = [ctypes.POINTER(Game)]
        self.lib.harness_refresh_dev_status.restype = None
        self.lib.harness_load_settings.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_load_settings.restype = None
        self.lib.harness_save_settings.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_save_settings.restype = None
        self.lib.harness_do_apply_advice.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_do_apply_advice.restype = None
        self.lib.harness_do_reset_dev.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_do_reset_dev.restype = None
        self.lib.harness_do_install.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_do_install.restype = None
        self.lib.harness_do_clean.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_do_clean.restype = None
        self.lib.harness_do_ini.argtypes = [ctypes.POINTER(App), ctypes.c_int]
        self.lib.harness_do_ini.restype = ctypes.c_int
        self.lib.harness_plugin_state.argtypes = []
        self.lib.harness_plugin_state.restype = ctypes.c_int
        self.lib.harness_is_off.argtypes = []
        self.lib.harness_is_off.restype = ctypes.c_int
        self.lib.harness_set_off.argtypes = [ctypes.c_int]
        self.lib.harness_set_off.restype = None
        self.lib.harness_startup.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_startup.restype = None
        self.lib.harness_dispatch_act.argtypes = [ctypes.POINTER(App), ctypes.c_int]
        self.lib.harness_dispatch_act.restype = None
        self.lib.harness_draw_screen.argtypes = [ctypes.POINTER(App), ctypes.c_int, ctypes.c_int, ctypes.c_int]
        self.lib.harness_draw_screen.restype = ctypes.c_char_p
        self.lib.harness_ini_update.argtypes = [ctypes.POINTER(App), ctypes.c_char_p, ctypes.c_int]
        self.lib.harness_ini_update.restype = ctypes.c_void_p
        self.lib.harness_seen_reset.argtypes = [ctypes.c_int]
        self.lib.harness_seen_reset.restype = None
        self.lib.harness_seen_listing.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        self.lib.harness_seen_listing.restype = None
        self.lib.harness_seen_add.argtypes = [ctypes.c_char_p]
        self.lib.harness_seen_add.restype = None
        self.lib.harness_ini_events.argtypes = []
        self.lib.harness_ini_events.restype = ctypes.c_char_p
        self.lib.harness_set_log.argtypes = [ctypes.c_char_p]
        self.lib.harness_set_log.restype = None
        self.lib.harness_free.argtypes = [ctypes.c_void_p]
        self.lib.harness_free.restype = None
        self.lib.harness_summarize.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
        self.lib.harness_summarize.restype = ctypes.c_char_p
        self.lib.harness_build_beta_zip.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        self.lib.harness_build_beta_zip.restype = ctypes.c_int
        self.lib.harness_sync_bb_kit.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_sync_bb_kit.restype = None
        self.lib.harness_mock_net_reset.argtypes = [
            ctypes.c_size_t,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_char_p,
        ]
        self.lib.harness_mock_net_reset.restype = None
        self.lib.harness_do_beta_send.argtypes = [ctypes.POINTER(App)]
        self.lib.harness_do_beta_send.restype = None
        self.lib.harness_tx_data.argtypes = []
        self.lib.harness_tx_data.restype = ctypes.c_void_p
        self.lib.harness_tx_len.argtypes = []
        self.lib.harness_tx_len.restype = ctypes.c_size_t
        self.lib.harness_prog_log.argtypes = []
        self.lib.harness_prog_log.restype = ctypes.c_char_p
        self.lib.harness_net_elapsed_ms.argtypes = []
        self.lib.harness_net_elapsed_ms.restype = ctypes.c_uint64
        self.lib.harness_net_nonblock_set.argtypes = []
        self.lib.harness_net_nonblock_set.restype = ctypes.c_int

    def summarize(self, title_id: str, which: str, trace_text: str) -> str:
        raw = self.lib.harness_summarize(
            title_id.encode("utf-8"), which.encode("utf-8"), trace_text.encode("utf-8")
        )
        return raw.decode("utf-8", errors="replace") if raw else ""

    def draw_screen(self, app: App, tab: int, detail: int = 0, dev_expand: int = 0) -> str:
        raw = self.lib.harness_draw_screen(ctypes.byref(app), tab, detail, dev_expand)
        return raw.decode("utf-8", errors="replace") if raw else ""

    def close(self) -> None:
        if os.name == "nt" and getattr(self, "lib", None) is not None:
            import _ctypes

            _ctypes.FreeLibrary(self.lib._handle)
            self.lib = None
        self._build_dir.cleanup()

    def ini_update(self, app: App, old_ini: str, install: int) -> str:
        ptr = self.lib.harness_ini_update(ctypes.byref(app), old_ini.encode("utf-8"), install)
        if not ptr:
            raise RuntimeError("ini_update returned NULL")
        try:
            return ctypes.cast(ptr, ctypes.c_char_p).value.decode("utf-8")
        finally:
            self.lib.harness_free(ptr)


class Sandbox:
    def __init__(self, harness: LauncherHarness) -> None:
        self.h = harness
        self._tmp = tempfile.TemporaryDirectory(prefix="vcfg_ps4_fs_")
        self.root = Path(self._tmp.name)
        (self.root / "data" / "bb_probe").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "GoldHEN" / "plugins").mkdir(parents=True, exist_ok=True)
        (self.root / "app0" / "plugins").mkdir(parents=True, exist_ok=True)
        (self.root / "app0" / "bb_probe").mkdir(parents=True, exist_ok=True)
        for prx in ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx"):
            (self.root / "app0" / "plugins" / prx).write_bytes(f"ELF_{prx}".encode("utf-8"))
        for kit in (ROOT / "launcher" / "assets" / "bb_probe").iterdir():
            if kit.is_file():
                (self.root / "app0" / "bb_probe" / kit.name).write_bytes(kit.read_bytes())
        self.h.lib.harness_set_root(str(self.root).encode("utf-8"))
        self.app = App()
        self.h.lib.harness_init_app(ctypes.byref(self.app))

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._tmp.cleanup()

    @property
    def cfgdir(self) -> Path:
        return self.root / "data" / "bb_probe"

    @property
    def goldhen(self) -> Path:
        return self.root / "data" / "GoldHEN"

    def write_cfg(self, name: str, content: str | bytes) -> Path:
        p = self.cfgdir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
        return p

    def select_game(self, title_id: str, experimental: bool = True) -> Game:
        idx = self.h.lib.harness_add_game(
            ctypes.byref(self.app), title_id.encode("utf-8"), 1 if experimental else 0
        )
        return self.app.games[idx]


def test_harness_baseline(h: LauncherHarness) -> None:
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_NONE, g.dev.diag_kind
        assert g.dev.rec_manual == 0, g.dev.rec_manual
        assert b"NO CRASH RECORDED" in g.dev.diag_cause, g.dev.diag_cause

        # Install populates /data/GoldHEN/plugins and /data/GoldHEN/plugins.ini
        h.lib.harness_do_install(ctypes.byref(sb.app))
        assert h.lib.harness_plugin_state() == 1
        ini_text = (sb.goldhen / "plugins.ini").read_text(encoding="utf-8")
        assert "[CUSA06548]\n/data/GoldHEN/plugins/vcfg_classic51.prx" in ini_text


def test_shave2_never_recommended_after_shave2_crash_or_failed(h: LauncherHarness) -> None:
    # Case 1: CUSA06548 (log 01c316fb35) — crash at flips=531 with shave_mode=2, alloc_fail=1
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg(
            "crash-CUSA06548.txt",
            "==== VCFG CRASH REPORT v2.34 (CUSA06548, classic-3buf) ====\n"
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x20\n"
            "STAGE:  flips=531 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=0\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=2 reg_mode=1 pace_order=2\n"
            "SELF-ADAPT: crash (flips=531, alloc_fail=1, reg=0) -> wrote shave_mode=0 reg_mode=1 pace_order=2 (rollback shave2_failed=1)\n",
        )
        sb.write_cfg(
            "boot-CUSA06548.txt",
            "0.00 [BOOT] 0.00 s (+0.00 s): plugin_load enter: CUSA06548 v2.34 (classic-3buf) fg=1 shave_mode=2 reg_mode=1 pace_order=2\n"
            "11.61 [BOOT] 11.61 s (+0.23 s): AllocateDirectMemory FAIL: size=53248KB align=64KB type=3 rc=0x8002000c (ENOMEM)\n",
        )
        sb.write_cfg(
            "adapt-CUSA06548.ini",
            "shave_mode = 0\nreg_mode = 1\npace_order = 2\nshave2_failed = 1\nadapt_ver = 234\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OOM_BOOT, g.dev.diag_kind
        assert g.dev.rec_shave_mode == 0, f"CUSA06548 expected rec_shave_mode=0, got {g.dev.rec_shave_mode}"
        assert g.dev.rec_reg_mode == 1, f"CUSA06548 expected rec_reg_mode=1, got {g.dev.rec_reg_mode}"

    # Case 2: CUSA39420 (log bb7cd7aa3c) — crash at flips=482 with shave_mode=2, alloc_fail=1
    # Even if boot-<TITLE>.txt was rotated/truncated so only CFG_STATE in crash-<TITLE>.txt has shave_mode=2:
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA39420", experimental=True)
        sb.write_cfg(
            "crash-CUSA39420.txt",
            "==== VCFG CRASH REPORT v2.34 (CUSA39420, classic-3buf) ====\n"
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x28\n"
            "STAGE:  flips=482 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=0\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=2 reg_mode=1 pace_order=2\n"
            "SELF-ADAPT: crash (flips=482, alloc_fail=1, reg=0) -> wrote shave_mode=0 reg_mode=1 pace_order=2 (rollback shave2_failed=1)\n",
        )
        sb.write_cfg(
            "boot-CUSA39420.txt",
            "14.11 [BOOT] 14.11 s (+0.23 s): AllocateDirectMemory FAIL: size=16384KB align=64KB type=3 rc=0x8002000c (ENOMEM)\n"
            "SELF-ADAPT: crash (flips=482, alloc_fail=1, reg=0) -> wrote shave_mode=0 reg_mode=1 pace_order=2 (rollback shave2_failed=1)\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OOM_BOOT, g.dev.diag_kind
        assert g.dev.rec_shave_mode == 0, f"CUSA39420 expected rec_shave_mode=0, got {g.dev.rec_shave_mode}"

    # Case 3: CUSA25651 (log 2f560542e0) — adapt-CUSA25651.ini has shave2_failed=1, subsequent crash at shave_mode=0
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA25651", experimental=True)
        sb.write_cfg(
            "adapt-CUSA25651.ini",
            "shave_mode = 0\nreg_mode = 1\npace_order = 2\nshave2_failed = 1\nadapt_ver = 234\n",
        )
        sb.write_cfg(
            "crash-CUSA25651.txt",
            "==== VCFG CRASH REPORT v2.34 (CUSA25651, classic-3buf) ====\n"
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=380 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=0\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=0 reg_mode=1 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_shave_mode != 2, f"CUSA25651 with shave2_failed=1 must not recommend shave_mode=2, got {g.dev.rec_shave_mode}"

    # Case 4: load_settings — adapt-<TITLE>.ini has shave2_failed=1, config-<TITLE>.ini has manual_mode=1 and shave_mode=2
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg(
            "adapt-CUSA06548.ini",
            "shave_mode = 0\nreg_mode = 1\npace_order = 2\nshave2_failed = 1\nadapt_ver = 234\n",
        )
        sb.write_cfg(
            "config-CUSA06548.ini",
            "framegen=1\nmanual_mode=1\nshave_mode=2\nreg_mode=1\npace_order=2\n",
        )
        h.lib.harness_load_settings(ctypes.byref(sb.app))
        assert g.dev.shave_mode == 0, f"load_settings let config-CUSA06548.ini override shave2_failed=1 with shave_mode={g.dev.shave_mode}"


def test_has_shave_log_matches_real_boot_and_crash_strings(h: LauncherHarness) -> None:
    # Case 1: boot log has "arena shave #1 OK:" (as in real log 01c316fb35:234 / bb7cd7aa3c:248), crash log has "shave=1"
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA18000", experimental=True)
        sb.write_cfg(
            "boot-CUSA18000.txt",
            "0.00 [BOOT] 0.00 s (+0.00 s): plugin_load enter: CUSA18000 v2.34 (classic-3buf) fg=1 shave_mode=0 reg_mode=1 pace_order=2\n"
            "0.00 [BOOT] 0.00 s (+0.00 s): arena shave #1 OK: addr=0x226800000 orig=256MB -> 208MB (shaved=48MB, total_shaved=48MB, swaps=1)\n"
            "5.91 [BOOT] 5.91 s (+0.04 s): AllocateDirectMemory FAIL: size=53248KB align=64KB type=3 rc=0x8002000c (ENOMEM)\n",
        )
        sb.write_cfg(
            "crash-CUSA18000.txt",
            "==== VCFG CRASH REPORT v2.34 (CUSA18000, classic-3buf) ====\n"
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x20\n"
            "STAGE:  flips=57 in_submit=0 reg=1 gv=1 alloc_fail=1 shave=1\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=0 reg_mode=1 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OOM_BOOT, g.dev.diag_kind
        assert g.dev.rec_shave_mode == 1, f"CUSA18000 with arena shave #1 OK expected rec_shave_mode=1, got {g.dev.rec_shave_mode}"

    # Case 2: crash log with multi-shave count (e.g. shave=12 in real log bb7cd7aa3c:13,295) and tail-only chunk (bb7cd7aa3c:260)
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA07408", experimental=True)
        sb.write_cfg(
            "boot-CUSA07408.txt",
            "0.00 [BOOT] 0.00 s (+0.00 s): arena shave #2 (tail-only chunk) OK: orig=128MB -> 96MB + tail=16MB\n",
        )
        sb.write_cfg(
            "crash-CUSA07408.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=14 in_submit=0 reg=1 gv=0 alloc_fail=2 shave=12\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=0 reg_mode=1 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_shave_mode == 1, f"CUSA07408 with shave=12 expected rec_shave_mode=1, got {g.dev.rec_shave_mode}"


def test_alloc_dm_retry_recovered_is_not_oom(h: LauncherHarness) -> None:
    # Real boot log (CUSA18723, PS4 base, 2.34-custom): the first range near the display
    # reserve fails, the full-range retry succeeds and gpu_init completes. That is not OOM.
    retry_lines = (
        "8.890 [t:104643 f:120] gpu_init enter pre_gpu=0 pre_work=0\n"
        "8.890 [t:104643 f:120] alloc_dm FAILED at allocate: len=0x20000 align=0x20000 type=0 range=0x127600000..0x127800000 r=0x80020023 largest free=0x1c0000\n"
        "8.890 [t:104643 f:120] alloc_dm ok: len=0x20000 align=0x20000 type=0 range=0x0..0x128000000 phys=0x40000 va=881120000\n"
        "8.891 [t:104643 f:120] alloc_dm FAILED at allocate: len=0x190000 align=0x10000 type=3 range=0x127600000..0x127800000 r=0x80020023 largest free=0x1a0000\n"
        "8.891 [t:104643 f:120] alloc_dm ok: len=0x190000 align=0x10000 type=3 range=0x0..0x128000000 phys=0x60000 va=882200000\n"
    )
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA18723", experimental=True)
        sb.write_cfg("boot-CUSA18723.txt", retry_lines + "8.891 [t:104643 f:120] gpu_init ok at 881120000 work 882200000\n")
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind != DIAG_OOM_BOOT, "recovered alloc_dm retry reported as OOM"

    # Same lines without gpu_init ok: the allocation never recovered, so it stays OOM.
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA18723", experimental=True)
        sb.write_cfg("boot-CUSA18723.txt", retry_lines.split("8.890 [t:104643 f:120] alloc_dm ok")[0])
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OOM_BOOT, g.dev.diag_kind


def test_do_apply_advice_removes_adapt_ini_on_manual_mode(h: LauncherHarness) -> None:
    # CUSA07408 (real log 0a1690ad06:110-112): stale adapt-CUSA07408.ini has shave_mode=2, reg_mode=2,
    # while Advisor recommends manual_mode=1, shave_mode=1, reg_mode=1.
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA07408", experimental=True)
        adapt_path = sb.write_cfg(
            "adapt-CUSA07408.ini",
            "shave_mode = 2\nreg_mode = 2\npace_order = 2\nadapt_ver = 234\n",
        )
        sb.write_cfg(
            "boot-CUSA07408.txt",
            "0.00 [BOOT] 0.00 s (+0.00 s): plugin_load enter: CUSA07408 v2.34 (classic-3buf) fg=1 shave_mode=0 reg_mode=1 pace_order=2\n"
            "0.00 [BOOT] 0.00 s (+0.00 s): arena shave #1 OK: addr=0x226800000 orig=256MB -> 208MB\n",
        )
        sb.write_cfg(
            "crash-CUSA07408.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=14 in_submit=0 reg=1 gv=0 alloc_fail=2 shave=12\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=0 reg_mode=1 pace_order=2\n",
        )
        h.lib.harness_do_apply_advice(ctypes.byref(sb.app))
        assert g.dev.manual_mode == 1
        assert g.dev.shave_mode == 1
        assert g.dev.reg_mode == 1
        assert not adapt_path.exists(), "do_apply_advice must remove adapt-CUSA07408.ini even when manual_mode=1"
        cfg_text = (sb.cfgdir / "config-CUSA07408.ini").read_text(encoding="utf-8")
        assert "manual_mode=1\n" in cfg_text
        assert "shave_mode=1\n" in cfg_text
        assert "reg_mode=1\n" in cfg_text


def test_inert_checked_before_safe_state_and_safe_no_work_mem(h: LauncherHarness) -> None:
    # Case 1: CUSA13323 (synthetic v2.34 safe_refuse("NO WORK MEM") at frame 120 based on classic/source/main.c:2140-2177
    # and multi_reg >= 2 from real log 38c675bb1d:541,554,561) writes safe-CUSA13323.state=1.
    # Must NOT diagnose "PREVIOUS BOOT STOPPED EARLY" and must recommend rec_shave_mode=0 (not 1 or 2).
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA13323", experimental=True)
        sb.write_cfg("safe-CUSA13323.state", "1\n")
        sb.write_cfg(
            "boot-CUSA13323.txt",
            "0.00 [BOOT] 0.00 s (+0.00 s): plugin_load enter: CUSA13323 v2.34 (classic-3buf) fg=1 shave_mode=2 reg_mode=2 pace_order=2\n"
            "0.04 [BOOT] 0.04 s (+0.04 s): RegisterBuffers enter: handle=1309737216 start=0 num=3\n"
            "4.12 [BOOT] 4.12 s (+4.08 s): RegisterBuffers enter: handle=1309737216 start=0 num=3\n"
            "6.50 [BOOT] 6.50 s (+2.38 s): safe mode frame 120: refused (NO WORK MEM) -> the game stays native\n",
        )
        sb.write_cfg(
            "trace-CUSA13323.txt",
            "6.50 safe mode: refused at frame 120 (NO WORK MEM)\n"
            "6.50 injection mode 8 (late=1, safe=1, inert='INERT: SAFE NO WORK MEM')\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert b"PREVIOUS BOOT STOPPED EARLY" not in g.dev.diag_cause, g.dev.diag_cause
        assert g.dev.rec_shave_mode == 0, f"CUSA13323 INERT: SAFE NO WORK MEM expected rec_shave_mode=0, got {g.dev.rec_shave_mode}"
        assert g.dev.rec_reg_mode == 1, f"CUSA13323 expected rec_reg_mode=1, got {g.dev.rec_reg_mode}"

    # Case 2: synthetic v2.34 INERT: SAFE NO WORK MEM with safe_state=0 (classic/source/main.c:2177)
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA03694", experimental=True)
        sb.write_cfg(
            "boot-CUSA03694.txt",
            "0.00 [BOOT] 0.00 s (+0.00 s): plugin_load enter: CUSA03694 v2.34 (classic-3buf) fg=1 shave_mode=2 reg_mode=2 pace_order=2\n"
            "5.20 [BOOT] 5.20 s (+5.20 s): safe mode frame 120: refused (NO WORK MEM) -> the game stays native\n",
        )
        sb.write_cfg(
            "trace-CUSA03694.txt",
            "5.20 safe mode: refused at frame 120 (NO WORK MEM)\n"
            "5.20 injection mode 8 (late=1, safe=1, inert='INERT: SAFE NO WORK MEM')\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_shave_mode == 0, f"CUSA03694 INERT: SAFE NO WORK MEM expected rec_shave_mode=0, got {g.dev.rec_shave_mode}"
        assert g.dev.rec_reg_mode == 1

    # Case 3: INERT: HDR/FMT in log while safe_state=1 is present on disk
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg("safe-CUSA06548.state", "1\n")
        sb.write_cfg("boot-CUSA06548.txt", "0.00 [BOOT] 0.00 s: INERT: HDR/FMT 0x88740000\n")
        sb.write_cfg("trace-CUSA06548.txt", "0.10 inert='INERT: HDR/FMT'\n")
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_INERT, g.dev.diag_kind
        assert b"HDR10" in g.dev.diag_cause, g.dev.diag_cause


def test_no_false_is_2b_log_on_3buf_games_with_splash_num2(h: LauncherHarness) -> None:
    # Case 1: CUSA00341 (log cfabd8b5f6) — splash RegisterBuffers num=2 at 0.00s, then num=3 at 17.29s, ngame=3
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA00341", experimental=True)
        sb.write_cfg(
            "boot-CUSA00341.prev.txt",
            "17.29 [BOOT] 17.29 s (+0.02 s): RegisterBuffers enter: handle=1309737216 start=0 num=3\n",
        )
        sb.write_cfg(
            "trace-CUSA00341.txt",
            "0.00 RegisterBuffers handle=1309737216 start=0 num=2\n"
            "0.02 first SubmitAndFlip: count=2 handle=1309737216 index=0 flipMode=1\n"
            "17.29 RegisterBuffers handle=1309737216 start=0 num=3\n",
        )
        sb.write_cfg(
            "crash-CUSA00341.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=574 in_submit=1 reg=1 gv=1 alloc_fail=0 shave=1\n"
            "FG_STATE: active=1 vout_fg=0 two_buffer=0 pcopy=0 ngame=3 nmid=1\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=1 reg_mode=1 pace_order=1\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_buf_sel == BUF_AUTO, f"CUSA00341 3-buf game got false rec_buf_sel={g.dev.rec_buf_sel}"
        assert g.dev.rec_pace_order == 2, f"CUSA00341 3-buf game got false rec_pace_order={g.dev.rec_pace_order}"

    # Case 2: CUSA00918 (log 05a65b3c50) — RegisterBuffers num=2 at 0.00s then num=3 at 14.12s
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA00918", experimental=False)
        sb.write_cfg(
            "boot-CUSA00918.txt",
            "0.00 [BOOT] 0.00 s: RegisterBuffers enter: handle=1 start=0 num=2\n"
            "14.12 [BOOT] 14.12 s: RegisterBuffers enter: handle=1 start=0 num=3\n",
        )
        sb.write_cfg(
            "crash-CUSA00918.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=52 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=1\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=0 reg_mode=1 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_buf_sel == BUF_AUTO, f"CUSA00918 3-buf game got false rec_buf_sel={g.dev.rec_buf_sel}"
        assert g.dev.rec_pace_order == 2, f"CUSA00918 3-buf game got false rec_pace_order={g.dev.rec_pace_order}"

    # Case 2: CUSA10249 (log 472b1bc8fb) — RegisterBuffers num=2 at 0.00s then num=3 at 16.40s, SubmitAndFlip count=2
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA10249", experimental=True)
        sb.write_cfg(
            "boot-CUSA10249.txt",
            "0.00 [BOOT] 0.00 s: RegisterBuffers enter: handle=1 start=0 num=2\n"
            "16.40 [BOOT] 16.40 s: RegisterBuffers enter: handle=1 start=0 num=3\n",
        )
        sb.write_cfg(
            "trace-CUSA10249.txt",
            "0.00 RegisterBuffers handle=1 start=0 num=2\n"
            "0.02 first SubmitAndFlip: count=2 handle=1 index=0 flipMode=1\n"
            "16.40 RegisterBuffers handle=1 start=0 num=3\n",
        )
        sb.write_cfg(
            "crash-CUSA10249.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=48 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=1\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=0 reg_mode=1 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_buf_sel == BUF_AUTO, f"CUSA10249 3-buf game got false rec_buf_sel={g.dev.rec_buf_sel}"
        assert g.dev.rec_pace_order == 2, f"CUSA10249 3-buf game got false rec_pace_order={g.dev.rec_pace_order}"

    # Case 3: Genuine 2-buffer game log (only num=2, no num=3/4) still gets BUF_2BUF
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA90002", experimental=True)
        sb.write_cfg("boot-CUSA90002.txt", "0.00 [BOOT] 0.00 s: RegisterBuffers enter: handle=1 start=0 num=2\n")
        sb.write_cfg("trace-CUSA90002.txt", "0.10 inert: no mid buffers\n")
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_2BUF_NEEDED, g.dev.diag_kind
        assert g.dev.rec_buf_sel == BUF_2BUF, g.dev.rec_buf_sel


def test_advisor_ui_labels_for_zero_shave_and_reg_mode(h: LauncherHarness) -> None:
    # Case 1: DIAG_OOM_BOOT at flips=0 with shave_mode=2 -> rec_shave_mode=0, rec_reg_mode=0
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg(
            "crash-CUSA06548.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x20\n"
            "STAGE:  flips=0 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=0\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=2 reg_mode=2 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OOM_BOOT
        assert g.dev.rec_shave_mode == 0 and g.dev.rec_reg_mode == 0
        assert b"EARLIEST" in g.dev.diag_advice, f"Expected EARLIEST in diag_advice, got {g.dev.diag_advice!r}"
        assert b"ALL BUFFERS" in g.dev.diag_advice, f"Expected ALL BUFFERS in diag_advice, got {g.dev.diag_advice!r}"
        assert b"LATE (F120)" not in g.dev.diag_advice, g.dev.diag_advice
        assert b"DEFER REG" not in g.dev.diag_advice, g.dev.diag_advice
        assert b"EARLIEST" in g.dev.diag_detail and b"ALL BUFFERS" in g.dev.diag_detail, g.dev.diag_detail
        assert b"EARLIEST" in g.dev.step2 and b"ALL BUFFERS" in g.dev.step2, g.dev.step2

    # Case 2: DIAG_BOOT_EARLY at flips=0 with shave_mode=2, alloc_fail=0 -> rec_shave_mode=0, rec_reg_mode=0
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA07408", experimental=True)
        sb.write_cfg(
            "crash-CUSA07408.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x10\n"
            "STAGE:  flips=0 in_submit=0 reg=1 gv=0 alloc_fail=0 shave=0\n"
            "CFG_STATE: fg=1 mode=0 preset=0 shave_mode=2 reg_mode=2 pace_order=2\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_BOOT_EARLY
        assert g.dev.rec_shave_mode == 0 and g.dev.rec_reg_mode == 0
        assert b"EARLIEST" in g.dev.diag_advice and b"ALL BUFFERS" in g.dev.diag_advice, g.dev.diag_advice
        assert b"VALVE ONLY" not in g.dev.diag_advice and b"TOP GROUP" not in g.dev.diag_advice, g.dev.diag_advice
        assert b"EARLIEST" in g.dev.diag_detail and b"ALL BUFFERS" in g.dev.diag_detail, g.dev.diag_detail
        assert b"EARLIEST" in g.dev.step2 and b"ALL BUFFERS" in g.dev.step2, g.dev.step2


def test_third_party_prx_fault_any_module_and_nonzero_afail(h: LauncherHarness) -> None:
    # Case 1: CUSA18534 (log 8a95f0180a) — v2.33 stack trace has (OxagonLite_156.prx+0x87329), exact module name preserved
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA18534", experimental=False)
        sb.write_cfg(
            "crash-CUSA18534.txt",
            "==== VCFG CRASH REPORT v2.33 (CUSA18534, classic-3buf) ====\n"
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x0\n"
            "STAGE:  flips=12 in_submit=0 reg=1 gv=0 alloc_fail=0 shave=1\n"
            "STACK BACKTRACE (RSP):\n"
            "  [rsp+0x10] = 0x12345678 (OxagonLite_156.prx+0x87329)\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_manual == 0, g.dev.rec_manual
        assert b"OxagonLite_156.prx" in g.dev.diag_cause, f"Expected OxagonLite_156.prx in diag_cause, got {g.dev.diag_cause!r}"
        assert b"OxagonLite_156.prx" in g.dev.diag_advice, g.dev.diag_advice

    # Case 2: THIRD_PARTY_PRX_FAULT: module='CustomCheat.prx' with alloc_fail=1 (afail != 0)
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg(
            "crash-CUSA06548.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0xdeadbeef\n"
            "STAGE:  flips=40 in_submit=0 reg=1 gv=0 alloc_fail=1 shave=1\n"
            "THIRD_PARTY_PRX_FAULT: module='CustomCheat.prx' -> SELF-ADAPT skipped (not a VCFG fault)\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_BOOT_EARLY, f"Expected third-party PRX fault even with alloc_fail=1, got {g.dev.diag_kind}"
        assert g.dev.rec_manual == 0, g.dev.rec_manual
        assert b"CustomCheat.prx" in g.dev.diag_cause, g.dev.diag_cause
        assert b"CustomCheat.prx" in g.dev.diag_advice, g.dev.diag_advice
        assert b"CustomCheat.prx" in g.dev.diag_detail, g.dev.diag_detail

    # Case 3: Unlisted third-party PRX in FAULT_ADDR / stack without THIRD_PARTY_PRX_FAULT marker and with alloc_fail=2
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA07408", experimental=True)
        sb.write_cfg(
            "crash-CUSA07408.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x90001234\n"
            "STAGE:  flips=5 in_submit=0 reg=1 gv=0 alloc_fail=2 shave=0\n"
            "FAULT_ADDR: 0x90001234 -> FpsUnlockerMod.prx+0x1234 [seg0 base=0x90000000]\n"
            "  [rsp+0x00] = 0x80001000 (libkernel.sprx+0x1000)\n"
            "  [rsp+0x08] = 0x81002000 (vcfg_classic51.prx+0x2000)\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.rec_manual == 0, g.dev.rec_manual
        assert b"FpsUnlockerMod.prx" in g.dev.diag_cause, g.dev.diag_cause
        assert b"FpsUnlockerMod.prx" in g.dev.diag_advice, g.dev.diag_advice

    # Case 4: Real crash dump (CUSA06548 log 01c316fb35 / CUSA00341 log cfabd8b5f6) with LOADED MODULES listing
    # PS4Util.prx / Il2CppUserAssemblies.prx / game_patch.prx while the fault is in eboot.bin must NOT false-positive
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg(
            "crash-CUSA06548.txt",
            "=== CRASH SIGSEGV (sig=11 code=1) at 31.690s | flips=531 vo_flips=1061 in_submit=0 alloc_fail=1 shave=21 tight=1 ===\n"
            "  FAULT_ADDR: si_addr=0x0000000000000020 (?)\n"
            "  CFG_STATE: fg=1 mode=8 preset=0 shave_mode=2 reg_mode=1 pace_order=2 pcopy_cfg=0 two_buf=0 gv=1\n"
            "  UCONTEXT QWORDS (0..35):\n"
            "    uc[28] (+0x0e0) = 0x000000000462ef87  -> eboot.bin+0x422ef87 (seg0)\n"
            "  STACK BACKTRACE (from RSP=0x7efa5bd20):\n"
            "    [rsp+0x008] 0x0000000004610abc (eboot.bin+0x4210abc (seg0))\n"
            "    [rsp+0x010] 0x0000000802b41100 (PS4Util.prx+0x1100 (seg0))\n"
            "  LOADED MODULES (33):\n"
            "    [ 0] eboot.bin                    seg0=0x400000..0x6ef0000 seg1=0x6ef0000..0xb8f4000\n"
            "    [ 3] PS4Util.prx                  seg0=0x802b4000..0x802b8000 seg1=0x806b4000..0x806b8000\n"
            "    [ 4] Il2CppUserAssemblies.prx     seg0=0x80a00000..0x84000000 seg1=0x84000000..0x85000000\n"
            "    [31] game_patch.prx               seg0=0x8009a8000..0x8009b8000 seg1=0x8009c4000..0x8009c8000\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OOM_BOOT, f"Expected DIAG_OOM_BOOT, got {g.dev.diag_kind} ({g.dev.diag_cause!r})"
        assert g.dev.rec_manual == 1
        assert g.dev.rec_shave_mode == 0


def test_uninstall_and_plugins_ini_preserves_logs_and_foreign_plugins(h: LauncherHarness) -> None:
    with Sandbox(h) as sb:
        g1 = sb.select_game("CUSA06548", experimental=False)
        g2 = sb.select_game("CUSA07408", experimental=True)
        g2.s.fg = 1

        # 1. Populate /data/GoldHEN/plugins with VCFG and foreign plugins
        plug_dir = sb.goldhen / "plugins"
        for vcfg_prx in ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx", "bb_probe.prx"):
            (plug_dir / vcfg_prx).write_bytes(b"VCFG_PRX")
        (plug_dir / "game_patch.prx").write_bytes(b"FOREIGN_PATCH")
        (plug_dir / "GoldHEN_cheat.prx").write_bytes(b"FOREIGN_CHEAT")

        # 2. Populate /data/GoldHEN/plugins.ini with mixed VCFG and foreign sections/lines
        initial_ini = (
            "; GoldHEN plugins.ini header comment\n"
            "[default]\n"
            "/data/GoldHEN/plugins/GoldHEN_cheat.prx\n"
            "[CUSA06548]\n"
            "/data/GoldHEN/plugins/game_patch.prx\n"
            "/data/GoldHEN/plugins/vcfg_classic51.prx\n"
            "[CUSA07408]\n"
            "/data/GoldHEN/plugins/vcfg16.prx\n"
            "[CUSA08519]\n"
            "[CUSA55555]\n"
            "/data/GoldHEN/plugins/vcfg16.prx\n"
            "[CUSA99999]\n"
            "/data/GoldHEN/plugins/AFR.prx\n"
        )
        (sb.goldhen / "plugins.ini").write_text(initial_ini, encoding="utf-8")
        (sb.goldhen / "plugins.ini.vcfg_backup_1700000000").write_text(initial_ini, encoding="utf-8")
        (sb.goldhen / "config.ini").write_text("goldhen_setting=1\n", encoding="utf-8")

        # 3. Populate /data/bb_probe with all non-log VCFG files + subdirectories
        non_log_files = [
            "vcfg_launcher.ini",
            "vcfg_engines.ini",
            "vcfg_buffers.ini",
            "vcfg.ini",
            "config.ini",
            "config-CUSA06548.ini",
            "config-CUSA07408.ini",
            "adapt-CUSA06548.ini",
            "safe-CUSA06548.state",
            "safe-CUSA06548.boot",
            "vcfg_ver_CUSA06548",
            "tile_CUSA06548",
            "state-CUSA06548.ini",
            "debug_log",
            "sent_crashes.ini",
            "cut_blocks_CUSA06548",
            "postfix_CUSA06548",
            "postfix_split_CUSA06548",
            "gridmix_CUSA06548",
            "post_mid_only_CUSA06548",
            "pace_timer_CUSA06548",
            "hud",
            "hud_CUSA06548",
            "inject",
            "gvbias",
            "scan_0.txt",
            "gv_vel_480x270_f32x4.bin",
            "dump_mid.rgba",
            "bench_capture",
            "bench_go",
            "a20_gpu_CUSA07439.csv",
            "profiles/CUSA06548.ini",
            "bench_CUSA06548_1/bench_0001.json",
        ]
        for rel in non_log_files:
            sb.write_cfg(rel, "vcfg_data=1\n")

        # 4. Populate log & kit files in /data/bb_probe that R2x2 MUST ALSO WIPE (owner requirement #6)
        bb_probe_logs_and_kit = [
            "boot-CUSA06548.txt",
            "boot-CUSA06548.prev.txt",
            "trace-CUSA06548.txt",
            "trace-CUSA06548.prev.txt",
            "crash-CUSA06548.txt",
            "voutrace-CUSA06548.txt",
            "discovery2-CUSA06548.log",
            "probe.log",
            "probe.prev.log",
            "telemetry.ini",
            "netpool",
            "gv_scan",
            "cam_cb",
            "mv_fg",
            "depth_fg",
            "physhm_creator.bin",
            "physhm_creator.sig",
            "physhm-d.go",
            "hud_CUSA08519",
        ]
        for rel in bb_probe_logs_and_kit:
            sb.write_cfg(rel, f"LOG_CONTENT_{rel}\n")
        (sb.root / "data" / "vcfg_launcher.log").write_text("launcher log\n", encoding="utf-8")
        (sb.root / "data" / "vcfg_report.txt").write_text("report log\n", encoding="utf-8")
        (sb.root / "data" / "foreign_app.dat").write_text("keep me\n", encoding="utf-8")

        # Run uninstall (R2 twice)
        h.lib.harness_do_clean(ctypes.byref(sb.app))

        # Verify nothing outside /data or /app0 was touched
        assert h.lib.harness_outside_removed() == b""
        assert (sb.root / "data" / "foreign_app.dat").exists()
        assert (sb.goldhen / "config.ini").exists()

        # Verify VCFG .prx and backups are gone, foreign .prx remain
        for vcfg_prx in ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx", "bb_probe.prx"):
            assert not (plug_dir / vcfg_prx).exists(), f"{vcfg_prx} was not deleted"
        assert (plug_dir / "game_patch.prx").exists()
        assert (plug_dir / "GoldHEN_cheat.prx").exists()
        assert not list(sb.goldhen.glob("plugins.ini.vcfg_backup_*"))

        # Verify plugins.ini has NO VCFG lines or empty VCFG sections, and preserves foreign sections/plugins
        cleaned_ini = (sb.goldhen / "plugins.ini").read_text(encoding="utf-8")
        assert "vcfg" not in cleaned_ini and "bb_probe" not in cleaned_ini, cleaned_ini
        assert "[CUSA07408]" not in cleaned_ini, f"Empty VCFG section [CUSA07408] remained:\n{cleaned_ini}"
        assert "[CUSA08519]" not in cleaned_ini, f"Empty VCFG section [CUSA08519] remained:\n{cleaned_ini}"
        assert "[CUSA55555]" not in cleaned_ini, f"Uninstalled VCFG section [CUSA55555] remained:\n{cleaned_ini}"
        assert "[default]\n/data/GoldHEN/plugins/GoldHEN_cheat.prx\n" in cleaned_ini, cleaned_ini
        assert "[CUSA06548]\n/data/GoldHEN/plugins/game_patch.prx\n" in cleaned_ini, cleaned_ini
        assert "[CUSA99999]\n/data/GoldHEN/plugins/AFR.prx\n" in cleaned_ini, cleaned_ini

        # Verify EVERYTHING in /data/bb_probe (non-logs, logs, kit, subdirs) was wiped, leaving only vcfg_off!
        for rel in non_log_files + bb_probe_logs_and_kit:
            assert not (sb.cfgdir / rel).exists(), f"File in /data/bb_probe was not wiped by R2x2: {rel}"
        assert not (sb.cfgdir / "profiles").exists(), "profiles/ directory was not removed"
        assert not (sb.cfgdir / "bench_CUSA06548_1").exists(), "bench_CUSA06548_1/ directory was not removed"
        remaining = [p.name for p in sb.cfgdir.iterdir()]
        assert remaining == ["vcfg_off"], f"Expected only vcfg_off in /data/bb_probe after R2x2, got {remaining}"

        # Verify files outside /data/bb_probe are untouched
        assert (sb.root / "data" / "vcfg_launcher.log").exists(), "vcfg_launcher.log was deleted!"
        assert (sb.root / "data" / "vcfg_report.txt").exists(), "vcfg_report.txt was deleted!"

        # Verify plugin_state() is 0 (NOT INSTALLED) and turned-off marker is set
        assert h.lib.harness_plugin_state() == 0
        assert h.lib.harness_is_off() == 1
        assert g1.dev.manual_mode == 0

        # Verify sync_bb_kit at next launcher startup restores all 10 kit files automatically!
        h.lib.harness_sync_bb_kit(ctypes.byref(sb.app))
        for kit_name in (
            "physhm_creator.bin",
            "physhm_creator.sig",
            "physhm-d.go",
            "netpool",
            "gv_scan",
            "cam_cb",
            "mv_fg",
            "depth_fg",
            "hud_CUSA08519",
            "debug_log",
        ):
            assert (sb.cfgdir / kit_name).exists(), f"sync_bb_kit did not restore {kit_name} on next launch"


def test_turned_off_banner_and_no_save_while_off(h: LauncherHarness) -> None:
    """Scenario: wipe all -> install new PKG -> launch new launcher while /data/bb_probe/vcfg_off exists."""
    with Sandbox(h) as sb:
        sb.select_game("CUSA06548", experimental=False)
        h.lib.harness_do_install(ctypes.byref(sb.app))
        assert h.lib.harness_plugin_state() == 1

        # 1. User wipes VCFG (leaves /data/bb_probe/vcfg_off)
        h.lib.harness_do_clean(ctypes.byref(sb.app))
        assert h.lib.harness_is_off() == 1
        assert h.lib.harness_plugin_state() == 0
        assert (sb.cfgdir / "vcfg_off").exists()

        # 2. User installs new PKG (updates /app0/plugins/*.prx) and launches fresh App instance
        for prx in ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx"):
            (sb.root / "app0" / "plugins" / prx).write_bytes(f"NEW_VER_{prx}".encode("ascii") * 64)
        fresh_app = App()
        h.lib.harness_init_app(ctypes.byref(fresh_app))
        h.lib.harness_startup(ctypes.byref(fresh_app))

        # Marker must NOT be auto-removed on startup, and .prx must remain uninstalled
        assert h.lib.harness_is_off() == 1
        assert h.lib.harness_plugin_state() == 0
        for prx in ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx"):
            assert not (sb.goldhen / "plugins" / prx).exists()

        # 3. Prominent "VCFG IS TURNED OFF" banner must be drawn on ALL tabs (01 GAMES, 02 DEFAULTS, 03 OVERLAY, 04 PLUGIN, 05 DEV)
        for tab, detail, dev_exp in [
            (TAB_GAMES, 0, 0),
            (TAB_GAMES, 1, 0),
            (TAB_DEFAULTS, 0, 0),
            (TAB_OVERLAY, 0, 0),
            (TAB_INSTALL, 0, 0),
            (TAB_DEV, 0, 0),
            (TAB_DEV, 0, 1),
        ]:
            drawn = h.draw_screen(fresh_app, tab, detail, dev_exp)
            assert "VCFG IS TURNED OFF" in drawn and "PLUGIN" in drawn, (
                f"Tab {tab} (detail={detail}, dev_expand={dev_exp}) missing turned-off banner:\n{drawn}"
            )

        # 4. Triggering ACT_SAVE (or save_settings / do_apply_advice / do_reset_dev) while off must NOT write game configs
        h.lib.harness_dispatch_act(ctypes.byref(fresh_app), ACT_SAVE)
        h.lib.harness_do_apply_advice(ctypes.byref(fresh_app))
        h.lib.harness_do_reset_dev(ctypes.byref(fresh_app))
        assert not (sb.cfgdir / "vcfg_launcher.ini").exists(), "vcfg_launcher.ini was written while VCFG is turned off!"
        assert not (sb.cfgdir / "config-CUSA06548.ini").exists(), "config-CUSA06548.ini was written while VCFG is turned off!"
        assert not (sb.cfgdir / "vcfg.ini").exists(), "vcfg.ini was written while VCFG is turned off!"
        assert not (sb.cfgdir / "vcfg_engines.ini").exists(), "vcfg_engines.ini was written while VCFG is turned off!"
        assert not (sb.cfgdir / "vcfg_buffers.ini").exists(), "vcfg_buffers.ini was written while VCFG is turned off!"
        assert b"VCFG IS TURNED OFF" in fresh_app.status, f"Expected turned-off status, got {fresh_app.status!r}"

        # 5. Pressing Cross on 04 PLUGIN (ACT_INSTALL) enables VCFG, clears vcfg_off, installs .prx, writes configs, and removes banner
        h.lib.harness_dispatch_act(ctypes.byref(fresh_app), ACT_INSTALL)
        assert h.lib.harness_is_off() == 0
        assert h.lib.harness_plugin_state() == 1
        assert (sb.cfgdir / "vcfg_launcher.ini").exists()
        assert (sb.cfgdir / "config-CUSA06548.ini").exists()
        drawn_after = h.draw_screen(fresh_app, TAB_GAMES, 0, 0)
        assert "VCFG IS TURNED OFF" not in drawn_after, f"Banner still shown after ACT_INSTALL:\n{drawn_after}"


def test_reset_and_advice_clear_b30_shq_and_auto_preserves_post_mid_3(h: LauncherHarness) -> None:
    """Task T5.3 (Risk 2):
    - do_reset_dev and do_apply_advice must reset below30 (b30) and shallow_queue (shq).
    - save_settings in AUTO mode (manual_mode=0) must not overwrite post_mid=3 set in config-<TITLE>.ini.
    """
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        g.s.b30 = 1
        g.s.shq = 1
        g.dev.manual_mode = 1
        g.dev.shave_mode = 1
        h.lib.harness_do_reset_dev(ctypes.byref(sb.app))
        assert g.s.b30 == 0 and g.s.shq == 0, f"do_reset_dev did not clear b30/shq: b30={g.s.b30}, shq={g.s.shq}"
        cfg_txt = (sb.cfgdir / "config-CUSA06548.ini").read_text(encoding="utf-8")
        assert "below30=0\n" in cfg_txt and "shallow_queue=0\n" in cfg_txt, cfg_txt

        # do_apply_advice on a crash log with b30=1, shq=1
        g.s.b30 = 1
        g.s.shq = 1
        sb.write_cfg(
            "crash-CUSA06548.txt",
            "SIGNAL: 11 (SIGSEGV) si_code=1 fault_addr=0x20\n"
            "STAGE:  flips=50 in_submit=1 reg=1 gv=0 alloc_fail=0 shave=0\n",
        )
        h.lib.harness_do_apply_advice(ctypes.byref(sb.app))
        assert g.s.b30 == 0 and g.s.shq == 0, f"do_apply_advice did not clear b30/shq: b30={g.s.b30}, shq={g.s.shq}"
        cfg_txt = (sb.cfgdir / "config-CUSA06548.ini").read_text(encoding="utf-8")
        assert "below30=0\n" in cfg_txt and "shallow_queue=0\n" in cfg_txt, cfg_txt

        # do_apply_advice when rec_applied is already 1, but b30/shq was enabled
        (sb.cfgdir / "crash-CUSA06548.txt").unlink()
        h.lib.harness_do_reset_dev(ctypes.byref(sb.app))
        g.s.b30 = 1
        g.s.shq = 1
        h.lib.harness_do_apply_advice(ctypes.byref(sb.app))
        assert g.s.b30 == 0 and g.s.shq == 0, f"do_apply_advice skipped clearing b30/shq when rec_applied=1"

        # post_mid=3 set manually in config-<TITLE>.ini with manual_mode=0 must survive load_settings + save_settings
        sb.write_cfg(
            "config-CUSA06548.ini",
            "framegen=1\npreset=0\nsharpness=40\nenhance=1\noverlay=0\nmanual_mode=0\npost_mid=3\n",
        )
        h.lib.harness_load_settings(ctypes.byref(sb.app))
        assert g.dev.manual_mode == 0, g.dev.manual_mode
        assert g.dev.post_mid == 3, f"load_settings dropped post_mid=3 in AUTO mode: got {g.dev.post_mid}"
        g.s.sharp = 30
        h.lib.harness_save_settings(ctypes.byref(sb.app))
        cfg_txt = (sb.cfgdir / "config-CUSA06548.ini").read_text(encoding="utf-8")
        assert "manual_mode=0\n" in cfg_txt and "post_mid=3\n" in cfg_txt, (
            f"save_settings in AUTO mode clobbered post_mid=3:\n{cfg_txt}"
        )

        # Even if post_mid=3 was written to config-<TITLE>.ini on disk while g.dev.post_mid==0 in RAM, save_settings in AUTO preserves it
        g.dev.post_mid = 0
        sb.write_cfg(
            "config-CUSA06548.ini",
            "framegen=1\npreset=0\nsharpness=30\nenhance=1\noverlay=0\nmanual_mode=0\npost_mid=3\n",
        )
        h.lib.harness_save_settings(ctypes.byref(sb.app))
        cfg_txt = (sb.cfgdir / "config-CUSA06548.ini").read_text(encoding="utf-8")
        assert "post_mid=3\n" in cfg_txt, f"save_settings overwrote disk post_mid=3:\n{cfg_txt}"


def test_do_install_clears_t4_markers_while_normal_startup_keeps_them(h: LauncherHarness) -> None:
    """Task T5.4 (Risk 3):
    - do_install() (PKG install/update) must clean stale T4 opt-in marker files (shave14_, monev_, iolazy_, nospin_, tracelite_, quietlog_)
      alongside adapt-, safe-, tile_, etc.
    - When the plugin is already installed (plugin_state == 1), launching the app (harness_startup) must NOT delete opt-in markers placed
      manually by the user for testing.
    """
    t4_markers = [
        "shave14_CUSA06548",
        "monev_CUSA06548",
        "iolazy_CUSA06548",
        "nospin_CUSA06548",
        "tracelite_CUSA06548",
        "quietlog_CUSA06548",
    ]
    with Sandbox(h) as sb:
        sb.select_game("CUSA06548", experimental=False)
        for m in t4_markers:
            sb.write_cfg(m, "1\n")
        sb.write_cfg("trace-CUSA06548.txt", "VCFG trace\n")

        # 1. PKG install / update runs do_install() and clears stale markers from previous install
        h.lib.harness_do_install(ctypes.byref(sb.app))
        for m in t4_markers:
            assert not (sb.cfgdir / m).exists(), f"do_install() did not clean stale marker {m}"
        assert (sb.cfgdir / "trace-CUSA06548.txt").exists(), "do_install() removed trace log!"

        # 2. User places opt-in markers manually while plugin is installed (plugin_state == 1):
        #    normal app startup must keep them intact.
        assert h.lib.harness_plugin_state() == 1
        for m in t4_markers:
            sb.write_cfg(m, "1\n")
        h.lib.harness_startup(ctypes.byref(sb.app))
        for m in t4_markers:
            assert (sb.cfgdir / m).exists(), f"Normal startup unexpectedly deleted user opt-in marker {m}"


def test_advisor_quietlog_without_cadence_does_not_claim_healthy(h: LauncherHarness) -> None:
    """Task T5.5 (Risk 1):
    When trace-<TITLE>.txt has no CADENCE line (e.g. under quietlog), Advisor must not silently report DIAG_OK
    ("LAST SESSION RAN NORMALLY"), and instead show that the trace log is truncated (quietlog).
    When CADENCE is present and healthy, DIAG_OK is still reported.
    """
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA06548", experimental=False)
        sb.write_cfg(
            "trace-CUSA06548.txt",
            "VCFG trace\nversion: 2.35\nengine: classic\ntitle: CUSA06548\n"
            "---- first lines ----\n"
            "0.50 cpu cuts: monev=0 iolazy=0 nospin=0 tracelite=0 quietlog=1\n"
            "5.00 mode4 #1: flip submitted\n"
            "---- end of trace ----\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind != DIAG_OK, f"Expected non-DIAG_OK when CADENCE is absent (quietlog), got {g.dev.diag_kind} ({g.dev.diag_cause!r})"
        assert b"QUIETLOG" in g.dev.diag_cause.upper() or b"QUIETLOG" in g.dev.diag_detail.upper(), (
            f"Expected quietlog notice, got cause={g.dev.diag_cause!r} detail={g.dev.diag_detail!r}"
        )

        # With CADENCE present and healthy, DIAG_OK is reported as usual:
        sb.write_cfg(
            "trace-CUSA06548.txt",
            "VCFG trace\nversion: 2.35\nengine: classic\ntitle: CUSA06548\n"
            "---- first lines ----\n"
            "5.00 mode4 #1: flip submitted\n"
            "10.00 CADENCE: 300 real, 300 mids shown | pace timeouts 0, missed 0\n"
            "---- end of trace ----\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OK, f"Expected DIAG_OK when CADENCE is present, got {g.dev.diag_kind}"
        assert b"LAST SESSION RAN NORMALLY" in g.dev.diag_cause, g.dev.diag_cause


def test_summarize_strips_trailing_spaces_on_tracelite_header(h: LauncherHarness) -> None:
    """Task T5.6 (Risk 5):
    summarize() must strip trailing spaces from fixed-width tracelite header fields ("seconds since start: %-10llu").
    """
    tracelite_sample = (
        "VCFG trace\n"
        "version: 2.35\n"
        "engine: classic\n"
        "title: CUSA18723\n"
        "firmware: 13.508.001\n"
        "log lines: 25        \n"
        "seconds since start: 42        \n"
        "---- first lines ----\n"
        "0.01 first SubmitAndFlip\n"
        "0.02 gpu_init: ok\n"
        "1.00 mode4 #1\n"
        "---- end of trace ----\n"
    )
    out = h.summarize("CUSA18723", "current", tracelite_sample)
    assert "| seconds since start: 42 | first frame yes" in out, f"Trailing spaces not stripped in summarize():\n{out!r}"


def test_options_effective_inert_does_not_false_positive_advisor_or_summarize(h: LauncherHarness) -> None:
    """PR #29 integration check:
    1. 'options effective:' lines with non-FG inert tokens (e.g. below30=on(inert: no 2nd buffer) or
       shallow_queue=on(inert: no timer pacing)) must NOT trigger DIAG_2BUF_NEEDED in refresh_dev_status()
       or mark FG frames as 'no' / emit a false 'reason?' line in summarize().
    2. When 'options effective:' explicitly has 'framegen=on(inert: ...)', both Advisor and summarize()
       still treat framegen as inert.
    """
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA90003", experimental=True)
        sb.write_cfg("boot-CUSA90003.txt", "0.00 [BOOT] 0.00 s: RegisterBuffers enter: handle=1 start=0 num=2\n")
        sb.write_cfg(
            "trace-CUSA90003.txt",
            "0.01 options effective: framegen=on(ready: starting) preset=quality below30=on(inert: no 2nd buffer) "
            "shallow_queue=on(inert: no timer pacing) game_vectors=on(ready: fg starting) hud_protect=1(ready: fg starting) | init\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind != DIAG_2BUF_NEEDED, (
            f"Non-FG inert token on options effective line falsely triggered DIAG_2BUF_NEEDED: {g.dev.diag_cause!r}"
        )

        # If framegen itself is inert on options effective line, DIAG_2BUF_NEEDED does trigger on 2-buf log:
        sb.write_cfg(
            "trace-CUSA90003.txt",
            "2.00 options effective: framegen=on(inert: no mbuf) preset=quality | frame 120\n",
        )
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_2BUF_NEEDED, f"Expected DIAG_2BUF_NEEDED when framegen=on(inert: ...), got {g.dev.diag_kind}"

    # Check summarize() on Mode 8 trace with non-FG inert options on options effective line:
    mode8_active_trace = (
        "VCFG trace\n"
        "version: 2.36\n"
        "seconds since start: 60\n"
        "0.01 first SubmitAndFlip\n"
        "0.02 gpu_init: ok\n"
        "0.03 2 extra buffer(s)\n"
        "0.05 options effective: framegen=on(active) preset=quality below30=on(inert: no 2nd buffer) shallow_queue=on(inert: no timer pacing)\n"
        "1.00 inject #1: count=1\n"
        "---- end of trace ----\n"
    )
    out_active = h.summarize("CUSA18723", "current", mode8_active_trace)
    assert "FG frames yes" in out_active, f"summarize() falsely reported FG frames no on non-FG inert option:\n{out_active}"
    assert "reason?" not in out_active, f"summarize() emitted false reason? for non-FG inert option:\n{out_active}"

    mode8_fg_inert_trace = mode8_active_trace.replace("framegen=on(active)", "framegen=on(inert: 60 fps game)")
    out_inert = h.summarize("CUSA18723", "current", mode8_fg_inert_trace)
    assert "FG frames no" in out_inert, f"summarize() missed framegen=on(inert: ...):\n{out_inert}"
    assert "reason? 0.05 options effective: framegen=on(inert: 60 fps game)" in out_inert, out_inert


def test_default_mapping_all_games_and_beta_zip_server_roundtrip(h: LauncherHarness) -> None:
    """Verify:
    1. Experimental installed games default to fg=1 and get explicit [CUSAxxxxx] sections;
       [default] is NEVER written (GoldHEN loads [default] into non-games AND on top of [CUSAxxxxx]),
       and any stale beta2 VCFG line inside [default] triggers plugin_state()==2 and is stripped cleanly.
    2. Switching an installed game OFF removes its [CUSAxxxxx] section without leaving empty headers.
    3. BETA: send logs builds a valid Deflate .zip excluding pairs-*.bin and .old/.prev,
       and tools/telemetry_server/vcfg_server.py accepts & stores the binary .zip per console_id.
    """
    import io
    import threading
    import urllib.request
    import zipfile

    sys.path.insert(0, str(ROOT / "tools" / "telemetry_server"))
    import vcfg_server  # type: ignore

    with Sandbox(h) as sb:
        g_exp = sb.select_game("CUSA91234", experimental=True)
        assert g_exp.s.fg == 1, "Experimental games must default to fg=1 in open beta"
        h.lib.harness_do_install(ctypes.byref(sb.app))
        assert (sb.cfgdir / "egomo").read_text(encoding="utf-8").strip() == "0", "bb_probe/egomo must be synced with '0' (owner 2026-12-01: camera ego-motion vectors off by default)"
        ini_on = (sb.goldhen / "plugins.ini").read_text(encoding="utf-8")
        assert "[default]" not in ini_on, f"[default] must never be written by VCFG:\n{ini_on}"
        assert ini_on.count("[CUSA91234]\n/data/GoldHEN/plugins/vcfg_classic51.prx\n") == 1, ini_on
        assert ini_on.count("[CUSA08519]\n/data/GoldHEN/plugins/vcfg_classic51.prx\n") == 1, ini_on
        assert h.lib.harness_plugin_state() == 1

        # Simulate leftover beta2 [default] with vcfg_classic51.prx -> plugin_state() must report 2 (NEEDS UPDATE)
        # and ini_update / do_install must strip it and drop empty [default], while keeping foreign [default] lines.
        (sb.goldhen / "plugins.ini").write_text(
            ini_on + "[default]\n/data/GoldHEN/plugins/vcfg_classic51.prx\n",
            encoding="utf-8",
        )
        assert h.lib.harness_plugin_state() == 2, "Stale VCFG in [default] must trigger plugin_state()==2"
        migrated = h.ini_update(sb.app, (sb.goldhen / "plugins.ini").read_text(encoding="utf-8"), 1)
        assert "[default]" not in migrated, f"Empty stale [default] was not dropped:\n{migrated}"
        assert migrated.count("[CUSA91234]\n") == 1, migrated

        foreign_def = h.ini_update(
            sb.app,
            migrated + "[default]\n/data/GoldHEN/plugins/GoldHEN_cheat.prx\n/data/GoldHEN/plugins/vcfg_classic51.prx\n",
            1,
        )
        assert "[default]\n/data/GoldHEN/plugins/GoldHEN_cheat.prx\n" in foreign_def, foreign_def
        assert "GoldHEN_cheat.prx\n/data/GoldHEN/plugins/vcfg" not in foreign_def, foreign_def

        # Turn CUSA91234 off -> its section is omitted cleanly (no empty [CUSA91234] header)
        g_exp.s.fg = 0
        out_off = h.ini_update(sb.app, migrated, 1)
        assert "[CUSA91234]" not in out_off, out_off

        # Populate /data/bb_probe with valid beta logs AND excluded files
        sb.write_cfg("scan-CUSA08519.txt", "scan line " * 120 + "\n")
        sb.write_cfg("trace-CUSA91234.txt", "trace line " * 80 + "\n")
        sb.write_cfg("boot-CUSA91234.txt", "boot stage\n")
        sb.write_cfg("netpool-CUSA08519.txt", "netpool ok\n")
        sb.write_cfg("gvcache-CUSA08519.txt", "cam slot=3\n")
        sb.write_cfg("evpack-CUSA91234-01.00-a.bin", b"\x56\x43\x46\x47" * 512)
        sb.write_cfg("profile-CUSA91234-01.00.bin", b"\x01\x02\x03\x04" * 256)
        # Privacy filter: every admitted non-.bin/.done file is filtered, .bin stays byte-identical
        # bytes, not text: write_text would put CRLF on a Windows host, the console's files have LF
        sb.write_cfg("scan-x.txt", b"keep line\npad poll: user 7\nhost 192.168.1.23 up\n")
        sb.write_cfg("gvcache-x.dat", b"uid=12345\npeer 10.20.30.40:99\nok\n")
        raw_bin = b"\x00\xffuid=1\n10.20.30.40\n\x80\x81"
        sb.write_cfg("evpack-x-01.00-a.bin", raw_bin)
        # Excluded files:
        sb.write_cfg("pairs-CUSA91234-01.00.bin", b"\xFF" * 1024)
        sb.write_cfg("trace-CUSA91234.prev.txt", "prev trace\n")
        sb.write_cfg("scan-CUSA08519.old.txt", "old scan\n")
        sb.write_cfg("probe.prev.log", "prev log\n")

        ndiag = ctypes.c_int(0)
        csv_buf = ctypes.create_string_buffer(256)
        name_buf = ctypes.create_string_buffer(128)
        rc = h.lib.harness_build_beta_zip(
            b"a1b2c3d4",
            b"/data/test_beta.zip",
            ctypes.byref(ndiag),
            csv_buf,
            256,
            name_buf,
            128,
        )
        assert rc == 0, f"build_beta_zip failed: rc={rc}"
        assert ndiag.value >= 7, ndiag.value
        assert csv_buf.value == b"CUSA08519,CUSA91234", csv_buf.value
        cur_ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        zname = name_buf.value.decode("utf-8")
        assert zname.startswith("vcfg_a1b2c3d4_") and zname.endswith(f"_v{cur_ver}_CUSA08519-CUSA91234.zip"), zname

        zip_bytes = (sb.root / "data" / "test_beta.zip").read_bytes()
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            assert zf.testzip() is None, "CRC / Deflate stream check failed in Python zipfile!"
            members = set(zf.namelist())
            assert "manifest.txt" in members
            assert "scan-CUSA08519.txt" in members
            assert "evpack-CUSA91234-01.00-a.bin" in members
            assert "profile-CUSA91234-01.00.bin" in members
            assert not any(m.startswith("pairs-") for m in members), members
            assert not any(".old" in m or ".prev" in m for m in members), members
            assert zf.read("scan-CUSA08519.txt").decode("utf-8").startswith("scan line ")
            scan_x = zf.read("scan-x.txt").decode("utf-8")
            assert "pad poll: user" not in scan_x and "192.168.1.23" not in scan_x, scan_x
            assert "host xxx.xxx.x.xx up\n" in scan_x and "keep line\n" in scan_x, scan_x
            assert "(1 private line left out)" in scan_x, scan_x
            gv_x = zf.read("gvcache-x.dat").decode("utf-8")
            assert "uid=" not in gv_x and "10.20.30.40" not in gv_x and "peer xx.xx.xx.xx:99\n" in gv_x, gv_x
            assert zf.read("evpack-x-01.00-a.bin") == raw_bin

        # HTTP POST round-trip to vcfg_server.py
        srv_dir = sb.root / "vps_reports"
        srv_dir.mkdir(parents=True, exist_ok=True)
        srv = vcfg_server.ThreadedHTTPServer(("127.0.0.1", 0), vcfg_server.TelemetryHandler, data_dir=str(srv_dir))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/report",
                data=zip_bytes,
                headers={
                    "Content-Type": "application/zip",
                    "X-VCFG-Kind": "beta_logs",
                    "X-VCFG-Console": "a1b2c3d4",
                    "X-VCFG-Titles": "CUSA08519,CUSA91234",
                    "X-VCFG-Version": cur_ver,
                    "X-VCFG-Filename": zname,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp_body = resp.read().decode("utf-8")
                assert resp.status == 200 and "OK #" in resp_body, resp_body
        finally:
            srv.shutdown()
            srv.server_close()

        saved_zips = list((srv_dir / "beta" / "a1b2c3d4").glob("*.zip"))
        assert len(saved_zips) == 1, saved_zips
        assert saved_zips[0].read_bytes() == zip_bytes
        assert (saved_zips[0].parent / (saved_zips[0].name + ".meta.txt")).exists()


def test_plugins_ini_unmap_is_logged_and_undetected_titles_kept(h: LauncherHarness) -> None:
    """FG off still unmaps a title, but each section a plugins.ini write adds or removes is logged with its reason,
    and the GAMES tab says the plugin will not load. A title outside k_sup / the games list keeps its section while
    the startup scan saw its folder or could not list /user/app; it is dropped only when confirmed uninstalled."""
    P = "/data/GoldHEN/plugins/"
    old_ini = (
        f"[CUSA08519]\n{P}vcfg_classic51.prx\n"
        f"[CUSA70001]\n{P}game_patch.prx\n{P}vcfg_classic51.prx\n"
        f"[CUSA70002]\n{P}vcfg16.prx\n"
        f"[CUSA99999]\n{P}AFR.prx\n"
    )
    with Sandbox(h) as sb:
        g_off = sb.select_game("CUSA08519", experimental=False)
        g_off.s.fg = 0
        sb.select_game("CUSA91234", experimental=True)
        try:
            # the scan listed /user/app and saw CUSA70001 (installed, missed by load_meta); CUSA70002 is gone
            h.lib.harness_seen_reset(1)
            h.lib.harness_seen_add(b"CUSA70001")
            out = h.ini_update(sb.app, old_ini, 1)
            ev = h.lib.harness_ini_events().decode("utf-8")
            assert "[CUSA08519]" not in out, out
            assert f"[CUSA70001]\n{P}game_patch.prx\n{P}vcfg_classic51.prx\n" in out, out
            assert "[CUSA70002]" not in out, out
            assert f"[CUSA99999]\n{P}AFR.prx\n" in out, out
            assert f"[CUSA91234]\n{P}vcfg_classic51.prx\n" in out, out
            assert "plugins.ini: CUSA08519 UNMAPPED (fg off)\n" in ev, ev
            assert "plugins.ini: CUSA70002 UNMAPPED (not installed)\n" in ev, ev
            assert "plugins.ini: CUSA91234 MAPPED vcfg_classic51.prx\n" in ev, ev
            assert "CUSA70001" not in ev and "CUSA99999" not in ev, ev
            # a second write changes nothing and logs nothing
            assert h.ini_update(sb.app, out, 1) == out
            assert h.lib.harness_ini_events() == b"", h.lib.harness_ini_events()

            # /user/app could not be listed: nothing is confirmed uninstalled, CUSA70002 keeps its line
            h.lib.harness_seen_reset(0)
            out2 = h.ini_update(sb.app, old_ini, 1)
            assert f"[CUSA70002]\n{P}vcfg16.prx\n" in out2, out2
            assert "CUSA70002" not in h.lib.harness_ini_events().decode("utf-8")

            # the startup listings (seen_listing): internal /user/app and /user/appmeta must list; a missing
            # /user/appmeta/external (ENOENT) means no extended-storage title, any other failure trusts nothing
            import errno as _errno
            for appmeta, ext, gone in (((1, 0), (1, 0), True), ((1, 0), (0, _errno.ENOENT), True),
                                       ((0, _errno.ENOENT), (1, 0), False), ((0, _errno.EIO), (1, 0), False),
                                       ((1, 0), (0, _errno.EACCES), False), ((1, 0), (0, _errno.EIO), False)):
                h.lib.harness_seen_reset(0)
                h.lib.harness_seen_listing(0, 1, 0)
                h.lib.harness_seen_listing(1, *appmeta)
                h.lib.harness_seen_listing(2, *ext)
                h.lib.harness_seen_add(b"CUSA70001")
                o = h.ini_update(sb.app, old_ini, 1)
                assert ("[CUSA70002]" not in o) == gone, (appmeta, ext, o)
            h.lib.harness_seen_reset(0)
            h.lib.harness_seen_listing(0, 0, _errno.EIO)   # internal /user/app not listed
            h.lib.harness_seen_listing(1, 1, 0)
            h.lib.harness_seen_listing(2, 1, 0)
            assert "[CUSA70002]" in h.ini_update(sb.app, old_ini, 1)

            # a kept section whose lines of ours exceed the buffer says so in the log
            h.lib.harness_seen_reset(1)
            h.lib.harness_seen_add(b"CUSA70001")
            many = "".join(f"{P}vcfg16.prx\n" for _ in range(40))
            o = h.ini_update(sb.app, f"[CUSA70001]\n{many}", 1)
            assert f"[CUSA70001]\n{P}vcfg16.prx\n" in o, o
            assert "plugins.ini: CUSA70001 KEPT, plugin lines truncated\n" in h.lib.harness_ini_events().decode("utf-8")

            # more events than the buffer holds: one marker at the end
            big = "".join(f"[CUSA{80000 + i:05d}]\n{P}vcfg16.prx\n" for i in range(1500))
            h.ini_update(sb.app, big, 1)
            ev = h.lib.harness_ini_events().decode("utf-8")
            assert ev.endswith("plugins.ini: ... more events not logged\n"), ev[-200:]
            assert ev.count("more events not logged") == 1

            # do_ini writes the reasons to /data/vcfg_launcher.log
            h.lib.harness_seen_reset(1)
            h.lib.harness_seen_add(b"CUSA70001")
            log = sb.root / "data" / "vcfg_launcher.log"
            h.lib.harness_set_log(str(log).encode("utf-8"))
            (sb.goldhen / "plugins.ini").write_text(old_ini, encoding="utf-8")
            assert h.lib.harness_do_ini(ctypes.byref(sb.app), 1) == 0
            h.lib.harness_set_log(None)
            text = log.read_text(encoding="utf-8")
            assert "plugins.ini: CUSA08519 UNMAPPED (fg off)\n" in text, text
            assert "plugins.ini: CUSA70002 UNMAPPED (not installed)\n" in text, text
            assert "[CUSA70001]" in (sb.goldhen / "plugins.ini").read_text(encoding="utf-8")
        finally:
            h.lib.harness_set_log(None)
            h.lib.harness_seen_reset(0)

        # GAMES tab: the FG-off title says its plugin will not load
        idx = next(i for i in range(sb.app.ngames) if sb.app.games[i].id == b"CUSA08519")
        sb.app.sel = idx
        assert "FG OFF/NO PLUGIN" in h.draw_screen(sb.app, TAB_GAMES, 0, 0)
        assert "NATIVE, PLUGIN NOT LOADED" in h.draw_screen(sb.app, TAB_GAMES, 1, 0)
        # a testing title (no plugin mapped) does not claim 60 FROM 30 on its detail panel, even with FG on
        sb.app.games[idx].testing = 1
        sb.app.games[idx].s.fg = 1
        d = h.draw_screen(sb.app, TAB_GAMES, 1, 0)
        assert "NATIVE, PLUGIN NOT LOADED" in d and "FROM 30" not in d, d
        sb.app.games[idx].testing = 0
        assert "FROM 30" in h.draw_screen(sb.app, TAB_GAMES, 1, 0)

    _check_card_labels_fit()


def _check_card_labels_fit() -> None:
    """Every status label of a GAMES card fits left of the 30/60 number, measured with the real fonts and ui.c."""
    import re
    app_src = APP_C.read_text(encoding="utf-8")
    card = app_src[app_src.index("static void draw_card("):app_src.index("static void draw_games(")]
    assert "int p = 22" in card and "w = 403" in app_src, "card geometry changed: update this check"
    labels = sorted(set(re.findall(r'cat\(lab, "([^"]+)"\)', card)))
    assert "FG OFF/NO PLUGIN" in labels, labels
    fonts = ROOT / "launcher" / "assets" / "fonts"
    with tempfile.TemporaryDirectory(prefix="vcfg_tw_") as td:
        c = Path(td) / "tw.c"
        c.write_text(
            '#include <stdio.h>\n#include <stdlib.h>\n#include "ui.h"\n'
            "static unsigned char *rd(const char *p) { FILE *f = fopen(p, \"rb\"); if (!f) return 0; fseek(f, 0, 2);"
            " long n = ftell(f); rewind(f); unsigned char *b = malloc((size_t)n);"
            " if (fread(b, 1, (size_t)n, f) != (size_t)n) b = 0; fclose(f); return b; }\n"
            "int main(int argc, char **argv) { Arena ar = { malloc(8 << 20), 8 << 20, 0 }; Face mono, num;\n"
            " unsigned char *m = rd(argv[1]), *d = rd(argv[2]);\n"
            " if (!m || !d || !face_init(&mono, m, 25, &ar) || !face_init(&num, d, 80, &ar)) return 2;\n"
            ' printf("%d\\n", text_width(&num, "30", -3));\n'
            ' for (int i = 3; i < argc; i++) printf("%d\\n", text_width(&mono, argv[i], 1));\n return 0; }\n',
            encoding="utf-8")
        exe = Path(td) / ("tw.exe" if os.name == "nt" else "tw")
        cmd = [_find_clang(), "-O1", "-w", "-I", str(ROOT / "launcher" / "src"), str(c), str(ROOT / "launcher" / "src" / "ui.c"), "-o", str(exe)]
        if os.name == "nt":
            cmd += ["--target=x86_64-pc-windows-msvc", "-D_CRT_SECURE_NO_WARNINGS"]
        else:
            cmd += ["-lm"]
        subprocess.run(cmd, check=True)
        out = subprocess.run([str(exe), str(fonts / "JetBrainsMono-Medium.ttf"), str(fonts / "InterDisplay-Medium.ttf"), *labels],
                             check=True, capture_output=True, text=True).stdout.split()
    room = 403 - 2 * 22 - int(out[0]) - 8   # card width, both paddings, the number, a gap
    for lab, wid in zip(labels, out[1:]):
        assert int(wid) <= room, f"card label {lab!r} is {wid} px, only {room} px fit"


def test_beta_upload_retry_eagain_partial_progress_and_archive_pruning(h: LauncherHarness) -> None:
    """Verify:
    1. Archive shrinking keeps only the latest-session profile-*.bin, keeps ALL evpack-* files,
       excludes .old/.prev/.bak/.tmp/scan_raw_*, omits legacy scan_0.txt when scan-CUSA*.txt exists,
       deduplicates large (>= 8 KB) content-identical non-evpack files, and middle-truncates >2 MB text logs.
    2. Upload loop keeps O_NONBLOCK enabled, retries cleanly across partial send() chunks, EAGAIN, and EINTR,
       reads fragmented HTTP responses, and emits monotonic SENDING % progress frames up to 100%.
    3. Permanent socket stall aborts cleanly with NET ERR -8 once the 180 s overall deadline expires.
    """
    import io
    import re
    import zipfile

    with Sandbox(h) as sb:
        t_now = 1_760_000_000
        # Latest session is CUSA00207 at t_now
        p_probe = sb.write_cfg("probe.log", "VCFG boot CUSA00207 v2.37\n" + ("frame ok\n" * 64))
        os.utime(p_probe, (t_now, t_now))

        # Stale profile from an older CUSA05571 session (2 hours older) -> must be excluded
        p_prof_old1 = sb.write_cfg("profile-CUSA05571-04.06.bin", b"\xAA\x55\x11\x22" * 4096)
        os.utime(p_prof_old1, (t_now - 7200, t_now - 7200))

        # Older profile from an earlier CUSA00207 run (1 hour older) -> must be excluded
        p_prof_old2 = sb.write_cfg("profile-CUSA00207-01.00.bin", b"\xBB\x66\x33\x44" * 4096)
        os.utime(p_prof_old2, (t_now - 3600, t_now - 3600))

        # Latest-session profile -> must be KEPT
        p_prof_cur = sb.write_cfg("profile-CUSA00207-01.09.bin", os.urandom(24576))
        os.utime(p_prof_cur, (t_now, t_now))

        # Both older and current evpack-*.bin files -> ALL evpack files must be KEPT (even if identical)
        ev_payload = os.urandom(16384)
        p_ev1 = sb.write_cfg("evpack-CUSA05571-00.38-good.bin", ev_payload)
        os.utime(p_ev1, (t_now - 7200, t_now - 7200))
        p_ev2 = sb.write_cfg("evpack-CUSA00207-01.05-turn.bin", ev_payload)
        os.utime(p_ev2, (t_now, t_now))

        # Named scan + legacy scan_0.txt duplicate + raw/temp/.old/.bak files
        p_scan = sb.write_cfg("scan-CUSA00207.txt", "scan CUSA00207 ok\n" * 40)
        os.utime(p_scan, (t_now, t_now))
        sb.write_cfg("scan_0.txt", "legacy duplicate scan\n" * 40)
        sb.write_cfg("scan_raw_0.bin", b"\x77" * 2048)
        sb.write_cfg("trace-CUSA00207.old", "old trace\n")
        sb.write_cfg("boot-CUSA00207.txt.bak", "bak boot\n")
        sb.write_cfg("evpack-CUSA00207.tmp", b"\x00" * 512)

        # Two large (>= 8 KB) content-identical non-evpack diagnostic files -> second copy deduplicated
        dup_blob = ("gvw CUSA00207 block line 0123456789\n" * 350).encode("utf-8")
        assert len(dup_blob) >= 8192
        sb.write_cfg("gvw-CUSA00207-a.txt", dup_blob)
        sb.write_cfg("gvw-CUSA00207-dup.txt", dup_blob)

        # Oversized >2 MB text log -> truncated to <= 2 MB with middle marker
        big_log = ("HEAD_MARKER\n" + ("repeated diagnostic line 1234567890\n" * 65000) + "TAIL_MARKER\n")
        assert len(big_log) > (2 << 20)
        p_big = sb.write_cfg("voutrace-CUSA00207.log", big_log)
        os.utime(p_big, (t_now, t_now))

        # Configure flaky slow uplink: tiny 193-byte send chunks, EAGAIN every 3rd call, EINTR every 5th call,
        # fragmented 5-byte HTTP response chunks.
        h.lib.harness_mock_net_reset(
            193,
            3,
            5,
            0,
            40,
            5,
            b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nOK #deadbeef\n",
        )
        h.lib.harness_do_beta_send(ctypes.byref(sb.app))

        assert h.lib.harness_net_nonblock_set() == 1, "Socket must remain O_NONBLOCK during upload"
        assert sb.app.beta_state == 1, f"Expected beta_state==1, got {sb.app.beta_state} ({sb.app.beta_msg!r})"
        assert b"#deadbeef" in sb.app.beta_msg, sb.app.beta_msg
        assert b"SENT OK (#deadbeef)" in sb.app.status, sb.app.status

        # Inspect UI progress frames captured by present()
        prog_raw = h.lib.harness_prog_log()
        prog_text = prog_raw.decode("utf-8", errors="replace") if prog_raw else ""
        lines = [ln for ln in prog_text.splitlines() if ln.strip()]
        assert lines and lines[0].startswith("PACKING... |"), prog_text
        pcts = [int(m.group(1)) for ln in lines for m in [re.match(r"^SENDING (\d+)% \|", ln)] if m]
        assert len(pcts) >= 5, f"Expected multiple progress updates, got {pcts} in:\n{prog_text}"
        assert pcts[0] == 0 and pcts[-1] == 100, f"Expected 0%..100% progress, got {pcts}"
        assert pcts == sorted(pcts), f"Progress percentages must be non-decreasing: {pcts}"

        # Verify transmitted HTTP request and Deflate .zip archive contents
        tx_len = h.lib.harness_tx_len()
        tx_ptr = h.lib.harness_tx_data()
        assert tx_len > 0 and tx_ptr
        tx_bytes = ctypes.string_at(tx_ptr, tx_len)
        hdr_end = tx_bytes.find(b"\r\n\r\n")
        assert hdr_end > 0, tx_bytes[:256]
        hdr_text = tx_bytes[:hdr_end].decode("utf-8", errors="replace")
        body_bytes = tx_bytes[hdr_end + 4 :]
        assert f"Content-Length: {len(body_bytes)}\r\n" in hdr_text, hdr_text

        with zipfile.ZipFile(io.BytesIO(body_bytes), "r") as zf:
            assert zf.testzip() is None
            members = set(zf.namelist())
            assert "profile-CUSA00207-01.09.bin" in members, members
            assert "profile-CUSA05571-04.06.bin" not in members, members
            assert "profile-CUSA00207-01.00.bin" not in members, members
            assert "evpack-CUSA05571-00.38-good.bin" in members, members
            assert "evpack-CUSA00207-01.05-turn.bin" in members, members
            assert "scan-CUSA00207.txt" in members, members
            assert "scan_0.txt" not in members, members
            assert "scan_raw_0.bin" not in members, members
            assert "trace-CUSA00207.old" not in members, members
            assert "boot-CUSA00207.txt.bak" not in members, members
            assert "evpack-CUSA00207.tmp" not in members, members
            assert "gvw-CUSA00207-a.txt" in members, members
            assert "gvw-CUSA00207-dup.txt" not in members, members
            vou = zf.read("voutrace-CUSA00207.log").decode("utf-8").replace("\r\n", "\n")
            assert len(vou.encode("utf-8")) <= (2 << 20) + 128
            assert vou.startswith("HEAD_MARKER\n") and vou.endswith("TAIL_MARKER\n"), (vou[:40], vou[-40:])
            assert "...[TRUNCATED REPEATED LOG MIDDLE]..." in vou

        # Verify 180 s overall deadline when socket send buffer stalls permanently mid-body on EAGAIN
        h.lib.harness_mock_net_reset(2048, 0, 0, 3, 1000, 0, b"")
        h.lib.harness_do_beta_send(ctypes.byref(sb.app))
        elapsed_ms = h.lib.harness_net_elapsed_ms()
        assert sb.app.beta_state == -1, sb.app.beta_state
        assert sb.app.beta_msg == b"NET ERR -8", sb.app.beta_msg
        assert 180_000 <= elapsed_ms <= 183_000, f"Expected 180s overall deadline, got {elapsed_ms} ms"


def test_advisor_explains_the_plugins_frame120_verdict(h: LauncherHarness) -> None:
    """2.37+: the last 'LADDER step' line of the boot log is explained in the player's terms; no DEV profile is
    recommended for what is not a fault. The lines are the ones open beta 14 consoles sent (2026-11-18)."""
    tail = " | DM free 64K=0x0 2M=0x0 ours=0x0 flex=0x10c00000 pool=32MB fmt=0x80000000\n"
    head = "    3.445 [t:1 f:0] plugin_load enter: title=%s (family=%s) version=2.37-beta16 engine=classic neo=0\n"
    cases = [
        # (title, LADDER text, kind, words the cause / advice must carry)
        ("CUSA07187", "LADDER step 5 (scan_only): FG impossible (CANVAS LOWMEM: need=0x1b10000 free=0x0 short=0x1b10000 27.1MB, "
                      "fmt=0x80000000) -> native + scan-only; the player is told a restart retries FG",
         DIAG_INERT, b"DISPLAY MEMORY", b"START IT AGAIN"),
        ("CUSA15081", "LADDER step 5 (scan_only): FG impossible (CANVAS LOWMEM: need=0x1b10000 free=0x600000 short=0x1510000 21.1MB, "
                      "fmt=0x80000000) -> native + scan-only",
         DIAG_INERT, b"NOT ENOUGH MEMORY", b"NOTHING TO CHANGE"),
        ("CUSA10326", "LADDER step 4 (classic_memo): canvas failed (CANVAS NEO: fmt=0x80000000 2560x1440 neo=1) -> "
                      "classic-CUSA10326.auto written; native + scan-only this launch",
         DIAG_INERT, b"PS4 PRO", b"START IT AGAIN"),
        ("CUSA00900", "LADDER step 4 (classic_memo): canvas failed (CANVAS RES: 1280x720 fmt=0x80000000) -> "
                      "classic-CUSA00900.auto written; native + scan-only this launch",
         DIAG_INERT, b"RESOLUTION", b"START IT AGAIN"),
        ("CUSA04437", "LADDER step 5 (native_60fps): game already ~60 fps -> native + scan-only",
         DIAG_OK, b"60 FPS", b"NOTHING TO CHANGE"),
        ("CUSA02412", "LADDER step 2 (netpool): canvas in the external pool",
         DIAG_OK, b"FRAME GENERATION RAN", b"NOTHING TO CHANGE"),
    ]
    for title, ladder, kind, cause, advice in cases:
        with Sandbox(h) as sb:
            g = sb.select_game(title, experimental=False)
            sb.write_cfg(f"boot-{title}.txt", head % (title, title) + "  120.000 [t:1 f:120] " + ladder + tail)
            h.lib.harness_refresh_dev_status(ctypes.byref(g))
            assert g.dev.diag_kind == kind, (title, g.dev.diag_kind)
            assert g.dev.rec_manual == 0, (title, "a verdict is not a fault: no DEV profile")
            assert cause in g.dev.diag_cause, (title, g.dev.diag_cause)
            assert advice in g.dev.diag_advice, (title, g.dev.diag_advice)
    # the LAST verdict counts (a boot log is appended to), and a crash file still comes first
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA07187", experimental=False)
        sb.write_cfg("boot-CUSA07187.txt", head % ("CUSA07187", "CUSA07187") + "  120.0 [t:1 f:120] " + cases[0][1] + tail +
                     "  120.0 [t:1 f:120] " + cases[5][1] + tail)
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert g.dev.diag_kind == DIAG_OK and b"FRAME GENERATION RAN" in g.dev.diag_cause, g.dev.diag_cause
        sb.write_cfg("crash-CUSA07187.txt",
                     "\n=== CRASH SIGSEGV (sig=11 code=1) at 31.690s | flips=531 vo_flips=0 in_submit=0 alloc_fail=0 shave=0 tight=0 | tid=1 'eboot.bin' ===\n")
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert b"FRAME GENERATION RAN" not in g.dev.diag_cause, "a crash is explained before the frame-120 verdict"
    # HDR keeps its own advice (turn HDR off): the verdict line alone does not replace it
    with Sandbox(h) as sb:
        g = sb.select_game("CUSA10249", experimental=False)
        sb.write_cfg("boot-CUSA10249.txt", head % ("CUSA10249", "CUSA10249") +
                     "  120.0 [t:1 f:120] LADDER step 4 (classic_memo): canvas failed (CANVAS HDR PQ: fmt=0x88740000) -> classic-CUSA10249.auto written" + tail)
        h.lib.harness_refresh_dev_status(ctypes.byref(g))
        assert b"CLASSIC ENGINE IS USED" not in g.dev.diag_cause, g.dev.diag_cause
    # NO MBUF (#40): classic from plugin_load was refused for display memory. The verdict is "not enough memory",
    # not the DEV-profile advice of the safe-mode NO DISPLAY MEM line that is in the same boot log.
    for ladder in ("LADDER step 5 (classic_refused): classic 2.36 from plugin_load also refused (SAFE NO DISPLAY MEM) "
                   "-> native + scan-only",
                   "LADDER step 5 (classic_refused): classic 2.36 from plugin_load also refused (NO MBUF (3)) -> native"):
        with Sandbox(h) as sb:
            g = sb.select_game("CUSA20133", experimental=False)
            sb.write_cfg("boot-CUSA20133.txt", head % ("CUSA20133", "CUSA20133") +
                         "  120.0 [t:1 f:120] NO MBUF: not enough display memory for FG on this title: need=0xc00000 "
                         "largest free 2M=0x0 64K=0x0 surface=0x7f8000 1920x1080\n"
                         "  120.0 [t:1 f:120] safe mode frame 120: refused (NO DISPLAY MEM) -> the game stays native\n"
                         "  120.0 [t:1 f:120] " + ladder + tail)
            h.lib.harness_refresh_dev_status(ctypes.byref(g))
            assert g.dev.diag_kind == DIAG_INERT, (ladder, g.dev.diag_kind)
            assert g.dev.rec_manual == 0, (ladder, "not enough memory is not a fault: no DEV profile")
            assert b"NOT ENOUGH MEMORY FOR FRAME GENERATION" in g.dev.diag_cause, g.dev.diag_cause
            assert b"NOTHING TO CHANGE" in g.dev.diag_advice, g.dev.diag_advice


def main() -> int:
    h = LauncherHarness()
    try:
        test_harness_baseline(h)
        test_advisor_explains_the_plugins_frame120_verdict(h)
        test_shave2_never_recommended_after_shave2_crash_or_failed(h)
        test_has_shave_log_matches_real_boot_and_crash_strings(h)
        test_alloc_dm_retry_recovered_is_not_oom(h)
        test_do_apply_advice_removes_adapt_ini_on_manual_mode(h)
        test_inert_checked_before_safe_state_and_safe_no_work_mem(h)
        test_no_false_is_2b_log_on_3buf_games_with_splash_num2(h)
        test_advisor_ui_labels_for_zero_shave_and_reg_mode(h)
        test_third_party_prx_fault_any_module_and_nonzero_afail(h)
        test_uninstall_and_plugins_ini_preserves_logs_and_foreign_plugins(h)
        test_turned_off_banner_and_no_save_while_off(h)
        test_reset_and_advice_clear_b30_shq_and_auto_preserves_post_mid_3(h)
        test_do_install_clears_t4_markers_while_normal_startup_keeps_them(h)
        test_advisor_quietlog_without_cadence_does_not_claim_healthy(h)
        test_summarize_strips_trailing_spaces_on_tracelite_header(h)
        test_options_effective_inert_does_not_false_positive_advisor_or_summarize(h)
        test_default_mapping_all_games_and_beta_zip_server_roundtrip(h)
        test_plugins_ini_unmap_is_logged_and_undetected_titles_kept(h)
        test_beta_upload_retry_eagain_partial_progress_and_archive_pruning(h)
    finally:
        h.close()
    print("OK: launcher test harness checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
