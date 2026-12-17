// gvevpack.h - the evidence pack (evpack.h): the IO-thread glue. Included ONCE by gv.c right before searchmode (it uses
// gv.c statics: V, Z, ZP, P, S, g_mvc, the TAA detector, GCAM / GQ / GE of gvcam.h / gvpairs.h, mv_confirmed_holding).
// Inert (one pointer test per IO tick) until main.c binds the writer (gv_evpack_bind); inert for good once both parts
// of this title and build are written (or the flag says off). The game thread only sees g_evp_hot (part A rounds).

static const evp_ops_t *g_evo = NULL;
static size_t (*g_evp_state_fn)(char *out, size_t cap) = NULL;
static volatile int g_evp_hot = 0;      // game thread: hand submit entry lists / flips to the pack's writer
static evp_t EVP;
static evp_cfg_t EVC;
static int g_evp_init = 0, g_evp_hold = 0, g_evp_relpend = 0, g_evp_prev = 0;
static char g_evp_part = 0;
static void *g_evp_blk = NULL;
static size_t g_evp_blk_sz = 0;

void gv_evpack_bind(const evp_ops_t *ops, size_t (*state)(char *out, size_t cap))
{
    if (!g_evo && ops) { g_evo = ops; g_evp_state_fn = state; }
}
// game thread (gv_rewrite / gv_frame_end, not LOCKED): part A's rounds want the entry lists
static void evp_submit(uint32_t count, void *const dcb[], const uint32_t *dcbSz)
{
    if (__atomic_load_n(&g_evp_hot, __ATOMIC_RELAXED)) g_evo->submit(count, dcb, dcbSz);
}
static void evp_flip(void)
{
    if (__atomic_load_n(&g_evp_hot, __ATOMIC_RELAXED)) g_evo->flip();
}
static int evp_hold_lock(void) { return g_evp_hold; }
static int evp_wants_scan(void) { return g_evo && (!g_evp_init || !evp_quiet(&EVP)); }

static void evp_say(const char *s)
{
    lg("%s\n", s);
    if (g_evo && g_evo->is_open()) g_evo->text(s);
}

static void evp_marker_path(char *p, size_t n) { snprintf(p, n, GV_DIR "/evpack-%s.done", g_title); }
// EVPACK-b (review M1): the whole file, in 512-byte pieces (it grows with every build); bits as evp_mscan_t.has
static uint32_t evp_marker_read(void)
{
    char p[96], b[512];
    evp_marker_path(p, sizeof(p));
    evp_mscan_t m;
    memset(&m, 0, sizeof(m));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    for (int k = 0; k < 4096; k++) {   // <= 2 MB: a marker file is a few lines per build
        long n = (long)sceKernelRead(fd, b, sizeof(b));
        if (n <= 0) break;
        evp_mscan_feed(&m, b, (size_t)n, VCFG_BUILD_SHA);
    }
    sceKernelClose(fd);
    return evp_mscan_end(&m, VCFG_BUILD_SHA);
}
static void evp_marker_add(char phase)
{
    char p[96], l[64];
    evp_marker_path(p, sizeof(p));
    int n = evp_marker_line(l, sizeof(l), phase, VCFG_BUILD_SHA, g_appver);
    int fd = sceKernelOpen(p, 0x209 /*O_WRONLY|O_CREAT|O_APPEND*/, 0666);
    if (fd >= 0) { if (n > 0) sceKernelWrite(fd, l, (size_t)n); sceKernelClose(fd); }
    else lg("EVPACK: cannot write the marker %s\n", p);
}

// depthfix gameplay signal: the proven depth (z-tested draws, plausible >= 30 canvas frames) + game-size scans; a title
// whose depth is never proven: 8 game-size scans and 60 s after the first one; without depth_fg: 4 scans and 20 s
static int evp_gameplay(uint64_t now)
{
    uint32_t gn = __atomic_load_n(&g_gvc_game_n, __ATOMIC_ACQUIRE);
    uint64_t t0 = g_sum_t_game0, dt = t0 && now > t0 ? now - t0 : 0;
    if (g_zfg && ZP.ok && gn >= EVP_GAME_SCANS) return 1;
    if (g_zfg) return gn >= 8u && dt >= 60000000ull;
    return gn >= 2u * EVP_GAME_SCANS && dt >= 20000000ull;
}

