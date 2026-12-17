// gvpairs.h - profile v2 "motion pairs" (REPORT_PAIRS.txt), the GPU / thread glue. Included ONCE by gv.c (it uses gv.c
// statics: R, S, g_lock holder context, mem_ok, mk_t_target, mk_v, ts_eop, the flip / display state of the probe); the
// pure part (config, grid layout, motion test, codecs, record layouts) is profile_pairs.c.
//
// Submit thread (under g_lock, never waits): gvp_frame_end claims a slot for this frame while a probe is armed (frame
// number, flipped display buffer); gvp_prepend puts ONE own DCB entry in front of the next frame's first submit call:
// wait for the previous frame's work, gvc8 over every planned target (colour / depth / velocity, the same shader and
// T# recipe as the depth probe, no new shader) into our grid block, [pairs_full: pcopy8 full-resolution colour, depth
// of T], timestamps, done label. Never touches game memory with the CPU; the GPU reads the game's targets only through
// T# built from the scanner's descriptors after mem_ok(PROT_GPU_READ), and writes only our own FlexibleMemory block.
// IO thread (gvp_tick from gv_io_tick): arms probes of 2 consecutive frames in two stages: a HUNT probe (colour grid
// only: one gvc8 dispatch per frame) every hunt_ms while a pair / scene is due; when its two frames pass the camera-
// motion test, a KEEP probe on the next frames captures everything (colour, depth, velocity candidates, [pairs_full])
// and is judged again; a passing KEEP probe is written into the profile (PAIR record) and its full scene into
// pairs-<CUSA>-<ver>.bin (streamed, <= 4 ms per tick). So the full set of captures runs about once per kept pair. No allocation at all unless a probe
// is armed: the grid block (1.9 MB at 160 x 90) and the full block (16 MB, pairs_full only) are FlexibleMemory, mapped
// only with >= 16 / 32 MB of it left for the game, and unmapped when everything is kept.
#include "profile_pairs.h"

#define GVP_DIR        "/data/bb_probe"
#define GVP_CTL(s)     (g_gpm + (uint32_t)(s) * 0x40u)                                   // {drain, done, ts0, ts1}
#define GVP_STAT(s, c) (g_gpm + 0x100u + ((uint32_t)(s) * 16u + (uint32_t)(c)) * 16u)
#define GVP_TAB(s, c)  (g_gpm + 0x1000u + ((uint32_t)(s) * 16u + (uint32_t)(c)) * 0x80u)  // c 12 / 13: full colour / depth
#define GVP_FRAG(s)    (g_gpm + 0x3000u + (uint32_t)(s) * 0x1000u)
#define GVP_GRID(s)    (g_gpg + (uint32_t)(s) * GP.grid.slot_bytes)
#define GVP_CTL_SZ     0x10000u
#define GVP_FRAG_DW    1024u
#define GVP_FULL_W     1920u
#define GVP_FULL_H     1088u
#define GVP_FULL_C     0x400000u                       // per frame: YCoCg 4:2:0 words, 1920 x 1088 x 2 bytes <= 4 MB
#define GVP_FULL_Z     (2u * GVP_FULL_C)               // depth of T: linear 32-bit, pitch align(zw, 64) <= 1920
#define GVP_FULL_SZ    (GVP_FULL_Z + GVP_FULL_W * GVP_FULL_H * 4u)
#define GVP_WAIT_US    1500000u                        // a probe's fragments must be done by then (else pairs stop)
#define GVP_FW_BUDGET  4000u                           // us of full-scene writing per IO tick
#define GVP_SUM_US     60000000u

typedef struct {
    uint32_t kind, bpc, j;                             // PP_K_*, bytes per cell, index among the captures of this bpc
    pm4_desc_t d; uint64_t a; uint32_t w, h, rtflags, zrev; int32_t score;
} gvp_cap_t;
typedef struct {
    volatile int st;                                   // 0 free, 1 frame ended (fragment due), 2 emitted, 3 failed
    uint32_t frame, fidx, fs, cmask, fmask;            // fmask: full colour (1) / depth (2) emitted
    uint64_t caddr, t_end;
    uint32_t dfmt, dpitch, dtile;
} gvp_slot_t;
static struct {
    volatile int want;                                 // fragments still to emit (IO arms 2; submit thread counts down)
    uint32_t ncap, full, hunt;                         // hunt: colour only (stage 1)
    gvp_cap_t cap[PP_MAXCAP];
    pp_grid_t grid;
} GP;                                                  // the plan: IO writes it only while want == 0, both slots free
static gvp_slot_t GPS[2];
// evpack (gvevpack.h): an evidence probe. req 1 = part A (motion hunt, then KEEP), 2 = a shot (KEEP at once, the first
// completed pair is kept even without camera motion). The pair goes to the pack's writer, not to the profile; the plan
// adds the other depth, TAA velocity / history and 32_32 candidates. result: 0 pending, 1 written, -1 impossible.
static struct { volatile int req; int result; const evp_ops_t *w; uint32_t still;
                uint64_t taa_vel, taa_hist, taa_depth;   // the TAA detector's pick (gvevpack.h sets them)
                void (*cam)(const evp_ops_t *w, uint32_t frame0, uint32_t frame1); } GE;   // camera buffers (gvevpack.h)
static int g_gp_pend = -1, g_gp_next = 0;              // submit thread
static uint32_t g_gp_fs = 0;
// control (labels, tables, fragments: FlexibleMemory, CPU-coherent), grids (the netpool tail when there is one, else
// FlexibleMemory), full block (FlexibleMemory). pairs3: the grids live apart from the control block so a title with
// little FlexibleMemory but a netpool (CUSA13323: 3 MB free) still gets pairs, at 0 bytes of game memory for the grids.
static uint8_t *g_gpm = NULL, *g_gpg = NULL, *g_gpf = NULL;
static size_t g_gpm_sz = 0, g_gpg_sz = 0, g_gpf_sz = 0;
static uint8_t *g_gp_pool = NULL; static uint64_t g_gp_pool_sz = 0;   // free tail of the netpool (main.c, once)
static int g_gpg_pool = 0;                                            // the grids are in the pool: clflush before reads

void gv_pairs_set_pool(void *va, uint64_t bytes)
{
    if (!g_gp_pool && va && bytes >= 0x10000u && !((uintptr_t)va & 0xFFFFu)) { g_gp_pool_sz = bytes; g_gp_pool = (uint8_t *)va; }
    else if (!g_gp_pool) lg("PAIRS pool tail refused: va %p bytes 0x%llx (not 64 KB aligned / too small)\n", va, (unsigned long long)bytes);
}
// CPU lines of pool memory written back + invalidated (the pool is not coherent with the CPU caches, canvas_live.h
// cv_np_fresh): before the CPU reads what the GPU wrote there, and once after the set-up
static void gvp_fresh(const volatile void *p, size_t bytes)
{
#if defined(__x86_64__) || defined(_M_X64)
    if (!g_gpg_pool || !bytes) return;
    const volatile char *c = (const volatile char *)p;
    for (size_t i = 0; i < bytes + 63u; i += 64u) {
        const volatile char *q = c + (i < bytes ? i : bytes - 1u);
        __asm__ volatile("clflush (%0)" :: "r"(q) : "memory");
    }
    __asm__ volatile("mfence" ::: "memory");
#else
    (void)p; (void)bytes;
#endif
}
static uint32_t g_gp_off_pcopy = 0, g_gp_rsrc_pcopy[2];

void gv_pairs_set_pcopy(uint32_t off, uint32_t rsrc1, uint32_t rsrc2)
{
    g_gp_off_pcopy = off; g_gp_rsrc_pcopy[0] = rsrc1; g_gp_rsrc_pcopy[1] = rsrc2;
}

