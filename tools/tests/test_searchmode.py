#!/usr/bin/env python3
"""SEARCHMODE + SEARCHMODE-b regression & integration tests:
  T1. SEARCH mode budgets (25 ms piece walk, gap 1, 15 s CPU cap, 1s/2s/4s scan pauses, 5 s writer-unknown pause)
      and removal of the 24/64 piece limit (an 80-piece heavy frame walks to PM4_RS_DONE 'complete').
  T2. SEARCH -> LOCKED on confirmed vectors (all scanners off: walk, gvp, pairs, profile, cam; zero scans across +200 s
      covering the CUSA13323 86 s -> 192 s span), LOCKED -> SEARCH on target loss with KEEPVEC 10 s retry, and back to
      LOCKED on re-confirmation.
  T3. Camera survival after velocity GIVE_UP (CUSA05571 scenario): depth kept alive + 2.5 s cam-only scans while cam_cb
      searches; LOCKED + deferred GVCAM unmap when camera confirms; full gv_scan stop if cam_cb gives up (6 zero-CB
      game scans).
  T4. Static checks: main.c !gv_search_locked() gates, atomic gv_zfg_invalid, untouched gvcam.h / pm4scan.*, ASCII.
  T5. SEARCHMODE-b review fixes (all verified to fail on 95dda1a via --verify-base-fails):
      R1: Universal CPU/time search bound on non-gv_scan paths (mv_fg default / gv_wide) + slow 120 s / 10 ms fallback
          after velocity give-up (g_mvw_gaveup / budget).
      R4: Mid-frame SEARCH -> LOCKED resets R.begun = 0 (and R.mode = 0).
      R5: 10 s retry of confirmed target (vc_retry_ready / gvc_seed_v) resets V.mem_addr = 0 and re-checks readability.
      R6: Atomic gv_zfg_invalid across submit + IO threads (seqlock CAS, no odd Z.gen leak or double Z.lost++).
      R3: Camera-trusted LOCKED unlocks for rare 10 s slow depth rescan when Z.ok is lost, then re-locks on restore.
      R7: A title with vectors FOUND this session / in gvcache, then lost for good, obeys the walk-CPU / time cap: after it
          default slow budgets (10 ms, 24 pieces, 2 s pauses), no give-up; re-LOCK resets the cap (fails on 65677c1:
          `--verify-base-fails R7` with VCFG_TEST_ROOT at a 65677c1 tree).
      R8: Trusted vectors but no capturable depth target (never LOCKED) also obey the cap -> slow depth search, vectors
          kept (fails on 1908585).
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
SRC = ROOT / "classic" / "source"
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "searchmode"))).resolve()


def find_toolchain():
    cfg_p = ROOT / "config.json"
    if (sys.platform == "win32" or "--lli" in sys.argv) and cfg_p.exists():
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        llvm = pathlib.Path(cfg["llvm_bin"])
        return ("win_lli", str(llvm / "clang.exe"), str(llvm / "lli.exe"))
    for c in ("clang", "gcc", "cc"):
        p = shutil.which(c)
        if p:
            return ("native_cc", p, None)
    if cfg_p.exists():
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        llvm = pathlib.Path(cfg["llvm_bin"])
        return ("win_lli", str(llvm / "clang.exe"), str(llvm / "lli.exe"))
    raise RuntimeError("no host C compiler found")


COMMON_H = r"""#pragma once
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
"""


DRIVER_C = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#if defined(SM_PTHREAD)
#include <pthread.h>
#endif

#define VN_HOST 1
#define SLOG_HOST 1
#define PROF_HOST 1

static uint64_t g_now = 1000000ull;
static uint64_t g_clock_step_per_pkt = 0;

uint64_t vn_now(void) { return g_now; }
int vn_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
void vn_host_send(const char *msg) { (void)msg; }

uint64_t slog_now(void) { return g_now; }
int slog_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
int slog_host_open(const char *path, const char *old) { (void)path; (void)old; return -1; }
int slog_host_write(int fd, const char *s, size_t n) { (void)fd; (void)s; return (int)n; }

static uint32_t g_prof_opens = 0, g_prof_writes = 0;
uint64_t prof_now(void) { return g_now; }
int prof_flag_read(char *b, int cap) {
    const char *s = "*\n";
    int n = (int)strlen(s);
    if (n >= cap) n = cap - 1;
    memcpy(b, s, (size_t)n);
    b[n] = 0;
    return n;
}
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; g_prof_opens++; return 7; }
int host_prof_io_write(int fd, const void *p, size_t n) { (void)fd; (void)p; g_prof_writes++; return (int)n; }
void prof_close(int fd) { (void)fd; }
void prof_host_mid(void) {}

#include <Common.h>

#include "vnotify.c"
#include "scanlog.c"
#include "pm4scan.c"
#include "gvcal.c"
#include "gvwide.c"
#include "camcb.c"
#define fabs_   gvf_fabs_
#define dabs_   gvf_dabs_
#define sqrt_   gvf_sqrt_
#define finite_ gvf_finite_
#define dec_set gvf_dec_set
#define kth     gvf_kth
#define g_tmp   gvf_tmp
#define g_keep  gvf_keep
#include "gvfit.c"
#undef fabs_
#undef dabs_
#undef sqrt_
#undef finite_
#undef dec_set
#undef kth
#undef g_tmp
#undef g_keep

static char g_cur_title[16] = "CUSA13323";
static char g_cur_ver[8] = "02.19";

uint64_t sceKernelGetProcessTime(void) {
    if (g_clock_step_per_pkt) g_now += g_clock_step_per_pkt;
    return g_now;
}
int sceKernelIsNeoMode(void) { return 0; }
int sys_sdk_proc_info(struct proc_info *pi) {
    strcpy(pi->titleid, g_cur_title);
    strcpy(pi->version, g_cur_ver);
    return 0;
}

typedef struct { char path[112]; char text[1024]; int used; } mem_file_t;
static mem_file_t g_fs[16];
static int g_open_idx[32];

static void fs_clear(void) {
    memset(g_fs, 0, sizeof(g_fs));
    for (int i = 0; i < 32; i++) g_open_idx[i] = -1;
}
static void fs_set(const char *path, const char *text) {
    for (int i = 0; i < 16; i++) {
        if (g_fs[i].used && strcmp(g_fs[i].path, path) == 0) {
            snprintf(g_fs[i].text, sizeof(g_fs[i].text), "%s", text);
            return;
        }
    }
    for (int i = 0; i < 16; i++) {
        if (!g_fs[i].used) {
            g_fs[i].used = 1;
            snprintf(g_fs[i].path, sizeof(g_fs[i].path), "%s", path);
            snprintf(g_fs[i].text, sizeof(g_fs[i].text), "%s", text);
            return;
        }
    }
}
static const char *fs_get(const char *path) {
    for (int i = 0; i < 16; i++)
        if (g_fs[i].used && strcmp(g_fs[i].path, path) == 0) return g_fs[i].text;
    return NULL;
}

int32_t sceKernelOpen(const char *p, int f, int m) {
    (void)f; (void)m;
    for (int i = 0; i < 16; i++) {
        if (g_fs[i].used && strcmp(g_fs[i].path, p) == 0) {
            for (int fd = 3; fd < 32; fd++) {
                if (g_open_idx[fd] < 0) { g_open_idx[fd] = i; return fd; }
            }
        }
    }
    return -1;
}
int64_t sceKernelRead(int32_t fd, void *b, size_t n) {
    if (fd < 3 || fd >= 32 || g_open_idx[fd] < 0) return -1;
    const char *s = g_fs[g_open_idx[fd]].text;
    size_t sl = strlen(s);
    if (sl > n) sl = n;
    memcpy(b, s, sl);
    g_open_idx[fd] = -1;
    return (int64_t)sl;
}
int32_t sceKernelClose(int32_t fd) {
    if (fd >= 3 && fd < 32) g_open_idx[fd] = -1;
    return 0;
}
int32_t sceKernelMkdir(const char *p, int m) { (void)p; (void)m; return 0; }
int32_t sceKernelUnlink(const char *p) {
    for (int i = 0; i < 16; i++)
        if (g_fs[i].used && strcmp(g_fs[i].path, p) == 0) g_fs[i].used = 0;
    return 0;
}
int64_t sceKernelWrite(int32_t fd, const void *b, size_t n) { (void)fd; (void)b; return (int64_t)n; }

// Pure ISO-C FlexibleMemory + DirectMemory simulation (0 sys/mman.h, 0 windows.h: portable to Windows lli & POSIX)
static size_t g_flex_avail = 64u << 20;
static void *g_map_raw[128], *g_map_al[128];
static size_t g_map_sz[128];
static uint32_t g_nmaps = 0;

int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = g_flex_avail; return 0; }
int32_t sceKernelMapFlexibleMemory(void **a, size_t len, int prot, int flags) {
    (void)prot; (void)flags;
    for (uint32_t i = 0; i < 128u; i++) {
        if (i == g_nmaps || !g_map_al[i]) {
            void *r = calloc(1, len + 0x10000u);
            if (!r) return -1;
            void *al = (void *)(((uintptr_t)r + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
            g_map_raw[i] = r; g_map_al[i] = al; g_map_sz[i] = len;
            if (i == g_nmaps) g_nmaps++;
            *a = al;
            return 0;
        }
    }
    return -1;
}
int32_t sceKernelMunmap(void *a, size_t len) {
    (void)len;
    for (uint32_t i = 0; i < g_nmaps; i++) {
        if (g_map_al[i] == a) {
            free(g_map_raw[i]);
            g_map_raw[i] = NULL; g_map_al[i] = NULL; g_map_sz[i] = 0;
            return 0;
        }
    }
    return 0;
}

// Simulated 40-bit GPU RT addresses (never CPU-dereferenced) + host PM4 DCB buffers (CPU-dereferenced)
#define SIM_GPU_BASE  0x1100000000ull
#define SIM_Z_ADDR    (SIM_GPU_BASE + (8ull  << 20))
#define SIM_VEL_ADDR  (SIM_GPU_BASE + (20ull << 20))
#define SIM_HALF_ADDR (SIM_GPU_BASE + (32ull << 20))
#define SIM_COL_ADDR  (SIM_GPU_BASE + (40ull << 20))
#define SIM_DISP0     (SIM_GPU_BASE + (56ull << 20))
#define SIM_DISP1     (SIM_GPU_BASE + (68ull << 20))
#define SIM_GPU_STUB  ((uint8_t *)(uintptr_t)0x0700000000ull)

static int g_vel_mapped = 1, g_z_mapped = 1;
static uintptr_t g_host_lo1 = 0, g_host_hi1 = 0;
static uintptr_t g_host_lo2 = 0, g_host_hi2 = 0;

static int addr_mapped_check(uintptr_t a, uintptr_t *out_s, uintptr_t *out_e, int *out_direct) {
    if (a >= SIM_VEL_ADDR && a < SIM_VEL_ADDR + (12ull << 20)) {
        if (!g_vel_mapped) return 0;
        *out_s = SIM_VEL_ADDR; *out_e = SIM_VEL_ADDR + (12ull << 20); *out_direct = 1; return 1;
    }
    if (a >= SIM_Z_ADDR && a < SIM_Z_ADDR + (12ull << 20)) {
        if (!g_z_mapped) return 0;
        *out_s = SIM_Z_ADDR; *out_e = SIM_Z_ADDR + (12ull << 20); *out_direct = 1; return 1;
    }
    if (a >= SIM_GPU_BASE && a < SIM_GPU_BASE + (96ull << 20)) {
        *out_s = a & ~0xFFFFull; *out_e = (a & ~0xFFFFull) + 0x1000000ull; *out_direct = 1; return 1;
    }
    if (a >= 0x0700000000ull && a < 0x0701000000ull) {
        *out_s = 0x0700000000ull; *out_e = 0x0701000000ull; *out_direct = 1; return 1;
    }
    if (g_host_lo1 && a >= g_host_lo1 && a < g_host_hi1) {
        *out_s = g_host_lo1; *out_e = g_host_hi1; *out_direct = 0; return 1;
    }
    if (g_host_lo2 && a >= g_host_lo2 && a < g_host_hi2) {
        *out_s = g_host_lo2; *out_e = g_host_hi2; *out_direct = 0; return 1;
    }
    for (uint32_t i = 0; i < g_nmaps; i++) {
        uintptr_t b = (uintptr_t)g_map_al[i];
        if (b && a >= b && a < b + g_map_sz[i]) {
            *out_s = b; *out_e = b + g_map_sz[i]; *out_direct = 0; return 1;
        }
    }
    return 0;
}

int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize) {
    (void)flags; (void)infoSize;
    uintptr_t s = 0, e = 0; int direct = 0;
    if (!addr_mapped_check((uintptr_t)addr, &s, &e, &direct)) return -1;
    memset(info, 0, sizeof(*info));
    info->unk01 = (void *)s;
    info->unk02 = (void *)e;
    info->unk04 = 0x33;
    info->unk05 = direct ? 3 : 0;
    info->isCommitted = 1;
    info->isDirectMemory = direct ? 1u : 0u;
    info->isFlexibleMemory = direct ? 0u : 1u;
    return 0;
}
int32_t sceKernelQueryMemoryProtection(void *addr, void **start, void **end, int32_t *prot) {
    uintptr_t s = 0, e = 0; int direct = 0;
    if (!addr_mapped_check((uintptr_t)addr, &s, &e, &direct)) return -1;
    if (start) *start = (void *)s;
    if (end) *end = (void *)e;
    if (prot) *prot = 0x33;
    return 0;
}

static char g_bb_dir[512];
static void map_bb_path(const char *path, char *out, size_t cap) {
    if (g_bb_dir[0] && strncmp(path, "/data/bb_probe/", 15) == 0)
        snprintf(out, cap, "%s/%s", g_bb_dir, path + 15);
    else
        snprintf(out, cap, "%s", path);
}
static FILE *host_fopen(const char *path, const char *mode) {
    char p[640];
    map_bb_path(path, p, sizeof(p));
    return fopen(p, mode);
}
static int host_rename(const char *src, const char *dst) {
    char s[640], d[640];
    map_bb_path(src, s, sizeof(s));
    map_bb_path(dst, d, sizeof(d));
    (void)remove(d);   // Windows msvcrt rename() fails with EEXIST unless dst is removed first
    int r = rename(s, d);
    if (r == 0 && strncmp(dst, "/data/bb_probe/", 15) == 0) {
        FILE *f = fopen(d, "rb");
        if (f) {
            char buf[2048];
            size_t n = fread(buf, 1, sizeof(buf) - 1u, f);
            buf[n] = 0;
            fclose(f);
            fs_set(dst, buf);
        }
    }
    return r;
}

static char g_log[131072];
static size_t g_log_len = 0;
static volatile uint32_t g_lg_lock = 0;
static void log_clear(void) { g_log_len = 0; g_log[0] = 0; }
static int log_seen(const char *s) { return strstr(g_log, s) != NULL; }
void lg(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void lg(const char *fmt, ...) {
    char b[512];
    va_list ap; va_start(ap, fmt);
    int k = vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    if (k <= 0) return;
    size_t n = (size_t)k < sizeof(b) ? (size_t)k : sizeof(b) - 1u;
    while (__atomic_exchange_n(&g_lg_lock, 1u, __ATOMIC_ACQUIRE)) {}
    if (g_log_len + n + 1u < sizeof(g_log)) {
        memcpy(g_log + g_log_len, b, n);
        g_log_len += n;
        g_log[g_log_len] = 0;
    }
    __atomic_store_n(&g_lg_lock, 0u, __ATOMIC_RELEASE);
}

uint32_t gv_rsrc_gvc8[2] = { 0x111u, 0x222u };
uint32_t gv_rsrc_gv8[2] = { 0, 0 };
uint32_t gv_rsrc_warp8g[2] = { 0, 0 };
uint32_t gv_rsrc_gvz8[2] = { 0, 0 };
volatile int g_gv_cal_winner = -1, g_gv_cal_locked = 0;

#define fopen  host_fopen
#define rename host_rename
#include "gv.c"
#undef fopen
#undef rename

#define prof_write host_prof_io_write
#include "profile.c"
#undef prof_write
#include "profile_pairs.c"

#define ASSERT(c) do { if (!(c)) { \
    size_t _o = g_log_len > 2000u ? g_log_len - 2000u : 0u; \
    printf("LOG TAIL:\n%s\nASSERT FAILED line %d: %s\n", g_log + _o, __LINE__, #c); \
    fflush(stdout); exit(1); \
} } while (0)
#define PKT3_RAW(op, cnt) ((3u << 30) | ((((uint32_t)(cnt)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))

static size_t g_notes_file_off = 0;
static FILE *open_gvw_file(void) {
    char p[640];
    snprintf(p, sizeof(p), "%s/gvw-CUSA13323.txt", g_bb_dir);
    FILE *f = fopen(p, "rb");
    if (f) return f;
    snprintf(p, sizeof(p), "%s/gvw-%s.txt", g_bb_dir, g_cur_title);
    return fopen(p, "rb");
}
static size_t gvw_file_size(void) {
    FILE *f = open_gvw_file();
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fclose(f);
    return sz > 0 ? (size_t)sz : 0u;
}
static void notes_clear(void) {
    gvw_flush();
    g_notes_file_off = gvw_file_size();
}
static int note_seen(const char *s) {
    gvw_flush();
    FILE *f = open_gvw_file();
    if (!f) return 0;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    if (sz <= 0 || (size_t)sz <= g_notes_file_off) { fclose(f); return 0; }
    size_t len = (size_t)sz - g_notes_file_off;
    static char buf[131072];
    if (len >= sizeof(buf)) len = sizeof(buf) - 1u;
    fseek(f, (long)g_notes_file_off, SEEK_SET);
    size_t n = fread(buf, 1, len, f);
    buf[n] = 0;
    fclose(f);
    return strstr(buf, s) != NULL;
}

static void *test_gv_alloc(size_t len, size_t align, int type) {
    (void)align; (void)type;
    void *p = NULL;
    return sceKernelMapFlexibleMemory(&p, len, 0, 0) == 0 ? p : NULL;
}

static void emit_ctx(uint32_t *dcb, uint32_t *n, uint32_t off, uint32_t v) {
    dcb[(*n)++] = PKT3_RAW(0x69, 1); dcb[(*n)++] = off; dcb[(*n)++] = v;
}
static void emit_cb0(uint32_t *dcb, uint32_t *n, uint64_t base, uint32_t w, uint32_t h, uint32_t fmt, uint32_t num) {
    uint32_t ah = (h + 7u) & ~7u;
    emit_ctx(dcb, n, 0x202u, 1u << 4);
    emit_ctx(dcb, n, 0x08Eu, 0xFu);
    emit_ctx(dcb, n, 0x08Fu, 0xFu);
    emit_ctx(dcb, n, 0x318u, (uint32_t)(base >> 8));
    emit_ctx(dcb, n, 0x319u, w / 8u - 1u);
    emit_ctx(dcb, n, 0x31Au, w * ah / 64u - 1u);
    emit_ctx(dcb, n, 0x31Cu, (fmt << 2) | (num << 8));
    emit_ctx(dcb, n, 0x31Du, 14u);
    union { float f; uint32_t u; } sx = { (float)w * 0.5f }, ox = { (float)w * 0.5f }, sy = { -(float)h * 0.5f }, oy = { (float)h * 0.5f };
    emit_ctx(dcb, n, 0x10Fu, sx.u); emit_ctx(dcb, n, 0x110u, ox.u);
    emit_ctx(dcb, n, 0x111u, sy.u); emit_ctx(dcb, n, 0x112u, oy.u);
}
static void emit_depth(uint32_t *dcb, uint32_t *n, uint64_t zbase) {
    emit_ctx(dcb, n, 0x010u, (3u << 0));           // DB_Z_INFO: Z32F, tile 0
    emit_ctx(dcb, n, 0x012u, (uint32_t)(zbase >> 8));
    emit_ctx(dcb, n, 0x014u, (uint32_t)(zbase >> 8));
    emit_ctx(dcb, n, 0x016u, (1920u / 8u - 1u) | ((1088u / 8u - 1u) << 11));
    emit_ctx(dcb, n, 0x017u, 1920u * 1088u / 64u - 1u);
    emit_ctx(dcb, n, 0x200u, (1u << 1) | (1u << 2) | (4u << 4)); // Z_ENABLE | Z_WRITE | ZFUNC_GREATER
}
static void emit_draws(uint32_t *dcb, uint32_t *n, int count) {
    for (int i = 0; i < count; i++) {
        dcb[(*n)++] = PKT3_RAW(0x2D, 1);
        dcb[(*n)++] = 3u;
        dcb[(*n)++] = 2u;
    }
}
static void emit_tsharp_sample(uint32_t *dcb, uint32_t *n, uint32_t sh_off, uint64_t base, uint32_t w, uint32_t h) {
    dcb[(*n)++] = PKT3_RAW(0x10, 0);
    dcb[(*n)++] = 0x68750005u;
    dcb[(*n)++] = PKT3_RAW(0x76, 8);
    dcb[(*n)++] = sh_off;
    dcb[(*n)++] = (uint32_t)(base >> 8);
    dcb[(*n)++] = ((uint32_t)((base >> 40) & 0x3Fu)) | (5u << 20) | (7u << 26);
    dcb[(*n)++] = (w - 1u) | ((h - 1u) << 14);
    dcb[(*n)++] = (9u << 28) | (14u << 20);
    dcb[(*n)++] = (w - 1u) << 13;
    dcb[(*n)++] = 0u; dcb[(*n)++] = 0u; dcb[(*n)++] = 0u;
}

static void reset_runtime(const char *title, const char *ver, const char *gvscan_txt, const char *gvwide_txt,
                          const char *cam_txt) {
    if (g_gcm || g_gcg) {
        GCAM.emitted_any = 0;
        gvcam_free_mem("test reset");
    }
    if (g_scan_only) gv_scan_only_stop(NULL);
    else {
        g_scan_only = 1;
        gv_scan_only_stop(NULL);
    }
    memset(&GC, 0, sizeof(GC));
    memset(&GCAM, 0, sizeof(GCAM));
    memset(GCS, 0, sizeof(GCS));
    memset(&GP, 0, sizeof(GP));
    memset(GPS, 0, sizeof(GPS));
    memset(&GQ, 0, sizeof(GQ));
    g_camcb = 0; g_gvc_cam[0] = 0; g_gvc_cam_dirty = 0;
    g_gvc_req = 0; g_gvc_vgood = 0; g_gvc_zgood = 0;
    g_search_locked = 0; g_mv_done = 0; g_cam_only_scan = 0;
    g_cam_only_t_last = 0; g_cam_only_us = 0; g_cam_only_zero = 0;
    g_vel_mapped = 1; g_z_mapped = 1;
    g_ps_frames = 0;
    memset((void *)g_ps_calls, 0, sizeof(g_ps_calls));
    memset((void *)g_ps_dw, 0, sizeof(g_ps_dw));
#if GV_FIT
    memset((void *)&g_gvf_box, 0, sizeof(g_gvf_box));
    g_mvinv_req = 0;
#endif
    strcpy(g_cur_title, title);
    strcpy(g_cur_ver, ver);
    strcpy(g_title, title);
    strcpy(g_appver, ver);
    fs_clear();
    if (gvscan_txt) fs_set(GV_DIR "/gv_scan", gvscan_txt);
    if (gvwide_txt) fs_set(GV_DIR "/gv_wide", gvwide_txt);
    if (cam_txt) fs_set(GV_DIR "/cam_cb", cam_txt);
    fs_set(GV_DIR "/profile", "*\n");

    ASSERT(gv_probe_load(test_gv_alloc) == 1);
    uint64_t disp[2] = { SIM_DISP0, SIM_DISP1 };
    gv_set_shaders(SIM_GPU_STUB, 256u, 512u, 768u, 1024u);
    gv_set_display(disp, 2, 1920u, 1080u);
    gv_start(1);
    g_pd_dpitch = 1920u; g_pd_dtile = 14u; g_pd_dfmt = 10u; g_pd_rate = 1000u;
    log_clear();
    notes_clear();
}

#if defined(SM_PTHREAD)
static volatile int g_r6_go = 0;
static void *r6_worker(void *arg) {
    (void)arg;
    while (!__atomic_load_n(&g_r6_go, __ATOMIC_ACQUIRE)) {}
    gv_zfg_invalid(Z.gen);
    return NULL;
}
#endif

static void run_t5_r1(uint32_t *cam_dcb, uint32_t cam_ndw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    // R1a: non-gv_scan searched title (gv_wide / mv_fg default) gives up via g_mvw_gaveup -> slow 120 s / 10 ms mode
    reset_runtime("CUSA13323", "02.19", NULL, "CUSA13323\n", NULL);
    ASSERT(g_gvscan == 0 && g_mvsearch == 1 && g_mvfg == 1 && g_zfg == 1);
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && !V.ok && P.scans == 1u);

    g_mvw_gaveup = 1; g_mvw_retry_pend = 0;   // every candidate failed all its decodes (the search's own end)
    g_now += 10000u;
    gv_io_tick();
    ASSERT(g_mv_done == 1 && g_scan_done == 0 && Z.ok == 1);
    ASSERT(probe_pause_us(0) == 2000000u && probe_pause_us(1) == ZFG_RESCAN_US);   // slow pauses, NOT 1s/2s!

    // Across +60 s with Z.ok == 1, ZERO new scans are scheduled (refresh is 120 s ZFG_REFRESH_US, NOT ~1 s!)
    for (int s = 0; s < 60; s++) {
        g_now += 1000000ull;
        gv_io_tick();
        ASSERT(g_scan_state == 0);
    }
    // Past 120 s (+65 s -> 125 s), the slow depth refresh arms with 10 ms / 24-piece non-search budget (NOT 25 ms!)
    g_now += 65000000ull;
    gv_io_tick();
    ASSERT(g_scan_state == 1);
    frame_begin();
    ASSERT(R.pf.budget_us == 10000u && R.rs.max_pieces == PM4_RS_PIECES);
    R.begun = 0; g_scan_state = 0; pm4_resume_abort(&R.rs);

    // R1b: non-gv_scan searched title (mv_fg default / gv_wide) also obeys the universal walk-CPU / time search cap
    reset_runtime("CUSA13323", "02.19", NULL, "CUSA13323\n", NULL);
    ASSERT(g_gvscan == 0 && g_mvsearch == 1 && g_mvfg == 1);
    g_scan_walk_us += (uint64_t)g_scan_cpu_ms * 1000ull + 500000ull;
    g_now += 20000u;
    gv_io_tick();
    ASSERT(g_mv_done == 1 && g_scan_done == 0);
    ASSERT(note_seen("SUMMARY CUSA13323 ver 02.19 NONE: scan-walk CPU budget 15000 ms"));
}

static void run_t5_r4(uint32_t **calls, uint32_t *call_dw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    reset_runtime("CUSA13323", "02.19", "*\n", NULL, NULL);
    g_scan_state = 1;
    for (int c = 0; c < 80; c++) {
        void *dcbs[1] = { calls[c] };
        uint32_t szs[1] = { call_dw[c] * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, c == 79 ? 1 : 0);
    }
    gv_frame_end();
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && V.ok == 1 && gv_search_locked() == 0);
    g_now += 10000u;
    gv_io_tick();   // let gvc_tick latch V.gen
    for (int i = 0; i < 30; i++) { gv_mvfg_good(); gv_zfg_good(); }

    // Begin a new frame on the submit thread (is_flip = 0 -> R.begun == 1 mid-frame) right before bb_io locks!
    g_scan_state = 1;
    {
        void *dcbs[1] = { calls[0] };
        uint32_t szs[1] = { call_dw[0] * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 0);
    }
    ASSERT(R.begun == 1);
    g_now += 20000u;
    gv_io_tick();
    ASSERT(gv_search_locked() == 1);
    ASSERT(R.begun == 0 && R.mode == 0 && R.dq.n == 0);
}

static void run_t5_r5(uint32_t **calls, uint32_t *call_dw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    uint32_t tdesc[8], tbytes = 0, vgen = 0;
    uint64_t vaddr_out = 0;
    float vscale = 0.0f;

    reset_runtime("CUSA13323", "", "*\n", NULL, NULL);
    g_scan_state = 1;
    for (int c = 0; c < 80; c++) {
        void *dcbs[1] = { calls[c] };
        uint32_t szs[1] = { call_dw[c] * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, c == 79 ? 1 : 0);
    }
    gv_frame_end();
    g_now += 10000u;
    gv_io_tick();
    ASSERT(V.ok == 1 && V.addr == SIM_VEL_ADDR);
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 1);
    ASSERT(V.mem_addr == SIM_VEL_ADDR && V.mem_good == 1);

    // Earn 30 good checks + 30 depth checks -> LOCKED, then unmap SIM_VEL_ADDR:
    // searchmode_tick revokes V.ok = 0, and when re-picked by a fresh scan, V.mem_addr = 0 forces immediate re-query!
    (void)gv_mvfg_trusted(vgen);
    for (int i = 0; i < 30; i++) { gv_mvfg_good(); gv_zfg_good(); }
    (void)gv_mvfg_trusted(vgen);
    g_now += 10000u;
    gv_io_tick();
    ASSERT(gv_search_locked() == 1 && V.ok == 1 && V.id == 1);

    g_vel_mapped = 0;
    V.mem_frames = 60u;
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 0);
    g_now += 10000u;
    gv_io_tick();
    ASSERT(!V.ok && gv_search_locked() == 0);

    // Re-scan while SIM_VEL_ADDR is STILL unmapped: mvfg_pick resets V.mem_addr = 0 and rejects on frame 1!
    g_now += 62000000ull;
    g_scan_state = 1;
    for (int c = 0; c < 80; c++) {
        void *dcbs[1] = { calls[c] };
        uint32_t szs[1] = { call_dw[c] * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, c == 79 ? 1 : 0);
    }
    gv_frame_end();
    g_now += 10000u;
    probe_tick();
    ASSERT(V.ok == 1 && V.addr == SIM_VEL_ADDR);
    ASSERT(V.mem_addr == 0);
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 0);
    g_vel_mapped = 1;
    for (int f = 0; f < 59; f++) (void)gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale);
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 1);
}

static void run_t5_r6(uint32_t *cam_dcb, uint32_t cam_ndw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    uint32_t tdesc[8], zbytes = 0, zgen = 0;
    uint64_t zaddr_out = 0;
    int zrev_out = 0;

    reset_runtime("CUSA13323", "02.19", NULL, "CUSA13323\n", NULL);
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && (Z.gen & 1u) == 0);
    ASSERT(gv_zfg_target(tdesc, &zaddr_out, &zbytes, &zrev_out, &zgen) == 1);

    // Unmap Z, trigger unreadable on submit thread, then IO searchmode_tick + submit gv_zfg_invalid back-to-back:
    // exactly 1 drop (Z.lost == +1, Z.gen == +2 even), and when Z is remapped & rescanned at the same address,
    // Z.mem_addr is reset to 0 so stale !Z.mem_good does not poison holding checks!
    g_z_mapped = 0;
    Z.mem_frames = 60u;
    ASSERT(gv_zfg_target(tdesc, &zaddr_out, &zbytes, &zrev_out, &zgen) == 0);
    ASSERT(Z.mem_addr == SIM_Z_ADDR && Z.mem_good == 0);

    uint32_t g_before = Z.gen, lost_before = Z.lost;
    g_search_locked = 1;
    searchmode_tick(g_now);   // IO thread calls gv_zfg_invalid()
    gv_zfg_invalid(Z.gen);         // submit thread calls gv_zfg_invalid() concurrently / right after
    ASSERT(Z.ok == 0 && (Z.gen & 1u) == 0 && Z.gen == g_before + 2u && Z.lost == lost_before + 1u);

    g_z_mapped = 1;
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && Z.mem_addr == 0);   // fresh Z cache entry cleared stale Z.mem_addr / !Z.mem_good!

#if defined(SM_PTHREAD)
    // Real 2-thread race stress on POSIX hosts: 500 rounds of simultaneous submit + IO gv_zfg_invalid()
    for (int it = 0; it < 500; it++) {
        Z.ok = 1;
        Z.seeded = 0;
        uint32_t g0 = Z.gen, l0 = Z.lost;
        ASSERT((g0 & 1u) == 0);
        __atomic_store_n(&g_r6_go, 0, __ATOMIC_RELEASE);
        pthread_t th;
        ASSERT(pthread_create(&th, NULL, r6_worker, NULL) == 0);
        __atomic_store_n(&g_r6_go, 1, __ATOMIC_RELEASE);
        gv_zfg_invalid(Z.gen);
        pthread_join(th, NULL);
        ASSERT(Z.ok == 0 && (Z.gen & 1u) == 0 && Z.gen == g0 + 2u && Z.lost == l0 + 1u);
    }
#endif
}

static void r7_budget(uint32_t want_us, uint32_t want_pieces) {
    g_scan_state = 1;
    frame_begin();
    ASSERT(R.pf.budget_us == want_us && R.rs.max_pieces == want_pieces);
    R.begun = 0; g_scan_state = 0; pm4_resume_abort(&R.rs);
}

static void run_t5_r7(uint32_t *cam_dcb, uint32_t cam_ndw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    // R7: a title whose vectors were FOUND this session (or are in gvcache) and then lost for good (menus, other
    // modes) must not keep the 25 ms / 1024-piece / 1 s search uncapped: after the walk-CPU cap -> default slow budgets
    // (no give-up, targets kept); re-LOCK resets the cap so a later loss gets its fast window again
    reset_runtime("CUSA13323", "02.19", NULL, "CUSA13323\n", NULL);
    ASSERT(g_gvscan == 0 && g_mvsearch == 1 && g_mvfg == 1 && g_zfg == 1);
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && !V.ok && P.scans == 1u);
    g_sum_said |= 1;   // FOUND earlier this session, now lost for good (no candidate, no trusted target)
    g_now += 10000u;
    gv_io_tick();
    ASSERT(gv_search_locked() == 0 && g_mv_done == 0);
    P.empty = 0;
    ASSERT(probe_pause_us(0) == GVS_SEARCH_BASE_US);   // the search after the loss starts fast
    r7_budget(GVS_SEARCH_WALK_US, PM4_RS_PIECES_MAX);

    // walk CPU past the cap (15 s): no give-up (g_mv_done 0, Z kept, no NONE summary), but slow budgets from now on
    g_scan_walk_us += (uint64_t)g_scan_cpu_ms * 1000ull + 500000ull;
    g_now += 20000u;
    gv_io_tick();
    g_now += 20000u;
    gv_io_tick();
    ASSERT(g_mv_done == 0 && g_scan_done == 0 && Z.ok == 1);
    ASSERT(!note_seen("NONE:"));
    ASSERT(log_seen("GVS SEARCH slow: walk-CPU cap"));
    P.empty = 0;
    ASSERT(probe_pause_us(0) == 2000000u && probe_pause_us(1) == ZFG_RESCAN_US);   // NOT 1 s / 2 s
    ASSERT(R.rs.max_pieces == PM4_RS_PIECES && R.rs.gap == PM4_RS_GAP);           // NOT 1024 / gap 1
    r7_budget(10000u, PM4_RS_PIECES);                                              // NOT 25 ms
    // +60 s of further search: every scan that arms walks 10 ms pieces, never 25 ms
    for (int s = 0; s < 60; s++) {
        g_now += 1000000ull;
        gv_io_tick();
        if (g_scan_state == 1) r7_budget(10000u, PM4_RS_PIECES);
    }
    ASSERT(g_mv_done == 0 && Z.ok == 1);

    // vectors trusted again -> LOCKED resets the cap; the next loss searches fast again, until its own cap
    searchmode_set_locked(1);
    ASSERT(gv_search_locked() == 1);
    searchmode_set_locked(0);
    ASSERT(gv_search_locked() == 0);
    ASSERT(R.rs.max_pieces == PM4_RS_PIECES_MAX && R.rs.gap == GVS_SEARCH_GAP);
    P.empty = 0;
    ASSERT(probe_pause_us(0) == GVS_SEARCH_BASE_US);
    r7_budget(GVS_SEARCH_WALK_US, PM4_RS_PIECES_MAX);
    log_clear();
    g_scan_walk_us += (uint64_t)g_scan_cpu_ms * 500ull;   // half the cap: still fast
    g_now += 20000u;
    gv_io_tick();
    P.empty = 0;
    ASSERT(probe_pause_us(0) == GVS_SEARCH_BASE_US && !log_seen("GVS SEARCH slow"));
    g_scan_walk_us += (uint64_t)g_scan_cpu_ms * 600ull;   // over the cap of this new search
    g_now += 20000u;
    gv_io_tick();
    P.empty = 0;
    ASSERT(log_seen("GVS SEARCH slow: walk-CPU cap") && probe_pause_us(0) == 2000000u && g_mv_done == 0);
}

static void run_t5_r8(uint32_t *cam_dcb, uint32_t cam_ndw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    // R8: vectors FOUND and trusted, but no capturable depth target -> never LOCKED; the search (depth scans) must
    // still obey the cap: slow budgets after it, trusted vectors kept (no give-up)
    reset_runtime("CUSA13323", "02.19", NULL, "CUSA13323\n", NULL);
    ASSERT(g_gvscan == 0 && g_mvsearch == 1 && g_mvfg == 1 && g_zfg == 1);
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(P.scans == 1u);
    {   // depth target lost for good (not capturable), vectors trusted by the canvas
        uint32_t zg = z_write_begin();
        __atomic_store_n(&Z.ok, 0, __ATOMIC_RELEASE);
        z_write_end(zg);
    }
    g_sum_said |= 1;
    V.addr = SIM_VEL_ADDR;
    __atomic_store_n(&V.ok, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&g_tr_gen, V.gen, __ATOMIC_RELEASE);
    __atomic_store_n(&g_tr_ok, 1, __ATOMIC_RELEASE);
    g_now += 10000u;
    gv_io_tick();
    ASSERT(gvs_trusted_now() == 1 && gv_search_locked() == 0 && !Z.ok);
    P.empty = 0;
    ASSERT(probe_pause_us(1) == GVS_SEARCH_RESCAN_US);   // fast depth search while unlocked
    r7_budget(GVS_SEARCH_WALK_US, PM4_RS_PIECES_MAX);

    g_scan_walk_us += (uint64_t)g_scan_cpu_ms * 1000ull + 500000ull;
    g_now += 20000u;
    gv_io_tick();
    g_now += 20000u;
    gv_io_tick();
    ASSERT(log_seen("GVS SEARCH slow: walk-CPU cap"));
    ASSERT(gvs_trusted_now() == 1 && V.ok == 1 && g_mv_done == 0 && !note_seen("NONE:"));   // vectors kept
    P.empty = 0;
    ASSERT(probe_pause_us(1) == ZFG_RESCAN_US && probe_pause_us(0) == 2000000u);
    r7_budget(10000u, PM4_RS_PIECES);
    __atomic_store_n(&g_tr_ok, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&V.ok, 0, __ATOMIC_RELEASE);
}

static void run_t5_r3(uint32_t *cam_dcb, uint32_t cam_ndw) {
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    // Enter LOCKED via trusted camera after velocity give-up (with depth_fg active: g_scan_mbs == 1 or gv_scan)
    reset_runtime("CUSA05571", "01.00", "* min=1\n", NULL, "* shadow\n");
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1);

    GCAM.ncand = 1; GCAM.cand[0].used = 1;
    g_scan_t_last = g_now;
    g_now += 65000000ull;
    gv_io_tick();
    ASSERT(g_mv_done == 1 && g_cam_only_scan == 1);

    GCAM.trusted_any = 1;
    g_now += 20000u;
    gv_io_tick();
    ASSERT(gv_search_locked() == 1);

    // Lose depth in camera-trusted LOCKED: must unlock to rare slow depth rescan (10 s gap, <= 10 ms walk) and re-lock!
    P.t_scan = g_now;
    gv_zfg_invalid(Z.gen);
    ASSERT(Z.ok == 0);
    g_now += 3000000ull;   // +3 s (< 10 s ZFG_RESCAN_US): unlocked, waiting for 10 s rescan pause (no fast 1s/2s scan!)
    gv_io_tick();
    ASSERT(gv_search_locked() == 0 && g_scan_state == 0);

    g_now += 8000000ull;   // +11 s (> 10 s ZFG_RESCAN_US): rare depth rescan arms!
    gv_io_tick();
    ASSERT(g_scan_state == 1);
    frame_begin();
    ASSERT(R.pf.budget_us <= 10000u && R.rs.max_pieces == PM4_RS_PIECES);
    R.begun = 0;

    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && gv_search_locked() == 1);
}

int main(int argc, char **argv) {
    if (argc > 1) snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argv[1]);
    const char *only = argc > 2 ? argv[2] : NULL;

    size_t pool_words = 256u * 1024u;
    uint32_t *dcb_pool = (uint32_t *)calloc(pool_words, sizeof(uint32_t));
    uint32_t *cam_dcb  = (uint32_t *)calloc(4096u, sizeof(uint32_t));
    ASSERT(dcb_pool != NULL && cam_dcb != NULL);
    g_host_lo1 = (uintptr_t)dcb_pool; g_host_hi1 = g_host_lo1 + pool_words * sizeof(uint32_t);
    g_host_lo2 = (uintptr_t)cam_dcb;  g_host_hi2 = g_host_lo2 + 4096u * sizeof(uint32_t);

    // Build 80 submit calls (each 66 draws = 5280 draws total): > 24 and > 64 pieces!
    uint32_t *calls[80];
    uint32_t call_dw[80];
    uint32_t off = 0;
    for (int c = 0; c < 80; c++) {
        calls[c] = dcb_pool + off;
        uint32_t n = 0;
        if (c == 0) {
            emit_depth(calls[c], &n, SIM_Z_ADDR);
            emit_cb0(calls[c], &n, SIM_VEL_ADDR, 1920u, 1080u, 5u, 7u);
        } else if (c == 40) {
            emit_cb0(calls[c], &n, SIM_HALF_ADDR, 960u, 540u, 5u, 7u);
        } else if (c == 79) {
            emit_cb0(calls[c], &n, SIM_COL_ADDR, 1920u, 1080u, 10u, 4u);
            emit_tsharp_sample(calls[c], &n, 0x00Cu, SIM_VEL_ADDR, 1920u, 1080u);
            emit_tsharp_sample(calls[c], &n, 0x014u, SIM_HALF_ADDR, 960u, 540u);
        }
        emit_draws(calls[c], &n, 66);
        call_dw[c] = n;
        off += (n + 15u) & ~15u;
    }

    uint32_t cam_ndw = 0;
    emit_depth(cam_dcb, &cam_ndw, SIM_Z_ADDR);
    emit_draws(cam_dcb, &cam_ndw, 130);
    emit_cb0(cam_dcb, &cam_ndw, SIM_COL_ADDR, 1920u, 1080u, 10u, 4u);
    emit_draws(cam_dcb, &cam_ndw, 10);

    if (only) {
        if (strcmp(only, "R1") == 0) run_t5_r1(cam_dcb, cam_ndw);
        else if (strcmp(only, "R4") == 0) run_t5_r4(calls, call_dw);
        else if (strcmp(only, "R5") == 0) run_t5_r5(calls, call_dw);
        else if (strcmp(only, "R6") == 0) run_t5_r6(cam_dcb, cam_ndw);
        else if (strcmp(only, "R3") == 0) run_t5_r3(cam_dcb, cam_ndw);
        else if (strcmp(only, "R7") == 0) run_t5_r7(cam_dcb, cam_ndw);
        else if (strcmp(only, "R8") == 0) run_t5_r8(cam_dcb, cam_ndw);
        else ASSERT(0 && "unknown subtest");
        free(cam_dcb); free(dcb_pool);
        return 0;
    }

    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];

    // =========================================================================
    // T1: SEARCH budgets + removal of 24/64 piece limit (80-piece heavy frame)
    // =========================================================================
    reset_runtime("CUSA13323", "02.19", "*\n", NULL, "* shadow\n");
    ASSERT(g_mvsearch == 1 && g_gvscan == 1 && gv_search_locked() == 0);
    ASSERT(g_scan_cpu_ms == 15000u);
    ASSERT(R.rs.gap == GVS_SEARCH_GAP && R.rs.max_pieces == PM4_RS_PIECES_MAX);
    ASSERT(probe_pause_us(0) == 1000000u && probe_pause_us(1) == 2000000u);
    P.empty = ZFG_EMPTY_FAST + 6u;
    ASSERT(probe_pause_us(0) == 4000000u);
    P.empty = 0;

    // Explicit walk=18 in gv_wide (!g_gvscan) stays honored while default gets 25 ms
    reset_runtime("CUSA13323", "02.19", NULL, "CUSA13323 walk=18\n", NULL);
    g_scan_state = 1;
    frame_begin();
    ASSERT(R.pf.budget_us == 18000u);
    R.begun = 0; g_scan_state = 0; pm4_resume_abort(&R.rs);

    reset_runtime("CUSA13323", "02.19", "* min=1 cpu=60000\n", NULL, "* shadow\n");
    g_scan_state = 1;
    frame_begin();
    ASSERT(R.pf.budget_us == 25000u);
    R.begun = 0; pm4_resume_abort(&R.rs);

    // Arm scan #1 and make every 64 packets exceed the 25 ms fine budget so the 80-call frame takes > 70 pieces
    g_scan_state = 1;
    int frames_run = 0;
    while (g_scan_state == 1 && frames_run < 400) {
        frames_run++;
        for (int c = 0; c < 80; c++) {
            void *dcbs[1] = { calls[c] };
            uint32_t szs[1] = { call_dw[c] * 4u };
            g_clock_step_per_pkt = 26000u;
            gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, c == 79 ? 1 : 0);
            g_clock_step_per_pkt = 0;
        }
        gv_frame_end();
    }
    ASSERT(g_scan_state == 2);
    g_now += 10000u;
    gv_io_tick();
    ASSERT(P.scans == 1u);
    ASSERT(g_scan_rs.result == PM4_RS_DONE);
    ASSERT(g_scan_rs.pieces >= 70u);   // well past old 24 and 64 piece limits!
    ASSERT(g_scan.draws == 80u * 66u);
    ASSERT(log_seen("complete") && !log_seen("piece limit"));
    ASSERT(Z.ok == 1 && Z.addr == SIM_Z_ADDR);
    ASSERT(V.ok == 1 && V.addr == SIM_VEL_ADDR);
    printf("T1 SEARCH budgets (25 ms, gap 1, 1s/2s/4s, cpu 15 s) + 80-piece frame completed (%u pieces, %u draws, 0 piece limit)\n",
           g_scan_rs.pieces, g_scan.draws);

    // =========================================================================
    // T2: SEARCH -> LOCKED -> SEARCH (with KEEPVEC) -> LOCKED
    // =========================================================================
    uint32_t tdesc[8], tbytes = 0, vgen = 0, zbytes = 0, zgen = 0;
    uint64_t vaddr_out = 0, zaddr_out = 0;
    float vscale = 0.0f;
    int zrev_out = 0;
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 1 && vaddr_out == SIM_VEL_ADDR);
    ASSERT(gv_zfg_target(tdesc, &zaddr_out, &zbytes, &zrev_out, &zgen) == 1 && zaddr_out == SIM_Z_ADDR);

    g_now += 10000u;
    gv_io_tick();

    g_scan_state = 1;
    GP.want = 2;
    GCAM.want = 2;
    float dummy_st[192] = { 0 };
    gv_mvfg_fit(dummy_st, vgen);
#if GV_FIT
    ASSERT(g_gvf_box.full == 1u);
#endif

    for (int i = 0; i < 30; i++) { gv_mvfg_good(); gv_zfg_good(); }
    log_clear();
    notes_clear();
    g_now += 20000u;
    gv_io_tick();

    ASSERT(gv_search_locked() == 1);
    ASSERT(log_seen("GVS SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)"));
    ASSERT(note_seen("SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)"));
    ASSERT(g_scan_state == 0 && GP.want == 0 && GCAM.want == 0);
#if GV_FIT
    ASSERT(g_gvf_box.full == 0u);
#endif

    uint32_t scans_at_lock = P.scans;
    uint32_t walked_at_lock = R.walked;
    uint32_t cam_probes_at_lock = GCAM.probes;
    uint32_t prof_writes_at_lock = g_prof_writes;
    g_ps_frames = 0;
    log_clear();
    notes_clear();

    for (int f = 0; f < 300; f++) {
        void *dcbs[1] = { calls[0] };
        uint32_t szs[1] = { call_dw[0] * 4u };
        gv_note_submit(2, 1u, szs);
        ASSERT(gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1) == 0);
        gv_frame_flip(0u, 1920u, 14u, 10u, 1000u);
        gv_frame_end();
        gv_mvfg_fit(dummy_st, vgen);
        ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 1);
        ASSERT(gv_zfg_target(tdesc, &zaddr_out, &zbytes, &zrev_out, &zgen) == 1);
        g_now += 670000ull;   // 300 * 0.67 s = 201 s (> 120 s ZFG_REFRESH_US, past 192 s!)
        gv_io_tick();
        if (!gv_search_locked()) prof_io_tick(g_cur_title, g_cur_ver, g_now);
    }

    ASSERT(gv_search_locked() == 1);
    ASSERT(P.scans == scans_at_lock);
    ASSERT(R.walked == walked_at_lock);
    ASSERT(g_ps_frames == 0u);
    ASSERT(GP.want == 0 && g_gp_pend < 0);
    ASSERT(GCAM.probes == cam_probes_at_lock && GCAM.want == 0);
    ASSERT(g_prof_writes == prof_writes_at_lock);
#if GV_FIT
    ASSERT(g_gvf_box.full == 0u);
#endif
    ASSERT(!log_seen("GVP scan ") && !note_seen("walk scan "));

    gv_mvfg_invalid_gen(vgen);
    g_now += 20000u;
    gv_io_tick();
    ASSERT(gv_search_locked() == 0);
    ASSERT(log_seen("GVS LOCKED -> SEARCH: scanners on (walk, gvp, pairs, profile, cam)"));
    ASSERT(note_seen("LOCKED -> SEARCH: scanners on (walk, gvp, pairs, profile, cam)"));
    ASSERT(g_scan_state == 1);
    ASSERT(!V.ok || V.addr != SIM_HALF_ADDR);

    g_now += 20000u;
    gv_io_tick();
    ASSERT(V.ok && V.addr == SIM_VEL_ADDR && !V.id);
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 1);
    for (int i = 0; i < 30; i++) gv_mvfg_good();
    (void)gv_mvfg_trusted(vgen);
    log_clear();
    notes_clear();
    g_now += 20000u;
    gv_io_tick();
    ASSERT(gv_search_locked() == 1);
    ASSERT(log_seen("GVS SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)"));
    ASSERT(note_seen("SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)"));
    printf("T2 SEARCH -> LOCKED (201 s: 0 scans/walks/pairs/profile/gvfit/cam) -> SEARCH (revoked -> next decode) -> LOCKED: OK\n");

    // =========================================================================
    // T3a: Velocity GIVE_UP keeps depth + 2.5 s cam-only scans; camera confirm -> LOCKED + free
    // =========================================================================
    reset_runtime("CUSA05571", "01.00", "* min=1\n", NULL, "* shadow\n");
    ASSERT(g_gvscan == 1 && g_scan_mbs == 0 && g_camcb == 1);

    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && Z.addr == SIM_Z_ADDR && P.scans == 1u);
    ASSERT(gvcam_ensure_mem() == 1 && g_gcm != NULL && g_gcg != NULL);
    GCAM.ncand = 1;
    GCAM.cand[0].used = 1;

    g_scan_t_last = g_now;
    g_now += 65000000ull;
    gv_io_tick();

    ASSERT(g_mv_done == 1 && !V.ok);
    ASSERT(g_scan_done == 0 && Z.ok == 1);
    ASSERT(g_cam_only_scan == 1 && gvcam_active() == 1 && g_gcm != NULL);
    ASSERT(gv_mvfg_target(tdesc, &vaddr_out, &tbytes, &vgen, &vscale) == 0);
    ASSERT(gv_zfg_target(tdesc, &zaddr_out, &zbytes, &zrev_out, &zgen) == 0);
    ASSERT(log_seen("keeping depth alive, cam-only scan every 2.5 s"));

    P.t_scan = g_now;
    g_scan_state = 0;
    g_now += 1500000ull;
    gv_io_tick();
    ASSERT(g_scan_state == 0);
    g_now += 1100000ull;
    gv_io_tick();
    ASSERT(g_scan_state == 1);
    frame_begin();
    ASSERT(R.pf.budget_us == GVS_CAM_WALK_US);
    R.begun = 0; g_scan_state = 0;

    GCAM.emitted_any = 1;
    GCAM.last_emit_frame = R.frames;
    GCAM.trusted_any = 1;
    snprintf(g_gvc_cam, sizeof(g_gvc_cam), "cam 0201a7cca0 bytes 256 vs 4 65535 kind 1 off 0 prev -1 row 2 score 180");
    g_gvc_cam_dirty = 1;
    log_clear();
    notes_clear();
    g_now += 20000u;
    gv_io_tick();

    ASSERT(g_cam_only_scan == 0 && gv_search_locked() == 1);
    ASSERT(log_seen("GVS SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)"));
    ASSERT(note_seen("SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)"));
    ASSERT(fs_get(GV_DIR "/gvcache-CUSA05571.txt") != NULL &&
           strstr(fs_get(GV_DIR "/gvcache-CUSA05571.txt"), "cam 0201a7cca0") != NULL);

    for (int f = 0; f < 5; f++) {
        gv_frame_end();
        g_now += 16667u;
        gv_io_tick();
    }
    ASSERT(g_gcm == NULL && g_gcg == NULL);
    printf("T3a velocity GIVE_UP -> depth kept + 2.5 s cam-only -> camera trusted -> LOCKED + GVCAM freed: OK\n");

    // =========================================================================
    // T3b: Velocity GIVE_UP + cam_cb finds 0 camera CBs in 6 game scans -> full gv_scan stop
    // =========================================================================
    reset_runtime("CUSA05571", "01.00", "* min=1\n", NULL, "* shadow\n");
    g_scan_state = 1;
    {
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
    }
    g_now += 10000u;
    gv_io_tick();
    ASSERT(Z.ok == 1 && GCAM.ncand == 0);

    g_scan_t_last = g_now;
    g_now += 65000000ull;
    gv_io_tick();
    ASSERT(g_cam_only_scan == 1 && g_scan_done == 0 && Z.ok == 1);

    for (int k = 0; k < 6; k++) {
        g_now += 2600000ull;
        gv_io_tick();
        ASSERT(g_scan_state == 1);
        void *dcbs[1] = { cam_dcb };
        uint32_t szs[1] = { cam_ndw * 4u };
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
        g_now += 10000u;
        gv_io_tick();
    }
    ASSERT(g_cam_only_scan == 0 && GCAM.done == 1 && g_scan_done == 1 && !Z.ok);
    ASSERT(log_seen("GVS gv_scan: the search is over"));
    printf("T3b velocity GIVE_UP + 6 zero-CB cam-only game scans -> deferred gv_scan stop + Z cleared: OK\n");

    // =========================================================================
    // T5: SEARCHMODE-b fixes (R1, R4, R5, R6, R3)
    // =========================================================================
    run_t5_r1(cam_dcb, cam_ndw);
    printf("T5_R1 non-gv_scan CPU/time bound + slow 120 s / 10 ms fallback after give-up: OK\n");
    run_t5_r4(calls, call_dw);
    printf("T5_R4 mid-frame SEARCH -> LOCKED resets R.begun = 0: OK\n");
    run_t5_r5(calls, call_dw);
    printf("T5_R5 vc_retry_ready resets V.mem_addr = 0 and re-queries readability immediately: OK\n");
    run_t5_r6(cam_dcb, cam_ndw);
    printf("T5_R6 atomic gv_zfg_invalid + Z seqlock / Z.mem_addr reset (submit + IO race-free): OK\n");
    run_t5_r3(cam_dcb, cam_ndw);
    printf("T5_R3 camera-trusted LOCKED unlocks for rare 10 s slow depth rescan on Z loss and re-locks: OK\n");
    run_t5_r7(cam_dcb, cam_ndw);
    printf("T5_R7 found/gvcache title after permanent loss: CPU cap -> slow 10 ms / 24 pieces / 2 s, re-LOCK resets: OK\n");
    run_t5_r8(cam_dcb, cam_ndw);
    printf("T5_R8 trusted vectors without a depth target (never LOCKED): CPU cap -> slow depth search, vectors kept: OK\n");

    free(cam_dcb);
    free(dcb_pool);
    return 0;
}
"""


