// camcap.h - dev switch /data/bb_probe/camcap (CAMCAP_REPORT.md): exercise the game-camera capture on a title that
// HAS game vectors (CUSA08519), as if it had none. Included ONCE by gv.c right after camfollow.h.
// Read once at plugin load (gv_camcap_load, after gv_cam_mv_load and gv_egomo_load) and only in a dev build
// (VCFG_DEV_REMOTE): needs cam_cb armed for the title. Armed:
//  - no game vectors: g_mvfg = 0 (mvfg_pick / the gvcache seed never run, gv_mvfg_target returns 0) -> the canvas builds
//    the frames like on a title without vectors (the 2.36 tier); egomo, if its file armed it, is turned off;
//  - the camera search keeps its scans: g_zfg_cam (2.5 s scans until a game scan offered camera CBs), the depth target
//    for the camera's probes / ZCAM; the FlexibleMemory margin of the capture's blocks is 2 MB instead of 16 MB
//    (CUSA08519 has 11 MB free in gameplay: 'cam_cb cpu: FlexibleMemory free 0xb00000 < 0xc0000 + 0x1000000');
//  - the follow (camfollow.h) runs after 30/30 like with cam_mv (g_cammv = 1), but the canvas never reads the camera:
//    gv_cam_mv_on() is 0, so no xcam8, no camera frames; the follow is driven from gv_frame_end (camcap_frame_end);
//  - the self-check (gv_camcap_check, the 2.36 tier's ZCAM harvest every 20 s, /data/bb_probe/zcam '1'): the matrices
//    against the tier's block field F on its strong blocks. Two passing checks on a moving camera (and no more fails
//    than half the passes) stand in for the canvas check of cam_mv (gv_cam_mv_confirm): only then the camera counts for
//    SEARCH -> LOCKED (cam_confirmed_holding), and the scanners stop; the follow goes on while LOCKED.
//  - one 'CAMCAP' line per 20 s (IO thread): state, the trusted candidate, hfov, the follow counters, the last check.
// Without the file (or in a public build) nothing here runs: g_camcap == 0, every hook returns at once.
// Pure 7-bit ASCII. License: MIT / project own code.

#define CAMCAP_LOG_US   20000000ull
// the vote of a check (64 far samples, still below 1 px, pass <= 2 px with >= half within 2 px): camcb.c cam_cap_vote

static int g_camcap_read = 0;
// R5: the followed matrices of the last 8 frames (submit thread writes at gv_frame_end, IO thread reads): frame = R.frames
#define CAMCAP_RING 8u
static struct { volatile uint32_t frame; int ci; cam_vp_t vp; } CR[CAMCAP_RING];
static uint32_t g_cc_stuck_n = 0;
static struct {
    uint32_t seq;                    // gv_frame_end count (+ flips without it): the follow's frame numbering
    uint32_t frames, caps, pairs;    // camcap_frame_end calls with the follow on, matrices captured, pairs (T-1, T)
    int      have[2];                // the last two pairs, [0] = the newest
    cam_vp_t prev[2], cur[2];
    uint32_t at[2];
    uint64_t t_log;
    volatile uint32_t ver;           // seqlock of the check result (submit thread writes, IO thread reads)
    cam_cap_check_t ck, ck1;         // the newest pair / the pair one frame older (timing: is the newest really T-1, T)
    int      ck_have, ck1_have, zrev;
    uint32_t ck_n, pass_n, fail_n, still_n;
    int      ck_trusted;             // R3: the check ran on a trusted camera (else 'untrusted')
    int      ck_new;                 // R7: the 20 s line printed: the next check opens a new window
    double   ck_near, ck_fx;         // R3: the target near used (0 = the matrix's own) and the matrix's fx
    uint64_t ck_t;
    cam_wd_t wd;                     // CAMPROD R9: the watchdog of the followed camera (camrun only)
    volatile int wd_said;            // 1 = tripped, the IO thread logs it once (2)
} CC;

// CAMPROD R9 (dev build): /data/bb_probe/camvec at load, camcap absent: follow the TRUSTED camera on the normal path
// for camvec. Nothing of camcap's bundle: the vectors, egomo, the margins, the LOCK rule and the canvas stay as they are.
// R11: the camvec block (CAM1 / CAM3 + cv8 / me3c / me1c / me3r code, c236tier.h CV_C236_CVB_*): never inside the tier's
// work, which ORDSEL rewrites (review 2: FMP[1] covered A3 + 0xD0000..)
static void *g_camvec_blk = NULL;
void *gv_camvec_block(void) { return g_camvec_blk; }
static void camvec_block_alloc(void)
{
    if (g_camvec_blk || !g_gv_dm_only) return;
    g_camvec_blk = g_gv_dm_only(GV_CAMVEC_BLOCK_BYTES, 0x10000u, 3 /*WC_GARLIC*/);
    if (!g_camvec_blk) g_camvec_blk = g_gv_dm_only(GV_CAMVEC_BLOCK_BYTES, 0x10000u, 0 /*WB_ONION*/);
    klog("[bb_probe] camvec block: 0x%x DirectMemory %s\n", GV_CAMVEC_BLOCK_BYTES, g_camvec_blk ? "mapped" : "refused: camvec off");
}
// the harvest -> IO thread mailbox of the pixel vote (one pair in flight). CAMPUB: in DirectMemory (camprod_prealloc), not
// 390 KB of .bss in every build; NULL until the camera path is set up (camtrust_io / gv_camtrust_harvest return then)
typedef struct {
    volatile int full;
    uint32_t gen, seq;
    float    cam[CAM_PV_W * CAM_PV_H * 2], f[CAM_PV_W * CAM_PV_H * 2];
    uint8_t  l2[480 * 270], l2p[480 * 270];   // R11b: + L2 of A (the confident-evidence test)
    int      witness;                 // R11b: the pair was a witness frame (trusted), else searching
} camtrust_mb_t;
static camtrust_mb_t *volatile g_ctm = NULL;
// R11: CAMPROD's blocks at plugin load (main.c: the same thread and moment as alloc_gv_dm's gv buffers). CAMPUB: called
// once the camera path is chosen for the title (campub_io_tick, IO thread under main.c's io gate), or by the dev
// camprod_load at load as before; + the vote's mailbox (the 4th block)
static void camprod_prealloc(void)
{
    camvec_block_alloc();
    if (!g_gv_dm_only) return;
    size_t sz[4] = { (sizeof(gvcam_cpu_t) + 0xFFFFu) & ~(size_t)0xFFFFu, (sizeof(gvcam_gpu_t) + 0xFFFFu) & ~(size_t)0xFFFFu,
                     (sizeof(camfol_mem_t) + 0xFFFFu) & ~(size_t)0xFFFFu, (sizeof(camtrust_mb_t) + 0xFFFFu) & ~(size_t)0xFFFFu };
    uint32_t got = 0;
    for (int i = 0; i < 4 && i < GVDM_N; i++) {
        if (i == 3 && g_ctm) continue;
        void *p = g_gv_dm_only(sz[i], 0x10000u, 0 /*WB_ONION*/);
        if (!p) continue;
        got++;
        if (i == 3) { memset(p, 0, sizeof(camtrust_mb_t)); __atomic_store_n(&g_ctm, (camtrust_mb_t *)p, __ATOMIC_RELEASE); continue; }
        g_gvdm[i].p = p; g_gvdm[i].sz = sz[i]; g_gvdm[i].busy = 0; g_gvdm_maps++;
    }
    klog("[bb_probe] camprod: %u of 4 DirectMemory blocks preallocated (cpu 0x%zx, gpu 0x%zx, follow 0x%zx: used only "
         "when FlexibleMemory is below need + 16 MB; the vote's mailbox 0x%zx %s)\n", got, sz[0], sz[1], sz[2], sz[3],
         g_ctm ? "mapped" : "refused");
}
static void camprod_load(void)
{
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    if (g_camcap || !g_camcb || g_scan_only) return;
    int fd = sceKernelOpen(GV_DIR "/camvec", 0, 0);
    if (fd < 0) return;   // no camvec file at load: CAMPROD off, nothing runs (0 memory, 0 work, 0 logs)
    char b[16] = {0};
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    const char *q = b;
    while (*q == ' ' || *q == '\t') q++;
    if (*q != '1' && *q != '2' && *q != '3' && *q != '5') return;
    if (g_cammv) {   // the canvas reads cam_mv's follow: one consumer only
        klog("[bb_probe] camprod (dev): camvec file present but cam_mv is armed: off (cam_mv owns the follow)\n");
        return;
    }
    g_camrun = 1;
    camprod_prealloc();   // R11: the DirectMemory blocks of the capture, the follow and camvec, now (no mid-game allocation)
    if (!g_zfg) { g_zfg = 1; g_zfg_cam = 1; }   // CAMLIVE as cam_mv: the depth target for cv8 / ZCAM (depth_mbs off)
    klog("[bb_probe] camprod (dev): title %s: camvec on the normal path - the trusted (30/30) camera is followed only in "
         "the no-vector state (no vector search, or it gave up), never read by the canvas; R10: trusted after %u passing "
         "moving pixel votes (cv8 of the candidate pair vs the tier's F, no ZCAM), next candidate after %u fails, watchdog %u "
         "of %u failed -> follow + camvec off\n", g_title, CAM_TS_K, CAM_TS_M, CAM_WD_FAIL, CAM_WD_WIN);
#endif
}

