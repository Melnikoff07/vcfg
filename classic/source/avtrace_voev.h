// VOEV: video-out events the GAME receives (DEV BUILDS ONLY, #if VCFG_DEV_REMOTE). Included by main.c inside the pad hook
// block (after padhook_prologue_bad / padhook_hex / padhook_install).
// Switch: LOG_DIR/voev (all titles) or LOG_DIR/voev_<CUSA> (one title), read once in plugin_load. No file: nothing is
// hooked, no thread, one "VOEV: off" line.
//
// Why: a game that registered a flip event may get 2-3 flip events per real frame from our generated flips (CUSA03173
// movie stutter). The first VOEV run counted only filter -13 events with ident 6/7/0x63 and dropped everything else, so
// "0 flip events" could not be told from "flip events with another ident" or "events on another queue". Here every
// event returned by sceKernelWaitEqueue is counted by queue and by raw (filter, ident).
//
// Hooks:
//  - sceVideoOutAddFlipEvent (not in VCFG_2BUF_TEST builds: two_buffer_test.h owns that detour) and
//    sceVideoOutAddVblankEvent: one "VOEV reg" record each (queue id, handle, udata, caller), <= VOEV_NREG.
//  - sceKernelWaitEqueue: per queue calls, timeouts, errors, events; per (filter, ident) bucket the count and, for
//    filter -13 (EVFILT_VIDEO_OUT), the flip data fields: count>1 hits, repeated arg, gap avg/max between events.
//    Flip event data = time:12 | count:4 | arg:48 (count = (data >> 12) & 0xF, arg = data >> 16 signed).
// A queue is matched on the low 32 bits of OrbisKernelEqueue: the game's value carries junk in the high bits
// (test8: eq=20c700000012). The plugin's own monitor queue (g_cc_eq) is skipped.
// Hooks only touch atomics and the tables, never lg(): the report thread (bb_voev) prints once per second:
//   VOEV reg: ...           once per registration
//   VOEV hist: q=<id> ...   per queue that was waited on in that second
// sceKernelWaitEqueue is NEVER unhooked (voev_remove): threads blocked in it return through the hook and its stub.
// With g_voev_on = 0 the hook only passes the call through.
#pragma once
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE

#define VOEV_NQ 8          // queues tracked
#define VOEV_NB 16         // (filter, ident) buckets per queue
#define VOEV_NREG 8        // registration records
#define VOEV_EVFILT_VIDEO_OUT (-13)
#define VOEV_ETIMEDOUT 0x8002003cu

typedef struct {
    volatile uint64_t key;   // 0 free; else 1<<63 | (uint16)filter << 32 | (uint32)ident
    volatile uint32_t n, cnt1, dup, gap_n, gap_max;
    volatile uint64_t gap_sum, prev_t;
    volatile int64_t prev_arg;
    volatile int prev_ok;
} VoevBucket;
typedef struct {
    volatile uint64_t key;   // 0 free; else 1<<32 | queue id (low 32 bits)
    volatile uint32_t reg;   // 1 flip event registered on it, 2 vblank event
    volatile uint32_t calls, tmo, err, ev, ovf;
    VoevBucket b[VOEV_NB];
} VoevQ;
typedef struct {
    volatile uint32_t seq;   // 1 once written
    uint32_t kind;           // 0 flip, 1 vblank
    uint32_t qid;
    int32_t handle;
    void *udata, *caller;
    int32_t rc;
} VoevReg;

static VoevQ g_voev_q[VOEV_NQ];
static volatile uint32_t g_voev_q_ovf;      // waits on queues beyond VOEV_NQ
static VoevReg g_voev_reg[VOEV_NREG];
static volatile uint32_t g_voev_reg_n;
static volatile int g_voev_on, g_voev_quit, g_voev_thr_alive, g_voev_inflight;
static int g_voev_h[3];   // hooked: addflip addvblank waitequeue

#if !VCFG_2BUF_TEST
HOOK_INIT(sceVideoOutAddFlipEvent);
#endif
HOOK_INIT(sceVideoOutAddVblankEvent);
HOOK_INIT(sceKernelWaitEqueue);