// ---------------------------------------------------------------------------------------------------------------
// submit thread
static void gvp_frame_end(void)
{
    if (__atomic_load_n(&GP.want, __ATOMIC_ACQUIRE) <= 0) return;
    if (g_gp_pend >= 0) {   // the frame of the pending slot had no submit call after it: not consecutive, abort
        __atomic_store_n(&GPS[g_gp_pend].st, 3, __ATOMIC_RELEASE);
        g_gp_pend = -1;
        __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE);
        return;
    }
    int s = g_gp_next;
    if (s > 1 || __atomic_load_n(&GPS[s].st, __ATOMIC_ACQUIRE) != 0) { __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE); return; }
    gvp_slot_t *sl = &GPS[s];
    // EVPACK-c (re-review): a fragment emitted before a LOCK (its state cleared by searchmode_set_locked) may still run on
    // the GPU: the slot is claimed again only after its done label, else this probe is dropped (the IO thread re-arms)
    if (sl->fs && g_gpm && (uint32_t)((volatile uint64_t *)GVP_CTL(s))[1] != sl->fs) {
        __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE);
        return;
    }
    uint32_t fi = g_pd_flip_idx;
    sl->frame = R.frames; sl->fidx = fi; sl->caddr = fi < (uint32_t)g_ndisp ? g_disp[fi] : 0;
    sl->t_end = sceKernelGetProcessTime();
    sl->dfmt = g_pd_dfmt; sl->dpitch = g_pd_dpitch; sl->dtile = g_pd_dtile;
    sl->cmask = sl->fmask = 0; sl->fs = 0;
#ifdef GVCAM_HOOK
    gvcam_pair_claim(s);
#endif
    __atomic_store_n(&sl->st, 1, __ATOMIC_RELEASE);
    g_gp_pend = s;
    g_gp_next = s + 1;
}

static uint64_t gvp_size(const pm4_desc_t *d)
{
    return (uint64_t)d->pitch * d->alloc_h * (d->depth ? (d->fmt == 1 ? 2u : 4u) : pm4_cb_bpp(d->fmt));
}

static uint32_t *gvp_emit(uint32_t *p, int s, gvp_slot_t *sl)
{
    volatile uint64_t *ctl = (volatile uint64_t *)GVP_CTL(s);
    uint32_t fs = ++g_gp_fs;
    if (!fs) fs = ++g_gp_fs;
    sl->fs = 0;   // EVPACK-b: 0 = nothing of this slot in flight (gvp_gpu_idle); set below once emitted
    ctl[0] = 0; ctl[1] = 0;
    uint64_t l0 = GVA(&ctl[0]), l1 = GVA(&ctl[1]);
    uint32_t *p0 = p;
    p = ts_eop(p, &ctl[2]);
    // pairs4 (review REVIEW_PAIRS3_CARBON #1, checked against sid.h / our own recipes): event 0x28 of the EOP is
    // BOTTOM_OF_PIPE_TS - a drain + label, NOT a cache flush. So the CB / DB metadata flushes go first, then the drain
    // (all of the previous frame retired), then - below, per distinct target - the CB / DB ACQUIRE_MEM of emit_capture /
    // canvas_live.h, and the L2 action 0x80C40000 our other fragments use before a pass reads CPU-written tables.
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002Cu;                                       // FLUSH_AND_INV_DB_META
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002Eu;                                       // FLUSH_AND_INV_CB_META
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;                                        // CS_PARTIAL_FLUSH
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)l0; *p++ = 0x40000000u | ((uint32_t)(l0 >> 32) & 0xFFFFu); *p++ = fs; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)l0; *p++ = (uint32_t)(l0 >> 32); *p++ = fs; *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
#ifdef GVCAM_HOOK
    p = gvcam_emit_dma(p, 0, s);
#endif
    uint64_t acq_a[PP_MAXCAP]; uint32_t nacq = 0;   // targets already acquired (.xy / .zw of one RGBA16: one action)
    uint32_t cm = 0, fm = 0;
    const gvp_cap_t *zc = NULL;
    pm4_desc_t cd = { 0u, sl->dfmt, 0u, sl->dpitch, g_dh, sl->dtile };              // the shown frame, display tiling
    for (uint32_t c = 0; c < GP.ncap && c < PP_MAXCAP; c++) {
        const gvp_cap_t *k = &GP.cap[c];
        uint32_t *tb = (uint32_t *)GVP_TAB(s, c);
        pm4_desc_t d = k->kind == PP_K_COLOUR ? cd : k->d;
        uint64_t a = k->kind == PP_K_COLOUR ? sl->caddr : k->a;
        uint32_t w = k->kind == PP_K_COLOUR ? g_dw : k->w, h = k->kind == PP_K_COLOUR ? g_dh : k->h;
        uint32_t mode = (k->kind == PP_K_COLOUR || k->kind == PP_K_RGBA) ? 3u : k->kind == PP_K_DEPTH ? 1u : 4u;
        if (k->kind == PP_K_V32) { if (d.fmt != 11u) continue; d.fmt = 12u; }   // 8 bytes per texel either way
        if (k->kind == PP_K_COLOUR && (sl->dfmt != 9u && sl->dfmt != 10u)) continue;
        uint64_t size = gvp_size(&d);
        if (!a || !size || !mem_ok((uintptr_t)a, (size_t)size, PROT_GPU_READ)) continue;   // never point the GPU at a hole
        if (mode == 4u) {   // raw 16-bit channels through a UINT T# (lossless for FLOAT / UNORM / SNORM); .zw by DST_SEL
            pm4_desc_t r = d; r.num = 0;
            if (!mk_t_target(tb, a, &r, w, h)) continue;
            tb[1] = (tb[1] & ~(0xFu << 26)) | (4u << 26);
            if (k->kind == PP_K_VZW) tb[3] = (tb[3] & ~0xFFFu) | 6u | (7u << 3) | (4u << 6) | (5u << 9);
            if (k->kind == PP_K_V32) tb[3] = (tb[3] & ~0xFFFu) | 5u | (7u << 3) | (4u << 6) | (6u << 9);   // hi(x), hi(y)
        } else if (!mk_t_target(tb, a, &d, w, h)) continue;
        mk_v(tb + 8, GVA(GVP_GRID(s) + pp_cap_off(&GP.grid, k->bpc, k->j)), pp_cap_bytes(&GP.grid, k->bpc, k->j));
        volatile uint32_t *st = (volatile uint32_t *)GVP_STAT(s, c);
        st[0] = st[1] = st[2] = st[3] = 0;
        mk_v(tb + 12, GVA(st), 16);
        {   // CB0..7 + DB action over the target (emit_capture's / canvas_live.h's packet), once per distinct target
            uint32_t q = 0;
            while (q < nacq && acq_a[q] != a) q++;
            if (q == nacq) {
                acq_a[nacq++] = a;
                *p++ = PKT3(0x58, 6, 0); *p++ = 0x86007FC0u; *p++ = (uint32_t)((size + 255u) >> 8); *p++ = 0;
                *p++ = (uint32_t)(a >> 8); *p++ = (uint32_t)(a >> 40); *p++ = 0x0A;
            }
        }
        float sx = (float)(GP.grid.k * w) / 1920.0f, sy = (float)(GP.grid.k * h) / 1080.0f;
        tb[16] = mode; tb[17] = 0; memcpy(&tb[18], &sx, 4); memcpy(&tb[19], &sy, 4);
        cm |= 1u << c;
        if (k->kind == PP_K_DEPTH) zc = k;
    }
    if (!cm) return NULL;
    // pairs_full: full-resolution colour (pcopy8 mode 1 -> YCoCg 4:2:0 words) of both frames, depth of T (mode 0 ->
    // linear 32-bit T#). Only 1080p or less (the block is sized for 1920 x 1088)
    uint32_t *tf = (uint32_t *)GVP_TAB(s, 12), *tz = (uint32_t *)GVP_TAB(s, 13);
    if (GP.full && g_gpf && g_gp_off_pcopy && (cm & 1u) && g_dw <= GVP_FULL_W && g_dh <= GVP_FULL_H) {
        memset(tf, 0, 0x80);
        if (mk_t_target(tf + 8, sl->caddr, &cd, g_dw, g_dh)) {
            mk_v(tf + 24, GVA(g_gpf + (uint32_t)s * GVP_FULL_C), g_dw * g_dh * 2u);
            tf[28] = 1; tf[29] = g_dw; tf[30] = g_dw; tf[31] = g_dh;
            fm |= 1u;
        }
        uint32_t zp = zc ? (zc->w + 63u) & ~63u : 0;
        if (s == 1 && zc && zc->w <= GVP_FULL_W && zc->h <= GVP_FULL_H && zp <= GVP_FULL_W) {
            memset(tz, 0, 0x80);
            pm4_desc_t lin = { 0u, 4u, 7u, zp, zc->h, 8u };                            // 32 FLOAT, LinearAligned
            if (mk_t_target(tz + 8, zc->a, &zc->d, zc->w, zc->h) && mk_t_target(tz + 16, GVA(g_gpf + GVP_FULL_Z), &lin, zc->w, zc->h)) {
                tz[28] = 0; tz[29] = zp; tz[30] = zc->w; tz[31] = zc->h;
                fm |= 2u;
            }
        }
    }
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;   // L2 (tables)
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;   // L1 / scalar inv
    uint64_t pgm = GVA(g_gpu_ + g_off_gvc8);
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;                              // NUM_THREAD 64,1,1
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pgm >> 8); *p++ = (uint32_t)(pgm >> 40);
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = gv_rsrc_gvc8[0]; *p++ = gv_rsrc_gvc8[1];
    for (uint32_t c = 0; c < GP.ncap && c < PP_MAXCAP; c++) {
        if (!(cm & (1u << c))) continue;
        uint64_t tbl = GVA(GVP_TAB(s, c));
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
        *p++ = PKT3(0x15, 4, 1); *p++ = GP.grid.gx; *p++ = GP.grid.gy; *p++ = 1; *p++ = 1;
    }
    if (fm) {
        uint64_t pc = GVA(g_gpu_ + g_gp_off_pcopy);
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pc >> 8); *p++ = (uint32_t)(pc >> 40);
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = g_gp_rsrc_pcopy[0]; *p++ = g_gp_rsrc_pcopy[1];
        if (fm & 1u) {
            uint64_t tbl = GVA(tf);
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
            *p++ = PKT3(0x15, 4, 1); *p++ = (g_dw + 7u) / 8u; *p++ = (g_dh + 7u) / 8u; *p++ = 1; *p++ = 1;
        }
        if (fm & 2u) {
            uint64_t tbl = GVA(tz);
            *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
            *p++ = PKT3(0x15, 4, 1); *p++ = (zc->w + 7u) / 8u; *p++ = (zc->h + 7u) / 8u; *p++ = 1; *p++ = 1;
        }
    }
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407;                                        // our dispatches done
    // pairs4 (review #2): gvc8 / pcopy8 store through L2 (GLC 0): write L2 back (and invalidate) BEFORE the done label,
    // so the IO thread never reads the grids / scenes from memory behind a dirty L2. ACQUIRE_MEM waits for the action.
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A;
    p = ts_eop(p, &ctl[3]);
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528; *p++ = (uint32_t)l1; *p++ = 0x40000000u | ((uint32_t)(l1 >> 32) & 0xFFFFu); *p++ = fs; *p++ = 0;
    if ((uint32_t)(p - p0) > GVP_FRAG_DW) return NULL;   // cannot happen (<= ~330 dw); never hand out an overrun
    sl->fs = fs; sl->cmask = cm; sl->fmask = fm;
    return p;
}