// ---- CAMPUB: the camera path in every build, for a title without game vectors --------------------------------------
// main.c decides at plugin load (gv_campub_set: the camvec file through late60's parser, the camvec-<CUSA>.strike, the
// DirectMemory allocator and two callbacks); nothing is mapped, armed or read here until campub_io_tick finds the title in
// the no-vector state with FG live on the canvas (base PS4 1920x1080 SDR unless forced). Then, once, under main.c's io
// gate: the strike is written (main.c arm), the DirectMemory blocks of the capture / follow / vote and camvec's block are
// mapped (camprod_prealloc), the depth target armed if no search did it (g_zfg), and only then g_camrun = 1. Before that
// g_camrun stays 0, so every CAMPROD gate (GVCAM_RULES, CF_RUN, gv_camvec_allowed, gvcam_map_block ...) is exactly the
// build without the camera path - a title WITH vectors never gets past gvcam_no_vectors() and keeps it so.
static struct {
    int decided, struck, chosen, refused;
    void *(*dm)(size_t, size_t, int);
    int (*scope)(int forced);
    int (*arm)(void);
    void (*drop)(void);
    volatile int lost_said;
} CP;
uint32_t gv_camvec_mode(const char *b) { return cam_vec_mode(b); }
void gv_campub_set(int decided, int struck, void *(*dm)(size_t, size_t, int), int (*scope)(int forced), int (*arm)(void),
                   void (*drop)(void))
{
    CP.decided = decided; CP.struck = struck; CP.dm = dm; CP.scope = scope; CP.arm = arm; CP.drop = drop;
    if (struck)
        klog("[bb_probe] camvec: camera path OFF for %s - /data/bb_probe/camvec-%s.strike exists (count 2: the camera set-up "
             "of two sessions in a row did not reach 600 good FG frames - a crash, or a quit both times); delete that file or "
             "update the plugin to try again\n", g_title, g_title);
    else if (decided == CAM_PUB_OFF)
        klog("[bb_probe] camvec: camera path off for %s (/data/bb_probe/camvec: '0', or a CUSA list without the title)\n",
             g_title);
    else
        klog("[bb_probe] camvec: camera path %s for %s - only once the title has no usable game vectors%s; '0' in "
             "/data/bb_probe/camvec switches it off\n", decided == CAM_PUB_FORCED ? "forced" : "on by default", g_title,
             decided == CAM_PUB_FORCED ? "" : " and FG runs on the canvas of a base PS4 at 1920x1080 SDR");
}
// IO thread (gv io tick, main.c holds g_io_gate): the one-time set-up of the camera path
static void campub_io_tick(void)
{
    if (CP.chosen || CP.refused) return;
    int owned = g_camrun || g_camcap || g_cammv;
    if (!cam_pub_choose(CP.decided, CP.struck, owned, g_camcb, g_scan_only, gvcam_no_vectors(), 1)) return;
    if (!CP.scope || !CP.scope(CP.decided == CAM_PUB_FORCED)) return;   // FG not live on the canvas (yet), or out of scope
    char t[300];
    if (!CP.dm || !CP.arm || !CP.arm()) {
        CP.refused = 1;
        snprintf(t, sizeof(t), "CAMPUB: camera path not started for %s: the crash guard /data/bb_probe/camvec-%s.strike could "
                 "not be written (the 2.36 tier as before)", g_title, g_title);
        gvcam_say(t);
        return;
    }
    g_gv_dm_only = CP.dm;
    camprod_prealloc();
    if (!g_camvec_blk || !__atomic_load_n(&g_ctm, __ATOMIC_ACQUIRE)) {
        CP.refused = 1;
        if (CP.drop) CP.drop();   // nothing runs: no crash to guard against
        snprintf(t, sizeof(t), "CAMPUB: camera path not started for %s: DirectMemory refused (camvec block %s, vote mailbox %s; "
                 ">= 256 MB must stay free): the 2.36 tier as before", g_title, g_camvec_blk ? "ok" : "refused",
                 g_ctm ? "ok" : "refused");
        gvcam_say(t);
        return;
    }
    if (!g_zfg) { g_zfg = 1; g_zfg_cam = 1; }   // the depth target for cv8 (as camprod_load: depth_mbs off)
    CP.chosen = 1;
    __atomic_store_n(&g_camrun, 1, __ATOMIC_RELEASE);
    snprintf(t, sizeof(t), "CAMPUB: camera path on for %s (%s): no usable game vectors - the pixel vote picks the camera "
             "buffer (trusted after %u passing moving pairs), only proven pairs reach the 2.36 tier; crash guard "
             "/data/bb_probe/camvec-%s.strike until 600 good FG frames", g_title,
             CP.decided == CAM_PUB_FORCED ? "forced by /data/bb_probe/camvec" : "default", CAM_TS_K, g_title);
    gvcam_say(t);
}
// the trusted camera was dropped for the session (camtrust_io, CAM_TS_EV_DROPPED): one line, at most one notice
static void campub_lost(void)
{
    if (__atomic_exchange_n(&CP.lost_said, 1, __ATOMIC_ACQ_REL)) return;
    gvcam_say("CAMPUB: camera motion off for this session (the camera failed the pixel vote 3 times): the 2.36 tier as "
              "for any title without game vectors");
    vn_event(VN_CAM_LOST, 0, 0);
}

void gv_camcap_load(void)
{
    if (g_camcap_read) return;
    g_camcap_read = 1;
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    if (!g_camcb || g_scan_only) return;
    int fd = sceKernelOpen(GV_DIR "/camcap", 0, 0);
    if (fd < 0) { camprod_load(); return; }   // no file: camcap off (CAMPROD may arm)
    char b[256];
    long n = (long)sceKernelRead(fd, b, sizeof(b) - 1u);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    b[n] = 0;
    if (!cam_cap_flag_decide(b, g_title, gvcam_same_title)) { camprod_load(); return; }
    g_camcap = 1;
    camvec_block_alloc();   // R11: camvec's block (the dev bundle may run camvec too)
    for (const char *q = b; *q; q++)   // token r2: the round-2 behaviour (549965a) for A/B
        if ((q == b || q[-1] == ' ' || q[-1] == ',' || q[-1] == '\n' || q[-1] == '\t') && (q[0] == 'r' || q[0] == 'R') &&
            q[1] == '2' && (!q[2] || q[2] == ' ' || q[2] == ',' || q[2] == '\n' || q[2] == '\r' || q[2] == '\t'))
            g_camcap_r2 = 1;
    g_cammv = 1;                 // the follow + camsplit + the LOCKED vote of camfollow.h (gv_cam_mv_on() stays 0)
    g_mvfg = 0;                  // no game vectors: no pick, no gvcache seed, gv_mvfg_target 0
    g_gvwide_fg = 0;
    g_zfg = 1;                   // the depth target for the camera probes and the tier's ZCAM
    g_zfg_cam = 1;               // 2.5 s scans until a game scan offered camera CBs (cam_need); depth_mbs off
    if (g_egomo) { g_egomo = 0; klog("[bb_probe] camcap: egomo armed by its file, turned off (no vector source)\n"); }
    klog("[bb_probe] camcap (dev): title %s: game vectors hidden (the 2.36 tier builds the frames), egomo off, camera "
         "search + follow without canvas use, FlexibleMemory margin 2 MB, self-check on the ZCAM samples (zcam 1)\n",
         g_title);
    if (g_camcap_r2) klog("[bb_probe] camcap: token r2: round-2 behaviour (same-near zfix, no untrusted follow, no strict watch)\n");
#endif
}

// R4: one line per evaluated pair: which frame each matrix copy and the depth come from, where they were read,
// whether the binding was resolved on that frame ('(old)' = copied from the last known address), and the pose of both
static void camcap_pair_log(int bank, int w, int ci, const cam_vp_t *pv, const cam_vp_t *cv, double rot)
{
    if (bank < 0 || bank > 1 || w < 0 || w >= PM4_MAX_CAM_WATCH) return;
    double c0[3] = { 0, 0, 0 }, c1[3] = { 0, 0, 0 };
    int k0 = cam_vp_center(pv, c0), k1 = cam_vp_center(cv, c1);
    double dx = c1[0] - c0[0], dy = c1[1] - c0[1], dz = c1[2] - c0[2];
    double dc = (k0 && k1) ? __builtin_sqrt(dx * dx + dy * dy + dz * dz) : -1.0;
    uint32_t f0 = GCAM.slot_frame[bank][0], f1 = GCAM.slot_frame[bank][1];
    uint32_t zf = bank == GVCAM_BANK_PROBE ? GCS[1].frame : f1;
    char t[380];
    snprintf(t, sizeof(t), "CAMCAP pair %s #%d w%d: f %u/%u (d %d) z f %u | va %010llx%s %010llx%s | yaw %.3f/%.3f pitch "
             "%.3f/%.3f fx %.3f/%.3f | C (%.2f %.2f %.2f) dC %.3f | rot %.2f | nonconsec %u unresolved %u%s",
             bank == GVCAM_BANK_PROBE ? "probe" : "pair", ci, w, f0, f1, (int)(f1 - f0), zf,
             (unsigned long long)GCAM.slot_va[bank][0][w], GCAM.slot_found[bank][0][w] ? "" : "(old)",
             (unsigned long long)GCAM.slot_va[bank][1][w], GCAM.slot_found[bank][1][w] ? "" : "(old)",
             pv ? pv->yaw_deg : 0.0, cv ? cv->yaw_deg : 0.0, pv ? pv->pitch_deg : 0.0, cv ? cv->pitch_deg : 0.0,
             pv ? pv->fx : 0.0, cv ? cv->fx : 0.0, c1[0], c1[1], c1[2], dc, rot, GCAM.nonconsec, GCAM.unresolved,
             g_camcap_r2 ? " r2" : "");
    gvcam_say(t);
}

int gv_camcap_on(void) { return g_camcap; }
// R11: every probe block is kept memory (a preallocated DirectMemory block, the netpool tail, or not mapped)
static int gvcam_mem_kept(void)
{
    return (!g_gcm || gvdm_is(g_gcm)) && (!g_gcg || g_gcg_pool || gvdm_is(g_gcg));
}
// CAMPROD R9: camvec may run (camcap, or the normal-path follow armed at load); the pair still needs a live follow
int gv_camvec_allowed(void) { return g_camcap || g_camrun; }

// R3: some watched candidate has a matrix and at least one good check (the follow may start, untrusted)
static int camcap_untrusted_ok(void)
{
    for (int i = 0; i < GCAM.ncand; i++) {
        const gvcam_cand_t *c = &GCAM.cand[i];
        if (c->used && !c->dead && c->vp_known && (c->tr.good >= 1u || c->tr.checks >= 10u) && !c->cam_rel &&
            c->stage != CAM_STAGE_CS) return 1;
    }
    return 0;
}

