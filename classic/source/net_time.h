// net_time.h - TEST BUILD ONLY (branch exp-ngfg-nettime, never released): how long would the ngfg net take on this GPU?
// Off unless LOG_DIR/net_time exists at the moment it is first needed. Then, on the game's submit thread, every NET_EVERY
// flips: one standalone DCB runs the net's real pass structure (shaders from E:/ngfg/port/gen_net.py, random weights) on
// the real P and C frames, into private memory only: nothing it computes reaches the screen. GPU timestamps around each
// pass go to the log as "NET ms". Every write goes through a V# bounded to its own private buffer.
// Memory: DirectMemory only, never FlexibleMemory (the CUSA10249 SIGBUS pattern); no memory -> off, with a log line.
#pragma once
#include "net_shaders.h"
#include "net_plan.h"

#define NET_EVERY 30u           // flips between runs: the GPU work of about one generated frame every half second
#define NET_START_FLIP 1800u    // the game has done its big allocations by then
#define NET_WINDOW 20u          // runs per log block
#define NET_TBL_OFF 0x0000u
#define NET_TS_OFF  0x0800u
#define NET_DCB_OFF 0x1000u    // with a timestamp after every pass group
#define NET_DCB2_OFF 0x6000u   // the same work with timestamps only at the two ends: what the others cost
#define NET_CTL_SZ  0x10000u
_Static_assert(0x50 + NET_NV * 16 <= NET_TS_OFF, "net table");
#ifdef NET_NT
_Static_assert(0x50 + NET_NV * 16 <= 0x400 && 0x400 + NET_NT * 32 <= NET_TS_OFF, "net T# table");
#endif
_Static_assert(NET_TS_OFF + (NET_NPASS + 1) * 8 <= NET_DCB_OFF, "net timestamps");
_Static_assert(NET_DCB_OFF + (30 + NET_NPASS * 30) * 4 <= NET_DCB2_OFF, "net DCB");
_Static_assert(NET_DCB2_OFF + (30 + NET_NPASS * 30) * 4 <= NET_CTL_SZ, "net DCB 2");

static int32_t vout_submit_dcb(uint32_t *mine, uint32_t n_dwords);
static int g_net_state = 0;     // 0 not looked yet, 1 ready, -1 off
static uint8_t *g_net_ctl = NULL;
static uint32_t g_net_dw[2], g_net_pending = 0, g_net_n = 0, g_net_n2 = 0, g_net_ngroup = 0, g_net_run = 0;
static uint64_t g_net_sum[NET_NPASS], g_net_total_sum = 0, g_net_total_min = 0, g_net_total_max = 0, g_net_sum2 = 0;
static const char *g_net_name[NET_NPASS];

static void *net_alloc(size_t len, int type)
{
    long phys = 0; void *addr = NULL;
    g_own_alloc++;
    int r = sceKernelAllocateDirectMemory(0, (long)sceKernelGetDirectMemorySize(), len, 0x10000, type, &phys);
    if (r == 0) {
        r = sceKernelMapDirectMemory(&addr, len, 0x33, 0, phys, 0x10000);
        if (r != 0) sceKernelReleaseDirectMemory(phys, len);
    }
    g_own_alloc--;
    return (r == 0) ? addr : NULL;
}

