/* Live frame capture (shot K [tier]): DEV BUILDS ONLY (#if VCFG_DEV_REMOTE).
 *
 * Captures K consecutive live generated frames (A, G, B, reset == 0) as the live canvas path produces them:
 *  - A is copied by GPU PACKET3_DMA_DATA at the start of the canvas DCB (after initial CB/L2 flush, BEFORE
 *    any canvas pass or retain_b overwrites history, and BEFORE ts[0] so governor GPU timing is unpolluted).
 *  - G (mid) and B are copied by GPU PACKET3_DMA_DATA right after the pass loop + L2 writeback (AFTER the
 *    output pass including HUD guard and retain_b, AFTER ts[count], and BEFORE the EOP completion label).
 *  - Frames with cold/hitch (reset=3) or GPU-detected pause/cut (reset!=0) are real-B copies, not generated
 *    frames: they are skipped so only genuine generated frames (reset==0) fill the K capture slots.
 *  - Zero file IO and zero CPU pixel reads on the submit/flip thread. On the IO thread, files are checksummed
 *    (IEEE CRC-32 slice-by-4) and written in 256 KiB chunks across ticks (~1-3 ms/tick) so the IO thread never
 *    stalls the game or overflows g_lgq[32]. Terminal status lines flush/bypass g_lgq so they cannot be dropped.
 *  - Staging memory is allocated ONLY when `shot` arrives, from WB_ONION DirectMemory (CPU-cached, type=0)
 *    or FlexibleMemory (0x33) ONLY when >= 64 MiB headroom stays free; refused with one log line otherwise.
 */
#pragma once
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE

#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
#include <string.h>
#include <stdio.h>

#ifndef PKT3
#define PKT3(op, nbody, st) (0xC0000000u | (((uint32_t)(nbody) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(st) << 1))
#endif

#ifndef SHOT_FRAME_INFO_DEFINED
#define SHOT_FRAME_INFO_DEFINED
typedef struct {
    uint64_t a_addr, g_addr, b_addr;
    uint32_t seq, format, dfmt, width, height, pitch, tiling_mode, tile_idx, neo;
    uint32_t a_w, a_h, a_pitch, a_tiling, a_tile_idx, a_bytes;
    uint8_t  a_layout; /* 0 = rgba (4 B/px), 1 = ycocg420 (pc-lite history) */
    uint32_t g_w, g_h, g_pitch, g_tiling, g_tile_idx, g_bytes;
    uint32_t b_w, b_h, b_pitch, b_tiling, b_tile_idx, b_bytes;
    uint32_t gov_tier, pcmode, mvmode, shadow, c2mode, cammode, egomode;
    uint32_t cold, hitch_or_cold, gmv_flags, flip_period_us, route;
    int32_t  lite_level, cv_720;
    const char *out_pass;
} ShotFrameInfo;
#endif

#define SHOT_MAX_K          8u
#define SHOT_DEFAULT_K      3u
#define SHOT_TIER_WAIT_US   20000000ull  /* 20 s max wait for governor tier > 0 */
#define SHOT_CAP_TIMEOUT_US 10000000ull  /* 10 s timeout if no generated frames arrive */
#define SHOT_GPU_TIMEOUT_US 5000000ull   /* 5 s timeout waiting for final GPU label */
#define SHOT_DM_HEADROOM    (64ull << 20)
#define SHOT_FLEX_HEADROOM  (64ull << 20)
#define SHOT_IO_CHUNK_BYTES (256u * 1024u) /* 256 KiB per IO tick: keeps IO thread <= ~2-3 ms/tick */
#define SHOT_TS_PAGE_BYTES  0x10000u       /* 64 KiB tail in staging buffer for per-frame GPU DMA timestamps */

enum {
    SHOT_IDLE      = 0u,
    SHOT_WAIT_TIER = 1u,
    SHOT_CAPTURING = 2u,
    SHOT_WAIT_GPU  = 3u,
    SHOT_WRITING   = 4u,
};

enum {
    SHOT_TRIG_IMMEDIATE    = 0u,
    SHOT_TRIG_TIER         = 1u,
    SHOT_TRIG_TIER_TIMEOUT = 2u,
};

typedef struct {
    uint32_t width, height, pitch, tiling_mode, tile_idx, bytes;
    uint8_t  layout;
} ShotPlane;

typedef struct {
    uint32_t index;
    uint32_t shot_frame;
    uint32_t seq;
    uint64_t time_us;
    uint32_t format, dfmt;
    uint32_t width, height, pitch, tiling_mode, tile_idx, neo, alt_tile;
    uint32_t gov_tier;
    int32_t  lite_level, cv_720;
    uint32_t pcmode, mvmode, shadow, c2mode, cammode, egomode;
    uint32_t cold, hitch_or_cold, reset_reason;
    uint32_t dma_us, cap_us;
    uint32_t gmv_flags;
    uint32_t hud_file_packed, hud_active_packed;
    int32_t  hud_protect;
    uint32_t flip_period_us, route;
    char     out_pass[32];
    ShotPlane plane[3];
    size_t   buf_off[3];
} ShotFrameMeta;

typedef struct {
    uint32_t k;
    int      wait_tier;
    char     title[24];
    char     req[24];
} ShotCmd;

typedef struct {
    int      active;
    uint32_t frame_i;
    uint32_t plane_p;       /* 0=a, 1=g, 2=b, 3=json */
    size_t   off;
    uint32_t crc;
    uint32_t crc_done[3];
    FILE    *fp;
    char     fname[64];
    char     path[180];
    char     tmp_path[192];
    uint64_t file_t0;
    uint64_t file_work_us;
    uint32_t saved;
    uint32_t first_idx;
    uint32_t last_idx;
} ShotWriter;