// gv_rewrite, first submit call of the frame after a claimed one: our entry in front of the game's
static uint32_t gvp_prepend(void **od, uint32_t *os, void **oc, uint32_t *ocs, uint32_t count, int is_flip)
{
    int s = g_gp_pend;
    g_gp_pend = -1;
    gvp_slot_t *sl = &GPS[s];
    uint32_t n = 0;
    if (g_gpm && count + 1u <= (is_flip ? GV_MAXE - 1u : GV_MAXE)) {
        uint32_t *p0 = (uint32_t *)GVP_FRAG(s), *p = gvp_emit(p0, s, sl);
        if (p) { od[0] = p0; os[0] = (uint32_t)(p - p0) * 4u; oc[0] = NULL; ocs[0] = 0; n = 1; }
    }
    __atomic_store_n(&sl->st, n ? 2 : 3, __ATOMIC_RELEASE);
    if (n) {   // count down, never below 0 (the IO thread may have cancelled the probe meanwhile)
        int w = __atomic_load_n(&GP.want, __ATOMIC_ACQUIRE);
        while (w > 0 && !__atomic_compare_exchange_n(&GP.want, &w, w - 1, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {}
    } else __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE);
    return n;
}

// ---------------------------------------------------------------------------------------------------------------
// IO thread
static struct {
    int init, off, stuck;
    pp_cfg_t cfg;
    uint32_t probes, kept, scenes, rej[5], fail_emit, fail_gap, timeouts, nomem, index;
    uint64_t t_arm, t_probe, t_keep, t_scene, t_sum, gpu_ticks[2]; uint32_t gpu_n[2], keeps, keep_fail;
    int keep_next, last_game;
    struct { uint64_t base; pm4_desc_t d, cap; uint32_t w, h, flags, draws; int32_t score; } vc[8];
    int nvc;
    struct { uint64_t base; uint32_t flags; } zf[8];
    int nzf;
    // evpack: depth targets with descriptors (the other depth), 32_32 candidates, the TAA pass's velocity / history
    struct { uint64_t base; pm4_desc_t d, cap; uint32_t w, h, draws, flags, seen; } zx[8], v32[4], tx[2];
    int nzx, nv32;
    uint32_t gscans;                                   // EVPACK-c: game-size scans seen (tx[].seen = the scan of its match)
    int done;                                          // the pairs of the profile are done (memory freed once)
    // full scene writer (pairs file)
    int ffd, fopen_tried, fw_on, fw_phase;
    uint32_t fw_row, fw_w, fw_h, fw_zw, fw_zh, fw_zp, fw_stage_n;
    uint64_t fw_left, fbytes;
    uint8_t y0[240 * 136], y1[240 * 136];
    uint8_t stage[65536];
} GQ;

static int gvp_flag(const char *name, char *b, int cap)
{
    char path[96];
    snprintf(path, sizeof(path), GVP_DIR "/%s", name);
    int n = -1, fd = sceKernelOpen(path, 0, 0);
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, (size_t)cap - 1u); sceKernelClose(fd); }
    if (n < 0) return 0;
    b[n] = 0;
    return 1;
}
static void gvp_say(const char *s) { lg("%s\n", s); prof_text(s); }

static double gvp_ms(uint64_t ticks) { return g_pd_rate ? (double)ticks / (double)g_pd_rate : -1.0; }

static void *gvp_map(size_t sz, size_t margin, const char *what)
{
    size_t fa = 0;
    if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa) != 0 || fa < sz + margin) {
        char t[160];
        snprintf(t, sizeof(t), "PAIRS %s: FlexibleMemory free 0x%zx < 0x%zx + 0x%zx kept for the game: not mapped", what, fa, sz, margin);
        gvp_say(t);
        return NULL;
    }
    void *raw = NULL;
    if (sceKernelMapFlexibleMemory(&raw, sz, 0x33 /*CPU RW | GPU RW*/, 0) != 0 || !raw || ((uintptr_t)raw & 0xFFu) ||
        ((uintptr_t)raw + sz) >> 47) {
        if (raw) sceKernelMunmap(raw, sz);
        gvp_say("PAIRS: FlexibleMemory map failed");
        return NULL;
    }
    memset(raw, 0, sz);
    return raw;
}

