// camraw.h - dev switch /data/bb_probe/camraw (CAMCAP round 6, CAMCAP_REPORT.md): raw bursts of consecutive frames for
// the offline solver (E:/ngfg/port/scan/camcap/r6/camraw_solve.py). Included ONCE by gv.c right after camcap.h.
// Read once at load (gv_camraw_load, after gv_camcap_load), only in a dev build, only with camcap armed. Without the file
// nothing here runs: g_camraw == 0, every hook returns at once, 0 bytes, the DCB and the tables are untouched (the only
// canvas hooks are compiled with CV_CAMCAP and only READ the tier's work).
// File /data/bb_probe/camraw: 'on' / '*' / the CUSA, optional 'pan=<px>' (mean |F| of the 2.36 field over a subsample of
// blocks, display px, default 6) and 'frames=<n>' (6..6). A burst = CRW_FRAMES consecutive game frames:
//   at gv_frame_end(T) (submit thread): the frame's command buffers (collected in gv_rewrite) are walked for the bindings
//     of the last full scan (<= 16 ranked by pm4_rank) + the gvcam pool (8), 4 watches per walk, each walk <= 3 ms; every
//     resolved address (and up to 15 later addresses of a ring binding) is copied, first 1024 bytes, if CPU-readable
//     (WB_ONION); a binding not resolved on T is NOT copied (no stale address);
//   at the canvas build of T (CV_CAMCAP, canvas_live.h): the canvas seq and gv frame are paired (gv_camraw_seq);
//   at the harvest of that canvas frame (one build later, c236tier.h): the tier's L2 luma of B (pyr8 V#L2cur, 480x270
//     u8), the depth_near map of B (480x270 FP16, ZCAM's V#ZB, needs /data/bb_probe/zcam 1) and F cur (120x68 float2).
// Burst file /data/bb_probe/camraw_<n>.bin written by the IO thread; format: see the CRW_* structs (packed, little
// endian) and camraw_solve.py. Memory: one FlexibleMemory block of sizeof(camraw_mem_t) (~3.4 MB), mapped at the first
// trigger with the camcap 2 MB margin, unmapped after the last burst is written.
// Pure 7-bit ASCII. License: MIT / project own code.

#define CRW_FRAMES   6u
#define CRW_BUFS     48u      // copied buffers per frame (cap; round 6 used 34)
#define CRW_CB_BYTES 2048u    // bytes per buffer (cap; CUSA08519's view buffer is 1900 B, the matrix at byte 1060)
#define CRW_BINDS    24u      // bindings: <= 16 of the scan + <= 8 of the gvcam pool
#define CRW_LW 480u
#define CRW_LH 270u
#define CRW_FW 120u
#define CRW_FH 68u
#define CRW_WALK_US 3000u
#define CRW_BURSTS_PAN 4u
#define CRW_GAP_US 20000000ull
#define CRW_STILL_AFTER_US 150000000ull

typedef struct {                  // 48 bytes
    uint64_t base;                // the scan's address (or the pool's)
    uint32_t bytes, flags, zdraws, zd_total, cs_disps;
    int32_t  score;
    uint16_t tbl_dw;
    uint8_t  stage, ud_slot, kind, from_pool, pool_idx, pad;
    uint32_t pad2;
} crw_bind_t;

typedef struct {                  // 48 bytes: what gvcam believes about a pool candidate at the burst start
    uint64_t base;
    uint32_t off_dw;
    int32_t  prev_dw;
    uint8_t  used, vp_known, dead, layout, zmode, cam_rel, stage, ud_slot;
    uint16_t tbl_dw;
    uint8_t  kind, good;
    float    fx, fy, last_near;
    uint32_t flags, checks;
} crw_cand_t;

typedef struct {                  // 32 bytes + data
    uint32_t bind;                // index into the binding table
    uint32_t alt;                 // 0 = the first address the walk resolved, 1.. = later addresses of the same binding
    uint64_t va;
    uint32_t bytes;               // copied
    uint32_t res_bytes;           // size the walk resolved
    uint32_t cpu_ok;              // 1 copied (WB_ONION), 2 copied (CPU-readable, another memory type), 3 GPU-readable only
                                  // (no bytes), 0 not readable
    uint32_t pad;
} crw_buf_hdr_t;