#ifndef SHOT_HOST_TEST
static inline uint64_t shot_now_us(void) { return sceKernelGetProcessTime(); }
static inline size_t shot_dm_avail(void) { return dm_avail(0x10000u); }
static inline size_t shot_flex_avail(void)
{
    size_t fa = 0;
    if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa) != 0) return 0;
    return fa;
}
static inline void *shot_alloc_dm_onion(size_t sz, long *phys_out)
{
    long phys = 0;
    void *va = NULL;
    size_t dm_sz = sceKernelGetDirectMemorySize();
    g_own_alloc++;
    int32_t r = sceKernelAllocateDirectMemory(0, (long)dm_sz, sz, 0x10000u, 0 /* WB_ONION */, &phys);
    if (r == 0) {
        r = sceKernelMapDirectMemory(&va, sz, 0x33 /* PROT_CPU_RW | PROT_GPU_RW */, 0, phys, 0x10000u);
        if (r != 0 || !va) {
            sceKernelReleaseDirectMemory(phys, sz);
            va = NULL;
        }
    }
    g_own_alloc--;
    if (va && (((uintptr_t)va & 0xFFu) != 0 || ((uintptr_t)va >> 48) != 0 || (((uintptr_t)va + sz - 1u) >> 48) != 0)) {
        g_own_alloc++;
        sceKernelMunmap(va, sz);
        sceKernelReleaseDirectMemory(phys, sz);
        g_own_alloc--;
        return NULL;
    }
    if (va && phys_out) *phys_out = phys;
    return va;
}
static inline void *shot_alloc_flex(size_t sz)
{
    void *va = NULL;
    g_own_alloc++;
    int32_t r = sceKernelMapFlexibleMemory(&va, sz, 0x33 /* PROT_CPU_RW | PROT_GPU_RW */, 0);
    g_own_alloc--;
    if (r != 0 || !va) return NULL;
    if (((uintptr_t)va & 0xFFu) != 0 || ((uintptr_t)va >> 48) != 0 || (((uintptr_t)va + sz - 1u) >> 48) != 0) {
        g_own_alloc++;
        sceKernelMunmap(va, sz);
        g_own_alloc--;
        return NULL;
    }
    return va;
}
static inline void shot_free_mem_raw(void *va, long phys, size_t sz, int is_flex)
{
    if (!va || !sz) return;
    g_own_alloc++;
    int32_t um = sceKernelMunmap(va, sz);
    if (!is_flex && um == 0) sceKernelReleaseDirectMemory(phys, sz);
    g_own_alloc--;
}
static inline void shot_fg_ready(uint32_t *w, uint32_t *h, uint32_t *pitch, int *canvas, int *fg_off, int *fault, int *mbuf)
{
    *w = g_bw; *h = g_bh; *pitch = g_pitch;
    *canvas = g_canvas_mode;
    *fg_off = __atomic_load_n(&g_fg_off, __ATOMIC_ACQUIRE);
    *fault  = __atomic_load_n(&cv_fault, __ATOMIC_ACQUIRE);
    *mbuf   = (g_work != NULL && g_mbuf_state == 1) ? 1 : 0;
}
static inline uint32_t shot_read_reset_reason(void)
{
    if (!g_work) return 0u;
    cv_np_fresh(g_work + CV_O(RESET), 12u);
    float r = *(volatile float *)(g_work + CV_O(RESET));
    return (r > 0.f && r < 1000.f) ? (uint32_t)r : 0u;
}
static inline uint32_t shot_gpu_rate(void) { return cv_rate; }
static inline uint32_t shot_cur_gov_tier(void) { return cv_gov_tier; }
static inline void shot_hud_state(uint32_t *file_p, uint32_t *act_p, int32_t *prot)
{
    *file_p = g_hud_file_packed;
    *act_p  = g_hud_packed;
    *prot   = g_cfg.hud_protect;
}
static inline const char *shot_title(void) { return g_title_id; }
/* T# alt_tile_mode (fg8_table.h): on a Neo every tiled surface uses the P16 macro-tile table (128x128 px macro tiles,
 * height aligned to 128), not the Base P8 one. g_is_neo is wrapped for canvas_live.h (main.c), so read g_t_is_neo. */
static inline uint32_t shot_t_neo(void) { return g_t_is_neo ? 1u : 0u; }
static inline void shot_unlink(const char *p) { sceKernelUnlink(p); }
static inline void shot_usleep(uint32_t us) { sceKernelUsleep(us); }
/* IO-thread-only direct log: drains g_lgq first and writes via lg_write so a shot status line can NEVER be
 * dropped by the 32-slot g_lgq ring buffer even under heavy background log bursts. */