// probe_scan (IO thread): velocity candidates (16_16 / 16_16_16_16 colour targets of 1/2 .. 2 x the display size) and
// the flags of the depth targets of the latest game-size scan
static void gvp_scan(const pm4_frame_t *f)
{
    GQ.last_game = f->draws >= GVW_GAME_DRAWS;
    if (!GQ.last_game) return;
    GQ.nzf = 0; GQ.nzx = 0; GQ.nv32 = 0;
    GQ.gscans++;
    int txn[2] = { 0, 0 };   // EVPACK-b (review M2): matched in this scan; the largest view of the address wins
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *r = &f->rt[i];
        uint32_t tt, tp;
        for (int t = 0; t < 2; t++) {   // evpack: the TAA pass's velocity (t 0) / history (t 1), any colour format
            uint64_t want = t ? GE.taa_hist : GE.taa_vel;   // this scan's pick: gv.c sets GE.taa_* after taa_scan
            if (!want || r->base != want || r->d.depth || (r->flags & PM4RT_MSAA)) continue;
            if (r->w < 320u || r->h < 180u) continue;       // not a mip / tile view of it
            if (txn[t] && (uint64_t)r->w * r->h <= (uint64_t)GQ.tx[t].w * GQ.tx[t].h) continue;
            txn[t] = 1;
            GQ.tx[t].seen = GQ.gscans;
            GQ.tx[t].base = r->base; GQ.tx[t].d = r->d; GQ.tx[t].cap = r->d; GQ.tx[t].w = r->w; GQ.tx[t].h = r->h;
            GQ.tx[t].draws = r->draws; GQ.tx[t].flags = r->flags;
            if (pm4_rt_game_tsharp(r, &tt, &tp)) { GQ.tx[t].cap.tile = tt; GQ.tx[t].cap.pitch = tp; }
        }
        if (r->d.depth) {
            if (GQ.nzf < 8) { GQ.zf[GQ.nzf].base = r->base; GQ.zf[GQ.nzf].flags = r->flags; GQ.nzf++; }
            if (GQ.nzx < 8 && (r->d.fmt == 1u || r->d.fmt == 3u) && !(r->flags & PM4RT_MSAA) &&
                r->w >= g_dw / 2u && r->h >= g_dh / 2u && r->w <= 2u * g_dw && r->h <= 2u * g_dh) {
                int j = GQ.nzx++;
                GQ.zx[j].base = r->base; GQ.zx[j].d = r->d; GQ.zx[j].cap = r->d; GQ.zx[j].w = r->w; GQ.zx[j].h = r->h;
                GQ.zx[j].draws = r->draws; GQ.zx[j].flags = r->flags;
                if (pm4_rt_game_tsharp(r, &tt, &tp)) { GQ.zx[j].cap.tile = tt; GQ.zx[j].cap.pitch = tp; }
            }
            continue;
        }
        if (r->d.fmt == 11u && !(r->flags & (PM4RT_DISPLAY | PM4RT_MSAA)) && GQ.nv32 < 4 &&   // evpack: 32_32 velocity
            r->w >= g_dw / 2u && r->h >= g_dh / 2u && r->w <= 2u * g_dw && r->h <= 2u * g_dh) {
            int j = GQ.nv32++;
            GQ.v32[j].base = r->base; GQ.v32[j].d = r->d; GQ.v32[j].cap = r->d; GQ.v32[j].w = r->w; GQ.v32[j].h = r->h;
            GQ.v32[j].draws = r->draws; GQ.v32[j].flags = r->flags;
            if (pm4_rt_game_tsharp(r, &tt, &tp)) { GQ.v32[j].cap.tile = tt; GQ.v32[j].cap.pitch = tp; }
        }
        if ((r->d.fmt != 5u && r->d.fmt != 12u) || (r->flags & (PM4RT_DISPLAY | PM4RT_MSAA))) continue;
        if (r->w < g_dw / 2u || r->h < g_dh / 2u || r->w > 2u * g_dw || r->h > 2u * g_dh) continue;
        int j = -1;
        for (int k = 0; k < GQ.nvc; k++) if (GQ.vc[k].base == r->base) { j = k; break; }
        int fresh = j < 0;
        if (fresh) {
            if (GQ.nvc < 8) j = GQ.nvc++;
            else { j = 0; for (int k = 1; k < 8; k++) if (GQ.vc[k].score < GQ.vc[j].score) j = k; }
            memset(&GQ.vc[j], 0, sizeof(GQ.vc[j]));
            GQ.vc[j].base = r->base;
            GQ.vc[j].score = -100000;
        }
        if (fresh || r->draws > GQ.vc[j].draws) {
            GQ.vc[j].d = r->d; GQ.vc[j].cap = r->d; GQ.vc[j].w = r->w; GQ.vc[j].h = r->h; GQ.vc[j].draws = r->draws;
            if (pm4_rt_game_tsharp(r, &tt, &tp)) { GQ.vc[j].cap.tile = tt; GQ.vc[j].cap.pitch = tp; }
        }
        GQ.vc[j].flags = r->flags;
        if (r->score > GQ.vc[j].score) GQ.vc[j].score = r->score;
    }
}

static int gvp_rank(int k) { return GQ.vc[k].score + (GQ.vc[k].d.fmt == 5u ? 40 : 0); }

// evpack: after the usual plan (colour, the chosen depth, velocity candidates by rank) add what an engineer needs to
// check the decisions: the other full-size depth (the TAA pass's, else the one with most draws), the TAA pass's
// velocity and history, the 32_32 candidates; a velocity candidate of the usual plan gives way when the 4-byte slots
// are full (the chosen velocity target stays: it is first)
static int gvp_has(uint64_t a, uint32_t kind)
{
    for (uint32_t c = 0; c < GP.ncap; c++) if (GP.cap[c].a == a && GP.cap[c].kind == kind) return 1;
    return 0;
}
static int gvp_slot4(uint32_t *j4)
{
    if (GP.ncap >= PP_MAXCAP) return -1;
    if (*j4 < GP.grid.n4max) return (int)(*j4)++;
    for (int c = (int)GP.ncap - 1; c > 1; c--) {   // drop the last velocity capture (lowest rank) that is not V
        gvp_cap_t *k = &GP.cap[c];
        if ((k->kind == PP_K_VXY || k->kind == PP_K_VZW) && !(V.ok && k->a == V.addr)) {
            uint32_t j = k->j;
            for (uint32_t m = (uint32_t)c; m + 1u < GP.ncap; m++) GP.cap[m] = GP.cap[m + 1u];
            GP.ncap--;
            return (int)j;
        }
    }
    return -1;
}
static void gvp_plan_ev(uint32_t j4, uint32_t j8)
{
    // the other depth (bpc 8)
    int bz = -1;
    for (int i = 0; i < GQ.nzx; i++) {
        if (GQ.zx[i].base == S.zaddr) continue;
        if (GE.taa_depth && GQ.zx[i].base == GE.taa_depth) { bz = i; break; }
        if (bz < 0 || GQ.zx[i].draws > GQ.zx[bz].draws) bz = i;
    }
    if (bz >= 0 && j8 < GP.grid.per_block && GP.ncap < PP_MAXCAP) {
        gvp_cap_t *c = &GP.cap[GP.ncap++];
        memset(c, 0, sizeof(*c));
        c->kind = PP_K_DEPTH; c->bpc = 8; c->j = j8++; c->d = GQ.zx[bz].cap; c->a = GQ.zx[bz].base;
        c->w = GQ.zx[bz].w; c->h = GQ.zx[bz].h; c->rtflags = GQ.zx[bz].flags; c->score = -1;   // -1: not the chosen one
    }
    for (int t = 0; t < 2; t++) {   // TAA velocity (16_16 / 16_16_16_16 raw, 32_32 bf16), history (RGBA8)
        // EVPACK-c: only a match of the last two game scans of a TAA pass that is still picked (a ping-pong history
        // alternates between two buffers from scan to scan); an older one is a stale preview
        if (!GQ.tx[t].base || !(t ? GE.taa_hist : GE.taa_vel) || GQ.gscans - GQ.tx[t].seen > 1u) continue;
        uint32_t f = GQ.tx[t].d.fmt, kind = t ? PP_K_RGBA : f == 11u ? PP_K_V32 : PP_K_VXY;
        if (!t && f != 5u && f != 11u && f != 12u) kind = PP_K_RGBA;
        if (gvp_has(GQ.tx[t].base, kind)) continue;
        int j = gvp_slot4(&j4);
        if (j < 0) break;
        gvp_cap_t *c = &GP.cap[GP.ncap++];
        memset(c, 0, sizeof(*c));
        c->kind = kind; c->bpc = 4; c->j = (uint32_t)j; c->d = GQ.tx[t].cap; c->a = GQ.tx[t].base;
        c->w = GQ.tx[t].w; c->h = GQ.tx[t].h; c->rtflags = GQ.tx[t].flags; c->score = 7000 + t;   // 7000 vel, 7001 hist
    }
    for (int i = 0; i < GQ.nv32; i++) {
        if (gvp_has(GQ.v32[i].base, PP_K_V32)) continue;
        int j = gvp_slot4(&j4);
        if (j < 0) break;
        gvp_cap_t *c = &GP.cap[GP.ncap++];
        memset(c, 0, sizeof(*c));
        c->kind = PP_K_V32; c->bpc = 4; c->j = (uint32_t)j; c->d = GQ.v32[i].cap; c->a = GQ.v32[i].base;
        c->w = GQ.v32[i].w; c->h = GQ.v32[i].h; c->rtflags = GQ.v32[i].flags; c->score = 0;
    }
}