typedef struct {
    uint32_t fe;                  // camraw's own count of game flips (gv_frame_end + flips without it): consecutive
    uint32_t gv_frame;            // R.frames at gv_frame_end
    uint32_t seq;                 // canvas seq built for this game frame (0: none)
    uint32_t seq_h;               // seq of the harvested tier data stored below (must equal seq)
    uint32_t nbuf, dropped, walks, walk_us, unresolved;
    uint32_t have_luma, have_depth, have_f;
    uint32_t follow_ok;           // camcap's follow captured a matrix this frame (CF.ok && CF.seq == the follow's seq)
    uint32_t copied;              // R6b: buffers with bytes
    uint64_t t_us;
    float    pan_px;              // mean |F| of this frame's harvest (subsample)
    float    follow_m[16];        // camcap's followed matrix of this frame (m_raw, row-major math), 0 when none
    uint32_t pad1[3];
    crw_buf_hdr_t hdr[CRW_BUFS];
    uint8_t  data[CRW_BUFS][CRW_CB_BYTES];
    uint8_t  luma[CRW_LH][CRW_LW];
    uint16_t depth[CRW_LH][CRW_LW];
    float    fld[CRW_FH][CRW_FW][2];
} crw_frame_t;

typedef struct {
    char     magic[8];            // "VCFGCRW1"
    uint32_t version, header_bytes, frame_bytes, nframes;
    uint32_t burst, trigger;      // trigger 1 = pan, 2 = still (control)
    uint32_t nbind, ncand, bufs_cap, cb_cap;
    uint32_t lw, lh, fw, fh;
    uint32_t zrev;                // the depth target's convention (gvcam_depth_snap)
    uint32_t disp_w, disp_h;
    float    pan_thr;
    char     title[12];
    uint32_t pad[5];
    crw_bind_t bind[CRW_BINDS];
    crw_cand_t cand[GVCAM_MAX_CAND];
} crw_head_t;

typedef struct {
    crw_head_t  head;
    crw_frame_t fr[CRW_FRAMES];
    pm4_frame_t pf;
    pm4_defer_t dq;
} camraw_mem_t;

static int g_camraw = 0, g_camraw_read = 0;
static camraw_mem_t *g_crm = NULL;
static size_t g_crm_sz = 0;
static struct {
    volatile int st;              // 0 idle, 1 armed, 2 capturing, 3 waiting for the last harvest, 4 to write
    uint32_t fe, fi, burst, pan_done, still_done;
    float    pan_thr;
    volatile uint32_t seq_now, seq_frame, pan_run, still_run, live_run;
    volatile float pan_last;
    uint32_t wait_n, aborts;
    uint64_t t_last, t0;
    int      nomem;
} CRW;

void gv_camraw_load(void)
{
    if (g_camraw_read) return;
    g_camraw_read = 1;
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    if (!g_camcap) return;
    int fd = sceKernelOpen(GV_DIR "/camraw", 0, 0);
    if (fd < 0) return;
    char b[256];
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    if (!cam_cap_flag_decide(b, g_title, gvcam_same_title)) return;
    CRW.pan_thr = 6.0f;
    for (const char *q = b; *q; q++)
        if (q[0] == 'p' && q[1] == 'a' && q[2] == 'n' && q[3] == '=') {
            float v = 0.f; const char *r = q + 4;
            while (*r >= '0' && *r <= '9') { v = v * 10.f + (float)(*r - '0'); r++; }
            if (v >= 1.f && v <= 200.f) CRW.pan_thr = v;
        }
    g_camraw = 1;
    klog("[bb_probe] camraw (dev): title %s: %u-frame raw bursts (4 on a pan, mean |F| >= %.0f px, + 1 still), "
         "block 0x%zx bytes mapped at the first trigger\n", g_title, CRW_FRAMES, (double)CRW.pan_thr,
         (sizeof(camraw_mem_t) + 0xFFFFu) & ~(size_t)0xFFFFu);
#endif
}