static void shot_log_io(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void shot_log_io(const char *fmt, ...)
{
    char buf[384];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    buf[sizeof(buf) - 1u] = 0;
    lg_drain();
    lg_write(buf);
}
#define SHOT_DIR LOG_DIR
#define shot_log(...) shot_log_io(__VA_ARGS__)
#endif

/* ---- IEEE 802.3 CRC-32 (slice-by-4, IO thread only; ~50x faster than -O0 SHA-256 on Jaguar) ---- */
static uint32_t g_shot_crc_tab[4][256];
static int      g_shot_crc_ready;

static void shot_crc32_init(void)
{
    if (g_shot_crc_ready) return;
    for (uint32_t i = 0u; i < 256u; ++i) {
        uint32_t c = i;
        for (int k = 0; k < 8; ++k) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        g_shot_crc_tab[0][i] = c;
    }
    for (uint32_t i = 0u; i < 256u; ++i) {
        uint32_t c0 = g_shot_crc_tab[0][i];
        uint32_t c1 = (c0 >> 8) ^ g_shot_crc_tab[0][c0 & 0xFFu];
        uint32_t c2 = (c1 >> 8) ^ g_shot_crc_tab[0][c1 & 0xFFu];
        uint32_t c3 = (c2 >> 8) ^ g_shot_crc_tab[0][c2 & 0xFFu];
        g_shot_crc_tab[1][i] = c1;
        g_shot_crc_tab[2][i] = c2;
        g_shot_crc_tab[3][i] = c3;
    }
    g_shot_crc_ready = 1;
}

static uint32_t shot_crc32_update(uint32_t crc, const uint8_t *p, size_t n)
{
    if (!g_shot_crc_ready) shot_crc32_init();
    crc = ~crc;
    while (n >= 4u) {
        uint32_t w;
        memcpy(&w, p, 4u);
        crc ^= w;
        crc = g_shot_crc_tab[3][crc & 0xFFu] ^
              g_shot_crc_tab[2][(crc >> 8) & 0xFFu] ^
              g_shot_crc_tab[1][(crc >> 16) & 0xFFu] ^
              g_shot_crc_tab[0][(crc >> 24) & 0xFFu];
        p += 4u;
        n -= 4u;
    }
    while (n--) crc = g_shot_crc_tab[0][(crc ^ *p++) & 0xFFu] ^ (crc >> 8);
    return ~crc;
}

/* ---- Shot state ---- */
static volatile uint32_t g_shot_state;
static volatile uint32_t g_shot_in_build;
static volatile uint32_t g_shot_want_k;
static volatile uint32_t g_shot_captured;
static volatile uint32_t g_shot_inflight_seq;
static volatile uint32_t *volatile g_shot_inflight_label;
static volatile uint32_t g_shot_trigger;
static volatile uint32_t g_shot_start_tier;
static volatile uint32_t g_shot_start_logged;
static volatile uint64_t g_shot_cmd_t;
static volatile uint64_t g_shot_start_t;
static volatile uint64_t g_shot_cap_t;       /* last accepted generated frame (reset==0), governs 10 s cap timeout */
static volatile uint64_t g_shot_sub_t;       /* last submitted frame, governs 5 s GPU timeout + frame ms */
static volatile uint32_t g_shot_submit_err;
static volatile uint32_t g_shot_skipped_reset;
static volatile uint32_t g_shot_last_skip_seq;
static volatile uint32_t g_shot_last_skip_reason;
static volatile uint32_t g_shot_last_skip_tier;

static uint8_t *g_shot_mem;
static long     g_shot_phys;
static size_t   g_shot_mem_sz;
static size_t   g_shot_plane_stride;
static size_t   g_shot_ts_off;
static int      g_shot_mem_is_flex;
static uint32_t g_shot_next_n;
static uint32_t g_shot_logged_frames;
static uint32_t g_shot_logged_skips;
static char     g_shot_req[24];
static ShotFrameMeta g_shot_meta[SHOT_MAX_K];
static ShotWriter    g_shot_wr;

static const char *shot_trigger_name(uint32_t trig)
{
    return trig == SHOT_TRIG_TIER ? "tier" : trig == SHOT_TRIG_TIER_TIMEOUT ? "tier_timeout" : "immediate";
}

/* Parse the argument string after "shot " (e.g. "CUSA08519 3 tier req=a1b2c3d4").
 * Returns:
 *   0  ok
 *  -1  wrong title (out->title filled with token 0 if present)
 *  -2  bad K / invalid argument syntax
 */
static int shot_parse_args(const char *arg, const char *expected_title, ShotCmd *out)
{
    memset(out, 0, sizeof(*out));
    out->k = SHOT_DEFAULT_K;
    snprintf(out->req, sizeof(out->req), "%s", "none");
    if (!arg) return -2;

    const char *p = arg;
    int got_title = 0, got_k = 0, got_tier = 0, got_req = 0;
    while (*p) {
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        if (!*p) break;
        const char *s = p;
        while (*p && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') p++;
        size_t len = (size_t)(p - s);
        if (!got_title) {
            size_t cp = len < sizeof(out->title) - 1u ? len : sizeof(out->title) - 1u;
            memcpy(out->title, s, cp);
            out->title[cp] = 0;
            got_title = 1;
            if (!expected_title || strcmp(out->title, expected_title) != 0) return -1;
            continue;
        }
        if (len == 4u && memcmp(s, "tier", 4) == 0) {
            if (got_tier) return -2;
            out->wait_tier = 1;
            got_tier = 1;
            continue;
        }
        if (len > 4u && memcmp(s, "req=", 4) == 0) {
            if (got_req) return -2;
            size_t rlen = len - 4u;
            if (rlen == 0u || rlen >= sizeof(out->req)) return -2;
            for (size_t i = 0; i < rlen; ++i) {
                char c = s[4u + i];
                int ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_' || c == '-';
                if (!ok) return -2;
            }
            memcpy(out->req, s + 4u, rlen);
            out->req[rlen] = 0;
            got_req = 1;
            continue;
        }
        /* Numeric K (1..SHOT_MAX_K) */
        if (got_k || len > 3u) return -2;
        uint32_t v = 0;
        for (size_t i = 0; i < len; ++i) {
            if (s[i] < '0' || s[i] > '9') return -2;
            v = v * 10u + (uint32_t)(s[i] - '0');
        }
        if (v < 1u || v > SHOT_MAX_K) return -2;
        out->k = v;
        got_k = 1;
    }
    if (!got_title) return -1;
    return 0;
}

static void shot_writer_cleanup(void)
{
    if (g_shot_wr.fp) {
        fclose(g_shot_wr.fp);
        g_shot_wr.fp = NULL;
    }
    if (g_shot_wr.tmp_path[0]) {
        shot_unlink(g_shot_wr.tmp_path);
    }
    memset(&g_shot_wr, 0, sizeof(g_shot_wr));
}

static void shot_free_mem(void)
{
    uint8_t *va = g_shot_mem;
    long phys = g_shot_phys;
    size_t sz = g_shot_mem_sz;
    int fl = g_shot_mem_is_flex;
    g_shot_mem = NULL;
    g_shot_phys = 0;
    g_shot_mem_sz = 0;
    g_shot_plane_stride = 0;
    g_shot_ts_off = 0;
    g_shot_mem_is_flex = 0;
    if (va && sz) shot_free_mem_raw(va, phys, sz, fl);
}

static int shot_quiesce_build(void)
{
    for (int i = 0; i < 200; ++i) {
        if (__atomic_load_n(&g_shot_in_build, __ATOMIC_SEQ_CST) == 0u) return 1;
        shot_usleep(1000u);
    }
    return __atomic_load_n(&g_shot_in_build, __ATOMIC_SEQ_CST) == 0u;
}

static void shot_reset_idle(int free_buf)
{
    __atomic_store_n(&g_shot_state, SHOT_IDLE, __ATOMIC_SEQ_CST);
    int quiet = shot_quiesce_build();
    shot_writer_cleanup();
    __atomic_store_n(&g_shot_inflight_seq, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_inflight_label, (volatile uint32_t *)NULL, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_captured, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_want_k, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_submit_err, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_skipped_reset, 0u, __ATOMIC_RELEASE);
    g_shot_logged_frames = 0u;
    g_shot_logged_skips = 0u;
    if (free_buf && quiet) {
        shot_free_mem();
    } else {
        /* GPU or flip thread may still hold VA after ambiguous error/timeout: drop pointer, never unmap */
        g_shot_mem = NULL;
        g_shot_phys = 0;
        g_shot_mem_sz = 0;
        g_shot_plane_stride = 0;
        g_shot_ts_off = 0;
        g_shot_mem_is_flex = 0;
    }
}

static void shot_handle_cmd(const char *arg, uint64_t now)
{
    ShotCmd c;
    int pr = shot_parse_args(arg, shot_title(), &c);
    if (pr == -1) {
        shot_log("REMOTE: 'shot' is for '%s', not for this game: not obeyed\n", c.title);
        return;
    }
    if (pr != 0) {
        shot_log("REMOTE: shot refused req=%s: invalid arguments '%s' (expected: shot <TITLE> [1..8] [tier] [req=<id>])\n",
                 c.req, arg ? arg : "");
        return;
    }
    uint32_t st = __atomic_load_n(&g_shot_state, __ATOMIC_ACQUIRE);
    if (st != SHOT_IDLE) {
        shot_log("REMOTE: shot refused req=%s: capture already in progress (state %u)\n", c.req, st);
        return;
    }
    uint32_t bw = 0, bh = 0, pitch = 0;
    int canvas_on = 0, fg_off = 0, fault = 0, mbuf_ok = 0;
    shot_fg_ready(&bw, &bh, &pitch, &canvas_on, &fg_off, &fault, &mbuf_ok);
    if (!canvas_on || fg_off || fault != 0 || !mbuf_ok || bw != 1920u || bh != 1080u || pitch < 1920u) {
        shot_log("REMOTE: shot refused req=%s: frame generation is not active (canvas=%d fg_off=%d fault=%d mbuf=%d %ux%u pitch=%u)\n",
                 c.req, canvas_on, fg_off, fault, mbuf_ok, bw, bh, pitch);
        return;
    }

    /* Neo: a tiled plane spans pitch * align128(h) * 4 (alt_tile_mode macro tiles), Base: align64 */
    size_t h_al = shot_t_neo() ? (((size_t)bh + 127u) & ~(size_t)127u) : (((size_t)bh + 63u) & ~(size_t)63u);
    size_t plane_bytes = (size_t)pitch * h_al * 4u;
    size_t plane_stride = (plane_bytes + 0xFFFFu) & ~(size_t)0xFFFFu;
    if (plane_stride < 0x800000u) plane_stride = 0x800000u;
    size_t ts_off = (size_t)c.k * 3u * plane_stride;
    size_t need = ts_off + SHOT_TS_PAGE_BYTES;

    size_t dm_free = shot_dm_avail();
    size_t flex_free = shot_flex_avail();
    int dm_ok = dm_free >= need + SHOT_DM_HEADROOM;
    int flex_ok = flex_free >= need + SHOT_FLEX_HEADROOM;
    if (!dm_ok && !flex_ok) {
        shot_log("REMOTE: shot refused req=%s: insufficient memory (need %zu MB, dm_free %zu MB, flex_free %zu MB, headroom 64 MB)\n",
                 c.req, need >> 20, dm_free >> 20, flex_free >> 20);
        return;
    }

    void *va = NULL;
    long phys = 0;
    int is_flex = 0;
    if (dm_ok && (!flex_ok || dm_free >= flex_free)) {
        va = shot_alloc_dm_onion(need, &phys);
        if (!va && flex_ok) { va = shot_alloc_flex(need); is_flex = 1; }
    } else {
        va = shot_alloc_flex(need);
        is_flex = 1;
        if (!va && dm_ok) { va = shot_alloc_dm_onion(need, &phys); is_flex = 0; }
    }
    if (!va) {
        shot_log("REMOTE: shot refused req=%s: staging allocation failed (need %zu MB, dm_free %zu MB, flex_free %zu MB)\n",
                 c.req, need >> 20, dm_free >> 20, flex_free >> 20);
        return;
    }

    shot_crc32_init();
    memset(&g_shot_wr, 0, sizeof(g_shot_wr));
    g_shot_mem = (uint8_t *)va;
    g_shot_phys = phys;
    g_shot_mem_sz = need;
    g_shot_plane_stride = plane_stride;
    g_shot_ts_off = ts_off;
    g_shot_mem_is_flex = is_flex;
    g_shot_logged_frames = 0u;
    g_shot_logged_skips = 0u;
    snprintf(g_shot_req, sizeof(g_shot_req), "%s", c.req);
    __atomic_store_n(&g_shot_want_k, c.k, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_captured, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_inflight_seq, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_inflight_label, (volatile uint32_t *)NULL, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_submit_err, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_skipped_reset, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_trigger, c.wait_tier ? SHOT_TRIG_TIER : SHOT_TRIG_IMMEDIATE, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_start_logged, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_cmd_t, now, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_start_t, now, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_cap_t, now, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_sub_t, now, __ATOMIC_RELEASE);
    __atomic_store_n(&g_shot_state, c.wait_tier ? SHOT_WAIT_TIER : SHOT_CAPTURING, __ATOMIC_RELEASE);

    shot_log("REMOTE: shot armed req=%s K=%u wait_tier=%d mem=%s %zu MB (dm_free=%zu MB, flex_free=%zu MB)\n",
             g_shot_req, c.k, c.wait_tier, is_flex ? "flex" : "dm_onion", need >> 20, dm_free >> 20, flex_free >> 20);
}

/* ---- GPU DCB DMA_DATA + timestamp helpers (called from canvas_build_locked on flip/submit thread; ZERO file IO) ---- */
static uint32_t *shot_emit_ts(uint32_t *p, uint32_t *end, uint64_t addr)
{
    if (p + 6 > end) return NULL;
    *p++ = PKT3(0x47, 5, 0);
    *p++ = 0x00000528u;
    *p++ = (uint32_t)addr;
    *p++ = 0x60000000u | ((uint32_t)(addr >> 32) & 0xFFFFu);
    *p++ = 0u;
    *p++ = 0u;
    return p;
}

static uint32_t *shot_emit_dma(uint32_t *p, uint32_t *end, uint64_t src, uint64_t dst, uint32_t bytes)
{
    const uint32_t chunk_max = 0x100000u; /* 1 MiB per packet (< 21-bit limit 0x1FFFFF) */
    while (bytes) {
        if (p + 7 > end) return NULL;
        uint32_t n = bytes > chunk_max ? chunk_max : bytes;
        *p++ = PKT3(0x50, 6, 0);                              /* PACKET3_DMA_DATA */
        *p++ = 0x80000000u;                                   /* CP_SYNC=1, SRC_SEL=0 (mem), DST_SEL=0 (mem), ENGINE=ME */
        *p++ = (uint32_t)src;
        *p++ = (uint32_t)(src >> 32) & 0xFFFFu;
        *p++ = (uint32_t)dst;
        *p++ = (uint32_t)(dst >> 32) & 0xFFFFu;
        *p++ = 0x40000000u | (n & 0x1FFFFFu);                 /* RAW_WAIT=1 */
        src += n;
        dst += n;
        bytes -= n;
    }
    return p;
}

/* Bytes to copy for one plane. On a Neo a tiled plane (tile index != 8, alt_tile_mode) spans pitch * align128(h) * 4;
 * canvas_live.h passes the align64-based size (0x7F8000 at 1080p), which loses the last macro-tile row (rows 1024-1079).
 * Raised to the full footprint, capped by the plane stride. Base PS4 and linear planes: the size as passed. */
static uint32_t shot_plane_copy_bytes(uint32_t bytes, uint32_t pitch, uint32_t h, uint32_t tiling, uint32_t tile_idx,
                                      uint8_t layout)
{
    if (!shot_t_neo() || tiling == 1u || tile_idx == 8u || layout != 0u) return bytes;
    size_t full = (size_t)pitch * (((size_t)h + 127u) & ~(size_t)127u) * 4u;
    if (full > g_shot_plane_stride) full = g_shot_plane_stride;
    return full > bytes ? (uint32_t)full : bytes;
}

static void shot_note_skip(uint32_t seq, uint32_t reason, uint32_t tier)
{
    __atomic_store_n(&g_shot_last_skip_seq, seq, __ATOMIC_RELAXED);
    __atomic_store_n(&g_shot_last_skip_reason, reason, __ATOMIC_RELAXED);
    __atomic_store_n(&g_shot_last_skip_tier, tier, __ATOMIC_RELAXED);
    __atomic_add_fetch(&g_shot_skipped_reset, 1u, __ATOMIC_RELEASE);
}

static uint32_t *shot_emit_pre(uint32_t *p, uint32_t *dcb_end, const ShotFrameInfo *fi, int *active_out)
{
    *active_out = 0;
    __atomic_add_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
    uint32_t st = __atomic_load_n(&g_shot_state, __ATOMIC_SEQ_CST);
    if (st != SHOT_WAIT_TIER && st != SHOT_CAPTURING) {
        __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
        return p;
    }
    if (__atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE) != 0u) {
        __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
        return p;
    }
    uint8_t *mem = g_shot_mem;
    if (!mem) {
        __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
        return p;
    }

    uint64_t now = shot_now_us();
    if (st == SHOT_WAIT_TIER) {
        if (fi->gov_tier > 0u) {
            __atomic_store_n(&g_shot_trigger, SHOT_TRIG_TIER, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_start_tier, fi->gov_tier, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_start_t, now, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_cap_t, now, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_state, SHOT_CAPTURING, __ATOMIC_RELEASE);
            st = SHOT_CAPTURING;
        } else if (now >= g_shot_cmd_t && (now - g_shot_cmd_t) >= SHOT_TIER_WAIT_US) {
            __atomic_store_n(&g_shot_trigger, SHOT_TRIG_TIER_TIMEOUT, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_start_tier, fi->gov_tier, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_start_t, now, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_cap_t, now, __ATOMIC_RELEASE);
            __atomic_store_n(&g_shot_state, SHOT_CAPTURING, __ATOMIC_RELEASE);
            st = SHOT_CAPTURING;
        } else {
            __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
            return p;
        }
    }

    /* Skip host-forced real-B copies (cold or hitch => cut_pause sets reset=3): never copy or save as G. */
    if (fi->cold != 0u || fi->hitch_or_cold != 0u) {
        shot_note_skip(fi->seq, 3u, fi->gov_tier);
        __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
        return p;
    }

    uint32_t idx = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
    uint32_t want = __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE);
    if (idx >= want || idx >= SHOT_MAX_K ||
        !fi->a_addr || !fi->g_addr || !fi->b_addr ||
        (fi->a_addr & 3ull) || (fi->g_addr & 3ull) || (fi->b_addr & 3ull) ||
        !fi->a_bytes || !fi->g_bytes || !fi->b_bytes ||
        fi->a_bytes > g_shot_plane_stride || fi->g_bytes > g_shot_plane_stride || fi->b_bytes > g_shot_plane_stride) {
        __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
        return p;
    }

    if (idx == 0u && __atomic_load_n(&g_shot_trigger, __ATOMIC_ACQUIRE) == SHOT_TRIG_IMMEDIATE) {
        __atomic_store_n(&g_shot_start_tier, fi->gov_tier, __ATOMIC_RELEASE);
        __atomic_store_n(&g_shot_start_t, now, __ATOMIC_RELEASE);
    }

    ShotFrameMeta *m = &g_shot_meta[idx];
    memset(m, 0, sizeof(*m));
    m->index = g_shot_next_n + idx;
    m->shot_frame = idx;
    m->seq = fi->seq;
    m->time_us = now;
    m->format = fi->format;
    m->dfmt = fi->dfmt;
    m->width = fi->width;
    m->height = fi->height;
    m->pitch = fi->pitch;
    m->tiling_mode = fi->tiling_mode;
    m->tile_idx = fi->tile_idx;
    m->neo = fi->neo;
    m->alt_tile = (shot_t_neo() && fi->tile_idx != 8u) ? 1u : 0u;
    m->gov_tier = fi->gov_tier;
    m->lite_level = fi->lite_level;
    m->cv_720 = fi->cv_720;
    m->pcmode = fi->pcmode;
    m->mvmode = fi->mvmode;
    m->shadow = fi->shadow;
    m->c2mode = fi->c2mode;
    m->cammode = fi->cammode;
    m->egomode = fi->egomode;
    m->cold = fi->cold;
    m->hitch_or_cold = fi->hitch_or_cold;
    m->gmv_flags = fi->gmv_flags;
    shot_hud_state(&m->hud_file_packed, &m->hud_active_packed, &m->hud_protect);
    m->flip_period_us = fi->flip_period_us;
    m->route = fi->route;
    snprintf(m->out_pass, sizeof(m->out_pass), "%s", fi->out_pass ? fi->out_pass : "unknown");

    m->plane[0].width = fi->a_w; m->plane[0].height = fi->a_h; m->plane[0].pitch = fi->a_pitch;
    m->plane[0].tiling_mode = fi->a_tiling; m->plane[0].tile_idx = fi->a_tile_idx;
    m->plane[0].bytes = shot_plane_copy_bytes(fi->a_bytes, fi->a_pitch, fi->a_h, fi->a_tiling, fi->a_tile_idx, fi->a_layout);
    m->plane[0].layout = fi->a_layout;

    m->plane[1].width = fi->g_w; m->plane[1].height = fi->g_h; m->plane[1].pitch = fi->g_pitch;
    m->plane[1].tiling_mode = fi->g_tiling; m->plane[1].tile_idx = fi->g_tile_idx;
    m->plane[1].bytes = shot_plane_copy_bytes(fi->g_bytes, fi->g_pitch, fi->g_h, fi->g_tiling, fi->g_tile_idx, 0u);
    m->plane[1].layout = 0u;

    m->plane[2].width = fi->b_w; m->plane[2].height = fi->b_h; m->plane[2].pitch = fi->b_pitch;
    m->plane[2].tiling_mode = fi->b_tiling; m->plane[2].tile_idx = fi->b_tile_idx;
    m->plane[2].bytes = shot_plane_copy_bytes(fi->b_bytes, fi->b_pitch, fi->b_h, fi->b_tiling, fi->b_tile_idx, 0u);
    m->plane[2].layout = 0u;

    size_t base_off = (size_t)idx * 3u * g_shot_plane_stride;
    m->buf_off[0] = base_off + 0u * g_shot_plane_stride;
    m->buf_off[1] = base_off + 1u * g_shot_plane_stride;
    m->buf_off[2] = base_off + 2u * g_shot_plane_stride;

    uint8_t *ts_ptr = mem + g_shot_ts_off + (size_t)idx * 32u;
    memset(ts_ptr, 0, 32u);
    uint64_t ts_addr = (uint64_t)(uintptr_t)ts_ptr;

    uint32_t *p0 = p;
    uint64_t dst_a = (uint64_t)(uintptr_t)(mem + m->buf_off[0]);
    p = shot_emit_ts(p, dcb_end, ts_addr + 0u);
    if (!p) { __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST); return p0; }
    p = shot_emit_dma(p, dcb_end, fi->a_addr, dst_a, m->plane[0].bytes);
    if (!p) { __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST); return p0; }
    p = shot_emit_ts(p, dcb_end, ts_addr + 8u);
    if (!p) { __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST); return p0; }

    *active_out = 1;
    return p;
}