static void gvp_plan(int full, int hunt)
{
    memset(&GP.cap, 0, sizeof(GP.cap));
    uint32_t n = 0, j4 = 0, j8 = 0, nv = 0;
    GP.cap[n].kind = PP_K_COLOUR; GP.cap[n].bpc = 4; GP.cap[n].j = j4++; GP.cap[n].w = g_dw; GP.cap[n].h = g_dh; n++;
    GP.hunt = (uint32_t)hunt;
    GP.full = (uint32_t)(full && !hunt);
    if (hunt) { GP.ncap = n; return; }
    if (S.depth_ok && S.zaddr) {
        gvp_cap_t *c = &GP.cap[n++];
        c->kind = PP_K_DEPTH; c->bpc = 8; c->j = j8++; c->d = S.zcap; c->a = S.zaddr; c->w = S.zw; c->h = S.zh;
        c->zrev = (uint32_t)S.zrev;
        for (int i = 0; i < GQ.nzf; i++) if (GQ.zf[i].base == S.zaddr) c->rtflags = GQ.zf[i].flags;
    }
    if (V.ok && V.addr && !V.d.depth && (V.d.fmt == 5u || V.d.fmt == 12u)) {   // gv's own velocity target first
        int k = -1;
        for (int i = 0; i < GQ.nvc; i++) if (GQ.vc[i].base == V.addr) k = i;
        if (k < 0) {
            if (GQ.nvc < 8) k = GQ.nvc++;
            else { k = 0; for (int i = 1; i < 8; i++) if (GQ.vc[i].score < GQ.vc[k].score) k = i; }
            memset(&GQ.vc[k], 0, sizeof(GQ.vc[k]));
            GQ.vc[k].base = V.addr; GQ.vc[k].d = V.d; GQ.vc[k].cap = V.d; GQ.vc[k].w = V.w; GQ.vc[k].h = V.h;
        }
        GQ.vc[k].score = 100000;   // ranked first
    }
    int ord[8], m = GQ.nvc;
    for (int i = 0; i < m; i++) ord[i] = i;
    for (int i = 1; i < m; i++) for (int k = i; k > 0 && gvp_rank(ord[k]) > gvp_rank(ord[k - 1]); k--) {
        int t = ord[k]; ord[k] = ord[k - 1]; ord[k - 1] = t;
    }
    for (int i = 0; i < m && nv < PP_MAXVEL && n < PP_MAXCAP; i++) {
        const int v = ord[i];
        for (uint32_t zw = 0; zw < (GQ.vc[v].d.fmt == 12u ? 2u : 1u) && nv < PP_MAXVEL && n < PP_MAXCAP; zw++) {
            gvp_cap_t *c = &GP.cap[n++];
            c->kind = zw ? PP_K_VZW : PP_K_VXY; c->bpc = 4; c->j = j4++; c->d = GQ.vc[v].cap; c->a = GQ.vc[v].base;
            c->w = GQ.vc[v].w; c->h = GQ.vc[v].h; c->rtflags = GQ.vc[v].flags; c->score = GQ.vc[v].score;
            nv++;
        }
    }
    GP.ncap = n;
    if (GE.req && !hunt) gvp_plan_ev(j4, j8);
#ifdef GVCAM_HOOK
    gvcam_pair_plan(hunt);
#endif
}

// ---- full scene writer: pp_scene_hdr_t, Y0, C0, Y1, C1, depth (24 bits), pad; streamed from the full block
static void gvp_fw_flush(void)
{
    if (GQ.fw_stage_n && GQ.ffd >= 0) sceKernelWrite(GQ.ffd, GQ.stage, GQ.fw_stage_n);
    GQ.fbytes += GQ.fw_stage_n;
    GQ.fw_stage_n = 0;
}
static void gvp_fw_put(const void *p, uint32_t n)
{
    if (GQ.fw_stage_n + n > sizeof(GQ.stage)) gvp_fw_flush();
    memcpy(GQ.stage + GQ.fw_stage_n, p, n);
    GQ.fw_stage_n += n;
    GQ.fw_left -= n;
}
static void gvp_ftext(const char *s)
{
    if (GQ.ffd < 0) return;
    size_t n = strlen(s), pad = (4u - ((n + 8u) & 3u)) & 3u;
    uint32_t h[2] = { PP_R_TEXT, (uint32_t)(8u + n + pad) };
    uint64_t t = sceKernelGetProcessTime();
    static const char z[4] = { 0, 0, 0, 0 };
    gvp_fw_put(h, 8); gvp_fw_put(&t, 8); gvp_fw_put(s, (uint32_t)n); gvp_fw_put(z, (uint32_t)pad);
    gvp_fw_flush();
}
static int gvp_fopen(void)
{
    if (GQ.ffd >= 0) return 1;
    if (GQ.fopen_tried) return 0;
    GQ.fopen_tried = 1;
    char path[112], old[120];
    snprintf(path, sizeof(path), GVP_DIR "/pairs-%s-%s.bin", g_title, g_appver[0] ? g_appver : "unknown");
    snprintf(old, sizeof(old), GVP_DIR "/pairs-%s-%s.old.bin", g_title, g_appver[0] ? g_appver : "unknown");
    sceKernelUnlink(old);
    rename(path, old);
    GQ.ffd = sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (GQ.ffd < 0) { gvp_say("PAIRS full: cannot open the pairs file: full scenes off"); return 0; }
    GQ.fbytes = 0;
    GQ.fw_left = 1u << 20;   // the text records below
    gvp_fw_put(PP_FULL_MAGIC, 8);
    gvp_fw_flush();
    char t[200];
    snprintf(t, sizeof(t), "OPEN pairs v1 title %s ver %s scenes %u cap %u MB gap %u s: colour YCoCg 4:2:0 (pcopy8), depth "
             "of T f32 top 24 bits", g_title, g_appver[0] ? g_appver : "?", GQ.cfg.scenes, GQ.cfg.full_cap_mb, GQ.cfg.gap_s);
    gvp_ftext(t);
    return 1;
}
static void gvp_fclose(const char *why)
{
    if (GQ.ffd < 0) return;
    GQ.fw_left = 1u << 20;
    gvp_ftext(why);
    sceKernelClose(GQ.ffd);
    GQ.ffd = -1;
}
// start writing the scene of the two slots (both done); 1 started, 0 the pairs file cannot be opened, -1 cap reached
static int gvp_fw_start(const pp_motion_t *mo, uint32_t pair_index)
{
    const gvp_cap_t *zc = NULL;
    for (uint32_t c = 0; c < GP.ncap; c++) if (GP.cap[c].kind == PP_K_DEPTH && (GPS[1].cmask & (1u << c))) zc = &GP.cap[c];
    int zok = zc && (GPS[1].fmask & 2u);
    uint32_t w = g_dw, h = g_dh, zw = zok ? zc->w : 0, zh = zok ? zc->h : 0;
    uint64_t len = pp_scene_bytes(w, h, zw, zh);
    if (GQ.fbytes + len + 8u + 4096u > (uint64_t)GQ.cfg.full_cap_mb << 20) return -1;
    if (!gvp_fopen()) return 0;
    char t[240];
    snprintf(t, sizeof(t), "SCENE %u: frames %u,%u dt %.1f ms, mad %.2f moving %.2f, colour %ux%u, depth %s %ux%u %s%s, "
             "%llu bytes", GQ.scenes, GPS[0].frame, GPS[1].frame, (double)(GPS[1].t_end - GPS[0].t_end) / 1000.0,
             (double)mo->mad, (double)mo->moving, w, h, zok ? pm4_fmt_name(1, zc->d.fmt) : "none", zw, zh,
             zok && zc->zrev ? "reversed" : "", zok && (zc->rtflags & PM4RT_COMPRESSED) ? " HTILE" : "", (unsigned long long)len);
    GQ.fw_left = 1u << 20;
    gvp_ftext(t);
    pp_scene_hdr_t sh;
    memset(&sh, 0, sizeof(sh));
    sh.index = GQ.scenes; sh.w = w; sh.h = h;
    sh.flags = (zok ? 1u : 0u) | (zok && zc->zrev ? 2u : 0u) | (zok && (zc->rtflags & PM4RT_COMPRESSED) ? 4u : 0u);
    sh.frame0 = GPS[0].frame; sh.frame1 = GPS[1].frame; sh.t0_us = GPS[0].t_end; sh.t1_us = GPS[1].t_end;
    sh.mad = mo->mad; sh.moving = mo->moving;
    volatile uint64_t *c0 = (volatile uint64_t *)GVP_CTL(0), *c1 = (volatile uint64_t *)GVP_CTL(1);
    sh.gpu_ms0 = c0[3] > c0[2] ? (float)gvp_ms(c0[3] - c0[2]) : -1.0f;
    sh.gpu_ms1 = c1[3] > c1[2] ? (float)gvp_ms(c1[3] - c1[2]) : -1.0f;
    sh.zw = zw; sh.zh = zh; sh.zfmt = zok ? zc->d.fmt : 0; sh.colour_codec = 1; sh.depth_codec = zok ? 1u : 0u;
    sh.pair_index = pair_index;
    uint32_t hd[2] = { PP_R_SCENE, (uint32_t)len };
    GQ.fw_left = len + 8u;
    gvp_fw_put(hd, 8);
    gvp_fw_put(&sh, sizeof(sh));
    GQ.fw_w = w; GQ.fw_h = h; GQ.fw_zw = zw; GQ.fw_zh = zh; GQ.fw_zp = zok ? (zw + 63u) & ~63u : 0;
    GQ.fw_phase = 0; GQ.fw_row = 0; GQ.fw_on = 1;
    return 1;
}
static void gvp_fw_tick(void)
{
    uint64_t t0 = sceKernelGetProcessTime();
    uint8_t row[1920 * 3];
    while (GQ.fw_on && sceKernelGetProcessTime() - t0 < GVP_FW_BUDGET) {
        for (int i = 0; i < 16 && GQ.fw_on; i++) {
            uint32_t ph = (uint32_t)GQ.fw_phase, r = GQ.fw_row;
            if (ph <= 3u) {   // 0 Y0, 1 C0, 2 Y1, 3 C1
                const uint32_t *pk = (const uint32_t *)(g_gpf + (ph / 2u) * GVP_FULL_C);
                uint32_t rows = (ph & 1u) ? (GQ.fw_h + 1u) / 2u : GQ.fw_h;
                if (r < rows) {
                    if (ph & 1u) { pp_ycocg_c_row(pk + (size_t)(2u * r) * GQ.fw_w / 2u, GQ.fw_w, row); gvp_fw_put(row, (GQ.fw_w / 2u) * 2u); }
                    else { pp_ycocg_y_row(pk + (size_t)r * GQ.fw_w / 2u, GQ.fw_w, row); gvp_fw_put(row, GQ.fw_w); }
                    GQ.fw_row++;
                } else { GQ.fw_phase++; GQ.fw_row = 0; }
            } else if (ph == 4u) {
                if (r < GQ.fw_zh) {
                    pp_depth24_row((const uint32_t *)(g_gpf + GVP_FULL_Z) + (size_t)r * GQ.fw_zp, GQ.fw_zw, row);
                    gvp_fw_put(row, GQ.fw_zw * 3u);
                    GQ.fw_row++;
                } else { GQ.fw_phase++; GQ.fw_row = 0; }
            } else {
                static const uint8_t z[4] = { 0, 0, 0, 0 };
                if (GQ.fw_left > 0 && GQ.fw_left < 4u) gvp_fw_put(z, (uint32_t)GQ.fw_left);
                gvp_fw_flush();
                GQ.fw_on = 0;
                GQ.scenes++;
            }
        }
    }
}