// R3: the target's near for the check: the scene's own projection (a candidate of the other Z convention, same fx)
static double camcap_target_near(const cam_vp_t *cur, int zrev)
{
    if (!cur || (cur->zmode == CAM_Z_STD) != (zrev != 0)) return 0.0;
    for (int k = 0; k < GCAM.ncand; k++) {
        const gvcam_cand_t *o = &GCAM.cand[k];
        if (!o->used || !o->vp_known || (o->zmode == CAM_Z_STD) == (cur->zmode == CAM_Z_STD) || !(o->last_near > 0.f))
            continue;
        double dfx = (double)o->last_fx - cur->fx;
        if (dfx < 0) dfx = -dfx;
        if (dfx <= 0.02 * cur->fx) return (double)o->last_near;
    }
    return 0.0;
}

// submit thread, gv_frame_end(T) (before camfol_frame_end): the canvas frame of the pair (T-1, T) was built just
// before (camfollow.h: the canvas asks at its build of frame T, before gv_frame_end(T)); capture M_T now
static volatile uint32_t g_cvdrive_seq = 0;     // R11: the follow seq the canvas build captured (camcap_frame_end skips it)
static int camcap_capture(uint32_t seq, cam_vp_t *prev_out, int *prev_ok, int allow_walk);
static void camcap_note(uint32_t seq, int got, const cam_vp_t *oldp, int old_ok);
static void camcap_frame_end(void)
{
    uint32_t seq = ++CC.seq;
    if (!g_cfm || !camfol_on()) return;
    if (g_cvdrive_seq && g_cvdrive_seq == seq) return;   // R11: the build captured this frame already
    CC.frames++;
    cam_vp_t old;
    int old_ok = 0;
    int got = camcap_capture(seq, &old, &old_ok, 1);   // the cheap path, else the (bounded) walk
    camcap_note(seq, got, &old, old_ok);
}

// R9: one captured matrix of seq: the ring for the offset evaluation and the (T-1, T) pair for the self-check. Round 7's
// camvec captured at the build and camcap_frame_end then returned early, so the check never had a pair (console runs
// of 827f611: 'CAMCAP check: none yet' in every window while camvec had 600 pairs per 20 s)
static void camcap_note(uint32_t seq, int got, const cam_vp_t *oldp, int old_ok)
{
    cam_vp_t old = *oldp;
    int tab = 0;
    if (got && old_ok) { cam_hom_t hh; tab = cam_homography(&old, &CF.vp, &hh) == CAM_HOM_OK; }
    if (!(got && CF.ok && CF.seq == seq)) return;
    CC.caps++;
    {   // R5: keep the matrix by gv frame for the offset evaluation (the candidate as gv_cam_mv_capture picks it)
        gvcam_plan_t pl;
        gvcam_plan_read(&pl);
        int fci = -1;
        for (int k = 0; k < pl.nwatch && k < PM4_MAX_CAM_WATCH; k++) {
            int c = pl.watch_idx[k];
            if (c >= 0 && c < GVCAM_MAX_CAND && CF_FOLLOW_CAND(&GCAM.cand[c]) && pl.vp_known[k] &&
                !CF_GPU_ONLY(pl.flags[k], pl.watch[k].stage, pl.prefer_gpu[k])) { fci = c; break; }
        }
        uint32_t fr = R.frames, i = fr % CAMCAP_RING;
        __atomic_store_n(&CR[i].frame, 0u, __ATOMIC_RELEASE);
        CR[i].ci = fci;
        CR[i].vp = CF.vp;
        __atomic_store_n(&CR[i].frame, fr, __ATOMIC_RELEASE);
    }
    if (!old_ok || !tab) return;           // no previous matrix of T-1, or the pair is a cut / camera-relative / bad
    CC.pairs++;
    CC.have[1] = CC.have[0]; CC.prev[1] = CC.prev[0]; CC.cur[1] = CC.cur[0]; CC.at[1] = CC.at[0];
    CC.have[0] = 1; CC.prev[0] = old; CC.cur[0] = CF.vp; CC.at[0] = seq;
}

// a flip without gv_frame_end (FG skipped): the follow's frame is spent, the next capture has no T-1
static void camcap_skip(void)
{
    CC.seq++;
    CC.have[0] = CC.have[1] = 0;
}

// submit thread, the 2.36 tier's harvest (c236tier.h, every 20 s, ZCAM on): zs = the harvested frame's samples
void gv_camcap_check(const volatile float *zs, uint32_t n, uint32_t gw, float cell)
{
    if (!g_camcap || !zs || !n) return;   // R10: CAMPROD is judged by the pixel vote (no ZCAM)
    gvcam_zsnap_t z;
    int zrev = gvcam_depth_snap(&z) ? z.zrev : 1;
    cam_cap_check_t a, b;
    int ha = CC.have[0], hb = CC.have[1] && CC.at[1] + 1u == CC.at[0];
    double nt = ha ? camcap_target_near(&CC.cur[0], zrev) : 0.0;
    if (ha) cam_cap_check_n(&CC.prev[0], &CC.cur[0], (const float *)zs, n, gw, cell, zrev, nt, 1920u, 1080u, &a);
    if (hb) cam_cap_check_n(&CC.prev[1], &CC.cur[1], (const float *)zs, n, gw, cell, zrev, nt, 1920u, 1080u, &b);
    CC.ck_trusted = GCAM.trusted_any;
    CC.ck_near = nt;
    CC.ck_fx = ha ? CC.cur[0].fx : 0.0;
    // R7: keep the most-moving check of the window (the 20 s line used to fall on a still camera)
    int keep = CC.ck_new || !CC.ck_have || (ha && a.status == CAM_HOM_OK && a.med_cam_far > CC.ck.med_cam_far);
    if (!keep) { CC.ck_n++; goto vote; }
    __atomic_add_fetch(&CC.ver, 1u, __ATOMIC_ACQ_REL);
    CC.ck_new = 0;
    CC.ck_have = ha; CC.ck1_have = hb; CC.zrev = zrev;
    if (ha) CC.ck = a;
    if (hb) CC.ck1 = b;
    CC.ck_n++;
    CC.ck_t = sceKernelGetProcessTime();
    __atomic_add_fetch(&CC.ver, 1u, __ATOMIC_ACQ_REL);
vote:;
    int vote = (ha && GCAM.trusted_any) ? cam_cap_vote(a.status, &a) : CAM_VOTE_NONE;   // R3: untrusted checks do not vote
    if (vote == CAM_VOTE_STILL) CC.still_n++;
    else if (vote == CAM_VOTE_PASS) CC.pass_n++;
    else if (vote == CAM_VOTE_FAIL) CC.fail_n++;
    if (g_camrun) {   // R9: the watchdog of the normal path; no LOCK vote (the production LOCK rule stays)
        if (ha && GCAM.trusted_any && cam_wd_vote(&CC.wd, vote)) {
            camfol_die("CAMPROD watchdog: the followed camera failed the self-check");   // follow off: no camvec pairs
            __atomic_store_n(&CC.wd_said, 1, __ATOMIC_RELEASE);
        }
        return;
    }
    // the vote for SEARCH -> LOCKED (cam_confirmed_holding reads g_cammv_conf): the check stands in for the canvas's
    int conf = CC.pass_n >= 2u && CC.pass_n >= 2u * CC.fail_n;
    if (conf != __atomic_load_n(&g_cammv_conf, __ATOMIC_ACQUIRE)) gv_cam_mv_confirm(conf);
}

static const char *camcap_state(void)
{
    if (!g_camcb) return "cam_cb off";
    if (GCAM.trusted_any) return CF.dead ? "trusted, follow dead" : (g_cfm ? "trusted, follow on" : "trusted, follow waiting");
    if (GCAM.off) return GCAM.nomem ? "off: FlexibleMemory" : "off";
    if (GCAM.stuck) return "stopped: probe did not retire";
    if (g_scan_done) return "stopped: scan_done";
    if (__atomic_load_n(&GCAM.done, __ATOMIC_ACQUIRE)) return "stopped: cam-only search ended";
    if (!GCAM.scans_seen) return "searching: no game scan yet";
    if (!GCAM.ncand) return "searching: no camera CB offered";
    return "searching";
}

