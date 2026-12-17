// gvcam.h - Stage 1 camera constant-buffer (CB / SRT) runtime observation glue (CAMDESIGN_CARBON.md).
// Included ONCE by gv.c right after gvpairs.h. Strictly observation-only in Stage 1: NEVER modifies the displayed image.
// Zero work, zero memory, zero PM4 packets, and zero logs when /data/bb_probe/cam_cb is absent or off.
// Pure 7-bit ASCII. License: MIT / project own code.

#define GVCAM_CTL_SZ      0x20000u   // 128 KB FlexibleMemory control + PM4 fragments + GPU CB DMA slots
#define GVCAM_CTL(s)      (g_gcm + (uint32_t)(s) * 0x40u)                              // {drain, done, ts0, ts1}
#define GVCAM_STAT(s, c)  (g_gcm + 0x100u + ((uint32_t)(s) * 2u + (uint32_t)(c)) * 16u)
#define GVCAM_TAB(s, c)   (g_gcm + 0x200u + ((uint32_t)(s) * 2u + (uint32_t)(c)) * 0x80u)
#define GVCAM_FRAG(s)     (g_gcm + 0x1000u + (uint32_t)(s) * 0x1000u)                  // 1024 dwords per slot
#define GVCAM_CB(b, s, w) (g_gcm + 0x4000u + ((((uint32_t)(b) * 2u) + (uint32_t)(s)) * PM4_MAX_CAM_WATCH + (uint32_t)(w)) * 0x1000u)
#define GVCAM_BANK_PAIR   0
#define GVCAM_BANK_PROBE  1
#define GVCAM_COL_BLK     (480u * 48u * 4u)
#define GVCAM_DEPTH_BLK   (480u * 48u * 8u)
#define GVCAM_GW          80u        // k = 6 -> 80 x 45 cells (10 x 6 groups of 8x8 = 60 groups, ~0.015 ms GPU)
#define GVCAM_GH          45u
#define GVCAM_GX          10u
#define GVCAM_GY          6u
#define GVCAM_FRAG_DW     1024u
#define GVCAM_WAIT_US     1500000u
#define GVCAM_MAX_CAND    8
#define GVCAM_PERIOD_HUNT 30u        // capture 2 consecutive frames every 30 frames while untrusted (~1 s at 30 fps)
// Stage 1 retires and unmaps memory once 30/30 trusted; periodic post-30/30 health checks belong to Stage 2.
#define GVCAM_UNMAP_DELAY 4u         // minimum completed flips after the last GPU-retired fragment before munmap
#define GVCAM_CPU_MAX_BYTES 8192u    // max cumulative synchronous CPU CB copy per frame in cached WB_ONION memory
// FlexibleMemory kept free for the game when the capture maps its blocks (gv.c: 2 MB under the dev switch camcap)
#ifndef GVCAM_MAP_MARGIN
#define GVCAM_MAP_MARGIN() (16u << 20)
#endif
// camcap R4 (gv.c): a watched per-frame binding NOT resolved on its own frame is not copied from the old address
// (that copy holds another frame's constants: the pair would be F-1 / F+1 or F+1 / F+1). Default: the old behaviour.
#ifndef GVCAM_MEM_KIND
#define GVCAM_MEM_KIND(p) "FlexibleMemory"   // gv.c: DirectMemory on the no-vector path (CAMPROD R9b)
#endif
// CAMPROD R9b: 1 when one of the blocks is DirectMemory (the memory line)
static int gvdm_kind_n(const void *a, const void *b) { return GVCAM_MEM_KIND(a)[0] == 'D' || (b && GVCAM_MEM_KIND(b)[0] == 'D'); }
#ifndef GVCAM_STRICT_WATCH
#define GVCAM_STRICT_WATCH() 0
#endif
// camcap R4 (gv.c): one dev line per evaluated pair (frames, addresses, resolved or not, pose of both matrices)
// camcap R4 (gv.c): the R3 'target near from the scene's own projection' (off with the camcap token r2)
#ifndef GVCAM_ZNEAR_SCENE
#define GVCAM_ZNEAR_SCENE() 1
#endif
// camcap R5 (gv.c): a probe fragment that did not retire: diagnose + retry (default: stop for the session)
#ifndef GVCAM_ZFIX_ON
#define GVCAM_ZFIX_ON() 0   // gv.c: camcap / CAMPROD (R11: not in other builds / titles)
#endif
#ifndef GVCAM_STUCK_RETRY
#define GVCAM_STUCK_RETRY(st0, st1, d0, d1) 0
#endif
// camcap R5 (gv.c): evaluate the same colour / depth grids against the followed matrices of frame offsets -1, 0, +1
#ifndef GVCAM_OFFSET_EVAL
#define GVCAM_OFFSET_EVAL(bank, ci, gw, gh, zrev_t, eff_zrev, ev) do { } while (0)
#endif
#ifndef GVCAM_PAIR_LOG
#define GVCAM_PAIR_LOG(bank, w, ci, pv, cv, rot) do { } while (0)
#endif

// camsplit: gv.c turns the derived ViewProj on with cam_mv (GVCAM_SPLIT_ON() = g_cammv); host harnesses: off
#ifndef GVCAM_SPLIT_ON
#define GVCAM_SPLIT_ON() 0
#endif

typedef struct {
    int      used, dead, seeded;
    uint64_t base;
    uint32_t bytes, flags, zdraws, cs_taa, same_va_n;
    int32_t  score;
    uint8_t  stage, ud_slot, kind;
    uint16_t tbl_dw, min_draws;
    uint8_t  vp_known, pair_checked, layout, zmode, cam_rel, prefer_gpu, resets;
    uint32_t off_dw, vp_empty, vp_miss, cuts;
    uint32_t unseen;                 // CAMLIVE: probes of this watched binding without a snapshot pair
    int32_t  prev_dw;
    float    fx, fy;                 // camtrust: intrinsics of the found ViewProj (cam_refind after a move)
    uint8_t  zfix;                   // camcap R2: 1 + the candidate whose near the target took (R3), 0 = not logged yet
    float    last_fx, last_near;     // camcap R3: the matrix of the last evaluation (zfix finds the scene's own near)
    uint32_t last_eval;
    cam_trust_t tr;
} gvcam_cand_t;

typedef struct {
    int        ok, zrev;
    pm4_desc_t zd, zcap;
    uint64_t   zaddr;
    uint32_t   zw, zh, zord;
} gvcam_zsnap_t;

typedef struct {
    uint32_t        ver;
    int             nwatch, need_watch;
    int             watch_idx[PM4_MAX_CAM_WATCH];
    uint64_t        base[PM4_MAX_CAM_WATCH];
    uint32_t        bytes[PM4_MAX_CAM_WATCH];
    uint32_t        flags[PM4_MAX_CAM_WATCH];
    uint32_t        off_dw[PM4_MAX_CAM_WATCH];
    int32_t         prev_dw[PM4_MAX_CAM_WATCH];
    uint8_t         vp_known[PM4_MAX_CAM_WATCH];
    uint8_t         pair_checked[PM4_MAX_CAM_WATCH];
    uint8_t         prefer_gpu[PM4_MAX_CAM_WATCH];
    uint8_t         layout[PM4_MAX_CAM_WATCH];   // CAMSPLIT-b S2: the submit thread reads the layout from the plan
    pm4_cam_watch_t watch[PM4_MAX_CAM_WATCH];
    int             camz_ok;         // CAMFIX: watch anchor = geometry-pass depth from pm4_rank (cam_main_*), else gv depth
    pm4_desc_t      camz_desc;
    uint32_t        camz_ord;
} gvcam_plan_t;

typedef struct {
    volatile int st;                 // 0 free, 1 claimed at frame_end, 2 emitted, 3 failed
    uint32_t frame, fidx, fs, cmask;
    uint64_t caddr, t_end;
    uint32_t dfmt, dpitch, dtile;
    gvcam_zsnap_t z;
} gvcam_slot_t;

// Dynamically mapped cached WB_ONION CPU scratch (ctl + PM4 + DMA slots + CPU CB snapshots + pf + dq + eval buffers)
typedef struct {
    uint8_t     ctl[GVCAM_CTL_SZ];
    uint8_t     cb_cpu[2][2][PM4_MAX_CAM_WATCH][4096] __attribute__((aligned(16)));
    uint8_t     y0_u8[GVCAM_GW * GVCAM_GH];
    uint8_t     y1_u8[GVCAM_GW * GVCAM_GH];
    float       yf0[240 * 136];
    float       yf1[240 * 136];
    float       zbuf[240 * 136 * 2];
    pm4_frame_t pf;
    pm4_defer_t dq;
} gvcam_cpu_t;

// GPU-written 80x45 capture grids ONLY (~283 KB; placed in netpool tail when available, else FlexibleMemory)
typedef struct {
    uint8_t     col[GVCAM_COL_BLK];
    uint8_t     pad_c[0x1800];
    uint8_t     depth[GVCAM_DEPTH_BLK];
} gvcam_gpu_t;

static uint8_t *g_gcm = NULL;
static gvcam_cpu_t *g_gcc = NULL;
static size_t g_gcm_sz = 0;
static gvcam_gpu_t *g_gcg = NULL;
static size_t g_gcg_sz = 0;
static int g_gcg_pool = 0;           // 1 when g_gcg lives in g_gp_pool tail (clflush before CPU reads GPU grids)
static gvcam_slot_t GCS[2];
static int g_gcm_pend = -1, g_gcm_next = 0;
static uint32_t g_gcm_fs = 0;
static gvcam_plan_t g_cam_plans[2];
static volatile uint32_t g_cam_plan_i = 0, g_cam_plan_ver = 0;

static struct {
    volatile int want;               // standalone 2-frame 80x45 probe slots still to emit
    volatile int done;               // 1 after 30/30 trusted or g_scan_done / g_scan_only (memory unmapped)
    int      off, stuck, nomem, cache_checked, notified, trusted_any;
    uint32_t unmaps;
    int      ncand, nwatch, need_watch;
    int      slot_nwatch[2][2];
    int      slot_watch_idx[2][2][PM4_MAX_CAM_WATCH];
    uint8_t  slot_found[2][2][PM4_MAX_CAM_WATCH];
    uint8_t  slot_nalt[2][2][PM4_MAX_CAM_WATCH];
    uint64_t slot_va[2][2][PM4_MAX_CAM_WATCH];
    uint32_t slot_bytes[2][2][PM4_MAX_CAM_WATCH];
    uint64_t slot_alt_va[2][2][PM4_MAX_CAM_WATCH][PM4_CAM_ALT_MAX];
    uint32_t slot_alt_bytes[2][2][PM4_MAX_CAM_WATCH][PM4_CAM_ALT_MAX];
    uint32_t slot_cpu_bytes[2][2][PM4_MAX_CAM_WATCH];
    uint32_t slot_cpu_copied[2][2][PM4_MAX_CAM_WATCH];
    uint32_t slot_cpu_total[2][2];
    uint32_t slot_gpu_bytes[2][2][PM4_MAX_CAM_WATCH];
    uint32_t slot_cpu_mask[2][2];
    uint32_t slot_gpu_mask[2][2];
    uint32_t slot_cb_mask[2][2];
    uint32_t last_probe_frame, probes, evals, watch_walks, watch_us_max;
    uint32_t emit_fs[2], last_emit_frame;
    uint8_t  emitted_any, gpu_ready;
    uint64_t watch_us_sum, gpu_ticks;
    uint32_t gpu_n;
    uint64_t t_arm, t_last_scan;
    gvcam_cand_t cand[GVCAM_MAX_CAND];
    // CAMFIX: geometry-pass depth of the last game scan (watch anchor) + the periodic state line
    int        camz_ok;
    pm4_desc_t camz_desc;
    uint32_t   camz_ord, camz_zdraws, scans_seen, camz_miss;
    uint64_t   camz_base, t_state;
    int        said_final;
    cam_ban_t  ban;                  // camtrust: empty checks per binding across pool evictions
    uint32_t   moved, banned_skips;
    uint32_t   split_found;          // camsplit: ViewProj derived from a per-object buffer
    uint32_t   unseen_checks;        // CAMLIVE: empty checks from probes without a snapshot pair
    uint32_t   slot_skip[2][2];      // camcap R4: watches of this slot not resolved on their frame (strict: not copied)
    uint32_t   slot_frame[2][2];     // camcap R4: R.frames when the slot was resolved / copied (gv_frame_end of that frame)
    uint32_t   nonconsec, unresolved;   // camcap R4: probe pairs not consecutive; watch copies refused (strict)
} GCAM;