static uint32_t *shot_emit_post(uint32_t *p, uint32_t *dcb_end, const ShotFrameInfo *fi, int *active_io)
{
    if (!*active_io) return p;
    uint32_t idx = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
    uint8_t *mem = g_shot_mem;
    if (!mem || idx >= SHOT_MAX_K) { *active_io = 0; return p; }

    ShotFrameMeta *m = &g_shot_meta[idx];
    if (fi->out_pass && fi->out_pass[0]) snprintf(m->out_pass, sizeof(m->out_pass), "%s", fi->out_pass);

    uint64_t ts_addr = (uint64_t)(uintptr_t)(mem + g_shot_ts_off + (size_t)idx * 32u);
    uint32_t *p0 = p;
    if (p + 33 > dcb_end) { *active_io = 0; return p0; }
    p = shot_emit_ts(p, dcb_end, ts_addr + 16u);
    if (!p) { *active_io = 0; return p0; }
    /* Flush GPU L2 writeback + K$/L1 invalidate so DMA_DATA reads the freshly written mid (G) and B from DRAM. */
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1u; *p++ = 0u; *p++ = 0u; *p++ = 0u; *p++ = 0x0Au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1u; *p++ = 0u; *p++ = 0u; *p++ = 0u; *p++ = 0x0Au;

    uint64_t dst_g = (uint64_t)(uintptr_t)(mem + m->buf_off[1]);
    uint64_t dst_b = (uint64_t)(uintptr_t)(mem + m->buf_off[2]);
    p = shot_emit_dma(p, dcb_end - 13, fi->g_addr, dst_g, m->plane[1].bytes);
    if (!p) { *active_io = 0; return p0; }
    p = shot_emit_dma(p, dcb_end - 13, fi->b_addr, dst_b, m->plane[2].bytes);
    if (!p) { *active_io = 0; return p0; }
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1u; *p++ = 0u; *p++ = 0u; *p++ = 0u; *p++ = 0x0Au;
    p = shot_emit_ts(p, dcb_end, ts_addr + 24u);
    if (!p) { *active_io = 0; return p0; }
    return p;
}

