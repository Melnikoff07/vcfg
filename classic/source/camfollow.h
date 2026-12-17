// camfollow.h - camnet (cam_mv, CAMNET_OPUS.md): follow the trusted camera CB on every canvas frame.
// Included ONCE by gv.c right after gvcam.h (gvcam.h itself is unchanged: its search, 30/30 trust and memory release
// stay as they are). /data/bb_probe/cam_mv (read at plugin load, only with cam_cb armed): after gvcam trusts a camera
// CB (30/30), each canvas frame T resolves that binding's live address on the command buffers of T (the same watch walk
// as the gvcam probes, <= CF_WALK_US on the submit thread) and copies the 64 B of its ViewProj (+ the 64 B of an
// in-buffer previous ViewProj) from cached WB_ONION memory; camcb.c cam_mv_table turns M_{T-1}, M_T into the xcam8 table.
// The canvas asks at its build of frame T (before gv_frame_end(T)): the game wrote M_T before it submitted the frame.
// GPU-written / compute / WC_GARLIC CBs (no CPU copy) are not followed. Own memory: one 64 KB FlexibleMemory block
// (walk state + this frame's command buffer list), mapped at the first use with the 16 MB margin (R2).
// Without the flag nothing here runs: g_cammv == 0 and every hook returns at once (0 memory, 0 work, 0 logs).
// Pure 7-bit ASCII. License: MIT / project own code.

#ifndef CF_MAP_MARGIN
#define CF_MAP_MARGIN() (16u << 20)   // gv.c: 2 MB under the dev switch camcap
#endif
#define CF_WALK_US 2000u
// camcap R3 (gv.c): the dev switch follows the best candidate before 30/30 too, for the self-check ("untrusted")
// camcap R5 (gv.c): PM4_CAMF_CS = the buffer is ALSO bound in a compute dispatch, not that a CS writes it
#ifndef CF_GPU_ONLY
#define CF_GPU_ONLY(flags, stage, prefer) (((flags) & PM4_CAMF_CS) || (stage) == CAM_STAGE_CS || (prefer))
#endif
// camcap R6b (gv.c): the memory a CPU copy of the camera CB needs (default: CPU-readable AND WB_ONION). CUSA08519's
// view buffer is DirectMemory of another memory type (not WB_ONION, still CPU-readable): every copy was refused
#ifndef CF_CPU_NEED
#define CF_CPU_NEED (PROT_CPU_READ | MEM_WB_ONION)
#endif
// CAMPROD R9 (gv.c): the follow also runs for camvec on the normal path (no canvas use)
#ifndef CF_RUN
#define CF_RUN() (g_cammv)
#endif
// CAMTRUST R10b (gv.c): which of several matching watch entries the follow reads (higher = first; default: the
// first match, as before), what a walk found for it, the walk's budget
#ifndef CF_FOLLOW_RANK
#define CF_FOLLOW_RANK(c) 1
#endif
#ifndef CF_FOLLOW_NOTE
#define CF_FOLLOW_NOTE(c, found) do { } while (0)
#endif
#ifndef CF_WALK_BUDGET
#define CF_WALK_BUDGET() CF_WALK_US
#endif
#ifndef CF_FOLLOW_ARMED
#define CF_FOLLOW_ARMED() (GCAM.trusted_any)
#endif
#ifndef CF_FOLLOW_CAND
#define CF_FOLLOW_CAND(c) ((c)->tr.trusted)
#endif

typedef struct {
    pm4_frame_t pf;
    pm4_defer_t dq;
} camfol_mem_t;

static camfol_mem_t *g_cfm = NULL;
static size_t g_cfm_sz = 0;
static int g_cammv_read = 0;
static struct {
    uint32_t seq, frames, used, walks, walk_us_sum, walk_us_max, notfound, nocopy, cuts, camrel, bad, noprev, busy;
    uint32_t timeouts;               // R10b: walks that hit their budget (PM4_ABORT_TIME)
    int      ok, dead, said_dead, said_on;
    cam_vp_t vp;                     // the current matrix of the last capture (canvas frame seq)
    uint64_t t_log;
    uint64_t va_ovr;                 // CAMNET-b Z1: the CB of a static-address binding moved (re-resolved by the walk)
    uint32_t rewalk, moved;
    uint32_t same_n;                 // F1: captures in a row with the current matrix bytes unchanged
    uint32_t last_words[16];
    uint64_t last_va;                // camcap R7: the address the last copy read (the cheap path learns the pair)
    uint32_t last_od;
    uint8_t  last_layout;
    uint32_t ud_reg;                 // camcap R12b: the SH register of the binding's V# word 0 (inline V# only, else 0)
} CF;