int gv_camraw_on(void) { return g_camraw; }

// submit thread, gv_rewrite (g_lock held by the caller or taken here): keep this call's command buffers while capturing
static void camraw_defer_locked(uint32_t count, void *dcb[], uint32_t *dcbSz)
{
    if (!g_crm || CRW.st != 2 || !count || !dcb || !dcbSz) return;
    if (g_crm->dq.n + count > PM4_DEFER_MAX) { CRW.aborts++; return; }   // too many calls: the frame is incomplete
    pm4_defer_call(&g_crm->dq, count, dcb, dcbSz);
}

static void camraw_defer(uint32_t count, void *dcb[], uint32_t *dcbSz)
{
    if (!g_crm || CRW.st != 2) return;
    if (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) return;
    camraw_defer_locked(count, dcb, dcbSz);
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
}

// canvas build of seq (CV_CAMCAP): the canvas frame of the current game frame
void gv_camraw_seq(uint32_t seq)
{
    if (!g_camraw) return;
    __atomic_store_n(&CRW.seq_now, seq, __ATOMIC_RELEASE);
    __atomic_store_n(&CRW.seq_frame, R.frames, __ATOMIC_RELEASE);
}

// a flip without gv_frame_end: the burst is not consecutive any more -> abort it (counted)
static void camraw_skip(void)
{
    CRW.fe++;
    if (CRW.st == 2) {
        CRW.st = 5; CRW.aborts++;   // R6b: the IO thread gives the burst back and re-arms
        if (g_crm) pm4_defer_reset(&g_crm->dq);
    }
}