static void shot_on_build_abort(int *active_io)
{
    if (*active_io) {
        *active_io = 0;
        __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
    }
}

static void shot_on_submit(uint32_t seq, volatile uint32_t *label, int active)
{
    if (active) {
        uint32_t st = __atomic_load_n(&g_shot_state, __ATOMIC_ACQUIRE);
        if (st == SHOT_CAPTURING) {
            uint32_t idx = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
            uint32_t want = __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE);
            __atomic_store_n(&g_shot_inflight_label, label, __ATOMIC_RELAXED);
            __atomic_store_n(&g_shot_sub_t, shot_now_us(), __ATOMIC_RELAXED);
            __atomic_store_n(&g_shot_inflight_seq, seq, __ATOMIC_RELEASE);
            if (idx + 1u >= want) {
                __atomic_store_n(&g_shot_state, SHOT_WAIT_GPU, __ATOMIC_RELEASE);
            }
        }
    }
    __atomic_sub_fetch(&g_shot_in_build, 1u, __ATOMIC_SEQ_CST);
}

static void shot_on_gpu_done(uint32_t seq, uint32_t reset_reason)
{
    if (!seq) return;
    uint32_t expected = seq;
    if (!__atomic_compare_exchange_n(&g_shot_inflight_seq, &expected, 0u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return;
    uint32_t idx = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
    uint32_t want = __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE);
    __atomic_store_n(&g_shot_inflight_label, (volatile uint32_t *)NULL, __ATOMIC_RELEASE);

    /* Real-B copy (reset != 0: pause=1, cut=2, host=3): discard this slot and keep waiting for a generated frame. */
    if (reset_reason != 0u) {
        uint32_t tier = (idx < SHOT_MAX_K) ? g_shot_meta[idx].gov_tier : 0u;
        shot_note_skip(seq, reset_reason, tier);
        uint32_t wg = SHOT_WAIT_GPU;
        __atomic_compare_exchange_n(&g_shot_state, &wg, SHOT_CAPTURING, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return;
    }

    uint64_t now = shot_now_us();
    if (idx < SHOT_MAX_K) {
        ShotFrameMeta *m = &g_shot_meta[idx];
        m->reset_reason = 0u;
        uint64_t st_t = __atomic_load_n(&g_shot_sub_t, __ATOMIC_ACQUIRE);
        m->cap_us = (now > st_t) ? (uint32_t)(now - st_t) : 0u;
        if (g_shot_mem) {
            volatile uint64_t *ts = (volatile uint64_t *)(g_shot_mem + g_shot_ts_off + (size_t)idx * 32u);
            uint64_t ticks = 0ull;
            if (ts[1] > ts[0]) ticks += ts[1] - ts[0];
            if (ts[3] > ts[2]) ticks += ts[3] - ts[2];
            uint32_t rate = shot_gpu_rate();
            m->dma_us = (rate > 0u) ? (uint32_t)((ticks * 1000ull) / (uint64_t)rate) : 0u;
        }
    }
    __atomic_store_n(&g_shot_cap_t, now, __ATOMIC_RELEASE);
    uint32_t next = idx + 1u;
    __atomic_store_n(&g_shot_captured, next, __ATOMIC_RELEASE);
    if (next >= want) {
        __atomic_store_n(&g_shot_state, SHOT_WRITING, __ATOMIC_RELEASE);
    }
}

static void shot_on_submit_error(void)
{
    if (__atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE) != 0u) {
        __atomic_store_n(&g_shot_submit_err, 1u, __ATOMIC_RELEASE);
    }
}

/* ---- IO thread chunked file writing + dev logging + timeouts + cleanup ---- */
static int shot_write_atomic(const char *path, const void *data, size_t size)
{
    char tmp[192];
    int tn = snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    if (tn <= 0 || (size_t)tn >= sizeof(tmp)) return 0;
    FILE *f = fopen(tmp, "wb");
    if (!f) return 0;
    int ok = (size == 0u) || (fwrite(data, 1, size, f) == size);
    if (fflush(f) != 0) ok = 0;
    if (fclose(f) != 0) ok = 0;
    if (ok && rename(tmp, path) != 0) ok = 0;
    if (!ok) shot_unlink(tmp);
    return ok;
}

static int shot_format_json(char *buf, size_t cap, const ShotFrameMeta *m, uint32_t want_k,
                            const char *title, const char *req, uint32_t trig, int is_flex,
                            const uint32_t crc[3])
{
    return snprintf(buf, cap,
        "{\n"
        "\"schema\":1,\"title\":\"%s\",\"req\":\"%s\",\"index\":%u,\"shot_frame\":%u,\"shot_count\":%u,\n"
        "\"trigger\":\"%s\",\"seq\":%u,\"time_us\":%llu,\"dma_us\":%u,\"cap_us\":%u,\n"
        "\"format\":%u,\"format_hex\":\"0x%08x\",\"dfmt\":%u,\n"
        "\"width\":%u,\"height\":%u,\"pitch\":%u,\"tiling_mode\":%u,\"tile_idx\":%u,\"neo\":%u,\"alt_tile\":%u,\n"
        "\"out_pass\":\"%s\",\"gov_tier\":%u,\"lite_level\":%d,\"cv_720\":%d,\n"
        "\"pcmode\":%u,\"mvmode\":%u,\"shadow\":%u,\"c2mode\":%u,\"cammode\":%u,\"egomode\":%u,\n"
        "\"cold\":%u,\"hitch_or_cold\":%u,\"reset_reason\":%u,\n"
        "\"gmv_flags\":%u,\"hud_file_packed\":%u,\"hud_active_packed\":%u,\"hud_protect\":%d,\n"
        "\"flip_period_us\":%u,\"route\":%u,\"mem_source\":\"%s\",\n"
        "\"planes\":{\n"
        "  \"a\":{\"width\":%u,\"height\":%u,\"pitch\":%u,\"tiling_mode\":%u,\"tile_idx\":%u,\"layout\":\"%s\",\"bytes\":%u,\"crc32\":\"%08x\"},\n"
        "  \"g\":{\"width\":%u,\"height\":%u,\"pitch\":%u,\"tiling_mode\":%u,\"tile_idx\":%u,\"layout\":\"%s\",\"bytes\":%u,\"crc32\":\"%08x\"},\n"
        "  \"b\":{\"width\":%u,\"height\":%u,\"pitch\":%u,\"tiling_mode\":%u,\"tile_idx\":%u,\"layout\":\"%s\",\"bytes\":%u,\"crc32\":\"%08x\"}\n"
        "}\n"
        "}\n",
        title, req, m->index, m->shot_frame, want_k,
        shot_trigger_name(trig), m->seq, (unsigned long long)m->time_us, m->dma_us, m->cap_us,
        m->format, m->format, m->dfmt,
        m->width, m->height, m->pitch, m->tiling_mode, m->tile_idx, m->neo, m->alt_tile,
        m->out_pass, m->gov_tier, m->lite_level, m->cv_720,
        m->pcmode, m->mvmode, m->shadow, m->c2mode, m->cammode, m->egomode,
        m->cold, m->hitch_or_cold, m->reset_reason,
        m->gmv_flags, m->hud_file_packed, m->hud_active_packed, m->hud_protect,
        m->flip_period_us, m->route, is_flex ? "flex" : "dm_onion",
        m->plane[0].width, m->plane[0].height, m->plane[0].pitch, m->plane[0].tiling_mode, m->plane[0].tile_idx,
        m->plane[0].layout ? "ycocg420" : "rgba", m->plane[0].bytes, crc[0],
        m->plane[1].width, m->plane[1].height, m->plane[1].pitch, m->plane[1].tiling_mode, m->plane[1].tile_idx,
        "rgba", m->plane[1].bytes, crc[1],
        m->plane[2].width, m->plane[2].height, m->plane[2].pitch, m->plane[2].tiling_mode, m->plane[2].tile_idx,
        "rgba", m->plane[2].bytes, crc[2]);
}

static void shot_log_started_once(void)
{
    if (__atomic_exchange_n(&g_shot_start_logged, 1u, __ATOMIC_ACQ_REL)) return;
    uint32_t trig = __atomic_load_n(&g_shot_trigger, __ATOMIC_ACQUIRE);
    uint32_t tier = __atomic_load_n(&g_shot_start_tier, __ATOMIC_ACQUIRE);
    uint64_t t0 = __atomic_load_n(&g_shot_cmd_t, __ATOMIC_ACQUIRE);
    uint64_t ts = __atomic_load_n(&g_shot_start_t, __ATOMIC_ACQUIRE);
    uint32_t wait_ms = (ts > t0) ? (uint32_t)((ts - t0) / 1000ull) : 0u;
    shot_log("REMOTE: shot started req=%s trigger=%s tier=%u wait_ms=%u K=%u\n",
             g_shot_req, shot_trigger_name(trig), tier, wait_ms,
             __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE));
}