def cut_fn(src: str, head: str) -> str:
    i = src.index(head)
    j = src.index("{", i)
    d = 0
    for k in range(j, len(src)):
        d += (src[k] == "{") - (src[k] == "}")
        if d == 0:
            return src[i:k + 1]
    raise RuntimeError(f"cut_fn: {head}")


def static_checks() -> None:
    main_c = (SRC / "main.c").read_text(encoding="utf-8")
    gv_c = (SRC / "gv.c").read_text(encoding="utf-8")

    assert "int gv_search_locked(void);" in main_c
    io_blk = main_c[main_c.index("static void *io_thread(void *arg)"):]
    io_blk = io_blk[:io_blk.index("\nstatic ", 10)]
    assert "if (!gv_search_locked())" in io_blk and "prof_io_tick(" in io_blk

    vout = main_c[main_c.index("int32_t sceVideoOutSubmitFlip_hook("):]
    vout = vout[:vout.index("\n}\n") + 3]
    assert vout.count("if (!gv_search_locked()) prof_flip();") == 2

    assert "SEARCH -> LOCKED: scanners off (walk, gvp, pairs, profile, cam)" in gv_c
    assert "LOCKED -> SEARCH: scanners on (walk, gvp, pairs, profile, cam)" in gv_c

    zinv = cut_fn(gv_c, "void gv_zfg_invalid(uint32_t gen)\n{")
    assert "Z.lost++" not in zinv, "non-atomic Z.lost++ in gv_zfg_invalid"
    assert "__atomic_compare_exchange" in zinv or "__atomic_exchange_n" in zinv, "non-atomic Z claim in gv_zfg_invalid"

    for fn in ("gv.c", "main.c", "gvcam.h", "pm4scan.c", "pm4scan.h"):
        b = (SRC / fn).read_bytes()
        bad = [i for i, x in enumerate(b) if x >= 128]
        assert not bad, f"{fn} has non-ASCII bytes at {bad[:5]}"

    chk = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", "a09149c^{commit}"], capture_output=True)
    if chk.returncode == 0:
        d = subprocess.run(
            ["git", "-C", str(ROOT), "diff", "--name-only", "a09149c", "--", "classic/source/gvcam.h"],
            capture_output=True, text=True, check=True
        ).stdout.strip()
        # opus-camtrust owns its gvcam.h changes (ban list + expiry, watch rotation, moved matrix, gvcam_moved; camsplit derived camera): pinned baseline
        # d137098 (camlive3 pinned baseline, as 8d01370 / 62f3d8e / 75d835 / a09149c)
        if d and subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", "d137098^{commit}"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "d137098", "--", "classic/source/gvcam.h"],
                               capture_output=True, text=True, check=True).stdout.strip()
        assert d == "", f"forbidden camera diff vs a09149c (camfix): {d}"
        # opus-taa: pm4scan.* get the TAA detector, insertions only (its taa_on 0 walk is bit-identical to 3217df0:
        # tools/tests/test_taa.py A9); nothing else in pm4scan.* changed since a09149c
        ns = subprocess.run(
            ["git", "-C", str(ROOT), "diff", "--numstat", "a09149c", "--",
             "classic/source/pm4scan.c", "classic/source/pm4scan.h"],
            capture_output=True, text=True, check=True
        ).stdout.split()
        assert all(ns[i + 1] == "0" for i in range(0, len(ns), 3)), f"pm4scan.* lines removed vs a09149c: {ns}"
        assert not ns or "pm4_taa_finalize" in (SRC / "pm4scan.h").read_text(encoding="utf-8"), \
            "pm4scan.* diff vs a09149c without the TAA detector"

    print("T4 static: main.c !gv_search_locked() gates, atomic gv_zfg_invalid, 7-bit ASCII, 0 gvcam.h diffs, "
          "pm4scan.* insertions only (TAA detector): OK")