// submit thread, gv_frame_end(T) (before camfol_frame_end): one frame of the burst
static void camraw_frame_end(void)
{
    uint32_t fe = ++CRW.fe;
    if (!g_crm) return;
    if (CRW.st == 1) {   // armed by the IO thread: the next frame's list starts now
        CRW.fi = 0;
        pm4_defer_reset(&g_crm->dq);
        CRW.st = 2;
        return;
    }
    if (CRW.st != 2) return;
    crw_frame_t *fr = &g_crm->fr[CRW.fi];
    memset(fr, 0, offsetof(crw_frame_t, data));
    fr->fe = fe;
    fr->gv_frame = R.frames;
    fr->seq = __atomic_load_n(&CRW.seq_frame, __ATOMIC_ACQUIRE) == R.frames ? __atomic_load_n(&CRW.seq_now, __ATOMIC_ACQUIRE) : 0u;
    fr->t_us = sceKernelGetProcessTime();
    if (CF.ok && CF.seq == CC.seq) {   // camcap's follow of this frame ran just before (camcap_frame_end)
        fr->follow_ok = 1u;
        for (int i = 0; i < 16; i++) fr->follow_m[i] = (float)CF.vp.m_raw[i];
    }
    crw_head_t *h = &g_crm->head;
    gvcam_zsnap_t zs;
    gvcam_depth_snap(&zs);
    gvcam_plan_t pl;
    gvcam_plan_read(&pl);
    for (uint32_t b0 = 0; b0 < h->nbind && g_crm->dq.n; b0 += PM4_MAX_CAM_WATCH) {
        pm4_frame_t *pf = &g_crm->pf;
        memset(pf, 0, sizeof(*pf));
        pf->readable = pm4_readable;
        pf->readable_fresh = pm4_readable_fresh;   // crash3: uncached check before a table read
        pf->region_end = pm4_region_end;           // crashfix: table reads clamped to their VM region
        pf->clock = pm4_clock;
        pf->mode = PM4_TRACK;
        pf->watch_only = 1u;
        pf->budget_us = CRW_WALK_US;
        pf->budget_fine = 1u;
        pf->max_dwords = 8u << 20;
        gvcam_trk_pick(zs.ok, &zs.zd, zs.zord, pl.camz_ok, &pl.camz_desc, pl.camz_ord, &pf->trk_on, &pf->trk_desc,
                       &pf->trk_ordinal);
        uint32_t nw = h->nbind - b0 < PM4_MAX_CAM_WATCH ? h->nbind - b0 : PM4_MAX_CAM_WATCH;
        pf->ncam_watch = nw;
        for (uint32_t k = 0; k < nw; k++) {
            const crw_bind_t *bd = &h->bind[b0 + k];
            pm4_cam_watch_t *cw = &pf->cam_watch[k];
            cw->stage = bd->stage; cw->ud_slot = bd->ud_slot; cw->kind = bd->kind; cw->tbl_dw = bd->tbl_dw;
            cw->exp_bytes = bd->bytes; cw->max_alt = PM4_CAM_ALT_MAX;
        }
        pm4_frame_begin(pf);
        pm4_defer_walk(pf, &g_crm->dq);
        fr->walks++;
        fr->walk_us += pf->us;
        for (uint32_t k = 0; k < nw; k++) {
            const pm4_cam_watch_t *cw = &pf->cam_watch[k];
            if (!cw->found) { fr->unresolved++; continue; }
            uint32_t na = cw->nalt > PM4_CAM_ALT_MAX ? PM4_CAM_ALT_MAX : cw->nalt;
            for (uint32_t a = 0; a <= na; a++) {
                uint64_t va = a ? cw->alt_base[a - 1u] : cw->resolved_base;
                uint32_t nb = a ? cw->alt_bytes[a - 1u] : cw->resolved_bytes;
                if (fr->nbuf >= CRW_BUFS) { fr->dropped++; continue; }
                crw_buf_hdr_t *bh = &fr->hdr[fr->nbuf];
                bh->bind = b0 + k; bh->alt = a; bh->va = va; bh->res_bytes = nb;
                uint32_t cb = (nb + 3u) & ~3u;
                if (cb > CRW_CB_BYTES) cb = CRW_CB_BYTES;
                int okv = va >= 0x100000ull && va < (1ull << 47) && !(va & 3ull) && cb >= 16u;
                // R6b: round 6 asked for WB_ONION and refused the camera buffer (DirectMemory of another memory type)
                uint32_t how = !okv ? 0u : mem_ok((uintptr_t)va, cb, PROT_CPU_READ | MEM_WB_ONION) ? 1u
                             : mem_ok((uintptr_t)va, cb, PROT_CPU_READ) ? 2u : mem_ok((uintptr_t)va, cb, PROT_GPU_READ) ? 3u : 0u;
                if ((how == 1u || how == 2u) && !vcfg_probe_copy(fr->data[fr->nbuf], (const void *)(uintptr_t)va, cb)) how = 0u;   // page gone: skip buffer
                if (how == 1u || how == 2u) {
                    bh->bytes = cb;
                    fr->copied++;
                }
                bh->cpu_ok = how;
                fr->nbuf++;
            }
        }
    }
    pm4_defer_reset(&g_crm->dq);
    if (!fr->copied) {   // R6b: a frame without buffers: the burst is not usable, abort it and let the IO thread re-arm
        CRW.st = 5;
        CRW.aborts++;
        return;
    }
    if (++CRW.fi >= CRW_FRAMES) { CRW.st = 3; CRW.wait_n = 0; }
}