static void shot_log_progress(void)
{
    uint32_t want = __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE);
    uint32_t cap = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
    while (g_shot_logged_frames < cap && g_shot_logged_frames < SHOT_MAX_K) {
        const ShotFrameMeta *m = &g_shot_meta[g_shot_logged_frames];
        shot_log("REMOTE: shot frame req=%s %u/%u idx=%u seq=%u out=%s tier=%u reset=%u dma_ms=%.2f ms=%.2f\n",
                 g_shot_req, g_shot_logged_frames + 1u, want, m->index, m->seq, m->out_pass,
                 m->gov_tier, m->reset_reason, (double)m->dma_us / 1000.0, (double)m->cap_us / 1000.0);
        g_shot_logged_frames++;
    }
    uint32_t sk = __atomic_load_n(&g_shot_skipped_reset, __ATOMIC_ACQUIRE);
    if (sk > g_shot_logged_skips) {
        g_shot_logged_skips = sk;
        if (sk <= 5u || (sk % 30u) == 0u) {
            shot_log("REMOTE: shot skip req=%s seq=%u tier=%u reset=%u (real-B copy, skipped=%u)\n",
                     g_shot_req,
                     __atomic_load_n(&g_shot_last_skip_seq, __ATOMIC_RELAXED),
                     __atomic_load_n(&g_shot_last_skip_tier, __ATOMIC_RELAXED),
                     __atomic_load_n(&g_shot_last_skip_reason, __ATOMIC_RELAXED), sk);
        }
    }
}