// plugin load (after gv_probe_load / gv_cam_load): the flag, once
void gv_cam_mv_load(void)
{
    if (g_cammv_read) return;
    g_cammv_read = 1;
    if (!g_camcb || g_scan_only) return;
    int fd = sceKernelOpen(GV_DIR "/cam_mv", 0, 0);
    if (fd < 0) return;   // no file: cam_mv off, nothing below runs
    char b[256];
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    g_cammv = cam_mv_flag_decide(b, g_title, gvcam_same_title);
    if (g_cammv)
        klog("[bb_probe] cam_mv: title %s camera-derived motion for the canvas armed (counts after the canvas check)\n",
             g_title);
    if (g_cammv && !g_zfg) {   // CAMLIVE: the depth target for xcam8 without depth_fg (depth_mbs stays off)
        g_zfg = 1;
        g_zfg_cam = 1;
        klog("[bb_probe] cam_mv: title %s not in depth_fg / mv_fg: the depth target is read for cam_mv only "
             "(depth_mbs off)\n", g_title);
    }
}

static void camfol_die(const char *why)
{
    CF.dead = 1;
    // CAMNET-b Z3: a dead follow gives no camera frames: the camera must stop counting for LOCKED now
    if (__atomic_exchange_n(&g_cammv_conf, 0, __ATOMIC_ACQ_REL))
        lg("GVCAM cam_mv: follow off, the camera no longer counts for LOCKED\n");
    if (!CF.said_dead) {
        CF.said_dead = 1;
        char t[200];
        snprintf(t, sizeof(t), "GVCAM cam_mv follow off: %s (the canvas keeps its own flow)", why);
        gvcam_say(t);
    }
}

// the follow runs: armed, the camera trusted by gvcam, not dead
static int camfol_on(void)
{
    return CF_RUN() && g_camcb && !g_scan_only && CF_FOLLOW_ARMED() && !CF.dead;
}

// submit thread, g_lock held by the caller: keep this call's command buffers for the walk at the canvas build
static void camfol_defer_locked(uint32_t count, void *dcb[], uint32_t *dcbSz)
{
    if (!g_cfm || !camfol_on() || !count || !dcb || !dcbSz) return;   // camfol_on() includes CF_RUN()
    // CAMNET-b Z2: frames that end without gv_frame_end (FG skipped) must not pile up old command buffers: a full
    // list starts over with this call (the newest submits are the ones the next canvas frame needs)
    if (g_cfm->dq.n + count > PM4_DEFER_MAX) pm4_defer_reset(&g_cfm->dq);
    pm4_defer_call(&g_cfm->dq, count, dcb, dcbSz);
}

// submit thread, LOCKED search (gv_rewrite returns before its own work): the same with the lock taken here
static void camfol_defer(uint32_t count, void *dcb[], uint32_t *dcbSz)
{
    if (!g_cfm || !camfol_on()) return;
    if (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) return;
    camfol_defer_locked(count, dcb, dcbSz);
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
}

// submit thread, gv_frame_end: this frame's list is spent
static void camfol_frame_end(void)
{
    if (!CF_RUN() || !g_cfm) return;
    if (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) return;
    pm4_defer_reset(&g_cfm->dq);
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
}

