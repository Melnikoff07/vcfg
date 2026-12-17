#!/usr/bin/env python3
"""Profile replay regression test for CUSA13323 and CUSA08519 (night9 cf1d7d2 vs beta8 2776b8c vs current tree).

Replays real hardware PM4 command streams from profile-CUSA13323-02.19.bin and profile-CUSA08519-01.32.bin through the
full gv.c + pm4scan.c runtime with console-calibrated 30 fps walk timings and the launcher beta flag kit
(gv_scan=*, cam_cb=*, egomo=*, netpool=*, mv_fg, depth_fg):
  1. Compiles night9 (cf1d7d2) as the ground-truth oracle (zero hardcoded target addresses in this test).
  2. Verifies beta8 (2776b8c) reproduces both regressions under the beta flag kit:
       - CUSA13323: 5 ms jump-resume gets stuck after 3 pieces (PM4_RS_STUCK, 0 draws) on CHAIN=1 chunks -> V.ok == 0.
       - CUSA08519: non-resumable walk aborts before main geometry (~140 draws < 305) while cam_on stays 1 -> V.ok == 0, Z.ok == 0.
  3. Verifies current tree finds the exact same velocity and depth targets as night9 on both profiles in a comparable
     number of frames under the current beta flag kit (both Base PS4 11 MB flex and PS4 Pro 64 MB flex), plus verifies
     piece-budget escalation (5 ms -> 12 ms -> 25 ms) if PM4_RS_STUCK occurs on a non-jump walk.
"""
import io
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tarfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "regress_profile_walk"))).resolve()
NIGHT9_REV = "cf1d7d2"
BETA8_REV = "2776b8c"

sys.path.insert(0, str(ROOT / "tools"))
import profile_read as pr  # noqa: E402


def find_profile(fname: str) -> pathlib.Path | None:
    env_dir = os.environ.get("VCFG_PROFILE_DIR")
    dirs = []
    if env_dir:
        dirs.append(pathlib.Path(env_dir))
    dirs.extend([
        pathlib.Path("E:/ngfg/port/scan/wave5"),
        pathlib.Path("E:/ngfg/port/scan/wave6b"),
        ROOT.parents[1] / "port" / "scan" / "wave5",
        ROOT.parents[1] / "port" / "scan" / "wave6b",
    ])
    for d in dirs:
        p = d / fname
        if p.exists():
            return p
    return None


def find_toolchain():
    cfg_p = ROOT / "config.json"
    if sys.platform == "win32" and cfg_p.exists():
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        llvm = pathlib.Path(cfg["llvm_bin"])
        return ("win_lli", str(llvm / "clang.exe"), str(llvm / "lli.exe"))
    for c in ("clang", "gcc", "cc"):
        p = shutil.which(c)
        if p:
            return ("native_cc", p, None)
    raise RuntimeError("no host C compiler found")