// R7: the follow's cheap path. The camera buffer of CUSA08519 alternates between two addresses (a double buffer), so
// the binding's base never repeats 3 times, gvcam's plan keeps need_watch = 1 (gvcam.h:533) and gv_cam_mv_capture walks
// the frame's command buffers on every capture (camfollow.h:168). Once the walk saw the same two addresses alternate
// twice, the other address of the pair is read directly (64 B at the known offset), verified by content: a sane
// ViewProj (cam_extract_vp_at), the known fx +-2 % and Z mode, not the bytes of two frames ago (a stale slot) unless the
// camera is still, rotation from the last matrix < 10 deg. A miss, or every 60th capture, walks as before.
static struct {
    uint64_t va[2];                  // the pair, va[0] != va[1]
    uint64_t last;                   // the address of the last capture
    uint32_t alt_seen;               // walks in a row that alternated within the pair
    uint32_t hits, walks, misses, since_walk;
    uint32_t prev2[16];              // the matrix bytes of two captures ago
    int      have_prev2;
    uint32_t last_seq;               // R10b: the follow seq of the last good capture (cheap or walk)
    uint32_t gaps, skipped, rechecks; // R10b: cheap reads across a gap, walks skipped by the rate bound, failed re-checks
    uint32_t ambig, nowalk;          // R11: (unused since R11b), build captures without a walk
    uint32_t vchain;                 // R11b: consecutive verified captures (a walk, then gap-1 cheap reads); 0 after a gap
    uint32_t unverified;             // R11b: captures that were not verified (a gap read): no pair from them
    uint32_t seenw[2][16];           // R12: what the last capture saw in each half (va[0], va[1])
    int      seen[2];
    uint32_t proven, unproven, bothnew, stalehalf, buildwalks;   // R12: cheap proofs / refusals by kind, walks in the build
    uint32_t tried_seq;              // R12b: the frame the cheap read ran for (one read per frame: gv_frame_end walks)
    uint32_t scans, scan_a, scan_b, scan_still, scan_none, scan_unsure, scan_anchor, scan_busy;   // R12b: the stream scan
    uint32_t scan_conf, scan_conflict;                                                            // R12b: re-checks
    uint32_t restarts;               // R12b: content proofs that restarted the chain (no walk)
    uint32_t scan_fail_run;          // R12b: scans in a row that decided nothing
    uint32_t scan_us_sum, scan_us_max, scan_why[6];
} CQ;
// R10b: walks in a row that found nothing; from CAMCAP_WALK_FAILS on, only every CAMCAP_WALK_EVERY-th capture walks and
// with CAMCAP_WALK_BIG_US (console 043404: a binding the 2 ms walk never reached was walked on every frame for 90 s)
#define CAMCAP_WALK_FAILS 3u
#define CAMCAP_WALK_EVERY 8u
#define CAMCAP_WALK_BIG_US 6000u
#define CAMCAP_GAP_MAX 8u
static uint32_t g_cc_walk_fail = 0, g_cc_walk_n = 0;
static uint32_t camcap_walk_budget(void) { return g_cc_walk_fail >= CAMCAP_WALK_FAILS ? CAMCAP_WALK_BIG_US : CF_WALK_US; }

static void camcap_cheap_learn(uint64_t va)
{
    if (va == CQ.va[0] || va == CQ.va[1]) {
        if (va != CQ.last && CQ.last) CQ.alt_seen++; else CQ.alt_seen = 0;
    } else {
        CQ.va[1] = CQ.va[0]; CQ.va[0] = va; CQ.alt_seen = 0;
    }
    CQ.last = va;
}

// R12b: the frame's own submitted command buffers name the half (camcb.c cam_ud_first): CAM_UDS_0 / 1 = va[0] / va[1]
// written first into the binding's user-data register, else NONE / UNSURE. Bounded: CAMCAP_SCAN_US per scan, one scan
// per frame at most (only frames the content proof leaves open, and the periodic re-check instead of a walk)
#define CAMCAP_SCAN_US 500u
#define CAMCAP_SCAN_GIVEUP 30u
static int camcap_scan(void)
{
    if (!CF.ud_reg || !g_cfm) return CAM_UDS_UNSURE;
    if (__atomic_exchange_n(&g_lock, 1u, __ATOMIC_ACQUIRE)) { CQ.scan_busy++; return CAM_UDS_UNSURE; }
    uint64_t t0 = sceKernelGetProcessTime();
    cam_uds_t o;
    memset(&o, 0, sizeof(o));
    int r = g_cfm->dq.n ? cam_ud_first(g_cfm->dq.p, g_cfm->dq.bytes, g_cfm->dq.n, CF.ud_reg, (uint32_t)CQ.va[0],
                                       (uint32_t)CQ.va[1], pm4_readable, NULL, pm4_clock, CAMCAP_SCAN_US, &o)
                        : CAM_UDS_NONE;
    __atomic_store_n(&g_lock, 0u, __ATOMIC_RELEASE);
    uint32_t us = (uint32_t)(sceKernelGetProcessTime() - t0);
    CQ.scans++; CQ.scan_us_sum += us; if (us > CQ.scan_us_max) CQ.scan_us_max = us;
    if (r >= 0) CQ.scan_fail_run = 0; else if (CQ.scan_fail_run < 1000000u) CQ.scan_fail_run++;
    if (r == CAM_UDS_NONE) CQ.scan_none++;
    else if (r == CAM_UDS_UNSURE) { CQ.scan_unsure++; if (o.why < 6u) CQ.scan_why[o.why]++; }
    return r;
}
static int camcap_scan_ab(void *u)   // the scan as the A / B side of this capture (u = &ia)
{
    int s = camcap_scan();
    return s < 0 ? s : (s == *(const int *)u ? 0 : 1);
}

// the cheap capture for seq: 1 = CF.vp / CF.seq / CF.ok of seq set from the other address of the pair, no walk
static int camcap_cheap(uint32_t seq)
{
    // R10b: also across a gap of up to CAMCAP_GAP_MAX captures (FG skipped frames, a failed walk): an odd gap reads the
    // other half of the double buffer, an even one the same half; CF.vp is still the last good matrix
    uint32_t gap = seq - CQ.last_seq;
    if (CQ.alt_seen < 2u || !CQ.va[0] || !CQ.va[1] || !CQ.last_seq || gap == 0u || gap > CAMCAP_GAP_MAX) return 0;
    // R12b: one read per frame. The second read at gv_frame_end (after an unproven build) compared the halves with what
    // the build had just seen, so it was never a proof: it only doubled 'unproven' and then walked
    if (CQ.tried_seq == seq) return 0;
    CQ.tried_seq = seq;
    // R12b: the frame's command stream checks every capture (a content proof too: a picture without a new camera while the
    // game already wrote the next one passes the content rule); a scan that decided nothing CAMCAP_SCAN_GIVEUP times in
    // a row checks only the open frames and every 60th one (no per-frame cost for a binding the scan cannot see)
    int recheck = ++CQ.since_walk >= 60u || (CF.ud_reg && CQ.scan_fail_run < CAMCAP_SCAN_GIVEUP);
    // R12: no parity guess. Both halves are read; the one not read last (A) counts only when the content proof holds
    int ib = CQ.last == CQ.va[0] ? 0 : 1, ia = ib ^ 1;
    uint64_t va = CQ.va[ia];
    uint64_t a = va + (uint64_t)CF.last_od * 4ull, b = CQ.va[ib] + (uint64_t)CF.last_od * 4ull;
    if ((CF.last_layout & CAM_LAYOUT_SPLIT) || !mem_ok((uintptr_t)a, 64u, CF_CPU_NEED) || !mem_ok((uintptr_t)b, 64u, CF_CPU_NEED)) {
        CQ.misses++; return 0;
    }
    uint32_t w[16], wb[16];
    if (!vcfg_probe_copy(w, (const void *)(uintptr_t)a, 64u) || !vcfg_probe_copy(wb, (const void *)(uintptr_t)b, 64u)) {
        CQ.misses++; return 0;
    }
    int a_new = !CQ.seen[ia] || memcmp(w, CQ.seenw[ia], 64u) != 0, b_new = !CQ.seen[ib] || memcmp(wb, CQ.seenw[ib], 64u) != 0;
    memcpy(CQ.seenw[ia], w, 64u); memcpy(CQ.seenw[ib], wb, 64u); CQ.seen[ia] = CQ.seen[ib] = 1;
    int pr = cam_half_proof(gap, CQ.vchain > 0u, a_new, b_new, !memcmp(wb, CF.last_words, 64u), !memcmp(w, wb, 64u));
    if (pr == CAM_HALF_UNPROVEN) { if (a_new && b_new) CQ.bothnew++; else if (!a_new && b_new) CQ.stalehalf++; }
    // R12b: content alone cannot tell a game one frame ahead (A right) from a broken alternation (B right), and TAA
    // jitter makes a still camera's matrices differ: an open frame (and every re-check) asks the frame's command stream
    // (no walk in the build); a content proof with no live chain restarts it instead of waiting for a walk
    int kind = CAM_CAP_MISS, how = CAM_HOW_CONTENT, sc = CAM_UDS_NOTRUN;
    pr = cam_capture_decide(pr, gap, CQ.vchain, a_new, b_new, !memcmp(w, CF.last_words, 64u), !memcmp(wb, CF.last_words, 64u),
                            !memcmp(w, wb, 64u), recheck, camcap_scan_ab, &ia, &kind, &how, &sc);
    if (recheck && sc != CAM_UDS_NOTRUN) CQ.since_walk = 0;   // the re-check ran (no walk: see camcap_capture)
    if (how == CAM_HOW_CONF) CQ.scan_conf++;
    if (pr == CAM_HALF_UNPROVEN) {
        if (how == CAM_HOW_ANCHOR) CQ.scan_anchor++;          // the stream binds the half with the last frame's matrix
        else if (how == CAM_HOW_CONFLICT) CQ.scan_conflict++;  // the re-check: the stream binds the other half
        CQ.unproven++;
        return 0;   // no pair for this frame; gv_frame_end walks
    }
    int by_scan = how == CAM_HOW_SCAN;
    if (by_scan) { if (pr == CAM_HALF_A) CQ.scan_a++; else if (pr == CAM_HALF_B) CQ.scan_b++; else CQ.scan_still++; }
    else if (how == CAM_HOW_RESTART) CQ.restarts++;
    if (!by_scan) CQ.proven++;
    const uint32_t *wc = pr == CAM_HALF_B ? wb : w;
    uint64_t vc = pr == CAM_HALF_B ? CQ.va[ib] : va;
    cam_vp_t v;
    if (!cam_extract_vp_at(wc, 16u, 0u, CF.last_layout, &v) || v.zmode != CF.vp.zmode || v.cam_rel ||
        v.fx < 0.98 * CF.vp.fx || v.fx > 1.02 * CF.vp.fx) { CQ.misses++; return 0; }
    int still = !memcmp(wc, CF.last_words, 64u);
    // the slot still holds T-2 (a content proof only: a half the stream binds is this frame's matrix by identity)
    if (!by_scan && !still && gap == 1u && CQ.have_prev2 && !memcmp(wc, CQ.prev2, 64u)) { CQ.misses++; return 0; }
    // R11b: no 'half read last still holds its matrix' test any more (R11): the game may already write T+1 into that half
    // while the other one holds T (console 053030: 43 refusals in 168 frames, then walks timing out and gap reads)
    cam_hom_t hh;
    if (cam_homography(&CF.vp, &v, &hh) == CAM_HOM_CUT || hh.ang_deg > 10.0 * (double)gap) { CQ.misses++; return 0; }
    memcpy(CQ.prev2, CF.last_words, 64u); CQ.have_prev2 = 1;
    memcpy(CF.last_words, wc, 64u);
    CF.vp = v; CF.seq = seq; CF.ok = 1; CF.frames++; CF.used++;
    CQ.last = vc;
    CQ.hits++;
    if (kind == CAM_CAP_CHEAP1 || kind == CAM_CAP_CHEAPGAP)
        (void)cam_chain_step(&CQ.vchain, gap > 1u ? CAM_CAP_CHEAPGAP : CAM_CAP_CHEAP1);   // R12: proven reads only (gap is 1 here)
    else (void)cam_chain_step(&CQ.vchain, kind);   // R12b: a scan proof (WALK1 / WALK) or a restart (WALK)
    CQ.last_seq = seq;
    return 1;
}