static void shot_write_abort(const char *err_path, uint32_t saved, uint32_t n)
{
    char req_cp[24];
    char path_cp[180];
    snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
    snprintf(path_cp, sizeof(path_cp), "%s", (err_path && err_path[0]) ? err_path : "unknown");
    if (saved > 0u) g_shot_next_n = g_shot_wr.last_idx + 1u;
    shot_reset_idle(1);
    shot_log("REMOTE: shot aborted req=%s: write error on %s (saved=%u/%u)\n", req_cp, path_cp, saved, n);
}

/* Executes at most ONE bounded IO step (~256 KiB chunk OR file close/rename OR 1 KB JSON) per tick. */
static void shot_write_step(uint64_t now)
{
    static const char *const parts[3] = { "a", "g", "b" };
    shot_log_started_once();
    shot_log_progress();

    uint32_t n = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
    uint32_t want = __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE);
    if (!g_shot_mem || n == 0u) {
        shot_write_abort("staging", 0u, n);
        return;
    }

    if (!g_shot_wr.active) {
        memset(&g_shot_wr, 0, sizeof(g_shot_wr));
        g_shot_wr.active = 1;
    }

    if (g_shot_wr.frame_i >= n || g_shot_wr.frame_i >= SHOT_MAX_K) {
        uint32_t saved = g_shot_wr.saved;
        uint32_t first_idx = g_shot_wr.first_idx;
        uint32_t last_idx = g_shot_wr.last_idx;
        uint32_t trig = __atomic_load_n(&g_shot_trigger, __ATOMIC_ACQUIRE);
        uint32_t stier = __atomic_load_n(&g_shot_start_tier, __ATOMIC_ACQUIRE);
        char req_cp[24];
        snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
        if (saved > 0u) g_shot_next_n = last_idx + 1u;
        shot_reset_idle(1);
        shot_log("REMOTE: shot done req=%s saved=%u first=%u last=%u trigger=%s tier=%u dir=%s\n",
                 req_cp, saved, first_idx, last_idx, shot_trigger_name(trig), stier, SHOT_DIR);
        return;
    }

    const ShotFrameMeta *m = &g_shot_meta[g_shot_wr.frame_i];
    const char *title = shot_title();

    if (g_shot_wr.plane_p < 3u) {
        uint32_t p = g_shot_wr.plane_p;
        size_t total = (size_t)m->plane[p].bytes;

        /* Step 1: open file & write first chunk (<= 256 KiB) */
        if (!g_shot_wr.fp) {
            snprintf(g_shot_wr.fname, sizeof(g_shot_wr.fname), "shot-%s-%u-%s.raw", title, m->index, parts[p]);
            int pn = snprintf(g_shot_wr.path, sizeof(g_shot_wr.path), SHOT_DIR "/%s", g_shot_wr.fname);
            int tn = snprintf(g_shot_wr.tmp_path, sizeof(g_shot_wr.tmp_path), "%s.tmp", g_shot_wr.path);
            if (pn <= 0 || (size_t)pn >= sizeof(g_shot_wr.path) || tn <= 0 || (size_t)tn >= sizeof(g_shot_wr.tmp_path)) {
                shot_write_abort(g_shot_wr.fname, g_shot_wr.saved, n);
                return;
            }
            shot_log("REMOTE: shot write start req=%s file=%s bytes=%u\n", g_shot_req, g_shot_wr.fname, m->plane[p].bytes);
            g_shot_wr.file_t0 = now;
            g_shot_wr.file_work_us = 0ull;
            g_shot_wr.off = 0u;
            g_shot_wr.crc = 0u;
            uint64_t wt0 = shot_now_us();
            g_shot_wr.fp = fopen(g_shot_wr.tmp_path, "wb");
            uint64_t wt1 = shot_now_us();
            if (wt1 > wt0) g_shot_wr.file_work_us += (wt1 - wt0);
            if (!g_shot_wr.fp) {
                shot_write_abort(g_shot_wr.path, g_shot_wr.saved, n);
                return;
            }
        }

        /* Step 2: checksum + write at most one 256 KiB chunk per tick */
        if (g_shot_wr.off < total) {
            uint64_t wt0 = shot_now_us();
            size_t rem = total - g_shot_wr.off;
            size_t chunk = rem > SHOT_IO_CHUNK_BYTES ? SHOT_IO_CHUNK_BYTES : rem;
            const uint8_t *src = g_shot_mem + m->buf_off[p] + g_shot_wr.off;
            g_shot_wr.crc = shot_crc32_update(g_shot_wr.crc, src, chunk);
            size_t nw = fwrite(src, 1, chunk, g_shot_wr.fp);
            uint64_t wt1 = shot_now_us();
            if (wt1 > wt0) g_shot_wr.file_work_us += (wt1 - wt0);
            if (nw != chunk) {
                shot_write_abort(g_shot_wr.path, g_shot_wr.saved, n);
                return;
            }
            g_shot_wr.off += chunk;
            return; /* Yield back to io_thread (lg_drain + sleep) before next chunk or finalize */
        }

        /* Step 3: finalize (fflush + fclose + rename) on its own tick */
        {
            uint64_t wt0 = shot_now_us();
            int ok = (fflush(g_shot_wr.fp) == 0);
            if (fclose(g_shot_wr.fp) != 0) ok = 0;
            g_shot_wr.fp = NULL;
            if (ok && rename(g_shot_wr.tmp_path, g_shot_wr.path) != 0) ok = 0;
            uint64_t wt1 = shot_now_us();
            if (wt1 > wt0) g_shot_wr.file_work_us += (wt1 - wt0);
            if (!ok) {
                shot_write_abort(g_shot_wr.path, g_shot_wr.saved, n);
                return;
            }
            g_shot_wr.tmp_path[0] = 0;
            g_shot_wr.crc_done[p] = g_shot_wr.crc;
            uint64_t wall_us = (wt1 > g_shot_wr.file_t0) ? (wt1 - g_shot_wr.file_t0) : 0ull;
            shot_log("REMOTE: shot write done req=%s file=%s bytes=%u crc32=%08x ms=%.1f io_ms=%.1f\n",
                     g_shot_req, g_shot_wr.fname, m->plane[p].bytes, g_shot_wr.crc,
                     (double)wall_us / 1000.0, (double)g_shot_wr.file_work_us / 1000.0);
            g_shot_wr.plane_p++;
            g_shot_wr.off = 0u;
            return;
        }
    }

    /* Step 4: write frame JSON (~1 KB) atomically in one tick */
    {
        uint32_t trig = __atomic_load_n(&g_shot_trigger, __ATOMIC_ACQUIRE);
        char json[2048];
        int jn = shot_format_json(json, sizeof(json), m, want, title, g_shot_req, trig, g_shot_mem_is_flex, g_shot_wr.crc_done);
        char jfname[64], jpath[180];
        snprintf(jfname, sizeof(jfname), "shot-%s-%u.json", title, m->index);
        snprintf(jpath, sizeof(jpath), SHOT_DIR "/%s", jfname);
        if (jn <= 0 || (size_t)jn >= sizeof(json)) {
            shot_write_abort(jpath, g_shot_wr.saved, n);
            return;
        }
        shot_log("REMOTE: shot write start req=%s file=%s bytes=%d\n", g_shot_req, jfname, jn);
        uint64_t wt0 = shot_now_us();
        int ok = shot_write_atomic(jpath, json, (size_t)jn);
        uint64_t wt1 = shot_now_us();
        if (!ok) {
            shot_write_abort(jpath, g_shot_wr.saved, n);
            return;
        }
        uint32_t jcrc = shot_crc32_update(0u, (const uint8_t *)json, (size_t)jn);
        shot_log("REMOTE: shot write done req=%s file=%s bytes=%d crc32=%08x ms=%.1f\n",
                 g_shot_req, jfname, jn, jcrc, (double)(wt1 > wt0 ? wt1 - wt0 : 0ull) / 1000.0);
        if (g_shot_wr.saved == 0u) g_shot_wr.first_idx = m->index;
        g_shot_wr.last_idx = m->index;
        g_shot_wr.saved++;
        g_shot_wr.frame_i++;
        g_shot_wr.plane_p = 0u;
        g_shot_wr.off = 0u;
    }
}