static void gvp_reset_slots(void)
{
    __atomic_store_n(&GPS[0].st, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&GPS[1].st, 0, __ATOMIC_RELEASE);
}

// one capture's grid of slot s as rows (stride 480 cells)
static const uint8_t *gvp_cells(int s, const gvp_cap_t *c) { return GVP_GRID(s) + pp_cap_off(&GP.grid, c->bpc, c->j); }

static void gvp_write_pair_to(const pp_motion_t *mo, int with_scene, const evp_ops_t *ev);
static void gvp_write_pair(const pp_motion_t *mo, int with_scene) { gvp_write_pair_to(mo, with_scene, NULL); }
// ev: the evidence pack's writer (the pair goes there, flags 2 = evpack, 4 = no camera motion), NULL = the profile
static void gvp_write_pair_to(const pp_motion_t *mo, int with_scene, const evp_ops_t *ev)
{
    const pp_grid_t *g = &GP.grid;
    uint32_t len = (uint32_t)sizeof(pp_pair_hdr_t);
    for (uint32_t c = 0; c < GP.ncap; c++) len += (uint32_t)sizeof(pp_cap_hdr_t) + 2u * g->gw * g->gh * GP.cap[c].bpc;
    char t[400];
    int o = snprintf(t, sizeof(t), "PAIR %u: frames %u,%u dt %.1f ms, mad %.2f moving %.2f ystd %.1f/%.1f, grid %ux%u, "
                     "%u bytes%s | caps:", GQ.index, GPS[0].frame, GPS[1].frame,
                     (double)(GPS[1].t_end - GPS[0].t_end) / 1000.0, (double)mo->mad, (double)mo->moving,
                     (double)mo->ystd0, (double)mo->ystd1, g->gw, g->gh, len, with_scene ? ", full scene" : "");
    for (uint32_t c = 0; c < GP.ncap && o > 0 && (size_t)o + 48u < sizeof(t); c++) {
        const gvp_cap_t *k = &GP.cap[c];
        int e = snprintf(t + o, sizeof(t) - (size_t)o, " %s%s %ux%u%s",
                         k->kind == PP_K_COLOUR ? "colour" : k->kind == PP_K_DEPTH ? pm4_fmt_name(1, k->d.fmt) : pm4_fmt_name(0, k->d.fmt),
                         k->kind == PP_K_VZW ? ".zw" : k->kind == PP_K_VXY ? ".xy" : k->kind == PP_K_V32 ? ".bf16" :
                         k->kind == PP_K_RGBA ? ".rgba8" : "", k->w, k->h,
                         ((GPS[0].cmask & GPS[1].cmask) >> c) & 1u ? "" : "(missing)");
        if (e > 0) o += e;
    }
    int (*ro)(uint32_t, uint32_t) = ev ? ev->rec_open : prof_rec_open;
    void (*rp)(const void *, uint32_t) = ev ? ev->rec_put : prof_rec_put;
    void (*rc)(void) = ev ? ev->rec_close : prof_rec_close;
    if (!ro(PROF_R_PAIR, len)) {
        gvp_say(ev ? "EVPACK: the pack is closed or full: pair not written" : "PAIRS: profile closed or full: pair not written");
        if (ev) GE.result = -1;
        return;
    }
    pp_pair_hdr_t ph;
    memset(&ph, 0, sizeof(ph));
    ph.index = GQ.index; ph.gw = g->gw; ph.gh = g->gh; ph.k = g->k;
    ph.frame0 = GPS[0].frame; ph.frame1 = GPS[1].frame; ph.flags = with_scene ? 1u : 0u; ph.ncap = GP.ncap;
    if (ev) ph.flags |= 2u | (mo->why != PP_OK ? 4u : 0u);
    ph.t0_us = GPS[0].t_end; ph.t1_us = GPS[1].t_end;
    ph.mad = mo->mad; ph.moving = mo->moving; ph.ystd0 = mo->ystd0; ph.ystd1 = mo->ystd1;
    volatile uint64_t *c0 = (volatile uint64_t *)GVP_CTL(0), *c1 = (volatile uint64_t *)GVP_CTL(1);
    ph.gpu_ms0 = c0[3] > c0[2] ? (float)gvp_ms(c0[3] - c0[2]) : -1.0f;
    ph.gpu_ms1 = c1[3] > c1[2] ? (float)gvp_ms(c1[3] - c1[2]) : -1.0f;
    ph.disp_w = g_dw; ph.disp_h = g_dh;
    rp(&ph, sizeof(ph));
    for (uint32_t c = 0; c < GP.ncap; c++) {
        const gvp_cap_t *k = &GP.cap[c];
        pp_cap_hdr_t ch;
        memset(&ch, 0, sizeof(ch));
        ch.kind = (uint16_t)k->kind; ch.bpc = (uint16_t)k->bpc;
        if (k->kind == PP_K_COLOUR) {
            ch.fmt = GPS[1].dfmt; ch.num = 0; ch.pitch = GPS[1].dpitch; ch.tile = GPS[1].dtile; ch.alloc_h = g_dh; ch.addr = GPS[1].caddr;
        } else { ch.fmt = k->d.fmt; ch.num = k->d.num; ch.pitch = k->d.pitch; ch.tile = k->d.tile; ch.alloc_h = k->d.alloc_h; ch.addr = k->a; }
        ch.w = k->w; ch.h = k->h; ch.rtflags = k->rtflags; ch.score = k->score; ch.zrev = k->zrev;
        ch.emitted = ((GPS[0].cmask >> c) & 1u) | (((GPS[1].cmask >> c) & 1u) << 1);
        ch.nz0 = ((volatile uint32_t *)GVP_STAT(0, c))[1]; ch.nz1 = ((volatile uint32_t *)GVP_STAT(1, c))[1];
        rp(&ch, sizeof(ch));
    }
    for (uint32_t c = 0; c < GP.ncap; c++)
        for (int s = 0; s < 2; s++) {
            const uint8_t *b = gvp_cells(s, &GP.cap[c]);
            for (uint32_t r = 0; r < g->gh; r++) rp(b + (size_t)r * 480u * GP.cap[c].bpc, g->gw * GP.cap[c].bpc);
        }
    rc();
    if (ev) {
        ev->text(t);
        GE.result = 1;
        return;
    }
    gvp_say(t);
    GQ.kept++;
    GQ.index++;
}