// one capture for seq (the follow's numbering of the caller): cheap path, else the walk; learns the pair
static void camtrust_apply(void);
static int camcap_capture(uint32_t seq, cam_vp_t *prev_out, int *prev_ok, int allow_walk)
{
    camtrust_apply();   // R11: a candidate switch of the IO thread is applied by this (the follow's) thread
    cam_vp_t old = CF.vp;
    int old_ok = CF.ok && CF.seq + 1u == seq;
    if (prev_out) *prev_out = old;
    if (prev_ok) *prev_ok = old_ok;
    if (camcap_cheap(seq)) { g_cc_walk_fail = 0; return 1; }
    // R12: an unproven cheap read gives the build no pair (still no walk inside the canvas build, R11); gv_frame_end of
    // the same frame walks the frame's own binding, which proves this frame's matrix and continues the chain for the next
    if (!allow_walk) { CQ.nowalk++; return 0; }   // R11: never a walk inside the canvas build (gv_frame_end walks)
    // R10b: after repeated empty walks only every CAMCAP_WALK_EVERY-th capture walks (with the big budget)
    if (g_cc_walk_fail >= CAMCAP_WALK_FAILS && (++g_cc_walk_n % CAMCAP_WALK_EVERY) != 0u) { CQ.skipped++; return 0; }
    int was_recheck = CQ.since_walk >= 60u && CF.ok && CQ.last_seq;
    uint32_t keep_last = CQ.last_seq;
    float h[16];
    uint32_t okb[16];
    memcpy(okb, CF.last_words, 64u);
    (void)gv_cam_mv_capture(seq, h);
    if (!(CF.ok && CF.seq == seq)) {
        g_cc_walk_fail++;
        if (was_recheck) {   // R10b: the periodic re-check walk failed: the pair still holds, read it instead
            CQ.rechecks++;
            CQ.since_walk = 0;
            CQ.last_seq = keep_last;
            if (camcap_cheap(seq)) return 1;
        }
        (void)cam_chain_step(&CQ.vchain, CAM_CAP_MISS);   // R11b: nothing captured: the chain is broken
        return 0;
    }
    g_cc_walk_fail = 0;
    // R12: a walk resolved the binding of this frame: proven; it continues the chain when the last frame was proven
    (void)cam_chain_step(&CQ.vchain, (CQ.vchain && CQ.last_seq + 1u == seq) ? CAM_CAP_WALK1 : CAM_CAP_WALK);
    CQ.last_seq = seq;
    if (CQ.va[0] && CQ.va[1] && !(CF.last_layout & CAM_LAYOUT_SPLIT))   // what each half holds now (the next proof's base)
        for (int k = 0; k < 2; k++) {
            uint64_t ak = CQ.va[k] + (uint64_t)CF.last_od * 4ull;
            if (mem_ok((uintptr_t)ak, 64u, CF_CPU_NEED) && vcfg_probe_copy(CQ.seenw[k], (const void *)(uintptr_t)ak, 64u)) CQ.seen[k] = 1;
        }
    CQ.walks++; CQ.since_walk = 0;
    memcpy(CQ.prev2, okb, 64u); CQ.have_prev2 = 1;
    camcap_cheap_learn(CF.last_va);
    return 1;
}