// submit thread, the tier's harvest of canvas frame seq (c236tier.h, CV_CAMCAP): L2 luma of B, depth_near of B, F cur
void gv_camraw_harvest(uint32_t seq, const volatile uint8_t *l2, const volatile uint16_t *zb, const volatile float *fc)
{
    if (!g_camraw) return;
    float pan = -1.f;
    if (fc) {   // mean |F| over every 8th block (1020 of 8160)
        double s = 0; uint32_t n = 0;
        for (uint32_t i = 0; i < CRW_FW * CRW_FH; i += 8u) {
            float x = fc[i * 2u], y = fc[i * 2u + 1u];
            if (x == x && y == y) { s += __builtin_sqrt((double)(x * x + y * y)); n++; }
        }
        pan = n ? (float)(s / n) : -1.f;
        CRW.pan_last = pan;
        int live = l2 && zb && fc;   // R6b: arm only while luma, depth and F all come
        if (live) CRW.live_run++; else CRW.live_run = 0;
        if (pan >= CRW.pan_thr) { CRW.pan_run++; CRW.still_run = 0; }
        else if (pan >= 0.f && pan < 1.0f) { CRW.still_run++; CRW.pan_run = 0; }
        else { CRW.pan_run = 0; CRW.still_run = 0; }
    }
    if (!g_crm || (CRW.st != 2 && CRW.st != 3)) return;
    // R11 (review 10): the copy holds g_lock; the IO thread leaves st 3 and unmaps only under it
    if (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) return;   // contended: this frame's data is skipped
    if (!g_crm || (CRW.st != 2 && CRW.st != 3)) { __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE); return; }
    for (uint32_t i = 0; i < CRW_FRAMES; i++) {
        crw_frame_t *fr = &g_crm->fr[i];
        if (!fr->fe || !fr->seq || fr->seq != seq || fr->seq_h) continue;
        fr->seq_h = seq;
        fr->pan_px = pan;
        if (l2) { memcpy(fr->luma, (const void *)l2, sizeof(fr->luma)); fr->have_luma = 1u; }
        if (zb) { memcpy(fr->depth, (const void *)zb, sizeof(fr->depth)); fr->have_depth = 1u; }
        if (fc) { memcpy(fr->fld, (const void *)fc, sizeof(fr->fld)); fr->have_f = 1u; }
    }
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
}

