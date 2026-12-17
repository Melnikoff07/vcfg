#!/usr/bin/env python3
"""Comprehensive host test suite for the simplified VCFG beta self-update client (Round 3):
real Monocypher Ed25519 verification, ASan+UBSan, adversarial HTTP/manifest attacks,
keep-alive fast finish & 5 s total startup timeout, power cuts at every switch & rollback step,
ENOSPC / rename failure at every step, manual rollback, PKG reinstall cleanup, EN/RU UI,
beta log ZIP active-plugin-version selection, and 200,000-iter ASan+UBSan fuzzing.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "build" / "tests" / "update_client_host"
# Windows (default): config.json llvm_bin, clang.exe, --target=x86_64-pc-windows-msvc, .dll, ASan runtime DLL dir.
# Linux host build (sys.platform != win32, e.g. the vcfg-build hostc image): clang from $VCFG_HOST_CC (default clang-18),
# native x86_64 Linux, -fsanitize=address,undefined -fno-sanitize-recover=all, .so; the python process runs with the ASan
# + UBSan runtimes LD_PRELOADed (re-exec in main) because the ctypes-loaded .so is not the main executable.
WIN_HOST = sys.platform == "win32"
_cfg_path = ROOT / "config.json"
CFG = json.loads(_cfg_path.read_text(encoding="utf-8")) if (WIN_HOST or _cfg_path.exists()) else {}
LLVM = pathlib.Path(CFG["llvm_bin"]) if WIN_HOST else pathlib.Path("llvm-bin-unset")  # KeyError on Windows without config.json, as before
CLANG = str(LLVM / "clang.exe") if WIN_HOST else os.environ.get("VCFG_HOST_CC", "clang-18")
TARGET_ARGS = ["--target=x86_64-pc-windows-msvc"] if WIN_HOST else ["-fPIC"]
NETLIBS = ["-lws2_32"] if WIN_HOST else []
EXE = ".exe" if WIN_HOST else ".bin"
DLL_EXT = ".dll" if WIN_HOST else ".so"
sys.path.insert(0, str(ROOT / "tools" / "update"))
import keygen  # noqa: E402
import publish as pub  # noqa: E402
import record_build  # noqa: E402

FSELF = bytes.fromhex("4f153d1d00010112")
FILES = ("vcfg16.prx", "vcfg_classic51.prx", "vcfg_alt_16.prx")
LAUNCHER_BUILD = 1795000000
PKG_VER = b"2.37-beta15"

# Status / enum constants matching launcher/src/update_client.h
VCFG_UPD_OK = 0
VCFG_UPD_NO_UPDATE = 1
VCFG_UPD_AVAILABLE = 2
VCFG_UPD_NEEDS_NEW_PKG = 3
VCFG_UPD_DEV_ACTIVE = 4
VCFG_UPD_ERR_NET = -1
VCFG_UPD_ERR_HTTP = -2
VCFG_UPD_ERR_TRUNCATED = -3
VCFG_UPD_ERR_TOO_LARGE = -4
VCFG_UPD_ERR_BAD_SIG = -5
VCFG_UPD_ERR_NO_CRYPTO = -6
VCFG_UPD_ERR_UNCONFIGURED_KEY = -7
VCFG_UPD_ERR_BAD_MANIFEST = -8
VCFG_UPD_ERR_HASH_MISMATCH = -9
VCFG_UPD_ERR_BAD_FSELF = -10
VCFG_UPD_ERR_DISK_FULL = -11
VCFG_UPD_ERR_FS = -12
VCFG_UPD_ERR_NO_PREVIOUS = -13
VCFG_UPD_ERR_FAULT_ABORT = -14

VCFG_UPD_REC_NONE = 0
VCFG_UPD_REC_COMPLETED_NEW = 1
VCFG_UPD_REC_RESTORED_OLD = 2
VCFG_UPD_REC_NEED_PKG = 3

C_WRAPPER = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "update_keys.h"
#include "update_client.h"
#include "update_sha256.h"
#include "app.h"

#ifdef _WIN32
#define DLLEXPORT __declspec(dllexport)
#else
#define DLLEXPORT __attribute__((visibility("default")))
#endif

typedef int (*PyFsOpFn)(const char *op, const char *a, const char *b);
typedef int (*PyWriteLimitFn)(const char *path, size_t nbytes);

typedef struct {
    PyFsOpFn       fs_op_fn;
    PyWriteLimitFn write_limit_fn;
} HostCtx;

static int wrap_fs_op(void *ctx, const char *op, const char *a, const char *b)
{
    HostCtx *hc = (HostCtx *)ctx;
    if (!hc || !hc->fs_op_fn) return 0;
    return hc->fs_op_fn(op, a ? a : "", b ? b : "");
}

static int wrap_write_limit(void *ctx, const char *path, size_t nbytes)
{
    HostCtx *hc = (HostCtx *)ctx;
    if (!hc || !hc->write_limit_fn) return 0;
    return hc->write_limit_fn(path ? path : "", nbytes);
}

DLLEXPORT int host_keys_configured(void)
{
    return vcfg_update_keys_configured(k_update_pk_primary, k_update_pk_next);
}

DLLEXPORT void host_sha256_hex(const uint8_t *data, size_t len, size_t chunk_sz, char out_hex[65])
{
    VcfgSha256Ctx ctx;
    vcfg_sha256_init(&ctx);
    if (chunk_sz == 0) {
        vcfg_sha256_update(&ctx, data, len);
    } else {
        size_t off = 0;
        while (off < len) {
            size_t n = (len - off > chunk_sz) ? chunk_sz : (len - off);
            vcfg_sha256_update(&ctx, data + off, n);
            off += n;
        }
    }
    uint8_t dg[32];
    vcfg_sha256_final(&ctx, dg);
    vcfg_sha256_to_hex(dg, out_hex);
}

static VcfgUpdManifest g_last_manifest;

DLLEXPORT int host_check_remote(const char *plug_dir, const char *pkg_ver,
                                const char *host, int port, const char *base_path,
                                uint64_t build, int dev_active, int timeout_override_ms,
                                int *out_slot, char *out_ver, size_t ver_cap)
{
    VcfgUpdateEnv env = {
        plug_dir, host, port, base_path, build, pkg_ver,
        k_update_pk_primary, k_update_pk_next
    };
    VcfgUpdateOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.http_timeout_override_ms = timeout_override_ms;
    memset(&g_last_manifest, 0, sizeof(g_last_manifest));
    int rc = vcfg_update_check_remote(&env, &ops, dev_active, &g_last_manifest, out_slot);
    if (out_ver && ver_cap) snprintf(out_ver, ver_cap, "%s", g_last_manifest.version);
    return rc;
}

DLLEXPORT int host_check_remote_keys(const char *plug_dir, const char *pkg_ver,
                                     const char *host, int port, const char *base_path,
                                     uint64_t build, const uint8_t *pk0, const uint8_t *pk1,
                                     int dev_active, int timeout_override_ms,
                                     int *out_slot, char *out_ver, size_t ver_cap)
{
    VcfgUpdateEnv env = {
        plug_dir, host, port, base_path, build, pkg_ver, pk0, pk1
    };
    VcfgUpdateOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.http_timeout_override_ms = timeout_override_ms;
    memset(&g_last_manifest, 0, sizeof(g_last_manifest));
    int rc = vcfg_update_check_remote(&env, &ops, dev_active, &g_last_manifest, out_slot);
    if (out_ver && ver_cap) snprintf(out_ver, ver_cap, "%s", g_last_manifest.version);
    return rc;
}

DLLEXPORT int host_parse_manifest_raw(const uint8_t *buf, size_t len)
{
    VcfgUpdManifest m;
    return vcfg_update_parse_manifest(buf, len, &m);
}

DLLEXPORT int host_apply_last(const char *plug_dir, const char *pkg_ver,
                              const char *host, int port, const char *base_path,
                              uint64_t build, int timeout_override_ms,
                              PyFsOpFn fs_op_fn, PyWriteLimitFn wl_fn)
{
    VcfgUpdateEnv env = {
        plug_dir, host, port, base_path, build, pkg_ver,
        k_update_pk_primary, k_update_pk_next
    };
    HostCtx hc = { fs_op_fn, wl_fn };
    VcfgUpdateOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.ctx = &hc;
    ops.on_fs_op = fs_op_fn ? wrap_fs_op : NULL;
    ops.on_write_limit = wl_fn ? wrap_write_limit : NULL;
    ops.http_timeout_override_ms = timeout_override_ms;
    return vcfg_update_apply(&env, &ops, &g_last_manifest);
}

DLLEXPORT int host_recover(const char *plug_dir, const char *pkg_ver, uint64_t build,
                           PyFsOpFn fs_op_fn, char *out_msg, size_t msg_cap)
{
    VcfgUpdateEnv env = { plug_dir, NULL, 80, "/vcfg/beta", build, pkg_ver, NULL, NULL };
    HostCtx hc = { fs_op_fn, NULL };
    VcfgUpdateOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.ctx = &hc;
    ops.on_fs_op = fs_op_fn ? wrap_fs_op : NULL;
    return vcfg_update_recover(&env, &ops, out_msg, msg_cap);
}

DLLEXPORT int host_rollback(const char *plug_dir, const char *pkg_ver, uint64_t build,
                            PyFsOpFn fs_op_fn, char *out_ver, size_t ver_cap)
{
    VcfgUpdateEnv env = { plug_dir, NULL, 80, "/vcfg/beta", build, pkg_ver, NULL, NULL };
    HostCtx hc = { fs_op_fn, NULL };
    VcfgUpdateOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.ctx = &hc;
    ops.on_fs_op = fs_op_fn ? wrap_fs_op : NULL;
    return vcfg_update_rollback(&env, &ops, out_ver, ver_cap);
}

DLLEXPORT int host_pkg_reinstall(const char *plug_dir, const char *pkg_ver, uint64_t build)
{
    VcfgUpdateEnv env = { plug_dir, NULL, 80, "/vcfg/beta", build, pkg_ver, NULL, NULL };
    return vcfg_update_on_pkg_reinstall(&env, NULL);
}

DLLEXPORT int host_get_info(const char *plug_dir, const char *pkg_ver, uint64_t build,
                            char *inst_out, size_t inst_cap,
                            char *prev_out, size_t prev_cap,
                            int *can_rb_out, int *is_upd_out)
{
    VcfgUpdateEnv env = { plug_dir, NULL, 80, "/vcfg/beta", build, pkg_ver, NULL, NULL };
    VcfgUpdInfo info;
    int ok = vcfg_update_get_info(&env, &info);
    if (inst_out && inst_cap) snprintf(inst_out, inst_cap, "%s", info.installed_ver);
    if (prev_out && prev_cap) snprintf(prev_out, prev_cap, "%s", info.prev_ver);
    if (can_rb_out) *can_rb_out = info.can_rollback;
    if (is_upd_out) *is_upd_out = info.is_updated;
    return ok;
}

static uint8_t *load_ttf(const char *path)
{
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END); long n = ftell(f); rewind(f);
    uint8_t *b = (uint8_t *)malloc((size_t)n);
    if (b && fread(b, 1, (size_t)n, f) != (size_t)n) { free(b); b = NULL; }
    fclose(f);
    return b;
}

DLLEXPORT int host_test_ui_en_ru(const char *fonts_dir)
{
    char p1[320], p2[320], p3[320];
    snprintf(p1, sizeof(p1), "%s/InterDisplay-Medium.ttf", fonts_dir);
    snprintf(p2, sizeof(p2), "%s/Inter-Medium.ttf", fonts_dir);
    snprintf(p3, sizeof(p3), "%s/JetBrainsMono-Medium.ttf", fonts_dir);
    uint8_t *f1 = load_ttf(p1), *f2 = load_ttf(p2), *f3 = load_ttf(p3);
    uint8_t *mem = (uint8_t *)malloc(16u << 20);
    uint32_t *px = (uint32_t *)malloc(1920u * 1080u * 4u);
    if (!f1 || !f2 || !f3 || !mem || !px) return -1;

    Arena ar = { mem, 16u << 20, 0 };
    Fonts fonts;
    if (!face_init(&fonts.logo, f1, 124, &ar) || !face_init(&fonts.title, f2, 37, &ar) ||
        !face_init(&fonts.mono, f3, 25, &ar) || !face_init(&fonts.num, f1, 80, &ar) ||
        !face_init(&fonts.big, f1, 150, &ar)) return -2;

    App *a = (App *)calloc(1, sizeof(App));
    a->f = &fonts;
    a->dark_theme = 1;
    snprintf(a->version, sizeof(a->version), "2.37-beta15");
    snprintf(a->upd_cur_ver, sizeof(a->upd_cur_ver), "2.37-beta16");
    snprintf(a->upd_prev_ver, sizeof(a->upd_prev_ver), "2.37-beta15");
    snprintf(a->upd_new_ver, sizeof(a->upd_new_ver), "2.37-beta17");
    a->upd_size_kb = 7420;
    snprintf(a->upd_changelog_en, sizeof(a->upd_changelog_en), "Faster frame pacing and manual rollback");
    snprintf(a->upd_changelog_ru, sizeof(a->upd_changelog_ru), "Быстрый темп кадров и ручной откат");

    Canvas c = { px, 1920, 1080, 1920 };
    for (int lang = 0; lang <= 1; lang++) {
        a->lang = lang;
        a->upd_prompt = 1; a->upd_busy = 0;
        memset(px, 0, 1920u * 1080u * 4u);
        app_draw(&c, a);
        int non_bg = 0;
        for (size_t i = 0; i < 1920u * 1080u; i += 97) if (px[i] != 0xFF0E1014u) non_bg++;
        if (non_bg < 500) return -10 - lang;

        if (app_input(a, PAD_CROSS) != ACT_UPDATE_INSTALL) return -20;
        if (!a->upd_prompt) return -21;
        if (app_input(a, PAD_CIRCLE) != ACT_UPDATE_DECLINE || a->upd_prompt != 0) return -22;
        a->upd_prompt = 1; a->update_never_check = 0;
        if (app_input(a, PAD_SQUARE) != ACT_UPDATE_NEVER || a->upd_prompt != 0 || a->update_never_check != 1) return -23;

        a->upd_busy = 1; a->upd_pct = 55;
        snprintf(a->upd_msg, sizeof(a->upd_msg), lang ? "ЗАГРУЗКА ПЛАГИНОВ... 55%%" : "DOWNLOADING PLUGINS... 55%%");
        app_draw(&c, a);
        if (app_input(a, PAD_CROSS) != ACT_NONE) return -24;
        a->upd_busy = 0;

        a->tab = TAB_BETA;
        a->upd_can_rollback = 0;
        app_draw(&c, a);
        if (app_input(a, PAD_CIRCLE) != ACT_NONE) return -27;
        a->upd_can_rollback = 1;
        app_draw(&c, a);
        if (app_input(a, PAD_CIRCLE) != ACT_UPDATE_ROLLBACK) return -28;
        if (app_input(a, PAD_TRIANGLE) != ACT_UPDATE_CHECK) return -25;
        if (app_input(a, PAD_SQUARE) != ACT_UPDATE_TOGGLE_NEVER) return -26;
    }

    free(a); free(px); free(mem); free(f1); free(f2); free(f3);
    return 0;
}
'''

C_NO_CRYPTO_TEST = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "update_client.h"

int main(int argc, char **argv)
{
    if (argc < 3) return 10;
    int port = atoi(argv[2]);
    uint8_t pk[32];
    memset(pk, 0x42, sizeof(pk));
    uint8_t z[32] = {0};
    if (vcfg_ed25519_is_available() != 0) return 11;
    if (vcfg_update_keys_configured(pk, z) != 0) return 12;
    VcfgUpdateEnv env = { argv[1], "127.0.0.1", port, "/vcfg/beta", 1795000000ull, "2.37-beta15", pk, z };
    VcfgUpdManifest m;
    int slot = -1;
    int rc = vcfg_update_check_remote(&env, NULL, 0, &m, &slot);
    if (rc != VCFG_UPD_ERR_NO_CRYPTO) {
        fprintf(stderr, "Expected VCFG_UPD_ERR_NO_CRYPTO (-6), got %d\n", rc);
        return 13;
    }
    return 0;
}
'''

C_ZERO_KEY_TEST = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "update_keys.h"
#include "update_client.h"

int main(int argc, char **argv)
{
    if (argc < 3) return 20;
    int port = atoi(argv[2]);
    if (vcfg_ed25519_is_available() != 1) return 21;
    if (vcfg_update_keys_configured(k_update_pk_primary, k_update_pk_next) != 0) {
        fprintf(stderr, "Default all-zero update_keys.h MUST report keys_configured==0!\n");
        return 22;
    }
    VcfgUpdateEnv env = {
        argv[1], "127.0.0.1", port, "/vcfg/beta", 1795000000ull, "2.37-beta15",
        k_update_pk_primary, k_update_pk_next
    };
    VcfgUpdManifest m;
    int slot = -1;
    int rc = vcfg_update_check_remote(&env, NULL, 0, &m, &slot);
    if (rc != VCFG_UPD_ERR_UNCONFIGURED_KEY) {
        fprintf(stderr, "Expected VCFG_UPD_ERR_UNCONFIGURED_KEY (-7), got %d\n", rc);
        return 23;
    }
    return 0;
}
'''

C_FUZZ_HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "update_client.h"

static uint64_t rng_state = 0x9e3779b97f4a7c15ull;
static uint64_t xorshift64(void)
{
    uint64_t x = rng_state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    rng_state = x;
    return x;
}

typedef struct { size_t cap, got; } CountSink;
static int count_sink_cb(void *ud, const uint8_t *data, size_t len)
{
    CountSink *cs = (CountSink *)ud;
    (void)data;
    if (len > cs->cap - cs->got) return VCFG_UPD_ERR_TOO_LARGE;
    cs->got += len;
    return 0;
}

static const char *k_seed_manifest =
    "{\n"
    "  \"schema\": \"vcfg-update-v1\",\n"
    "  \"channel\": \"beta\",\n"
    "  \"version\": \"2.37-beta16\",\n"
    "  \"min_launcher_build\": 1795000000,\n"
    "  \"changelog_en\": \"Faster pacing\",\n"
    "  \"changelog_ru\": \"Test\",\n"
    "  \"files\": [\n"
    "    {\"name\": \"vcfg16.prx\", \"size\": 1024, \"sha256\": \"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\"},\n"
    "    {\"name\": \"vcfg_classic51.prx\", \"size\": 2048, \"sha256\": \"fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210\"},\n"
    "    {\"name\": \"vcfg_alt_16.prx\", \"size\": 2048, \"sha256\": \"fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210\"}\n"
    "  ]\n"
    "}\n";

static const char *k_seed_http =
    "HTTP/1.1 200 OK\r\n"
    "Content-Length: 32\r\n"
    "Connection: close\r\n"
    "\r\n"
    "0123456789abcdef0123456789abcdef";

int main(void)
{
    const size_t N_MANIFEST = 100000;
    const size_t N_HTTP     = 100000;
    size_t seed_mlen = strlen(k_seed_manifest);
    size_t seed_hlen = strlen(k_seed_http);
    uint8_t *buf = (uint8_t *)malloc(20480);
    if (!buf) return 1;

    VcfgUpdManifest m;
    if (vcfg_update_parse_manifest((const uint8_t *)k_seed_manifest, seed_mlen, &m) != VCFG_UPD_OK) return 2;

    size_t man_ok = 0;
    for (size_t it = 0; it < N_MANIFEST; it++) {
        size_t len = 0;
        if (it < N_MANIFEST / 2) {
            memcpy(buf, k_seed_manifest, seed_mlen);
            len = seed_mlen;
            uint64_t mode = xorshift64() % 6;
            if (mode == 0) {
                size_t nflips = 1 + (size_t)(xorshift64() % 8);
                for (size_t f = 0; f < nflips; f++) buf[xorshift64() % len] ^= (uint8_t)(1 + (xorshift64() % 255));
            } else if (mode == 1) {
                len = (size_t)(xorshift64() % (seed_mlen + 1));
            } else if (mode == 2) {
                size_t extra = (it % 97 == 0) ? 16500 : (1 + (size_t)(xorshift64() % 64));
                if (len + extra > 20480) extra = 20480 - len;
                for (size_t k = 0; k < extra; k++) buf[len + k] = (uint8_t)xorshift64();
                len += extra;
            } else if (mode == 3) {
                static const uint8_t specials[] = { '"', '\\', '{', '}', '[', ']', ':', ',', '0', '9', '-', 'u', 0, 0x7f, 0xff };
                size_t n = 1 + (size_t)(xorshift64() % 12);
                for (size_t k = 0; k < n; k++) buf[xorshift64() % len] = specials[xorshift64() % sizeof(specials)];
            } else if (mode == 4) {
                size_t pos = (size_t)(xorshift64() % len);
                size_t n = 1 + (size_t)(xorshift64() % 30);
                if (pos + n > 20480) n = 20480 - pos;
                memset(buf + pos, '9', n);
                if (pos + n > len) len = pos + n;
            } else {
                size_t d = 1 + (size_t)(xorshift64() % 40);
                len = d * 2;
                for (size_t k = 0; k < d; k++) buf[k] = '{';
                for (size_t k = 0; k < d; k++) buf[d + k] = '}';
            }
        } else {
            len = (size_t)(xorshift64() % 512);
            for (size_t k = 0; k < len; k++) buf[k] = (uint8_t)xorshift64();
        }
        int rc = vcfg_update_parse_manifest(buf, len, &m);
        if (rc == VCFG_UPD_OK) {
            man_ok++;
            if (m.min_launcher_build == 0 || strcmp(m.channel, "beta") != 0 || !m.version[0]) return 3;
            for (int fi = 0; fi < VCFG_UPD_NFILES; fi++) {
                if (m.files[fi].size < VCFG_UPD_MIN_BLOB || m.files[fi].size > VCFG_UPD_MAX_BLOB ||
                    strcmp(m.files[fi].name, k_vcfg_upd_files[fi]) != 0) return 4;
            }
        }
    }

    size_t http_ok = 0;
    for (size_t it = 0; it < N_HTTP; it++) {
        size_t len = 0;
        if (it < N_HTTP / 2) {
            memcpy(buf, k_seed_http, seed_hlen);
            len = seed_hlen;
            uint64_t mode = xorshift64() % 5;
            if (mode == 0) {
                size_t n = 1 + (size_t)(xorshift64() % 8);
                for (size_t k = 0; k < n; k++) buf[xorshift64() % len] ^= (uint8_t)(1 + (xorshift64() % 255));
            } else if (mode == 1) {
                len = (size_t)(xorshift64() % (seed_hlen + 1));
            } else if (mode == 2) {
                len = 4200;
                memcpy(buf, "HTTP/1.1 200 OK\r\nX-Pad: ", 24);
                memset(buf + 24, 'A', len - 28);
                memcpy(buf + len - 4, "\r\n\r\n", 4);
            } else if (mode == 3) {
                size_t extra = 1 + (size_t)(xorshift64() % 256);
                for (size_t k = 0; k < extra; k++) buf[len + k] = (uint8_t)xorshift64();
                len += extra;
            } else {
                const char *hdrs[] = {
                    "HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/\r\n\r\n",
                    "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\ntest\r\n0\r\n\r\n",
                    "HTTP/1.1 200 OK\r\nContent-Length: 10\r\nContent-Length: 20\r\n\r\n0123456789",
                    "HTTP/1.1 200 OK\r\nContent-Length: 9999999999999999999999999\r\n\r\n",
                    "HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 4\r\n\r\n1234",
                };
                const char *h = hdrs[xorshift64() % 5];
                len = strlen(h);
                memcpy(buf, h, len);
                buf[xorshift64() % len] ^= (uint8_t)(xorshift64() & 1 ? 0 : 0x20);
            }
        } else {
            len = (size_t)(xorshift64() % 512);
            for (size_t k = 0; k < len; k++) buf[k] = (uint8_t)xorshift64();
        }
        size_t max_b = (it % 7 == 0) ? 0 : (1 + (size_t)(xorshift64() % 128));
        CountSink cs = { max_b, 0 };
        VcfgHttpParser p;
        vcfg_update_http_parser_init(&p, max_b, count_sink_cb, &cs);
        int rc = VCFG_UPD_OK;
        size_t off = 0;
        while (off < len) {
            size_t step = 1 + (size_t)(xorshift64() % 17);
            if (step > len - off) step = len - off;
            rc = vcfg_update_http_parser_feed(&p, buf + off, step);
            if (rc != VCFG_UPD_OK) break;
            off += step;
        }
        if (rc == VCFG_UPD_OK) rc = vcfg_update_http_parser_finish(&p);
        if (cs.got > max_b || p.body_got > max_b || cs.got != p.body_got) return 5;
        if (rc == VCFG_UPD_OK) {
            if (p.has_cl && (uint64_t)p.body_got != p.content_length) return 6;
            http_ok++;
        }
    }

    free(buf);
    printf("update_fuzz (ASan+UBSan): manifest=%zu iters (ok=%zu), http=%zu iters (ok=%zu): 0 crashes, 0 UB\n",
           N_MANIFEST, man_ok, N_HTTP, http_ok);
    return 0;
}
'''

FS_OP_CB_TYPE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p)
WL_CB_TYPE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t)


def host_san_flags(san_dir: pathlib.Path | None) -> list[str]:
    if not san_dir:
        return ["-O2"]
    flags = ["-O1", "-g", "-fsanitize=address,undefined"]
    if not WIN_HOST:
        flags += ["-fno-sanitize-recover=all", "-fno-omit-frame-pointer"]
    return flags


def linux_san_preload() -> str:
    libs = []
    for name in ("libclang_rt.asan-x86_64.so", "libclang_rt.ubsan_standalone-x86_64.so"):
        r = subprocess.run([CLANG, f"-print-file-name={name}"], capture_output=True, text=True)
        p = r.stdout.strip()
        if r.returncode != 0 or not os.path.isabs(p) or not os.path.exists(p):
            return ""
        libs.append(p)
    return ":".join(libs)


def find_asan_runtime_dir() -> pathlib.Path | None:
    if not WIN_HOST:
        pre = linux_san_preload()
        return pathlib.Path(pre.split(":")[0]).parent if pre else None
    clang_lib = LLVM.parent / "lib" / "clang"
    if not clang_lib.is_dir():
        return None
    for p in clang_lib.rglob("clang_rt.asan_dynamic-x86_64.dll"):
        return p.parent
    return None


def san_env(san_dir: pathlib.Path | None) -> dict[str, str]:
    env = os.environ.copy()
    if san_dir and not WIN_HOST:
        env.pop("LD_PRELOAD", None)   # sanitized executables link their own runtime
        env["ASAN_OPTIONS"] = "detect_leaks=1:abort_on_error=0"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    elif san_dir:
        env["PATH"] = str(san_dir) + os.pathsep + env.get("PATH", "")
    return env


def write_test_keys_header(path: pathlib.Path, pk0: bytes, pk1: bytes) -> None:
    def fmt(arr: bytes) -> str:
        return ", ".join(f"0x{b:02x}" for b in arr)
    txt = (
        f"static const uint8_t k_update_pk_primary[32] = {{ {fmt(pk0)} }};\n"
        f"static const uint8_t k_update_pk_next[32] = {{ {fmt(pk1)} }};\n"
    )
    path.write_bytes(txt.encode("ascii"))


def build_dll(test_keys_hdr: pathlib.Path, san_dir: pathlib.Path | None) -> ctypes.CDLL:
    OUT.mkdir(parents=True, exist_ok=True)
    wrap_c = OUT / "host_wrap.c"
    wrap_c.write_bytes(C_WRAPPER.encode("utf-8"))
    dll_path = OUT / ("vcfg_update_host" + DLL_EXT)
    san_flags = host_san_flags(san_dir)
    cmd = [
        CLANG,
        *TARGET_ARGS,
        "-shared", *san_flags, "-Wall", "-Wextra", "-Wno-deprecated-declarations", "-Wno-unused-function",
        "-DVCFG_HOST_TEST=1",
        f'-DVCFG_TEST_KEYS_HEADER="{test_keys_hdr.name}"',
        f"-I{OUT}",
        f"-I{ROOT / 'launcher' / 'src'}",
        str(wrap_c),
        str(ROOT / "launcher" / "src" / "update_client.c"),
        str(ROOT / "launcher" / "src" / "update_crypto.c"),
        str(ROOT / "launcher" / "src" / "app.c"),
        str(ROOT / "launcher" / "src" / "ui.c"),
        str(ROOT / "launcher" / "third_party" / "monocypher.c"),
        str(ROOT / "launcher" / "third_party" / "monocypher-ed25519.c"),
        *NETLIBS,
        "-o", str(dll_path),
    ]
    subprocess.run(cmd, check=True)
    if san_dir and hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(san_dir))
    lib = ctypes.CDLL(str(dll_path))
    lib.host_keys_configured.argtypes = []
    lib.host_sha256_hex.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_char_p]
    lib.host_check_remote.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
        ctypes.c_uint64, ctypes.c_int, ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.host_check_remote_keys.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
        ctypes.c_uint64, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.host_parse_manifest_raw.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.host_apply_last.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
        ctypes.c_uint64, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.host_recover.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint64,
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.host_rollback.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint64,
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.host_pkg_reinstall.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint64]
    lib.host_get_info.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint64,
        ctypes.c_char_p, ctypes.c_size_t,
        ctypes.c_char_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
    ]
    lib.host_test_ui_en_ru.argtypes = [ctypes.c_char_p]
    return lib


def get_info(lib, plug: pathlib.Path, pkg_ver: bytes = PKG_VER, build: int = LAUNCHER_BUILD):
    inst = ctypes.create_string_buffer(32)
    prev = ctypes.create_string_buffer(32)
    can_rb = ctypes.c_int(0)
    is_upd = ctypes.c_int(0)
    ok = lib.host_get_info(
        str(plug).encode(), pkg_ver, build,
        inst, 32, prev, 32, ctypes.byref(can_rb), ctypes.byref(is_upd),
    )
    assert ok == 1
    return inst.value.decode(), prev.value.decode(), can_rb.value, is_upd.value


def verify_release_key_guards(test_keys_hdr: pathlib.Path, san_dir: pathlib.Path | None,
                              plug: pathlib.Path, srv_port: int) -> None:
    probe_c = OUT / "guard_probe.c"
    probe_c.write_bytes(b'#include "update_keys.h"\nint x(void){return k_update_pk_primary[0];}\n')

    r1 = subprocess.run([
        CLANG, "-fsyntax-only", "-D__PS4__=1", "-DVCFG_HOST_TEST=1",
        f'-DVCFG_TEST_KEYS_HEADER="{test_keys_hdr.name}"',
        f"-I{OUT}", f"-I{ROOT / 'launcher' / 'src'}", str(probe_c),
    ], capture_output=True, text=True)
    assert r1.returncode != 0 and "forbidden" in r1.stderr.lower(), r1.stderr

    r2 = subprocess.run([
        CLANG, "-fsyntax-only",
        f'-DVCFG_TEST_KEYS_HEADER="{test_keys_hdr.name}"',
        f"-I{OUT}", f"-I{ROOT / 'launcher' / 'src'}", str(probe_c),
    ], capture_output=True, text=True)
    assert r2.returncode != 0 and "forbidden" in r2.stderr.lower(), r2.stderr

    san_flags = host_san_flags(san_dir)
    env = san_env(san_dir)

    zero_c = OUT / "zero_key_guard.c"
    zero_exe = OUT / ("zero_key_guard" + EXE)
    zero_c.write_bytes(C_ZERO_KEY_TEST.encode("utf-8"))
    # The repository header carries the real public keys since 2026-11-19: the unconfigured (all-zero) case is
    # built from an explicit zero-key header, as a host test.
    zero_hdr = OUT / "zero_keys_test.h"
    zero_hdr.write_bytes(b"static const uint8_t k_update_pk_primary[32] = {0};\n"
                         b"static const uint8_t k_update_pk_next[32] = {0};\n")
    subprocess.run([
        CLANG, *TARGET_ARGS, *san_flags,
        "-DVCFG_HOST_TEST=1", f'-DVCFG_TEST_KEYS_HEADER="{zero_hdr.name}"', f"-I{OUT}",
        "-Wall", "-Wextra", "-Wno-deprecated-declarations", "-Wno-unused-function",
        f"-I{ROOT / 'launcher' / 'src'}",
        str(zero_c),
        str(ROOT / "launcher" / "src" / "update_client.c"),
        str(ROOT / "launcher" / "src" / "update_crypto.c"),
        str(ROOT / "launcher" / "third_party" / "monocypher.c"),
        str(ROOT / "launcher" / "third_party" / "monocypher-ed25519.c"),
        *NETLIBS, "-o", str(zero_exe),
    ], check=True)
    subprocess.run([str(zero_exe), str(plug), str(srv_port)], check=True, env=env)

    noc_c = OUT / "no_crypto_guard.c"
    noc_exe = OUT / ("no_crypto_guard" + EXE)
    noc_c.write_bytes(C_NO_CRYPTO_TEST.encode("utf-8"))
    subprocess.run([
        CLANG, *TARGET_ARGS, *san_flags,
        "-DVCFG_FORCE_NO_CRYPTO=1",
        "-Wall", "-Wextra", "-Wno-deprecated-declarations", "-Wno-unused-function",
        f"-I{ROOT / 'launcher' / 'src'}",
        str(noc_c),
        str(ROOT / "launcher" / "src" / "update_client.c"),
        str(ROOT / "launcher" / "src" / "update_crypto.c"),
        *NETLIBS, "-o", str(noc_exe),
    ], check=True)
    subprocess.run([str(noc_exe), str(plug), str(srv_port)], check=True, env=env)


def verify_beta_zip_active_plugin_version(san_dir: pathlib.Path | None) -> None:
    """Fix (e): prove build_beta_zip_ver selects trace/boot/crash by ACTIVE plugin version
    and reports launcher_version separately in manifest.txt."""
    src = (ROOT / "launcher" / "src" / "main.c").read_text(encoding="utf-8")
    b0 = src.index("static uint32_t zip_crc32(")
    b1 = src.index("typedef struct {\n    App *a;\n    Canvas *c;\n    uint32_t *back;\n    int last_pct;\n    uint64_t last_ms;\n} BetaProgCtx;")
    beta_slice = src[b0:b1]

    def fn(sig):
        i = src.index(sig)
        return src[i:src.index("\n}\n", i)] + "\n}\n"
    # the pack filters its text files with the log bundle's line filter
    filt = "\n".join([fn("static void bput("), fn("static int bundle_line_private("),
                      "static int bundle_digit(char c) { return c >= '0' && c <= '9'; }",
                      fn("static void bundle_mask_ipv4("), fn("static int bundle_filter_put(")])
    c_code = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <time.h>
#include <sys/stat.h>
#ifdef _WIN32
#include <windows.h>
#include <io.h>
typedef ptrdiff_t ssize_t;
#else
#include <dirent.h>
#include <unistd.h>
#endif
#include <fcntl.h>

#define VCFG_VERSION "2.37-beta15"

typedef struct { char *b; size_t n, cap; } Buf;
static void bprintf(Buf *r, const char *fmt, ...)
{
    if (!r->b || r->n >= r->cap) return;
    va_list ap; va_start(ap, fmt);
    int n = vsnprintf(r->b + r->n, r->cap - r->n, fmt, ap);
    va_end(ap);
    if (n > 0) {
        size_t add = (size_t)n;
        if (r->n + add >= r->cap) r->n = r->cap - 1;
        else r->n += add;
    }
}
static uint32_t fnv1a_buf(const void *data, size_t len)
{
    const uint8_t *p = (const uint8_t *)data;
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < len; i++) h = (h ^ p[i]) * 16777619u;
    return h ? h : 1u;
}
static unsigned char *read_all(const char *path, size_t *out_len)
{
    if (out_len) *out_len = 0;
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END); long sz = ftell(f); rewind(f);
    if (sz < 0) { fclose(f); return NULL; }
    unsigned char *b = (unsigned char *)malloc((size_t)sz + 1);
    if (!b) { fclose(f); return NULL; }
    size_t got = sz > 0 ? fread(b, 1, (size_t)sz, f) : 0;
    fclose(f);
    b[got] = 0;
    if (out_len) *out_len = got;
    return b;
}
static int write_all(const char *path, const void *buf, size_t len)
{
    FILE *f = fopen(path, "wb");
    if (!f) return -1;
    size_t w = fwrite(buf, 1, len, f);
    fclose(f);
    return w == len ? 0 : -1;
}
#ifdef _WIN32
static struct tm *gmtime_r(const time_t *t, struct tm *out)
{
    struct tm *p = gmtime(t);
    if (p) *out = *p;
    return p;
}
typedef struct {
    HANDLE h;
    WIN32_FIND_DATAA fd;
    int first;
} WinDir;
struct dirent { char d_name[260]; };
typedef WinDir DIR;
static DIR *opendir(const char *path)
{
    DWORD attr = GetFileAttributesA(path);
    if (attr == INVALID_FILE_ATTRIBUTES || !(attr & FILE_ATTRIBUTE_DIRECTORY)) return NULL;
    char pat[300];
    snprintf(pat, sizeof(pat), "%s\\*", path);
    WinDir *d = (WinDir *)calloc(1, sizeof(WinDir));
    d->h = FindFirstFileA(pat, &d->fd);
    if (d->h == INVALID_HANDLE_VALUE) { free(d); return NULL; }
    d->first = 1;
    return d;
}
static struct dirent *readdir(DIR *d)
{
    static struct dirent ent;
    if (d->first) { d->first = 0; }
    else if (!FindNextFileA(d->h, &d->fd)) return NULL;
    snprintf(ent.d_name, sizeof(ent.d_name), "%s", d->fd.cFileName);
    return &ent;
}
static void closedir(DIR *d) { if (d) { FindClose(d->h); free(d); } }
#endif
''' + filt + beta_slice + r'''
int main(int argc, char **argv)
{
    if (argc < 4) return 10;
    ZipPkg zp;
    int ndiag = 0;
    char csv[256] = "", zname[128] = "";
    int rc = build_beta_zip_ver(argv[1], "deadbeef", "11.00", argv[2], &zp, &ndiag, csv, sizeof(csv), zname, sizeof(zname));
    if (rc != 0) { fprintf(stderr, "build_beta_zip_ver rc=%d\n", rc); return 11; }
    if (write_all(argv[3], zp.buf, zp.len) != 0) return 12;
    free(zp.buf);
    printf("ZNAME=%s\n", zname);
    return 0;
}
'''
    bz_c = OUT / "beta_zip_ver_test.c"
    bz_exe = OUT / ("beta_zip_ver_test" + EXE)
    bz_c.write_bytes(c_code.encode("utf-8"))
    san_flags = host_san_flags(san_dir)
    subprocess.run([
        CLANG, *TARGET_ARGS, *san_flags,
        "-Wall", "-Wno-deprecated-declarations", "-Wno-unused-function",
        str(bz_c), "-o", str(bz_exe),
    ], check=True)

    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "bb_probe"
        cfg.mkdir()
        out_zip = pathlib.Path(td) / "out.zip"
        # Old launcher PKG version logs (2.37-beta15) - MUST be excluded when active plugin is 2.37-beta16!
        (cfg / "boot-CUSA00001.txt").write_bytes(b"1.0 [t:1 f:0] plugin_load enter: version=2.37-beta15 engine=classic\n")
        (cfg / "trace-CUSA00001.txt").write_bytes(b"VCFG trace\nversion: 2.37-beta15\nengine: classic\ntitle: CUSA00001\n")
        (cfg / "crash-CUSA00001.txt").write_bytes(b"=== CRASH ===\n  BUILD: version=2.37-beta15 engine=classic\n")
        # Active self-updated plugin logs (2.37-beta16) - MUST be included!
        (cfg / "boot-CUSA00002.txt").write_bytes(b"1.0 [t:1 f:0] plugin_load enter: version=2.37-beta16 engine=classic\n")
        (cfg / "trace-CUSA00002.txt").write_bytes(b"VCFG trace\nversion: 2.37-beta16\nengine: classic\ntitle: CUSA00002\n"
                                                  b"pad poll: user 268435456 handle 3\nhost 192.168.1.20 up\n")
        (cfg / "crash-CUSA00002.txt").write_bytes(b"=== CRASH ===\n  BUILD: version=2.37-beta16 engine=classic\n")

        r = subprocess.run([str(bz_exe), str(cfg), "2.37-beta16", str(out_zip)],
                           check=True, capture_output=True, text=True, env=san_env(san_dir))
        assert "v2.37-beta16" in r.stdout, r.stdout
        with zipfile.ZipFile(out_zip, "r") as zf:
            names = set(zf.namelist())
            assert "boot-CUSA00002.txt" in names and "trace-CUSA00002.txt" in names and "crash-CUSA00002.txt" in names, names
            assert "boot-CUSA00001.txt" not in names and "trace-CUSA00001.txt" not in names and "crash-CUSA00001.txt" not in names, names
            tr = zf.read("trace-CUSA00002.txt").decode("utf-8")
            assert "268435456" not in tr and "host xxx.xxx.x.xx up\n" in tr and "(1 private line left out)" in tr, tr
            assert "title: CUSA00002\n" in tr, tr
            mf = zf.read("manifest.txt").decode("utf-8")
            assert "version=2.37-beta16\n" in mf, mf
            assert "launcher_version=2.37-beta15\n" in mf, mf


def run_asan_ubsan_fuzzer(san_dir: pathlib.Path | None) -> str:
    fuzz_c = OUT / "update_fuzz.c"
    fuzz_exe = OUT / ("update_fuzz" + EXE)
    fuzz_c.write_bytes(C_FUZZ_HARNESS.encode("utf-8"))
    san_flags = host_san_flags(san_dir)
    subprocess.run([
        CLANG, *TARGET_ARGS, *san_flags,
        "-Wall", "-Wextra", "-Wno-deprecated-declarations", "-Wno-unused-function",
        f"-I{ROOT / 'launcher' / 'src'}",
        str(fuzz_c),
        str(ROOT / "launcher" / "src" / "update_client.c"),
        str(ROOT / "launcher" / "src" / "update_crypto.c"),
        str(ROOT / "launcher" / "third_party" / "monocypher.c"),
        str(ROOT / "launcher" / "third_party" / "monocypher-ed25519.c"),
        *NETLIBS, "-o", str(fuzz_exe),
    ], check=True)
    r = subprocess.run([str(fuzz_exe)], check=True, capture_output=True, text=True, env=san_env(san_dir))
    return r.stdout.strip()


class LocalUpdateServer:
    def __init__(self, static_root: pathlib.Path):
        self.static_root = static_root
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.corrupt_blob_sha: str | None = None
        self.truncate_blob_sha: str | None = None
        self.oversize_blob_sha: str | None = None
        self.oversize_blob_no_cl: bool = False
        self.override_bytes: dict[str, bytes] = {}
        self.omit_cl_paths: set[str] = set()
        self.tamper_sig: bool = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, fmt, *args):
                pass
            def do_GET(self):
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                outer.requests.append((self.path, hdrs))
                if self.path in outer.override_bytes:
                    data = outer.override_bytes[self.path]
                    self.send_response(200)
                    if self.path not in outer.omit_cl_paths:
                        self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                    self.wfile.flush()
                    return
                fp = outer.static_root / self.path.lstrip("/")
                if not fp.is_file():
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                data = fp.read_bytes()
                if self.path.endswith("/manifest.sig") and outer.tamper_sig:
                    b = bytearray(data); b[0] ^= 0xFF; data = bytes(b)
                if outer.corrupt_blob_sha and self.path.endswith(f"/blobs/{outer.corrupt_blob_sha}"):
                    b = bytearray(data); b[-1] ^= 0x01; data = bytes(b)
                if outer.truncate_blob_sha and self.path.endswith(f"/blobs/{outer.truncate_blob_sha}"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data[: len(data) // 2])
                    self.wfile.flush()
                    return
                if outer.oversize_blob_sha and self.path.endswith(f"/blobs/{outer.oversize_blob_sha}"):
                    big = data + b"X" * 256
                    self.send_response(200)
                    if not outer.oversize_blob_no_cl:
                        self.send_header("Content-Length", str(len(big)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(big)
                    self.wfile.flush()
                    return
                self.send_response(200)
                if self.path not in outer.omit_cl_paths:
                    self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class RawTcpOneShotServer:
    def __init__(self, handler_fn):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.stop_ev = threading.Event()
        self.connections = 0
        self.handler_fn = handler_fn
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        self.sock.settimeout(0.1)
        while not self.stop_ev.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket):
        try:
            conn.settimeout(2.0)
            req = b""
            try:
                req = conn.recv(4096)
            except OSError:
                pass
            self.handler_fn(conn, req, self.stop_ev)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self.stop_ev.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.5)


def make_sandbox(base: pathlib.Path, name: str, live_set: dict[str, bytes]) -> pathlib.Path:
    plug = base / name / "plugins"
    plug.mkdir(parents=True, exist_ok=True)
    for fn, data in live_set.items():
        (plug / fn).write_bytes(data)
    return plug


def read_live(plug: pathlib.Path) -> dict[str, bytes | None]:
    return {fn: (plug / fn).read_bytes() if (plug / fn).is_file() else None for fn in FILES}


def read_old(plug: pathlib.Path) -> dict[str, bytes | None]:
    return {fn: (plug / f"{fn}.old").read_bytes() if (plug / f"{fn}.old").is_file() else None for fn in FILES}


def publish_fixture(repo: pathlib.Path, key_pem: pathlib.Path, out: pathlib.Path,
                    version: str, prx_new: bytes, prx_cls: bytes,
                    min_build: int = LAUNCHER_BUILD):
    (repo / "VERSION").write_bytes((version + "\n").encode("utf-8"))
    subprocess.run(["git", "-C", str(repo), "commit", "-am", f"v {version}", "-q"], check=True)
    (repo / "build" / "vcfg").mkdir(parents=True, exist_ok=True)
    (repo / "build" / "classic").mkdir(parents=True, exist_ok=True)
    (repo / "build" / "vcfg" / "vcfg.prx").write_bytes(prx_new)
    (repo / "build" / "classic" / "vcfg_classic.prx").write_bytes(prx_cls)
    record_build.record_artifact(repo, "build/vcfg/vcfg.prx")
    record_build.record_artifact(repo, "build/classic/vcfg_classic.prx")
    return pub.publish(
        repo, key_pem, min_launcher_build=min_build,
        changelog_en=f"Release {version}", changelog_ru=f"Релиз {version}",
        out_dir=out,
    )


def serve_signed_raw(srv: LocalUpdateServer, priv_pem: pathlib.Path, raw_manifest: bytes,
                     omit_cl: bool = False) -> None:
    sig, _ = pub.sign_and_verify_ed25519(priv_pem, raw_manifest)
    srv.override_bytes["/vcfg/beta/manifest.json"] = raw_manifest
    srv.override_bytes["/vcfg/beta/manifest.sig"] = sig
    if omit_cl:
        srv.omit_cl_paths.add("/vcfg/beta/manifest.json")
    else:
        srv.omit_cl_paths.discard("/vcfg/beta/manifest.json")


def clear_overrides(srv: LocalUpdateServer) -> None:
    srv.override_bytes.clear()
    srv.omit_cl_paths.clear()


def main() -> int:
    san_dir = find_asan_runtime_dir()
    if san_dir and not WIN_HOST and "libclang_rt.asan" not in os.environ.get("LD_PRELOAD", ""):
        # the ASan runtime must be the first library of the process that dlopens the instrumented .so
        env = os.environ.copy()
        env["LD_PRELOAD"] = linux_san_preload()
        env["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=0"   # CPython itself leaks at exit
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
        sys.stdout.flush()
        os.execve(sys.executable, [sys.executable, "-u", *sys.argv], env)
    print(f"[INFO] Host clang ASan+UBSan: {'ENABLED (' + str(san_dir) + ')' if san_dir else 'UNAVAILABLE'}")
    if not san_dir and os.environ.get("VCFG_REQUIRE_SAN") == "1":
        print("[FAIL] VCFG_REQUIRE_SAN=1 but no ASan/UBSan runtime was found")
        return 1

    with tempfile.TemporaryDirectory() as td:
        base = pathlib.Path(td)
        keys_dir = base / "keys"
        unk_dir = base / "unknown_keys"
        assert keygen.main(["--out-dir", str(keys_dir)]) == 0
        assert keygen.main(["--out-dir", str(unk_dir)]) == 0
        pk0 = bytes.fromhex((keys_dir / "vcfg_update_primary_pub.hex").read_text().strip())
        pk1 = bytes.fromhex((keys_dir / "vcfg_update_next_pub.hex").read_text().strip())
        zero_pk = bytes(32)
        priv0 = keys_dir / "vcfg_update_primary_priv.pem"
        priv1 = keys_dir / "vcfg_update_next_priv.pem"
        priv_unknown = unk_dir / "vcfg_update_primary_priv.pem"

        OUT.mkdir(parents=True, exist_ok=True)
        test_keys_hdr = OUT / "test_keys.h"
        write_test_keys_header(test_keys_hdr, pk0, pk1)
        lib = build_dll(test_keys_hdr, san_dir)
        assert lib.host_keys_configured() == 1

        # 1. SHA-256 NIST vectors
        for msg in (b"", b"abc", b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", b"a" * 10000):
            want = hashlib.sha256(msg).hexdigest()
            for chunk in (0, 1, 7, 63, 64, 65):
                out = ctypes.create_string_buffer(65)
                lib.host_sha256_hex(msg, len(msg), chunk, out)
                assert out.value.decode("ascii") == want

        # 2. UI EN & RU rendering + modal prompt + version line + manual rollback button gating
        assert lib.host_test_ui_en_ru(str(ROOT / "launcher" / "assets" / "fonts").encode("utf-8")) == 0

        # 3. Fix (e): beta log ZIP active plugin version selection + separate launcher_version
        verify_beta_zip_active_plugin_version(san_dir)

        repo = base / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
        (repo / ".gitignore").write_bytes(b"build/\n")
        (repo / "VERSION").write_bytes(b"2.37-beta15\n")
        subprocess.run(["git", "-C", str(repo), "add", ".gitignore", "VERSION"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

        old_new = FSELF + b"BETA15_NEW_ENG" * 120
        old_cls = FSELF + b"BETA15_CLASSIC" * 160
        old_set = {"vcfg16.prx": old_new, "vcfg_classic51.prx": old_cls, "vcfg_alt_16.prx": old_cls}

        v1_new = FSELF + b"BETA16_NEW_ENG" * 130
        v1_cls = FSELF + b"BETA16_CLASSIC" * 180
        v1_set = {"vcfg16.prx": v1_new, "vcfg_classic51.prx": v1_cls, "vcfg_alt_16.prx": v1_cls}

        v2_new = FSELF + b"BETA17_NEW_ENG" * 140
        v2_cls = FSELF + b"BETA17_CLASSIC" * 190
        v2_set = {"vcfg16.prx": v2_new, "vcfg_classic51.prx": v2_cls, "vcfg_alt_16.prx": v2_cls}

        static_root = base / "www"
        publish_fixture(repo, priv0, static_root, "2.37-beta16", v1_new, v1_cls)
        v1_man_bytes = (static_root / "vcfg" / "beta" / "manifest.json").read_bytes()
        v1_sig_bytes = (static_root / "vcfg" / "beta" / "manifest.sig").read_bytes()

        srv = LocalUpdateServer(static_root)
        try:
            plug = make_sandbox(base, "guards", old_set)

            # 4. Release compile-time guards + all-zero startup gate + NO_CRYPTO fail-closed
            srv.requests.clear()
            verify_release_key_guards(test_keys_hdr, san_dir, plug, srv.port)
            assert len(srv.requests) == 0

            # 5. Privacy wire audit + REAL Monocypher check
            slot = ctypes.c_int(-1)
            ver = ctypes.create_string_buffer(32)
            srv.requests.clear()
            rc = lib.host_check_remote(
                str(plug).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            )
            assert rc == VCFG_UPD_AVAILABLE and slot.value == 0 and ver.value == b"2.37-beta16"
            assert len(srv.requests) == 2
            for req_path, hdrs in srv.requests:
                assert req_path in ("/vcfg/beta/manifest.json", "/vcfg/beta/manifest.sig")
                assert set(hdrs.keys()) == {"host", "connection"}, hdrs
                assert hdrs["connection"].lower() == "close"

            # 5b. Manifest for already-installed version (matching PKG_VER) -> NOT offered!
            rc = lib.host_check_remote(
                str(plug).encode(), b"2.37-beta16", b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            )
            assert rc == VCFG_UPD_NO_UPDATE, f"Same version as installed must return NO_UPDATE, got {rc}"

            # 5c. Fix (d): keep-alive server with Content-Length MUST finish immediately (no hang for EOF)
            def _keepalive_handler(c, req, ev):
                if b"/manifest.json" in req:
                    body = v1_man_bytes
                else:
                    body = v1_sig_bytes
                c.sendall(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode("ascii")
                    + body
                )
                ev.wait(8.0)  # Deliberately hold TCP socket open for 8 s!

            rs_ka = RawTcpOneShotServer(_keepalive_handler)
            try:
                t0 = time.monotonic()
                rc = lib.host_check_remote(
                    str(plug).encode(), PKG_VER, b"127.0.0.1", rs_ka.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 5000, ctypes.byref(slot), ver, 32,
                )
                dt = time.monotonic() - t0
                assert rc == VCFG_UPD_AVAILABLE and dt < 1.0, f"Keep-alive hung! rc={rc} dt={dt:.2f}s"
            finally:
                rs_ka.close()

            # 5d. Fix (d): total check deadline spans BOTH manifest.json + manifest.sig (never doubles timeout)
            def _two_stage_hang(c, req, ev):
                if b"/manifest.json" in req:
                    time.sleep(0.5)
                    c.sendall(
                        f"HTTP/1.1 200 OK\r\nContent-Length: {len(v1_man_bytes)}\r\nConnection: close\r\n\r\n".encode("ascii")
                        + v1_man_bytes
                    )
                else:
                    ev.wait(8.0)  # Hang on manifest.sig

            rs_bud = RawTcpOneShotServer(_two_stage_hang)
            try:
                t0 = time.monotonic()
                rc = lib.host_check_remote(
                    str(plug).encode(), PKG_VER, b"127.0.0.1", rs_bud.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 1200, ctypes.byref(slot), ver, 32,
                )
                dt = time.monotonic() - t0
                assert rc == VCFG_UPD_ERR_NET and dt < 2.2, f"Combined check budget failed: rc={rc} dt={dt:.2f}s"
            finally:
                rs_bud.close()

            # 6. All-zero keys rejected BEFORE network
            srv.requests.clear()
            rc = lib.host_check_remote_keys(
                str(plug).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, zero_pk, zero_pk, 0, 0, ctypes.byref(slot), ver, 32,
            )
            assert rc == VCFG_UPD_ERR_UNCONFIGURED_KEY and len(srv.requests) == 0

            # ===== ADVERSARIAL NETWORK & MANIFEST SUITE =====
            plug_adv = make_sandbox(base, "adversarial", old_set)

            # 7a. Unknown key -> BAD_SIG, 0 blob reqs
            srv.requests.clear()
            serve_signed_raw(srv, priv_unknown, v1_man_bytes)
            rc = lib.host_check_remote(
                str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            )
            clear_overrides(srv)
            assert rc == VCFG_UPD_ERR_BAD_SIG and not any("/blobs/" in p for p, _ in srv.requests)
            assert read_live(plug_adv) == old_set

            # 7b. Tampered sig -> BAD_SIG
            srv.tamper_sig = True
            rc = lib.host_check_remote(
                str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            )
            srv.tamper_sig = False
            assert rc == VCFG_UPD_ERR_BAD_SIG

            # 7c. 1-byte tamper in sha256 / version / name -> BAD_SIG
            sha_v1_new = hashlib.sha256(v1_new).hexdigest().encode("ascii")
            alt_chr = b"1" if sha_v1_new[0:1] != b"1" else b"2"
            for label, bad_bytes in [
                ("hash_byte", v1_man_bytes.replace(sha_v1_new, alt_chr + sha_v1_new[1:], 1)),
                ("ver_byte", v1_man_bytes.replace(b"2.37-beta16", b"2.37-beta19", 1)),
                ("name_byte", v1_man_bytes.replace(b"vcfg16.prx", b"vcfg17.prx", 1)),
            ]:
                srv.override_bytes["/vcfg/beta/manifest.json"] = bad_bytes
                srv.override_bytes["/vcfg/beta/manifest.sig"] = v1_sig_bytes
                rc = lib.host_check_remote(
                    str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
                )
                clear_overrides(srv)
                assert rc == VCFG_UPD_ERR_BAD_SIG, (label, rc)

            # 7d. Oversized blob sizes (> 32 MiB) -> BAD_MANIFEST pre-download
            for huge_sz in (32 * 1024 * 1024 + 1, 4 * 1024 * 1024 * 1024):
                m_obj = json.loads(v1_man_bytes.decode("utf-8"))
                m_obj["files"][0]["size"] = huge_sz
                serve_signed_raw(srv, priv0, (json.dumps(m_obj, indent=2) + "\n").encode("utf-8"))
                rc = lib.host_check_remote(
                    str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
                )
                clear_overrides(srv)
                assert rc == VCFG_UPD_ERR_BAD_MANIFEST

            # 7e. Malicious destination names -> BAD_MANIFEST
            for evil_name in ("../vcfg16.prx", "sub/vcfg16.prx", "..\\vcfg16.prx", "/data/evil.prx", "..", "evil.prx"):
                m_obj = json.loads(v1_man_bytes.decode("utf-8"))
                m_obj["files"][0]["name"] = evil_name
                serve_signed_raw(srv, priv0, (json.dumps(m_obj, indent=2) + "\n").encode("utf-8"))
                rc = lib.host_check_remote(
                    str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
                )
                clear_overrides(srv)
                assert rc == VCFG_UPD_ERR_BAD_MANIFEST

            # 7f. Oversized manifest (16385 > 16384) -> TOO_LARGE / BAD_MANIFEST
            big_man = v1_man_bytes + b" " * (16385 - len(v1_man_bytes))
            for omit_cl in (False, True):
                serve_signed_raw(srv, priv0, big_man, omit_cl=omit_cl)
                rc = lib.host_check_remote(
                    str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
                )
                clear_overrides(srv)
                assert rc == VCFG_UPD_ERR_TOO_LARGE
            assert lib.host_parse_manifest_raw(big_man, len(big_man)) == VCFG_UPD_ERR_BAD_MANIFEST

            # 7g. Duplicate keys & trailing garbage -> BAD_MANIFEST
            dup_cases = [
                ("dup_ver", v1_man_bytes.replace(b'"version": "2.37-beta16",', b'"version": "2.37-beta16",\n  "version": "2.37-beta99",', 1)),
                ("dup_sha", v1_man_bytes.replace(
                    b'"sha256": "' + sha_v1_new + b'"',
                    b'"sha256": "' + sha_v1_new + b'", "sha256": "' + sha_v1_new + b'"', 1)),
                ("dup_cl_en", v1_man_bytes.replace(
                    b'"changelog_en": "Release 2.37-beta16",',
                    b'"changelog_en": "A",\n  "changelog_en": "B",', 1)),
                ("dup_cl_alias", v1_man_bytes.replace(
                    b'"changelog_en": "Release 2.37-beta16",',
                    b'"changelog_en": "A",\n  "changelog": "B",', 1)),
                ("dup_unknown", v1_man_bytes.replace(
                    b'"channel": "beta",', b'"channel": "beta",\n  "extra": 1,\n  "extra": 2,', 1)),
                ("trailing_text", v1_man_bytes + b"garbage"),
                ("trailing_obj", v1_man_bytes + b"{}"),
                ("trailing_nul", v1_man_bytes + b"\x00"),
            ]
            for label, raw in dup_cases:
                serve_signed_raw(srv, priv0, raw)
                rc = lib.host_check_remote(
                    str(plug_adv).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
                )
                clear_overrides(srv)
                assert rc == VCFG_UPD_ERR_BAD_MANIFEST, (label, rc)

            # 7h. Adversarial raw TCP HTTP servers: redirects, chunked, CL attacks, hangs/slowloris
            for code in (301, 302, 307, 308):
                srv.requests.clear()
                rs = RawTcpOneShotServer(
                    lambda c, req, ev, cd=code, tp=srv.port: c.sendall(
                        f"HTTP/1.1 {cd} Redirect\r\nLocation: http://127.0.0.1:{tp}/vcfg/beta/manifest.json\r\n"
                        f"Content-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii")
                    )
                )
                try:
                    rc = lib.host_check_remote(
                        str(plug_adv).encode(), PKG_VER, b"127.0.0.1", rs.port, b"/vcfg/beta",
                        LAUNCHER_BUILD, 0, 1500, ctypes.byref(slot), ver, 32,
                    )
                    assert rc == VCFG_UPD_ERR_HTTP and len(srv.requests) == 0
                finally:
                    rs.close()

            chunked_body = f"{len(v1_man_bytes):x}\r\n".encode("ascii") + v1_man_bytes + b"\r\n0\r\n\r\n"
            rs = RawTcpOneShotServer(
                lambda c, req, ev: c.sendall(
                    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n" + chunked_body
                )
            )
            try:
                assert lib.host_check_remote(
                    str(plug_adv).encode(), PKG_VER, b"127.0.0.1", rs.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 1500, ctypes.byref(slot), ver, 32,
                ) == VCFG_UPD_ERR_HTTP
            finally:
                rs.close()

            for label, payload, want_rc in [
                ("cl_gt_body", b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\nConnection: close\r\n\r\n" + b"A" * 100, VCFG_UPD_ERR_TRUNCATED),
                ("cl_lt_body", b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\nConnection: close\r\n\r\n" + b"A" * 50, VCFG_UPD_ERR_TOO_LARGE),
                ("cl_dup", b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\nContent-Length: 20\r\n\r\n" + b"A" * 10, VCFG_UPD_ERR_HTTP),
                ("cl_garbage", b"HTTP/1.1 200 OK\r\nContent-Length: 10abc\r\n\r\n" + b"A" * 10, VCFG_UPD_ERR_HTTP),
                ("hdr_nul", b"HTTP/1.1 200 OK\r\nX-A: 1\x00Transfer-Encoding: chunked\r\n\r\nbody", VCFG_UPD_ERR_HTTP),
            ]:
                rs = RawTcpOneShotServer(lambda c, req, ev, pl=payload: c.sendall(pl))
                try:
                    rc = lib.host_check_remote(
                        str(plug_adv).encode(), PKG_VER, b"127.0.0.1", rs.port, b"/vcfg/beta",
                        LAUNCHER_BUILD, 0, 1500, ctypes.byref(slot), ver, 32,
                    )
                    assert rc == want_rc, (label, want_rc, rc)
                finally:
                    rs.close()

            def _hang_silent(c, req, ev): ev.wait(5.0)
            def _hang_partial(c, req, ev):
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nhello")
                ev.wait(5.0)
            def _hang_slowloris(c, req, ev):
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
                for _ in range(30):
                    if ev.is_set(): break
                    c.sendall(b"a"); time.sleep(0.12)

            for label, fn, want_rc in (
                ("silent_hang", _hang_silent, VCFG_UPD_ERR_NET),
                ("partial_hang", _hang_partial, VCFG_UPD_ERR_TRUNCATED),
                ("slowloris", _hang_slowloris, VCFG_UPD_ERR_TRUNCATED),
            ):
                rs = RawTcpOneShotServer(fn)
                try:
                    t0 = time.monotonic()
                    rc = lib.host_check_remote(
                        str(plug_adv).encode(), PKG_VER, b"127.0.0.1", rs.port, b"/vcfg/beta",
                        LAUNCHER_BUILD, 0, 1000, ctypes.byref(slot), ver, 32,
                    )
                    assert rc == want_rc and (time.monotonic() - t0) < 2.5, (label, rc)
                finally:
                    rs.close()

            # 8. dev_plugins precedence & min_launcher_build & unreachable port
            srv.requests.clear()
            assert lib.host_check_remote(
                str(plug).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 1, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_DEV_ACTIVE and len(srv.requests) == 0

            assert lib.host_check_remote(
                str(plug).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD - 1, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_NEEDS_NEW_PKG

            s_closed = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s_closed.bind(("127.0.0.1", 0))
            dead_port = s_closed.getsockname()[1]
            s_closed.close()
            assert lib.host_check_remote(
                str(plug).encode(), PKG_VER, b"127.0.0.1", dead_port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 1500, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_ERR_NET

            # 9. Blob attacks (wrong hash, truncated, oversize w/ & w/o CL, bad FSELF)
            plug_b = make_sandbox(base, "blob_attacks", old_set)
            assert lib.host_check_remote(
                str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_AVAILABLE

            srv.corrupt_blob_sha = hashlib.sha256(v1_cls).hexdigest()
            assert lib.host_apply_last(str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                       LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_ERR_HASH_MISMATCH
            srv.corrupt_blob_sha = None
            assert read_live(plug_b) == old_set and not any(p.name.endswith(".new") for p in plug_b.iterdir())

            srv.truncate_blob_sha = hashlib.sha256(v1_new).hexdigest()
            assert lib.host_apply_last(str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                       LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_ERR_TRUNCATED
            srv.truncate_blob_sha = None
            assert read_live(plug_b) == old_set and not any(p.name.endswith(".new") for p in plug_b.iterdir())

            for no_cl in (False, True):
                srv.oversize_blob_sha = hashlib.sha256(v1_new).hexdigest()
                srv.oversize_blob_no_cl = no_cl
                rc = lib.host_apply_last(str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                         LAUNCHER_BUILD, 0, None, None)
                srv.oversize_blob_sha = None
                srv.oversize_blob_no_cl = False
                assert rc == VCFG_UPD_ERR_TOO_LARGE and read_live(plug_b) == old_set

            elf_blob = b"\x7fELF" + b"NOT_FSELF" * 40
            elf_sha = hashlib.sha256(elf_blob).hexdigest()
            (static_root / "vcfg" / "beta" / "blobs" / elf_sha).write_bytes(elf_blob)
            bad_m = json.loads(v1_man_bytes.decode("utf-8"))
            bad_m["version"] = "2.37-beta99"
            bad_m["files"][0] = {"name": "vcfg16.prx", "size": len(elf_blob), "sha256": elf_sha}
            serve_signed_raw(srv, priv0, (json.dumps(bad_m, indent=2) + "\n").encode("utf-8"))
            try:
                assert lib.host_check_remote(
                    str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
                ) == VCFG_UPD_AVAILABLE
                assert lib.host_apply_last(str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                           LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_ERR_BAD_FSELF
                assert read_live(plug_b) == old_set
            finally:
                clear_overrides(srv)
                (static_root / "vcfg" / "beta" / "blobs" / elf_sha).unlink()

            # Restore g_last_manifest to v1 (2.37-beta16)
            assert lib.host_check_remote(
                str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_AVAILABLE

            # ===== 10. HAPPY PATH: INSTALL -> INFO -> SAME VERSION NOT OFFERED -> MANUAL ROLLBACK -> PKG REINSTALL =====
            plug_h = make_sandbox(base, "happy", old_set)
            assert get_info(lib, plug_h) == ("2.37-beta15", "", 0, 0)
            rb_ver = ctypes.create_string_buffer(32)
            assert lib.host_rollback(str(plug_h).encode(), PKG_VER, LAUNCHER_BUILD, None, rb_ver, 32) == VCFG_UPD_ERR_NO_PREVIOUS

            assert lib.host_apply_last(str(plug_h).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                       LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_OK
            assert read_live(plug_h) == v1_set and read_old(plug_h) == old_set
            assert not any(p.name.endswith(".new") for p in plug_h.iterdir())
            assert get_info(lib, plug_h) == ("2.37-beta16", "2.37-beta15", 1, 1)

            # Same version as installed -> NOT offered!
            assert lib.host_check_remote(
                str(plug_h).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_NO_UPDATE

            # Second update (Slot 1 standby key -> 2.37-beta17) replaces .old with 2.37-beta16
            publish_fixture(repo, priv1, static_root, "2.37-beta17", v2_new, v2_cls)
            assert lib.host_check_remote(
                str(plug_h).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_AVAILABLE and slot.value == 1 and ver.value == b"2.37-beta17"
            assert lib.host_apply_last(str(plug_h).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                       LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_OK
            assert read_live(plug_h) == v2_set and read_old(plug_h) == v1_set
            assert get_info(lib, plug_h) == ("2.37-beta17", "2.37-beta16", 1, 1)

            # An OLD signed build (2.37-beta16) while 2.37-beta17 is installed is NOT offered: since commit 1c3291d
            # (UPDFIX H1) updates only move forward by the manifest seq; this assert used to document the known gap
            # (replay / stale server file downgraded the plugins), not a requirement.
            srv.override_bytes["/vcfg/beta/manifest.json"] = v1_man_bytes
            srv.override_bytes["/vcfg/beta/manifest.sig"] = v1_sig_bytes
            assert lib.host_check_remote(
                str(plug_h).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_NO_UPDATE
            clear_overrides(srv)

            # Manual rollback: restores 2.37-beta16 from .old, consumes .old, keeps is_updated=1!
            assert lib.host_rollback(str(plug_h).encode(), PKG_VER, LAUNCHER_BUILD, None, rb_ver, 32) == VCFG_UPD_OK
            assert rb_ver.value == b"2.37-beta16"
            assert read_live(plug_h) == v1_set
            assert not any(p.name.endswith(".old") or p.name.endswith(".new") for p in plug_h.iterdir())
            assert get_info(lib, plug_h) == ("2.37-beta16", "", 0, 1)

            # PKG reinstall clears .new / .old / vcfg_plugins.ver*
            (plug_h / "vcfg16.prx.new").write_bytes(v2_new)
            (plug_h / "vcfg16.prx.old").write_bytes(old_new)
            (plug_h / "vcfg_plugins.ver.new").write_bytes(b"version=2.37-beta17\n")
            assert lib.host_pkg_reinstall(str(plug_h).encode(), PKG_VER, LAUNCHER_BUILD) == VCFG_UPD_OK
            assert not any(p.name.endswith(".new") or p.name.endswith(".old") or "vcfg_plugins.ver" in p.name
                           for p in plug_h.iterdir())
            assert get_info(lib, plug_h) == ("2.37-beta15", "", 0, 0)

            # Point g_last_manifest back to v1 (2.37-beta16) for fault-injection matrices
            srv.override_bytes["/vcfg/beta/manifest.json"] = v1_man_bytes
            srv.override_bytes["/vcfg/beta/manifest.sig"] = v1_sig_bytes
            assert lib.host_check_remote(
                str(plug_b).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, 0, ctypes.byref(slot), ver, 32,
            ) == VCFG_UPD_AVAILABLE

            # ===== 11. ENOSPC & RENAME FAILURE AT EVERY STEP OF INSTALL (Fix (a)) =====
            # 11a. ENOSPC on every write target (.new download, dedup copy, ver.new, initial ver)
            for fail_target in (b"vcfg16.prx.new", b"vcfg_classic51.prx.new", b"vcfg_alt_16.prx.new",
                                b"vcfg_plugins.ver.new", b"vcfg_plugins.ver"):
                plug_d = make_sandbox(base, f"enospc_{fail_target.decode().replace('.', '_')}", old_set)
                wl_cb = WL_CB_TYPE(lambda path, nb, t=fail_target: 1 if path.endswith(t) else 0)
                rc = lib.host_apply_last(
                    str(plug_d).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, None, ctypes.cast(wl_cb, ctypes.c_void_p).value,
                )
                assert rc == VCFG_UPD_ERR_DISK_FULL, (fail_target, rc)
                assert read_live(plug_d) == old_set
                assert not any(p.name.endswith(".new") for p in plug_d.iterdir())

            # 11b. Record all FS ops in install (both fresh AND over existing .old!)
            plug_cnt = make_sandbox(base, "inst_op_count", old_set)
            inst_ops: list[tuple[str, str, str]] = []
            cnt_cb = FS_OP_CB_TYPE(lambda op, a, b: (inst_ops.append((op.decode(), pathlib.Path(a.decode()).name, pathlib.Path(b.decode()).name if b else "")), 0)[1])
            assert lib.host_apply_last(
                str(plug_cnt).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, ctypes.cast(cnt_cb, ctypes.c_void_p).value, None,
            ) == VCFG_UPD_OK
            assert len(inst_ops) >= 18

            # 11c. Inject OS rename failure (return 2 -> VCFG_UPD_ERR_FS) at EVERY before_rename in install!
            rename_err_count = 0
            for idx, (op_name, a_name, b_name) in enumerate(inst_ops, 1):
                if op_name != "before_rename":
                    continue
                rename_err_count += 1
                plug_e = make_sandbox(base, f"inst_ren_err_{idx}", old_set)
                step = [0]
                def _fail_ren(op, a, b, target=idx, st=step):
                    st[0] += 1
                    return 2 if st[0] == target else 0
                fcb = FS_OP_CB_TYPE(_fail_ren)
                rc = lib.host_apply_last(
                    str(plug_e).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, ctypes.cast(fcb, ctypes.c_void_p).value, None,
                )
                assert rc == VCFG_UPD_ERR_FS, f"Install rename fail at step {idx} ({a_name}->{b_name}) returned {rc}"
                assert read_live(plug_e) == old_set, f"Incomplete/mixed live set after rename fail at {idx}"
                assert not any(p.name.endswith(".new") for p in plug_e.iterdir())
            assert rename_err_count >= 8

            # ===== 12. POWER CUT AT EVERY SINGLE STEP OF INSTALL SWITCH =====
            inst_cuts_old = 0
            inst_cuts_new = 0
            for cut_at in range(1, len(inst_ops) + 1):
                plug_f = make_sandbox(base, f"pl_inst_{cut_at}", old_set)
                step = [0]
                def _cut(op, a, b, target=cut_at, st=step):
                    st[0] += 1
                    return 1 if st[0] == target else 0
                fcb = FS_OP_CB_TYPE(_cut)
                arc = lib.host_apply_last(
                    str(plug_f).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                    LAUNCHER_BUILD, 0, ctypes.cast(fcb, ctypes.c_void_p).value, None,
                )
                assert arc == VCFG_UPD_ERR_FAULT_ABORT, (cut_at, arc)

                rmsg = ctypes.create_string_buffer(128)
                rrc = lib.host_recover(str(plug_f).encode(), PKG_VER, LAUNCHER_BUILD, None, rmsg, 128)
                live_after = read_live(plug_f)
                assert not any(p.name.endswith(".new") for p in plug_f.iterdir()), f".new left at cut {cut_at}"
                if live_after == old_set:
                    inst_cuts_old += 1
                    inst_v, _, _, _ = get_info(lib, plug_f)
                    assert inst_v == "2.37-beta15", (cut_at, inst_v)
                elif live_after == v1_set:
                    inst_cuts_new += 1
                    assert read_old(plug_f) == old_set, f".old incomplete at cut {cut_at}"
                    assert get_info(lib, plug_f) == ("2.37-beta16", "2.37-beta15", 1, 1), (cut_at, get_info(lib, plug_f))
                else:
                    raise AssertionError(f"MIXED/CORRUPT SET at install cut {cut_at} ({inst_ops[cut_at - 1]}), rrc={rrc}")
            assert inst_cuts_old > 0 and inst_cuts_new > 0

            # 12b. Interrupted switch with corrupt/missing .new -> recovery puts .old back!
            plug_cor = make_sandbox(base, "pl_corrupt_new", v1_set)
            for fn in FILES:
                (plug_cor / f"{fn}.old").write_bytes(old_set[fn])
            (plug_cor / "vcfg_plugins.ver.old").write_bytes(b"version=2.37-beta15\nfor_build=1795000000\n")
            (plug_cor / "vcfg16.prx").unlink()  # simulate missing live file
            (plug_cor / "vcfg16.prx.new").write_bytes(FSELF + b"CORRUPT" * 10)
            rmsg = ctypes.create_string_buffer(128)
            assert lib.host_recover(str(plug_cor).encode(), PKG_VER, LAUNCHER_BUILD, None, rmsg, 128) == VCFG_UPD_REC_RESTORED_OLD
            assert read_live(plug_cor) == old_set
            assert not any(p.name.endswith(".new") for p in plug_cor.iterdir())

            # 12c. Unrecoverable (missing live + missing .new + missing .old) -> REC_NEED_PKG
            plug_unrec = make_sandbox(base, "pl_unrec", old_set)
            (plug_unrec / "vcfg16.prx").unlink()
            assert lib.host_recover(str(plug_unrec).encode(), PKG_VER, LAUNCHER_BUILD, None, rmsg, 128) == VCFG_UPD_REC_NEED_PKG

            # 12d. Double power cut: cut mid-install AND cut mid-recovery -> second recovery still completes 100% NEW!
            plug_dbl = make_sandbox(base, "pl_double_cut", old_set)
            # Find first Phase A before_rename (live[0] -> old[0]) and cut right AFTER it
            after_first_live_old = next(
                i for i, (op, a, b) in enumerate(inst_ops, 1)
                if op == "after_rename" and a == "vcfg16.prx" and b == "vcfg16.prx.old"
            )
            st1 = [0]
            cb1 = FS_OP_CB_TYPE(lambda op, a, b: (st1.__setitem__(0, st1[0] + 1), 1 if st1[0] == after_first_live_old else 0)[1])
            assert lib.host_apply_last(
                str(plug_dbl).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                LAUNCHER_BUILD, 0, ctypes.cast(cb1, ctypes.c_void_p).value, None,
            ) == VCFG_UPD_ERR_FAULT_ABORT
            st2 = [0]
            cb2 = FS_OP_CB_TYPE(lambda op, a, b: (st2.__setitem__(0, st2[0] + 1), 1 if st2[0] == 3 else 0)[1])
            assert lib.host_recover(str(plug_dbl).encode(), PKG_VER, LAUNCHER_BUILD,
                                    ctypes.cast(cb2, ctypes.c_void_p).value, rmsg, 128) == VCFG_UPD_ERR_FAULT_ABORT
            assert lib.host_recover(str(plug_dbl).encode(), PKG_VER, LAUNCHER_BUILD, None, rmsg, 128) == VCFG_UPD_REC_COMPLETED_NEW
            assert read_live(plug_dbl) == v1_set and read_old(plug_dbl) == old_set

            # ===== 13. MANUAL ROLLBACK: POWER CUT & RENAME FAILURE AT EVERY STEP =====
            plug_rbc = make_sandbox(base, "rb_op_count", old_set)
            assert lib.host_apply_last(str(plug_rbc).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                       LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_OK
            rb_ops: list[tuple[str, str, str]] = []
            rb_cnt_cb = FS_OP_CB_TYPE(lambda op, a, b: (rb_ops.append((op.decode(), pathlib.Path(a.decode()).name, pathlib.Path(b.decode()).name if b else "")), 0)[1])
            assert lib.host_rollback(str(plug_rbc).encode(), PKG_VER, LAUNCHER_BUILD,
                                     ctypes.cast(rb_cnt_cb, ctypes.c_void_p).value, rb_ver, 32) == VCFG_UPD_OK
            assert len(rb_ops) >= 14

            # 13a. Rename failure at EVERY before_rename in manual rollback -> error + complete v1 live + complete old backup
            rb_ren_errs = 0
            for idx, (op_name, a_name, b_name) in enumerate(rb_ops, 1):
                if op_name != "before_rename":
                    continue
                rb_ren_errs += 1
                plug_re = make_sandbox(base, f"rb_ren_err_{idx}", old_set)
                assert lib.host_apply_last(str(plug_re).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                           LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_OK
                st = [0]
                cb = FS_OP_CB_TYPE(lambda op, a, b, t=idx, s=st: (s.__setitem__(0, s[0] + 1), 2 if s[0] == t else 0)[1])
                rc = lib.host_rollback(str(plug_re).encode(), PKG_VER, LAUNCHER_BUILD,
                                       ctypes.cast(cb, ctypes.c_void_p).value, rb_ver, 32)
                assert rc == VCFG_UPD_ERR_FS, (idx, a_name, b_name, rc)
                assert read_live(plug_re) == v1_set and read_old(plug_re) == old_set
                assert get_info(lib, plug_re) == ("2.37-beta16", "2.37-beta15", 1, 1)
            assert rb_ren_errs >= 7

            # 13b. Power cut at EVERY step of manual rollback -> recovery leaves 100% v1 OR 100% old (never mixed!)
            rb_cuts_stay = 0
            rb_cuts_old = 0
            for cut_at in range(1, len(rb_ops) + 1):
                plug_rf = make_sandbox(base, f"pl_rb_{cut_at}", old_set)
                assert lib.host_apply_last(str(plug_rf).encode(), PKG_VER, b"127.0.0.1", srv.port, b"/vcfg/beta",
                                           LAUNCHER_BUILD, 0, None, None) == VCFG_UPD_OK
                st = [0]
                cb = FS_OP_CB_TYPE(lambda op, a, b, t=cut_at, s=st: (s.__setitem__(0, s[0] + 1), 1 if s[0] == t else 0)[1])
                assert lib.host_rollback(str(plug_rf).encode(), PKG_VER, LAUNCHER_BUILD,
                                         ctypes.cast(cb, ctypes.c_void_p).value, rb_ver, 32) == VCFG_UPD_ERR_FAULT_ABORT
                lib.host_recover(str(plug_rf).encode(), PKG_VER, LAUNCHER_BUILD, None, rmsg, 128)
                live_after = read_live(plug_rf)
                assert not any(p.name.endswith(".new") for p in plug_rf.iterdir()), f".new left at rb cut {cut_at}"
                if live_after == v1_set:
                    rb_cuts_stay += 1
                    assert read_old(plug_rf) == old_set
                    assert get_info(lib, plug_rf) == ("2.37-beta16", "2.37-beta15", 1, 1)
                elif live_after == old_set:
                    rb_cuts_old += 1
                    assert not any(p.name.endswith(".old") for p in plug_rf.iterdir())
                    inst_v, prev_v, can_rb, _ = get_info(lib, plug_rf)
                    assert inst_v == "2.37-beta15" and prev_v == "" and can_rb == 0
                else:
                    raise AssertionError(f"MIXED/CORRUPT SET at rollback cut {cut_at} ({rb_ops[cut_at - 1]})")
            assert rb_cuts_stay > 0 and rb_cuts_old > 0

        finally:
            srv.close()

    # 14. ASan + UBSan fuzz loop: 100,000 manifests + 100,000 HTTP responses
    fuzz_out = run_asan_ubsan_fuzzer(san_dir)
    print(fuzz_out)
    print(
        f"test_update_client (Round 3 simplified): ALL SUITES PASSED under REAL Monocypher Ed25519"
        f"{' + ASan/UBSan' if san_dir else ''} "
        f"(install cuts={len(inst_ops)} [old={inst_cuts_old}, new={inst_cuts_new}], "
        f"install rename errs={rename_err_count}, rollback cuts={len(rb_ops)} [stay={rb_cuts_stay}, old={rb_cuts_old}], "
        f"rollback rename errs={rb_ren_errs}, keep-alive fast finish, 5s total budget, beta ZIP active ver)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