static void gvp_summary(const char *when)
{
    char t[300];
    snprintf(t, sizeof(t), "PAIRS %s: probes %u (keep %u, of them failed the motion test %u), kept %u/%u, scenes %u/%u%s | "
             "rejected static %u, cut %u, flat %u, local %u | failed: no room / refused %u, not consecutive %u, timeout %u, "
             "memory %u | gpu ms per frame: hunt %.3f (%u), keep %.3f (%u) | candidates %d", when, GQ.probes, GQ.keeps,
             GQ.keep_fail, GQ.kept, GQ.cfg.n, GQ.scenes, GQ.cfg.full ? GQ.cfg.scenes : 0u,
             GQ.cfg.full ? "" : " (pairs_full off)", GQ.rej[PP_STATIC], GQ.rej[PP_CUT], GQ.rej[PP_FLAT], GQ.rej[PP_LOCAL],
             GQ.fail_emit, GQ.fail_gap, GQ.timeouts, GQ.nomem, GQ.gpu_n[0] ? gvp_ms(GQ.gpu_ticks[0] / GQ.gpu_n[0]) : -1.0,
             GQ.gpu_n[0], GQ.gpu_n[1] ? gvp_ms(GQ.gpu_ticks[1] / GQ.gpu_n[1]) : -1.0, GQ.gpu_n[1], GQ.nvc);
    gvp_say(t);
}

static void gvp_free_all(void)
{
    GPS[0].fs = 0; GPS[1].fs = 0;   // EVPACK-c: called only with both labels seen (gvp_gpu_idle / gvp_eval): nothing in flight
    if (g_gpf) { sceKernelMunmap(g_gpf, g_gpf_sz); g_gpf = NULL; }
    if (g_gpg && !g_gpg_pool) sceKernelMunmap(g_gpg, g_gpg_sz);   // the pool part stays (bump arena, lives with the game)
    g_gpg = NULL;
    if (g_gpm) { sceKernelMunmap(g_gpm, g_gpm_sz); g_gpm = NULL; }
}

static void gvp_eval(uint64_t now)
{
    int st0 = __atomic_load_n(&GPS[0].st, __ATOMIC_ACQUIRE), st1 = __atomic_load_n(&GPS[1].st, __ATOMIC_ACQUIRE);
    // a claimed slot (1) belongs to the submit thread until its next submit call emits or fails it: wait, however long
    if (st0 == 1 || st1 == 1) return;
    volatile uint64_t *c0 = (volatile uint64_t *)GVP_CTL(0), *c1 = (volatile uint64_t *)GVP_CTL(1);
    int d0 = st0 == 2 && (uint32_t)c0[1] == GPS[0].fs, d1 = st1 == 2 && (uint32_t)c1[1] == GPS[1].fs;
    if ((st0 == 2 && !d0) || (st1 == 2 && !d1)) {
        if (now - GQ.t_arm < GVP_WAIT_US) return;
        GQ.timeouts++; GQ.stuck = 1;   // an emitted fragment never finished: never reuse its memory
        gvp_say("PAIRS stopped: a fragment was not done 1.5 s after the probe was armed (memory kept, no more probes)");
        return;
    }
    if (!(d0 && d1)) {
        GQ.fail_emit++;
        gvp_reset_slots();
        return;
    }
    int kp = GP.hunt ? 0 : 1;
    GQ.gpu_ticks[kp] += (c0[3] > c0[2] ? c0[3] - c0[2] : 0) + (c1[3] > c1[2] ? c1[3] - c1[2] : 0); GQ.gpu_n[kp] += 2;
    if (GPS[1].frame != GPS[0].frame + 1u || !(GPS[0].cmask & GPS[1].cmask & 1u)) { GQ.fail_gap++; gvp_reset_slots(); return; }
    const pp_grid_t *g = &GP.grid;
    gvp_fresh(GVP_GRID(0), 2u * g->slot_bytes);   // pool: drop stale CPU lines before reading what the GPU wrote
    pp_luma((const uint32_t *)gvp_cells(0, &GP.cap[0]), 480u, g->gw, g->gh, GQ.y0);
    pp_luma((const uint32_t *)gvp_cells(1, &GP.cap[0]), 480u, g->gw, g->gh, GQ.y1);
    pp_motion_t mo;
    int why = pp_motion(GQ.y0, GQ.y1, g->gw, g->gh, &GQ.cfg, &mo);
    int ev = GE.req && GE.w && !GP.hunt && GP.ncap && (why == PP_OK || GE.req == 2);   // evpack: this KEEP probe is its pair
    if (why != PP_OK && !ev) { GQ.rej[why]++; GQ.keep_fail += !GP.hunt; GE.still += GE.req != 0; gvp_reset_slots(); return; }
    if (GP.hunt) { GQ.keep_next = 1; gvp_reset_slots(); return; }   // stage 2 on the next frames
#ifdef GVCAM_HOOK
    gvcam_on_pair(now);
#endif
    if (ev) {
        mo.why = why;
        gvp_write_pair_to(&mo, 0, GE.w);
        if (GE.result > 0 && GE.cam) GE.cam(GE.w, GPS[0].frame, GPS[1].frame);
        GE.req = 0;
        gvp_reset_slots();
        if (GQ.off || GQ.done) gvp_free_all();   // the pairs were off / done: the evidence probe's memory goes now
        return;
    }
    int want_pair = GQ.kept < GQ.cfg.n && (!GQ.t_keep || now - GQ.t_keep >= (uint64_t)GQ.cfg.gap_s * 1000000u);
    int full_due = GQ.cfg.full && !GQ.fw_on && GQ.scenes < GQ.cfg.scenes &&
                   (!GQ.t_scene || now - GQ.t_scene >= (uint64_t)GQ.cfg.gap_s * 1000000u);
    int scene = GP.full && full_due && g_gpf && (GPS[0].fmask & GPS[1].fmask & 1u);
    if (scene) {
        int r = gvp_fw_start(&mo, want_pair ? GQ.index : 0xFFFFFFFFu);
        if (r <= 0) {
            scene = 0;
            GQ.cfg.full = 0;
            if (r < 0) { gvp_fclose("END cap reached"); gvp_say("PAIRS full: the pairs file cap is reached: full scenes done"); }
        }
    }
    if (scene) GQ.t_scene = now;
    if (want_pair) { gvp_write_pair(&mo, scene); GQ.t_keep = now; }
    gvp_reset_slots();
}

// EVPACK-b (review B1): the GPU is done with both slots' fragments: every emitted fragment (fs != 0, kept even when
// searchmode_set_locked zeroes the slot states) has written its done label. Only then may the control / grid / full
// blocks be unmapped
static int gvp_gpu_idle(void)
{
    if (!g_gpm) return 1;
    for (int s = 0; s < 2; s++) {
        uint32_t fs = __atomic_load_n(&GPS[s].fs, __ATOMIC_ACQUIRE);
        if (fs && (uint32_t)((volatile uint64_t *)GVP_CTL(s))[1] != fs) return 0;
    }
    return 1;
}
// evpack: the evidence request is withdrawn (part closed / timed out). Memory mapped only for it (pairs off / done) is
// freed once no fragment is in flight; 1 = nothing left to free
static int gvp_ev_release(void)
{
    GE.req = 0;
    if (!(GQ.off || GQ.done) || GQ.stuck || !(g_gpm || g_gpg || g_gpf)) return 1;
    if (__atomic_load_n(&GP.want, __ATOMIC_ACQUIRE) > 0 || g_gp_pend >= 0) {
        __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE);
        return 0;
    }
    int st0 = __atomic_load_n(&GPS[0].st, __ATOMIC_ACQUIRE), st1 = __atomic_load_n(&GPS[1].st, __ATOMIC_ACQUIRE);
    if (st0 == 1 || st1 == 1) return 0;   // claimed by the submit thread
    if (!gvp_gpu_idle()) return 0;        // EVPACK-b: by the done labels, not by st (LOCK zeroes st, review B1)
    gvp_reset_slots();
    gvp_free_all();
    return 1;
}