// ---- CAMTRUST (round 10, CAMPROD only): the pixel vote judges the candidate the follow reads --------------------------
// IO thread: picks the candidate (gvcam's list ranked by 30/30, good checks, checks; one entry per buffer + offset,
// cam_same_buffer), runs cam_vote_pair on the mailbox the 2.36 harvest filled (cv8's CAM1 of the candidate pair, F cur,
// L2 of the same frame), feeds cam_ts_vote. Submit thread: the follow (CF_FOLLOW_CAND = camtrust_is_cand) and
// gv_camvec_pair (2 = trusted: me3r / me1c consume; 1 = the vote only: cv8 runs, me3 / me1 unchanged).
#define CT_FAILED_N 8
static uint32_t g_cvpair_fs, g_cvpair_gen;      // R11: the last pair handed to the build: its follow seq and generation
static int g_cvpair_ret;
static float g_cvpair_h[16];
static struct {
    volatile int have;               // an entry is chosen (published after the fields)
    volatile uint32_t gen;           // bumps on every switch: a vote of an older entry is dropped
    uint64_t base;
    uint32_t off_dw;
    uint8_t  layout;
    int      ci;                     // the gvcam candidate it was picked from (the log)
    float    fx;
    cam_ts_t ts;
    struct { uint64_t base; uint32_t off_dw; uint8_t layout; } failed[CT_FAILED_N];
    uint32_t nfailed, rounds, picks, votes_n, dropped_gen, said_trusted, said_drop, ncand_seen;
    struct { uint8_t stage, slot, kind; uint16_t tbl; uint32_t ok, fail; } bnd[8];   // R10b: bindings of the entry
    int      bnd_pref;               // the binding that resolved last (-1 none)
    uint32_t applied_gen;            // R11: the generation the follow (submit thread) has reset itself for
    uint32_t unverified_pairs, rearms, none_weak;   // R11b
    uint32_t wit_n;                  // R11: trusted pairs (witness cadence, submit thread)
    uint64_t t_act;                  // R12c: the last vote of the candidate (or its pick), IO thread
    volatile uint32_t idle_frames;   // R12c: tier frames since then (submit thread counts, IO thread resets)
    uint32_t idle_drops;             // R12c: candidates dropped for giving no vote
    uint32_t none_blocks, none_reach, none_ambig, busy_drops, gen_drops;
    cam_pv_t last;                   // the last moving pair (pass / fail)
    int      have_last;
    uint64_t t_trusted;
} CT;
#define CTM (*g_ctm)   // CAMPUB: the mailbox lives in a DirectMemory block of the camera path (camprod_prealloc), not in .bss
static int camprod_trusted(void) { return g_camrun && __atomic_load_n(&CT.ts.state, __ATOMIC_ACQUIRE) == CAM_TS_TRUSTED; }
static int camtrust_armed(void) { return g_camrun && __atomic_load_n(&CT.have, __ATOMIC_ACQUIRE) && CT.ts.state != CAM_TS_DROPPED; }
static int camtrust_is_cand(const void *cv)
{
    const gvcam_cand_t *c = (const gvcam_cand_t *)cv;
    if (!camtrust_armed() || !c || !c->used || c->dead || !c->vp_known) return 0;
    return cam_same_buffer(c->base, c->off_dw, c->layout, CT.base, CT.off_dw, CT.layout);
}
static int camtrust_bind(const gvcam_cand_t *c, int add)
{
    for (int i = 0; i < 8; i++)
        if ((CT.bnd[i].ok || CT.bnd[i].fail) && CT.bnd[i].stage == c->stage && CT.bnd[i].slot == c->ud_slot &&
            CT.bnd[i].kind == c->kind && CT.bnd[i].tbl == c->tbl_dw) return i;
    if (!add) return -1;
    int j = 0;   // a free slot, else the one with the most fails
    for (int i = 0; i < 8; i++) { if (!CT.bnd[i].ok && !CT.bnd[i].fail) { j = i; break; } if (CT.bnd[i].fail > CT.bnd[j].fail) j = i; }
    CT.bnd[j].stage = c->stage; CT.bnd[j].slot = c->ud_slot; CT.bnd[j].kind = c->kind; CT.bnd[j].tbl = c->tbl_dw;
    CT.bnd[j].ok = 0; CT.bnd[j].fail = 0;
    if (CT.bnd_pref == j) CT.bnd_pref = -1;
    return j;
}
// submit thread (the follow): rank of a matching watch entry: the binding that resolved last first, failing ones last
static int camtrust_rank(const void *cv)
{
    const gvcam_cand_t *c = (const gvcam_cand_t *)cv;
    int i = camtrust_bind(c, 0);
    if (i < 0) return 500;                                  // not tried yet: after the one that works, before failing ones
    uint32_t f = CT.bnd[i].fail > 499u ? 499u : CT.bnd[i].fail;
    return (i == CT.bnd_pref ? 1000 : 500) - (int)f;
}
static void camtrust_note(const void *cv, int found)
{
    const gvcam_cand_t *c = (const gvcam_cand_t *)cv;
    int i = camtrust_bind(c, 1);
    if (found) { CT.bnd[i].ok++; CT.bnd[i].fail = 0; CT.bnd_pref = i; }
    else { CT.bnd[i].fail++; if (CT.bnd_pref == i && CT.bnd[i].fail >= 2u) CT.bnd_pref = -1; }
}
// submit thread, before a capture: the follow starts over on a new candidate (CF, the cheap pair, the bindings)
static void camtrust_apply(void)
{
    if (!g_camrun) return;
    uint32_t g = __atomic_load_n(&CT.gen, __ATOMIC_ACQUIRE);
    if (g == CT.applied_gen) return;
    CT.applied_gen = g;
    CF.ok = 0; CF.va_ovr = 0; CF.same_n = 0;
    memset(&CQ, 0, sizeof(CQ));
    memset(CT.bnd, 0, sizeof(CT.bnd)); CT.bnd_pref = -1; g_cc_walk_fail = 0;
    g_cvpair_fs = 0;
}
static int camtrust_failed(const gvcam_cand_t *c)
{
    for (uint32_t i = 0; i < CT.nfailed && i < CT_FAILED_N; i++)
        if (cam_same_buffer(c->base, c->off_dw, c->layout, CT.failed[i].base, CT.failed[i].off_dw, CT.failed[i].layout)) return 1;
    return 0;
}
// IO thread: the best candidate not failed yet (30/30 first, then good checks, then checks); none left: a new round
static void camtrust_pick(void)
{
    int bi = -1;
    uint32_t seen = 0;
    for (int pass = 0; pass < 2 && bi < 0; pass++) {
        for (int i = 0; i < GCAM.ncand; i++) {
            const gvcam_cand_t *c = &GCAM.cand[i];
            if (!c->used || c->dead || !c->vp_known || c->cam_rel || c->stage == CAM_STAGE_CS || (c->layout & CAM_LAYOUT_SPLIT)) continue;
            seen++;
            if (camtrust_failed(c)) continue;
            if (bi < 0) { bi = i; continue; }
            const gvcam_cand_t *b = &GCAM.cand[bi];
            if (c->tr.trusted > b->tr.trusted || (c->tr.trusted == b->tr.trusted && (c->tr.good > b->tr.good ||
                (c->tr.good == b->tr.good && c->tr.checks > b->tr.checks)))) bi = i;
        }
        if (bi < 0 && CT.nfailed) { CT.nfailed = 0; CT.rounds++; }   // every candidate failed: try them all again
        else break;
    }
    CT.ncand_seen = seen;
    if (bi < 0) return;
    const gvcam_cand_t *c = &GCAM.cand[bi];
    __atomic_store_n(&CT.have, 0, __ATOMIC_RELEASE);
    CT.base = c->base; CT.off_dw = c->off_dw; CT.layout = c->layout; CT.ci = bi; CT.fx = c->fx;
    __atomic_add_fetch(&CT.gen, 1u, __ATOMIC_ACQ_REL);
    CT.picks++;
    CT.t_act = sceKernelGetProcessTime(); CT.idle_frames = 0; CT.ts.fail_t = 0;   // R12c
    // R11 (review 8): the follow's state is reset by the follow's own thread (camtrust_apply, at its next capture)
    __atomic_store_n(&CT.have, 1, __ATOMIC_RELEASE);
    char t[220];
    snprintf(t, sizeof(t), "CAMPROD candidate #%d %010llx +%u dw %s %s fx %.3f (gvcam %u/%u%s) picked for the pixel vote "
             "(%u candidates, round %u)", bi, (unsigned long long)c->base, c->off_dw, cam_layout_name(c->layout),
             cam_zmode_name(c->zmode), (double)c->fx, c->tr.good, CAM_TRUST_TARGET, c->tr.trusted ? " trusted" : "", seen,
             CT.rounds);
    gvcam_say(t);
}
// IO thread: the vote of the mailbox pair and the state machine
static void camtrust_io(void)
{
    if (!g_camrun || CT.ts.state == CAM_TS_DROPPED || !__atomic_load_n(&g_ctm, __ATOMIC_ACQUIRE)) return;   // CAMPUB: every build
    if (!__atomic_load_n(&CT.have, __ATOMIC_ACQUIRE) && gvcam_no_vectors()) camtrust_pick();
    uint64_t now = sceKernelGetProcessTime();
    if (__atomic_load_n(&CT.have, __ATOMIC_ACQUIRE) && CT.ts.state == CAM_TS_SEARCH &&
        cam_ts_idle(now, CT.t_act, CT.idle_frames, CT.idle_drops)) {
        // R12c: no vote for 20 s of play (never captured, or no verified pair): drop it and go round again, the
        // candidates failed earlier included (run C: the right camera failed in a transition, the next one never captured)
        CT.idle_drops++;
        char ti[300];
        snprintf(ti, sizeof(ti), "CAMPROD candidate #%d %010llx +%u dw gave no vote in %llu s (%u tier frames, follow walks %u, "
                 "not found %u): dropped, the search goes round again with the %u failed candidates (idle drop %u of %u)", CT.ci,
                 (unsigned long long)CT.base, CT.off_dw, (unsigned long long)((now - CT.t_act) / 1000000ull),
                 (unsigned)CT.idle_frames, CF.walks, CF.notfound, CT.nfailed, CT.idle_drops, CAM_TS_IDLE_MAX);
        gvcam_say(ti);
        CT.failed[0].base = CT.base; CT.failed[0].off_dw = CT.off_dw; CT.failed[0].layout = CT.layout;
        CT.nfailed = 1; CT.rounds++;
        CT.ts.cand_fail = 0; CT.ts.run = 0; CT.ts.dmot = 0.f;
        camtrust_pick();
    }
    if (!__atomic_load_n(&CTM.full, __ATOMIC_ACQUIRE)) return;
    cam_pv_t v;
    int vote = cam_vote_pair(CTM.cam, CTM.f, CTM.l2, CTM.l2p, &v);
    uint32_t g = CTM.gen;
    __atomic_store_n(&CTM.full, 0, __ATOMIC_RELEASE);
    if (g != __atomic_load_n(&CT.gen, __ATOMIC_ACQUIRE)) { CT.gen_drops++; return; }   // the pair of an earlier candidate
    CT.votes_n++;
    CT.t_act = now; CT.idle_frames = 0;   // R12c: the candidate voted
    if (vote == CAM_VOTE_FAIL || (vote == CAM_VOTE_NONE && v.why == CAM_PV_WHY_WEAK) || CTM.witness) {   // R11b: own line
        char tv[260];
        snprintf(tv, sizeof(tv), "CAMPROD vote %s: kind %s, cam med %.2f px (on confident blocks %.2f), zero %.2f, trans %.2f, "
                 "blocks %u (confident %u), |F| med %.2f, |cam| %.2f, SAD cam / F %.2f / %.2f, reason %s",
                 vote == CAM_VOTE_FAIL ? "fail" : vote == CAM_VOTE_PASS ? "pass" : vote == CAM_VOTE_STILL ? "still" : "none",
                 CTM.witness ? "witness" : "vote-only", (double)v.cam_med, (double)v.econf, (double)v.zero_med,
                 (double)v.trans_med, v.n, v.nconf, (double)v.zero_med, (double)v.cam_mag, (double)v.sadc, (double)v.sadf,
                 v.why == CAM_PV_WHY_WEAK ? "weak field (not confident)" : v.why == CAM_PV_WHY_REACH ? "beyond reach" :
                 v.why == CAM_PV_WHY_AMBIG ? "ambiguous" : v.why == CAM_PV_WHY_BLOCKS ? "too few blocks" :
                 vote == CAM_VOTE_FAIL ? "contradicted by a confident field" : "-");
        gvcam_say(tv);
    }
    if (vote == CAM_VOTE_NONE) {
        if (v.why == CAM_PV_WHY_WEAK) CT.none_weak++;
        if (v.why == CAM_PV_WHY_REACH) CT.none_reach++;
        else if (v.why == CAM_PV_WHY_AMBIG) CT.none_ambig++;
        else if (v.why != CAM_PV_WHY_WEAK) CT.none_blocks++;
    }
    if (vote == CAM_VOTE_PASS || vote == CAM_VOTE_FAIL) { CT.last = v; CT.have_last = 1; }
    int was = CT.ts.state;
    CT.ts.now_us = now;   // R12c: fails of one episode (< CAM_TS_FAIL_SPACE_US apart) count once
    int ev = cam_ts_vote(&CT.ts, vote, v.tx, v.ty);   // R11: with the field's motion (the change rule)
    if (was != CT.ts.state) __atomic_store_n(&CT.ts.state, CT.ts.state, __ATOMIC_RELEASE);
    char t[260];
    if (ev == CAM_TS_EV_TRUSTED) {
        CT.t_trusted = sceKernelGetProcessTime();
        GCAM.trusted_any = 1;   // the camera search is resolved as by 30/30: cam-only scans end, LOCK, gvcam frees its blocks
        snprintf(t, sizeof(t), "CAMPROD trusted: candidate #%d %010llx +%u dw after %u passing moving pairs in a row (votes pass %u "
                 "fail %u still %u none %u, switches %u): me3r / me1c consume camvec from now; the watchdog is the same vote",
                 CT.ci, (unsigned long long)CT.base, CT.off_dw, CAM_TS_K, CT.ts.pass, CT.ts.fail, CT.ts.still, CT.ts.none,
                 CT.ts.switches);
        gvcam_say(t);
    } else if (ev == CAM_TS_EV_SWITCH) {
        if (CT.nfailed < CT_FAILED_N) {
            CT.failed[CT.nfailed].base = CT.base; CT.failed[CT.nfailed].off_dw = CT.off_dw; CT.failed[CT.nfailed].layout = CT.layout;
            CT.nfailed++;
        }
        snprintf(t, sizeof(t), "CAMPROD candidate #%d %010llx +%u dw failed %u moving pairs (last: cam med %.2f px, zero %.2f, "
                 "trans %.2f): next candidate", CT.ci, (unsigned long long)CT.base, CT.off_dw, CAM_TS_M, (double)v.cam_med,
                 (double)v.zero_med, (double)v.trans_med);
        gvcam_say(t);
        camtrust_pick();
    } else if (ev == CAM_TS_EV_REARM) {   // R11b: back to the vote-only search; me3 / me1 without the camera until trusted
        CT.rearms++;
        snprintf(t, sizeof(t), "CAMPROD watchdog: %u of the last %u moving votes failed on confident evidence: back to searching "
                 "(vote only), %u passes needed now (drop %u of %u)", (unsigned)__builtin_popcount(CT.ts.wd.hist), CT.ts.wd.n,
                 CT.ts.k_need, CT.ts.drops, CAM_TS_DROPS_MAX);
        gvcam_say(t);
    } else if (ev == CAM_TS_EV_DROPPED) {
        camfol_die("CAMPROD watchdog: the trusted camera failed the pixel vote");
        snprintf(t, sizeof(t), "CAMPROD watchdog tripped the %u. time: %u of the last %u moving pixel votes failed: follow and "
                 "camvec off for this session", CT.ts.drops, (unsigned)__builtin_popcount(CT.ts.wd.hist), CT.ts.wd.n);
        gvcam_say(t);
        campub_lost();   // CAMPUB: one line + at most one notice; the tier runs as without the camera from here
    }
}

