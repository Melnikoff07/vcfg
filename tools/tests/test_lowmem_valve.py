#!/usr/bin/env python3
"""Run the actual classic allocator, Memory Valve, Arena Shaving, and FlexibleMemory GPU fallback
as host LLVM bitcode via lli.exe (matching check_classic_config.py).

Tests:
1. alloc_flex_gpu(sz, align) fallback (PROT_CPU_RW | PROT_GPU_RW = 0x33) & alignment verification
   (256-byte shader code alignment, 32-byte descriptor table alignment, 8-byte EOP label alignment,
   48-bit V# GPU VA range, and clean unmap via free_dm_block).
2. Top-of-pool non-fragmenting early allocation layout + missing-retry bug fix when shrinking
   g_pre_mem 32 MB -> 8 MB.
3. Multi-arena shaving with post-arena reserve (CUSA04529 pattern).
4. Multi-block sequential fixed-chunk allocator (64 MB chunks and 8 MB chunks + while-loop probe
   protection + 1 MB slice map alias protection).
5. Range-constrained DirectMemory relocation (relocate_early_mem_outside).
6. sceKernelAvailableDirectMemorySize_hook & shave_mode=2 (LATE ALLOC) 8 MB preservation.
"""
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
MAIN_C = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
HOOKS_H = (ROOT / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8")


def extract_between(src: str, start_marker: str, end_marker: str) -> str:
    s = src.find(start_marker)
    assert s >= 0, f"start marker not found: {start_marker}"
    e = src.find(end_marker, s)
    assert e > s, f"end marker not found: {end_marker}"
    return src[s:e]


MAIN_ALLOC_PART1 = extract_between(
    MAIN_C,
    "#define FLEX_GPU_MAX 8",
    '#include "debug_hooks.h"',
)
MAIN_ALLOC_PART2 = extract_between(
    MAIN_C,
    "static size_t dm_avail(size_t align)",
    "static void gpu_init(void)",
)
MAIN_SAFE_ACTIVATE = (
    "static void *alloc_mbufs(size_t need) {\n"
    "    return alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), need, 0x200000, 3, &g_pre_mem_phys);\n"
    "}\n"
    "static void on_register_buffers_2buf(int count, size_t surf_sz) {\n"
    "    if (count == 2 && !g_pcopy_avail && g_cfg.present_copy != 2) {   /* as main.c: no history with present_copy=2 */\n"
    "        if (alloc_pbuf_history(surf_sz)) g_pcopy_avail = 1;\n"
    "    }\n"
    "}\n"
    "static size_t neo_tiled_scan_bytes(void) { return 0; }   /* base PS4: the Neo tiled floor is off */\n"
    "typedef struct vcfg_no_file FILE;   /* no stdio here: scan_lin_want's flag file is absent */\n"
    "static FILE *fopen(const char *p, const char *m) { (void)p; (void)m; return 0; }\n"
    "static int fclose(FILE *f) { (void)f; return 0; }\n"
    "static int g_t_is_neo = 0, g_inject_on = 8;   /* base PS4: scan_lin (the linear Neo late group) is off */\n"
    "static uint32_t tile_idx_now(void) { return 8u; }\n"
    "static uint64_t g_scan_lin_lo = 0, g_scan_lin_hi = 0;\n"
    + extract_between(
        MAIN_C,
        "static size_t surface_stride_ex(int neo_floor)\n{",
        "static uint64_t g_pace_next = 0;",
    )
)
LIVE_TENBIT = extract_between(
    (ROOT / "classic" / "source" / "canvas_live.h").read_text(encoding="utf-8"),
    "/* canvas_10bit:",
    "/* end canvas_10bit */",
)
# GAME OOM stamp in the AllocDM hook (HOOKS_CORE): the time is not part of the replayed traces.
HOOKS_DECLS = "static uint64_t sceKernelGetProcessTime(void) { return 0; }\n" + extract_between(
    HOOKS_H,
    "#define SHAVE_MAX ",
    "// ---- Lock-free API flight ring buffer",
).replace(  # GAME OOM crash flag: read only by the crash handler, which this harness does not build
    "static int g_crash_game_oom", "static int __attribute__((unused)) g_crash_game_oom",
).replace(  # own data bounds: their user (vcfg_probe_set_self in debug_hooks_install) is not extracted
    "static uintptr_t g_self_data_s = 0, g_self_data_e = 0;",
    "static uintptr_t __attribute__((unused)) g_self_data_s = 0, __attribute__((unused)) g_self_data_e = 0;")
HOOKS_VMAP = extract_between(
    HOOKS_H,
    "// ---- Tracked FlexibleMemory-backed virtual ranges ----",
    "// ---- FreeBSD / OrbisOS amd64 crash signal handler ----",
)
HOOKS_CORE = extract_between(
    HOOKS_H,
    "static size_t dm_avail_range(",
    "static void debug_hooks_install(void)",
)
HOOKS_VQUERY = extract_between(
    HOOKS_H,
    "int32_t sceKernelVirtualQuery_hook(",
    "static void debug_hooks_install(void)\n{",
)

HARNESS_C = r"""
#include <stdint.h>
#include <stddef.h>

typedef int64_t off_t;
typedef struct { void *FunctionPtr; } Detour;
static int scePthreadGetthreadid(void) { return 1001; }
int32_t sceKernelMapDirectMemory2_hook(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize);

extern void *memset(void *, int, size_t);
extern void *calloc(size_t, size_t);
extern void free(void *);
extern int strcmp(const char *, const char *);
extern int printf(const char *, ...);
extern void exit(int);

#define ASSERT(cond) do { \
    if (!(cond)) { \
        printf("ASSERT FAILED at line %d: %s\n", __LINE__, #cond); \
        exit(1); \
    } \
} while (0)

#define GPU_SZ_BASE 0x20000u
#define GPU_SZ      0x40000u
#define WORK_SZ     0x220000u
#define WORK_SZ_8   0x190000u
#define DUMP_SZ     0xC00000u
#define INJECT_AFTER_FLIPS 120

typedef struct {
    int shave_mode;
    int upscale;
    int overlay;
    int present_copy;
    int audio_fix;
    int force_fg;   /* main.c fg_forced (forcefg core) */
} fg_config_t;

typedef struct {
    uint32_t format, tilingMode, aspectRatio, width, height, pitchInPixel, option, reserved0;   // main.c VoAttr fields
} VoAttr;

static char g_title_id[16] = "CUSA13323";
static int g_known_game = 1;
static int g_safe_done = 0, g_safe_active = 0;
static int32_t g_game_flip_rate = 0;
static uint32_t g_bw = 1920, g_bh = 1080, g_pitch = 1920;
static VoAttr g_attr = { .format = 0x80000000u };
static int g_ngame = 2, g_game_idx_hi = 6, g_detected_60fps = 0, g_fmt_supported = 1;
static uint64_t g_buf[16];
static int g_mbase = 3, g_nbuf = 0, g_pcopy_avail = 0, g_pcopy_k = 2, g_nmid = 1;
static volatile int g_pcopy_on = 0;
static int g_vq_on = 0, g_runtime_2buf = 0;
static inline void __attribute__((unused)) reset_mbuf_on_early_release(void)
{
    g_mbase = 16; g_nmid = 0; g_pcopy_avail = 0; g_pcopy_on = 0; g_vq_on = 0; g_runtime_2buf = 0;
}
#define VCFG_HAS_RESET_MBUF_ON_EARLY_RELEASE 1
static char g_inert_reason[64];
static char g_last_safe_refuse[64];
static void safe_refuse(const char *why)
{
    int i = 0;
    while (why && why[i] && i < 63) { g_last_safe_refuse[i] = why[i]; i++; }
    g_last_safe_refuse[i] = 0;
}
static int fg_res_supported(uint32_t w, uint32_t h) { return w >= 640 && h >= 360; }
static int vcfg_in_family(const char *tid, const char *fam) { (void)tid; (void)fam; return 0; }
static int gv_armed(void) { return 0; }
// VideoOut calls of safe_try_activate, recorded in order: {1 = RegisterBuffers, start, count, addresses[count - 1] >> 20,
// returned slot or error}, {2 = UnregisterBuffers, slot, 0, 0, rc} or {3 = SubmitFlip, index, 0, 0, 0}.
// Attribute slots are handed out like VideoOut does, lowest free first (g_vo_slots: bit = slot in use; the game's own
// group holds slot 0). g_vo_fail_count: a RegisterBuffers of that many buffers is refused; g_vo_fail2_left: the next
// RegisterBuffers of 2 buffers are refused that many times; g_vo_force_n3: a RegisterBuffers of 3 buffers gets that slot;
// g_vo_unreg_fail_slot: UnregisterBuffers of that slot is refused (busy).
static int32_t g_vo_log[16][5];
static int g_vo_log_n = 0, g_vo_fail_count = 0, g_vo_fail2_left = 0, g_vo_force_n3 = -1, g_vo_unreg_fail_slot = -1;
static uint32_t g_vo_slots = 1u;
static void vo_log(int k, int32_t a, int32_t b, int32_t c, int32_t rc)
{
    if (g_vo_log_n < 16) {
        g_vo_log[g_vo_log_n][0] = k; g_vo_log[g_vo_log_n][1] = a; g_vo_log[g_vo_log_n][2] = b; g_vo_log[g_vo_log_n][3] = c;
        g_vo_log[g_vo_log_n][4] = rc;
        g_vo_log_n++;
    }
}
static int32_t raw_sceVideoOutRegisterBuffers(int32_t h, int32_t s, void *const *a, int32_t n, const VoAttr *attr)
{
    (void)h; (void)attr;
    int32_t c = (a && n > 0) ? (int32_t)((uintptr_t)a[n - 1] >> 20) : 0;
    int32_t rc = -1;
    if (g_vo_fail_count && n == g_vo_fail_count) rc = (int32_t)0x80290001;
    else if (n == 2 && g_vo_fail2_left > 0) { g_vo_fail2_left--; rc = (int32_t)0x80290001; }
    else if (n == 3 && g_vo_force_n3 >= 0) rc = g_vo_force_n3;
    else for (int sl = 0; sl < 4 && rc < 0; sl++) if (!(g_vo_slots & (1u << sl))) rc = sl;
    if (rc >= 0) g_vo_slots |= 1u << rc;
    vo_log(1, s, n, c, rc);
    return rc;
}
static int32_t sceVideoOutUnregisterBuffers(int32_t h, int32_t idx)
{
    (void)h;
    int32_t rc = (idx == g_vo_unreg_fail_slot) ? (int32_t)0x80290009 : 0;
    if (rc == 0 && idx >= 0 && idx < 32) g_vo_slots &= ~(1u << idx);
    vo_log(2, idx, 0, 0, rc);
    return rc;
}
typedef struct {
    uint64_t count, processTime, tsc;
    int64_t flipArg;
    uint64_t submitTsc, reserved0;
    int32_t gcQueueNum, flipPendingNum, currentBuffer;
    uint32_t reserved1;
} VoFlipStatus;
static int g_fs_pending_polls = 0, g_fs_polls = 0;   // polls that still report one pending flip
static int32_t g_fs_cur = 0;                         // buffer on screen (-1 blank), moved by a CPU flip below
static uint64_t g_fs_count = 100;                    // flips completed
static int32_t read_flip_status(int32_t h, VoFlipStatus *st)
{
    (void)h;
    g_fs_polls++;
    st->flipPendingNum = g_fs_pending_polls > 0 ? 1 : 0;
    if (g_fs_pending_polls > 0) g_fs_pending_polls--;
    st->currentBuffer = g_fs_cur;
    st->count = g_fs_count;
    return 0;
}
// CPU flips of the one display group; g_sf_stall: the flip never completes.
static int g_sf_stall = 0;
static int32_t raw_sceVideoOutSubmitFlip(int32_t h, int32_t idx, uint32_t mode, int64_t arg)
{
    (void)h; (void)mode; (void)arg;
    vo_log(3, idx, 0, 0, 0);
    if (!g_sf_stall) { g_fs_cur = idx; g_fs_count++; }
    return 0;
}
static int g_og2_copy_ok = 1, g_og2_copies = 0;
static int og2_copy(void *dst, const void *src, size_t n) { (void)dst; (void)src; (void)n; g_og2_copies++; return g_og2_copy_ok; }
static int32_t raw_sceVideoOutSetFlipRate(int32_t h, int32_t r) { (void)h; (void)r; return 0; }
#define lg(...) stage_nop(__VA_ARGS__)
#define snprintf(b, s, ...) stage_nop(__VA_ARGS__)

static fg_config_t g_cfg = { 0 };
static int g_dm_hooks = 1;
static volatile int g_own_alloc = 0;
static uint32_t g_dbg_allocs = 0;
static uint32_t g_dbg_maps = 0;
static uint32_t g_dbg_alloc_fail = 0;
static uint32_t g_flips = 0;
static volatile uint32_t g_vo_submit_flips = 0;
static int g_gpu_state = 0;
static int g_mbuf_state = 0;
static void *g_gpu = NULL, *g_mon = NULL;
static int g_safe_never = 0, g_fg_off = 0;
static long g_low_sub2mb_end = 0;
static size_t g_gpu_sz = GPU_SZ_BASE;
static int g_work_garlic = 0;

static volatile uint32_t g_mem_hibernate_count = 0;
static inline void pyr_cache_invalidate(void) {}
static void *g_pre_gpu = NULL;
static void *g_pre_work = NULL;
static void *g_pre_mem = NULL;
static uint8_t *g_dump_mem = NULL;
static size_t g_pre_size = 0, g_pre_work_sz = 0;
static long g_pre_gpu_phys = 0, g_pre_work_phys = 0, g_pre_mem_phys = 0, g_dump_phys = 0;

static volatile uint32_t g_map_run_cnt = 0;
static long g_map_run_phys0 = 0, g_map_run_phys_last = 0;
static uintptr_t g_map_run_va0 = 0, g_map_run_va_last = 0;
static int g_map_run_prot = 0, g_map_run_flags = 0;

static void flush_map_run(void) { g_map_run_cnt = 0; }
static void api_ring_push(const char *fmt, ...) { (void)fmt; }
static void stage_nop(const char *fmt, ...) { (void)fmt; }
#define STAGE(...) stage_nop(__VA_ARGS__)
#define klog(...)  stage_nop(__VA_ARGS__)

// ---- Simulated OrbisOS DirectMemory & FlexibleMemory kernel ----
#define MAX_DM_BLOCKS 256
typedef struct {
    long start;
    size_t len;
    int type;
    int in_use;
} SimDmBlock;

#define MAX_FLEX_BLOCKS 256
typedef struct {
    uintptr_t va;
    size_t len;
    int prot;
    int flags;
    int in_use;
    int is_flex;
} SimFlexBlock;

static uint8_t g_backing_buf[0x400000];
static void *sim_memset(void *dst, int c, size_t n)
{
    uintptr_t d = (uintptr_t)dst;
    if (d >= 0x330000000000ULL && d < 0x340000000000ULL)
        return dst;
    return memset(dst, c, n);
}
#define memset sim_memset
static size_t g_sim_dm_total = 0x40000000u; // 1 GB default
static size_t g_sim_flex_avail = 0x10000000u;
static SimDmBlock g_sim_dm[MAX_DM_BLOCKS];
static SimFlexBlock g_sim_flex[MAX_FLEX_BLOCKS];
static int g_sim_force_misaligned_flex = 0;
static int g_sim_map_dm_calls = 0;
static int g_sim_map_flex_calls = 0;
static int g_sim_checked_release_dm_calls = 0;
static int g_sim_last_flex_flags = 0;
static uintptr_t g_sim_fake_va_cursor = 0x330000000000ULL;

static int g_sim_flex_q_zero_nowork = 0;   // 1: once g_pre_work is gone the next query reports 0 free (the game took it)
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *out)
{
    if (g_sim_flex_q_zero_nowork && !g_pre_work) { g_sim_flex_q_zero_nowork = 0; if (out) *out = 0; return 0; }
    if (out) *out = g_sim_flex_avail;
    return 0;
}

typedef struct {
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
} OrbisKernelVirtualQueryInfo;

static int g_in_crash = 0;
static OrbisKernelVirtualQueryInfo g_sim_vq_reply;
static int32_t g_sim_vq_ret = -1;
static int32_t raw_sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize)
{
    (void)addr; (void)flags; (void)infoSize;
    if (g_sim_vq_ret == 0 && info) *info = g_sim_vq_reply;
    return g_sim_vq_ret;
}
static int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *info, size_t infoSize)
{
    return raw_sceKernelVirtualQuery(addr, flags, info, infoSize);
}

static void sim_reset(size_t dm_total)
{
    memset(g_sim_dm, 0, sizeof(g_sim_dm));
    memset(g_sim_flex, 0, sizeof(g_sim_flex));
    g_sim_dm_total = dm_total;
    g_sim_flex_avail = 0x10000000u;
    g_sim_force_misaligned_flex = 0;
    g_sim_map_dm_calls = 0;
    g_sim_map_flex_calls = 0;
    g_sim_checked_release_dm_calls = 0;
    g_sim_last_flex_flags = 0;
    g_sim_fake_va_cursor = 0x330000000000ULL;

    g_cfg.shave_mode = 0;
    g_dm_hooks = 1;
    g_own_alloc = 0;
    g_dbg_allocs = 0;
    g_dbg_maps = 0;
    g_dbg_alloc_fail = 0;
    g_flips = 0;
    g_gpu_state = 0;
    g_mbuf_state = 0;
    g_gpu_sz = GPU_SZ_BASE;
    g_work_garlic = 0;
    g_pre_gpu = NULL;
    g_pre_work = NULL;
    g_pre_mem = NULL;
    g_dump_mem = NULL;
    g_pre_size = 0;
    g_pre_work_sz = 0;
    g_pre_gpu_phys = 0;
    g_pre_work_phys = 0;
    g_pre_mem_phys = 0;
    g_dump_phys = 0;
}

static size_t sim_dm_used_bytes(void)
{
    size_t used = 0;
    for (int i = 0; i < MAX_DM_BLOCKS; i++)
        if (g_sim_dm[i].in_use) used += g_sim_dm[i].len;
    return used;
}

static int sim_dm_overlaps(long s, long e)
{
    for (int i = 0; i < MAX_DM_BLOCKS; i++) {
        if (!g_sim_dm[i].in_use) continue;
        long bs = g_sim_dm[i].start;
        long be = bs + (long)g_sim_dm[i].len;
        if (s < be && e > bs) return 1;
    }
    return 0;
}

static int sim_dm_is_allocated_range(long s, size_t len)
{
    long req_end = s + (long)len;
    long cur = s;
    while (cur < req_end) {
        int found = 0;
        for (int i = 0; i < MAX_DM_BLOCKS; i++) {
            if (!g_sim_dm[i].in_use) continue;
            long bs = g_sim_dm[i].start;
            long be = bs + (long)g_sim_dm[i].len;
            if (cur >= bs && cur < be) {
                cur = be;
                found = 1;
                break;
            }
        }
        if (!found) return 0;
    }
    return 1;
}

static size_t sceKernelGetDirectMemorySize(void)
{
    return g_sim_dm_total;
}

static int32_t raw_sceKernelAvailableDirectMemorySize(off_t s, off_t e, size_t align, off_t *startOut, size_t *sizeOut)
{
    if (s < 0) s = 0;
    if ((size_t)e > g_sim_dm_total) e = (off_t)g_sim_dm_total;
    if (align == 0) align = 0x4000u;
    size_t best_len = 0;
    off_t best_start = 0;
    off_t cur = (s + (off_t)align - 1) & ~((off_t)align - 1);
    while (cur < e) {
        off_t limit = e;
        int blocked_at_cur = 0;
        for (int i = 0; i < MAX_DM_BLOCKS; i++) {
            if (!g_sim_dm[i].in_use) continue;
            off_t bs = g_sim_dm[i].start;
            off_t be = bs + (off_t)g_sim_dm[i].len;
            if (cur >= bs && cur < be) {
                cur = (be + (off_t)align - 1) & ~((off_t)align - 1);
                blocked_at_cur = 1;
                break;
            }
            if (bs > cur && bs < limit) limit = bs;
        }
        if (blocked_at_cur) continue;
        size_t span = (size_t)(limit - cur) & ~(align - 1u);
        if (span > best_len) {
            best_len = span;
            best_start = cur;
        }
        cur = (limit + (off_t)align - 1) & ~((off_t)align - 1);
    }
    if (startOut) *startOut = best_start;
    if (sizeOut) *sizeOut = best_len;
    return 0;
}

static int g_sim_alloc_fail = 0;   // > 0: the next raw allocations are refused (the kernel's own refusal)
static int32_t raw_sceKernelAllocateDirectMemory(long s, long e, size_t len, size_t align, int type, long *phys)
{
    if (g_sim_alloc_fail > 0) {
        g_sim_alloc_fail--;
        return (int32_t)0x80020023u;
    }
    if (s < 0) s = 0;
    if ((size_t)e > g_sim_dm_total) e = (long)g_sim_dm_total;
    if (align == 0) align = 0x4000u;
    if (len == 0 || e <= s || (size_t)(e - s) < len) return (int32_t)0x80020023u;

    long cur = (s + (long)align - 1L) & ~((long)align - 1L);
    while (cur + (long)len <= e) {
        if (!sim_dm_overlaps(cur, cur + (long)len)) {
            for (int i = 0; i < MAX_DM_BLOCKS; i++) {
                if (!g_sim_dm[i].in_use) {
                    g_sim_dm[i].in_use = 1;
                    g_sim_dm[i].start = cur;
                    g_sim_dm[i].len = len;
                    g_sim_dm[i].type = type;
                    if (phys) *phys = cur;
                    return 0;
                }
            }
        }
        cur += (long)align;
    }
    return (int32_t)0x80020023u;
}

static int32_t raw_sceKernelReleaseDirectMemory(long phys, size_t len)
{
    long rel_end = phys + (long)len;
    for (int i = 0; i < MAX_DM_BLOCKS; i++) {
        if (!g_sim_dm[i].in_use) continue;
        long bs = g_sim_dm[i].start;
        long be = bs + (long)g_sim_dm[i].len;
        if (phys == bs && rel_end == be) {
            g_sim_dm[i].in_use = 0;
            return 0;
        }
        if (phys == bs && rel_end < be) {
            g_sim_dm[i].start = rel_end;
            g_sim_dm[i].len = (size_t)(be - rel_end);
            return 0;
        }
        if (phys > bs && rel_end == be) {
            g_sim_dm[i].len = (size_t)(phys - bs);
            return 0;
        }
    }
    return -1;
}

#define VCFG_HAS_RAW_CHECKED_RELEASE_DM 1
static int32_t __attribute__((unused)) raw_sceKernelCheckedReleaseDirectMemory(long phys, size_t len)
{
    g_sim_checked_release_dm_calls++;
    return raw_sceKernelReleaseDirectMemory(phys, len);
}

static int32_t sceKernelUsleep(uint32_t usec)
{
    (void)usec;
    return 0;
}

static int32_t raw_sceKernelMapDirectMemory2(void **addr, size_t len, int type, int prot, int flags, long dmStart, size_t maxPageSize)
{
    (void)type;
    (void)maxPageSize;
    if (!sim_dm_is_allocated_range(dmStart, len))
        return (int32_t)0x80020016u;
    g_sim_map_dm_calls++;
    void *out_va = NULL;
    if (g_own_alloc && len <= sizeof(g_backing_buf) - 0x40000u) {   // the base is aligned up by up to 256 KB
        uintptr_t b = ((uintptr_t)g_backing_buf + 0x3FFFFu) & ~(uintptr_t)0x3FFFFu;
        out_va = (void *)b;
    } else if ((flags & 0x10) && addr && *addr != NULL) {
        out_va = *addr;
    } else {
        g_sim_fake_va_cursor = (g_sim_fake_va_cursor + 0x1FFFFFu) & ~(uintptr_t)0x1FFFFFu;
        out_va = (void *)g_sim_fake_va_cursor;
        g_sim_fake_va_cursor += len;
    }
    for (int i = 0; i < MAX_FLEX_BLOCKS; i++) {
        if (!g_sim_flex[i].in_use) {
            g_sim_flex[i].in_use = 1;
            g_sim_flex[i].va = (uintptr_t)out_va;
            g_sim_flex[i].len = len;
            g_sim_flex[i].prot = prot;
            g_sim_flex[i].flags = flags;
            break;
        }
    }
    if (addr) *addr = out_va;
    return 0;
}

// In Orbis libkernel.sprx, sceKernelMapDirectMemory and sceKernelMapNamedDirectMemory call sceKernelMapDirectMemory2!
static int32_t raw_sceKernelMapDirectMemory(void **addr, size_t len, int prot, int flags, long dmStart, size_t maxPageSize)
{
    return sceKernelMapDirectMemory2_hook(addr, len, -1, prot, flags, dmStart, maxPageSize);
}

static int32_t raw_sceKernelMapNamedDirectMemory(void **addr, size_t len, int prot, int flags, long dmStart, size_t maxPageSize, const char *name)
{
    (void)name;
    return raw_sceKernelMapDirectMemory(addr, len, prot, flags, dmStart, maxPageSize);
}

static int32_t sceKernelMapFlexibleMemory(void **addr, size_t len, int prot, int flags)
{
    if (!addr || !len) return -1;
    g_sim_map_flex_calls++;
    g_sim_last_flex_flags = flags;
    if (len > g_sim_flex_avail) return (int32_t)0x8002000cu;
    uintptr_t base = 0;
    if ((flags & 0x10) && *addr != NULL) {
        base = (uintptr_t)(*addr);
    } else if (g_own_alloc && len <= sizeof(g_backing_buf) - 0x100000u) {
        base = ((uintptr_t)g_backing_buf + 0xFFFFFu) & ~(uintptr_t)0xFFFFFu;
        if (g_sim_force_misaligned_flex) {
            base += 0x4000u; // 16KB aligned, NOT 64KB/256KB aligned
        }
    } else {
        uintptr_t mask = g_sim_force_misaligned_flex ? 0x3FFFu : 0xFFFFu;
        g_sim_fake_va_cursor = (g_sim_fake_va_cursor + mask) & ~mask;
        base = g_sim_fake_va_cursor;
        g_sim_fake_va_cursor += len;
    }
    for (int i = 0; i < MAX_FLEX_BLOCKS; i++) {
        if (!g_sim_flex[i].in_use) {
            g_sim_flex[i].in_use = 1;
            g_sim_flex[i].is_flex = 1;
            g_sim_flex[i].va = base;
            g_sim_flex[i].len = len;
            g_sim_flex[i].prot = prot;
            g_sim_flex[i].flags = flags;
            break;
        }
    }
    g_sim_flex_avail -= len;
    *addr = (void *)base;
    return 0;
}

static int32_t sceKernelMunmap(void *addr, size_t len)
{
    if (!addr) return -1;
    // Own maps share one backing address (g_backing_buf): a DirectMemory map and a flex map can both start there.
    // The record of the same length is the one unmapped; else the first at that address.
    int hit = -1;
    for (int i = 0; i < MAX_FLEX_BLOCKS && hit < 0; i++)
        if (g_sim_flex[i].in_use && g_sim_flex[i].va == (uintptr_t)addr && g_sim_flex[i].len == len) hit = i;
    for (int i = 0; i < MAX_FLEX_BLOCKS; i++) {
        if (hit >= 0 && i != hit) continue;
        if (g_sim_flex[i].in_use && g_sim_flex[i].va == (uintptr_t)addr) {
            if (g_sim_flex[i].is_flex) g_sim_flex_avail += g_sim_flex[i].len;
            g_sim_flex[i].in_use = 0;
            g_sim_flex[i].is_flex = 0;
            return 0;
        }
    }
    return 0;
}

static int32_t raw_sceVideoOutOpen(int32_t u, int32_t bus, int32_t idx, const void *p) { (void)u; (void)bus; (void)idx; (void)p; return 1; }
static int32_t raw_sceVideoOutClose(int32_t h) { (void)h; return 0; }

#define HOOK_CONTINUE(sym, fn_t, ...) raw_##sym(__VA_ARGS__)

int32_t sceKernelAvailableDirectMemorySize_hook(off_t s, off_t e, size_t align, off_t *startOut, size_t *sizeOut);
int32_t sceKernelAllocateDirectMemory_hook(long s, long e, size_t len, size_t align, int type, long *phys);
int32_t sceKernelReleaseDirectMemory_hook(off_t start, size_t len);
__attribute__((weak)) int32_t sceKernelCheckedReleaseDirectMemory_hook(off_t start, size_t len) { (void)start; (void)len; return -1; }
int32_t sceKernelMapDirectMemory_hook(void **addr, size_t len, int prot, int flags, long dmStart, size_t maxPageSize);
int32_t sceKernelMapNamedDirectMemory_hook(void **addr, size_t len, int prot, int flags, long dmStart, size_t maxPageSize, const char *name);

#define sceKernelAvailableDirectMemorySize sceKernelAvailableDirectMemorySize_hook
#define sceKernelAllocateDirectMemory      sceKernelAllocateDirectMemory_hook
#define sceKernelReleaseDirectMemory       sceKernelReleaseDirectMemory_hook
#define sceKernelMapDirectMemory           sceKernelMapDirectMemory_hook
#define sceKernelMapNamedDirectMemory      sceKernelMapNamedDirectMemory_hook
#define sceVideoOutOpen                    raw_sceVideoOutOpen
#define sceVideoOutClose                   raw_sceVideoOutClose
"""

TESTS_MAIN_C = r"""
static void reset_shave_state(void)
{
    memset(g_shaves, 0, sizeof(g_shaves));
    g_shave_n = 0;
    g_shave_phys = 0;
    g_shave_real_len = 0;
    g_shave_orig_len = 0;
    g_shave_type = 0;
    g_shave_tail_mapped = 0;
    g_shave_end = 0;
    g_mem_tight = 0;
    g_mem_hibernating = 0;
    g_hibernated_at_flip = 0;
    g_hibernated_work_sz = 0;
    g_hibernated_releases_base = 0;
    g_done = NULL;
    g_last_seq = 0;
    g_work = NULL;
    g_shave_last_probe_s = -1;
    g_shave_last_probe_e = -1;
    g_shave_last_probe_len = 0;
    g_flex_vmap_n = 0;
    memset(g_flex_gpu_slots, 0, sizeof(g_flex_gpu_slots));
    g_c10249_tail_pending = 0;
    g_c10249_first_reg_done = 0;
    g_af_main_t0_len = 0;
    g_af_t3_arenas = 0;
    g_af_preshave_len = 0;
}

static void setup_early_buffers_top_first(void)
{
    size_t dm_sz = sceKernelGetDirectMemorySize();
    long phys = 0; void *addr = NULL;
    g_own_alloc++;
    int r = sceKernelAllocateDirectMemory((long)(dm_sz - 0x2000000u), (long)dm_sz, 0x2000000u, 0x200000u, 3, &phys);
    ASSERT(r == 0);
    r = sceKernelMapDirectMemory(&addr, 0x2000000u, 0x33, 0, phys, 0x200000u);
    ASSERT(r == 0 && addr != NULL);
    g_own_alloc--;
    g_pre_mem = addr;
    g_pre_size = 0x2000000u;
    g_pre_mem_phys = phys;

    g_gpu_sz = GPU_SZ_BASE;
    g_pre_gpu = alloc_dm_range(g_pre_mem_phys - 0x200000L, g_pre_mem_phys, g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
    ASSERT(g_pre_gpu != NULL);
    g_pre_work = alloc_work_early(WORK_SZ_8, 3);
    ASSERT(g_pre_work != NULL);
    g_work_garlic = (g_pre_work_phys >= 0);
}

static void test_flex_gpu_fallback_and_alignment(void)
{
    sim_reset(0x40000000u);
    reset_shave_state();

    long game_phys = 0;
    g_own_alloc = 1;
    int r = raw_sceKernelAllocateDirectMemory(0, 0x40000000L, 0x40000000u, 0x200000u, 3, &game_phys);
    g_own_alloc = 0;
    ASSERT(r == 0);
    ASSERT(dm_avail(0x4000u) == 0);

    g_sim_force_misaligned_flex = 1;

    g_gpu_sz = GPU_SZ;
    g_pre_gpu = alloc_dm_range(0, (long)sceKernelGetDirectMemorySize(), g_gpu_sz, g_gpu_sz, 0, &g_pre_gpu_phys);
    ASSERT(g_pre_gpu != NULL);
    ASSERT(g_pre_gpu_phys == -1L);
    uintptr_t gpu_va = (uintptr_t)g_pre_gpu;
    ASSERT((gpu_va & (g_gpu_sz - 1u)) == 0);
    ASSERT((gpu_va & 0xFFu) == 0);
    ASSERT((gpu_va & 0x1Fu) == 0);
    ASSERT((gpu_va & 0x7u) == 0);
    ASSERT((gpu_va >> 48) == 0);

    g_pre_work = alloc_work_early(WORK_SZ_8, 3);
    ASSERT(g_pre_work != NULL);
    ASSERT(g_pre_work_phys == -1L);
    ASSERT(g_pre_work_sz == WORK_SZ_8);
    uintptr_t work_va = (uintptr_t)g_pre_work;
    ASSERT((work_va & 0xFFFFu) == 0);
    ASSERT((work_va >> 48) == 0);

    ASSERT(sim_dm_used_bytes() == 0x40000000u);

    release_early_gpu();
    release_early_work();
    ASSERT(g_pre_gpu == NULL && g_pre_work == NULL);

    void *gv_mem = alloc_gv_dm(0x10000u, 0x10000u, 0);
    ASSERT(gv_mem != NULL);
}

static void test_top_packing_and_shrink_retry(void)
{
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();

    ASSERT(g_pre_mem_phys == 0x3E000000L);
    ASSERT(g_pre_gpu_phys == 0x3DE00000L);
    ASSERT(g_pre_work_phys == 0x3DE00000L + (long)GPU_SZ_BASE);
    off_t av_start = -1;
    size_t av_sz = dm_avail_range(0, 0x40000000L, 0x200000u, &av_start);
    ASSERT(av_start == 0);
    ASSERT(av_sz == 0x3DE00000u);

    long p1 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x20000000u, 0x200000u, 3, &p1) == 0);
    ASSERT(p1 == 0);

    long p2 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1F400000u, 0x200000u, 3, &p2) == 0);
    ASSERT(g_pre_mem != NULL);
    ASSERT(g_pre_size == 0x800000u);
    ASSERT(g_shave_n == 0);
    ASSERT(g_pre_gpu == NULL && g_pre_work == NULL);
}

static void test_multi_arena_shave_and_post_reserve(void)
{
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();

    long p1 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x10400000u, 0x200000u, 3, &p1) == 0);

    long p2 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x2F800000u, 0x200000u, 3, &p2) == 0);
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
    ASSERT(g_shave_n == 1);
    ASSERT(g_shaves[0].real_len == 0x2F000000u);
    ASSERT(g_shaves[0].orig_len == 0x2F800000u);

    long p3 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x400000u, 0x200000u, 3, &p3) == 0);
    ASSERT(p3 == g_shaves[0].phys + (long)g_shaves[0].real_len);

    void *va_arena4 = NULL;
    ASSERT(sceKernelMapDirectMemory(&va_arena4, 0x2F800000u, 0x33, 0, p2, 0x200000u) == 0);
    ASSERT(va_arena4 != NULL && g_shave_tail_mapped == 1);

    int dm_maps_before = g_sim_map_dm_calls;
    void *va_alloc5 = NULL;
    ASSERT(sceKernelMapDirectMemory(&va_alloc5, 0x400000u, 0x33, 0, p3, 0x200000u) == 0);
    ASSERT(va_alloc5 != NULL);
    ASSERT(g_sim_map_dm_calls == dm_maps_before + 1);

    // CUSA10249 exact 5-allocation pattern (4 arenas leaving only 2 MB unshaved + post-RegisterBuffers 6 MB Alloc 5):
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();

    long a1 = 0, a2 = 0, a3 = 0, a4 = 0, a5 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x8000000u, 0x200000u, 3, &a1) == 0);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x4000000u, 0x200000u, 0, &a2) == 0);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x4600000u, 0x200000u, 3, &a3) == 0);
    // Remaining before g_pre_mem (after shrinking 32 MB -> 8 MB) is 0x2F200000.
    // Arena 4 (0x2F000000, type=3 GPU Garlic) fits 100% in real DirectMemory unshaved, leaving 0x200000 (2 MB) for Alloc 5:
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x2F000000u, 0x200000u, 3, &a4) == 0);
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
    ASSERT(g_shave_n == 0);

    // RegisterBuffers runs before Alloc 5 in CUSA10249 (setting g_mbuf_state = 1), and Alloc 5 (0x600000, type=0 CPU)
    // takes the remaining 2 MB of real DirectMemory + 4 MB FlexibleMemory tail:
    g_mbuf_state = 1;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x600000u, 0x200000u, 0, &a5) == 0);
    ASSERT(g_shave_n == 1);
    ASSERT(g_shaves[0].real_len == 0x200000u);
    ASSERT(g_shaves[0].orig_len == 0x600000u);
    void *va_a5 = NULL;
    ASSERT(sceKernelMapDirectMemory(&va_a5, 0x600000u, 0x2, 0, a5, 0x200000u) == 0);
    ASSERT(va_a5 != NULL);
}

static void test_sequential_chunks_and_slice_maps(void)
{
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();

    long chunk_phys[16];
    for (int i = 0; i < 16; i++) {
        int r = sceKernelAllocateDirectMemory(0, 0x40000000L, 0x4000000u, 0x10000u, 3, &chunk_phys[i]);
        ASSERT(r == 0);
    }
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
    ASSERT(g_shave_n == 1);
    ASSERT(g_shaves[0].real_len == 0x3800000u);
    ASSERT(g_shaves[0].orig_len == 0x4000000u);

    int dm_maps_0 = g_sim_map_dm_calls;
    int flex_maps_0 = g_sim_map_flex_calls;
    for (size_t off = 0; off < 0x4000000u; off += 0x100000u) {
        void *slice_va = NULL;
        int mr = sceKernelMapDirectMemory(&slice_va, 0x100000u, 0x33, 0, chunk_phys[15] + (long)off, 0x100000u);
        ASSERT(mr == 0 && slice_va != NULL);
    }
    ASSERT(g_sim_map_dm_calls - dm_maps_0 == 56);
    ASSERT(g_sim_map_flex_calls - flex_maps_0 == 8);

    sim_reset(0x10000000u);
    reset_shave_state();
    setup_early_buffers_top_first();

    int ok_count = 0;
    long p8 = 0;
    while (sceKernelAllocateDirectMemory(0, 0x10000000L, 0x800000u, 0x200000u, 3, &p8) == 0) {
        void *va8 = NULL;
        ASSERT(sceKernelMapDirectMemory(&va8, 0x800000u, 0x33, 0, p8, 0x200000u) == 0);
        ok_count++;
        ASSERT(ok_count <= 32);
    }
    ASSERT(ok_count == 32);
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
}

static void test_range_constrained_relocation(void)
{
    // 1. Full overlap of g_pre_mem relocates 8 MB below avoid_s:
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();

    long top_phys = 0;
    int r = sceKernelAllocateDirectMemory(0x3C000000L, 0x40000000L, 0x4000000u, 0x200000u, 3, &top_phys);
    ASSERT(r == 0);
    ASSERT(top_phys == 0x3C000000L);
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
    ASSERT(g_pre_mem_phys + (long)g_pre_size <= 0x3C000000L);
    ASSERT(g_shave_n == 0);

    // 2. Partial top-tail overlap (CUSA08809/CUSA08034 requesting top 0x220000 in 0x3FDE0000..0x40000000):
    //    trims only the overlapping 8 MB tail in-place (32 MB -> 24 MB) without moving g_pre_mem or releasing g_pre_work/gpu!
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    void *orig_va = g_pre_mem;
    long orig_phys = g_pre_mem_phys;
    long tail_phys = 0;
    r = sceKernelAllocateDirectMemory(0x3FDE0000L, 0x40000000L, 0x220000u, 0x20000u, 3, &tail_phys);
    ASSERT(r == 0 && tail_phys == 0x3FDE0000L);
    ASSERT(g_pre_mem == orig_va && g_pre_mem_phys == orig_phys);
    ASSERT(g_pre_size == 0x1800000u);
    ASSERT(g_pre_work != NULL && g_pre_gpu != NULL);
}

static void test_avail_hook_and_late_alloc_mode2(void)
{
    sim_reset(0x40000000u);
    reset_shave_state();
    g_cfg.shave_mode = 2;

    off_t av_start = 0;
    size_t av_sz = 0;
    ASSERT(sceKernelAvailableDirectMemorySize(0, 0x40000000L, 0x200000u, &av_start, &av_sz) == 0);
    ASSERT(av_sz == 0x3F800000u);
    ASSERT(g_mem_tight == 1);

    long p = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, av_sz, 0x200000u, 3, &p) == 0);
    ASSERT(dm_avail(0x200000u) == 0x800000u);

    sim_reset(0x40000000u);
    reset_shave_state();
    g_cfg.shave_mode = 2;

    long c0 = 0, c1 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x20000000u, 0x200000u, 3, &c0) == 0);
    ASSERT(g_pre_mem == NULL);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x20000000u, 0x200000u, 3, &c1) == 0);
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
    ASSERT(g_shave_n == 1 && g_shaves[0].real_len == 0x1F800000u);

    // Post-RegisterBuffers large allocation (e.g. CUSA17226 len=0xcc80000 when g_mbuf_state==1 and 32MB g_pre_mem is registered)
    sim_reset(0x20000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    g_mbuf_state = 1;
    long pre_arena = 0, post_reg = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x12B80000u, 0x80000u, 3, &pre_arena) == 0);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0xCC80000u, 0x80000u, 3, &post_reg) == 0);
    ASSERT(g_shave_n == 1 && g_shaves[0].orig_len == 0xCC80000u && g_shaves[0].real_len == 0xB480000u);
    void *va_post = NULL;
    ASSERT(sceKernelMapDirectMemory(&va_post, 0xCC80000u, 0x33, 0, post_reg, 0x80000u) == 0 && va_post != NULL);

    // CUSA08809 exact fixed-range allocation under shave_mode=2 (1a1451cc2b):
    // When the game requests an exact fixed range [s=0x40100000, e=0x1275e0000) where e - s == len (0xe74e0000),
    // claim_late_pre_mem_8mb must NOT steal 8 MB inside [s, e) and starve the fixed-range allocation!
    sim_reset(0x128000000ULL);
    reset_shave_state();
    g_cfg.shave_mode = 2;
    long p08_0 = 0, p08_1 = 0, p08_2 = 0, p08_3 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x128000000L, 0x20000u, 0x10000u, 0, &p08_0) == 0);
    ASSERT(sceKernelAllocateDirectMemory(0x127de0000L, 0x128000000L, 0x220000u, 0x20000u, 3, &p08_1) == 0);
    ASSERT(sceKernelAllocateDirectMemory(0x100000L, 0x40100000L, 0x40000000u, 0x100000u, 3, &p08_2) == 0);
    ASSERT(sceKernelAllocateDirectMemory(0x40100000L, 0x1275e0000L, 0xe74e0000u, 0x10000u, 3, &p08_3) == 0);
    ASSERT(p08_3 == 0x40100000L);
}

static void test_runtime_streaming_and_batchmap_guards(void)
{
    // 1. alloc_gv_dm consumes 0 bytes of DirectMemory even when DirectMemory is 100% free:
    sim_reset(0x40000000u);
    reset_shave_state();
    void *gv = alloc_gv_dm(0x100000u, 0x10000u, 0);
    ASSERT(gv != NULL);
    ASSERT(sim_dm_used_bytes() == 0);

    // 2. Runtime streaming (g_flips > 0) synthetic flex-backed chunk (CUSA32946 / CUSA10237 / CUSA10123):
    sim_reset(0x20000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    g_mbuf_state = 1;
    g_flips = 380;
    long main_arena = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x1E000000u, 0x200000u, 3, &main_arena) == 0);
    ASSERT(dm_avail(0x4000u) == 0);
    long stream_phys = 0;
    void *stream_va = NULL;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x1000000u, 0x10000u, 0, &stream_phys) == 0);
    ASSERT(sceKernelMapDirectMemory(&stream_va, 0x1000000u, 0x32, 0x10, stream_phys, 0x10000u) == 0);
    ASSERT(stream_va != NULL);
    // the made-up address is above the pool: never one the kernel gave or will give the game (review 2026-11-18, A1:
    // CUSA04437's real 2 MiB block and the synthetic 8 MiB shared 0x11e000000)
    // ... or, as here, wholly inside the display block the plugin holds (the kernel cannot give that to the game)
    ASSERT(g_shave_n >= 1 && g_shaves[g_shave_n - 1].real_len == 0 && g_shaves[g_shave_n - 1].phys == stream_phys);
    ASSERT(stream_phys >= 0x20000000L ||
           (g_pre_mem && stream_phys >= g_pre_mem_phys && stream_phys + 0x1000000L <= g_pre_mem_phys + (long)g_pre_size));
    // a second synthetic chunk does not overlap the first, and one that no longer fits the held block leaves the pool
    long stream_phys2 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x400000u, 0x10000u, 0, &stream_phys2) == 0);
    ASSERT(stream_phys2 >= stream_phys + 0x1000000L || stream_phys2 + 0x400000L <= stream_phys);
    ASSERT(stream_phys2 >= 0x20000000L ||
           (g_pre_mem && stream_phys2 >= g_pre_mem_phys && stream_phys2 + 0x400000L <= g_pre_mem_phys + (long)g_pre_size));
    // further chunks until the held block is used up: the first one that does not fit it must leave the pool
    int syn_above = (stream_phys >= 0x20000000L) + (stream_phys2 >= 0x20000000L), syn_more = 0;
    for (int k = 0; k < 12; k++) {
        long pk = 0;
        if (sceKernelAllocateDirectMemory(0, 0x20000000L, 0x400000u, 0x10000u, 0, &pk) != 0) break;
        syn_more++;
        ASSERT(pk >= 0x20000000L ||
               (g_pre_mem && pk >= g_pre_mem_phys && pk + 0x400000L <= g_pre_mem_phys + (long)g_pre_size));
        if (pk >= 0x20000000L) syn_above++;
    }
    printf("  synthetic chunks: %d more, %d above the pool (display block 0x%zx)\n", syn_more, syn_above, g_pre_size);
    ASSERT(syn_above == syn_more + 2);   // second review, A1: EVERY synthetic address is above the pool, the held block gives none
    // the address itself is aligned as asked (4 MiB request on a pool whose top is only 2 MiB aligned)
    {
        long pal = 0;
        if (sceKernelAllocateDirectMemory(0, 0x20000000L, 0x400000u, 0x400000u, 0, &pal) == 0)
            ASSERT(pal >= 0x20000000L && (pal & 0x3FFFFFL) == 0);
    }

    // 3. Non-2MB-aligned giant BatchMap bundle in shave_mode=2 (CUSA28561 pattern):
    sim_reset(0x40000000u);
    reset_shave_state();
    g_cfg.shave_mode = 2;
    long b0 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x10000000u, 0x200000u, 3, &b0) == 0);
    long bundle = 0;
    // Request 0x2F8F0000 (not 2MB-aligned, leaves < 8 MB): claims 8 MB g_pre_mem and refuses un-shavable bundle so
    // the game's binary splitter can allocate 2MB-aligned chunks cleanly around g_pre_mem.
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x2F8F0000u, 0x10000u, 3, &bundle) != 0);
    ASSERT(g_pre_mem != NULL && g_pre_size == 0x800000u);
    ASSERT(g_shave_n == 0);

    // 4. CUSA07820 pattern: when 0 bytes of DirectMemory remain and only 2 MB of FlexibleMemory remains,
    //    a 4 MB synthetic tail-only probe fails immediately with 0x80020023 (so caller falls back to 2 MB
    //    without looping 192 MapDirectMemory calls), and mapping a fixed-VA synthetic chunk uses 0x90
    //    (MAP_FIXED | MAP_NO_OVERWRITE) so libc.prx is never unmapped:
    sim_reset(0x20000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    g_mbuf_state = 1;
    long fill_arena = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x1E000000u, 0x200000u, 3, &fill_arena) == 0);
    ASSERT(dm_avail(0x4000u) == 0);
    g_sim_flex_avail = 0x200000u;
    long probe4m = 0, fallback2m = 0;
    ASSERT(sceKernelAllocateDirectMemory(0x1E000000L, 0x20000000L, 0x400000u, 0x200000u, 3, &probe4m) == (int32_t)0x80020023u);
    ASSERT(sceKernelAllocateDirectMemory(0x1E000000L, 0x20000000L, 0x200000u, 0x200000u, 3, &fallback2m) == 0);
    void *fixed_va = (void *)0x40000000ULL;
    ASSERT(sceKernelMapDirectMemory(&fixed_va, 0x200000u, 0x33, 0x90, fallback2m, 0x200000u) == 0);
    ASSERT(fixed_va == (void *)0x40000000ULL);
    ASSERT((g_sim_last_flex_flags & 0x90) == 0x90);
    ASSERT(on_sub() == 0);

    // 6. CUSA01967 scatter-gather power-of-two sub-1MB page allocator (0x80000 -> 0x40000 -> 0x20000 -> 0x10000 -> 0x8000 -> 0x4000):
    //    When a small 0x10000 hole remains in DirectMemory and no large arena shave exists, sub-1MB probes larger than 0x10000
    //    must step down naturally to claim the real 0x10000 DirectMemory hole without straddle-shaving, and once 0 bytes of
    //    DirectMemory remain, subsequent 0x4000 page allocations succeed via pure synthetic FlexibleMemory chunks:
    sim_reset(0x20000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    g_mbuf_state = 1;
    g_sim_flex_avail = 0x20000000u;
    long fill_sg = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x1DFF0000u, 0x10000u, 3, &fill_sg) == 0);
    ASSERT(dm_avail(0x4000u) == 0x10000u);
    long sg_p = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x80000u, 0x4000u, 3, &sg_p) == (int32_t)0x80020023u);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x40000u, 0x4000u, 3, &sg_p) == (int32_t)0x80020023u);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x20000u, 0x4000u, 3, &sg_p) == (int32_t)0x80020023u);
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x10000u, 0x4000u, 3, &sg_p) == 0);
    ASSERT(g_shave_n == 0);
    ASSERT(dm_avail(0x4000u) == 0);
    // Now DirectMemory is 0 bytes free; next 0x4000 page request is backed by synthetic FlexibleMemory:
    long sg_syn = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x20000000L, 0x4000u, 0x4000u, 3, &sg_syn) == 0);
    ASSERT(g_shave_n == 1 && g_shaves[0].real_len == 0 && g_shaves[0].orig_len == 0x4000u);
    ASSERT(on_sub() == 0);

    // 7. CUSA13323 / CUSA11456 contiguous-only map_shaved_flex_tail & shave_game_alloc flex_av pre-check:
    //    When free FlexibleMemory (g_sim_flex_avail) is smaller than the shaved tail, map_shaved_flex_tail MUST NOT
    //    create a partial sentinel mapping with an unmapped middle hole (rf=1), and shave_game_alloc MUST NOT shave
    //    more than g_sim_flex_avail (falling through to Step 5 Memory Valve instead of leaving an unmapped hole):
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    shrink_early_mem_to(0x800000u);
    g_mbuf_state = 0;
    long pre_13323 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x3BA00000u, 0x200000u, 3, &pre_13323) == 0);
    // 0x40000000 - 0x3BA00000 - 0x800000 (g_pre_mem) = 0x3E00000 (62 MB free outside g_pre_mem).
    // Game requests 0x4000000 (64 MB), which would shave 0x200000 (2 MB) if flex had >= 2 MB.
    // Set g_sim_flex_avail = 0x100000 (1 MB < 2 MB shaved tail):
    g_sim_flex_avail = 0x100000u;
    long p_13323 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x4000000u, 0x200000u, 3, &p_13323) == 0);
    // Because flex_av (1 MB) < need_tail (2 MB), shave_game_alloc must refuse to shave and Step 5 Memory Valve
    // must release g_pre_mem so the full 64 MB is allocated contiguously in DirectMemory (g_shave_n == 0)!
    ASSERT(g_shave_n == 0 && g_pre_mem == NULL);
    void *va_13323 = NULL;
    ASSERT(sceKernelMapDirectMemory(&va_13323, 0x4000000u, 0x33, 0, p_13323, 0x200000u) == 0 && va_13323 != NULL);

    // 8. alloc_pbuf_history min_flex_reserve headroom check (CUSA13323 / CUSA18740 / CUSA33151 / CUSA00341 / CUSA03041):
    //    When flex_av = 5 MB (0x500000, CUSA33151 / CUSA13323), allocating half_sz (0x440000 = 4.25 MB) would leave only 768 KB of
    //    FlexibleMemory and starve the game/driver; alloc_pbuf_history must return NULL!
    sim_reset(0x40000000u);
    reset_shave_state();
    g_cfg.shave_mode = 0;
    g_sim_flex_avail = 0x500000u;
    ASSERT(alloc_pbuf_history(0x7F8000u) == NULL);
    ASSERT(g_pbuf == NULL);
    // Exact boundary - 1 page (0x800000 - 0x4000 = 0x7FC000): flex_av < half_sz (0x440000) + min_flex_reserve (0x3C0000) -> NULL!
    g_sim_flex_avail = 0x800000u - 0x4000u;
    ASSERT(alloc_pbuf_history(0x7F8000u) == NULL);
    ASSERT(g_pbuf == NULL);
    // Exact boundary (flex_av = 0x800000 = 8.0 MB = 4.25 MB + 3.75 MB, CUSA00341 f:121): strict `<` passes (>=), allocates half_sz (0x440000):
    g_sim_flex_avail = 0x800000u;
    ASSERT(alloc_pbuf_history(0x7F8000u) != NULL && g_pbuf_sz == 0x440000u && g_pbuf_ycocg == 1);
    release_pbuf();
    // CUSA33151 Call 2 (flex_av = 0x900000 = 9.0 MB): 8 MB <= 9 MB <= 12 MB -> allocates half_sz (0x440000, RGB565):
    g_sim_flex_avail = 0x900000u;
    ASSERT(alloc_pbuf_history(0x7F8000u) != NULL && g_pbuf_sz == 0x440000u && g_pbuf_ycocg == 1);
    release_pbuf();
    // CUSA10249 (472b1bc8fb, flex_av = 0xE00000 = 14.0 MB) and CUSA00341 Call 1 (0x1100000 = 17.0 MB): < 24 MB -> allocates half_sz (0x440000, RGB565):
    g_sim_flex_avail = 0xE00000u;
    ASSERT(alloc_pbuf_history(0x7F0000u) != NULL && g_pbuf_sz == 0x440000u && g_pbuf_ycocg == 1);
    release_pbuf();
    g_sim_flex_avail = 0x1100000u;
    ASSERT(alloc_pbuf_history(0x7F0000u) != NULL && g_pbuf_sz == 0x440000u && g_pbuf_ycocg == 1);
    release_pbuf();
    // >= 24 MB (0x1800000) in 1080p -> allocates full_sz (0x7F0000, 32-bit):
    g_sim_flex_avail = 0x1800000u;
    ASSERT(alloc_pbuf_history(0x7F0000u) != NULL && g_pbuf_sz == 0x7F0000u && g_pbuf_ycocg == 0);
    release_pbuf();
    // 4K (3840x2160, surf_sz = 0x1FE0000 = 31.875 MB, half_sz = 0x1020000 = 16.125 MB, reserve = 0x800000):
    // When flex_av = 0x2000000 (32 MB, CUSA03041 f7670bbd50 / CUSA08519 05f48e9f0b / CUSA09175 4f8fe31922) or 0x2500000 (37 MB, CUSA08519 fa2a9f81fa),
    // alloc_pbuf_history MUST select half_sz = 0x1020000 (16.125 MB, leaving 15.875..20.875 MB) instead of full_sz = 0x1FE0000 (which leaves 128 KB -> SIGBUS):
    const char *t03041 = "CUSA03041";
    for (int i = 0; i < 10; i++) g_title_id[i] = t03041[i];
    g_sim_flex_avail = 0x2000000u;
    ASSERT(alloc_pbuf_history(0x1FE0000u) != NULL && g_pbuf_sz == 0x1020000u && g_pbuf_ycocg == 1);
    ASSERT(g_sim_flex_avail == 0xFE0000u);
    release_pbuf();
    g_sim_flex_avail = 0x2500000u;
    ASSERT(alloc_pbuf_history(0x1FE0000u) != NULL && g_pbuf_sz == 0x1020000u && g_pbuf_ycocg == 1);
    ASSERT(g_sim_flex_avail == 0x14E0000u);
    release_pbuf();
    // 4K below half_sz + reserve (0x1020000 + 0x800000 = 0x1820000): flex_av = 0x1800000 (24 MB) -> skip (NULL):
    g_sim_flex_avail = 0x1800000u;
    ASSERT(alloc_pbuf_history(0x1FE0000u) == NULL && g_pbuf == NULL);
    const char *t13323_8 = "CUSA13323";
    for (int i = 0; i < 10; i++) g_title_id[i] = t13323_8[i];
    // CUSA13323 (23c9c334dc) / CUSA11456 (0c84be5483) boot sequence:
    // At t=2.62s (RegisterBuffers num=2), flex_av = 0x2C00000 (44 MB) allocates g_pbuf = 0x800000 (8 MB).
    // By t=4.61s (AllocateDirectMemory len=0x4000000, need_tail=0x800000), the game has consumed Flex down to 0x500000 (5 MB).
    // shave_game_alloc MUST reclaim g_pbuf (8 MB -> flex_av becomes 13 MB >= 8 MB) so shave #1 succeeds and g_pre_mem (8 MB) is preserved!
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    shrink_early_mem_to(0x800000u);
    g_mbuf_state = 1;
    g_sim_flex_avail = 0x2C00000u;
    ASSERT(alloc_pbuf_history(0x800000u) != NULL && g_pbuf_sz == 0x800000u);
    // Simulate game consuming 31 MB of FlexibleMemory between t=2.62s and t=4.61s (leaving 5 MB free in kernel):
    g_sim_flex_avail = 0x500000u;
    long pre_23c = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x3C000000u, 0x200000u, 3, &pre_23c) == 0);
    // 0x40000000 - 0x3C000000 - 0x800000 (g_pre_mem) = 0x3800000 (56 MB free outside g_pre_mem).
    // Game requests 0x4000000 (64 MB -> need_tail = 8 MB):
    long p_23c = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x4000000u, 0x200000u, 3, &p_23c) == 0);
    ASSERT(g_shave_n == 1 && g_pre_mem != NULL && g_pbuf == NULL);
    void *va_23c = NULL;
    ASSERT(sceKernelMapDirectMemory(&va_23c, 0x4000000u, 0x33, 0, p_23c, 0x200000u) == 0 && va_23c != NULL);
    ASSERT(g_sim_flex_avail == 0x500000u);
    // Subsequent alloc_pbuf_history at f:120 with flex_av = 5 MB (< 8 MB) skips pbuf:
    ASSERT(alloc_pbuf_history(0x800000u) == NULL && g_pbuf == NULL);
    // Under shave_mode=2, min_flex_reserve is 8 MB (0x800000), so flex_av = 8 MB refuses pbuf to preserve full headroom:
    g_cfg.shave_mode = 2;
    g_sim_flex_avail = 0x800000u;
    ASSERT(alloc_pbuf_history(0x800000u) == NULL);
    g_cfg.shave_mode = 0;
    g_sim_flex_avail = 0x10000000u;

    // 9. CUSA13323 (38c675bb1d) safe_try_activate NO WORK MEM gate at frame 120:
    //    When g_pre_mem (8 MB) was claimed in shave_mode=2, and at f:120 dm_avail(0x10000) == 0x1D0000 (1.81 MB >= WORK_SZ_8 = 0x190000)
    //    while safe_flex_av == 0x400000 (4 MB), safe_try_activate MUST NOT refuse with "NO WORK MEM", and must allocate
    //    g_pre_gpu (0x20000) + g_pre_work (0x190000) from the 0x1D0000 DirectMemory hole and activate FG!
    sim_reset(0x40000000u);
    reset_shave_state();
    g_cfg.shave_mode = 2;
    g_safe_done = 0;
    g_safe_active = 0;
    g_last_safe_refuse[0] = 0;
    g_bw = 1920; g_bh = 1080; g_pitch = 1920;
    g_fmt_supported = 1; g_ngame = 2; g_game_idx_hi = 6;
    memset(g_buf, 0, sizeof(g_buf));
    g_buf[0] = 0x100000000ULL;
    g_buf[1] = 0x100800000ULL;
    // Allocate 8 MB g_pre_mem at top [0x3F800000, 0x40000000), and occupy [0x1D0000, 0x3F800000) so dm_avail(0x10000) == 0x1D0000:
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0x3F800000L, 0x40000000L, 0x800000u, 0x200000u, 3, &g_pre_mem_phys) == 0);
    ASSERT(raw_sceKernelMapDirectMemory(&g_pre_mem, 0x800000u, 0x33, 0, g_pre_mem_phys, 0x200000u) == 0);
    g_pre_size = 0x800000u;
    long fill_38c = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0x1D0000L, 0x3F800000L, 0x3F630000u, 0x10000u, 3, &fill_38c) == 0);
    g_own_alloc--;
    ASSERT(dm_avail(0x10000u) == 0x1D0000u);
    g_sim_flex_avail = 0x400000u;
    safe_try_activate(1u);
    ASSERT(g_safe_active == 1 && g_mbuf_state == 1 && g_pre_work != NULL && g_pre_gpu != NULL && g_pbuf == NULL);
    g_cfg.shave_mode = 0;
    g_sim_flex_avail = 0x10000000u;

    // 9b. CUSA17722 base PS4 (server report 20261212_100359): the memory valve gave the boot work + gpu blocks to the
    //     game (step 1, yield_early_dm_in_range). At frame 120 DirectMemory had 0x110000 free (< WORK_SZ_8 = 0x190000)
    //     and FlexibleMemory 0x200000 (< WORK_SZ_8 + 8 MB): classic refused with NO WORK MEM. After the valve has
    //     yielded the work block, the work block comes from FlexibleMemory (0x70000 left) and FG turns on. Without the
    //     valve the gate is unchanged (NO WORK MEM). The overlay then takes no FlexibleMemory (test_cvosd 1e2).
    // valve, canvas, DirectMemory free, FlexibleMemory free, misaligned FlexibleMemory maps -> expected FG on:
    //   the gate needs WORK_SZ_8 + 0x48000: the work map's alignment retry (0x19C000) plus a gpu block that falls back
    //   to FlexibleMemory and retries too (0x3C000). Canvas mode (the canvas pool is g_pre_work) never takes this path.
    static const struct {
        int valve, canvas; size_t dm_free, flex; int misal, on; size_t flex_left; const char *refuse;
    } c9b[] = {
        {0, 0, 0x110000u, 0x200000u, 0, 0, 0x200000u, "NO WORK MEM"},   // no valve: NO WORK MEM as before
        {1, 0, 0x110000u, 0x200000u, 0, 1, 0x70000u, ""},    // CUSA17722: gpu block in DirectMemory, work from flex
        {1, 0, 0x110000u, 0x1D8000u, 0, 1, 0x48000u, ""},    // exactly the threshold
        {1, 0, 0x110000u, 0x1D7FFFu, 0, 0, 0x1D7FFFu, "NO WORK MEM"},   // one byte below it
        {1, 0, 0x110000u, 0x1D8000u, 1, 1, 0x3C000u, ""},    // work map alignment retry (0x19C000)
        {1, 0, 0x10000u, 0x1D8000u, 0, 1, 0x28000u, ""},     // gpu block from flex (DirectMemory < 0x20000) + work
        // (gpu and work retries together use all 0x1D8000; the simulator gives every own flex map one address, so an
        //  unmap there cannot tell the two retries apart: that row is not simulated)
        {1, 1, 0x110000u, 0x200000u, 0, 0, 0x200000u, "CANVAS POOL"},   // canvas mode, flag set: no flex work block
    };
    // VALVEFLEX: the path is opt-in (LOG_DIR/valve_flex). vf 0 = no file: every row refuses as before the valve path
    // existed and no FlexibleMemory is taken; vf 1 = the rows as written.
    for (int vf = 0; vf < 2; vf++)
    for (unsigned ci = 0; ci < sizeof(c9b) / sizeof(c9b[0]); ci++) {
        g_valve_flex_on = vf;
        int row_on = c9b[ci].on && vf;
        sim_reset(0x40000000u);
        reset_shave_state();
        g_cfg.shave_mode = 2;
        g_safe_done = 0;
        g_safe_active = 0;
        g_last_safe_refuse[0] = 0;
        g_mbuf_state = 0;
        g_pbuf = NULL;
        g_valve_work_yielded = 0;
        g_valve_flex_work = 0;
        g_vo_slots = 1u;   // the game's group holds slot 0; earlier rows registered ours
        g_bw = 1920; g_bh = 1080; g_pitch = 1920;
        g_fmt_supported = 1; g_ngame = 2; g_game_idx_hi = 6;
        memset(g_buf, 0, sizeof(g_buf));
        g_buf[0] = 0x100000000ULL;
        g_buf[1] = 0x100800000ULL;
        setup_early_buffers_top_first();
        ASSERT(g_pre_gpu_phys == 0x3DE00000L && g_pre_work_phys == 0x3DE00000L + (long)GPU_SZ_BASE);
        if (c9b[ci].valve) {
            ASSERT(yield_early_dm_in_range(0x3DE00000L, 0x3E000000L, 0x10000u) == 1);
            ASSERT(g_pre_work == NULL && g_pre_gpu == NULL && g_valve_work_yielded == 1);
        } else {
            release_early_gpu();
            release_early_work();
            ASSERT(g_pre_work == NULL && g_pre_gpu == NULL && g_valve_work_yielded == 0);
        }
        long fill_17722 = 0;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory((long)c9b[ci].dm_free, 0x3E000000L, 0x3E000000u - c9b[ci].dm_free,
                                                 0x10000u, 3, &fill_17722) == 0);
        g_own_alloc--;
        ASSERT(dm_avail(0x10000u) == c9b[ci].dm_free);
        g_sim_flex_avail = c9b[ci].flex;
        g_sim_force_misaligned_flex = c9b[ci].misal;
        g_canvas_mode = c9b[ci].canvas;
        safe_try_activate(1u);
        g_canvas_mode = 0;
        g_sim_force_misaligned_flex = 0;
        if (!row_on) {
            ASSERT(g_safe_active == 0 && g_pre_work == NULL);
            ASSERT(strcmp(g_last_safe_refuse, c9b[ci].on ? "NO WORK MEM" : c9b[ci].refuse) == 0);
            ASSERT(g_valve_flex_work == 0);
        } else {
            ASSERT(g_safe_active == 1 && g_mbuf_state == 1 && g_last_safe_refuse[0] == 0);
            ASSERT(g_pre_work != NULL && g_pre_work_phys == -1L && g_pre_work_sz == WORK_SZ_8);
            ASSERT(g_valve_flex_work == 1);
            ASSERT((g_pre_gpu_phys < 0) == (c9b[ci].dm_free < GPU_SZ_BASE));
        }
        ASSERT(g_sim_flex_avail == (row_on || !c9b[ci].on ? c9b[ci].flex_left : c9b[ci].flex));
    }
    g_valve_flex_on = 1;   // 9b2 below starts from the CUSA17722 shape with the flag file present

    // 9b2. After 9b (CUSA17722 shape), a later game arena whose FlexibleMemory tail does not fit in the 0x70000 left.
    //      sc 0: shave_game_alloc gives the flex work block back (FG paused, hibernating) and the tail fits. Recovery
    //            takes the work block from DirectMemory only, never from the game's FlexibleMemory; once DirectMemory
    //            is free again it comes back there and both flags clear.
    //      sc 1: an intermediate step of a descending-size probe (refused anyway): the work block stays (state 1).
    //      sc 2: after boot, no plugin DirectMemory block in the range (the refusal is the game's own): it stays too.
    //      sc 3: the release does not happen (hibernate_flex_work "NOT released"): refused, FG paused, then resumed
    //            on the kept block after 180 flips.
    //      sc 4: the work block goes another way (safe_refuse, ladder_enter_scan_only): flag 1 clears.
    //      sc 5: the kernel refuses the real part after the give-back (state 1, no block); the game's next arena gets
    //            its tail from that FlexibleMemory, so recovery must not take it back (state 2).
    for (int sc = 0; sc < 7; sc++) {
        sim_reset(0x40000000u);
        reset_shave_state();
        g_cfg.shave_mode = 2;
        g_safe_done = 0; g_safe_active = 0; g_last_safe_refuse[0] = 0; g_mbuf_state = 0; g_pbuf = NULL;
        g_valve_work_yielded = 0; g_valve_flex_work = 0; g_vo_slots = 1u;
        g_bw = 1920; g_bh = 1080; g_pitch = 1920;
        g_fmt_supported = 1; g_ngame = 2; g_game_idx_hi = 6;
        memset(g_buf, 0, sizeof(g_buf));
        g_buf[0] = 0x100000000ULL;
        g_buf[1] = 0x100800000ULL;
        setup_early_buffers_top_first();
        ASSERT(yield_early_dm_in_range(0x3DE00000L, 0x3E000000L, 0x10000u) == 1);
        long fill_tail = 0;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0x110000L, 0x3E000000L, 0x3DEF0000u, 0x10000u, 3, &fill_tail) == 0);
        g_own_alloc--;
        g_sim_flex_avail = 0x200000u;
        safe_try_activate(1u);
        ASSERT(g_safe_active == 1 && g_valve_flex_work == 1 && g_sim_flex_avail == 0x70000u);
        void *flex_work = g_pre_work;
        long p_tail = 0;
        if (sc == 0) {
            size_t real_av = dm_avail_range(0, 0x40000000L, 0x10000u, NULL);
            g_sim_flag_at_release = -1;
            ASSERT(shave_game_alloc(0, 0x40000000L, real_av + 0x100000u, 0x10000u, 3, &p_tail, 1, 0) == 0);
            ASSERT(g_pre_work == NULL && g_valve_flex_work == 2 && g_mem_hibernating == 1);
            ASSERT(g_sim_flag_at_release == 2);   // never 0 while the block goes to the game
            ASSERT(g_sim_flex_avail == 0x200000u);   // the tail is mapped later (MapDirectMemory), from these 0x200000
            uint32_t hib = g_hibernated_at_flip;
            ASSERT(try_recover_hibernated_work_at(hib + 400u) == 0 && g_pre_work == NULL);
            ASSERT(g_sim_flex_avail == 0x200000u && g_mem_hibernating == 1);
            // the game frees its real part and 1 MiB more: the work block comes back from DirectMemory
            ASSERT(raw_sceKernelReleaseDirectMemory(p_tail, real_av) == 0);
            ASSERT(raw_sceKernelReleaseDirectMemory(fill_tail, 0x100000u) == 0);
            ASSERT(try_recover_hibernated_work_at(hib + 400u) == 1 && g_pre_work && g_pre_work_phys >= 0);
            ASSERT(g_valve_flex_work == 0 && g_valve_work_yielded == 0 && g_mem_hibernating == 0);
            ASSERT(g_sim_flex_avail == 0x200000u);
        } else if (sc == 1 || sc == 2) {
            // 3 MiB more DirectMemory above the old free part: a real part over 0x40000 and len over 4 MiB with a
            // tail of 1 MiB, which the work block's 0x190000 would cover
            ASSERT(raw_sceKernelReleaseDirectMemory(fill_tail, 0x300000u) == 0);
            long s = sc == 1 ? 0 : 0x110000L;
            size_t real_av = dm_avail_range(s, 0x3E000000L, 0x10000u, NULL);
            ASSERT(real_av >= 0x300000u && (sc == 2 || real_av + 0x100000u > 0x400000u));   // sc 1: a probe step
            ASSERT(shave_game_alloc(s, 0x3E000000L, real_av + 0x100000u, 0x10000u, 3, &p_tail, sc == 1, sc == 1) ==
                   (int32_t)0x80020023u);
            ASSERT(g_pre_work == flex_work && g_valve_flex_work == 1 && g_mem_hibernating == 0);
            ASSERT(g_sim_flex_avail == 0x70000u);
        } else if (sc == 3) {
            g_sim_release_blocked = 1;
            size_t real_av = dm_avail_range(0, 0x40000000L, 0x10000u, NULL);
            ASSERT(shave_game_alloc(0, 0x40000000L, real_av + 0x100000u, 0x10000u, 3, &p_tail, 1, 0) ==
                   (int32_t)0x80020023u);
            g_sim_release_blocked = 0;
            ASSERT(g_pre_work == flex_work && g_valve_flex_work == 1 && g_mem_hibernating == 1);
            uint32_t hib = g_hibernated_at_flip;
            ASSERT(try_recover_hibernated_work_at(hib + 180u) == 1 && g_pre_work == flex_work && g_mem_hibernating == 0);
            ASSERT(g_valve_flex_work == 1 && g_sim_flex_avail == 0x70000u);
        } else if (sc == 6) {
            //      sc 6: FlexibleMemory reads 0 after the give-back (!flex_ok): refused, the block was released, but the
            //            tail was not placed, so the flag goes back to 1 (not stuck at 2).
            size_t real_av = dm_avail_range(0, 0x40000000L, 0x10000u, NULL);
            g_sim_flex_q_zero_nowork = 1;
            ASSERT(shave_game_alloc(0, 0x40000000L, real_av + 0x100000u, 0x10000u, 3, &p_tail, 1, 0) ==
                   (int32_t)0x80020023u);
            ASSERT(g_sim_flex_q_zero_nowork == 0 && g_pre_work == NULL && g_valve_flex_work == 1 && g_mem_hibernating == 1);
        } else if (sc == 5) {
            size_t real_av = dm_avail_range(0, 0x40000000L, 0x10000u, NULL);
            g_sim_alloc_fail = 1;
            ASSERT(shave_game_alloc(0, 0x40000000L, real_av + 0x100000u, 0x10000u, 3, &p_tail, 1, 0) ==
                   (int32_t)0x80020023u);
            ASSERT(g_sim_alloc_fail == 0);   // the refusal was the real part's
            ASSERT(g_pre_work == NULL && g_valve_flex_work == 1 && g_mem_hibernating == 1);
            ASSERT(g_sim_flex_avail == 0x200000u);
            ASSERT(shave_game_alloc(0, 0x40000000L, real_av + 0x100000u, 0x10000u, 3, &p_tail, 1, 0) == 0);
            ASSERT(g_valve_flex_work == 2 && g_pre_work == NULL);
            uint32_t hib = g_hibernated_at_flip;
            ASSERT(try_recover_hibernated_work_at(hib + 400u) == 0 && g_pre_work == NULL);
            ASSERT(g_sim_flex_avail == 0x200000u && g_mem_hibernating == 1);
        } else {
            g_own_alloc++;
            release_early_work();
            g_own_alloc--;
            ASSERT(g_pre_work == NULL && g_valve_flex_work == 0 && g_sim_flex_avail == 0x200000u);
        }
        __atomic_store_n(&g_mem_hibernating, 0, __ATOMIC_RELEASE);
    }
    g_valve_work_yielded = 0;
    g_valve_flex_work = 0;
    g_cfg.shave_mode = 0;
    g_sim_flex_avail = 0x10000000u;

    // 9c. One display group (CUSA02299, g_og2): the game's buffer goes off the screen before its group is dropped.
    //     sc 0: temporary group (ours alone at 15, a copy of the game's buffer on screen), CPU flip to it, drop the game's
    //           slot, one group 0..2, flip the game's buffer back, drop the temporary slot.
    //     sc 1: the one group is refused twice: blank flip, temporary slot dropped, refused again, the game's group back
    //           alone and ours alone at 15 as before.
    //     sc 2: the copy cannot be made: blank flip, drop, one group, game's buffer back; no temporary group.
    //     sc 3: the temporary flip never completes: the temporary group stays as our separate group, nothing dropped.
    //     sc 4: flips still pending after 100 ms: nothing tried, ours alone at 15 in one call.
    //     sc 5: another title (g_og2 0): exactly the single call of the separate group, no flip-status read.
    //     sc 6: the copy cannot be made and the blank flip never completes: nothing dropped, ours alone at 15.
    //     sc 7: the game's group cannot be dropped (step 3 refused): the temporary group stays as our separate group.
    //     sc 8: the one group is refused twice and the game's group back alone once: the retry puts it back, ours at 15.
    //     sc 9: the one group gets slot 2, not the game's slot 0: undone (slot 2 dropped, the game's group back alone at
    //           slot 0), the temporary group stays as our separate group.
    //     sc 10: as sc 8 with the game's group refused twice: both tries logged, ours still alone at 15.
    //     sc 11: one group, then the game drops its slot and registers 0..1 again: ours registered alone at 15.
    //     sc 12: as sc 11 with ours refused: frame generation stops (g_mbuf_state -1), no index past the game's.
    for (int sc = 0; sc < 13; sc++) {
        sim_reset(0x40000000u);
        reset_shave_state();
        g_cfg.shave_mode = 2;
        g_safe_done = 0; g_safe_active = 0; g_last_safe_refuse[0] = 0; g_mbuf_state = 0;
        g_pre_gpu = NULL; g_pre_work = NULL; g_pre_mem = NULL; g_pbuf = NULL; g_pcopy_avail = 0;
        g_bw = 1920; g_bh = 1080; g_pitch = 1920;
        g_fmt_supported = 1; g_ngame = 2; g_game_idx_hi = 2;
        memset(g_buf, 0, sizeof(g_buf));
        g_buf[0] = 0x100000000ULL;
        g_buf[1] = 0x100800000ULL;
        g_own_alloc++;
        ASSERT(raw_sceKernelAllocateDirectMemory(0x3F800000L, 0x40000000L, 0x800000u, 0x200000u, 3, &g_pre_mem_phys) == 0);
        ASSERT(raw_sceKernelMapDirectMemory(&g_pre_mem, 0x800000u, 0x33, 0, g_pre_mem_phys, 0x200000u) == 0);
        g_pre_size = 0x800000u;
        long fill_9c = 0;
        ASSERT(raw_sceKernelAllocateDirectMemory(0x1D0000L, 0x3F800000L, 0x3F630000u, 0x10000u, 3, &fill_9c) == 0);
        g_own_alloc--;
        g_sim_flex_avail = 0x400000u;
        uintptr_t mid_va = (uintptr_t)g_pre_mem;
        g_og2 = (sc == 5) ? 0 : 1;
        g_og2_active = 0;
        g_og2_copy_ok = (sc != 2 && sc != 6);
        g_og2_copies = 0;
        g_og2_pend_slot = -1;
        g_sf_stall = (sc == 3 || sc == 6);
        g_game_attr_slot = 0;
        g_vo_slots = 1u;   // the game's group holds slot 0
        g_vo_fail_count = (sc == 1 || sc == 8 || sc == 10) ? 3 : 0;
        g_vo_fail2_left = (sc == 8) ? 1 : (sc == 10) ? 2 : 0;
        g_vo_force_n3 = (sc == 9) ? 2 : -1;
        g_vo_unreg_fail_slot = (sc == 7) ? 0 : -1;
        g_fs_pending_polls = (sc == 4) ? 1000 : 0; g_fs_polls = 0; g_fs_cur = 1; g_fs_count = 100;
        g_vo_log_n = 0;
        safe_try_activate(1u);
        ASSERT(g_safe_active == 1 && g_mbuf_state == 1 && g_nbuf - g_mbase == 1 && g_buf[g_mbase] == (uint64_t)mid_va);
        ASSERT(g_og2_copies == ((sc == 4 || sc == 5) ? 0 : 1));   // the game's buffer on screen (1) copied into ours once
        if (sc == 0 || sc == 11 || sc == 12) {
            ASSERT(g_vo_log_n == 6);
            ASSERT(g_vo_log[0][0] == 1 && g_vo_log[0][1] == 15 && g_vo_log[0][2] == 1 && g_vo_log[0][3] == (int32_t)(mid_va >> 20));
            ASSERT(g_vo_log[1][0] == 3 && g_vo_log[1][1] == 15);
            ASSERT(g_vo_log[2][0] == 2 && g_vo_log[2][1] == 0);
            ASSERT(g_vo_log[3][0] == 1 && g_vo_log[3][1] == 0 && g_vo_log[3][2] == 3 && g_vo_log[3][3] == (int32_t)(mid_va >> 20));
            ASSERT(g_vo_log[4][0] == 3 && g_vo_log[4][1] == 1);
            ASSERT(g_vo_log[0][4] == 1 && g_vo_log[3][4] == 0);   // temporary group slot 1, one group the game's slot 0
            ASSERT(g_vo_log[5][0] == 2 && g_vo_log[5][1] == 1);   // the temporary slot (1), after the game's buffer is back
            ASSERT(g_mbase == 2 && g_nbuf == 3 && g_ext_attr_slot == -1 && g_og2_pend_slot == -1);
            ASSERT(g_og2_active == 1 && g_game_attr_slot == 0 && g_vo_slots == 1u);
            if (sc == 0) {
                g_og2_pend_slot = 1;            // a temporary group that was still on screen: dropped on a later flip
                g_vo_log_n = 0;
                og2_tick(1);
                ASSERT(g_og2_pend_slot == -1 && g_vo_log_n == 1 && g_vo_log[0][0] == 2 && g_vo_log[0][1] == 1);
                og2_tick(1);                    // nothing pending: no call
                ASSERT(g_vo_log_n == 1);
            } else {
                // the game drops its slot (ours go with it) and registers 0..1 again; the hook restored g_buf[2]
                g_vo_log_n = 0;
                ASSERT(sceVideoOutUnregisterBuffers(1, 0) == 0);
                void *game2[2] = { (void *)(uintptr_t)g_buf[0], (void *)(uintptr_t)g_buf[1] };
                ASSERT(raw_sceVideoOutRegisterBuffers(1, 0, game2, 2, &g_attr) == 0);
                g_buf[2] = (uint64_t)mid_va; g_nbuf = 3;
                g_vo_fail_count = (sc == 12) ? 1 : 0;
                int rg = og2_game_reregistered(1, NULL, 2);
                ASSERT(g_vo_log_n == 3 && g_vo_log[2][0] == 1 && g_vo_log[2][1] == 15 && g_vo_log[2][2] == 1);
                ASSERT(g_og2_active == 0 && g_buf[2] == 0);
                if (sc == 11) {
                    ASSERT(rg == 1 && g_vo_log[2][4] == 1 && g_mbase == 15 && g_nbuf == 16 && g_buf[15] == (uint64_t)mid_va);
                    ASSERT(g_ext_attr_slot == 1 && g_mbuf_state == 1);
                } else {
                    ASSERT(rg == 0 && g_mbuf_state == -1 && g_nbuf == 2 && g_ext_attr_slot == -1);
                }
                ASSERT(og2_game_reregistered(1, NULL, 2) == 0 && g_vo_log_n == 3);   // once only
            }
        } else if (sc == 1) {
            ASSERT(g_vo_log_n == 9);
            ASSERT(g_vo_log[0][0] == 1 && g_vo_log[0][1] == 15);
            ASSERT(g_vo_log[1][0] == 3 && g_vo_log[1][1] == 15);
            ASSERT(g_vo_log[2][0] == 2 && g_vo_log[2][1] == 0);
            ASSERT(g_vo_log[3][0] == 1 && g_vo_log[3][1] == 0 && g_vo_log[3][2] == 3);
            ASSERT(g_vo_log[4][0] == 3 && g_vo_log[4][1] == -1);
            ASSERT(g_vo_log[5][0] == 2 && g_vo_log[5][1] == 1);
            ASSERT(g_vo_log[6][0] == 1 && g_vo_log[6][1] == 0 && g_vo_log[6][2] == 3);
            ASSERT(g_vo_log[7][0] == 1 && g_vo_log[7][1] == 0 && g_vo_log[7][2] == 2 && g_vo_log[7][3] == (int32_t)(0x100800000ULL >> 20));
            ASSERT(g_vo_log[8][0] == 1 && g_vo_log[8][1] == 15 && g_vo_log[8][2] == 1);
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_ext_attr_slot == 1);
        } else if (sc == 2) {
            ASSERT(g_vo_log_n == 4);
            ASSERT(g_vo_log[0][0] == 3 && g_vo_log[0][1] == -1);
            ASSERT(g_vo_log[1][0] == 2 && g_vo_log[1][1] == 0);
            ASSERT(g_vo_log[2][0] == 1 && g_vo_log[2][1] == 0 && g_vo_log[2][2] == 3 && g_vo_log[2][3] == (int32_t)(mid_va >> 20));
            ASSERT(g_vo_log[3][0] == 3 && g_vo_log[3][1] == 1);
            ASSERT(g_mbase == 2 && g_nbuf == 3 && g_ext_attr_slot == -1);
        } else if (sc == 3) {
            ASSERT(g_vo_log_n == 2);
            ASSERT(g_vo_log[0][0] == 1 && g_vo_log[0][1] == 15 && g_vo_log[0][2] == 1);
            ASSERT(g_vo_log[1][0] == 3 && g_vo_log[1][1] == 15);
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_ext_attr_slot == 1);
        } else if (sc == 6) {
            ASSERT(g_vo_log_n == 2);
            ASSERT(g_vo_log[0][0] == 3 && g_vo_log[0][1] == -1);
            ASSERT(g_vo_log[1][0] == 1 && g_vo_log[1][1] == 15 && g_vo_log[1][2] == 1 && g_vo_log[1][4] == 1);
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_ext_attr_slot == 1 && g_og2_active == 0);
        } else if (sc == 7) {
            ASSERT(g_vo_log_n == 3);
            ASSERT(g_vo_log[0][0] == 1 && g_vo_log[0][1] == 15 && g_vo_log[0][4] == 1);
            ASSERT(g_vo_log[1][0] == 3 && g_vo_log[1][1] == 15);
            ASSERT(g_vo_log[2][0] == 2 && g_vo_log[2][1] == 0 && g_vo_log[2][4] != 0);
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_ext_attr_slot == 1 && g_og2_active == 0 && g_vo_slots == 3u);
        } else if (sc == 8 || sc == 10) {
            ASSERT(g_vo_log_n == 10);
            ASSERT(g_vo_log[3][0] == 1 && g_vo_log[3][2] == 3 && g_vo_log[3][4] < 0);
            ASSERT(g_vo_log[4][0] == 3 && g_vo_log[4][1] == -1);
            ASSERT(g_vo_log[5][0] == 2 && g_vo_log[5][1] == 1);
            ASSERT(g_vo_log[6][0] == 1 && g_vo_log[6][2] == 3 && g_vo_log[6][4] < 0);
            ASSERT(g_vo_log[7][0] == 1 && g_vo_log[7][1] == 0 && g_vo_log[7][2] == 2 && g_vo_log[7][4] < 0);
            ASSERT(g_vo_log[8][0] == 1 && g_vo_log[8][1] == 0 && g_vo_log[8][2] == 2);
            ASSERT(g_vo_log[9][0] == 1 && g_vo_log[9][1] == 15 && g_vo_log[9][2] == 1);
            if (sc == 8) ASSERT(g_vo_log[8][4] == 0 && g_game_attr_slot == 0 && g_vo_log[9][4] == 1);
            else ASSERT(g_vo_log[8][4] < 0 && g_vo_log[9][4] == 0);   // the game has no group: ours took slot 0
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_og2_active == 0);
        } else if (sc == 9) {
            ASSERT(g_vo_log_n == 6);
            ASSERT(g_vo_log[3][0] == 1 && g_vo_log[3][1] == 0 && g_vo_log[3][2] == 3 && g_vo_log[3][4] == 2);
            ASSERT(g_vo_log[4][0] == 2 && g_vo_log[4][1] == 2 && g_vo_log[4][4] == 0);
            ASSERT(g_vo_log[5][0] == 1 && g_vo_log[5][1] == 0 && g_vo_log[5][2] == 2 && g_vo_log[5][4] == 0);
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_ext_attr_slot == 1 && g_game_attr_slot == 0 && g_og2_active == 0);
            ASSERT(g_vo_slots == 3u);   // the game's group at 0, ours (the temporary group) at 1
        } else {                // sc 4 and 5: the separate group in one call, our buffer alone at index 15
            ASSERT(g_fs_polls == (sc == 4 ? 101 : 0));
            ASSERT(g_vo_log_n == 1);
            ASSERT(g_vo_log[0][0] == 1 && g_vo_log[0][1] == 15 && g_vo_log[0][2] == 1);
            ASSERT(g_mbase == 15 && g_nbuf == 16 && g_ext_attr_slot == 1);
        }
        g_cfg.shave_mode = 0;
        g_sim_flex_avail = 0x10000000u;
    }
    g_og2 = 0; g_og2_active = 0; g_sf_stall = 0; g_og2_copy_ok = 1; g_fs_cur = 0; g_vo_fail_count = 0; g_fs_pending_polls = 0;
    g_vo_fail2_left = 0; g_vo_force_n3 = -1; g_vo_unreg_fail_slot = -1; g_vo_slots = 1u;

    // 10. CUSA12605 (9ca764c82f) / CUSA10213 (784c644c00) partial top-tail ReleaseDirectMemory + VirtualQuery q_va < ave:
    //     When the game releases a sub-range at the top end of a shaved tail (Case B) and later queries VirtualQuery(q_va)
    //     at an address >= arena_va_end whose kernel VMA start_va was merged into [arena_va_start, arena_va_end),
    //     unmap_shave_flex_vmaps MUST shrink va_end & arena_va_end, and sceKernelVirtualQuery_hook MUST NOT overwrite
    //     info->unk02 with ave <= q_va (which caused negative ReleaseDirectMemory len = ave - q_va = -0x604000 / -0x8000):
    sim_reset(0x40000000u);
    reset_shave_state();
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0x3F800000L, 0x40000000L, 0x800000u, 0x200000u, 3, &g_pre_mem_phys) == 0);
    ASSERT(raw_sceKernelMapDirectMemory(&g_pre_mem, 0x800000u, 0x33, 0, g_pre_mem_phys, 0x200000u) == 0);
    g_pre_size = 0x800000u;
    long pre_12605 = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x3F800000L, 0x3F008000u, 0x4000u, 3, &pre_12605) == 0);
    g_own_alloc--;
    g_mbuf_state = 1;
    // 0x40000000 - 0x3F008000 - 0x800000 (g_pre_mem) = 0x7F8000 free outside g_pre_mem.
    // Game requests 0xDFE000 -> allocated real_len = 0x7F8000, shaved tail = 0x606000:
    long p_12605 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0xDFE000u, 0x4000u, 3, &p_12605) == 0);
    ASSERT(g_shave_n == 1 && g_shaves[0].real_len == 0x7F8000u && g_shaves[0].orig_len == 0xDFE000u);
    void *va_12605 = (void *)0x1207764000ULL;
    ASSERT(sceKernelMapDirectMemory(&va_12605, 0xDFE000u, 0x33, 0x10, p_12605, 0x4000u) == 0);
    uintptr_t tail_va_s = 0x1207764000ULL + 0x7F8000ULL; // 0x1207F5C000
    uintptr_t tail_va_e = 0x1207764000ULL + 0xDFE000ULL; // 0x1208562000
    // Partial top-tail ReleaseDirectMemory of the top 0x4C000 bytes [p_12605 + 0xDB2000, p_12605 + 0xDFE000):
    ASSERT(sceKernelReleaseDirectMemory(p_12605 + 0xDB2000L, 0x4C000u) == 0);
    // Find the flex vmap entry for the shaved tail and verify va_end & arena_va_end shrank by 0x4C000 to 0x1208516000:
    int found_vmap = 0;
    for (uint32_t i = 0; i < g_flex_vmap_n; i++) {
        if (g_flex_vmap[i].phys_start == p_12605 + 0x7F8000L) {
            found_vmap = 1;
            ASSERT(g_flex_vmap[i].va_start == tail_va_s);
            ASSERT(g_flex_vmap[i].va_end == tail_va_e - 0x4C000ULL);
            ASSERT(g_flex_vmap[i].arena_va_end == tail_va_e - 0x4C000ULL);
        }
    }
    ASSERT(found_vmap == 1);
    // Simulate kernel merging a subsequent mapping at [0x1208516000, 0x1208BA0000) into the VMA starting at tail_va_s:
    memset(&g_sim_vq_reply, 0, sizeof(g_sim_vq_reply));
    g_sim_vq_reply.unk01 = (void *)tail_va_s;
    g_sim_vq_reply.unk02 = (void *)0x1208BA0000ULL;
    g_sim_vq_reply.unk04 = 0x33;
    g_sim_vq_reply.isFlexibleMemory = 1;
    g_sim_vq_ret = 0;
    OrbisKernelVirtualQueryInfo vq_out;
    memset(&vq_out, 0, sizeof(vq_out));
    // Querying q_va = 0x1208562000 (which is >= arena_va_end) MUST NOT overwrite unk02 with arena_va_end <= q_va!
    ASSERT(sceKernelVirtualQuery_hook((const void *)0x1208562000ULL, 0, &vq_out, sizeof(vq_out)) == 0);
    ASSERT((uintptr_t)vq_out.unk02 == 0x1208BA0000ULL && (uintptr_t)vq_out.unk02 > 0x1208562000ULL);
    // Whereas querying q_va = 0x1208000000 (inside [arena_va_start, arena_va_end)) returns the trimmed arena range:
    ASSERT(sceKernelVirtualQuery_hook((const void *)0x1208000000ULL, 0, &vq_out, sizeof(vq_out)) == 0);
    ASSERT((uintptr_t)vq_out.unk01 == 0x1207764000ULL && (uintptr_t)vq_out.unk02 == tail_va_e - 0x4C000ULL);
    g_sim_vq_ret = -1;

    // 11. CUSA06548 (01c316fb35) / CUSA25651 (2f560542e0) cumulative max_total_shave cap (0x2400000 base / 0x4000000 with flex headroom):
    //     When 0 bytes of DirectMemory remain at runtime (g_flips = 1012) and the game repeatedly allocates 16 MB (0x1000000) chunks
    //     without releasing previous ones, shave_game_alloc MUST enforce the cumulative max_total_shave cap (0x4000000 = 64 MB = 4 x 16 MB)
    //     instead of allowing 21 runaway shaves (336 MB) that exhaust SHAVE_MAX and FlexibleMemory:
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    shrink_early_mem_to(0x800000u);
    g_mbuf_state = 1;
    g_flips = 1012;
    g_sim_flex_avail = 0x20000000u;
    g_own_alloc++;
    long fill_06548 = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x3F800000L, 0x3F800000u, 0x200000u, 3, &fill_06548) == 0);
    g_own_alloc--;
    ASSERT(dm_avail(0x4000u) == 0);
    // First 4 x 16 MB chunks (64 MB = 0x4000000) succeed up to max_total_shave = 0x4000000:
    for (int k = 0; k < 4; k++) {
        long p_chunk = 0;
        ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1000000u, 0x10000u, 3, &p_chunk) == 0);
    }
    ASSERT(g_shave_n == 4 && total_shaved_bytes() == 0x4000000u);
    // The 5th 16 MB chunk would push cumulative shaved bytes to 0x5000000 (> 0x4000000) and MUST be refused by shave_game_alloc:
    long p_chunk5 = 0;
    ASSERT(shave_game_alloc(0, 0x40000000L, 0x1000000u, 0x10000u, 3, &p_chunk5, 0, 0) == (int32_t)0x80020023u);
    ASSERT(g_shave_n == 4 && total_shaved_bytes() == 0x4000000u);
    g_flips = 0;

    // 12. F4 (CUSA26967 c1598ba781 / 2acabc4f20, CUSA31580 5b6bd169b5):
    //     (a) When a tiny 16 KB (0x4000) fragmentation hole sits in the middle of DirectMemory at runtime (!boot_phase)
    //         followed by live game blocks, a 16 MB (0x1000000) streaming allocation MUST NOT straddle-shave over the
    //         0x4000 hole (which would make [phys+0x4000, phys+0x1000000) overlap live game blocks); it must use a
    //         tail-only synthetic shave (real_len == 0) at base_syn.
    //     (b) Releasing shaved chunks via sceKernelCheckedReleaseDirectMemory_hook must unmap flex_vmap and clear the
    //         shave entry so total_shaved_bytes() returns to 0.
    //     (c) For CUSA26967 / CUSA31580 with ample FlexibleMemory, max_total_shave allows up to 96 MB (6 x 16 MB).
    sim_reset(0x40000000u);
    reset_shave_state();
    const char *t26967 = "CUSA26967";
    for (int i = 0; i < 10; i++) g_title_id[i] = t26967[i];
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    shrink_early_mem_to(0x800000u);
    g_mbuf_state = 1;
    g_flips = 500;
    g_sim_flex_avail = 0x20000000u;
    g_own_alloc++;
    long fill_lo_26967 = 0, fill_hi_26967 = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x10000000L, 0x10000000u, 0x4000u, 3, &fill_lo_26967) == 0);
    // Leave a 16 KB (0x4000) hole at [0x10000000, 0x10004000) and occupy [0x10004000, 0x3F800000):
    ASSERT(raw_sceKernelAllocateDirectMemory(0x10004000L, 0x3F800000L, 0x2F7FC000u, 0x4000u, 3, &fill_hi_26967) == 0);
    g_own_alloc--;
    ASSERT(dm_avail(0x4000u) == 0x4000u);
    long p_26967 = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1000000u, 0x4000u, 3, &p_26967) == 0);
    ASSERT(g_shave_n == 1 && g_shaves[0].real_len == 0 && g_shaves[0].orig_len == 0x1000000u);
    ASSERT(p_26967 >= g_pre_mem_phys);
    void *va_26967 = (void *)0x215000000ULL;
    ASSERT(sceKernelMapDirectMemory(&va_26967, 0x1000000u, 0x33, 0, p_26967, 0x4000u) == 0);
    ASSERT(sceKernelCheckedReleaseDirectMemory_hook(p_26967, 0x1000000u) == 0);
    ASSERT(total_shaved_bytes() == 0);
    // Verify 6 x 16 MB (96 MB = 0x6000000) concurrent shaves succeed for CUSA26967:
    for (int k = 0; k < 6; k++) {
        long pc = 0;
        ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1000000u, 0x10000u, 3, &pc) == 0);
    }
    ASSERT(total_shaved_bytes() == 0x6000000u);
    // Verify sceKernelCheckedReleaseDirectMemory_hook invokes HOOK_CONTINUE(sceKernelCheckedReleaseDirectMemory, ...):
    int crel_before = g_sim_checked_release_dm_calls;
    ASSERT(sceKernelCheckedReleaseDirectMemory_hook(fill_lo_26967, 0x10000000u) == 0);
    ASSERT(g_sim_checked_release_dm_calls == crel_before + 1);
    // Verify that on a non-CUSA26967/CUSA31580 title (e.g. CUSA06548) at runtime (!boot_phase) even when a 0x4000
    // hole exists in [0, 0x40000000), max_total_shave remains capped at 0x4000000 (64 MB = 4 x 16 MB), NOT 0x6000000:
    sim_reset(0x40000000u);
    reset_shave_state();
    const char *t06548 = "CUSA06548";
    for (int i = 0; i < 10; i++) g_title_id[i] = t06548[i];
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    shrink_early_mem_to(0x800000u);
    g_mbuf_state = 1;
    g_flips = 500;
    g_sim_flex_avail = 0x20000000u;
    g_own_alloc++;
    long fill_lo_06548 = 0, fill_hi_06548 = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x10000000L, 0x10000000u, 0x4000u, 3, &fill_lo_06548) == 0);
    ASSERT(raw_sceKernelAllocateDirectMemory(0x10004000L, 0x3F800000L, 0x2F7FC000u, 0x4000u, 3, &fill_hi_06548) == 0);
    g_own_alloc--;
    ASSERT(dm_avail(0x4000u) == 0x4000u);
    for (int k = 0; k < 4; k++) {
        long pc4 = 0;
        ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1000000u, 0x10000u, 3, &pc4) == 0);
    }
    ASSERT(total_shaved_bytes() == 0x4000000u);
    long pc5_06548 = 0;
    ASSERT(shave_game_alloc(0, 0x40000000L, 0x1000000u, 0x10000u, 3, &pc5_06548, 0, 0) == (int32_t)0x80020023u);
    ASSERT(total_shaved_bytes() == 0x4000000u);
    const char *t00000 = "CUSA00000";
    for (int i = 0; i < 10; i++) g_title_id[i] = t00000[i];
    g_flips = 0;

    // 13. F3 (CUSA12555 a494321adc):
    //     During boot_phase (g_flips == 0 && g_gpu_state == 0), after a large arena shave (has_large_arena_shave == 1)
    //     leaves shave_av == 0, a small sub-1MB allocation (len = 0x20000, type = 3) MUST NOT be given a 100% synthetic
    //     tail-only shave (real_len == 0) in CPU FlexibleMemory; shave_game_alloc must refuse it so Step 5 yields
    //     g_pre_mem and allocates the 0x20000 GPU table in real DirectMemory.
    sim_reset(0x40000000u);
    reset_shave_state();
    setup_early_buffers_top_first();
    g_flips = 0;
    g_gpu_state = 0;
    g_mbuf_state = 0;
    long p_12555_arena = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x40000000u, 0x10000u, 3, &p_12555_arena) == 0);
    ASSERT(g_shave_n == 1 && g_shaves[0].real_len == 0x3E000000u && g_shaves[0].orig_len == 0x40000000u);
    ASSERT(dm_avail(0x4000u) == 0);
    long p_12555_small = 0;
    ASSERT(shave_game_alloc(0, 0x40000000L, 0x20000u, 0x10000u, 3, &p_12555_small, 1, 0) == (int32_t)0x80020023u);
    ASSERT(g_shave_n == 1);

    // 14. Item 9 (CUSA44372 61a14a79dd / CUSA13323 Pro a9afe8f15e early g_pbuf deferral & boot Step 5 release,
    //     and Step 6 runtime UAF guard when g_mbuf_state == 1):
    // 14a: For CUSA44372 (0x800000) and CUSA13323 Pro 4K (a9afe8f15e, surf_sz = 0x1FE0000 = 31.875 MB,
    //      half_sz = 0x1020000 = 16.125 MB) at f=0 (g_flips < 120), alloc_pbuf_history returns NULL to preserve
    //      FlexibleMemory during boot, and succeeds once g_flips >= 120:
    sim_reset(0x40000000u);
    reset_shave_state();
    const char *t44372 = "CUSA44372";
    for (int i = 0; i < 10; i++) g_title_id[i] = t44372[i];
    g_flips = 0;
    g_vo_submit_flips = 0;
    g_sim_flex_avail = 0x2000000u;
    ASSERT(alloc_pbuf_history(0x800000u) == NULL && g_pbuf == NULL);
    g_flips = 120;
    ASSERT(alloc_pbuf_history(0x800000u) != NULL && g_pbuf != NULL);
    release_pbuf();

    const char *t13323 = "CUSA13323";
    for (int i = 0; i < 10; i++) g_title_id[i] = t13323[i];
    g_flips = 0;
    g_vo_submit_flips = 0;
    g_sim_flex_avail = 0x2DF0000u;
    ASSERT(alloc_pbuf_history(0x1FE0000u) == NULL && g_pbuf == NULL);
    ASSERT(g_sim_flex_avail == 0x2DF0000u);

    // Replay CUSA13323 Pro a9afe8f15e (dm_total = 0x164a00000):
    // RegisterBuffers(start=0, num=2, 3840x2160) runs at 1.504s (f=0) setting g_mbuf_state = 1,
    // and at 1.998s (f=0, boot_phase == 1) the game requests AllocDM(len=0x4000000, align=0x10000, type=0)
    // when 0x2000000 (32 MB) is free below g_pre_mem (0x162a00000..0x164a00000) and flex_av = 0x1BE0000 (< 32 MB).
    // Step 5 MUST release g_pre_mem (32 MB) at boot_phase (f=0) and reset g_mbuf_state = -1, g_mbase = 16,
    // g_nmid = 0, g_pcopy_avail = 0, g_pcopy_on = 0, g_vq_on = 0, g_runtime_2buf = 0 so the 64 MB allocation
    // succeeds at phys = 0x160a00000 in real DirectMemory:
    sim_reset(0x164a00000ULL);
    reset_shave_state();
    for (int i = 0; i < 10; i++) g_title_id[i] = t13323[i];
    g_own_alloc++;
    ASSERT(raw_sceKernelAllocateDirectMemory(0x162a00000L, 0x164a00000L, 0x2000000u, 0x200000u, 3, &g_pre_mem_phys) == 0);
    ASSERT(raw_sceKernelMapDirectMemory(&g_pre_mem, 0x2000000u, 0x33, 0, g_pre_mem_phys, 0x200000u) == 0);
    g_pre_size = 0x2000000u;
    ASSERT(raw_sceKernelAllocateDirectMemory(0x1629e0000L, 0x162a00000L, 0x20000u, 0x20000u, 0, &g_pre_gpu_phys) == 0);
    ASSERT(raw_sceKernelMapDirectMemory(&g_pre_gpu, 0x20000u, 0x33, 0, g_pre_gpu_phys, 0x20000u) == 0);
    ASSERT(raw_sceKernelAllocateDirectMemory(0x162800000L, 0x1629e0000L, 0x190000u, 0x10000u, 3, &g_pre_work_phys) == 0);
    ASSERT(raw_sceKernelMapDirectMemory(&g_pre_work, 0x190000u, 0x33, 0, g_pre_work_phys, 0x10000u) == 0);
    g_pre_work_sz = 0x190000u;
    long fill_a9a = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x160a00000L, 0x160a00000ULL, 0x10000u, 3, &fill_a9a) == 0);
    g_own_alloc--;
    g_flips = 0;
    g_vo_submit_flips = 0;
    g_gpu_state = 0;
    g_mbuf_state = 1;
    g_mbase = 15;
    g_nmid = 1;
    g_pcopy_avail = 0;
    g_pcopy_on = 0;
    g_vq_on = 1;
    g_runtime_2buf = 1;
    g_sim_flex_avail = 0x1BE0000u;
    long p_a9a_64m = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x164a00000L, 0x4000000u, 0x10000u, 0, &p_a9a_64m) == 0);
    ASSERT(p_a9a_64m == 0x160a00000L);
    ASSERT(g_pre_mem == NULL && g_mbuf_state == -1);
    ASSERT(g_mbase == 16 && g_nmid == 0 && g_pcopy_avail == 0 && g_pcopy_on == 0 && g_vq_on == 0 && g_runtime_2buf == 0);

    // 14b: At runtime (!boot_phase, g_flips = 536) when g_mbuf_state == 1 (g_pre_mem is registered as active
    //      VideoOut scanout mid-buffers), Step 6 MUST NOT release/unmap g_pre_mem (preventing scanout UAF):
    sim_reset(0x40000000u);
    reset_shave_state();
    const char *t02636 = "CUSA02636";
    for (int i = 0; i < 10; i++) g_title_id[i] = t02636[i];
    setup_early_buffers_top_first();
    release_early_gpu();
    release_early_work();
    shrink_early_mem_to(0x800000u);
    g_mbuf_state = 1;
    g_flips = 536;
    g_own_alloc++;
    long fill_02636 = 0;
    ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x3F800000L, 0x3F800000u, 0x200000u, 3, &fill_02636) == 0);
    g_own_alloc--;
    g_sim_flex_avail = 0; // no flex for shaving
    long p_lump = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x40000u, 0x10000u, 3, &p_lump) == (int32_t)0x80020023u);
    ASSERT(g_pre_mem != NULL && g_mbuf_state == 1);
    long p_16m = 0;
    ASSERT(sceKernelAllocateDirectMemory(0, 0x40000000L, 0x1000000u, 0x10000u, 3, &p_16m) == (int32_t)0x80020023u);
    ASSERT(g_pre_mem != NULL && g_mbuf_state == 1);
    g_sim_flex_avail = 0x10000000u;
    g_flips = 0;
    for (int i = 0; i < 10; i++) g_title_id[i] = t13323[i];

    // 15. Blocker #1 (T3c / 7a63890): free_dm_block must only cascade-free g_pbuf when freeing g_pre_mem or g_pre_work
    //     (va == &g_pre_mem || va == &g_pre_work), matching 41753df 1:1 for all non-CUSA06782 games and CUSA06782.
    //     Calling release_early_gpu() (including via Step 1 yield_early_dm_in_range) or release_early_dump() must NEVER
    //     destroy a live g_pbuf or clear g_pbuf_valid/g_pbuf_ycocg/g_pbuf_last_seq/g_pbuf_prev_va.
    const char *t_check_ids[2] = { "CUSA00552", "CUSA06782" };
    for (int ti = 0; ti < 2; ti++) {
        sim_reset(0x40000000u);
        reset_shave_state();
        for (int i = 0; i < 10; i++) g_title_id[i] = t_check_ids[ti][i];
        setup_early_buffers_top_first();
        g_flips = 200;
        g_sim_flex_avail = 0x4000000u;
        ASSERT(alloc_pbuf_history(0x800000u) != NULL && g_pbuf != NULL);
        void *saved_pbuf = g_pbuf;
        g_pbuf_ycocg = 1;
        g_pbuf_valid = 1;
        g_pbuf_last_seq = 77u;
        g_pbuf_prev_va = 0x1122334455ULL;

        // (a) release_early_gpu() (and Step 1 yield_early_dm_in_range on g_pre_gpu) must NOT free g_pbuf:
        ASSERT(g_pre_gpu != NULL);
        ASSERT(yield_early_dm_in_range(g_pre_gpu_phys, g_pre_gpu_phys + (long)g_gpu_sz, 0x20000u) == 1);
        ASSERT(g_pre_gpu == NULL);
        ASSERT(g_pbuf == saved_pbuf && g_pbuf_valid == 1 && g_pbuf_ycocg == 1 &&
               g_pbuf_last_seq == 77u && g_pbuf_prev_va == 0x1122334455ULL);

        // (b) release_early_dump() must NOT free g_pbuf:
        g_own_alloc++;
        void *dump_va = NULL;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x20000000L, DUMP_SZ, 0x200000u, 0, &g_dump_phys) == 0);
        ASSERT(raw_sceKernelMapDirectMemory(&dump_va, DUMP_SZ, 0x33, 0, g_dump_phys, 0x200000u) == 0);
        g_own_alloc--;
        g_dump_mem = (uint8_t *)dump_va;
        release_early_dump();
        ASSERT(g_dump_mem == NULL);
        ASSERT(g_pbuf == saved_pbuf && g_pbuf_valid == 1 && g_pbuf_ycocg == 1 &&
               g_pbuf_last_seq == 77u && g_pbuf_prev_va == 0x1122334455ULL);

        // (c) release_early_work() MUST cascade-free g_pbuf (1:1 with 41753df):
        release_early_work();
        ASSERT(g_pre_work == NULL);
        ASSERT(g_pbuf == NULL && g_pbuf_valid == 0 && g_pbuf_ycocg == 0 &&
               g_pbuf_last_seq == 0 && g_pbuf_prev_va == 0);

        // (d) Re-allocate g_pbuf and verify release_early_mem() ALSO cascade-frees g_pbuf (1:1 with 41753df):
        ASSERT(alloc_pbuf_history(0x800000u) != NULL && g_pbuf != NULL);
        g_pbuf_ycocg = 1;
        g_pbuf_valid = 1;
        g_pbuf_last_seq = 88u;
        g_pbuf_prev_va = 0x9988776655ULL;
        release_early_mem();
        ASSERT(g_pre_mem == NULL);
        ASSERT(g_pbuf == NULL && g_pbuf_valid == 0 && g_pbuf_ycocg == 0 &&
               g_pbuf_last_seq == 0 && g_pbuf_prev_va == 0);
    }
    g_flips = 0;

    // 16. T21 Item 1 (CUSA10249 neo=0 audio_fix=1 libkernel top-down sliding-window probe, fc652ded39 / 68251a79b8):
    //     When libkernel.sprx allocates two 0x400000 blocks at the top of DirectMemory (0x136e00000 and 0x136a00000),
    //     relocating g_pre_mem (0x800000) to 0x200000..0xa00000, and then allocates the 4 main arenas under audio_fix=1
    //     (Arena 2 0x15800000 pre-shaved to 0x15200000, Arena 4 0x2a000000 shaved to 0x29800000 with reserve=0x600000),
    //     [0x136400000, 0x136a00000) = 0x600000 (6 MB) of real DirectMemory remains free.
    //     When libkernel's top-down sliding-window allocator probes len=0x600000, align=0x200000, type=0 in window
    //     0x136600000..0x137200000 (which overlaps only 0x400000 of the 0x600000 free hole), shave_game_alloc MUST NOT
    //     partially shave the 0x600000 request into 0x400000 real + 0x200000 deferred Flex tail (which leaves 0x40400000
    //     unmapped before RegisterBuffers and crashes in memset with SIGSEGV); it must return 0x80020023 so the next
    //     sliding-window step (0x135a00000..0x137200000) claims the full 0x600000 real DirectMemory at phys=0x136400000!
    {
        sim_reset(0x137200000ULL);
        reset_shave_state();
        const char *t10249 = "CUSA10249";
        for (int i = 0; i < 10; i++) g_title_id[i] = t10249[i];
        g_cfg.audio_fix = 1;
        g_own_alloc++;
        long pre_low = 0;
        ASSERT(raw_sceKernelAllocateDirectMemory(0, 0x200000L, 0x200000u, 0x4000u, 0, &pre_low) == 0);
        ASSERT(raw_sceKernelAllocateDirectMemory(0x136a00000L, 0x137200000L, 0x800000u, 0x200000u, 3, &g_pre_mem_phys) == 0);
        ASSERT(raw_sceKernelMapDirectMemory(&g_pre_mem, 0x800000u, 0x33, 0, g_pre_mem_phys, 0x200000u) == 0);
        g_pre_size = 0x800000u;
        g_own_alloc--;
        g_sim_flex_avail = 0xE00000u;

        // Two early 0x400000 top-down blocks from libkernel.sprx:
        long top1 = 0, top2 = 0;
        ASSERT(sceKernelAllocateDirectMemory(0x136e00000L, 0x137200000L, 0x400000u, 0x200000u, 3, &top1) == 0);
        ASSERT(top1 == 0x136e00000L && g_pre_mem_phys == 0x200000L && g_pre_size == 0x800000u);
        ASSERT(sceKernelAllocateDirectMemory(0x136a00000L, 0x137200000L, 0x400000u, 0x200000u, 3, &top2) == 0);
        ASSERT(top2 == 0x136a00000L);

        // Four main arenas:
        long a1 = 0, a2 = 0, a3 = 0, a4 = 0;
        ASSERT(sceKernelAllocateDirectMemory(0, 0x137200000L, 0x8e200000u, 0x200000u, 0, &a1) == 0 && a1 == 0xa00000L);
        ASSERT(sceKernelAllocateDirectMemory(0, 0x137200000L, 0x15800000u, 0x200000u, 0, &a2) == 0 && a2 == 0x8ec00000L);
        ASSERT(sceKernelAllocateDirectMemory(0, 0x137200000L, 0x68e00000u, 0x200000u, 3, &a3) == 0 && a3 == 0xa3e00000L);
        ASSERT(sceKernelAllocateDirectMemory(0, 0x137200000L, 0x2a000000u, 0x200000u, 3, &a4) == 0 && a4 == 0x10cc00000L);
        ASSERT(g_shave_n == 2);
        ASSERT(g_shaves[0].orig_len == 0x15800000u && g_shaves[0].real_len == 0x15200000u);
        ASSERT(g_shaves[1].orig_len == 0x2a000000u && g_shaves[1].real_len == 0x29800000u);

        // Top-down sliding-window probe for 0x600000 (type=0) before RegisterBuffers:
        long p_win1 = 0, p_win2 = 0, p_win3 = 0;
        ASSERT(sceKernelAllocateDirectMemory(0x136c00000L, 0x137200000L, 0x600000u, 0x200000u, 0, &p_win1) == (int32_t)0x80020023u);
        ASSERT(sceKernelAllocateDirectMemory(0x136600000L, 0x137200000L, 0x600000u, 0x200000u, 0, &p_win2) == (int32_t)0x80020023u);
        ASSERT(g_shave_n == 2);
        ASSERT(sceKernelAllocateDirectMemory(0x135a00000L, 0x137200000L, 0x600000u, 0x200000u, 0, &p_win3) == 0);
        ASSERT(p_win3 == 0x136400000L && g_shave_n == 2);
        ASSERT(sim_dm_is_allocated_range(0x136400000L, 0x600000u) == 1);

        g_cfg.audio_fix = 0;
        for (int i = 0; i < 10; i++) g_title_id[i] = t13323[i];
    }

    // 17. CUSA04437 (open beta 14, 2026-11-18): scan-only after 'already 60 fps' - the plugin holds no DirectMemory
    //     and has cut no arena, most of the pool is free. The game probes a range that is taken; the kernel refuses.
    //     The refusal is the game's own and must reach it: no synthetic tail-only chunk, no shave entry. (The fake
    //     success made the title map FlexibleMemory at a made-up physical address and crash 7 ms later.)
    {
        sim_reset(0x40000000u);
        reset_shave_state();
        g_cfg.shave_mode = 0;
        g_mbuf_state = 0;
        g_flips = 380;
        ASSERT(!g_pre_mem && !g_pre_work && !(g_pbuf && g_pbuf_phys >= 0));
        long taken = 0, probe = 0x7777;
        ASSERT(sceKernelAllocateDirectMemory(0x1000000L, 0x1800000L, 0x800000u, 0x200000u, 3, &taken) == 0);
        ASSERT(dm_avail(0x200000u) >= 0x30000000u);
        ASSERT(sceKernelAllocateDirectMemory(0x1000000L, 0x1800000L, 0x800000u, 0x200000u, 3, &probe) == (int32_t)0x80020023u);
        ASSERT(g_shave_n == 0 && total_shaved_bytes() == 0);
        // the same refused probe while the plugin does hold its display memory is still answered (scenario 2 above)
    }
}

int main(void)
{
    test_flex_gpu_fallback_and_alignment();
    test_top_packing_and_shrink_retry();
    test_multi_arena_shave_and_post_reserve();
    test_sequential_chunks_and_slice_maps();
    test_range_constrained_relocation();
    test_avail_hook_and_late_alloc_mode2();
    test_runtime_streaming_and_batchmap_guards();
    printf("lowmem valve & alloc_flex_gpu unit tests: all 7 suites passed\n");
    return 0;
}
"""


def main() -> None:
    out = ROOT / "build" / "tests"
    out.mkdir(parents=True, exist_ok=True)
    source = out / "test_lowmem_valve.c"
    bitcode = out / "test_lowmem_valve.bc"
    full_c = (
        HARNESS_C
        + "\n/* The existing trace corpus exercises the legacy allocator. */\n"
        + "static int g_canvas_mode, g_is_neo;\n"
        + "static int g_classic_lean;   /* classic_lean (test_classic_lean): flag absent here */\n"
        + "static unsigned g_t_dfmt = 10;\n"
        # 9b2 sc 3: the work block stays (canvas frame on the GPU in the real plugin)
        + "static int g_sim_release_blocked;\n"
        + "static int g_valve_flex_work;   /* main.c defines it below */\n"
        + "static int g_sim_flag_at_release = -1;   /* g_valve_flex_work when release_early_work runs */\n"
        + "static int canvas_release_blocked(void)\n"
        + "{\n"
        + "    g_sim_flag_at_release = g_valve_flex_work;\n"
        + "    return g_sim_release_blocked;\n"
        + "}\n"
        + "static void canvas_forget_pool(void) {}\n"
        + "/* scanout_share (SCANOUT-b, tested in test_scanout_share / test_auto_canvas): nothing learned here */\n"
        + "static int g_ss_memo_boot __attribute__((unused)), g_ss_scan_short __attribute__((unused));\n"
        + "static int ss_on_refuse(const char *w) { (void)w; return 0; }\n"
        # vo_submit_flip_raw (main.c, wraps the raw VideoOut call + RAWSUB timing from rawsub_stat.h): stubbed to the raw call
        + "static int32_t raw_sceVideoOutSubmitFlip(int32_t h, int32_t idx, uint32_t mode, int64_t arg);\n"
        + "static int32_t vo_submit_flip_raw(int32_t h, int32_t idx, uint32_t mode, int64_t arg) { return raw_sceVideoOutSubmitFlip(h, idx, mode, arg); }\n"
        + "#define CV_POOL_BYTES 0u\n#define CV_CTL_BYTES 0u\n#define CV_LIMIT (37u << 20)\n"
        + "\n"
        + LIVE_TENBIT   # canvas_10bit gate (cv_dfmt_ok) used by safe_try_activate
        + "\n"
        + HOOKS_DECLS
        + "\n"
        + HOOKS_VMAP
        + "\n"
        + "static int g_cv_np = 0;   /* np_slim: scan_margin and the 64 KB np720 scanout, no netpool here */\n"
        + MAIN_ALLOC_PART1
        + "\n"
        + HOOKS_CORE
        + "\n"
        + HOOKS_VQUERY
        + "\n"
        + MAIN_ALLOC_PART2
        + "\n"
        + MAIN_SAFE_ACTIVATE
        + "\n"
        + TESTS_MAIN_C
    )
    full_c = re.sub(r"\b(0x[0-9a-fA-F]+)L\b", r"\1LL", full_c)
    full_c = re.sub(r"\b(\d+)L\b", r"\1LL", full_c)
    full_c = full_c.replace("unsigned long long", "uint64_t").replace("long long", "int64_t").replace("unsigned long", "uint64_t")
    full_c = re.sub(r"\blong\b", "int64_t", full_c)
    source.write_text(full_c, encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    clang_exe = llvm / "clang.exe"
    if clang_exe.exists():
        subprocess.run(
            [
                str(clang_exe),
                "--target=x86_64-pc-windows-msvc",
                "-O0",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fno-builtin",
                "-emit-llvm",
                "-c",
                str(source),
                "-o",
                str(bitcode),
            ],
            check=True,
        )
        subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bitcode)], check=True)
    else:
        bin_p = out / "test_lowmem_valve"
        subprocess.run(
            ["gcc", "-O0", "-Wall", "-Wextra", "-Werror", "-fno-builtin", str(source), "-o", str(bin_p)],
            check=True,
        )
        subprocess.run([str(bin_p)], check=True)


if __name__ == "__main__":
    main()