def build_driver():
    OUT.mkdir(parents=True, exist_ok=True)
    inc = OUT / "inc"
    inc.mkdir(parents=True, exist_ok=True)
    (inc / "Common.h").write_text(COMMON_H, encoding="utf-8")
    c_file = OUT / "driver.c"
    c_file.write_text(DRIVER_C, encoding="utf-8")

    mode, cc, lli = find_toolchain()
    if mode == "win_lli":
        bc_file = OUT / "driver.bc"
        subprocess.run(
            [cc, "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w", "-DGV_FIT=1",
             "-I", str(inc), "-I", str(SRC), "-I", str(ROOT / "overlay"),
             "-emit-llvm", "-c", str(c_file), "-o", str(bc_file)],
            check=True, timeout=40
        )
        return (mode, lli, bc_file)
    bin_file = OUT / ("driver.exe" if os.name == "nt" else "driver")
    pth = ["-DSM_PTHREAD=1", "-pthread"] if os.name != "nt" else []
    subprocess.run(
        [cc, "-O1", "-g", "-fno-builtin", "-w", "-DGV_FIT=1", *pth,
         "-I", str(inc), "-I", str(SRC), "-I", str(ROOT / "overlay"),
         str(c_file), "-o", str(bin_file)],
        check=True, timeout=40
    )
    return (mode, None, bin_file)