static void shot_io_tick(uint64_t now)
{
    uint32_t st = __atomic_load_n(&g_shot_state, __ATOMIC_ACQUIRE);
    if (st == SHOT_IDLE) return;

    if (__atomic_load_n(&g_shot_submit_err, __ATOMIC_ACQUIRE)) {
        uint32_t inf = __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE);
        volatile uint32_t *lbl = __atomic_load_n(&g_shot_inflight_label, __ATOMIC_ACQUIRE);
        int retired = (!inf || (lbl && *lbl == inf));
        uint64_t sub_t = __atomic_load_n(&g_shot_sub_t, __ATOMIC_ACQUIRE);
        if (retired || (now >= sub_t && (now - sub_t) >= SHOT_GPU_TIMEOUT_US)) {
            char req_cp[24];
            snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
            shot_reset_idle(retired);
            shot_log("REMOTE: shot aborted req=%s: canvas submit error (retired=%d)\n", req_cp, retired);
        }
        return;
    }

    if (st == SHOT_CAPTURING || st == SHOT_WAIT_GPU) {
        if (st == SHOT_CAPTURING && (__atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE) > 0u ||
                                     __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE) > 0u)) {
            shot_log_started_once();
        }
        /* Also poll the GPU label directly from IO thread in case game stopped flipping after the last frame. */
        uint32_t inf = __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE);
        volatile uint32_t *lbl = __atomic_load_n(&g_shot_inflight_label, __ATOMIC_ACQUIRE);
        if (inf && lbl && *lbl == inf && __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE) == inf) {
            shot_on_gpu_done(inf, shot_read_reset_reason());
            st = __atomic_load_n(&g_shot_state, __ATOMIC_ACQUIRE);
        }
        shot_log_progress();
    }

    if (st == SHOT_WRITING) {
        shot_write_step(now);
        return;
    }

    if (st == SHOT_WAIT_TIER) {
        if (now >= g_shot_cmd_t && (now - g_shot_cmd_t) >= SHOT_TIER_WAIT_US + SHOT_CAP_TIMEOUT_US) {
            char req_cp[24];
            snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
            shot_reset_idle(1);
            shot_log("REMOTE: shot aborted req=%s: no generated frames during 20 s tier wait + 10 s fallback (gov_tier=%u)\n",
                     req_cp, shot_cur_gov_tier());
        }
        return;
    }

    if (st == SHOT_CAPTURING) {
        uint64_t cap_t = __atomic_load_n(&g_shot_cap_t, __ATOMIC_ACQUIRE);
        if (now >= cap_t && (now - cap_t) >= SHOT_CAP_TIMEOUT_US) {
            uint32_t inf = __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE);
            volatile uint32_t *lbl = __atomic_load_n(&g_shot_inflight_label, __ATOMIC_ACQUIRE);
            int retired = (!inf || (lbl && *lbl == inf));
            uint32_t cap = __atomic_load_n(&g_shot_captured, __ATOMIC_ACQUIRE);
            uint32_t want = __atomic_load_n(&g_shot_want_k, __ATOMIC_ACQUIRE);
            uint32_t sk = __atomic_load_n(&g_shot_skipped_reset, __ATOMIC_ACQUIRE);
            uint32_t gt = shot_cur_gov_tier();
            char req_cp[24];
            snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
            shot_reset_idle(retired);
            shot_log("REMOTE: shot aborted req=%s: timed out waiting for generated frames (%u/%u, skipped_reset=%u, gov_tier=%u, retired=%d)\n",
                     req_cp, cap, want, sk, gt, retired);
        }
        return;
    }

    if (st == SHOT_WAIT_GPU) {
        uint64_t sub_t = __atomic_load_n(&g_shot_sub_t, __ATOMIC_ACQUIRE);
        if (now >= sub_t && (now - sub_t) >= SHOT_GPU_TIMEOUT_US) {
            char req_cp[24];
            snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
            shot_reset_idle(0);
            shot_log("REMOTE: shot aborted req=%s: GPU label timeout (keeping staging VA to avoid GPU fault)\n", req_cp);
        }
    }
}

static void shot_on_quit(void)
{
    uint32_t st = __atomic_load_n(&g_shot_state, __ATOMIC_ACQUIRE);
    if (st == SHOT_IDLE) return;
    /* Stop any further capture on the flip thread first. */
    __atomic_store_n(&g_shot_state, SHOT_IDLE, __ATOMIC_SEQ_CST);
    uint32_t inf = __atomic_load_n(&g_shot_inflight_seq, __ATOMIC_ACQUIRE);
    volatile uint32_t *lbl = __atomic_load_n(&g_shot_inflight_label, __ATOMIC_ACQUIRE);
    int retired = (!inf || (lbl && *lbl == inf));
    for (int i = 0; !retired && i < 100; ++i) {
        shot_usleep(1000u);
        retired = (lbl && *lbl == inf);
    }
    char req_cp[24];
    snprintf(req_cp, sizeof(req_cp), "%s", g_shot_req);
    shot_reset_idle(retired);
    shot_log("REMOTE: shot aborted req=%s: quit (was state %u, retired=%d)\n", req_cp, st, retired);
}

#endif /* VCFG_DEV_REMOTE */