// IO thread: map the block once the camera is trusted (no submit-thread syscalls)
static void camfol_io_tick(uint64_t now)
{
    if (!CF_RUN()) return;
    if (!g_cfm && camfol_on()) {
        size_t sz = (sizeof(camfol_mem_t) + 0xFFFFu) & ~(size_t)0xFFFFu;
        camfol_mem_t *m = (camfol_mem_t *)gvp_map(sz, CF_MAP_MARGIN(), "cam_mv follow");
        if (!m) { camfol_die("FlexibleMemory below the 16 MB margin"); return; }
        while (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) {}
        g_cfm_sz = sz;
        g_cfm = m;
        __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
        char t[160];
        snprintf(t, sizeof(t), "GVCAM cam_mv follow on: 0x%zx WB_ONION %s, walk <= %u us per canvas frame", sz,
                 GVCAM_MEM_KIND(m), CF_WALK_US);
        gvcam_say(t);
    }
    if (CF.frames && now - CF.t_log >= 10000000ull) {
        CF.t_log = now;
        char t[300];
        snprintf(t, sizeof(t), "GVCAM cam_mv follow: frames %u used %u | walks %u (%u us avg, %u max) not found %u, "
                 "no copy %u, no prev %u, cuts %u, camrel %u, bad %u, busy %u, CB moved %u | canvas confirmed %d",
                 CF.frames, CF.used, CF.walks, CF.walks ? CF.walk_us_sum / CF.walks : 0u, CF.walk_us_max, CF.notfound,
                 CF.nocopy, CF.noprev, CF.cuts, CF.camrel, CF.bad, CF.busy, CF.moved,
                 __atomic_load_n(&g_cammv_conf, __ATOMIC_ACQUIRE));
        gvcam_say(t);
    }
}