def invoke_driver(built, bb: pathlib.Path, subtest: str | None = None):
    mode, lli, target = built
    args = [str(bb)] + ([subtest] if subtest else [])
    if mode == "win_lli":
        return subprocess.run([lli, "--dlopen=msvcrt.dll", str(target), *args],
                              capture_output=True, text=True, timeout=45)
    return subprocess.run([str(target), *args], capture_output=True, text=True, timeout=45)


def verify_base_fails() -> None:
    built = build_driver()
    passed = []
    subs = [x for x in sys.argv[1:] if not x.startswith("-")] or ["R1", "R4", "R5", "R6", "R3"]
    for sub in subs:
        bb = OUT / f"bb_{sub}"
        bb.mkdir(parents=True, exist_ok=True)
        r = invoke_driver(built, bb, sub)
        if r.returncode == 0:
            passed.append(sub)
        else:
            tail = (r.stdout or "").strip().splitlines()
            why = tail[-1] if tail else f"rc={r.returncode}"
            print(f"  base check {sub}: failed as expected ({why})")
    assert not passed, f"Subtests unexpectedly passed on the base: {passed}"
    print(f"verify_base_fails: ALL {len(subs)} subtests ({', '.join(subs)}) failed on the base as required "
          "(R1-R6: 95dda1a, R7: 65677c1, R8: 1908585)")


def main() -> None:
    try:
        if "--verify-base-fails" in sys.argv:
            verify_base_fails()
            return
        built = build_driver()
        bb = OUT / "bb_probe"
        bb.mkdir(parents=True, exist_ok=True)
        r = invoke_driver(built, bb)
        if r.stdout:
            print(r.stdout, end="")
        if r.returncode != 0:
            if r.stderr:
                print(r.stderr[-4000:], file=sys.stderr)
            raise SystemExit(f"test_searchmode driver failed with exit {r.returncode}")

        static_checks()
        print("test_searchmode: ALL TESTS PASSED")
    finally:
        if OUT.exists():
            shutil.rmtree(OUT, ignore_errors=True)


if __name__ == "__main__":
    main()