// R7: the canvas build of seq (CV_CAMCAP, c236tier.h): this frame's pair for cv8
int gv_camvec_pair(uint32_t seq, int zrev, float h[16])
{
    (void)seq;   // R10b: the follow's own numbering (camcap_frame_end gives this gv frame CC.seq + 1)
    if (!(g_camcap || g_camrun) || !g_cfm || !camfol_on()) return 0;
    if (g_camrun && !__atomic_load_n(&CT.have, __ATOMIC_ACQUIRE)) return 0;
    if (g_camrun) CT.idle_frames++;   // R12c: a tier frame (play) for the candidate's idle clock
    uint32_t fs = CC.seq + 1u;
    if (g_cvpair_fs == fs) {   // R11 (review 9): a repeat build of this game frame: the same pair, no second capture
        if (g_cvpair_ret) memcpy(h, g_cvpair_h, sizeof(g_cvpair_h));
        return g_cvpair_ret;
    }
    uint32_t gen = __atomic_load_n(&CT.gen, __ATOMIC_ACQUIRE);
    cam_vp_t old;
    int old_ok = 0;
    int got = camcap_capture(fs, &old, &old_ok, 0);   // R11: cheap read only inside the build (no 2-6 ms walk here)
    if (!got) return 0;                               // gv_frame_end captures this frame (and may walk)
    g_cvdrive_seq = fs;
    g_cvpair_fs = fs; g_cvpair_ret = 0;
    CC.frames++;
    camcap_note(fs, got, &old, old_ok);   /* R9: the self-check's pair */
    if (!old_ok || gen != __atomic_load_n(&CT.gen, __ATOMIC_ACQUIRE)) return 0;   // R11: no pair across a candidate switch
    if (CQ.vchain < 2u) { CT.unverified_pairs++; return 0; }   // R11b (rule 2): both captures verified and consecutive
    cam_hom_t hom;
    if (cam_homography(&old, &CF.vp, &hom) != CAM_HOM_OK) return 0;   // cut, FOV jump, Z mode change: skipped
    cam_hom_zfix_n(&hom, &CF.vp, zrev, camcap_target_near(&CF.vp, zrev));
    double mx = 0;
    for (int i = 0; i < 16; i++) { double a = hom.h[i] < 0 ? -hom.h[i] : hom.h[i]; if (a > mx) mx = a; }
    if (!(mx > 0)) return 0;
    for (int i = 0; i < 16; i++) h[i] = (float)(hom.h[i] / mx);
    // R11 (review 1): searching -> 1 (the vote only); trusted -> 2 (consumed), every CAM_TS_WITNESS-th 1 (a witness frame
    // for the watchdog, F without the camera's candidates); dropped -> 0. camcap: always 2.
    // the camera's motion at the screen centre (display px): the rotation of the pair x the focal length
    float cpx = (float)(hom.ang_deg * 0.017453292519943295 * CF.vp.fx * 960.0);
    int ret = g_camrun ? cam_ts_frame_kind(__atomic_load_n(&CT.ts.state, __ATOMIC_ACQUIRE), &CT.wit_n, cpx) : 2;
    g_cvpair_gen = gen;
    g_cvpair_ret = ret;
    if (ret) memcpy(g_cvpair_h, h, sizeof(g_cvpair_h));
    return ret;
}
uint32_t gv_camvec_pair_gen(void) { return g_cvpair_gen; }
void gv_cv_route(int kind, uint32_t cvm, uint32_t *pend, int *vote) { cam_cv_route(kind, cvm, pend, vote); }

// R10: the generation of the candidate the pair belongs to (c236tier.h keeps it with the frame)
uint32_t gv_camtrust_gen(void) { return __atomic_load_n(&CT.gen, __ATOMIC_ACQUIRE); }

// R10 (submit thread, the 2.36 harvest of a frame whose cv8 ran for CAMPROD): hand CAM1 + F cur + L2 to the IO thread
void gv_camtrust_harvest(uint32_t gen, const volatile float *cam1, const volatile float *fc, const volatile uint8_t *l2,
                         const volatile uint8_t *l2p)
{
    if (!g_camrun || !cam1 || !fc || !l2 || !__atomic_load_n(&g_ctm, __ATOMIC_ACQUIRE)) return;   // CAMPUB: every build
    if (__atomic_load_n(&CTM.full, __ATOMIC_ACQUIRE)) { CT.busy_drops++; return; }   // busy: skip this pair
    memcpy(CTM.cam, (const void *)cam1, sizeof(CTM.cam));
    memcpy(CTM.f, (const void *)fc, sizeof(CTM.f));
    memcpy(CTM.l2, (const void *)l2, sizeof(CTM.l2));
    if (l2p) memcpy(CTM.l2p, (const void *)l2p, sizeof(CTM.l2p));
    CTM.witness = l2p && __atomic_load_n(&CT.ts.state, __ATOMIC_ACQUIRE) == CAM_TS_TRUSTED;
    CTM.gen = gen;
    __atomic_store_n(&CTM.full, 1, __ATOMIC_RELEASE);
}

// R5: the followed matrix of gv frame fr for candidate ci (IO thread; 0 if absent or overwritten meanwhile)
static int camcap_ring_get(uint32_t fr, int ci, cam_vp_t *o)
{
    uint32_t i = fr % CAMCAP_RING;
    if (!fr || __atomic_load_n(&CR[i].frame, __ATOMIC_ACQUIRE) != fr || CR[i].ci != ci) return 0;
    *o = CR[i].vp;
    return __atomic_load_n(&CR[i].frame, __ATOMIC_ACQUIRE) == fr;
}

// R5: the probe's colour / depth grids (still in g_gcc) against the followed matrices of frames (F0 + k, F1 + k),
// k = -1, 0, +1, plus k = 0 with the FAR depth of each cell instead of the nearest. One line per evaluation.
static void camcap_offset_eval(int bank, int ci, uint32_t gw, uint32_t gh, int zrev_t, int eff_zrev, const cam_eval_t *ev)
{
    if (bank < 0 || bank > 1 || !g_gcc) return;
    uint32_t f0 = GCAM.slot_frame[bank][0], f1 = GCAM.slot_frame[bank][1];
    float sv[4] = { -1, -1, -1, -1 }, mt[4] = { -1, -1, -1, -1 }, rot[4] = { -1, -1, -1, -1 };
    int hits = 0;
    for (int j = 0; j < 4; j++) {
        int k = j < 3 ? j - 1 : 0;
        cam_vp_t a, b;
        if (!camcap_ring_get(f0 + (uint32_t)k, ci, &a) || !camcap_ring_get(f1 + (uint32_t)k, ci, &b)) continue;
        cam_hom_t h;
        if (cam_homography(&a, &b, &h) != CAM_HOM_OK) continue;
        cam_hom_zfix(&h, &b, zrev_t);
        cam_eval_t e;
        cam_eval_grid(&h, g_gcc->yf0, g_gcc->yf1, g_gcc->zbuf, 2u, j < 3 ? eff_zrev : !eff_zrev, gw, gh, g_dw, g_dh, NULL,
                      NULL, &e);
        sv[j] = e.sv_s0; mt[j] = e.match_frac; rot[j] = (float)h.ang_deg;
        hits++;
    }
    if (!hits) return;   // no followed matrices of these frames (the follow is not on this candidate yet)
    char t[300];
    snprintf(t, sizeof(t), "CAMCAP offsets #%d f %u/%u: probe sv/s0 %.3f match %.2f | follow k-1 %.3f/%.2f (rot %.2f) | k0 %.3f/%.2f "
             "(rot %.2f) | k+1 %.3f/%.2f (rot %.2f) | k0 far depth %.3f/%.2f | ring hits %d", ci, f0, f1,
             ev ? ev->sv_s0 : -1.f, ev ? ev->match_frac : -1.f, sv[0], mt[0], rot[0], sv[1], mt[1], rot[1], sv[2], mt[2], rot[2],
             sv[3], mt[3], hits);
    gvcam_say(t);
}

// R5: a probe fragment did not retire in 1.5 s: say what the slots hold, then retry (up to 8 times per session)
static int camcap_stuck_retry(int st0, int st1, int d0, int d1)
{
    volatile uint64_t *c0 = (volatile uint64_t *)GVCAM_CTL(0), *c1 = (volatile uint64_t *)GVCAM_CTL(1);
    char t[300];
    snprintf(t, sizeof(t), "CAMCAP stuck #%u: st %d/%d retired %d/%d | fs %u/%u label %u/%u | frames %u/%u (now %u) | "
             "cmask %u/%u | armed %llu us ago | io %s", g_cc_stuck_n + 1u, st0, st1, d0, d1, GCS[0].fs, GCS[1].fs,
             (uint32_t)c0[1], (uint32_t)c1[1], GCS[0].frame, GCS[1].frame, R.frames, GCS[0].cmask, GCS[1].cmask,
             (unsigned long long)(sceKernelGetProcessTime() - GCAM.t_arm), g_cc_stuck_n < 8u ? "retry" : "stop");
    gvcam_say(t);
    if (g_cc_stuck_n >= 8u) return 0;
    g_cc_stuck_n++;
    GCAM.last_probe_frame = R.frames ? R.frames : 1u;
    return 1;
}