// submit thread (canvas build of frame seq): 1 + the xcam8 table h[16] when the trusted camera gives M_T and M_{T-1}
int gv_cam_mv_capture(uint32_t seq, float h[16])
{
    if (!g_cfm || !camfol_on()) return 0;
    if (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) { CF.busy++; return 0; }
    gvcam_plan_t pl;
    gvcam_plan_read(&pl);
    int w = -1, ci = -1, w_gpu = -1, w_rank = -1;
    for (int k = 0; k < pl.nwatch && k < PM4_MAX_CAM_WATCH; k++) {
        int c = pl.watch_idx[k];
        // the trusted candidate: tr.trusted / layout are set once on the IO thread and never change after 30/30
        if (c >= 0 && c < GVCAM_MAX_CAND && CF_FOLLOW_CAND(&GCAM.cand[c]) && pl.vp_known[k]) {
            if (CF_GPU_ONLY(pl.flags[k], pl.watch[k].stage, pl.prefer_gpu[k])) {
                if (w_gpu < 0) w_gpu = k;
                continue;
            }
            int r = CF_FOLLOW_RANK(&GCAM.cand[c]);   // R10b: default 1 = the first match, as before
            if (r > w_rank) { w_rank = r; w = k; ci = c; }
        }
    }
    if (w < 0 && w_gpu >= 0) {
        __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
        camfol_die("the camera CB is GPU-written / compute / not CPU-readable");
        return 0;
    }
    if (w < 0) { __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE); CF.notfound++; return 0; }
    uint64_t va = CF.va_ovr ? CF.va_ovr : pl.base[w];
    uint32_t bytes = pl.bytes[w];
    uint8_t nalt = 0;
    uint64_t alt_va[PM4_CAM_ALT_MAX];
    uint32_t alt_bytes[PM4_CAM_ALT_MAX];
    // CAMNET-b Z1: a static-address binding (need_watch 0 after 3 equal addresses) is re-resolved every 30 captures
    // (and every capture once it moved): a level change / reallocation must not leave us on a stale, frozen matrix
    int walk = pl.need_watch || CF.va_ovr || (++CF.rewalk % 30u) == 0u;
    if (walk && !pl.need_watch && !g_cfm->dq.n) walk = 0;
    if (walk) {
        if (!g_cfm->dq.n) { __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE); CF.notfound++; return 0; }
        gvcam_zsnap_t zs;
        gvcam_depth_snap(&zs);
        pm4_frame_t *pf = &g_cfm->pf;
        memset(pf, 0, sizeof(*pf));
        pf->readable = pm4_readable;
        pf->readable_fresh = pm4_readable_fresh;   // crash3: uncached check before a table read
        pf->region_end = pm4_region_end;           // crashfix: table reads clamped to their VM region
        pf->clock = pm4_clock;
        pf->mode = PM4_TRACK;
        pf->watch_only = 1u;
        pf->budget_us = CF_WALK_BUDGET();
        pf->budget_fine = 1u;
        pf->max_dwords = 8u << 20;
        gvcam_trk_pick(zs.ok, &zs.zd, zs.zord, pl.camz_ok, &pl.camz_desc, pl.camz_ord, &pf->trk_on, &pf->trk_desc,
                       &pf->trk_ordinal);
        pf->ncam_watch = 1u;
        pf->cam_watch[0] = pl.watch[w];
        pm4_frame_begin(pf);
        pm4_defer_walk(pf, &g_cfm->dq);
        CF.walks++;
        CF.walk_us_sum += pf->us;
        if (pf->us > CF.walk_us_max) CF.walk_us_max = pf->us;
        if (pf->abort == PM4_ABORT_TIME) CF.timeouts++;
        CF_FOLLOW_NOTE(&GCAM.cand[ci], pf->cam_watch[0].found ? 1 : 0);
        if (!pf->cam_watch[0].found) { __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE); CF.notfound++; CF.ok = 0; return 0; }
        va = pf->cam_watch[0].resolved_base;
        bytes = pf->cam_watch[0].resolved_bytes;
        nalt = pf->cam_watch[0].nalt;
        if (nalt > PM4_CAM_ALT_MAX) nalt = PM4_CAM_ALT_MAX;
        for (uint8_t a = 0; a < nalt; a++) { alt_va[a] = pf->cam_watch[0].alt_base[a]; alt_bytes[a] = pf->cam_watch[0].alt_bytes[a]; }
        if (!pl.need_watch && va != pl.base[w] && va != CF.va_ovr) { CF.va_ovr = va; CF.moved++; }
        pm4_defer_reset(&g_cfm->dq);   // this frame's list is spent (CAMNET-b Z2)
    }
    {   // camcap R12b: where the frame's command stream writes this binding (an inline V# in user data only)
        const pm4_cam_watch_t *ww = &pl.watch[w];
        CF.ud_reg = (ww->kind == 0u && ww->tbl_dw == 0xFFFFu && ww->ud_slot + 4u <= 16u && ww->stage <= 2u)
                    ? (ww->stage == 0u ? SH_USER_DATA_VS_0 : ww->stage == 1u ? SH_USER_DATA_PS_0 : SH_COMPUTE_USER_DATA_0) +
                      (uint32_t)ww->ud_slot : 0u;
    }
    uint32_t od = pl.off_dw[w];
    int32_t pd = pl.prev_dw[w];
    uint32_t ndw = ((bytes + 3u) & ~3u) / 4u;
    if (ndw > 1024u) ndw = 1024u;
    uint8_t layout = pl.layout[w];   // CAMSPLIT-b S2: from the published plan
    int srt_full = (pl.watch[w].kind == CAM_KIND_SRT || ((pl.flags[w] & PM4_CAMF_RING) && ndw <= 512u)) &&
                   !(layout & CAM_LAYOUT_SPLIT) && pd < 0 && ndw >= 16u;
    int pair = pd >= 0 && (uint32_t)pd != od && (uint32_t)pd + 16u <= ndw && (uint32_t)pd + 16u <= 1024u;
    float cfx = GCAM.cand[ci].fx, cfy = GCAM.cand[ci].fy;
    uint8_t czm = GCAM.cand[ci].zmode;
    uint32_t words[1024];
    int ok = va >= 0x100000ull && va < (1ull << 47) && !(va & 3ull);
    if (ok && srt_full) {
        ok = mem_ok((uintptr_t)va, (size_t)ndw * 4u, CF_CPU_NEED);
        if (ok) {
            ok = vcfg_probe_copy(words, (const void *)(uintptr_t)va, (size_t)ndw * 4u);
        }
        if (ok) {
            if (nalt > 0u && cfx > 0.f) {
                uint32_t tod = od; uint8_t tlay = layout; cam_vp_t tvp;
                int want_w = !GCAM.cand[ci].cam_rel;
                int best_q = 0;
                if (cam_refind_at(words, ndw, cfx, cfy, czm, &tod, &tlay))
                    best_q = (!want_w || (cam_extract_vp_at(words, ndw, tod, tlay, &tvp) && !tvp.cam_rel)) ? 2 : 1;
                for (uint8_t a = 0; best_q < 2 && a < nalt; a++) {
                    uint32_t andw = ((alt_bytes[a] + 3u) & ~3u) / 4u;
                    if (andw > 1024u) andw = 1024u;
                    if (alt_va[a] < 0x100000ull || alt_va[a] >= (1ull << 47) || (alt_va[a] & 3ull) || andw < 16u) continue;
                    if (!mem_ok((uintptr_t)alt_va[a], (size_t)andw * 4u, CF_CPU_NEED)) continue;
                    // game memory: probe-copy into the static scratch (g_lock held here, single user), run on the copy
                    static uint32_t s_cf_alt[1024];
                    if (!vcfg_probe_copy(s_cf_alt, (const void *)(uintptr_t)alt_va[a], (size_t)andw * 4u)) continue;
                    const uint32_t *aw = s_cf_alt;
                    if (cam_refind_at(aw, andw, cfx, cfy, czm, &tod, &tlay)) {
                        int qa = (!want_w || (cam_extract_vp_at(aw, andw, tod, tlay, &tvp) && !tvp.cam_rel)) ? 2 : 1;
                        if (qa > best_q) {
                            memcpy(words, aw, (size_t)andw * 4u);
                            ndw = andw;
                            best_q = qa;
                        }
                    }
                }
            }
        }
    } else if (ok) {
        ok = od + 16u <= ndw && od + 16u <= 1024u &&
             mem_ok((uintptr_t)(va + (uint64_t)od * 4ull), 64u, CF_CPU_NEED) &&
             (!pair || mem_ok((uintptr_t)(va + (uint64_t)(uint32_t)pd * 4ull), 64u, PROT_CPU_READ | MEM_WB_ONION));
        if (ok) {
            ok = vcfg_probe_copy(words + od, (const void *)(uintptr_t)(va + (uint64_t)od * 4ull), 64u);
            if (ok && pair) ok = vcfg_probe_copy(words + pd, (const void *)(uintptr_t)(va + (uint64_t)(uint32_t)pd * 4ull), 64u);
        }
    }
    if (ok && (layout & CAM_LAYOUT_SPLIT)) {   // camsplit: the World block of the per-object buffer too
        int64_t wd = (int64_t)od + 4 * (int64_t)CAM_SPLIT_K(layout);
        ok = wd >= 0 && (uint64_t)wd + 16u <= ndw && (uint64_t)wd + 16u <= 1024u &&
             mem_ok((uintptr_t)(va + (uint64_t)wd * 4ull), 64u, CF_CPU_NEED);
        if (ok) ok = vcfg_probe_copy(words + wd, (const void *)(uintptr_t)(va + (uint64_t)wd * 4ull), 64u);
    }
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
    if (!ok) { CF.nocopy++; CF.ok = 0; return 0; }
    CF.last_va = va; CF.last_od = od; CF.last_layout = layout;   // camcap R7
    CF.frames++;
    cam_vp_t cur, prev;
    int cur_ok = od + 16u <= (srt_full ? ndw : 1024u) && cam_extract_vp_at(words, srt_full ? ndw : 1024u, od, layout, &cur);
    if (cur_ok && srt_full && cfx > 0.f &&
        (cur.zmode != czm || cur.cam_rel || cur.fx < 0.98 * cfx || cur.fx > 1.02 * cfx ||
         cur.fy < 0.98 * cfy || cur.fy > 1.02 * cfy))
        cur_ok = 0;
    if (!cur_ok && srt_full && cfx > 0.f && cam_refind_at(words, ndw, cfx, cfy, czm, &od, &layout))
        cur_ok = cam_extract_vp_at(words, ndw, od, layout, &cur);
    if (!cur_ok) { CF.bad++; CF.ok = 0; return 0; }
    if (!memcmp(CF.last_words, words + od, 64u)) { if (CF.same_n < 1000000u) CF.same_n++; }
    else { CF.same_n = 0; memcpy(CF.last_words, words + od, 64u); }
    int have_prev = 0;
    if (pair) have_prev = cam_extract_vp_at(words, 1024u, (uint32_t)pd, layout, &prev);
    else if (CF.ok && CF.seq + 1u == seq) { prev = CF.vp; have_prev = 1; }
    CF.vp = cur; CF.seq = seq; CF.ok = 1;
    if (!have_prev) { CF.noprev++; return 0; }
    int st = cam_mv_table(&prev, &cur, h, NULL);
    if (st == CAM_MV_CUT) { CF.cuts++; return 0; }
    if (st == CAM_MV_CAMREL) {
        if (++CF.camrel >= 30u) camfol_die("camera-relative ViewProj (no world position in the matrix)");
        return 0;
    }
    if (st != CAM_MV_OK) { CF.bad++; return 0; }
    CF.used++;
    return 1;
}