static void evp_file_lines(const char *what, const char *path)
{
    char b[640];
    int fd = sceKernelOpen(path, 0, 0), n = -1;
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, sizeof(b) - 1u); sceKernelClose(fd); }
    if (n <= 0) return;
    b[n] = 0;
    char *s = b;
    for (int k = 0; k < 8 && *s; k++) {
        char *e = s;
        while (*e && *e != '\n') e++;
        int last = !*e;
        *e = 0;
        if (*s) { char t[720]; snprintf(t, sizeof(t), "SNAP %s: %s", what, s); g_evo->text(t); }
        if (last) break;
        s = e + 1;
    }
}

// the decision snapshot: everything the plugin decided for this title so far, as TEXT lines of the pack
static void evp_snapshot(const char *tag, uint64_t now)
{
    char t[640];
    uint64_t t0 = g_sum_t_game0;
    snprintf(t, sizeof(t), "SNAP %s: title %s ver %s git %s boot %08x | part %c | %.1f s since the first game scan | why %d",
             tag, g_title, g_appver, VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(), g_evp_part,
             t0 && now > t0 ? (double)(now - t0) / 1e6 : -1.0, EVP.why);
    g_evo->text(t);
    if (g_evp_state_fn && g_evp_state_fn(t, sizeof(t))) g_evo->text(t);   // main.c: ladder / memory / display / flags
    snprintf(t, sizeof(t), "SNAP search: locked %d slow %d mv_done %d gaveup %d cvoff %d scan_done %d scan_only %d cam_only %d "
             "| scans %u game %u | said 0x%x | good v %u z %u | zero-cand scans %u", __atomic_load_n(&g_search_locked, __ATOMIC_ACQUIRE),
             __atomic_load_n(&g_search_slow, __ATOMIC_ACQUIRE), __atomic_load_n(&g_mv_done, __ATOMIC_ACQUIRE), g_mvw_gaveup,
             0, g_scan_done, g_scan_only, g_cam_only_scan, P.scans, __atomic_load_n(&g_gvc_game_n, __ATOMIC_ACQUIRE),
             (unsigned)g_sum_said, __atomic_load_n(&g_gvc_vgood, __ATOMIC_ACQUIRE), __atomic_load_n(&g_gvc_zgood, __ATOMIC_ACQUIRE),
             g_zero_cand_scans);
    g_evo->text(t);
    snprintf(t, sizeof(t), "SNAP V: ok %d addr %010llx %s %s %ux%u pitch %u allocH %u tile %u | wide %d decode '%s' %d/%d "
             "(%.4g %.4g %.4g %.4g) | seeded %d conf %d drops %u | score %d tok %d", __atomic_load_n(&V.ok, __ATOMIC_ACQUIRE),
             (unsigned long long)V.addr, pm4_fmt_name(0, V.d.fmt), pm4_num_name(V.d.num), V.w, V.h, V.d.pitch, V.d.alloc_h,
             V.d.tile, V.wide, V.wide ? V.dec.name : "std", V.hyp + 1, V.nhyp, (double)V.dec.ax, (double)V.dec.ay,
             (double)V.dec.bx, (double)V.dec.by, V.seeded, __atomic_load_n(&V.id, __ATOMIC_ACQUIRE), V.id_miss,
             g_gvc_vscore, g_gvc_vtok);
    g_evo->text(t);
    snprintf(t, sizeof(t), "SNAP Z: ok %d addr %010llx %s %ux%u pitch %u allocH %u tile %u %s Z seeded %d | proven %d %010llx "
             "%s Z | stale %d | pairs depth %d %010llx %ux%u | TAA depth %010llx", __atomic_load_n(&Z.ok, __ATOMIC_ACQUIRE),
             (unsigned long long)Z.addr, pm4_fmt_name(1, Z.d.fmt), Z.w, Z.h, Z.d.pitch, Z.d.alloc_h, Z.d.tile,
             Z.zrev ? "reversed" : "normal", Z.seeded, ZP.ok, (unsigned long long)ZP.addr, ZP.zrev ? "reversed" : "normal",
             z_stale_now(), S.depth_ok, (unsigned long long)S.zaddr, S.zw, S.zh, (unsigned long long)g_taa_depth);
    g_evo->text(t);
    snprintf(t, sizeof(t), "SNAP TAA: found %u none %u unconfirmed %u | vel %010llx hist %010llx depth %010llx | %s%s",
             g_taa_found, g_taa_none, g_taa_cand, (unsigned long long)g_taa_vel, (unsigned long long)g_taa_hist,
             (unsigned long long)g_taa_depth, g_taa_boost ? "boost" : "shadow", g_taa_skip ? " skip" : "");
    g_evo->text(t);
    for (int k = 0; k < g_mvc_n; k++) {
        const mv_cand_t *c = &g_mvc[k];
        snprintf(t, sizeof(t), "SNAP cand %d: %010llx %s %s %ux%u pitch %u tile %u | score %d draws %u zdraws %u wdraws %u "
                 "fdraws %u late %u taa %u flags %04x seen %u", k, (unsigned long long)c->base, pm4_fmt_name(0, c->d.fmt),
                 pm4_num_name(c->d.num), c->w, c->h, c->d.pitch, c->d.tile, c->score, c->draws, c->zdraws, c->wdraws,
                 c->fdraws, c->late, c->taa, c->flags, c->seen);
        g_evo->text(t);
    }
    for (int k = 0; k < GQ.nvc; k++) {
        snprintf(t, sizeof(t), "SNAP pairs cand %d: %010llx %s %ux%u score %d draws %u flags %04x", k,
                 (unsigned long long)GQ.vc[k].base, pm4_fmt_name(0, GQ.vc[k].d.fmt), GQ.vc[k].w, GQ.vc[k].h, GQ.vc[k].score,
                 GQ.vc[k].draws, GQ.vc[k].flags);
        g_evo->text(t);
    }
    for (int k = 0; k < GQ.nv32; k++) {
        snprintf(t, sizeof(t), "SNAP 32_32 cand %d: %010llx %s %ux%u draws %u flags %04x", k, (unsigned long long)GQ.v32[k].base,
                 pm4_num_name(GQ.v32[k].d.num), GQ.v32[k].w, GQ.v32[k].h, GQ.v32[k].draws, GQ.v32[k].flags);
        g_evo->text(t);
    }
    for (int k = 0; k < GQ.nzx; k++) {
        snprintf(t, sizeof(t), "SNAP depth %d: %010llx %s %ux%u draws %u flags %04x%s", k, (unsigned long long)GQ.zx[k].base,
                 pm4_fmt_name(1, GQ.zx[k].d.fmt), GQ.zx[k].w, GQ.zx[k].h, GQ.zx[k].draws, GQ.zx[k].flags,
                 GQ.zx[k].base == Z.addr ? " (chosen)" : GQ.zx[k].base == g_taa_depth ? " (TAA)" : "");
        g_evo->text(t);
    }
    snprintf(t, sizeof(t), "SNAP cam: cam_cb %d active %d trusted %d done %d nwatch %d probes %u evals %u", g_camcb,
             gvcam_active(), GCAM.trusted_any, __atomic_load_n(&GCAM.done, __ATOMIC_ACQUIRE),
             __atomic_load_n(&GCAM.nwatch, __ATOMIC_ACQUIRE), GCAM.probes, GCAM.evals);
    g_evo->text(t);
    for (int k = 0; k < GVCAM_MAX_CAND; k++) {
        const gvcam_cand_t *c = &GCAM.cand[k];
        if (!c->used) continue;
        snprintf(t, sizeof(t), "SNAP cam cand %d: %010llx bytes %u off_dw %u prev_dw %d vp_known %u stage %u kind %u score %d "
                 "dead %d seeded %d cs_taa %u", k, (unsigned long long)c->base, c->bytes, c->off_dw, (int)c->prev_dw,
                 c->vp_known, c->stage, c->kind, c->score, c->dead, c->seeded, c->cs_taa);
        g_evo->text(t);
    }
    if (g_gvc_cam[0]) { snprintf(t, sizeof(t), "SNAP cam cache: %s", g_gvc_cam); g_evo->text(t); }
    char p[96];
    snprintf(p, sizeof(p), GV_DIR "/gvcache-%s.txt", g_title); evp_file_lines("gvcache", p);
    static const char *memo[] = { "classic-%s.auto", "scanout-%s.early", "netpool-%s.nopool", "late60-%s.strike" };
    char ml[200]; size_t mo = 0; ml[0] = 0;
    for (size_t i = 0; i < sizeof(memo) / sizeof(memo[0]); i++) {
        char f[64];
        snprintf(f, sizeof(f), memo[i], g_title);
        snprintf(p, sizeof(p), GV_DIR "/%s", f);
        int fd = sceKernelOpen(p, 0, 0);
        if (fd >= 0) {
            sceKernelClose(fd);
            int k = snprintf(ml + mo, sizeof(ml) - mo, "%s%s", mo ? ", " : "", f);
            if (k > 0 && (size_t)k < sizeof(ml) - mo) mo += (size_t)k;
        }
    }
    size_t fa = 0;
    ((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa);
    snprintf(t, sizeof(t), "SNAP memo files: %s | FlexibleMemory free 0x%zx", mo ? ml : "none", fa);
    g_evo->text(t);
}

// CAMCB records: the camera constant buffers gvcam copied for the two frames of the preview pair (bank 0 = pairs)
static void evp_cam_record(const evp_ops_t *w, uint32_t frame0, uint32_t frame1)
{
    if (!w || !gvcam_active() || !g_gcm || !g_gcc) return;
    uint32_t nrec = 0;
    for (int s = 0; s < 2; s++) {
        int nw = GCAM.slot_nwatch[0][s];
        uint32_t cm = GCAM.slot_cb_mask[0][s], cpu = GCAM.slot_cpu_mask[0][s];
        for (int k = 0; k < nw && k < PM4_MAX_CAM_WATCH; k++) {
            if (!((cm >> k) & 1u)) continue;
            int on_cpu = (int)((cpu >> k) & 1u);
            uint32_t b = on_cpu ? ((GCAM.slot_bytes[0][s][k] + 3u) & ~3u) : GCAM.slot_gpu_bytes[0][s][k];
            if (b > 4096u) b = 4096u;
            if (b < 64u) continue;
            const uint8_t *src = on_cpu ? g_gcc->cb_cpu[0][s][k] : GVCAM_CB(0, s, k);
            struct { uint32_t slot, watch; uint64_t va; uint32_t bytes, frame, how, zero; } h =
                { (uint32_t)s, (uint32_t)k, GCAM.slot_va[0][s][k], b, s ? frame1 : frame0, on_cpu ? 1u : 2u, 0u };
            if (!w->rec_open(EVP_R_CAMCB, (uint32_t)sizeof(h) + b)) return;
            w->rec_put(&h, sizeof(h));
            w->rec_put(src, b);
            w->rec_close();
            nrec++;
        }
    }
    char t[96];
    snprintf(t, sizeof(t), "CAMCB %u constant buffers of frames %u,%u", nrec, frame0, frame1);
    w->text(t);
}

static void evp_open_part(char part, uint64_t now)
{
    char path[112], old[120], line[200];
    g_evp_part = part;
    evp_marker_add((char)(part - 'A' + 'a'));   // before anything risky: a crash in this part never repeats
    snprintf(path, sizeof(path), GV_DIR "/evpack-%s-%s-%c.bin", g_title, g_appver[0] ? g_appver : "unknown",
             (char)(part - 'A' + 'a'));
    snprintf(old, sizeof(old), GV_DIR "/evpack-%s-%s-%c.old.bin", g_title, g_appver[0] ? g_appver : "unknown",
             (char)(part - 'A' + 'a'));
    if (part == 'A') {   // the rounds' tables: FlexibleMemory, only with EVP_FLEX_MARGIN more left for the game
        size_t need = (g_evo->mem_need() + 0xFFFFu) & ~(size_t)0xFFFFu, fa = 0;
        if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa) == 0 && fa >= need + EVP_FLEX_MARGIN) {
            void *raw = NULL;
            if (sceKernelMapFlexibleMemory(&raw, need, 0x3 /*CPU RW*/, 0) == 0 && raw) { g_evp_blk = raw; g_evp_blk_sz = need; }
        }
        g_evo->quiesce();
        g_evo->attach(g_evp_blk);
        g_evo->set_rounds(EVC.rounds, EVP_CAP_A, EVP_RESERVE);
        if (!g_evp_blk) lg("EVPACK: FlexibleMemory free 0x%zx < 0x%zx + %u MB for the game: PM4 rounds skipped\n", fa, need,
                           EVP_FLEX_MARGIN >> 20);
    } else g_evo->set_rounds(1, EVP_CAP_B, 0);
    snprintf(line, sizeof(line), "OPEN evpack part %c title %s ver %s git %s boot %08x cap %u MB rounds %u%s", part, g_title,
             g_appver[0] ? g_appver : "?", VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(),
             (part == 'A' ? EVP_CAP_A : EVP_CAP_B) >> 20, part == 'A' ? EVC.rounds : 0u,
             part == 'A' && !g_evp_blk ? " (no memory for the rounds)" : "");
    if (!g_evo->open(path, old, line)) { lg("EVPACK: cannot open %s: part %c off\n", path, part); return; }
    lg("EVPACK part %c: %s\n", part, path);
    evp_snapshot(part == 'A' ? "A start" : EVP.why == EVP_WHY_LOCK ? "B at LOCK" : EVP.why == EVP_WHY_FAIL ?
                 "B at give-up" : "B after 10 min", now);
    g_evo->flush();
    if (part == 'A' && g_evp_blk) {
        g_evo->game_frame(1000u);   // gameplay is decided here: the rounds may start on the next published frame
        __atomic_store_n(&g_evp_hot, 1, __ATOMIC_RELEASE);
    }
    g_evp_prev = 0;
}