// IO thread: arm bursts, write finished ones, map / unmap the block
static void camraw_io_tick(uint64_t now)
{
    if (!g_camraw) return;
    if (!CRW.t0) CRW.t0 = now;
    if (CRW.st == 3) {   // wait for the last frame's harvest (one canvas build later), at most ~1 s of ticks
        crw_frame_t *last = g_crm ? &g_crm->fr[CRW_FRAMES - 1u] : NULL;
        if (!last || last->seq_h || !last->seq || ++CRW.wait_n > 300u) {
            while (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) {}   // R11: no harvest copy in flight
            CRW.st = 4;
            __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
            // R7: a burst whose tier data did not come for every frame (the tier stopped after arming: harvest seq 0) is
            // given back and re-armed instead of written
            for (uint32_t i = 0; last && i < CRW_FRAMES; i++)
                if (!g_crm->fr[i].have_luma || !g_crm->fr[i].have_depth || !g_crm->fr[i].have_f) { CRW.st = 5; CRW.aborts++; break; }
        }
        return;
    }
    if (CRW.st == 4 && g_crm) {
        crw_head_t *h = &g_crm->head;
        char path[80];
        snprintf(path, sizeof(path), GV_DIR "/camraw_%u.bin", h->burst);
        uint64_t t0 = sceKernelGetProcessTime();
        int fd = sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
        long wr = -1;
        if (fd >= 0) {
            wr = (long)sceKernelWrite(fd, h, sizeof(*h));
            if (wr == (long)sizeof(*h)) wr += (long)sceKernelWrite(fd, g_crm->fr, sizeof(g_crm->fr));
            sceKernelClose(fd);
        }
        uint32_t kept = 0, dropped = 0, lum = 0, dep = 0, fld = 0, uns = 0;
        for (uint32_t i = 0; i < CRW_FRAMES; i++) {
            const crw_frame_t *fr = &g_crm->fr[i];
            kept += fr->nbuf; dropped += fr->dropped; lum += fr->have_luma; dep += fr->have_depth; fld += fr->have_f;
            uns += fr->unresolved;
        }
        char t[340];
        snprintf(t, sizeof(t), "CAMRAW burst %u (%s): frames fe %u..%u gv %u..%u seq %u..%u, %ld bytes -> %s, buffers kept %u "
                 "dropped %u unresolved %u, luma %u depth %u F %u of %u, walk %u us (frame 0), write %.1f ms",
                 h->burst, h->trigger == 1u ? "pan" : "still", g_crm->fr[0].fe, g_crm->fr[CRW_FRAMES - 1u].fe,
                 g_crm->fr[0].gv_frame, g_crm->fr[CRW_FRAMES - 1u].gv_frame, g_crm->fr[0].seq,
                 g_crm->fr[CRW_FRAMES - 1u].seq, wr, path, kept, dropped, uns, lum, dep, fld, CRW_FRAMES,
                 g_crm->fr[0].walk_us, (double)(sceKernelGetProcessTime() - t0) / 1000.0);
        gvcam_say(t);
        CRW.t_last = now;
        CRW.st = 0;
        if (CRW.pan_done >= CRW_BURSTS_PAN && CRW.still_done) {   // all done: give the memory back
            camraw_mem_t *m = g_crm;
            while (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) {}
            g_crm = NULL;
            __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
            sceKernelMunmap(m, g_crm_sz);
            gvcam_say("CAMRAW all bursts written: block unmapped");
        }
        return;
    }
    if (CRW.st == 5) {   // R6b: aborted on the submit thread (a frame without buffers): give the burst back, re-arm later
        crw_head_t *h = g_crm ? &g_crm->head : NULL;
        if (h && h->trigger == 1u && CRW.pan_done) CRW.pan_done--;
        else if (h && h->trigger == 2u && CRW.still_done) CRW.still_done--;
        char t[160];
        snprintf(t, sizeof(t), "CAMRAW burst %u aborted at frame %u of %u (no buffer copied): re-armed later (aborts %u)",
                 h ? h->burst : 0u, CRW.fi, CRW_FRAMES, CRW.aborts);
        gvcam_say(t);
        CRW.st = 0;
        return;
    }
    if (CRW.st != 0 || CRW.nomem) return;
    if (__atomic_load_n(&CRW.live_run, __ATOMIC_ACQUIRE) < 3u) return;   // R6b: luma + depth + F live for 3 harvests
    if (CRW.pan_done >= CRW_BURSTS_PAN && CRW.still_done) return;
    if (CRW.t_last && now - CRW.t_last < CRW_GAP_US) return;
    int pan = CRW.pan_done < CRW_BURSTS_PAN && __atomic_load_n(&CRW.pan_run, __ATOMIC_ACQUIRE) >= 3u;
    int still = !CRW.still_done && (CRW.pan_done >= CRW_BURSTS_PAN || now - CRW.t0 >= CRW_STILL_AFTER_US) &&
                __atomic_load_n(&CRW.still_run, __ATOMIC_ACQUIRE) >= 3u;
    if (!pan && !still) return;
    if (!g_crm) {
        size_t sz = (sizeof(camraw_mem_t) + 0xFFFFu) & ~(size_t)0xFFFFu;
        camraw_mem_t *m = (camraw_mem_t *)gvp_map(sz, 2u << 20, "camraw burst");
        if (!m) { CRW.nomem = 1; gvcam_say("CAMRAW off: FlexibleMemory below the block + 2 MB"); return; }
        size_t fa = 0;
        ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa);
        char t[200];
        snprintf(t, sizeof(t), "CAMRAW block 0x%zx bytes FlexibleMemory mapped, 0x%zx left free", sz, fa);
        gvcam_say(t);
        g_crm_sz = sz;
        while (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) {}
        g_crm = m;
        __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
    }
    // the header: bindings of the last full scan (pm4_rank's top 16) + the gvcam pool, and what gvcam believes
    crw_head_t *h = &g_crm->head;
    memset(h, 0, sizeof(*h));
    memcpy(h->magic, "VCFGCRW1", 8);
    h->version = 1u; h->header_bytes = (uint32_t)sizeof(*h); h->frame_bytes = (uint32_t)sizeof(crw_frame_t);
    h->nframes = CRW_FRAMES; h->bufs_cap = CRW_BUFS; h->cb_cap = CRW_CB_BYTES;
    h->lw = CRW_LW; h->lh = CRW_LH; h->fw = CRW_FW; h->fh = CRW_FH; h->disp_w = g_dw; h->disp_h = g_dh;
    h->pan_thr = CRW.pan_thr;
    snprintf(h->title, sizeof(h->title), "%s", g_title);
    gvcam_zsnap_t zs;
    h->zrev = gvcam_depth_snap(&zs) ? (uint32_t)zs.zrev : 1u;
    uint32_t nb = 0;
    for (uint32_t i = 0; i < g_scan.ncam_cb && i < PM4_CAM_OUT_MAX && nb < CRW_BINDS; i++) {
        const pm4_cam_cb_t *sc = &g_scan.cam_cb[i];
        crw_bind_t *b = &h->bind[nb++];
        b->base = sc->base; b->bytes = sc->bytes; b->flags = sc->flags; b->zdraws = sc->zdraws; b->zd_total = sc->zd_total;
        b->cs_disps = sc->cs_disps; b->score = sc->score; b->tbl_dw = sc->tbl_dw; b->stage = sc->stage;
        b->ud_slot = sc->ud_slot; b->kind = (sc->flags & PM4_CAMF_SRT) ? CAM_KIND_SRT : CAM_KIND_VSHARP;
    }
    for (int k = 0; k < GVCAM_MAX_CAND && k < GCAM.ncand; k++) {
        const gvcam_cand_t *c = &GCAM.cand[k];
        crw_cand_t *o = &h->cand[h->ncand++];
        o->base = c->base; o->off_dw = c->off_dw; o->prev_dw = c->prev_dw; o->used = (uint8_t)c->used;
        o->vp_known = c->vp_known; o->dead = (uint8_t)c->dead; o->layout = c->layout; o->zmode = c->zmode;
        o->cam_rel = c->cam_rel; o->stage = c->stage; o->ud_slot = c->ud_slot; o->tbl_dw = c->tbl_dw; o->kind = c->kind;
        o->good = (uint8_t)(c->tr.good > 255u ? 255u : c->tr.good); o->fx = c->fx; o->fy = c->fy;
        o->last_near = c->last_near; o->flags = c->flags; o->checks = c->tr.checks;
        if (!c->used) continue;
        int dup = 0;   // pool bindings the scan list does not hold
        for (uint32_t i = 0; i < nb; i++)
            if (h->bind[i].stage == c->stage && h->bind[i].ud_slot == c->ud_slot && h->bind[i].tbl_dw == c->tbl_dw &&
                h->bind[i].kind == c->kind) dup = 1;
        if (!dup && nb < CRW_BINDS) {
            crw_bind_t *b = &h->bind[nb++];
            b->base = c->base; b->bytes = c->bytes; b->flags = c->flags; b->zdraws = c->zdraws; b->score = c->score;
            b->tbl_dw = c->tbl_dw; b->stage = c->stage; b->ud_slot = c->ud_slot; b->kind = c->kind; b->from_pool = 1u;
            b->pool_idx = (uint8_t)k;
        }
    }
    h->nbind = nb;
    if (!nb) { gvcam_say("CAMRAW trigger skipped: no bindings from a full scan yet"); CRW.t_last = now; return; }
    h->trigger = pan ? 1u : 2u;
    h->burst = CRW.pan_done + CRW.still_done + 1u;
    if (pan) CRW.pan_done++; else CRW.still_done++;
    memset(g_crm->fr, 0, sizeof(g_crm->fr));
    char t[200];
    snprintf(t, sizeof(t), "CAMRAW burst %u armed (%s, mean |F| %.1f px): %u bindings (%u of the scan), %u frames",
             h->burst, pan ? "pan" : "still", (double)CRW.pan_last, nb,
             g_scan.ncam_cb < PM4_CAM_OUT_MAX ? g_scan.ncam_cb : PM4_CAM_OUT_MAX, CRW_FRAMES);
    gvcam_say(t);
    __atomic_store_n(&CRW.st, 1, __ATOMIC_RELEASE);
}