static void gvp_init(void)
{
    GQ.init = 1;
    GQ.ffd = -1;
    pp_cfg_default(&GQ.cfg);
    char b[512];
    if (gvp_flag("pairs", b, (int)sizeof(b))) pp_cfg_pairs(&GQ.cfg, b);
    if (gvp_flag("pairs_full", b, (int)sizeof(b))) pp_cfg_full(&GQ.cfg, b, g_title, gv_same_title);
    pp_grid(GQ.cfg.k, &GP.grid);
    char t[240];
    snprintf(t, sizeof(t), "PAIRS config: grid %ux%u, pairs %s n %u gap %u s hunt %u ms probes <= %u, band mad %.1f..%.1f "
             "moving >= %.2f | pairs_full %s scenes %u cap %u MB | pcopy8 %s", GP.grid.gw, GP.grid.gh, GQ.cfg.on ? "on" : "off",
             GQ.cfg.n, GQ.cfg.gap_s, GQ.cfg.hunt_ms, GQ.cfg.probes, (double)GQ.cfg.mad_lo, (double)GQ.cfg.mad_hi,
             (double)GQ.cfg.move_frac, GQ.cfg.full ? "on" : "off", GQ.cfg.scenes, GQ.cfg.full_cap_mb,
             g_gp_off_pcopy ? "yes" : "no");
    gvp_say(t);
    if (!GQ.cfg.on) { GQ.off = 1; return; }
    if (GQ.cfg.full && !g_gp_off_pcopy) { GQ.cfg.full = 0; gvp_say("PAIRS full: pcopy8 not loaded: full scenes off"); }
}

// gv_io_tick (IO thread, g_live)
static void gvp_tick(uint64_t now)
{
    int ev = GE.req != 0;          // evpack: an evidence probe runs even with the pairs off / done / the profile off
    if (GQ.stuck) { if (ev) { GE.result = -1; GE.req = 0; } return; }
    if (GQ.off && !ev) return;
    if (!ev && !prof_enabled()) return;   // pairs live in the profile
    if (!GQ.init) gvp_init();
    if (GQ.off && !ev) return;
    if (!ev && GQ.done) return;
    if (!GQ.t_sum) GQ.t_sum = now;
    if (now - GQ.t_sum >= GVP_SUM_US && GQ.probes) { GQ.t_sum = now; gvp_summary("state"); }
    if (GQ.fw_on) gvp_fw_tick();
    int fdone = !GQ.cfg.full || GQ.scenes >= GQ.cfg.scenes;
    if (!ev && GQ.kept >= GQ.cfg.n && fdone && !GQ.fw_on && __atomic_load_n(&GP.want, __ATOMIC_ACQUIRE) == 0 && gvp_gpu_idle() &&
        __atomic_load_n(&GPS[0].st, __ATOMIC_ACQUIRE) == 0 && __atomic_load_n(&GPS[1].st, __ATOMIC_ACQUIRE) == 0) {
        gvp_summary("done");
        gvp_fclose("END done");
        gvp_free_all();
        GQ.off = 1;
        GQ.done = 1;
        {
            char vb[160];
            snprintf(vb, sizeof(vb), "SUMMARY %s ver %s PAIRS_DONE: kept %u/%u scenes %u/%u probes %u",
                     g_title, g_appver, GQ.kept, GQ.cfg.n, GQ.scenes, GQ.cfg.full ? GQ.cfg.scenes : 0u, GQ.probes);
            gvw_note("%s\n", vb);
            gvp_say(vb);
            snprintf(vb, sizeof(vb), "VERDICT %s ver %s PAIRS_DONE: kept %u/%u scenes %u/%u",
                     g_title, g_appver, GQ.kept, GQ.cfg.n, GQ.scenes, GQ.cfg.full ? GQ.cfg.scenes : 0u);
            gvp_say(vb);
            prof_flush_now();
        }
        return;
    }
    if (__atomic_load_n(&GP.want, __ATOMIC_ACQUIRE) > 0) {   // armed: emitted in time or dropped
        if (now - GQ.t_arm > GVP_WAIT_US) {
            // nothing claimed / emitted for 1.5 s (no frames: pause, loading): cancel. The submit thread only
            // touches a slot while want > 0, so after this store at most one claim can still race: checked below
            __atomic_store_n(&GP.want, 0, __ATOMIC_RELEASE);
        }
        return;
    }
    if (__atomic_load_n(&GPS[0].st, __ATOMIC_ACQUIRE) || __atomic_load_n(&GPS[1].st, __ATOMIC_ACQUIRE)) {
        gvp_eval(now);
        return;
    }
    if (g_gp_pend >= 0) return;   // a cancelled claim the submit thread has not dropped yet
    if (!ev && GQ.probes >= GQ.cfg.probes) {
        if (GQ.probes == GQ.cfg.probes) { GQ.probes++; gvp_summary("probe limit"); }
        return;
    }
    if (ev && (!g_off_gvc8 || !g_gpu_)) { GE.result = -1; GE.req = 0; return; }   // no capture shader: no preview
    // gates: the canvas uses targets (FG on, not inert / stopped), the last scan was a game frame, a shown 8-bit frame
    if (g_probe_idle || (g_gvscan && g_scan_blocked) || !GQ.last_game || (g_pd_dfmt != 9u && g_pd_dfmt != 10u) ||
        g_pd_dpitch < g_dw || !g_off_gvc8 || !g_gpu_)
        return;
#ifdef GVCAM_HOOK
    if (gvcam_busy()) return;
#endif
    int pair_due = ev || (GQ.kept < GQ.cfg.n && (!GQ.t_keep || now - GQ.t_keep >= (uint64_t)GQ.cfg.gap_s * 1000000u));
    int full_due = !ev && GQ.cfg.full && !GQ.fw_on && GQ.scenes < GQ.cfg.scenes &&
                   (!GQ.t_scene || now - GQ.t_scene >= (uint64_t)GQ.cfg.gap_s * 1000000u);
    if (!pair_due && !full_due) return;
    int keep = GQ.keep_next || GE.req == 2, full = keep && full_due;
    uint32_t hunt_us = ev ? 250000u : GQ.cfg.hunt_ms * 1000u;   // evpack: a probe every 0.25 s while its pair is due
    if (!keep && GQ.t_probe && now - GQ.t_probe < (uint64_t)hunt_us) return;
    GQ.keep_next = 0;
    GQ.keeps += (uint32_t)keep;
    if (!g_gpm) {
        size_t gsz = (2u * GP.grid.slot_bytes + 0xFFFFu) & ~(size_t)0xFFFFu;
        int pool = g_gp_pool && g_gp_pool_sz >= gsz;
        g_gpm_sz = GVP_CTL_SZ;
        g_gpm = (uint8_t *)gvp_map(g_gpm_sz, pool ? 2u << 20 : 16u << 20, "control block");
        if (!g_gpm) { GQ.nomem++; GQ.off = 1; if (ev) { GE.result = -1; GE.req = 0; } return; }
        if (pool) { g_gpg = g_gp_pool; g_gpg_sz = gsz; g_gpg_pool = 1; gvp_fresh(g_gpg, gsz); }
        else {
            g_gpg_sz = gsz;
            g_gpg = (uint8_t *)gvp_map(g_gpg_sz, 16u << 20, "grid block");
            if (!g_gpg) { sceKernelMunmap(g_gpm, g_gpm_sz); g_gpm = NULL; GQ.nomem++; GQ.off = 1; if (ev) { GE.result = -1; GE.req = 0; } return; }
        }
        char t[200];
        snprintf(t, sizeof(t), "PAIRS memory: control 0x%zx FlexibleMemory, grids 0x%zx %s, 0 DirectMemory", g_gpm_sz, g_gpg_sz,
                 pool ? "in the netpool tail (0 game memory)" : "FlexibleMemory");
        gvp_say(t);
    }
    if (full && !g_gpf) {
        if (g_dw > GVP_FULL_W || g_dh > GVP_FULL_H) { GQ.cfg.full = 0; gvp_say("PAIRS full: display larger than 1920x1088: full scenes off"); full = 0; }
        else {
            g_gpf_sz = (GVP_FULL_SZ + 0xFFFFu) & ~(size_t)0xFFFFu;
            g_gpf = (uint8_t *)gvp_map(g_gpf_sz, 32u << 20, "full block");
            if (!g_gpf) { GQ.nomem++; GQ.cfg.full = 0; full = 0; }
        }
    }
    gvp_plan(full, !keep);
    GQ.probes++;
    GQ.t_probe = now; GQ.t_arm = now;
    g_gp_next = 0;
    __atomic_store_n(&GP.want, 2, __ATOMIC_RELEASE);
}