static void evp_close_part(char part, uint64_t now)
{
    __atomic_store_n(&g_evp_hot, 0, __ATOMIC_RELEASE);
    g_evp_relpend = !gvp_ev_release();
    if (g_evo->is_open()) {
        char t[160];
        snprintf(t, sizeof(t), "EVPACK part %c: rounds %u, preview %s (still pairs rejected %u), %u bytes", part,
                 g_evo->round(), g_evp_prev > 0 ? "written" : g_evp_prev < 0 ? "impossible" : "none (no pair in time)",
                 GE.still, g_evo->bytes());
        evp_snapshot(part == 'A' ? "A end" : "B end", now);
        g_evo->text(t);
        lg("%s\n", t);
        g_evo->close(part == 'A' ? "part A done" : "part B done");
    } else g_evo->quiesce();
    if (g_evp_blk) {   // the game thread is quiet (close / quiesce): the tables can go
        g_evo->attach(NULL);
        sceKernelMunmap(g_evp_blk, g_evp_blk_sz);
        g_evp_blk = NULL; g_evp_blk_sz = 0;
    }
    evp_marker_add(part);
}

// IO thread, every gv_io_tick (g_probe, g_live), before searchmode: runs the parts, decides the LOCK hold
static void evp_tick(uint64_t now)
{
    g_evp_hold = 0;
    if (!g_evo) return;
    if (g_evp_relpend) g_evp_relpend = !gvp_ev_release();
    if (g_evp_init && evp_quiet(&EVP)) return;
    if (!g_evp_init) {
        if (!g_title[0] || !strncmp(g_title, "UNKNOWN", 7)) return;
        g_evp_init = 1;
        char b[512];
        int fd = sceKernelOpen(GV_DIR "/evpack", 0, 0), n = -1;
        if (fd >= 0) { n = (int)sceKernelRead(fd, b, sizeof(b) - 1u); sceKernelClose(fd); }
        if (n >= 0) b[n] = 0;
        evp_cfg_parse(&EVC, n >= 0 ? b : NULL);
        uint32_t mh = evp_marker_read();
        int as = !EVC.again && (mh & 3u);
        int bs = !EVC.again && (mh & 12u);
        if (EVC.again) lg("EVPACK %s: 'again' (dev only): the marker incl. the crash lines a / b is ignored\n", g_title);
        evp_init(&EVP, EVC.on, as, bs);
        g_evo->set_readable(prof_rd);
        GE.cam = evp_cam_record;
        lg("EVPACK %s: %s%s%s rounds %u\n", g_title, EVC.on ? "on" : "off (flag)",
           as ? ((mh & 2u) ? ", part A written by this build" :
                 ", part A was interrupted in an earlier launch (not repeated)") : "",
           bs ? ", part B already done or attempted" : "", EVC.rounds);
        if (evp_quiet(&EVP)) return;
    }
    GE.taa_vel = g_taa_vel; GE.taa_hist = g_taa_hist; GE.taa_depth = g_taa_depth;   // for gvp_scan / gvp_plan_ev
    int locked = __atomic_load_n(&g_search_locked, __ATOMIC_ACQUIRE);
    evp_in_t in;
    memset(&in, 0, sizeof(in));
    in.now = now;
    in.locked = locked;
    in.gameplay = evp_gameplay(now);
    in.want_lock = !locked && !P.active && (mv_confirmed_holding() || cam_confirmed_holding());
    in.verdict_fail = __atomic_load_n(&g_mv_done, __ATOMIC_ACQUIRE) || g_mvw_gaveup || (g_sum_said & 8u);
    in.rounds_done = g_evp_blk ? g_evo->rounds_done() : (EVP.st == EVP_A);   // CAMLIVE: open_part('A') maps g_evp_blk below
    if (GE.result) { g_evp_prev = GE.result; GE.result = 0; if (g_evo->is_open()) g_evo->flush(); }   // crash-safe
    in.preview = g_evp_prev;
    uint32_t a = evp_step(&EVP, &in);
    if (a & EVP_DO_OPEN_A) evp_open_part('A', now);
    if (a & EVP_DO_ROUNDS) {
        g_evo->io_tick(now);
        if (g_evo->rounds_done()) __atomic_store_n(&g_evp_hot, 0, __ATOMIC_RELEASE);
    }
    if (a & EVP_DO_OPEN_B) evp_open_part('B', now);
    if (a & (EVP_DO_PREVIEW | EVP_DO_SHOT)) {
        __atomic_store_n(&g_evp_hot, 0, __ATOMIC_RELEASE);   // rounds over
        if (!g_evo->is_open()) g_evp_prev = -1;
        else if (!GE.req && !g_evp_prev) {
            GE.w = g_evo; GE.result = 0;
            GE.req = (a & EVP_DO_SHOT) ? 2 : 1;
            if (g_scan_only) { GE.req = 0; g_evp_prev = -1; }
        } else if ((a & EVP_DO_SHOT) && GE.req == 1) GE.req = 2;   // hunt over / a LOCK waits
        // the pairs tick does not run while cam-only / after the give-up: run it here for this probe
        if (GE.req && (g_cam_only_scan || __atomic_load_n(&g_mv_done, __ATOMIC_ACQUIRE))) gvp_tick(now);
    }
    if (a & EVP_DO_CLOSE_A) evp_close_part('A', now);
    if (a & EVP_DO_CLOSE_B) evp_close_part('B', now);
    g_evp_hold = (a & EVP_DO_HOLD) != 0;
    if (evp_quiet(&EVP)) lg("EVPACK %s: done for this build (no more evpack work)\n", g_title);
}