static inline uint32_t voev_qid(OrbisKernelEqueue q) { return (uint32_t)(uint64_t)q; }
static inline int voev_is_own(uint32_t qid) { return g_cc_eq_made && qid == voev_qid(g_cc_eq); }

static void voev_max32(volatile uint32_t *m, uint32_t v)
{
    uint32_t o = __atomic_load_n(m, __ATOMIC_RELAXED);
    while (v > o && !__atomic_compare_exchange_n(m, &o, v, 0, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {}
}

// The slot of a queue (claimed on first sight, kept for the run); NULL when all VOEV_NQ are taken by other queues.
static VoevQ *voev_q(uint32_t qid)
{
    uint64_t want = (1ull << 32) | qid;
    for (int i = 0; i < VOEV_NQ; i++) {
        uint64_t k = __atomic_load_n(&g_voev_q[i].key, __ATOMIC_ACQUIRE);
        if (k == want) return &g_voev_q[i];
        if (k == 0) {
            uint64_t z = 0;
            if (__atomic_compare_exchange_n(&g_voev_q[i].key, &z, want, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE) || z == want)
                return &g_voev_q[i];
        }
    }
    return NULL;
}

static VoevBucket *voev_bucket(VoevQ *s, int16_t filter, uint64_t ident)
{
    uint64_t want = (1ull << 63) | ((uint64_t)(uint16_t)filter << 32) | (uint32_t)ident;
    for (int i = 0; i < VOEV_NB; i++) {
        uint64_t k = __atomic_load_n(&s->b[i].key, __ATOMIC_ACQUIRE);
        if (k == want) return &s->b[i];
        if (k == 0) {
            uint64_t z = 0;
            if (__atomic_compare_exchange_n(&s->b[i].key, &z, want, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE) || z == want)
                return &s->b[i];
        }
    }
    return NULL;
}

static void voev_event(VoevQ *s, const OrbisKernelEvent *e, uint64_t t)
{
    __atomic_add_fetch(&s->ev, 1u, __ATOMIC_RELAXED);
    VoevBucket *b = voev_bucket(s, (int16_t)e->filter, (uint64_t)e->ident);
    if (!b) { __atomic_add_fetch(&s->ovf, 1u, __ATOMIC_RELAXED); return; }
    __atomic_add_fetch(&b->n, 1u, __ATOMIC_RELAXED);
    if (e->filter != VOEV_EVFILT_VIDEO_OUT) return;
    int64_t data = (int64_t)e->data;
    if ((((uint64_t)data >> 12) & 0xFu) > 1u) __atomic_add_fetch(&b->cnt1, 1u, __ATOMIC_RELAXED);
    int64_t arg = data >> 16;   // arithmetic shift: sign-extended 48 bits
    if (__atomic_exchange_n(&b->prev_ok, 1, __ATOMIC_RELAXED) && __atomic_load_n(&b->prev_arg, __ATOMIC_RELAXED) == arg)
        __atomic_add_fetch(&b->dup, 1u, __ATOMIC_RELAXED);
    __atomic_store_n(&b->prev_arg, arg, __ATOMIC_RELAXED);
    uint64_t p = __atomic_exchange_n(&b->prev_t, t, __ATOMIC_RELAXED);
    if (p && t >= p) {   // 0: delivered in the same wait as the previous one (a batch)
        uint64_t d = t - p;
        if (d > 0xFFFFFFFFull) d = 0xFFFFFFFFull;
        __atomic_add_fetch(&b->gap_sum, d, __ATOMIC_RELAXED);
        __atomic_add_fetch(&b->gap_n, 1u, __ATOMIC_RELAXED);
        voev_max32(&b->gap_max, (uint32_t)d);
    }
}

static void voev_reg_note(uint32_t kind, OrbisKernelEqueue eq, int32_t h, void *u, void *caller, int32_t rc)
{
    uint32_t qid = voev_qid(eq);
    if (!__atomic_load_n(&g_voev_on, __ATOMIC_ACQUIRE) || voev_is_own(qid)) return;
    if (rc == 0) {
        VoevQ *s = voev_q(qid);
        if (s) __atomic_fetch_or(&s->reg, kind ? 2u : 1u, __ATOMIC_RELAXED);
    }
    uint32_t i = __atomic_fetch_add(&g_voev_reg_n, 1u, __ATOMIC_ACQ_REL);
    if (i >= VOEV_NREG) return;
    g_voev_reg[i].kind = kind; g_voev_reg[i].qid = qid; g_voev_reg[i].handle = h;
    g_voev_reg[i].udata = u; g_voev_reg[i].caller = caller; g_voev_reg[i].rc = rc;
    __atomic_store_n(&g_voev_reg[i].seq, 1u, __ATOMIC_RELEASE);
}

#if !VCFG_2BUF_TEST
static int32_t voev_addflip_hook(OrbisKernelEqueue q, int32_t h, void *u)
{
    __atomic_add_fetch(&g_voev_inflight, 1, __ATOMIC_ACQ_REL);
    int32_t r = HOOK_CONTINUE(sceVideoOutAddFlipEvent, int32_t (*)(OrbisKernelEqueue, int32_t, void *), q, h, u);
    voev_reg_note(0, q, h, u, __builtin_return_address(0), r);
    __atomic_sub_fetch(&g_voev_inflight, 1, __ATOMIC_ACQ_REL);
    return r;
}
#endif
static int32_t voev_addvbl_hook(OrbisKernelEqueue q, int32_t h, void *u)
{
    __atomic_add_fetch(&g_voev_inflight, 1, __ATOMIC_ACQ_REL);
    int32_t r = HOOK_CONTINUE(sceVideoOutAddVblankEvent, int32_t (*)(OrbisKernelEqueue, int32_t, void *), q, h, u);
    voev_reg_note(1, q, h, u, __builtin_return_address(0), r);
    __atomic_sub_fetch(&g_voev_inflight, 1, __ATOMIC_ACQ_REL);
    return r;
}
// Not in g_voev_inflight: it blocks. After the call only atomics and the tables are touched.
static int32_t voev_waiteq_hook(OrbisKernelEqueue q, OrbisKernelEvent *ev, int32_t num, int32_t *out, OrbisKernelUseconds *to)
{
    int32_t r = HOOK_CONTINUE(sceKernelWaitEqueue, int32_t (*)(OrbisKernelEqueue, OrbisKernelEvent *, int32_t, int32_t *, OrbisKernelUseconds *),
                              q, ev, num, out, to);
    if (!__atomic_load_n(&g_voev_on, __ATOMIC_ACQUIRE)) return r;
    uint32_t qid = voev_qid(q);
    if (voev_is_own(qid)) return r;
    VoevQ *s = voev_q(qid);
    if (!s) { __atomic_add_fetch(&g_voev_q_ovf, 1u, __ATOMIC_RELAXED); return r; }
    __atomic_add_fetch(&s->calls, 1u, __ATOMIC_RELAXED);
    if ((uint32_t)r == VOEV_ETIMEDOUT) __atomic_add_fetch(&s->tmo, 1u, __ATOMIC_RELAXED);
    else if (r != 0) __atomic_add_fetch(&s->err, 1u, __ATOMIC_RELAXED);
    else if (ev && out) {
        int32_t n = *out;
        uint64_t t = n > 0 ? sceKernelGetProcessTime() : 0;
        for (int32_t i = 0; i < n && i < num && i < 64; i++) voev_event(s, &ev[i], t);
    }
    return r;
}

// One report round (the thread calls it once per second): new registrations, then one line per queue waited on.
static void voev_report(uint32_t *reg_done)
{
    uint32_t rn = __atomic_load_n(&g_voev_reg_n, __ATOMIC_ACQUIRE);
    if (rn > VOEV_NREG) rn = VOEV_NREG;
    for (; *reg_done < rn; (*reg_done)++) {
        const VoevReg *g = &g_voev_reg[*reg_done];
        if (!__atomic_load_n(&g->seq, __ATOMIC_ACQUIRE)) break;
        lg("VOEV reg: %s q=%x handle=%d udata=%p caller=%p rc=0x%08x\n", g->kind ? "vblank" : "flip", (unsigned)g->qid,
           (int)g->handle, g->udata, g->caller, (unsigned)g->rc);
    }
    uint32_t qo = __atomic_exchange_n(&g_voev_q_ovf, 0u, __ATOMIC_RELAXED);
    if (qo) lg("VOEV hist: %u waits on untracked queues (more than %d)\n", (unsigned)qo, VOEV_NQ);
    for (int i = 0; i < VOEV_NQ; i++) {
        VoevQ *s = &g_voev_q[i];
        uint64_t key = __atomic_load_n(&s->key, __ATOMIC_ACQUIRE);
        if (!key) break;
        uint32_t calls = __atomic_exchange_n(&s->calls, 0u, __ATOMIC_RELAXED);
        uint32_t tmo = __atomic_exchange_n(&s->tmo, 0u, __ATOMIC_RELAXED), err = __atomic_exchange_n(&s->err, 0u, __ATOMIC_RELAXED);
        uint32_t evn = __atomic_exchange_n(&s->ev, 0u, __ATOMIC_RELAXED), ovf = __atomic_exchange_n(&s->ovf, 0u, __ATOMIC_RELAXED);
        if (!calls && !evn) continue;
        uint32_t reg = __atomic_load_n(&s->reg, __ATOMIC_RELAXED);
        char line[1024];
        int o = snprintf(line, sizeof(line), "VOEV hist: q=%x%s%s calls %u tmo %u err %u ev %u ovf %u |", (unsigned)(uint32_t)key,
                         (reg & 1u) ? " reg-flip" : "", (reg & 2u) ? " reg-vbl" : "", calls, tmo, err, evn, ovf);
        for (int j = 0; j < VOEV_NB && o > 0 && o < (int)sizeof(line) - 1; j++) {
            VoevBucket *b = &s->b[j];
            uint64_t bk = __atomic_load_n(&b->key, __ATOMIC_ACQUIRE);
            if (!bk) break;
            uint32_t n = __atomic_exchange_n(&b->n, 0u, __ATOMIC_RELAXED);
            uint32_t cnt1 = __atomic_exchange_n(&b->cnt1, 0u, __ATOMIC_RELAXED), dup = __atomic_exchange_n(&b->dup, 0u, __ATOMIC_RELAXED);
            uint32_t gn = __atomic_exchange_n(&b->gap_n, 0u, __ATOMIC_RELAXED), gx = __atomic_exchange_n(&b->gap_max, 0u, __ATOMIC_RELAXED);
            uint64_t gs = __atomic_exchange_n(&b->gap_sum, 0ull, __ATOMIC_RELAXED);
            if (!n) continue;
            int16_t f = (int16_t)(uint16_t)(bk >> 32);
            uint32_t id = (uint32_t)bk;
            if (f == VOEV_EVFILT_VIDEO_OUT)
                o += snprintf(line + o, sizeof(line) - (size_t)o, " f%d/id%x %u (cnt>1 %u dup-arg %u gap avg/max %u/%u us)", (int)f,
                              (unsigned)id, n, cnt1, dup, gn ? (unsigned)(gs / gn) : 0u, gx);
            else
                o += snprintf(line + o, sizeof(line) - (size_t)o, " f%d/id%x %u", (int)f, (unsigned)id, n);
        }
        lg("%s\n", line);
    }
}

static void *voev_thread(void *arg)
{
    (void)arg;
    uint32_t reg_done = 0;
    while (!__atomic_load_n(&g_voev_quit, __ATOMIC_ACQUIRE)) {
        for (int i = 0; i < 10 && !__atomic_load_n(&g_voev_quit, __ATOMIC_ACQUIRE); i++) sceKernelUsleep(100000);
        if (__atomic_load_n(&g_voev_quit, __ATOMIC_ACQUIRE)) break;
        voev_report(&reg_done);
    }
    __atomic_store_n(&g_voev_thr_alive, 0, __ATOMIC_RELEASE);
    return NULL;
}

// 1 hooked. Same rule as the pad hook: a prologue the stub cannot run from another address is refused and logged.
static int voev_hook(Detour *d, uintptr_t fn, void *hk, const char *name)
{
    char why[80], hex[36];
    size_t len = 0, at = 0;
    padhook_hex(fn, hex, sizeof(hex));
    int bad = fn ? padhook_prologue_bad((const uint8_t *)fn, 14, &len, &at) : 1;
    if (bad) snprintf(why, sizeof(why), "prologue refused (reason %d at +%u)", bad, (unsigned)at);
    else if (!vcfg_hook_install(d, (uint64_t)fn, hk, name)) snprintf(why, sizeof(why), "install failed");
    else {
        lg("VOEV: hooked %s at %p (%u bytes), first bytes %s\n", name, (void *)fn, (unsigned)len, hex);
        return 1;
    }
    lg("VOEV: NOT hooked %s at %p: %s; first bytes %s\n", name, (void *)fn, why, hex);
    return 0;
}

// plugin_load, right after padhook_install (the game has not started yet).
static void voev_install(void)
{
    char p1[64], p2[64];
    OrbisKernelStat st;
    snprintf(p1, sizeof(p1), LOG_DIR "/voev");
    snprintf(p2, sizeof(p2), LOG_DIR "/voev_%s", g_title_id);
    const char *on = sceKernelStat(p1, &st) == 0 ? p1 : (sceKernelStat(p2, &st) == 0 ? p2 : NULL);
    if (!on) { lg("VOEV: off (no %s or %s)\n", p1, p2); return; }
    lg("VOEV: on (file %s): video-out event registrations and sceKernelWaitEqueue (filter, ident) histogram\n", on);
#if !VCFG_2BUF_TEST
    g_voev_h[0] = voev_hook(&Detour_sceVideoOutAddFlipEvent, (uintptr_t)sceVideoOutAddFlipEvent, (void *)&voev_addflip_hook,
                            "sceVideoOutAddFlipEvent");
#else
    lg("VOEV: sceVideoOutAddFlipEvent not hooked (VCFG_2BUF_TEST build: two_buffer_test.h owns it)\n");
#endif
    g_voev_h[1] = voev_hook(&Detour_sceVideoOutAddVblankEvent, (uintptr_t)sceVideoOutAddVblankEvent, (void *)&voev_addvbl_hook,
                            "sceVideoOutAddVblankEvent");
    g_voev_h[2] = voev_hook(&Detour_sceKernelWaitEqueue, (uintptr_t)sceKernelWaitEqueue, (void *)&voev_waiteq_hook,
                            "sceKernelWaitEqueue");
    __atomic_store_n(&g_voev_on, 1, __ATOMIC_RELEASE);
    OrbisPthread th;
    __atomic_store_n(&g_voev_thr_alive, 1, __ATOMIC_RELEASE);
    int rc = scePthreadCreate(&th, NULL, voev_thread, NULL, "bb_voev");
    if (rc) __atomic_store_n(&g_voev_thr_alive, 0, __ATOMIC_RELEASE);
    lg("VOEV: hooks addflip=%d addvblank=%d waitequeue=%d, report thread %s (0x%08x)\n", g_voev_h[0], g_voev_h[1], g_voev_h[2],
       rc ? "FAILED" : "started", (unsigned)rc);
}

// plugin_unload: the report thread returns, and no jump into the plugin stays behind except sceKernelWaitEqueue (see the top).
static void voev_remove(void)
{
    if (!__atomic_load_n(&g_voev_on, __ATOMIC_ACQUIRE)) return;
    __atomic_store_n(&g_voev_on, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_voev_quit, 1, __ATOMIC_RELEASE);
    for (int i = 0; i < 30 && __atomic_load_n(&g_voev_thr_alive, __ATOMIC_ACQUIRE); i++) sceKernelUsleep(10000);
#if !VCFG_2BUF_TEST
    if (g_voev_h[0]) { g_voev_h[0] = 0; UNHOOK(sceVideoOutAddFlipEvent); }
#endif
    if (g_voev_h[1]) { g_voev_h[1] = 0; UNHOOK(sceVideoOutAddVblankEvent); }
    for (int i = 0; i < 50 && __atomic_load_n(&g_voev_inflight, __ATOMIC_ACQUIRE); i++) sceKernelUsleep(10000);   // calls already inside
}

#endif