static void net_setup(void)
{
    g_net_state = -1;
    int fd = sceKernelOpen(LOG_DIR "/net_time", 0 /*O_RDONLY*/, 0);
    if (fd < 0) return;
    sceKernelClose(fd);
    size_t code = 0;
    for (int i = 0; i < NET_NPASS; i++) code += (k_net_pass[i].nwords * 4u + 0xFFu) & ~(size_t)0xFFu;
    size_t mem = NET_POOL_SIZE + ((code + 0xFFFFu) & ~(size_t)0xFFFFu);
    // the small block first: if the big one fails nothing but these 64 KB stays taken
    uint8_t *ctl = (uint8_t *)net_alloc(NET_CTL_SZ, 0 /*WB_ONION*/);
    uint8_t *pool = ctl ? (uint8_t *)net_alloc(mem, 3 /*WC_GARLIC*/) : NULL;
    lg("NET: code %zu KB, pool %u KB, %d passes: %s\n", code / 1024u, NET_POOL_SIZE / 1024u, NET_NPASS, pool ? "allocated" : "NO MEMORY, off");
    if (!pool) return;
    memset(ctl, 0, NET_CTL_SZ);
    uint8_t *cp = pool + NET_POOL_SIZE;
    uint32_t *tb = (uint32_t *)(ctl + NET_TBL_OFF);
    tb[16] = 2u | (2u << 3) | (2u << 6) | (1u << 15); tb[17] = 0; tb[18] = (1u << 20) | (1u << 22); tb[19] = 0;   // +0x40 S#, as fill_table8
    for (int i = 0; i < NET_NV; i++)
    {
        make_v(tb + 20 + i * 4, (uint64_t)(uintptr_t)(pool + k_net_v[i].pool), k_net_v[i].size);
        tb[20 + i * 4 + 3] = k_net_v[i].word3;
    }
#ifdef NET_NT
    for (int i = 0; i < NET_NT; i++) {
        uint64_t a = (uint64_t)(uintptr_t)(pool + k_net_t[i].pool);
        uint32_t w = k_net_t[i].w, h = k_net_t[i].h, *t = tb + 256 + i * 8;
        t[0] = (uint32_t)(a >> 8);
        t[1] = (uint32_t)((a >> 40) & 0xFFu) | (12u << 20) | (7u << 26);   // 16_16_16_16 FLOAT
        t[2] = (w - 1u) | ((h - 1u) << 14);
        t[3] = 4u | (5u << 3) | (6u << 6) | (7u << 9) | (8u << 20) | (9u << 28);   // XYZW, linear aligned, 2D
        t[4] = (w - 1u) << 13;
    }
#endif
#ifdef NET_W_BYTES
#ifdef NET_REAL_WEIGHTS
    _Static_assert(sizeof(k_net_weights) == NET_W_BYTES, "real weights size");
    memcpy(pool + NET_POOL_VW, k_net_weights, NET_W_BYTES);
#else
    // random weights for the loop variants, the same range as the literals; the V# is bounded to this block
    uint32_t lcg_ = 12345u;
    for (uint32_t i = 0; i < NET_W_BYTES / 4u; i++) {
        lcg_ = lcg_ * 1664525u + 1013904223u;
        ((float *)(pool + NET_POOL_VW))[i] = ((float)(lcg_ >> 8) / 16777216.0f - 0.5f) * 0.6f;
    }
#endif
#endif
#ifdef NET_WARM_POOL
    memset(pool + NET_WARM_POOL, 0, NET_WARM_BYTES);     // the first run starts from a zero flow history
#endif
    uint64_t tbl = (uint64_t)(uintptr_t)tb;
    uint64_t code_pg[NET_NPASS];
    for (int i = 0; i < NET_NPASS; i++) {
        memcpy(cp, k_net_pass[i].code, k_net_pass[i].nwords * 4u);
        code_pg[i] = (uint64_t)(uintptr_t)cp;
        cp += (k_net_pass[i].nwords * 4u + 0xFFu) & ~(size_t)0xFFu;
    }
#define NET_TS(i) do { uint64_t a_ = (uint64_t)(uintptr_t)(ctl + NET_TS_OFF + (i) * 8); \
        *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)a_; *p++ = 0x60000000u | ((uint32_t)(a_ >> 32) & 0xFFFFu); *p++ = 0; *p++ = 0; } while (0)
    for (int k = 0; k < 2; k++) {
        uint32_t *p = (uint32_t *)(ctl + (k ? NET_DCB2_OFF : NET_DCB_OFF)), *p0 = p;
        uint32_t n = 0;
        *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
        *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
        NET_TS(0);
        for (int i = 0; i < NET_NPASS; i++) {
            uint64_t pg = code_pg[i];
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pg >> 8); *p++ = (uint32_t)(pg >> 40);
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = k_net_pass[i].rsrc1; *p++ = k_net_pass[i].rsrc2;
            *p++ = PKT3(0x15, 4, 1); *p++ = k_net_pass[i].gx; *p++ = k_net_pass[i].gy; *p++ = 1; *p++ = 1;
            if (k_net_pass[i].chain) continue;      // cut pieces of one pass share their inputs: no barrier between them
            // same barrier as PASS_BARRIER of build_dcb_flow8: the next pass reads what this one stored
            *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x80400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
            if (!k) {
                g_net_name[n] = k_net_pass[i].name;
                n++;
                NET_TS(n);
            } else if (i == NET_NPASS - 1) {
                NET_TS(1);
            }
        }
        g_net_dw[k] = (uint32_t)(p - p0);
        if (!k) g_net_ngroup = n;
    }