def tree_at(rev: str) -> pathlib.Path:
    d = OUT / f"tree_{rev}"
    if (d / "classic" / "source" / "gv.c").exists():
        return d
    d.mkdir(parents=True, exist_ok=True)
    tar = subprocess.run(
        ["git", "-C", str(ROOT), "archive", rev, "classic/source", "overlay"],
        capture_output=True, check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        try:
            t.extractall(d, filter="data")
        except TypeError:
            t.extractall(d)
    return d


def build_profile_blob(prof_path: pathlib.Path, rnd: int, out_blob: pathlib.Path, own_ibs: bool) -> None:
    parsed = pr.parse(prof_path)
    ents = pr.round_entries(parsed, rnd)
    assert ents, f"{prof_path.name} round {rnd}: no DCB entries"
    mem = {}
    for c in sorted(parsed["chunks"], key=lambda x: x["round"] != rnd):
        if c["kind"] in (1, 2):
            if own_ibs and c["kind"] == 1 and c["round"] != rnd:
                continue
            a, d = c["addr"], c["data"]
            if a not in mem:
                mem[a] = d
    spans = [(a & ~0xFFFF, (a + len(d) + 0xFFFF) & ~0xFFFF) for a, d in mem.items()]
    for c in ents:
        sz = max(len(c["data"]), c["ndw"] * 4)
        spans.append((c["addr"] & ~0xFFFF, (c["addr"] + sz + 0xFFFF) & ~0xFFFF))
    reg = []
    for s, e in sorted(spans):
        if reg and s <= reg[-1][1]:
            reg[-1][1] = max(reg[-1][1], e)
        else:
            reg.append([s, e])

    gpu_rts = []
    for _, line in parsed["text"]:
        if line.startswith("TARGET "):
            parts = line.split()
            gpu_rts.append((int(parts[1], 16), int(parts[3])))
    for pair in parsed["pairs"]:
        for cap in pair["caps"]:
            gpu_rts.append((cap["addr"], max(cap["w"] * cap["h"] * 8, 0x200000)))
    rt_spans = []
    for a, e in sorted((a & ~0xFFFF, (a + max(sz, 0x100000) + 0xFFFF) & ~0xFFFF) for a, sz in gpu_rts):
        if rt_spans and a <= rt_spans[-1][1]:
            rt_spans[-1][1] = max(rt_spans[-1][1], e)
        else:
            rt_spans.append([a, e])

    blob = bytearray(struct.pack("<I", len(reg)))
    for s, e in reg:
        blob += struct.pack("<QQ", s, e - s)
    blob += struct.pack("<I", len(rt_spans))
    for s, e in rt_spans:
        blob += struct.pack("<QQ", s, e - s)
    blob += struct.pack("<I", len(mem))
    for a, d in mem.items():
        blob += struct.pack("<QI", a, len(d) // 4) + d
    blob += struct.pack("<I", len(ents))
    for c in ents:
        d = c["data"]
        blob += struct.pack("<QIIHH", c["addr"], c["ndw"], len(d), c["call"], c["entry"]) + d
    out_blob.write_bytes(bytes(blob))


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
int64_t sceKernelWrite(int32_t, const void *, size_t);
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

#if defined(_WIN32)
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
static void *map_fixed_rw(uint64_t addr, size_t sz) {
    return VirtualAlloc((void *)(uintptr_t)addr, sz, 0x3000u, 0x04u);
}
#else
#include <sys/mman.h>
static void *map_fixed_rw(uint64_t addr, size_t sz) {
    void *p = mmap((void *)(uintptr_t)addr, sz, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    return p == MAP_FAILED ? NULL : p;
}
#endif

#define VN_HOST 1
#define SLOG_HOST 1
#define PROF_HOST 1

static uint64_t g_now = 10000000ull;

uint64_t vn_now(void) { return g_now; }
int vn_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
void vn_host_send(const char *msg) { (void)msg; }

uint64_t slog_now(void) { return g_now; }
int slog_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
int slog_host_open(const char *path, const char *old) { (void)path; (void)old; return -1; }
int slog_host_write(int fd, const char *s, size_t n) { (void)fd; (void)s; return (int)n; }

uint64_t prof_now(void) { return g_now; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; return -1; }
int host_prof_io_write(int fd, const void *p, size_t n) { (void)fd; (void)p; return (int)n; }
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
static size_t g_flex_avail = 11u << 20;

int sceKernelIsNeoMode(void) { return 0; }
int sys_sdk_proc_info(struct proc_info *pi) {
    strcpy(pi->titleid, g_cur_title);
    strcpy(pi->version, g_cur_ver);
    return 0;
}

typedef struct { char path[112]; char text[2048]; int used; } mem_file_t;
static mem_file_t g_fs[24];
static int g_open_idx[32];

static void fs_init(void) {
    memset(g_fs, 0, sizeof(g_fs));
    for (int i = 0; i < 32; i++) g_open_idx[i] = -1;
}
static void fs_set(const char *path, const char *text) {
    for (int i = 0; i < 24; i++) {
        if (!g_fs[i].used || strcmp(g_fs[i].path, path) == 0) {
            g_fs[i].used = 1;
            snprintf(g_fs[i].path, sizeof(g_fs[i].path), "%s", path);
            snprintf(g_fs[i].text, sizeof(g_fs[i].text), "%s", text);
            return;
        }
    }
}

int32_t sceKernelOpen(const char *p, int f, int m) {
    (void)f; (void)m;
    for (int i = 0; i < 24; i++) {
        if (g_fs[i].used && strcmp(g_fs[i].path, p) == 0) {
            for (int fd = 3; fd < 32; fd++)
                if (g_open_idx[fd] < 0) { g_open_idx[fd] = i; return fd; }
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
int64_t sceKernelWrite(int32_t fd, const void *b, size_t n) {
    (void)fd; (void)b;
    return (int64_t)n;
}
int32_t sceKernelClose(int32_t fd) {
    if (fd >= 3 && fd < 32) g_open_idx[fd] = -1;
    return 0;
}
int32_t sceKernelMkdir(const char *p, int m) { (void)p; (void)m; return 0; }
int32_t sceKernelUnlink(const char *p) {
    for (int i = 0; i < 24; i++)
        if (g_fs[i].used && strcmp(g_fs[i].path, p) == 0) g_fs[i].used = 0;
    return 0;
}

static void *g_map_raw[64], *g_map_al[64];
static size_t g_map_sz[64];
static uint32_t g_nmaps = 0;

int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = g_flex_avail; return 0; }
int32_t sceKernelMapFlexibleMemory(void **a, size_t len, int prot, int flags) {
    (void)prot; (void)flags;
    if (g_nmaps >= 64u) return -1;
    void *r = calloc(1, len + 0x10000u);
    if (!r) return -1;
    void *al = (void *)(((uintptr_t)r + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
    g_map_raw[g_nmaps] = r; g_map_al[g_nmaps] = al; g_map_sz[g_nmaps] = len;
    g_nmaps++;
    *a = al;
    return 0;
}
int32_t sceKernelMunmap(void *a, size_t len) {
    (void)len;
    for (uint32_t i = 0; i < g_nmaps; i++) {
        if (g_map_al[i] == a) { free(g_map_raw[i]); g_map_raw[i] = g_map_al[i] = NULL; g_map_sz[i] = 0; }
    }
    return 0;
}

static uint64_t g_reg[4096][2], g_rt_reg[512][2];
static uint32_t g_nreg = 0, g_nrt_reg = 0;

static int addr_mapped_check(uintptr_t a, uintptr_t *out_s, uintptr_t *out_e, int *out_direct) {
    for (uint32_t i = 0; i < g_nreg; i++) {
        if (a >= g_reg[i][0] && a < g_reg[i][0] + g_reg[i][1]) {
            *out_s = (uintptr_t)g_reg[i][0];
            *out_e = (uintptr_t)(g_reg[i][0] + g_reg[i][1]);
            *out_direct = 1;
            return 1;
        }
    }
    for (uint32_t i = 0; i < g_nrt_reg; i++) {
        if (a >= g_rt_reg[i][0] && a < g_rt_reg[i][0] + g_rt_reg[i][1]) {
            *out_s = (uintptr_t)g_rt_reg[i][0];
            *out_e = (uintptr_t)(g_rt_reg[i][0] + g_rt_reg[i][1]);
            *out_direct = 1;
            return 1;
        }
    }
    if (a >= 0x0700000000ull && a < 0x0702000000ull) {
        *out_s = 0x0700000000ull; *out_e = 0x0702000000ull; *out_direct = 1; return 1;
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
    char p[640]; map_bb_path(path, p, sizeof(p)); return fopen(p, mode);
}
static int host_rename(const char *src, const char *dst) {
    char s[640], d[640]; map_bb_path(src, s, sizeof(s)); map_bb_path(dst, d, sizeof(d));
    (void)remove(d);
    return rename(s, d);
}

static char g_log[262144];
static size_t g_log_len = 0;
void lg(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void lg(const char *fmt, ...) {
    char b[512];
    va_list ap; va_start(ap, fmt);
    int k = vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    if (k <= 0) return;
    size_t n = (size_t)k < sizeof(b) ? (size_t)k : sizeof(b) - 1u;
    if (g_log_len + n + 1u < sizeof(g_log)) {
        memcpy(g_log + g_log_len, b, n);
        g_log_len += n;
        g_log[g_log_len] = 0;
    }
}

uint32_t gv_rsrc_gvc8[2] = { 0x111u, 0x222u };
uint32_t gv_rsrc_gv8[2] = { 0, 0 };
uint32_t gv_rsrc_warp8g[2] = { 0, 0 };
uint32_t gv_rsrc_gvz8[2] = { 0, 0 };
volatile int g_gv_cal_winner = -1, g_gv_cal_locked = 0;

static int g_in_walk_clk = 0;
static uint32_t g_clk_dw = 0, g_clk_mc = 0;
static int g_cam_cost_modern = 0;
static uint32_t g_synth_pkt_us = 0;

#define fopen  host_fopen
#define rename host_rename
#include "gv.c"
#undef fopen
#undef rename

#define prof_write host_prof_io_write
#include "profile.c"
#undef prof_write
#include "profile_pairs.c"

uint64_t sceKernelGetProcessTime(void) {
    if (g_in_walk_clk && R.begun && (R.mode & PM4_FULL)) {
        if (g_synth_pkt_us) {
            g_now += g_synth_pkt_us;
            return g_now;
        }
        uint32_t dw = R.pf.dwords, mc = g_mc_calls;
        uint32_t ddw = dw >= g_clk_dw ? dw - g_clk_dw : dw;
        uint32_t dmc = mc >= g_clk_mc ? mc - g_clk_mc : mc;
        g_clk_dw = dw; g_clk_mc = mc;
        uint32_t dw_rate = (R.pf.cam_on && g_cam_cost_modern) ? 11u : 8u;
        uint32_t mc_rate = g_cam_cost_modern ? (R.pf.cam_on ? 9u : 7u) : 5u;
        g_now += (uint64_t)ddw * dw_rate / 100ull + (uint64_t)dmc * mc_rate;
    }
    return g_now;
}

static void *dummy_alloc_dm(size_t sz, size_t al, int t) {
    (void)al; (void)t;
    void *p = calloc(1, sz + 0x10000u);
    return (void *)(((uintptr_t)p + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
}

static uint8_t *g_blob = NULL;
static size_t g_bp = 0;
static uint32_t rd_u32(void) { uint32_t v; memcpy(&v, g_blob + g_bp, 4); g_bp += 4; return v; }
static uint64_t rd_u64(void) { uint64_t v; memcpy(&v, g_blob + g_bp, 8); g_bp += 8; return v; }

static uint64_t ea[256];
static uint32_t en[256], eb[256];
static const uint8_t *ed[256];
static uint16_t ec[256], ee[256];
static uint32_t ne = 0;

static void load_blob(const char *path) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { fprintf(stderr, "cannot open %s\n", path); exit(2); }
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    g_blob = (uint8_t *)malloc((size_t)sz);
    (void)fread(g_blob, 1, (size_t)sz, fp);
    fclose(fp);
    g_bp = 0;
    g_nreg = rd_u32();
    for (uint32_t i = 0; i < g_nreg; i++) {
        g_reg[i][0] = rd_u64(); g_reg[i][1] = rd_u64();
        if (!map_fixed_rw(g_reg[i][0], (size_t)g_reg[i][1])) {
            fprintf(stderr, "map_fixed_rw failed at %llx +%llx\n",
                    (unsigned long long)g_reg[i][0], (unsigned long long)g_reg[i][1]);
            exit(3);
        }
    }
    g_nrt_reg = rd_u32();
    for (uint32_t i = 0; i < g_nrt_reg; i++) {
        g_rt_reg[i][0] = rd_u64(); g_rt_reg[i][1] = rd_u64();
    }
    uint32_t nm = rd_u32();
    for (uint32_t i = 0; i < nm; i++) {
        uint64_t a = rd_u64(); uint32_t nd = rd_u32();
        memcpy((void *)(uintptr_t)a, g_blob + g_bp, (size_t)nd * 4u);
        g_bp += (size_t)nd * 4u;
    }
    ne = rd_u32();
    for (uint32_t i = 0; i < ne && i < 256u; i++) {
        ea[i] = rd_u64(); en[i] = rd_u32(); eb[i] = rd_u32();
        uint32_t ce = rd_u32();
        ec[i] = (uint16_t)(ce & 0xFFFFu);
        ee[i] = (uint16_t)(ce >> 16);
        ed[i] = g_blob + g_bp;
        g_bp += eb[i];
    }
}

static void load_flags_from_json(const char *flags_path) {
    FILE *fp = fopen(flags_path, "rb");
    if (!fp) { fprintf(stderr, "cannot open %s\n", flags_path); exit(2); }
    char buf[8192];
    size_t n = fread(buf, 1, sizeof(buf) - 1u, fp);
    buf[n] = 0;
    fclose(fp);
    /* Simple line-oriented key\tval\n format */
    char *p = buf;
    while (*p) {
        char *tab = strchr(p, '\t');
        if (!tab) break;
        *tab = 0;
        char *nl = strchr(tab + 1, '\n');
        if (nl) *nl = 0;
        /* unescape \r -> \n inside value */
        for (char *q = tab + 1; *q; q++) if (*q == '\r') *q = '\n';
        fs_set(p, tab + 1);
        if (!nl) break;
        p = nl + 1;
    }
}

static void submit_profile_frame(uint32_t fr) {
    for (uint32_t i = 0; i < ne; i++)
        if (eb[i]) memcpy((void *)(uintptr_t)ea[i], ed[i], eb[i]);

    uint32_t i = 0;
    while (i < ne) {
        uint16_t c = ec[i];
        void *dcbs[64], *ccbs[64], *od[64], *oc[64];
        uint32_t dsz[64], csz[64], os[64], ocs[64];
        uint32_t cnt = 0;
        while (i < ne && ec[i] == c && cnt < 64u) {
            dcbs[cnt] = (void *)(uintptr_t)ea[i];
            dsz[cnt] = en[i] * 4u;
            ccbs[cnt] = NULL;
            csz[cnt] = 0;
            cnt++;
            i++;
        }
        int is_flip = (i == ne) ? 1 : 0;
        gv_note_submit(is_flip ? 2 : 0, cnt, dsz);
        g_in_walk_clk = 1;
        g_clk_dw = 0; g_clk_mc = g_mc_calls;
        (void)gv_rewrite(cnt, dcbs, dsz, ccbs, csz, od, os, oc, ocs, is_flip);
        g_in_walk_clk = 0;
    }
    g_in_walk_clk = 1;
    gv_frame_flip(fr % 3u, 1920u, 0u, 0u, 1000u);
    gv_frame_end();
    g_in_walk_clk = 0;
}

#define PKT3_H(op, cnt) ((3u << 30) | ((((uint32_t)(cnt)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))

static int run_stuck_escalation_check(void) {
#if defined(GVS_30FPS_WALK_US)
    /* Synthetic unpinned mv_fg title (g_gvscan=0 -> rs_jump=0, pass-anchored) at 30 fps whose prefix > 5 ms:
     * piece budget starts at 5 ms -> hits PM4_RS_STUCK -> escalates to 12 ms -> completes scan and finds target! */
    strcpy(g_cur_title, "CUSA99991");
    strcpy(g_cur_ver, "01.00");
    fs_init();
    fs_set("/data/bb_probe/mv_fg", "CUSA99991\n");
    fs_set("/data/bb_probe/depth_fg", "CUSA99991\n");
    g_flex_avail = 64u << 20;

    size_t words = 65536u;
    uint32_t *dcb = (uint32_t *)calloc(words, sizeof(uint32_t));
    g_nreg = 1;
    g_reg[0][0] = (uint64_t)(uintptr_t)dcb;
    g_reg[0][1] = words * sizeof(uint32_t);
    g_nrt_reg = 1;
    g_rt_reg[0][0] = 0x1500000000ull;
    g_rt_reg[0][1] = 0x20000000ull;

    uint32_t n = 0;
    /* Pass 1: Z32F 1920x1080 (140 draws), Pass 2: 16_16 FLOAT velocity (80 draws) */
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x010u; dcb[n++] = 3u;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x014u; dcb[n++] = (uint32_t)(0x1504000000ull >> 8);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x016u; dcb[n++] = (1920u / 8u - 1u) | ((1088u / 8u - 1u) << 11);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x200u; dcb[n++] = 2u | 4u | (6u << 4);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x202u; dcb[n++] = 1u << 4;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x08Eu; dcb[n++] = 0xFu;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x318u; dcb[n++] = (uint32_t)(0x1508000000ull >> 8);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x319u; dcb[n++] = 1920u / 8u - 1u;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x31Au; dcb[n++] = 1920u * 1088u / 64u - 1u;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x31Cu; dcb[n++] = (10u << 2) | (0u << 8);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x31Du; dcb[n++] = 14u;
    for (int d = 0; d < 650; d++) { dcb[n++] = PKT3_H(0x2D, 1); dcb[n++] = 3u; dcb[n++] = 2u; }
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x318u; dcb[n++] = (uint32_t)(0x1510000000ull >> 8);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x31Cu; dcb[n++] = (5u << 2) | (7u << 8);
    for (int d = 0; d < 80; d++) { dcb[n++] = PKT3_H(0x2D, 1); dcb[n++] = 3u; dcb[n++] = 2u; }
    /* Pass 3: samples velocity via inline T# so it qualifies */
    uint32_t tsh[8]; memset(tsh, 0, sizeof(tsh));
    tsh[0] = (uint32_t)(0x1510000000ull >> 8);
    tsh[1] = (uint32_t)((0x1510000000ull >> 40) & 0x3Fu) | (5u << 20) | (7u << 26);
    tsh[2] = (1920u - 1u) | ((1080u - 1u) << 14);
    tsh[3] = (14u << 20) | (9u << 28);
    tsh[4] = (1920u - 1u) << 13;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x318u; dcb[n++] = (uint32_t)(0x1514000000ull >> 8);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x31Cu; dcb[n++] = (10u << 2) | (0u << 8);
    dcb[n++] = PKT3_H(0x76, 8); dcb[n++] = 0x00Cu;
    for (int k = 0; k < 8; k++) dcb[n++] = tsh[k];
    dcb[n++] = PKT3_H(0x2D, 1); dcb[n++] = 3u; dcb[n++] = 2u;

    uint64_t disp[2] = { 0x0700000000ull, 0x0700800000ull };
    gv_set_display(disp, 2, 1920, 1080);
    gv_probe_load(dummy_alloc_dm);
    gv_set_shaders((uint8_t *)(uintptr_t)0x0701000000ull, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    gv_start(1);
    /* Warm up 30 fps cadence EMA before arming the first scan */
    for (uint32_t w = 0; w < 4u; w++) {
        gv_frame_flip(w % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_now += 33333ull;
    }

    /* At pkt=512 (~event 501 of 731), clock charges 5500 us (> 5000 us cap, < 12000 us escalated cap) */
    g_synth_pkt_us = 5500u;
    int saw_stuck = 0;
    for (uint32_t fr = 0; fr < 160u; fr++) {
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        g_now += 33333ull;
        gv_io_tick();
        if (g_scan_rs.result == PM4_RS_STUCK) saw_stuck = 1;
        if (V.ok && Z.ok) break;
    }
    if (!saw_stuck || !V.ok || !Z.ok) {
        fprintf(stderr, "stuck escalation failed: saw_stuck=%d V.ok=%d Z.ok=%d\n", saw_stuck, (int)V.ok, (int)Z.ok);
        return 1;
    }
#endif
    return 0;
}

static void reset_sim_state(void) {
    if (g_scan_only) gv_scan_only_stop(NULL);
    else { g_scan_only = 1; gv_scan_only_stop(NULL); }
    memset(&GC, 0, sizeof(GC));
    memset(&GCAM, 0, sizeof(GCAM));
    memset(GCS, 0, sizeof(GCS));
    memset(&GP, 0, sizeof(GP));
    memset(GPS, 0, sizeof(GPS));
    memset(&GQ, 0, sizeof(GQ));
    g_camcb = 0; g_gvc_cam[0] = 0; g_gvc_cam_dirty = 0;
    g_gvc_req = 0; g_gvc_vgood = 0; g_gvc_zgood = 0;
    g_log_len = 0; g_log[0] = 0;
    g_synth_pkt_us = 0;
}

static void emit_pass_1920(uint32_t *p, uint32_t *n, uint64_t z_addr, uint64_t cb_addr, uint32_t fmt, uint32_t num, int ndraws) {
    if (z_addr) {
        p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x010u; p[(*n)++] = 3u;
        p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x014u; p[(*n)++] = (uint32_t)(z_addr >> 8);
        p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x016u; p[(*n)++] = (1920u / 8u - 1u) | ((1088u / 8u - 1u) << 11);
        p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x200u; p[(*n)++] = 2u | 4u | (6u << 4);
    } else {
        p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x200u; p[(*n)++] = 0u;
    }
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x202u; p[(*n)++] = 1u << 4;
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x08Eu; p[(*n)++] = 0xFu;
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x318u; p[(*n)++] = (uint32_t)(cb_addr >> 8);
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x319u; p[(*n)++] = 1920u / 8u - 1u;
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x31Au; p[(*n)++] = 1920u * 1088u / 64u - 1u;
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x31Cu; p[(*n)++] = (fmt << 2) | (num << 8);
    p[(*n)++] = PKT3_H(0x69, 1); p[(*n)++] = 0x31Du; p[(*n)++] = 14u;
    for (int d = 0; d < ndraws; d++) { p[(*n)++] = PKT3_H(0x2D, 1); p[(*n)++] = 3u; p[(*n)++] = 2u; }
}

static void emit_chain_ib(uint32_t *p, uint32_t *n, uint64_t target_va, uint32_t target_dw) {
    p[(*n)++] = PKT3_H(0x3F, 2);
    p[(*n)++] = (uint32_t)(target_va & ~3ull);
    p[(*n)++] = (uint32_t)((target_va >> 32) & 0xFFFFu);
    p[(*n)++] = (target_dw & 0xFFFFFu) | (1u << 20);
}

static int run_chain_change_check(void) {
    reset_sim_state();
    strcpy(g_cur_title, "CUSA99992");
    strcpy(g_cur_ver, "01.00");
    fs_init();
    fs_set("/data/bb_probe/gv_scan", "CUSA99992\n");
    g_flex_avail = 64u << 20;

    uint64_t arena_a = 0x1300000000ull, arena_b = 0x1600000000ull;
    if (!map_fixed_rw(arena_a, 0x100000u) || !map_fixed_rw(arena_b, 0x100000u)) {
        fprintf(stderr, "map_fixed_rw failed for chain_change\n");
        return 1;
    }
    uint32_t *dcb = (uint32_t *)(uintptr_t)arena_a;
    uint32_t *ch1_a = (uint32_t *)(uintptr_t)(arena_a + 0x10000u);
    uint32_t *ch2_a = (uint32_t *)(uintptr_t)(arena_a + 0x20000u);
    uint32_t *ch1_b = (uint32_t *)(uintptr_t)arena_b;
    uint64_t unmapped_va = 0x1900000000ull;

    /* Valid chain A: dcb -> ch1_a (140 Z draws) -> ch2_a (80 vel draws + sample) */
    uint32_t n_dcb_a = 0, n1_a = 0, n2_a = 0;
    emit_pass_1920(ch1_a, &n1_a, 0x1504000000ull, 0x1508000000ull, 10u, 0u, 140);
    emit_pass_1920(ch2_a, &n2_a, 0x1504000000ull, 0x1510000000ull, 5u, 7u, 80);
    uint32_t tsh[8]; memset(tsh, 0, sizeof(tsh));
    tsh[0] = (uint32_t)(0x1510000000ull >> 8);
    tsh[1] = (uint32_t)((0x1510000000ull >> 40) & 0x3Fu) | (5u << 20) | (7u << 26);
    tsh[2] = (1920u - 1u) | ((1080u - 1u) << 14);
    tsh[3] = (14u << 20) | (9u << 28);
    tsh[4] = (1920u - 1u) << 13;
    ch2_a[n2_a++] = PKT3_H(0x69, 1); ch2_a[n2_a++] = 0x318u; ch2_a[n2_a++] = (uint32_t)(0x1514000000ull >> 8);
    ch2_a[n2_a++] = PKT3_H(0x69, 1); ch2_a[n2_a++] = 0x31Cu; ch2_a[n2_a++] = (10u << 2) | (0u << 8);
    ch2_a[n2_a++] = PKT3_H(0x76, 8); ch2_a[n2_a++] = 0x00Cu;
    for (int k = 0; k < 8; k++) ch2_a[n2_a++] = tsh[k];
    ch2_a[n2_a++] = PKT3_H(0x2D, 1); ch2_a[n2_a++] = 3u; ch2_a[n2_a++] = 2u;
    emit_chain_ib(ch1_a, &n1_a, (uint64_t)(uintptr_t)ch2_a, n2_a);

    /* Changed chain B on piece 2: points to arena_b with cyclic self-chain + unmapped IB + bogus 0x1522000000 vel target */
    uint32_t n1_b = 0;
    for (int k = 0; k < 120; k++) { ch1_b[n1_b++] = PKT3_H(0x10, 0); ch1_b[n1_b++] = 0u; }
    emit_pass_1920(ch1_b, &n1_b, 0x1504000000ull, 0x1522000000ull, 5u, 7u, 80);
    ch1_b[n1_b++] = PKT3_H(0x3F, 2);
    ch1_b[n1_b++] = (uint32_t)unmapped_va;
    ch1_b[n1_b++] = (uint32_t)(unmapped_va >> 32);
    ch1_b[n1_b++] = 64u;
    emit_chain_ib(ch1_b, &n1_b, (uint64_t)(uintptr_t)ch1_b, n1_b + 4u);

    g_nreg = 2;
    g_reg[0][0] = arena_a; g_reg[0][1] = 0x100000u;
    g_reg[1][0] = arena_b; g_reg[1][1] = 0x100000u;
    g_nrt_reg = 1;
    g_rt_reg[0][0] = 0x1500000000ull; g_rt_reg[0][1] = 0x30000000ull;

    uint64_t disp[2] = { 0x0700000000ull, 0x0700800000ull };
    gv_set_display(disp, 2, 1920, 1080);
    gv_probe_load(dummy_alloc_dm);
    gv_set_shaders((uint8_t *)(uintptr_t)0x0701000000ull, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    gv_start(1);

    g_synth_pkt_us = 6000u;
    int swapped_once = 0, saw_restart = 0;
    for (uint32_t fr = 0; fr < 160u; fr++) {
        n_dcb_a = 0;
        if (R.rs.active && R.rs.wait == 0u && !swapped_once) {
            swapped_once = 1;
            emit_chain_ib(dcb, &n_dcb_a, (uint64_t)(uintptr_t)ch1_b, n1_b);
        } else {
            emit_chain_ib(dcb, &n_dcb_a, (uint64_t)(uintptr_t)ch1_a, n1_a);
        }
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n_dcb_a * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        if (R.rs.restarts > 0u) saw_restart = 1;
        g_now += 33333ull;
        gv_io_tick();
        if (V.ok && Z.ok) break;
    }
    if (!swapped_once || !saw_restart || !V.ok || V.addr != 0x1510000000ull || !Z.ok) {
        fprintf(stderr, "chain_change failed: swapped=%d restart=%d V.ok=%d V.addr=%llx Z.ok=%d\n",
                swapped_once, saw_restart, (int)V.ok, (unsigned long long)V.addr, (int)Z.ok);
        return 1;
    }
    for (int k = 0; k < g_mvc_n; k++) {
        if (g_mvc[k].base == 0x1522000000ull) {
            fprintf(stderr, "chain_change leaked bogus target from discarded changed chain!\n");
            return 1;
        }
    }
    return 0;
}

static int run_perm_stuck_cap_check(void) {
#if defined(GVS_STUCK_BOOST_MAX)
    reset_sim_state();
    strcpy(g_cur_title, "CUSA99993");
    strcpy(g_cur_ver, "01.00");
    fs_init();
    fs_set("/data/bb_probe/mv_fg", "CUSA99993\n");
    fs_set("/data/bb_probe/depth_fg", "CUSA99993\n");
    g_flex_avail = 64u << 20;

    size_t words = 65536u;
    uint32_t *dcb = (uint32_t *)calloc(words, sizeof(uint32_t));
    g_nreg = 1;
    g_reg[0][0] = (uint64_t)(uintptr_t)dcb;
    g_reg[0][1] = words * sizeof(uint32_t);
    g_nrt_reg = 1;
    g_rt_reg[0][0] = 0x1500000000ull;
    g_rt_reg[0][1] = 0x20000000ull;

    /* First verify <16-draw boot scans do NOT trigger stuck escalation */
    uint32_t n_boot = 0;
    emit_pass_1920(dcb, &n_boot, 0x1504000000ull, 0x1508000000ull, 10u, 0u, 8);
    for (int k = 0; k < 600; k++) { dcb[n_boot++] = PKT3_H(0x10, 0); dcb[n_boot++] = 0u; }

    uint64_t disp[2] = { 0x0700000000ull, 0x0700800000ull };
    gv_set_display(disp, 2, 1920, 1080);
    gv_probe_load(dummy_alloc_dm);
    gv_set_shaders((uint8_t *)(uintptr_t)0x0701000000ull, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    gv_start(1);
    for (uint32_t w = 0; w < 4u; w++) {
        gv_frame_flip(w % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_now += 33333ull;
    }

    g_synth_pkt_us = 30000u; /* > 25000 us -> permanently stuck even at 25 ms */
    for (uint32_t fr = 0; fr < 12u; fr++) {
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n_boot * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        g_now += 33333ull;
        gv_io_tick();
    }
    if (g_walk_stuck_boost != 0u || g_walk_stuck_total != 0u) {
        fprintf(stderr, "boot <16 draws scan escalated stuck boost: boost=%u total=%u\n",
                g_walk_stuck_boost, g_walk_stuck_total);
        return 1;
    }

    /* Now run a real >=16-draw game frame that permanently hits PM4_RS_STUCK even at 25 ms */
    uint32_t n = 0;
    emit_pass_1920(dcb, &n, 0x1504000000ull, 0x1508000000ull, 10u, 0u, 700);
    /* Also verify CUSA00207 depth flap (g_zero_slow=1 + PM4_RS_STUCK on new depth) does NOT boost that scan! */
    g_zero_slow = 1;
    g_zero_slow_z = 0x1500000000ull;
    __atomic_store_n(&g_search_slow, 1, __ATOMIC_RELEASE);
    for (uint32_t fr = 0; fr < 8u && g_zero_slow; fr++) {
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        g_now += 33333ull;
        gv_io_tick();
    }
    if (g_zero_slow != 0 || g_walk_stuck_boost != 0u) {
        fprintf(stderr, "g_zero_slow depth flap unexpectedly armed stuck boost: zero_slow=%d boost=%u\n",
                g_zero_slow, g_walk_stuck_boost);
        return 1;
    }

    uint32_t boosted_frames = 0, prev_boost_fr = ~0u, min_gap = ~0u;
    for (uint32_t fr = 0; fr < 900u; fr++) {
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_last_scan_budget_us = 0;
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        if (g_last_scan_budget_us > 5000u) {
            boosted_frames++;
            if (prev_boost_fr != ~0u && fr - prev_boost_fr < min_gap) min_gap = fr - prev_boost_fr;
            prev_boost_fr = fr;
        }
        g_now += 33333ull;
        gv_io_tick();
    }
    if (boosted_frames == 0u || boosted_frames > GVS_STUCK_BOOST_MAX || min_gap < GVS_STUCK_MIN_FR ||
        !g_walk_stuck_capped || strstr(g_log, "stuck-piece budget boost limit") == NULL) {
        fprintf(stderr, "perm_stuck_cap failed: boosted=%u max=%u min_gap=%u capped=%u\n",
                boosted_frames, (unsigned)GVS_STUCK_BOOST_MAX, min_gap, g_walk_stuck_capped);
        return 1;
    }
    free(dcb);
#endif
    return 0;
}

static int run_bad_pin_fallback_check(void) {
    reset_sim_state();
    strcpy(g_cur_title, "CUSA99994");
    strcpy(g_cur_ver, "01.00");
    fs_init();
    fs_set("/data/bb_probe/mv_fg", "CUSA99994 mv=0x1599990000\n");
    fs_set("/data/bb_probe/depth_fg", "CUSA99994\n");
    fs_set("/data/bb_probe/cam_cb", "* shadow\n");
    g_flex_avail = 8u << 20;

    size_t words = 32768u;
    uint32_t *dcb = (uint32_t *)calloc(words, sizeof(uint32_t));
    g_nreg = 1;
    g_reg[0][0] = (uint64_t)(uintptr_t)dcb;
    g_reg[0][1] = words * sizeof(uint32_t);
    g_nrt_reg = 1;
    g_rt_reg[0][0] = 0x1500000000ull;
    g_rt_reg[0][1] = 0x20000000ull;

    /* First verify GVCAM turns off on a >=128-draw bz<0 (no-depth) scan when flex < 16 MB */
    uint32_t n_noz = 0;
    emit_pass_1920(dcb, &n_noz, 0ull, 0x1508000000ull, 10u, 0u, 150);

    uint64_t disp[2] = { 0x0700000000ull, 0x0700800000ull };
    gv_set_display(disp, 2, 1920, 1080);
    gv_probe_load(dummy_alloc_dm);
    gv_cam_load(dummy_alloc_dm);
    gv_set_shaders((uint8_t *)(uintptr_t)0x0701000000ull, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    gv_start(1);
    g_scan_cpu_ms = 200u;

    for (uint32_t fr = 0; fr < 4u; fr++) {
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n_noz * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        g_now += 33333ull;
        gv_io_tick();
    }
    if (!GCAM.off || GCAM.nomem == 0) {
        fprintf(stderr, "bz<0 low-flex did not shut off GVCAM: off=%d nomem=%d\n", GCAM.off, GCAM.nomem);
        return 1;
    }

    uint32_t n = 0;
    emit_pass_1920(dcb, &n, 0x1504000000ull, 0x1508000000ull, 10u, 0u, 140);
    emit_pass_1920(dcb, &n, 0x1504000000ull, 0x1510000000ull, 5u, 7u, 80);
    uint32_t tsh[8]; memset(tsh, 0, sizeof(tsh));
    tsh[0] = (uint32_t)(0x1510000000ull >> 8);
    tsh[1] = (uint32_t)((0x1510000000ull >> 40) & 0x3Fu) | (5u << 20) | (7u << 26);
    tsh[2] = (1920u - 1u) | ((1080u - 1u) << 14);
    tsh[3] = (14u << 20) | (9u << 28);
    tsh[4] = (1920u - 1u) << 13;
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x318u; dcb[n++] = (uint32_t)(0x1514000000ull >> 8);
    dcb[n++] = PKT3_H(0x69, 1); dcb[n++] = 0x31Cu; dcb[n++] = (10u << 2) | (0u << 8);
    dcb[n++] = PKT3_H(0x76, 8); dcb[n++] = 0x00Cu;
    for (int k = 0; k < 8; k++) dcb[n++] = tsh[k];
    dcb[n++] = PKT3_H(0x2D, 1); dcb[n++] = 3u; dcb[n++] = 2u;

    g_synth_pkt_us = 8000u;
    int saw_pin_bound_hold = 0;
    for (uint32_t fr = 0; fr < 200u; fr++) {
        void *dcbs[1] = { dcb }, *ccbs[1] = { NULL }, *od[8], *oc[8];
        uint32_t dsz[1] = { n * 4u }, csz[1] = { 0 }, os[8], ocs[8];
        g_in_walk_clk = 1;
        (void)gv_rewrite(1u, dcbs, dsz, ccbs, csz, od, os, oc, ocs, 1);
        gv_frame_flip(fr % 2u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_in_walk_clk = 0;
        g_now += 2100000ull;
        gv_io_tick();
        if (g_mvc_n > 0 && !V.ok && g_mv_npin > 0) saw_pin_bound_hold = 1;
        if (V.ok && g_mvsearch == 1) break;
    }
    if (!saw_pin_bound_hold || g_scan_walk_us == 0ull || g_mv_npin != 0 || !g_mvsearch ||
        !V.ok || V.addr != 0x1510000000ull || strstr(g_log, "pin invalidated for this session") == NULL) {
        fprintf(stderr, "bad_pin_fallback failed: hold=%d walk_us=%llu npin=%d mvsearch=%d V.ok=%d V.addr=%llx\n",
                saw_pin_bound_hold, (unsigned long long)g_scan_walk_us, g_mv_npin, g_mvsearch,
                (int)V.ok, (unsigned long long)V.addr);
        return 1;
    }
    free(dcb);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "--stuck-escalation") == 0) {
        snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argc >= 3 ? argv[2] : ".");
        return run_stuck_escalation_check();
    }
    if (argc >= 2 && strcmp(argv[1], "--chain-change") == 0) {
        snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argc >= 3 ? argv[2] : ".");
        return run_chain_change_check();
    }
    if (argc >= 2 && strcmp(argv[1], "--perm-stuck") == 0) {
        snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argc >= 3 ? argv[2] : ".");
        return run_perm_stuck_cap_check();
    }
    if (argc >= 2 && strcmp(argv[1], "--bad-pin") == 0) {
        snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argc >= 3 ? argv[2] : ".");
        return run_bad_pin_fallback_check();
    }
    if (argc < 8) {
        fprintf(stderr, "usage: driver <bb_dir> <blob> <flags_tsv> <title> <ver> <flex_mb> <modern_cam> [max_frames]\n");
        return 2;
    }
    snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argv[1]);
    load_blob(argv[2]);
    fs_init();
    load_flags_from_json(argv[3]);
    snprintf(g_cur_title, sizeof(g_cur_title), "%s", argv[4]);
    snprintf(g_cur_ver, sizeof(g_cur_ver), "%s", argv[5]);
    g_flex_avail = (size_t)strtoul(argv[6], NULL, 10) << 20;
    g_cam_cost_modern = atoi(argv[7]);
    uint32_t max_frames = argc >= 9 ? (uint32_t)strtoul(argv[8], NULL, 10) : 200u;

    uint64_t disp[3] = { 0x0700000000ull, 0x0700800000ull, 0x0701000000ull };
    gv_set_display(disp, 3, 1920, 1080);
    gv_probe_load(dummy_alloc_dm);
    gv_cam_load(dummy_alloc_dm);
#ifdef EGO_SAMP_BYTES
    gv_egomo_load(dummy_alloc_dm);
#endif
    gv_set_shaders((uint8_t *)(uintptr_t)0x0701800000ull, 0x1000u, 0x2000u, 0x3000u, 0x4000u);
    gv_start(1);
    /* Warm up 30 fps cadence EMA (as happens during 120 boot frames before safe mode activates on PS4) */
    for (uint32_t w = 0; w < 4u; w++) {
        gv_frame_flip(w % 3u, 1920u, 0u, 0u, 1000u);
        gv_frame_end();
        g_now += 33333ull;
    }

    uint32_t frames_to_both = 0, stuck_scans = 0, max_draws = 0, last_scans = 0;
    for (uint32_t fr = 1; fr <= max_frames; fr++) {
        submit_profile_frame(fr);
        g_now += 33333ull;
        gv_io_tick();
        if (P.scans != last_scans) {
            last_scans = P.scans;
            if (g_scan.draws > max_draws) max_draws = g_scan.draws;
            if (g_scan_rs.result == PM4_RS_STUCK) stuck_scans++;
        }
        if (!frames_to_both && V.ok && Z.ok) {
            frames_to_both = fr;
            break;
        }
    }

    printf("RESULT {\"v_ok\":%d,\"v_addr\":\"%010llx\",\"v_w\":%u,\"v_h\":%u,\"v_fmt\":%u,\"v_pitch\":%u,\"v_tile\":%u,"
           "\"z_ok\":%d,\"z_addr\":\"%010llx\",\"z_w\":%u,\"z_h\":%u,\"z_fmt\":%u,\"z_pitch\":%u,\"z_tile\":%u,\"z_rev\":%d,"
           "\"frames\":%u,\"scans\":%u,\"pieces\":%u,\"stuck\":%u,\"max_draws\":%u}\n",
           (int)V.ok, (unsigned long long)V.addr, V.w, V.h, V.d.fmt, V.d.pitch, V.d.tile,
           (int)Z.ok, (unsigned long long)Z.addr, Z.w, Z.h, Z.d.fmt, Z.d.pitch, Z.d.tile, (int)Z.zrev,
           frames_to_both, P.scans, g_scan_rs.pieces, stuck_scans, max_draws);
    return 0;
}
"""


def compile_driver(tag: str, src_root: pathlib.Path):
    d = OUT / f"drv_{tag}"
    d.mkdir(parents=True, exist_ok=True)
    inc = d / "inc"
    inc.mkdir(parents=True, exist_ok=True)
    (inc / "Common.h").write_text(COMMON_H, encoding="utf-8")
    c_file = d / "driver.c"
    c_file.write_text(DRIVER_C, encoding="utf-8")

    mode, cc, lli = find_toolchain()
    c_src = src_root / "classic" / "source"
    ov_src = src_root / "overlay"
    if mode == "win_lli":
        bc = d / "driver.bc"
        subprocess.run(
            [cc, "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w", "-DGV_FIT=1",
             "-I", str(inc), "-I", str(c_src), "-I", str(ov_src),
             "-emit-llvm", "-c", str(c_file), "-o", str(bc)],
            check=True, timeout=60,
        )
        return (mode, lli, bc)
    exe = d / "driver"
    subprocess.run(
        [cc, "-O1", "-fno-builtin", "-w", "-DGV_FIT=1",
         "-I", str(inc), "-I", str(c_src), "-I", str(ov_src),
         str(c_file), "-o", str(exe)],
        check=True, timeout=60,
    )
    return (mode, None, exe)


def write_flags_tsv(out_tsv: pathlib.Path, files_map: dict[str, str]) -> None:
    lines = []
    for k, v in files_map.items():
        esc = v.replace("\r\n", "\n").replace("\n", "\r")
        lines.append(f"{k}\t{esc}\n")
    out_tsv.write_text("".join(lines), encoding="utf-8")


def run_replay(built, blob: pathlib.Path, flags_tsv: pathlib.Path, title: str, ver: str,
               flex_mb: int, modern_cam: int, max_frames: int = 200) -> dict:
    mode, lli, target = built
    bb = OUT / f"bb_{title}_{target.parent.name}_{flex_mb}_{modern_cam}"
    if bb.exists():
        shutil.rmtree(bb, ignore_errors=True)
    bb.mkdir(parents=True, exist_ok=True)
    args = [str(bb), str(blob), str(flags_tsv), title, ver, str(flex_mb), str(modern_cam), str(max_frames)]
    if mode == "win_lli":
        cmd = [lli, "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(target), *args]
    else:
        cmd = [str(target), *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise AssertionError(f"replay failed ({title}, rc={r.returncode}):\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    for line in r.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[7:])
    raise AssertionError(f"missing RESULT line:\n{r.stdout[-2000:]}")


def load_beta_kit_flags() -> dict[str, str]:
    bb_assets = ROOT / "launcher" / "assets" / "bb_probe"
    out = {}
    for name in ("gv_scan", "cam_cb", "egomo", "netpool", "mv_fg", "depth_fg"):
        p = bb_assets / name
        assert p.exists(), f"missing launcher kit file: {p}"
        out[f"/data/bb_probe/{name}"] = p.read_text(encoding="utf-8")
    return out


def main() -> int:
    p_13323 = find_profile("profile-CUSA13323-02.19.bin")
    p_08519 = find_profile("profile-CUSA08519-01.32.bin")
    if p_13323 is None or p_08519 is None:
        print("SKIP: hardware profile binaries not present in VCFG_PROFILE_DIR / wave5")
        return 0

    try:
        OUT.mkdir(parents=True, exist_ok=True)
        blob_13323 = OUT / "blob_13323.bin"
        blob_08519 = OUT / "blob_08519.bin"
        build_profile_blob(p_13323, 0, blob_13323, own_ibs=True)
        build_profile_blob(p_08519, 2, blob_08519, own_ibs=False)

        drv_night9 = compile_driver("night9", tree_at(NIGHT9_REV))
        drv_beta8 = compile_driver("beta8", tree_at(BETA8_REV))
        drv_head = compile_driver("head", ROOT)

        # night9 console flag kit (wave5/wave6b) vs current launcher beta flag kit
        beta_flags = load_beta_kit_flags()
        night9_flags = {
            "/data/bb_probe/mv_fg": beta_flags["/data/bb_probe/mv_fg"].rstrip("\n") + "\nCUSA13323\n",
            "/data/bb_probe/depth_fg": "CUSA08519\nCUSA13323\n",
            "/data/bb_probe/gv_scan": "*\n",
            "/data/bb_probe/cam_cb": "* shadow\n",
            "/data/bb_probe/netpool": "*\n",
        }
        tsv_night9 = OUT / "flags_night9.tsv"
        tsv_beta = OUT / "flags_beta.tsv"
        write_flags_tsv(tsv_night9, night9_flags)
        write_flags_tsv(tsv_beta, beta_flags)

        # 1. CUSA13323 (flex 3 MB as on console): night9 oracle vs beta8 regression vs current fix
        n9_13323 = run_replay(drv_night9, blob_13323, tsv_night9, "CUSA13323", "02.19", flex_mb=3, modern_cam=0)
        b8_13323 = run_replay(drv_beta8, blob_13323, tsv_beta, "CUSA13323", "02.19", flex_mb=3, modern_cam=1)
        hd_13323 = run_replay(drv_head, blob_13323, tsv_beta, "CUSA13323", "02.19", flex_mb=3, modern_cam=1)

        print(f"CUSA13323 night9 ({NIGHT9_REV}): {n9_13323}")
        print(f"CUSA13323 beta8  ({BETA8_REV}): {b8_13323}")
        print(f"CUSA13323 fixed  (HEAD)   : {hd_13323}")

        assert n9_13323["v_ok"] == 1 and n9_13323["z_ok"] == 1, f"night9 oracle failed on CUSA13323: {n9_13323}"
        assert b8_13323["v_ok"] == 0 and b8_13323["stuck"] > 0, (
            f"beta8 did not reproduce CUSA13323 stuck regression: {b8_13323}"
        )
        assert hd_13323["v_ok"] == 1 and hd_13323["z_ok"] == 1 and hd_13323["stuck"] == 0, (
            f"HEAD failed on CUSA13323: {hd_13323}"
        )
        for key in ("v_addr", "v_w", "v_h", "v_fmt", "z_addr", "z_w", "z_h", "z_fmt", "z_rev"):
            assert hd_13323[key] == n9_13323[key], f"CUSA13323 {key} mismatch: HEAD={hd_13323[key]} vs night9={n9_13323[key]}"
        assert hd_13323["frames"] <= 120, f"CUSA13323 took too many frames: {hd_13323['frames']}"

        # 2. CUSA08519 (flex 11 MB Base PS4 & flex 64 MB PS4 Pro): night9 oracle vs beta8 regression vs current fix
        n9_08519 = run_replay(drv_night9, blob_08519, tsv_night9, "CUSA08519", "01.32", flex_mb=11, modern_cam=0)
        b8_08519 = run_replay(drv_beta8, blob_08519, tsv_beta, "CUSA08519", "01.32", flex_mb=11, modern_cam=1)
        hd_08519 = run_replay(drv_head, blob_08519, tsv_beta, "CUSA08519", "01.32", flex_mb=11, modern_cam=1)
        hd_08519_pro = run_replay(drv_head, blob_08519, tsv_beta, "CUSA08519", "01.32", flex_mb=64, modern_cam=1)

        print(f"CUSA08519 night9 ({NIGHT9_REV}): {n9_08519}")
        print(f"CUSA08519 beta8  ({BETA8_REV}): {b8_08519}")
        print(f"CUSA08519 fixed  (HEAD)   : {hd_08519}")
        print(f"CUSA08519 fixed  (Pro64MB): {hd_08519_pro}")

        assert n9_08519["v_ok"] == 1 and n9_08519["z_ok"] == 1, f"night9 oracle failed on CUSA08519: {n9_08519}"
        assert b8_08519["v_ok"] == 0 and b8_08519["z_ok"] == 0, (
            f"beta8 did not reproduce CUSA08519 incomplete-walk regression: {b8_08519}"
        )
        for run_lbl, res in (("Base11MB", hd_08519), ("Pro64MB", hd_08519_pro)):
            assert res["v_ok"] == 1 and res["z_ok"] == 1 and res["stuck"] == 0, f"HEAD ({run_lbl}) failed on CUSA08519: {res}"
            for key in ("v_addr", "v_w", "v_h", "v_fmt", "v_pitch", "v_tile", "z_addr", "z_w", "z_h", "z_fmt", "z_rev"):
                assert res[key] == n9_08519[key], f"CUSA08519 ({run_lbl}) {key} mismatch: {res[key]} vs {n9_08519[key]}"
            assert res["frames"] <= 60, f"CUSA08519 ({run_lbl}) took too many frames: {res['frames']}"

        # 3. Verify piece-budget escalation on PM4_RS_STUCK + review edge cases (a, b, c)
        mode, lli, target = drv_head
        for flag, desc in (
            ("--stuck-escalation", "Stuck-walk piece budget escalation (5 ms -> 12 ms -> DONE): OK"),
            ("--chain-change", "Case (a) Chain change mid-walk (no loop / no foreign memory / clean restart): OK"),
            ("--perm-stuck", "Case (b) Permanent STUCK (<=8 boosted frames, >=16-frame spacing, <16-draw boot ignored): OK"),
            ("--bad-pin", "Case (c) Invalid mv= pin bounded + invalidated -> normal search (+ bz<0 low-flex GVCAM off): OK"),
        ):
            bb_sub = OUT / f"bb_{flag.lstrip('-')}"
            bb_sub.mkdir(parents=True, exist_ok=True)
            cmd = ([lli, "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(target), flag, str(bb_sub)]
                   if mode == "win_lli" else [str(target), flag, str(bb_sub)])
            r_sub = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            assert r_sub.returncode == 0, f"{flag} failed:\n{r_sub.stderr}\n{r_sub.stdout}"
            print(desc)

        print("test_regress_profile_walk: ALL CHECKS PASSED")
        return 0
    finally:
        if OUT.exists():
            shutil.rmtree(OUT, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