static void gvcam_say(const char *s)
{
    lg("%s\n", s);
    prof_text(s);
}

static int gvcam_same_title(const char *tok, uint32_t len, const char *title)
{
    if (len != 9u) return 0;
    char id[10];
    memcpy(id, tok, 9u);
    id[9] = 0;
    return gv_same_title(id, title);
}

static int gvcam_read_flag(void)
{
    int fd = sceKernelOpen(GV_DIR "/cam_cb", 0, 0);
    if (fd < 0) return CAM_MODE_OFF;
    char b[256];
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    return cam_flag_decide(b, g_title, gvcam_same_title);
}

static int gvcam_active(void)
{
    return g_camcb && !g_scan_only && !g_scan_done && !__atomic_load_n(&GCAM.done, __ATOMIC_ACQUIRE);
}

static void gvcam_fresh(const volatile void *p, size_t bytes)
{
#if defined(__x86_64__) || defined(_M_X64)
    if (!g_gcg_pool || !bytes) return;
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

static void gvcam_load_with_probe(void)
{
    if (g_scan_only) { g_camcb = 0; return; }
    g_camcb = (gvcam_read_flag() == CAM_MODE_SHADOW) ? 1 : 0;
    if (g_camcb) {
        klog("[bb_probe] cam_cb: title %s shadow observation armed (Stage 1: displayed image untouched)\n", g_title);
    }
}

int gv_cam_load(void *(*alloc)(size_t, size_t, int))
{
    if (g_scan_only) return 0;   // scan-only promises 0 bytes of FlexibleMemory and DirectMemory
    if (g_probe) return g_camcb;
    int fd = sceKernelOpen(GV_DIR "/cam_cb", 0, 0);
    if (fd < 0) return 0;   // no /data/bb_probe/cam_cb: 0 work, 0 memory, 0 logs
    char b[256];
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    gv_read_title();
    if (cam_flag_decide(b, g_title, gvcam_same_title) != CAM_MODE_SHADOW) return 0;
    g_camcb = 1;
    g_gv_alloc = alloc;
    memset(&R, 0, sizeof(R));
    R.pf.readable = pm4_readable;
    R.pf.readable_fresh = pm4_readable_fresh;   // crash3: uncached check before a table read, as gv.c
    R.pf.region_end = pm4_region_end;           // crashfix: table reads clamped to their VM region
    R.pf.clock = pm4_clock;
    R.pf.budget_us = 10000u;
    R.pf.max_dwords = 8u << 20;
    g_gv_neo = sceKernelIsNeoMode() ? 1 : 0;
    prof_set_readable(prof_rd);
    g_probe = 1;
    g_armed = 1;
    klog("[bb_probe] gv: cam_cb standalone shadow observation armed, title %s ver %s (Stage 1: displayed image untouched)\n",
         g_title, g_appver);
    return 1;
}

static int gvcam_ensure_mem(void)
{
    if (!gvcam_active() || GCAM.off || GCAM.stuck) return 0;
    if (g_gcm && g_gcc && g_gcg) return 1;
    pp_grid_t pg2;
    pp_grid(2u, &pg2);
    size_t gvp_resv = (2u * pg2.slot_bytes + 0xFFFFu) & ~(size_t)0xFFFFu;
    g_gcm_sz = (sizeof(gvcam_cpu_t) + 0xFFFFu) & ~(size_t)0xFFFFu;
    g_gcg_sz = (sizeof(gvcam_gpu_t) + 0xFFFFu) & ~(size_t)0xFFFFu;
    int pool = g_gp_pool && g_gp_pool_sz >= gvp_resv + g_gcg_sz;
    // R1: map into locals and publish g_gcm/g_gcc/g_gcg together under g_lock; the game thread (gvcam_frame_begin,
    // defer_submit) reads g_gcc under g_lock, so it never sees a half-mapped set or a block that is about to be unmapped.
    uint8_t *m = (uint8_t *)gvp_map(g_gcm_sz, GVCAM_MAP_MARGIN(), "cam_cb cpu");   // R2: >= 16 MB margin in both modes
    if (!m) {
        GCAM.nomem++;
        GCAM.off = 1;
        return 0;
    }
    gvcam_gpu_t *d;
    if (pool) {
        d = (gvcam_gpu_t *)(g_gp_pool + gvp_resv);
        gvcam_fresh(d, g_gcg_sz);
    } else {
        d = (gvcam_gpu_t *)gvp_map(g_gcg_sz, GVCAM_MAP_MARGIN(), "cam_cb gpu");
        if (!d) {
            sceKernelMunmap(m, g_gcm_sz);   // never published: no other thread can hold it
            GCAM.nomem++;
            GCAM.off = 1;
            return 0;
        }
    }
    while (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) {}
    g_gcg_pool = pool;
    g_gcg = d;
    g_gcc = (gvcam_cpu_t *)m;
    g_gcm = m;
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
    char t[220];
    int dmk = gvdm_kind_n(m, pool ? NULL : d);   /* R9b: the flexible-only line is byte-identical to before */
    snprintf(t, sizeof(t), "GVCAM memory: cpu 0x%zx WB_ONION %s, gpu 0x%zx %s%s, %s", g_gcm_sz, GVCAM_MEM_KIND(m),
             g_gcg_sz, pool ? "in the netpool tail (0 game memory)" : GVCAM_MEM_KIND(d),
             pool ? "" : (GVCAM_MEM_KIND(d)[0] == 'D' ? " (no-vector path, >= 256 MB DirectMemory kept free)" : " (>= 16 MB margin)"),
             dmk ? "DirectMemory instead of FlexibleMemory (CAMPROD R9b)" : "0 DirectMemory");
    gvcam_say(t);
    return 1;
}

static int gvcam_gpu_labels_done(void)
{
    if (GCAM.stuck || GQ.stuck) return 0;
    if (!g_gcm) return 1;
    for (int s = 0; s < 2; s++) {
        if (!GCAM.emit_fs[s]) continue;
        volatile uint64_t *ctl = (volatile uint64_t *)GVCAM_CTL(s);
        if ((uint32_t)ctl[1] != GCAM.emit_fs[s]) return 0;
    }
    return 1;
}

static void gvcam_free_mem(const char *why)
{
    __atomic_store_n(&GCAM.done, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
    if (!g_gcm && !g_gcg) return;
    if (GCAM.stuck || GQ.stuck) return;
    // Check all pending/in-flight slots, GPU EOP labels, and N-frame retirement delay INSIDE g_lock
    while (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) {}
    int labels_ok = gvcam_gpu_labels_done();
    int slots_idle = (!GCAM.stuck && !GQ.stuck &&
                      g_gcm_pend < 0 &&
                      __atomic_load_n(&GCS[0].st, __ATOMIC_ACQUIRE) == 0 &&
                      __atomic_load_n(&GCS[1].st, __ATOMIC_ACQUIRE) == 0 &&
                      g_gp_pend < 0 &&
                      __atomic_load_n(&GPS[0].st, __ATOMIC_ACQUIRE) == 0 &&
                      __atomic_load_n(&GPS[1].st, __ATOMIC_ACQUIRE) == 0);
    if (slots_idle && labels_ok) GCAM.gpu_ready = 1u;
    int delay_ok = !GCAM.emitted_any || ((uint32_t)(R.frames - GCAM.last_emit_frame) >= GVCAM_UNMAP_DELAY);
    if (!slots_idle || !labels_ok || !delay_ok || (!g_gcm && !g_gcg)) {
        __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
        return;
    }
    uint8_t *m = g_gcm;
    size_t ms = g_gcm_sz;
    gvcam_gpu_t *d = g_gcg;
    size_t ds = g_gcg_sz;
    int dp = g_gcg_pool;
    g_gcm = NULL;
    g_gcc = NULL;
    g_gcg = NULL;
    g_gcg_pool = 0;
    g_gcm_pend = -1;
    GCAM.emit_fs[0] = GCAM.emit_fs[1] = 0;
    GCAM.emitted_any = 0;
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
    if (d && !dp) sceKernelMunmap(d, ds);
    if (m) sceKernelMunmap(m, ms);
    GCAM.unmaps++;
    char t[160];
    snprintf(t, sizeof(t), "GVCAM memory freed (%s): cpu 0x%zx%s",
             why ? why : "done", ms, (d && !dp) ? " + gpu FlexibleMemory unmapped" : " unmapped (pool tail kept)");
    gvcam_say(t);
}

// Double-buffered watch plan (IO thread publishes, submit thread reads lock-free like cfg_publish / cfg_read)
static void gvcam_plan_publish(gvcam_plan_t *p)
{
    uint32_t n = g_cam_plan_i ^ 1u;
    p->ver = ++g_cam_plan_ver;
    g_cam_plans[n] = *p;
    __atomic_store_n(&g_cam_plan_i, n, __ATOMIC_RELEASE);
    __atomic_store_n(&GCAM.nwatch, p->nwatch, __ATOMIC_RELEASE);
    __atomic_store_n(&GCAM.need_watch, p->need_watch, __ATOMIC_RELEASE);
}

static void gvcam_plan_read(gvcam_plan_t *o)
{
    for (int k = 0; k < 3; k++) {
        uint32_t i = __atomic_load_n(&g_cam_plan_i, __ATOMIC_ACQUIRE);
        *o = g_cam_plans[i];
        if (__atomic_load_n(&g_cam_plan_i, __ATOMIC_ACQUIRE) == i && o->ver == g_cam_plans[i].ver) return;
    }
    memset(o, 0, sizeof(*o));
}

// Lock-free depth snapshot via cfg_read (g_cfgs[2]) or Z.gen seqlock: never reads S.* directly
static int gvcam_depth_snap(gvcam_zsnap_t *o)
{
    memset(o, 0, sizeof(*o));
    gv_cfg_t c;
    cfg_read(&c);
    if (c.depth_on && c.zaddr) {
        o->ok = 1;
        o->zd = c.zd;
        o->zcap = c.zcap;
        o->zaddr = c.zaddr;
        o->zw = c.zw;
        o->zh = c.zh;
        o->zrev = c.zrev;
        o->zord = c.zord;
        return 1;
    }
    for (int k = 0; k < 3; k++) {
        uint32_t g0 = __atomic_load_n(&Z.gen, __ATOMIC_ACQUIRE);
        if (g0 & 1u) continue;
        int ok = Z.ok;
        pm4_desc_t d = Z.d;
        uint64_t addr = Z.addr;
        uint32_t w = Z.w, h = Z.h;
        int zr = Z.zrev;
        if (__atomic_load_n(&Z.gen, __ATOMIC_ACQUIRE) == g0 && ok && addr) {
            o->ok = 1;
            o->zd = d;
            o->zcap = d;
            o->zaddr = addr;
            o->zw = w;
            o->zh = h;
            o->zrev = zr;
            o->zord = 0;
            return 1;
        }
    }
    return 0;
}

static int gvcam_busy(void)
{
    return g_camcb && (__atomic_load_n(&GCAM.want, __ATOMIC_ACQUIRE) > 0 || g_gcm_pend >= 0 ||
                       __atomic_load_n(&GCS[0].st, __ATOMIC_ACQUIRE) != 0 ||
                       __atomic_load_n(&GCS[1].st, __ATOMIC_ACQUIRE) != 0);
}

// camtrust: a watched copy of this binding held no ViewProj: count it for the binding (survives pool evictions, so a
// binding that never holds the camera cannot come back fresh every scan and keep its watch slot), dead after 4
static void gvcam_note_empty(gvcam_cand_t *c)
{
    c->vp_empty++;
    cam_ban_add(&GCAM.ban, cam_bind_key(c->stage, c->kind, c->ud_slot, c->tbl_dw, c->bytes), 1u);
    if (c->vp_empty >= CAM_BAN_EMPTY) c->dead = 1;
}

// camtrust: the matrix of this binding was found again at another offset (cam_refind). The good checks were earned by
// the matrix at the old offset: an untrusted candidate starts its count over (review CAMTRUST C1); a trusted one keeps
// 30/30 (the canvas check of cam_mv still judges every frame it gives)
static void gvcam_moved(gvcam_cand_t *c, uint32_t off_dw, uint8_t layout)
{
    if (c->off_dw != off_dw || c->layout != layout) {
        if (!c->tr.trusted) { c->tr.good = 0; c->tr.bad = 0; c->resets = 0; }
        c->off_dw = off_dw;
        c->layout = layout;
    }
    c->prev_dw = -1;
    c->pair_checked = 1u;
    GCAM.moved++;
}

// CAMLIVE: a watched binding that gives no CB copy in both frames of a probe (not resolved on the live frame, not
// readable, no GPU copy) was skipped silently: no empty check, no ban, it kept its watch slot for the whole session
// (wave7: CUSA05571 probes 498 / evaluations 26, CUSA00207 2435 / 36). 4 such probes count as one empty check.
#define GVCAM_UNSEEN_MAX 4u
static void gvcam_note_unseen(gvcam_cand_t *c)
{
    if (++c->unseen >= GVCAM_UNSEEN_MAX) {
        c->unseen = 0;
        GCAM.unseen_checks++;
        gvcam_note_empty(c);
    }
}

static int gvcam_cand_prio(const gvcam_cand_t *c)
{
    if (!c->used) return -1000000;
    int p = c->score;
    // CAMLIVE: cam_mv can only follow CPU-readable VS / PS bindings; also rank real geometry-pass VS / PS (>= 16 zdraws)
    // ahead of single-draw CS TAA decoys (CUSA05571: vs:4 zdraws 66 score 90 vs 8x ps:14 cs_taa zdraws 1..3 score 110)
    if ((GVCAM_SPLIT_ON() || c->zdraws >= 16u) && c->stage != CAM_STAGE_CS && !(c->flags & PM4_CAMF_CS) && !c->prefer_gpu) p += 25;
    if (c->tr.trusted) p += 10000;
    else if (c->seeded) p += 2000;
    else if (c->vp_known) p += 500 + (int)c->tr.good * 20;
    if (!c->vp_known) p -= 60 * (int)(c->vp_empty < 8u ? c->vp_empty : 8u);   // camtrust: rotate the watch slots
    if (c->dead) p -= 50000;
    return p;
}

// CAMFIX review (1): the watch walk follows the geometry-pass depth only when the gv depth is there too. Without a gv
// depth the walk ran with trk_on = 0 before CAMFIX (it walks through bad / unreadable packets instead of aborting), so
// that case keeps trk_on = 0 and the old anchor (zs.*): CS watches still resolve, VS / PS wait for the depth as before.
static void gvcam_trk_pick(int zs_ok, const pm4_desc_t *zd, uint32_t zord, int camz_ok, const pm4_desc_t *cd,
                           uint32_t cord, int *trk_on, pm4_desc_t *td, uint32_t *tord)
{
    *trk_on = zs_ok ? 1 : 0;
    *td = *zd;
    *tord = zord;
    if (zs_ok && camz_ok) {
        *td = *cd;
        *tord = cord;
    }
}

// CAMFIX review (2): the geometry-depth anchor is refreshed by every game scan that has one and expires after
// GVCAM_CAMZ_EXPIRE game scans in a row without it (back to the gv depth anchor), so a stale anchor cannot keep the
// watches from matching for the rest of the session. Returns the new camz_ok.
#define GVCAM_CAMZ_EXPIRE 3u
static int gvcam_camz_age(int camz_ok, int scan_has_geo, uint32_t *miss)
{
    if (scan_has_geo) { *miss = 0; return 1; }
    if (!camz_ok) return 0;
    if (++*miss >= GVCAM_CAMZ_EXPIRE) { *miss = 0; return 0; }
    return 1;
}

static void gvcam_rebuild_watch(void)
{
    int ord[GVCAM_MAX_CAND], m = 0;
    for (int i = 0; i < GCAM.ncand; i++) {
        if (GCAM.cand[i].used && !GCAM.cand[i].dead) ord[m++] = i;
    }
    // If every candidate exhausted empty checks, un-dead them once so periodic rescans can retry
    if (m == 0) {
        for (int i = 0; i < GCAM.ncand; i++) {
            gvcam_cand_t *ck = &GCAM.cand[i];
            if (ck->used) {
                ck->dead = 0; ck->vp_empty = 0; ck->unseen = 0; ck->resets = 0; ck->prefer_gpu = 0;
                if (!ck->tr.trusted) memset(&ck->tr, 0, sizeof(ck->tr));
                ord[m++] = i;
            }
        }
        cam_ban_clear(&GCAM.ban);   // CAMTRUST-b T2: un-dead all = the bans start over too
        gvcam_say("GVCAM every candidate dead: all watched again, ban list cleared");
    }
    for (int i = 1; i < m; i++) {
        for (int k = i; k > 0 && gvcam_cand_prio(&GCAM.cand[ord[k]]) > gvcam_cand_prio(&GCAM.cand[ord[k - 1]]); k--) {
            int tmp = ord[k]; ord[k] = ord[k - 1]; ord[k - 1] = tmp;
        }
    }
    gvcam_plan_t pl;
    memset(&pl, 0, sizeof(pl));
    int nw = m < PM4_MAX_CAM_WATCH ? m : PM4_MAX_CAM_WATCH;
    int need_w = 0;
    for (int w = 0; w < nw; w++) {
        const gvcam_cand_t *c = &GCAM.cand[ord[w]];
        pl.watch_idx[w] = ord[w];
        pl.base[w] = c->base;
        pl.bytes[w] = c->bytes;
        pl.flags[w] = c->flags;
        pl.off_dw[w] = c->off_dw;
        pl.prev_dw[w] = c->prev_dw;
        pl.vp_known[w] = c->vp_known;
        pl.pair_checked[w] = c->pair_checked;
        pl.prefer_gpu[w] = c->prefer_gpu;
        pl.layout[w] = c->layout;
        pl.watch[w].stage = c->stage;
        pl.watch[w].ud_slot = c->ud_slot;
        pl.watch[w].kind = c->kind;
        pl.watch[w].max_alt = ((c->flags & PM4_CAMF_RING) || c->kind == CAM_KIND_SRT) ? PM4_CAM_ALT_MAX : 0u;
        pl.watch[w].tbl_dw = c->tbl_dw;
        pl.watch[w].min_draws = c->min_draws;
        pl.watch[w].exp_bytes = c->bytes;
        if (c->same_va_n < 3u) need_w = 1;
    }
    pl.nwatch = nw;
    pl.need_watch = need_w;
    pl.camz_ok = GCAM.camz_ok;
    pl.camz_desc = GCAM.camz_desc;
    pl.camz_ord = GCAM.camz_ord;
    gvcam_plan_publish(&pl);
}

static void gvcam_scan(const pm4_frame_t *f, uint32_t scan_idx)
{
    if (!gvcam_active() || f->draws < GVW_GAME_DRAWS) return;
    uint32_t added = 0;
    GCAM.scans_seen++;
    int was_camz = GCAM.camz_ok;
    GCAM.camz_ok = gvcam_camz_age(GCAM.camz_ok, f->cam_main_ok, &GCAM.camz_miss);
    if (was_camz && !GCAM.camz_ok) {
        GCAM.camz_base = 0;
        GCAM.camz_zdraws = 0;
        gvcam_say("GVCAM geometry depth anchor expired (no geometry depth in 3 game scans): watch back on the gv depth");
    }
    if (f->cam_main_ok) {
        GCAM.camz_desc = f->cam_main_desc;
        GCAM.camz_ord = f->cam_main_ord;
        GCAM.camz_base = f->cam_main_base;
        GCAM.camz_zdraws = f->cam_main_zdraws;
    }
    {   // camtrust: every binding this scan offers is banned (no ViewProj in >= 4 checks): start the ban list over
        // CAMTRUST-b T2: bans expire after CAM_BAN_AGE game scans; a binding with a matrix that 60 checks never
        // confirmed (a static false camera, 0 good) does not count as open, so it cannot keep the bans forever
        if (cam_ban_tick(&GCAM.ban)) gvcam_say("GVCAM ban expired: the binding is watched again");
        uint32_t open = 0, ranked = 0;
        for (uint32_t i = 0; i < f->ncam_cb; i++) {
            const pm4_cam_cb_t *sc = &f->cam_cb[i];
            if (sc->score < 40) continue;
            ranked++;
            uint8_t sk = (sc->flags & PM4_CAMF_SRT) ? CAM_KIND_SRT : CAM_KIND_VSHARP;
            if (cam_ban_is(&GCAM.ban, cam_bind_key(sc->stage, sk, sc->ud_slot, sc->tbl_dw, sc->bytes))) continue;
            int stale = 0;
            for (int k = 0; k < GCAM.ncand; k++) {
                const gvcam_cand_t *c = &GCAM.cand[k];
                if (c->used && c->stage == sc->stage && c->ud_slot == sc->ud_slot && c->tbl_dw == sc->tbl_dw &&
                    c->kind == sk && c->bytes == sc->bytes && c->vp_known && !c->tr.trusted && c->tr.good == 0u &&
                    c->tr.checks >= 60u)
                    stale = 1;
            }
            open += !stale;
        }
        if (ranked && !open) {
            cam_ban_clear(&GCAM.ban);
            for (int k = 0; k < GCAM.ncand; k++) if (GCAM.cand[k].used) GCAM.cand[k].vp_empty = 0;
            gvcam_say("GVCAM every ranked binding failed >= 4 checks: ban list cleared, all are watched again");
        }
        for (int k = 0; k < GCAM.ncand; k++) {
            gvcam_cand_t *ck = &GCAM.cand[k];
            if (ck->used && ck->dead &&
                !cam_ban_is(&GCAM.ban, cam_bind_key(ck->stage, ck->kind, ck->ud_slot, ck->tbl_dw, ck->bytes))) {
                ck->dead = 0; ck->vp_empty = 0; ck->unseen = 0; ck->resets = 0; ck->prefer_gpu = 0;
                if (!ck->tr.trusted) memset(&ck->tr, 0, sizeof(ck->tr));
            }
        }
    }
    for (uint32_t i = 0; i < f->ncam_cb; i++) {
        const pm4_cam_cb_t *sc = &f->cam_cb[i];
        if (sc->score < 40) continue;
        uint8_t kind = (sc->flags & PM4_CAMF_SRT) ? CAM_KIND_SRT : CAM_KIND_VSHARP;
        if (cam_ban_is(&GCAM.ban, cam_bind_key(sc->stage, kind, sc->ud_slot, sc->tbl_dw, sc->bytes))) {
            GCAM.banned_skips++;
            continue;
        }
        int idx = -1;
        for (int k = 0; k < GCAM.ncand; k++) {
            const gvcam_cand_t *c = &GCAM.cand[k];
            if (c->used && c->stage == sc->stage && c->ud_slot == sc->ud_slot &&
                c->tbl_dw == sc->tbl_dw && c->kind == kind && c->bytes == sc->bytes) {
                idx = k;
                break;
            }
        }
        if (idx < 0) {
            if (GCAM.ncand < GVCAM_MAX_CAND) {
                idx = GCAM.ncand++;
            } else {
                int worst = 0;
                for (int k = 1; k < GVCAM_MAX_CAND; k++)
                    if (gvcam_cand_prio(&GCAM.cand[k]) < gvcam_cand_prio(&GCAM.cand[worst])) worst = k;
                int sc_prio = sc->score + (((GVCAM_SPLIT_ON() || sc->zdraws >= 16u) &&
                                            sc->stage != CAM_STAGE_CS && !(sc->flags & PM4_CAMF_CS)) ? 25 : 0);
                if (sc_prio <= gvcam_cand_prio(&GCAM.cand[worst])) continue;
                idx = worst;
            }
            memset(&GCAM.cand[idx], 0, sizeof(GCAM.cand[idx]));
            GCAM.cand[idx].used = 1;
            GCAM.cand[idx].prev_dw = -1;
            GCAM.cand[idx].stage = sc->stage;
            GCAM.cand[idx].ud_slot = sc->ud_slot;
            GCAM.cand[idx].tbl_dw = sc->tbl_dw;
            GCAM.cand[idx].kind = kind;
            GCAM.cand[idx].bytes = sc->bytes;
            GCAM.cand[idx].base = sc->base;
            added++;
        } else {
            gvcam_cand_t *ce = &GCAM.cand[idx];
            if (ce->dead) {
                ce->dead = 0; ce->vp_empty = 0; ce->unseen = 0; ce->resets = 0; ce->prefer_gpu = 0;
                if (!ce->tr.trusted) memset(&ce->tr, 0, sizeof(ce->tr));
            }
            if (ce->base == sc->base) {
                if (ce->same_va_n < 16u) ce->same_va_n++;
            } else {
                ce->base = sc->base;
                ce->same_va_n = 0;
            }
        }
        gvcam_cand_t *c = &GCAM.cand[idx];
        c->flags = sc->flags;
        c->zdraws = sc->zdraws;
        c->cs_taa = sc->cs_taa;
        if (sc->score > c->score) c->score = sc->score;
        if (sc->stage == CAM_STAGE_CS && sc->first_draw > 8u)
            c->min_draws = (uint16_t)(sc->first_draw > 256u ? 128u : sc->first_draw / 2u);
    }
    GCAM.t_last_scan = sceKernelGetProcessTime();
    gvcam_rebuild_watch();
    if (f->ncam_cb > 0 && (scan_idx <= 10u || added > 0)) {
        char t[280];
        const pm4_cam_cb_t *top = &f->cam_cb[0];
        snprintf(t, sizeof(t),
                 "GVCAM scan %u: %u CB cands (pool %d, watched %d) | top %010llx %uB %s:%u:%u %s%s zdraws %u/%u cs_taa %u score %d",
                 scan_idx, f->ncam_cb, GCAM.ncand, GCAM.nwatch,
                 (unsigned long long)top->base, top->bytes,
                 cam_stage_name(top->stage), (unsigned)top->ud_slot, (unsigned)top->tbl_dw,
                 (top->flags & PM4_CAMF_SRT) ? "srt" : "vsharp", (top->flags & PM4_CAMF_RING) ? " ring" : "",
                 top->zdraws, f->cam_main_zdraws, top->cs_taa, top->score);
        gvcam_say(t);
    }
}

// Submit thread: reset per-frame deferred entry list (pointer copy only, 0 dereferences)
static void gvcam_frame_begin(void)
{
    if (g_gcc) pm4_defer_reset(&g_gcc->dq);
}

static void gvcam_defer_submit(uint32_t count, void *dcb[], uint32_t *dcbSz)
{
    if (!gvcam_active() || !g_gcc || !__atomic_load_n(&GCAM.need_watch, __ATOMIC_ACQUIRE) ||
        !__atomic_load_n(&GCAM.nwatch, __ATOMIC_ACQUIRE))
        return;
    pm4_defer_call(&g_gcc->dq, count, dcb, dcbSz);
}

// Snapshot watched CBs on CPU synchronously at gv_frame_end(T) ONLY for cached WB_ONION non-CS CBs (<= 8 KB total;
// 64-128 B around off_dw/prev_dw once vp_known on a static V#). WC_GARLIC, CS-written CBs, and > 8 KB overflow use DMA_DATA + L2 WB.
static void gvcam_snap_cpu_slot(int bank, int s, const gvcam_plan_t *pl)
{
    if (!g_gcc || !pl || bank < 0 || bank > 1 || s < 0 || s > 1) return;
    GCAM.slot_cpu_mask[bank][s] = 0;
    GCAM.slot_cpu_total[bank][s] = 0;
    uint32_t cpu_used = 0;
    int nw = GCAM.slot_nwatch[bank][s];
    for (int w = 0; w < nw && w < PM4_MAX_CAM_WATCH; w++) {
        GCAM.slot_cpu_copied[bank][s][w] = 0;
        if ((pl->flags[w] & PM4_CAMF_CS) || pl->watch[w].stage == CAM_STAGE_CS || pl->prefer_gpu[w])
            continue;
        if (GVCAM_STRICT_WATCH() && ((GCAM.slot_skip[bank][s] >> w) & 1u)) continue;   // R4: not resolved on its frame
        uint64_t va = GCAM.slot_va[bank][s][w];
        uint32_t bytes = GCAM.slot_bytes[bank][s][w];
        uint32_t cb_b = (bytes + 3u) & ~3u;
        if (cb_b > 4096u) cb_b = 4096u;
        if (va < 0x100000ull || va >= (1ull << 47) || (va & 3ull) || cb_b < 64u) continue;
        uint8_t *dst = g_gcc->cb_cpu[bank][s][w];
        uint32_t cb_ndw = cb_b / 4u;
        int ring_v = (pl->flags[w] & PM4_CAMF_RING) != 0 && cb_b <= 2048u && !(pl->layout[w] & CAM_LAYOUT_SPLIT);
        if (pl->vp_known[w] && pl->watch[w].kind != CAM_KIND_SRT && !ring_v && pl->off_dw[w] + 16u <= cb_ndw) {
            uint32_t od = pl->off_dw[w];
            int32_t pd = pl->prev_dw[w];
            int has_pair = (pd >= 0 && (uint32_t)pd != od && (uint32_t)pd + 16u <= cb_ndw);
            uint32_t need_b = has_pair ? 128u : 64u;
            // camsplit: a derived ViewProj (WorldViewProj * World^-1) also needs the World block of this buffer
            uint8_t slay = pl->layout[w];
            int64_t swd = (slay & CAM_LAYOUT_SPLIT) ? (int64_t)od + 4 * (int64_t)CAM_SPLIT_K(slay) : -1;
            int has_w = swd >= 0 && (uint64_t)swd + 16u <= cb_ndw;
            if ((slay & CAM_LAYOUT_SPLIT) && !has_w) continue;
            if (has_w) need_b += 64u;
            if (cpu_used + need_b > GVCAM_CPU_MAX_BYTES) continue;
            if (has_w && !mem_ok((uintptr_t)(va + (uint64_t)swd * 4ull), 64u, PROT_CPU_READ | MEM_WB_ONION)) continue;
            if (!mem_ok((uintptr_t)(va + (uint64_t)od * 4ull), 64u, PROT_CPU_READ | MEM_WB_ONION)) continue;
            if (has_pair && !mem_ok((uintptr_t)(va + (uint64_t)(uint32_t)pd * 4ull), 64u, PROT_CPU_READ | MEM_WB_ONION))
                continue;
            uint32_t end_dw = od + 16u;
            if (has_pair) {
                if ((uint32_t)pd + 16u > end_dw) end_dw = (uint32_t)pd + 16u;
                if (!pl->pair_checked[w]) {
                    uint32_t z0 = od > 32u ? (od - 32u) : 0u;
                    uint32_t z1 = end_dw + 32u;
                    if (z1 > cb_ndw) z1 = cb_ndw;
                    if (z1 > z0) memset(dst + z0 * 4u, 0, (size_t)(z1 - z0) * 4u);
                }
                if (!vcfg_probe_copy(dst + (uint32_t)pd * 4u, (const void *)(uintptr_t)(va + (uint64_t)(uint32_t)pd * 4ull), 64u)) continue;
            }
            if (!vcfg_probe_copy(dst + od * 4u, (const void *)(uintptr_t)(va + (uint64_t)od * 4ull), 64u)) continue;
            if (has_w) {
                if (!vcfg_probe_copy(dst + (uint64_t)swd * 4u, (const void *)(uintptr_t)(va + (uint64_t)swd * 4ull), 64u)) continue;
                if ((uint32_t)swd + 16u > end_dw) end_dw = (uint32_t)swd + 16u;
            }
            GCAM.slot_cpu_bytes[bank][s][w] = end_dw * 4u;
            GCAM.slot_cpu_copied[bank][s][w] = need_b;
            GCAM.slot_cpu_mask[bank][s] |= 1u << w;
            cpu_used += need_b;
        } else {
            if (cpu_used + cb_b > GVCAM_CPU_MAX_BYTES) continue;
            if (!mem_ok((uintptr_t)va, (size_t)cb_b, PROT_CPU_READ | MEM_WB_ONION)) continue;
            if (!vcfg_probe_copy(dst, (const void *)(uintptr_t)va, cb_b)) continue;
            // CAMLIVE2: if draw #1 of this pass bound an empty or cam_rel per-shader CB, prefer a world VP in later draws
            uint32_t nalt = GCAM.slot_nalt[bank][s][w];
            if (nalt > 0u) {
                cam_vp_t vh[8];
                int nh0 = cam_detect_vp((const uint32_t *)dst, cb_b / 4u, vh, 8), best_q = nh0 > 0 ? 1 : 0;
                for (int h = 0; h < nh0; h++) if (!vh[h].cam_rel) best_q = 2;
                for (uint32_t a = 0; best_q < 2 && a < nalt && a < PM4_CAM_ALT_MAX; a++) {
                    uint64_t ava = GCAM.slot_alt_va[bank][s][w][a];
                    uint32_t ab = (GCAM.slot_alt_bytes[bank][s][w][a] + 3u) & ~3u;
                    if (ab > 4096u) ab = 4096u;
                    if (ava < 0x100000ull || ava >= (1ull << 47) || (ava & 3ull) || ab < 64u) continue;
                    if (cpu_used + ab > GVCAM_CPU_MAX_BYTES) continue;
                    if (!mem_ok((uintptr_t)ava, (size_t)ab, PROT_CPU_READ | MEM_WB_ONION)) continue;
                    static uint32_t s_gc_alt[1024];   // 4 KiB scratch (ab <= 4096); submit thread only
                    if (!vcfg_probe_copy(s_gc_alt, (const void *)(uintptr_t)ava, ab)) continue;
                    int nha = cam_detect_vp(s_gc_alt, ab / 4u, vh, 8), qa = nha > 0 ? 1 : 0;
                    for (int h = 0; h < nha; h++) if (!vh[h].cam_rel) qa = 2;
                    if (qa > best_q) {
                        memcpy(dst, s_gc_alt, ab);
                        GCAM.slot_va[bank][s][w] = ava;
                        GCAM.slot_bytes[bank][s][w] = ab;
                        cb_b = ab;
                        best_q = qa;
                    }
                }
            }
            GCAM.slot_cpu_bytes[bank][s][w] = cb_b;
            GCAM.slot_cpu_copied[bank][s][w] = cb_b;
            GCAM.slot_cpu_mask[bank][s] |= 1u << w;
            cpu_used += cb_b;
        }
    }
    GCAM.slot_cpu_total[bank][s] = cpu_used;
    GCAM.slot_cb_mask[bank][s] = GCAM.slot_cpu_mask[bank][s];
}

// Submit thread (at gv_frame_end under g_lock): resolve live ring-buffer VAs + CPU-snapshot CBs via lock-free plan
static void gvcam_resolve_slot(int bank, int s)
{
    if (bank < 0 || bank > 1 || s < 0 || s > 1) return;
    GCAM.slot_cpu_mask[bank][s] = 0;
    GCAM.slot_cpu_total[bank][s] = 0;
    GCAM.slot_gpu_mask[bank][s] = 0;
    GCAM.slot_cb_mask[bank][s] = 0;
    GCAM.slot_skip[bank][s] = 0;
    GCAM.slot_frame[bank][s] = R.frames;
    gvcam_plan_t pl;
    gvcam_plan_read(&pl);
    int nw = pl.nwatch;
    if (nw < 0) nw = 0;
    if (nw > PM4_MAX_CAM_WATCH) nw = PM4_MAX_CAM_WATCH;
    GCAM.slot_nwatch[bank][s] = nw;
    for (int w = 0; w < nw; w++) {
        GCAM.slot_watch_idx[bank][s][w] = pl.watch_idx[w];
        GCAM.slot_found[bank][s][w] = 0;
        GCAM.slot_nalt[bank][s][w] = 0;
        GCAM.slot_va[bank][s][w] = pl.base[w];
        GCAM.slot_bytes[bank][s][w] = pl.bytes[w];
        GCAM.slot_cpu_copied[bank][s][w] = 0;
    }
    if (!g_gcc) return;
    if (!pl.need_watch || nw <= 0 || g_gcc->dq.n == 0) {
        if (pl.need_watch && GVCAM_STRICT_WATCH()) {   // R4: per-frame bindings and no list of this frame: nothing valid
            GCAM.slot_skip[bank][s] = (1u << nw) - 1u;
            GCAM.unresolved += (uint32_t)nw;
        }
        gvcam_snap_cpu_slot(bank, s, &pl);
        return;
    }

    gvcam_zsnap_t zs;
    gvcam_depth_snap(&zs);
    pm4_frame_t *pf = &g_gcc->pf;
    memset(pf, 0, sizeof(*pf));
    pf->readable = pm4_readable;
    pf->readable_fresh = pm4_readable_fresh;   // crash3: uncached check before a table read
    pf->region_end = pm4_region_end;           // crashfix: table reads clamped to their VM region
    pf->clock = pm4_clock;
    pf->mode = PM4_TRACK;
    pf->watch_only = 1u;
    pf->budget_us = 2500u;
    pf->budget_fine = 1u;
    pf->max_dwords = 8u << 20;
    // CAMFIX: resolve the bindings on geometry-pass draws (the gv depth can be a copy / lighting pass), only with a gv depth
    gvcam_trk_pick(zs.ok, &zs.zd, zs.zord, pl.camz_ok, &pl.camz_desc, pl.camz_ord, &pf->trk_on, &pf->trk_desc,
                   &pf->trk_ordinal);
    pf->ncam_watch = (uint32_t)nw;
    for (int w = 0; w < nw; w++) pf->cam_watch[w] = pl.watch[w];

    pm4_frame_begin(pf);
    pm4_defer_walk(pf, &g_gcc->dq);
    __atomic_add_fetch(&g_scan_walk_us, (uint64_t)pf->us, __ATOMIC_RELAXED);
    GCAM.watch_walks++;
    GCAM.watch_us_sum += pf->us;
    if (pf->us > GCAM.watch_us_max) GCAM.watch_us_max = pf->us;

    for (int w = 0; w < nw; w++) {
        if (!pf->cam_watch[w].found) {
            if (GVCAM_STRICT_WATCH()) { GCAM.slot_skip[bank][s] |= 1u << w; GCAM.unresolved++; }   // R4
            continue;
        }
        GCAM.slot_found[bank][s][w] = 1u;
        GCAM.slot_va[bank][s][w] = pf->cam_watch[w].resolved_base;
        GCAM.slot_bytes[bank][s][w] = pf->cam_watch[w].resolved_bytes;
        uint8_t na = pf->cam_watch[w].nalt;
        if (na > PM4_CAM_ALT_MAX) na = PM4_CAM_ALT_MAX;
        GCAM.slot_nalt[bank][s][w] = na;
        for (uint8_t a = 0; a < na; a++) {
            GCAM.slot_alt_va[bank][s][w][a] = pf->cam_watch[w].alt_base[a];
            GCAM.slot_alt_bytes[bank][s][w][a] = pf->cam_watch[w].alt_bytes[a];
        }
    }
    gvcam_snap_cpu_slot(bank, s, &pl);
}

// Emit GPU DMA_DATA + L2 WB copies of non-CPU watched CBs (WC_GARLIC, CS-written, > 8 KB) into GVCAM_CB(bank, s, w)
static uint32_t *gvcam_emit_dma(uint32_t *p, int bank, int s)
{
    if (!gvcam_active() || !g_gcm || bank < 0 || bank > 1 || s < 0 || s > 1) return p;
    if (bank == GVCAM_BANK_PAIR && GP.hunt) return p;   // skip stage-1 HUNT probes of gvpairs; capture on KEEP probes
    GCAM.slot_gpu_mask[bank][s] = 0;
    int nw = GCAM.slot_nwatch[bank][s], flushed = 0;
    for (int w = 0; w < nw && w < PM4_MAX_CAM_WATCH; w++) {
        if ((GCAM.slot_cpu_mask[bank][s] >> w) & 1u) continue;
        if (GVCAM_STRICT_WATCH() && ((GCAM.slot_skip[bank][s] >> w) & 1u)) continue;   // R4
        uint64_t va = GCAM.slot_va[bank][s][w];
        uint32_t bytes = GCAM.slot_bytes[bank][s][w];
        uint32_t copy_b = (bytes + 3u) & ~3u;
        if (copy_b > 4096u) copy_b = 4096u;
        if (va < 0x100000ull || va >= (1ull << 47) || (va & 3ull) || copy_b < 64u) continue;
        if (!mem_ok((uintptr_t)va, (size_t)copy_b, PROT_GPU_READ)) continue;
        if (!flushed) {
            // Proven L2 write-back + K$/L1 invalidate (gvpairs.h:204-205) before DMA_DATA SRC_SEL=0 reads DRAM
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1u; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1u; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
            flushed = 1;
        }
        uint8_t *dst_ptr = GVCAM_CB(bank, s, w);
        memset(dst_ptr, 0, copy_b);
        uint64_t dst = GVA(dst_ptr);
        *p++ = PKT3(0x50, 6, 0);                              // PACKET3_DMA_DATA (6 body dwords)
        *p++ = 0x80000000u;                                   // CP_SYNC=1, SRC_SEL=0 (mem), DST_SEL=0 (mem), ENGINE=ME
        *p++ = (uint32_t)va;
        *p++ = (uint32_t)(va >> 32) & 0xFFFFu;
        *p++ = (uint32_t)dst;
        *p++ = (uint32_t)(dst >> 32) & 0xFFFFu;
        *p++ = 0x40000000u | (copy_b & 0x1FFFFFu);            // RAW_WAIT=1
        GCAM.slot_gpu_bytes[bank][s][w] = copy_b;
        GCAM.slot_gpu_mask[bank][s] |= 1u << w;
    }
    if (GCAM.slot_gpu_mask[bank][s]) {
        GCAM.last_emit_frame = R.frames;
        GCAM.emitted_any = 1u;
        GCAM.gpu_ready = 0u;
    }
    GCAM.slot_cb_mask[bank][s] = GCAM.slot_cpu_mask[bank][s] | GCAM.slot_gpu_mask[bank][s];
    return p;
}

// Hooks called by gvpairs.h when GVCAM_HOOK is enabled
static void gvcam_pair_plan(int hunt)
{
    if (!gvcam_active() || hunt || !__atomic_load_n(&GCAM.nwatch, __ATOMIC_ACQUIRE)) return;
    gvcam_ensure_mem();
}

static void gvcam_pair_claim(int s)
{
    if (!gvcam_active() || GP.hunt || !__atomic_load_n(&GCAM.nwatch, __ATOMIC_ACQUIRE)) return;
    gvcam_resolve_slot(GVCAM_BANK_PAIR, s);
}

// Standalone periodic 80x45 probe: submit-thread claim + PM4 fragment emit
static void gvcam_frame_end(void)
{
    if (!gvcam_active() || __atomic_load_n(&GCAM.want, __ATOMIC_ACQUIRE) <= 0) {
        if (g_gcm_pend >= 0) {
            __atomic_store_n(&GCS[g_gcm_pend].st, 3, __ATOMIC_RELEASE);
            g_gcm_pend = -1;
        }
        __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
        if (g_gcc) pm4_defer_reset(&g_gcc->dq);
        return;
    }
    if (g_gcm_pend >= 0) {
        __atomic_store_n(&GCS[g_gcm_pend].st, 3, __ATOMIC_RELEASE);
        g_gcm_pend = -1;
        __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
        if (g_gcc) pm4_defer_reset(&g_gcc->dq);
        return;
    }
    int s = g_gcm_next;
    if (s > 1 || __atomic_load_n(&GCS[s].st, __ATOMIC_ACQUIRE) != 0) {
        __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
        if (g_gcc) pm4_defer_reset(&g_gcc->dq);
        return;
    }
    gvcam_slot_t *sl = &GCS[s];
    uint32_t fi = g_pd_flip_idx;
    sl->frame = R.frames;
    sl->fidx = fi;
    sl->caddr = fi < (uint32_t)g_ndisp ? g_disp[fi] : 0;
    sl->t_end = sceKernelGetProcessTime();
    sl->dfmt = g_pd_dfmt;
    sl->dpitch = g_pd_dpitch;
    sl->dtile = g_pd_dtile;
    sl->cmask = 0;
    sl->fs = 0;
    gvcam_depth_snap(&sl->z);
    gvcam_resolve_slot(GVCAM_BANK_PROBE, s);
    __atomic_store_n(&sl->st, 1, __ATOMIC_RELEASE);
    g_gcm_pend = s;
    g_gcm_next = s + 1;
    if (g_gcc) pm4_defer_reset(&g_gcc->dq);
}

static uint32_t *gvcam_emit_probe(uint32_t *p, int s, gvcam_slot_t *sl)
{
    if (!gvcam_active() || !g_gcm || !g_gcc || !g_gcg || !g_gpu_ || !g_off_gvc8 ||
        (sl->dfmt != 9u && sl->dfmt != 10u) || !sl->caddr)
        return NULL;
    if (s == 1 && (!sl->z.ok || !sl->z.zaddr)) return NULL;

    volatile uint64_t *ctl = (volatile uint64_t *)GVCAM_CTL(s);
    uint32_t fs = ++g_gcm_fs;
    if (!fs) fs = ++g_gcm_fs;
    GCAM.emit_fs[s] = 0;
    ctl[0] = 0; ctl[1] = 0;
    uint64_t l0 = GVA(&ctl[0]), l1 = GVA(&ctl[1]);
    uint32_t *p0 = p;

    p = ts_eop(p, &ctl[2]);
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002Cu;              // FLUSH_AND_INV_DB_META
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x0000002Eu;              // FLUSH_AND_INV_CB_META
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407u;              // CS_PARTIAL_FLUSH
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528u; *p++ = (uint32_t)l0;
    *p++ = 0x40000000u | ((uint32_t)(l0 >> 32) & 0xFFFFu); *p++ = fs; *p++ = 0;
    *p++ = PKT3(0x3C, 6, 0); *p++ = 0x13u; *p++ = (uint32_t)l0; *p++ = (uint32_t)(l0 >> 32);
    *p++ = fs; *p++ = 0xFFFFFFFFu; *p++ = 0x0Au;

    // 1) DMA_DATA snapshot of candidate camera CBs into GVCAM_CB(GVCAM_BANK_PROBE, s, w)
    p = gvcam_emit_dma(p, GVCAM_BANK_PROBE, s);
    if (!GCAM.slot_cb_mask[GVCAM_BANK_PROBE][s]) return NULL;

    // 2) Build gvc8 80x45 colour capture (both slots) and depth capture (slot 1 only)
    uint32_t cm = 0;
    pm4_desc_t cd = { 0u, sl->dfmt, 0u, sl->dpitch, g_dh, sl->dtile };
    uint64_t csz = gvp_size(&cd);
    if (!csz || !mem_ok((uintptr_t)sl->caddr, (size_t)csz, PROT_GPU_READ)) return NULL;
    uint32_t *tc = (uint32_t *)GVCAM_TAB(s, 0);
    if (!mk_t_target(tc, sl->caddr, &cd, g_dw, g_dh)) return NULL;
    uint32_t col_off = (uint32_t)s * GVCAM_GW * 4u;
    mk_v(tc + 8, GVA(g_gcg->col + col_off), GVCAM_COL_BLK - col_off);
    volatile uint32_t *stc = (volatile uint32_t *)GVCAM_STAT(s, 0);
    stc[0] = stc[1] = stc[2] = stc[3] = 0;
    mk_v(tc + 12, GVA(stc), 16u);
    float sxc = (float)(6u * g_dw) / 1920.0f, syc = (float)(6u * g_dh) / 1080.0f;
    tc[16] = 3u; tc[17] = 0; memcpy(&tc[18], &sxc, 4); memcpy(&tc[19], &syc, 4);
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x86007FC0u; *p++ = (uint32_t)((csz + 255u) >> 8); *p++ = 0;
    *p++ = (uint32_t)(sl->caddr >> 8); *p++ = (uint32_t)(sl->caddr >> 40); *p++ = 0x0Au;
    cm |= 1u;

    if (s == 1) {
        uint64_t zsz = gvp_size(&sl->z.zcap);
        if (!zsz || !mem_ok((uintptr_t)sl->z.zaddr, (size_t)zsz, PROT_GPU_READ)) return NULL;
        uint32_t *tz = (uint32_t *)GVCAM_TAB(1, 1);
        if (!mk_t_target(tz, sl->z.zaddr, &sl->z.zcap, sl->z.zw, sl->z.zh)) return NULL;
        mk_v(tz + 8, GVA(g_gcg->depth), GVCAM_DEPTH_BLK);
        volatile uint32_t *stz = (volatile uint32_t *)GVCAM_STAT(1, 1);
        stz[0] = stz[1] = stz[2] = stz[3] = 0;
        mk_v(tz + 12, GVA(stz), 16u);
        float sxz = (float)(6u * sl->z.zw) / 1920.0f, syz = (float)(6u * sl->z.zh) / 1080.0f;
        tz[16] = 1u; tz[17] = 0; memcpy(&tz[18], &sxz, 4); memcpy(&tz[19], &syz, 4);
        if (sl->z.zaddr != sl->caddr) {
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x86007FC0u; *p++ = (uint32_t)((zsz + 255u) >> 8); *p++ = 0;
            *p++ = (uint32_t)(sl->z.zaddr >> 8); *p++ = (uint32_t)(sl->z.zaddr >> 40); *p++ = 0x0Au;
        }
        cm |= 2u;
    }

    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1u; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1u; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    uint64_t pgm = GVA(g_gpu_ + g_off_gvc8);
    *p++ = PKT3(0x76, 4, 1); *p++ = 0x207u; *p++ = 64u; *p++ = 1u; *p++ = 1u;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x20Cu; *p++ = (uint32_t)(pgm >> 8); *p++ = (uint32_t)(pgm >> 40);
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x212u; *p++ = gv_rsrc_gvc8[0]; *p++ = gv_rsrc_gvc8[1];
    for (uint32_t c = 0; c < 2u; c++) {
        if (!(cm & (1u << c))) continue;
        uint64_t tbl = GVA(GVCAM_TAB(s, c));
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240u; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
        *p++ = PKT3(0x15, 4, 1); *p++ = GVCAM_GX; *p++ = GVCAM_GY; *p++ = 1u; *p++ = 1u;
    }
    *p++ = PKT3(0x46, 1, 0); *p++ = 0x00000407u;
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1u; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    p = ts_eop(p, &ctl[3]);
    *p++ = PKT3(0x47, 5, 0); *p++ = 0x00000528u; *p++ = (uint32_t)l1;
    *p++ = 0x40000000u | ((uint32_t)(l1 >> 32) & 0xFFFFu); *p++ = fs; *p++ = 0;
    if ((uint32_t)(p - p0) > GVCAM_FRAG_DW) return NULL;
    sl->fs = fs;
    sl->cmask = cm;
    return p;
}

static uint32_t gvcam_prepend(void **od, uint32_t *os, void **oc, uint32_t *ocs, uint32_t count, int is_flip)
{
    int s = g_gcm_pend;
    g_gcm_pend = -1;
    gvcam_slot_t *sl = &GCS[s];
    uint32_t n = 0;
    if (g_gcm && gvcam_active() && count + 1u <= (is_flip ? GV_MAXE - 1u : GV_MAXE)) {
        uint32_t *p0 = (uint32_t *)GVCAM_FRAG(s), *p = gvcam_emit_probe(p0, s, sl);
        if (p) {
            od[0] = p0; os[0] = (uint32_t)(p - p0) * 4u; oc[0] = NULL; ocs[0] = 0; n = 1u;
            GCAM.emit_fs[s] = sl->fs;
            GCAM.last_emit_frame = R.frames;
            GCAM.emitted_any = 1u;
            GCAM.gpu_ready = 0u;
        }
    }
    __atomic_store_n(&sl->st, n ? 2 : 3, __ATOMIC_RELEASE);
    if (n) {
        int w = __atomic_load_n(&GCAM.want, __ATOMIC_ACQUIRE);
        while (w > 0 && !__atomic_compare_exchange_n(&GCAM.want, &w, w - 1, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {}
    } else {
        __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
    }
    return n;
}

// IO thread: evaluate captured CB snapshots on (T-1, T) against sparse colour + depth grids
static void gvcam_eval_grids(int bank, const uint8_t *y0_u8, const uint8_t *y1_u8,
                             const float *depth_480, int z_rev,
                             uint32_t gw, uint32_t gh, const char *src_tag)
{
    uint32_t ncells = gw * gh;
    if (!g_gcc || bank < 0 || bank > 1 || !y0_u8 || !y1_u8 || !depth_480 ||
        gw < 16u || gh < 16u || ncells > 240u * 136u)
        return;
    for (uint32_t i = 0; i < ncells; i++) {
        g_gcc->yf0[i] = (float)y0_u8[i];
        g_gcc->yf1[i] = (float)y1_u8[i];
    }
    for (uint32_t r = 0; r < gh; r++) {
        memcpy(g_gcc->zbuf + (size_t)r * gw * 2u, depth_480 + (size_t)r * 480u * 2u, (size_t)gw * 8u);
    }

    int nw0 = GCAM.slot_nwatch[bank][0], nw1 = GCAM.slot_nwatch[bank][1];
    int nw = nw0 < nw1 ? nw0 : nw1;
    int need_rebuild = 0;
    for (int s = 0; s < 2; s++) {
        int snw = GCAM.slot_nwatch[bank][s];
        for (int w = 0; w < snw && w < PM4_MAX_CAM_WATCH; w++) {
            if (!GCAM.slot_found[bank][s][w]) continue;
            int ci = GCAM.slot_watch_idx[bank][s][w];
            if (ci < 0 || ci >= GCAM.ncand || !GCAM.cand[ci].used) continue;
            gvcam_cand_t *c = &GCAM.cand[ci];
            uint64_t rva = GCAM.slot_va[bank][s][w];
            if (c->base == rva) {
                if (c->same_va_n < 16u) {
                    c->same_va_n++;
                    if (c->same_va_n == 3u) need_rebuild = 1;
                }
            } else {
                c->base = rva;
                if (c->same_va_n >= 3u) need_rebuild = 1;
                c->same_va_n = 0;
            }
        }
    }

    uint32_t both_cpu = GCAM.slot_cpu_mask[bank][0] & GCAM.slot_cpu_mask[bank][1];
    uint32_t both_gpu = GCAM.slot_gpu_mask[bank][0] & GCAM.slot_gpu_mask[bank][1];
    uint32_t both_mask = both_cpu | both_gpu;
    for (int w = 0; w < nw && w < PM4_MAX_CAM_WATCH; w++) {   // CAMLIVE: watched, but no copy in both frames
        if ((both_mask >> w) & 1u) continue;
        int ui = GCAM.slot_watch_idx[bank][1][w];
        if (ui != GCAM.slot_watch_idx[bank][0][w] || ui < 0 || ui >= GCAM.ncand || !GCAM.cand[ui].used) continue;
        if (GCAM.cand[ui].vp_known) continue;   // a found matrix keeps its slot (vp_miss handles it)
        gvcam_note_unseen(&GCAM.cand[ui]);
        need_rebuild = 1;
    }
    if (!both_mask) {
        if (need_rebuild) gvcam_rebuild_watch();
        return;
    }
    GCAM.evals++;

    for (int w = 0; w < nw && w < PM4_MAX_CAM_WATCH; w++) {
        if (!((both_mask >> w) & 1u)) continue;
        int ci = GCAM.slot_watch_idx[bank][1][w];
        if (ci != GCAM.slot_watch_idx[bank][0][w] || ci < 0 || ci >= GCAM.ncand || !GCAM.cand[ci].used) continue;
        gvcam_cand_t *c = &GCAM.cand[ci];
        int have_cpu = (int)((both_cpu >> w) & 1u);
        int have_gpu = (int)((both_gpu >> w) & 1u);
        int use_gpu = (!have_cpu) || (c->prefer_gpu && have_gpu);
        const uint32_t *w0 = use_gpu ? (const uint32_t *)GVCAM_CB(bank, 0, w) : (const uint32_t *)g_gcc->cb_cpu[bank][0][w];
        const uint32_t *w1 = use_gpu ? (const uint32_t *)GVCAM_CB(bank, 1, w) : (const uint32_t *)g_gcc->cb_cpu[bank][1][w];
        uint32_t ndw0 = (use_gpu ? GCAM.slot_gpu_bytes[bank][0][w] : GCAM.slot_cpu_bytes[bank][0][w]) / 4u;
        uint32_t ndw1 = (use_gpu ? GCAM.slot_gpu_bytes[bank][1][w] : GCAM.slot_cpu_bytes[bank][1][w]) / 4u;

        if (!c->vp_known) {
            cam_vp_t hits[CAM_MAX_HITS];
            int nh = cam_detect_vp(w1, ndw1, hits, CAM_MAX_HITS);
            if (nh <= 0 && !use_gpu && have_gpu) {
                // GPU-written CB/SRT not populated on CPU at frame_end(T): fall back to L2-flushed DMA_DATA copy
                const uint32_t *gw1 = (const uint32_t *)GVCAM_CB(bank, 1, w);
                uint32_t gndw1 = GCAM.slot_gpu_bytes[bank][1][w] / 4u;
                nh = cam_detect_vp(gw1, gndw1, hits, CAM_MAX_HITS);
                if (nh > 0) {
                    c->prefer_gpu = 1u;
                    use_gpu = 1;
                    w0 = (const uint32_t *)GVCAM_CB(bank, 0, w);
                    w1 = gw1;
                    ndw0 = GCAM.slot_gpu_bytes[bank][0][w] / 4u;
                    ndw1 = gndw1;
                }
            }
            if (GVCAM_SPLIT_ON()) {   // camsplit: per-object buffer, ViewProj = WorldViewProj * World^-1 (preferred)
                cam_vp_t sh[CAM_MAX_HITS];
                int ns = cam_detect_vp_split(w1, ndw1, sh, CAM_MAX_HITS);
                // CAMSPLIT-b R1: replace the plain hits only in a per-draw / ring buffer or when none is a world ViewProj
                int per_draw = (c->flags & PM4_CAMF_RING) || c->same_va_n < 3u;
                if (ns > 0 && cam_split_prefer(per_draw, hits, nh > 0 ? nh : 0)) {
                    memcpy(hits, sh, (size_t)ns * sizeof(sh[0])); nh = ns; GCAM.split_found++;
                }
            }
            if (nh <= 0) {
                if (!use_gpu && !c->prefer_gpu && !(c->flags & PM4_CAMF_RING)) {
                    c->prefer_gpu = 1u;
                    need_rebuild = 1;
                    continue;
                }
                gvcam_note_empty(c);   // camtrust: ban count + the next binding gets the slot
                need_rebuild = 1;
                continue;
            }
            int best = cam_pick_hit(hits, nh, z_rev);   // camtrust: a world matrix before a camera-relative one
            cam_ban_forget(&GCAM.ban, cam_bind_key(c->stage, c->kind, c->ud_slot, c->tbl_dw, c->bytes));
            uint32_t cdw = hits[best].off_dw;
            int32_t pdw = hits[best].prev_dw;
            if (pdw < 0) {
                c->pair_checked = 1u;
            } else if (cam_resolve_pair_order(w0, ndw0, w1, ndw1, cdw, hits[best].layout, &cdw, &pdw)) {
                c->pair_checked = 1u;
            }
            c->vp_known = 1u;
            c->vp_empty = 0;
            c->vp_miss = 0;
            c->resets = 0;
            c->off_dw = cdw;
            c->prev_dw = pdw;
            c->layout = hits[best].layout;
            c->zmode = hits[best].zmode;
            c->cam_rel = hits[best].cam_rel;
            c->fx = (float)hits[best].fx;
            c->fy = (float)hits[best].fy;
            need_rebuild = 1;
            char t[280];
            snprintf(t, sizeof(t),
                     "GVCAM matrix cand #%d: %010llx %uB %s:%u:%u | off +%u dw (prev %d) %s %s%s fx=%.3f fy=%.3f jit=(%.4f,%.4f)",
                     ci, (unsigned long long)c->base, c->bytes,
                     cam_stage_name(c->stage), (unsigned)c->ud_slot, (unsigned)c->tbl_dw,
                     c->off_dw, (int)c->prev_dw, cam_layout_name(c->layout), cam_zmode_name(c->zmode),
                     c->cam_rel ? " cam_rel" : "", hits[best].fx, hits[best].fy, hits[best].jx, hits[best].jy);
            gvcam_say(t);
        } else if (!c->pair_checked) {
            uint32_t cdw = c->off_dw;
            int32_t pdw = c->prev_dw;
            if (cam_resolve_pair_order(w0, ndw0, w1, ndw1, c->off_dw, c->layout, &cdw, &pdw)) {
                c->off_dw = cdw;
                c->prev_dw = pdw;
                c->pair_checked = 1u;
                need_rebuild = 1;
            }
        }

        cam_vp_t prev_vp, curr_vp;
        uint32_t poff = c->off_dw;   // CAMLIVE: the offset of the camera in frame T-1's copy (refind2)
        if (!cam_extract_vp_at(w1, ndw1, c->off_dw, c->layout, &curr_vp) ||
            (c->prev_dw < 0 && !cam_extract_vp_at(w0, ndw0, c->off_dw, c->layout, &prev_vp))) {
            // camtrust / CAMLIVE: the matrix moved inside a per-draw / per-shader buffer, maybe to another offset in
            // each frame's copy: same intrinsics in both copies
            uint32_t moff = 0, moff0 = 0;
            uint8_t mlay = 0;
            if (c->fx > 0.f && !(c->layout & CAM_LAYOUT_SPLIT) &&
                cam_refind2(w0, ndw0, w1, ndw1, c->fx, c->fy, c->zmode, &moff, &moff0, &mlay)) {
                gvcam_moved(c, moff, mlay);
                poff = moff0;
                need_rebuild = 1;
            }
        }
        if (!cam_extract_vp_at(w1, ndw1, c->off_dw, c->layout, &curr_vp)) {
            if (++c->vp_miss >= 4u) { c->vp_known = 0; c->pair_checked = 0; need_rebuild = 1; }
            continue;
        }
        int have_prev = 0;
        if (c->prev_dw >= 0 && c->pair_checked)
            have_prev = cam_extract_vp_at(w1, ndw1, (uint32_t)c->prev_dw, c->layout, &prev_vp);
        if (!have_prev)
            have_prev = cam_extract_vp_at(w0, ndw0, poff, c->layout, &prev_vp);
        if (!have_prev) {
            if (++c->vp_miss >= 4u) { c->vp_known = 0; c->pair_checked = 0; need_rebuild = 1; }
            continue;
        }
        c->vp_miss = 0;

        cam_hom_t hom;
        int hst = cam_homography(&prev_vp, &curr_vp, &hom);
        GVCAM_PAIR_LOG(bank, w, ci, &prev_vp, &curr_vp, hst == CAM_HOM_OK || hst == CAM_HOM_CUT ? hom.ang_deg : -1.0);
        if (hst == CAM_HOM_CUT) { c->cuts++; continue; }
        if (hst != CAM_HOM_OK) continue;

        // camcap R2: a standard-Z matrix over a reversed depth target (or the reverse) needs the target's z mapped.
        // R3: the target's near plane is the one of the scene's own projection when another candidate holds a matrix of
        // the other Z convention with the same focal scale (+-2 %, evaluated in the last 2 evaluations); else the same
        // near as this matrix is assumed
        c->last_fx = (float)curr_vp.fx;
        c->last_near = (float)cam_vp_near(&curr_vp);
        c->last_eval = GCAM.evals;
        if (GVCAM_ZFIX_ON() && (curr_vp.zmode == CAM_Z_STD) == (z_rev != 0)) {   // R11: dev paths only
            int nk = -1;
            for (int k = 0; k < GCAM.ncand; k++) {
                const gvcam_cand_t *o = &GCAM.cand[k];
                if (k == ci || !o->used || !o->vp_known || (o->zmode == CAM_Z_STD) == (curr_vp.zmode == CAM_Z_STD) ||
                    !(o->last_near > 0.f) || GCAM.evals - o->last_eval > 2u) continue;
                double dfx = (double)o->last_fx - curr_vp.fx;
                if (dfx < 0) dfx = -dfx;
                if (dfx <= 0.02 * curr_vp.fx) { nk = k; break; }
            }
            if (!GVCAM_ZNEAR_SCENE()) nk = -1;
            double n_t = nk >= 0 ? (double)GCAM.cand[nk].last_near : 0.0;
            if (cam_hom_zfix_n(&hom, &curr_vp, z_rev, n_t) && c->zfix != (uint8_t)(nk + 2)) {
                c->zfix = (uint8_t)(nk + 2);
                char tz[260];
                snprintf(tz, sizeof(tz), "GVCAM zfix #%d: matrix %s Z (near %.5f, fx %.3f), depth target %s Z: target near %.5f %s",
                         ci, cam_zmode_name(c->zmode), cam_vp_near(&curr_vp), curr_vp.fx, z_rev ? "reversed" : "standard",
                         nk >= 0 ? n_t : cam_vp_near(&curr_vp),
                         nk >= 0 ? "from the scene's own projection (another candidate, same fx)" : "(same near assumed)");
                gvcam_say(tz);
                if (nk >= 0) { char tk[40]; snprintf(tk, sizeof(tk), "GVCAM zfix #%d: near source cand #%d", ci, nk); gvcam_say(tk); }
            }
        }
        int eff_zrev = (c->zmode != CAM_Z_STD) ? 1 : z_rev;
        cam_eval_t ev;
        cam_eval_grid(&hom, g_gcc->yf0, g_gcc->yf1, g_gcc->zbuf, 2u, eff_zrev,
                      gw, gh, g_dw, g_dh, NULL, NULL, &ev);
        GVCAM_OFFSET_EVAL(bank, ci, gw, gh, z_rev, eff_zrev, &ev);   // camcap R5 (dev): frame offsets -1 / 0 / +1
        int was_trusted = c->tr.trusted;
        int step = cam_trust_step(&c->tr, &ev);
        if (step > 0) c->resets = 0;

        if (ev.informative && (!was_trusted || step < 0 || (c->tr.checks % 30u) == 0u)) {
            char t[300];
            snprintf(t, sizeof(t),
                     "GVCAM obs(%s) #%d %010llx %s/%s: rot=%.2f deg |v|=%.1f px mov=%u/%u sv/s0=%.3f (%.1f/%.1f) match=%.2f -> %s %u/%u",
                     src_tag, ci, (unsigned long long)c->base, cam_layout_name(c->layout), cam_zmode_name(c->zmode),
                     hom.ang_deg, (double)ev.mean_mag, ev.n_mov, ev.n_tex,
                     (double)ev.sv_s0, (double)ev.sv, (double)ev.s0, (double)ev.match_frac,
                     c->tr.trusted ? "trusted" : "shadow", c->tr.good, CAM_TRUST_TARGET);
            gvcam_say(t);
        }

        if (c->tr.trusted && !was_trusted) {
            GCAM.trusted_any = 1;
            need_rebuild = 1;
            if (!GCAM.notified) {
                GCAM.notified = 1;
                c->tr.notified = 1u;
                vn_event(VN_CAM, 0, 0);
            }
            cam_cache_ent_t ce;
            memset(&ce, 0, sizeof(ce));
            ce.ok = 1;
            ce.addr = c->base;
            ce.bytes = c->bytes;
            ce.stage = c->stage;
            ce.ud_slot = c->ud_slot;
            ce.tbl_dw = c->tbl_dw;
            ce.kind = c->kind;
            ce.layout = c->layout;
            ce.zmode = c->zmode;
            ce.off_dw = c->off_dw;
            ce.prev_dw = c->prev_dw;
            ce.score = c->score;
            char line[160];
            if (cam_cache_format(&ce, line, sizeof(line)) && strcmp(g_gvc_cam, line) != 0) {
                snprintf(g_gvc_cam, sizeof(g_gvc_cam), "%s", line);
                g_gvc_cam_dirty = 1;
            }
            char t[260];
            snprintf(t, sizeof(t),
                     "GVCAM CONFIRMED #%d %010llx %uB %s:%u:%u off +%u prev %d (%s/%s): %u/%u good checks (shadow only, image untouched)",
                     ci, (unsigned long long)c->base, c->bytes,
                     cam_stage_name(c->stage), (unsigned)c->ud_slot, (unsigned)c->tbl_dw,
                     c->off_dw, (int)c->prev_dw, cam_layout_name(c->layout), cam_zmode_name(c->zmode),
                     c->tr.good, CAM_TRUST_TARGET);
            gvcam_say(t);
        } else if (step == -2) {
            // Untrusted candidate failed 15 consecutive checks before 30/30 (Stage 1 unmaps once 30/30 trusted)
            int was_seeded = c->seeded;
            if (!use_gpu && !c->prefer_gpu && !(c->flags & PM4_CAMF_RING)) c->prefer_gpu = 1u;
            char t[220];
            snprintf(t, sizeof(t),
                     "GVCAM RESET #%d %010llx: %u consecutive bad checks -> shadow 0/%u",
                     ci, (unsigned long long)c->base, CAM_BAD_RESET, CAM_TRUST_TARGET);
            gvcam_say(t);
            if (c->seeded && g_gvc_cam[0]) {
                g_gvc_cam[0] = 0;
                g_gvc_cam_dirty = 1;
            }
            c->seeded = 0;
            if (!was_seeded && ++c->resets >= 2u) {
                c->vp_known = 0;
                c->pair_checked = 0;
                c->dead = 1;
                c->resets = 0;
                cam_ban_add(&GCAM.ban, cam_bind_key(c->stage, c->kind, c->ud_slot, c->tbl_dw, c->bytes), CAM_BAN_EMPTY);
            }
            need_rebuild = 1;
        } else if (!c->tr.trusted && !c->seeded && c->tr.good == 0u && c->tr.checks >= 45u) {
            c->vp_known = 0;
            c->pair_checked = 0;
            c->dead = 1;
            cam_ban_add(&GCAM.ban, cam_bind_key(c->stage, c->kind, c->ud_slot, c->tbl_dw, c->bytes), CAM_BAN_EMPTY);
            need_rebuild = 1;
        }
    }
    if (need_rebuild) gvcam_rebuild_watch();
}

static void gvcam_note_failed_probe(uint32_t frame)
{
    GCAM.last_probe_frame = frame ? frame : (R.frames ? R.frames : 1u);
    int nw = GCAM.slot_nwatch[GVCAM_BANK_PROBE][0], rebuild = 0;
    const gvcam_plan_t *pl = &g_cam_plans[__atomic_load_n(&g_cam_plan_i, __ATOMIC_ACQUIRE) & 1u];
    int lim = nw > 0 ? nw : pl->nwatch;
    for (int w = 0; w < lim && w < PM4_MAX_CAM_WATCH; w++) {
        uint32_t m0 = nw > 0 ? ((GCAM.slot_cb_mask[GVCAM_BANK_PROBE][0] >> w) & 1u) : 0u;
        uint32_t m1 = nw > 0 ? ((GCAM.slot_cb_mask[GVCAM_BANK_PROBE][1] >> w) & 1u) : 0u;
        if (m0 && m1) continue;
        int ci = nw > 0 ? GCAM.slot_watch_idx[GVCAM_BANK_PROBE][0][w] : pl->watch_idx[w];
        if (ci < 0 || ci >= GCAM.ncand || !GCAM.cand[ci].used || GCAM.cand[ci].vp_known) continue;
        gvcam_note_unseen(&GCAM.cand[ci]);
        rebuild = 1;
    }
    if (rebuild) gvcam_rebuild_watch();
}

// Called from gvp_eval (gvpairs.h) when a KEEP motion pair completed on GPU
static void gvcam_on_pair(uint64_t now)
{
    (void)now;
    if (!gvcam_active() || !g_gcm || !g_gcc || GP.hunt) return;
    const gvp_cap_t *zc = NULL;
    for (uint32_t c = 0; c < GP.ncap; c++) {
        if (GP.cap[c].kind == PP_K_DEPTH && ((GPS[1].cmask >> c) & 1u)) { zc = &GP.cap[c]; break; }
    }
    if (!zc) return;
    GCAM.last_probe_frame = GPS[1].frame;
    gvcam_eval_grids(GVCAM_BANK_PAIR, GQ.y0, GQ.y1, (const float *)gvp_cells(1, zc), (int)zc->zrev,
                     GP.grid.gw, GP.grid.gh, "pair");
}

static void gvcam_reset_slots(void)
{
    __atomic_store_n(&GCS[0].st, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&GCS[1].st, 0, __ATOMIC_RELEASE);
}

static void gvcam_eval_standalone(uint64_t now)
{
    int st0 = __atomic_load_n(&GCS[0].st, __ATOMIC_ACQUIRE);
    int st1 = __atomic_load_n(&GCS[1].st, __ATOMIC_ACQUIRE);
    if (st0 == 1 || st1 == 1) return;
    if (!g_gcm || !g_gcc || !g_gcg) { gvcam_reset_slots(); return; }
    volatile uint64_t *c0 = (volatile uint64_t *)GVCAM_CTL(0);
    volatile uint64_t *c1 = (volatile uint64_t *)GVCAM_CTL(1);
    int d0 = st0 == 2 && (uint32_t)c0[1] == GCS[0].fs;
    int d1 = st1 == 2 && (uint32_t)c1[1] == GCS[1].fs;
    if ((st0 == 2 && !d0) || (st1 == 2 && !d1)) {
        if (now - GCAM.t_arm < GVCAM_WAIT_US) return;
        if (GVCAM_STUCK_RETRY(st0, st1, d0, d1)) { gvcam_reset_slots(); return; }   // camcap R5 (dev)
        GCAM.stuck = 1;
        gvcam_say("GVCAM stopped: probe fragment did not retire within 1.5 s (memory kept, no more probes)");
        return;
    }
    if (!(d0 && d1)) {
        gvcam_note_failed_probe(GCS[1].frame ? GCS[1].frame : GCS[0].frame);
        gvcam_reset_slots();
        return;
    }
    GCAM.gpu_ticks += (c0[3] > c0[2] ? c0[3] - c0[2] : 0) + (c1[3] > c1[2] ? c1[3] - c1[2] : 0);
    GCAM.gpu_n += 2u;
    if (GCS[1].frame != GCS[0].frame + 1u || !(GCS[0].cmask & 1u) || (GCS[1].cmask & 3u) != 3u) {
        if (GCS[1].frame != GCS[0].frame + 1u) GCAM.nonconsec++;   // camcap R4
        gvcam_note_failed_probe(GCS[1].frame ? GCS[1].frame : GCS[0].frame);
        gvcam_reset_slots();
        return;
    }
    gvcam_fresh(g_gcg->col, GVCAM_COL_BLK);
    gvcam_fresh(g_gcg->depth, GVCAM_DEPTH_BLK);
    pp_luma((const uint32_t *)g_gcg->col, 480u, GVCAM_GW, GVCAM_GH, g_gcc->y0_u8);
    pp_luma((const uint32_t *)(g_gcg->col + GVCAM_GW * 4u), 480u, GVCAM_GW, GVCAM_GH, g_gcc->y1_u8);
    GCAM.last_probe_frame = GCS[1].frame;
    gvcam_eval_grids(GVCAM_BANK_PROBE, g_gcc->y0_u8, g_gcc->y1_u8, (const float *)g_gcg->depth,
                     GCS[1].z.zrev, GVCAM_GW, GVCAM_GH, "probe");
    gvcam_reset_slots();
    if (GCAM.trusted_any || g_scan_done || g_scan_only) {
        __atomic_store_n(&GCAM.done, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
        gvcam_free_mem(GCAM.trusted_any ? "trusted 30/30" : (g_scan_only ? "scan-only" : "scan_done"));
    }
}

static void gvcam_seed_from_cache(int gc_ready)
{
    if (GCAM.cache_checked || !gc_ready) return;
    GCAM.cache_checked = 1;
    if (!g_gvc_cam[0]) return;
    cam_cache_ent_t ce;
    if (!cam_cache_parse(g_gvc_cam, &ce)) return;
    // CAMLIVE: cam_mv cannot follow CS bindings; ignore a cached CS entry when cam_mv is armed so VS / PS is found
    if (GVCAM_SPLIT_ON() && ce.stage == CAM_STAGE_CS) return;
    int idx = 0;
    if (GCAM.ncand < GVCAM_MAX_CAND) idx = GCAM.ncand++;
    gvcam_cand_t *c = &GCAM.cand[idx];
    memset(c, 0, sizeof(*c));
    c->used = 1;
    c->seeded = 1;
    c->base = ce.addr;
    c->bytes = ce.bytes;
    c->stage = ce.stage;
    c->ud_slot = ce.ud_slot;
    c->tbl_dw = ce.tbl_dw;
    c->kind = ce.kind;
    c->flags = (ce.stage == CAM_STAGE_CS ? PM4_CAMF_CS : 0u) | (ce.kind == CAM_KIND_SRT ? PM4_CAMF_SRT : 0u);
    c->vp_known = 1u;
    c->pair_checked = 1u;
    c->layout = ce.layout;
    c->zmode = ce.zmode;
    c->off_dw = ce.off_dw;
    c->prev_dw = ce.prev_dw;
    c->score = ce.score > 0 ? ce.score : 200;
    gvcam_rebuild_watch();
    char t[240];
    snprintf(t, sizeof(t),
             "GVCAM seeded from gvcache: %010llx %uB %s:%u:%u off +%u prev %d (%s/%s)",
             (unsigned long long)ce.addr, ce.bytes,
             cam_stage_name(ce.stage), (unsigned)ce.ud_slot, (unsigned)ce.tbl_dw,
             ce.off_dw, (int)ce.prev_dw, cam_layout_name(ce.layout), cam_zmode_name(ce.zmode));
    gvcam_say(t);
}

// IO thread: prevent redundant 10s scans in standalone cam_cb mode once depth + camera CBs are found
static void gvcam_pre_probe_tick(uint64_t now, uint64_t *t_scan_io)
{
    if (!gvcam_active() || g_zfg || g_mvfg || g_probe_diag) return;
    gvcam_zsnap_t zs;
    if (gvcam_depth_snap(&zs) && GCAM.ncand > 0 && GCAM.t_last_scan && now - GCAM.t_last_scan < ZFG_REFRESH_US)
        *t_scan_io = now;
}

// CAMFIX: one compact state line per ~10 s while cam_cb runs, plus one final line when it stops, so a beta log always
// says how far the camera search got (candidates, watched, probes / evaluations, best x/30) and why it does not trust yet
#define GVCAM_STATE_US 10000000u
static void gvcam_state_line(uint64_t now, int final)
{
    if (final) {
        if (GCAM.said_final) return;
        GCAM.said_final = 1;
    } else if (GCAM.t_state && now - GCAM.t_state < GVCAM_STATE_US) {
        return;
    }
    GCAM.t_state = now;
    int best = -1, nvp = 0, ndead = 0;
    uint32_t neutral = 0, cuts = 0;
    for (int i = 0; i < GCAM.ncand; i++) {
        const gvcam_cand_t *c = &GCAM.cand[i];
        if (!c->used) continue;
        if (c->dead) ndead++;
        if (c->vp_known) nvp++;
        neutral += c->tr.neutral;
        cuts += c->cuts;
        if (best < 0 || c->tr.good > GCAM.cand[best].tr.good ||
            (c->tr.good == GCAM.cand[best].tr.good && c->vp_known > GCAM.cand[best].vp_known))
            best = i;
    }
    gvcam_zsnap_t zs;
    int depth = gvcam_depth_snap(&zs);
    const char *why;
    if (GCAM.trusted_any) why = "trusted 30/30";
    else if (GCAM.off) why = GCAM.nomem ? "off: FlexibleMemory below cpu block + 16 MB margin" : "off";
    else if (GCAM.stuck) why = "stopped: probe fragment did not retire";
    else if (g_scan_only) why = "camera not run: FG off (scan-only)";
    else if (g_scan_done) why = "stopped: velocity search over (scan_done), depth and scans gone";
    else if (!GCAM.scans_seen) why = "waiting: no game scan (>= 128 draws) yet";
    else if (!GCAM.ncand) why = "no CB bound on the geometry pass / CS TAA";
    else if (!depth) why = "waiting: no depth target";
    else if (!GCAM.probes && !GCAM.evals) why = "waiting: no probe armed yet";
    else if (!GCAM.evals) why = "waiting: no CB snapshot pair evaluated";
    else if (!nvp) why = "no ViewProj in the watched CBs";
    else if (best >= 0 && GCAM.cand[best].tr.good == 0u && neutral > 0u) why = "matrix found: no informative motion yet";
    else why = "shadow: counting good checks";
    const gvcam_cand_t *b = best >= 0 ? &GCAM.cand[best] : NULL;
    char t[360];
    snprintf(t, sizeof(t),
             "GVCAM state%s: %s | scans %u, cands %d (vp %d, dead %d), watched %d | probes %u, evals %u, walks %u | "
             "best #%d %010llx %s:%u:%u %u/%u (bad %u, neutral %u, cuts %u) | geo z %010llx %u zdraws, depth %d | "
             "banned %u (skips %u, clears %u), moved %u",
             final ? " (final)" : "", why, GCAM.scans_seen, GCAM.ncand, nvp, ndead, GCAM.nwatch, GCAM.probes, GCAM.evals,
             GCAM.watch_walks, best, b ? (unsigned long long)b->base : 0ull, b ? cam_stage_name(b->stage) : "-",
             b ? (unsigned)b->ud_slot : 0u, b ? (unsigned)b->tbl_dw : 0u, b ? b->tr.good : 0u, CAM_TRUST_TARGET,
             b ? b->tr.bad : 0u, neutral, cuts, (unsigned long long)GCAM.camz_base, GCAM.camz_zdraws, depth, GCAM.ban.n,
             GCAM.banned_skips, GCAM.ban.clears, GCAM.moved);
    gvcam_say(t);
}

static void gvcam_tick(uint64_t now, int gc_ready)
{
    if (!g_camcb) return;
    if (GCAM.off || GCAM.stuck || g_scan_only || g_scan_done || GCAM.trusted_any ||
        __atomic_load_n(&GCAM.done, __ATOMIC_ACQUIRE))
        gvcam_state_line(now, 1);
    else
        gvcam_state_line(now, 0);
    if (GCAM.off || GCAM.stuck) return;
    if (g_scan_only || g_scan_done || GCAM.trusted_any || __atomic_load_n(&GCAM.done, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&GCAM.done, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
        if (__atomic_load_n(&GCS[0].st, __ATOMIC_ACQUIRE) || __atomic_load_n(&GCS[1].st, __ATOMIC_ACQUIRE)) {
            gvcam_eval_standalone(now);
            if (__atomic_load_n(&GCS[0].st, __ATOMIC_ACQUIRE) || __atomic_load_n(&GCS[1].st, __ATOMIC_ACQUIRE)) return;
        }
        gvcam_free_mem(g_scan_only ? "scan-only" : (GCAM.trusted_any ? "trusted 30/30" : "scan_done"));
        return;
    }
    gvcam_seed_from_cache(gc_ready);

    if (__atomic_load_n(&GCAM.want, __ATOMIC_ACQUIRE) > 0) {
        if (now - GCAM.t_arm > GVCAM_WAIT_US) {
            __atomic_store_n(&GCAM.want, 0, __ATOMIC_RELEASE);
            gvcam_note_failed_probe(R.frames);
        }
        return;
    }
    if (__atomic_load_n(&GCS[0].st, __ATOMIC_ACQUIRE) || __atomic_load_n(&GCS[1].st, __ATOMIC_ACQUIRE)) {
        gvcam_eval_standalone(now);
        return;
    }
    if (g_gcm_pend >= 0) return;

    // Gates for arming a periodic 80x45 2-frame probe
    gvcam_zsnap_t zs;
    if (g_probe_idle || (g_gvscan && g_scan_blocked) || !__atomic_load_n(&GCAM.nwatch, __ATOMIC_ACQUIRE) ||
        !gvcam_depth_snap(&zs))
        return;
    if ((g_pd_dfmt != 9u && g_pd_dfmt != 10u) || g_pd_dpitch < g_dw || !g_off_gvc8 || !g_gpu_) return;
    // Yield cleanly while gvpairs has a probe in flight
    if (__atomic_load_n(&GP.want, __ATOMIC_ACQUIRE) > 0 || g_gp_pend >= 0 ||
        __atomic_load_n(&GPS[0].st, __ATOMIC_ACQUIRE) != 0 || __atomic_load_n(&GPS[1].st, __ATOMIC_ACQUIRE) != 0)
        return;

    uint32_t cur_frame = R.frames;
    if (GCAM.last_probe_frame && (uint32_t)(cur_frame - GCAM.last_probe_frame) < GVCAM_PERIOD_HUNT) return;

    if (!gvcam_ensure_mem()) return;
    GCAM.probes++;
    GCAM.t_arm = now;
    g_gcm_next = 0;
    __atomic_store_n(&GCAM.want, 2, __ATOMIC_RELEASE);
}