#undef NET_TS
    __asm__ volatile("sfence" ::: "memory");     // the code went through a write-combining mapping
    g_net_ctl = ctl;
    g_net_state = 1;
}

static void net_harvest(void)
{
    volatile uint64_t *ts = (volatile uint64_t *)(g_net_ctl + NET_TS_OFF);
    uint32_t last = (g_net_run & 1u) ? 1u : g_net_ngroup;
    for (uint32_t i = 0; i <= last; i++) if (!ts[i]) return;    // not finished yet: read it next time
    g_net_pending = 0;
    uint64_t tot = ts[last] - ts[0];
    if (g_net_run & 1u) { g_net_sum2 += tot; g_net_n2++; return; }
    for (uint32_t i = 0; i < last; i++) g_net_sum[i] += ts[i + 1] - ts[i];
    g_net_total_sum += tot;
    if (!g_net_n || tot < g_net_total_min) g_net_total_min = tot;
    if (tot > g_net_total_max) g_net_total_max = tot;
    if (++g_net_n < NET_WINDOW || !g_ts_ticks_per_ms || !g_net_n2) return;
    double u = (double)g_ts_ticks_per_ms * g_net_n;
    lg("NET ms: total avg %.2f min %.2f max %.2f, without the inner timestamps avg %.2f (%u + %u runs, %ux%u)\n", (double)g_net_total_sum / u,
       (double)g_net_total_min / g_ts_ticks_per_ms, (double)g_net_total_max / g_ts_ticks_per_ms,
       (double)g_net_sum2 / g_ts_ticks_per_ms / g_net_n2, g_net_n, g_net_n2, g_bw, g_bh);
    for (uint32_t i = 0; i < last; i += 8) {
        char b[220]; int o = 0;
        for (uint32_t j = i; j < i + 8 && j < last; j++)
            o += snprintf(b + o, sizeof(b) - (size_t)o, "%s %.3f ", g_net_name[j], (double)g_net_sum[j] / u);
        lg("NET pass: %s\n", b);
    }
    for (int i = 0; i < NET_NPASS; i++) g_net_sum[i] = 0;
    g_net_n = g_net_n2 = 0; g_net_total_sum = g_net_total_max = g_net_total_min = g_net_sum2 = 0;
}

static void net_tick(uint32_t flips, uint64_t P, uint64_t C, uint32_t pitch, uint32_t tidx)
{
    if (g_net_state < 0 || flips < NET_START_FLIP) return;
    if (g_net_state == 0) net_setup();
    if (g_net_state != 1) return;
    if (g_net_pending) net_harvest();
    if (g_net_pending || (flips % NET_EVERY) || g_bw != 1920u || g_bh != 1080u || !P || !C) return;
    volatile uint64_t *ts = (volatile uint64_t *)(g_net_ctl + NET_TS_OFF);
    for (int i = 0; i <= NET_NPASS; i++) ts[i] = 0;
    uint32_t *tb = (uint32_t *)(g_net_ctl + NET_TBL_OFF);
    make_t(tb + 0, P, g_bw, g_bh, pitch, tidx);
    make_t(tb + 8, C, g_bw, g_bh, pitch, tidx);
    g_net_pending = 1;
    uint32_t k = ++g_net_run & 1u;
    int32_t rc = vout_submit_dcb((uint32_t *)(g_net_ctl + (k ? NET_DCB2_OFF : NET_DCB_OFF)), g_net_dw[k]);
    if (rc != 0) { g_net_state = -1; lg("NET: submit failed 0x%08x, off\n", (unsigned)rc); }
}