// R9: the CAMPROD line (IO thread, every 20 s): gvcam state, follow, the window's most-moving self-check, the watchdog
static void camprod_io_line(void)
{
    char st[96];
    if (CT.ts.state == CAM_TS_DROPPED) snprintf(st, sizeof(st), "dropped (watchdog; no new search this session)");
    else if (CF.dead) snprintf(st, sizeof(st), "dropped (follow off)");
    else if (!gvcam_no_vectors()) snprintf(st, sizeof(st), "inactive: the title has game vectors (search on or trusted)");
    else if (CT.ts.state == CAM_TS_TRUSTED) snprintf(st, sizeof(st), "trusted (drops %u)", CT.ts.drops);
    else if (!CT.have) snprintf(st, sizeof(st), "searching: no candidate (%s)", camcap_state());
    else snprintf(st, sizeof(st), "searching %u/%u (motion change %.1f px, drops %u)", CT.ts.run,
                  CT.ts.k_need ? CT.ts.k_need : CAM_TS_K, (double)CT.ts.dmot, CT.ts.drops);
    const cam_pv_t *v = &CT.last;
    char t[900];
    snprintf(t, sizeof(t), "CAMPROD %s | cand #%d %010llx +%u dw fx %.3f (fails %u/%u, switches %u, %u candidates) | follow frames %u "
             "used %u walks %u (timeouts %u, skipped %u, empty in a row %u, in the build %u) cheap %u proven %u unproven %u "
             "(both new %u, stale half %u; gaps %u, unverified pairs %u, build no-walk %u) miss %u | votes pass %u fail %u "
             "still %u none %u (blocks %u, reach %u, ambiguous %u, weak %u; dropped busy %u old %u) | last moving pair: %s cam med %.2f px in2 "
             "%.0f %% intol %.0f %% (tol %.2f; zero %.2f px, trans %.2f px) blocks %u | watchdog %u of last %u failed",
             st, CT.have ? CT.ci : -1, (unsigned long long)CT.base, CT.off_dw, (double)CT.fx, CT.ts.cand_fail, CAM_TS_M,
             CT.ts.switches, CT.ncand_seen, CF.frames, CF.used, CF.walks, CF.timeouts, CQ.skipped, g_cc_walk_fail, CQ.buildwalks,
             CQ.hits, CQ.proven, CQ.unproven, CQ.bothnew, CQ.stalehalf, CQ.gaps, CT.unverified_pairs, CQ.nowalk, CQ.misses, CT.ts.pass, CT.ts.fail, CT.ts.still, CT.ts.none, CT.none_blocks, CT.none_reach,
             CT.none_ambig, CT.none_weak, CT.busy_drops, CT.gen_drops, !CT.have_last ? "none" : v->vote == CAM_VOTE_PASS ? "pass" : "fail",
             (double)v->cam_med, 100.0 * v->in2, 100.0 * v->intol, (double)v->tol, (double)v->zero_med, (double)v->trans_med,
             v->n, (unsigned)__builtin_popcount(CT.ts.wd.hist), CT.ts.wd.n);
    gvcam_say(t);
    // R12b: how the open frames were decided (camcap_cheap / camcap_scan); 'chain' = consecutive proven captures now
    snprintf(t, sizeof(t), "CAMPROD scan: reg %03x | scans %u (%u us avg, %u max): proved A %u B %u still %u, binds the old "
             "matrix %u, none %u, unsure %u (bad %u unreadable %u load %u time %u depth %u), busy %u | re-checks confirmed %u "
             "conflict %u | content restarts %u | chain %u, undecided in a row %u",
             CF.ud_reg, CQ.scans, CQ.scans ? CQ.scan_us_sum / CQ.scans : 0u, CQ.scan_us_max, CQ.scan_a, CQ.scan_b,
             CQ.scan_still, CQ.scan_anchor, CQ.scan_none, CQ.scan_unsure, CQ.scan_why[CAM_UDS_WHY_BAD],
             CQ.scan_why[CAM_UDS_WHY_UNREAD], CQ.scan_why[CAM_UDS_WHY_LOAD], CQ.scan_why[CAM_UDS_WHY_TIME],
             CQ.scan_why[CAM_UDS_WHY_DEPTH], CQ.scan_busy, CQ.scan_conf, CQ.scan_conflict, CQ.restarts, CQ.vchain, CQ.scan_fail_run);
    gvcam_say(t);
}

// IO thread: one line per 20 s
static void camcap_io_tick(uint64_t now)
{
    if (!g_camcap && !g_camrun) return;
    if (g_camrun) {
        camtrust_io();   // R10: every IO tick (the vote of the mailbox, the candidate)
        if (__atomic_load_n(&CC.wd_said, __ATOMIC_ACQUIRE) == 1) {
            __atomic_store_n(&CC.wd_said, 2, __ATOMIC_RELEASE);
            char t[200];
            snprintf(t, sizeof(t), "CAMPROD watchdog tripped: %u of the last %u moving self-checks failed (pass %u fail %u in "
                     "total): follow and camvec off for this session", (unsigned)__builtin_popcount(CC.wd.hist), CC.wd.n,
                     CC.wd.pass, CC.wd.fail);
            gvcam_say(t);
        }
        if (CC.t_log && now - CC.t_log < CAMCAP_LOG_US) return;
        CC.t_log = now;
        camprod_io_line();
        return;
    }
    if (CC.t_log && now - CC.t_log < CAMCAP_LOG_US) return;
    CC.t_log = now;
    int bi = -1;
    for (int i = 0; i < GCAM.ncand; i++) {
        const gvcam_cand_t *c = &GCAM.cand[i];
        if (!c->used) continue;
        if (bi < 0 || c->tr.trusted > GCAM.cand[bi].tr.trusted ||
            (c->tr.trusted == GCAM.cand[bi].tr.trusted && c->tr.good > GCAM.cand[bi].tr.good)) bi = i;
    }
    const gvcam_cand_t *c = bi >= 0 ? &GCAM.cand[bi] : NULL;
    cam_cap_check_t a, b;
    int ha = 0, hb = 0, zrev = 0;
    uint32_t ckn = 0;
    uint64_t ckt = 0;
    int cktr = 0;
    double cknear = 0.0, ckfx = 0.0;
    for (int k = 0; k < 3; k++) {
        uint32_t v0 = __atomic_load_n(&CC.ver, __ATOMIC_ACQUIRE);
        if (v0 & 1u) continue;
        a = CC.ck; b = CC.ck1; ha = CC.ck_have; hb = CC.ck1_have; zrev = CC.zrev; ckn = CC.ck_n; ckt = CC.ck_t;
        cktr = CC.ck_trusted; cknear = CC.ck_near; ckfx = CC.ck_fx;
        if (__atomic_load_n(&CC.ver, __ATOMIC_ACQUIRE) == v0) break;
        ha = hb = 0;
    }
    char t[480];
    int o = snprintf(t, sizeof(t), "CAMCAP %s | cand #%d %010llx %s:%u:%u %s off +%u prev %d %s/%s %u/%u hfov %.1f | "
                     "follow frames %u caps %u pairs %u walks %u (%u us avg, %u max) cheap %u/%u miss %u not found %u no copy %u bad %u cuts %u"
                     " | LOCK vote %d (pass %u fail %u still %u)",
                     camcap_state(), bi, c ? (unsigned long long)c->base : 0ull, c ? cam_stage_name(c->stage) : "-",
                     c ? (unsigned)c->ud_slot : 0u, c ? (unsigned)c->tbl_dw : 0u, c ? cam_kind_name(c->kind) : "-",
                     c ? c->off_dw : 0u, c ? (int)c->prev_dw : -1, c ? cam_layout_name(c->layout) : "-",
                     c ? cam_zmode_name(c->zmode) : "-", c ? c->tr.good : 0u, CAM_TRUST_TARGET,
                     c ? cam_hfov_deg((double)c->fx) : 0.0, CC.frames, CC.caps, CC.pairs, CF.walks,
                     CF.walks ? CF.walk_us_sum / CF.walks : 0u, CF.walk_us_max, CQ.hits, CQ.hits + CQ.walks, CQ.misses, CF.notfound,
                     CF.nocopy, CF.bad, CF.cuts,
                     __atomic_load_n(&g_cammv_conf, __ATOMIC_ACQUIRE), CC.pass_n, CC.fail_n, CC.still_n);
    if (o < 0) o = 0;
    if ((size_t)o >= sizeof(t)) o = (int)sizeof(t) - 1;
    gvcam_say(t);
    if (!ckn) {
        gvcam_say("CAMCAP check: none yet (needs a followed candidate (from its first good check), a 2.36 tier frame, /data/bb_probe/zcam 1)");
        return;
    }
    if (!ha) {
        snprintf(t, sizeof(t), "CAMCAP check #%u: no followed pair (follow frames %u caps %u pairs %u; the follow starts on a "
                 "candidate with a good check or 10 checks, not camera-relative / CS)", ckn, CC.frames, CC.caps, CC.pairs);
        gvcam_say(t);
        return;
    }
    snprintf(t, sizeof(t), "CAMCAP check #%u %s fx %.3f near %s%.5f (%.1f s ago, %s Z): T-1,T status %d far %u/%u med %.2f px in2 %.0f%% | all "
             "med %.2f in2 %.0f%% | far |F| med %.2f, |cam| med %.2f | T-2,T-1 %s far med %.2f in2 %.0f%%",
             ckn, cktr ? "trusted" : "UNTRUSTED", ckfx, cknear > 0.0 ? "scene " : "own ", cknear,
             ckt && now > ckt ? (double)(now - ckt) / 1e6 : 0.0, zrev ? "reversed" : "normal",
             ha ? a.status : -9, ha ? a.n_far : 0u, ha ? a.n_ok : 0u, ha ? (double)a.med_far : -1.0,
             ha ? 100.0 * a.in2_far : 0.0, ha ? (double)a.med_all : -1.0, ha ? 100.0 * a.in2_all : 0.0,
             ha ? (double)a.med_zero_far : -1.0, ha ? (double)a.med_cam_far : -1.0, hb ? "ok" : "none",
             hb ? (double)b.med_far : -1.0, hb ? 100.0 * b.in2_far : 0.0);
    gvcam_say(t);
    CC.ck_new = 1;   // R7: the next window keeps its most-moving check
}
