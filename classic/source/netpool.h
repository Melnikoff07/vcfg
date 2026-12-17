// netpool: the canvas (the frame-generation net) runs out of the external physhm pool, for every title.
// Flag file /data/bb_probe/netpool: "all" (or "1" / "*") = every title, or a list of CUSA ids (any separators; one id
// stands for its whole regional family, overlay/title_families.h); no file, an empty file or a first token "0" = off:
// nothing below runs, no thread, no kernel call, no log line (= the build before this file).
//
// Service (own thread "bb_np", started at the game's first flip, never in plugin_load, never on the flip path):
//   1. one attempt per game launch: the stage D creator (tools/physhm_creator, unchanged) is sent to the GoldHEN
//      BinLoader on 127.0.0.1:9090 with the D3 code of physhm_probe.h (ph_d_autostart: .bin + .sig check, one send),
//      unless a creator is alive (then its pool is opened; a creator of an older session is told to leave first);
//   2. the pool "/vcfg-phd" is opened by name, checked on the CPU through a short 0x03 view (one word per 16 KB page,
//      unmapped again), mapped 0x33 for the GPU and kept for the session: heartbeat physhm-d.alive every second, as
//      stage D. No GPU dispatch of our own (the io-thread safe-moment problem of stage D2 does not exist here: the net
//      is dispatched by the frame path, inside the submit hook, as the canvas always was);
//   3. the canvas groups that fit the pool are placed by a bump allocator (np_plan), the CPU-written ones (weights,
//      shader code) are written ONCE here, on this thread, timed (CPU access to physhm was ~22 MB/s on the console);
//   4. then the state becomes NP_READY: the canvas decision at frame 120 (main.c safe_try_activate) takes the pool
//      first and game memory for what is left (np_fit). The frame-120 set-up waits for a pending pool at most
//      NP_HOLD_US; a pool that comes later is held but not used in this launch. The decision is made once.
// Any error: everything taken is released, physhm-d.done tells the creator to free at once, state NP_FAILED, the
// canvas decides as before this file. Nothing is retried.
// Charge check (the false GAME-PAYS of the first stage D runs): only the open + map window, a few ms; the 10 s samples
// of the session are information.
// The core between the two markers talks to the kernel through PhOps (physhm_probe.h) and to the canvas through NpX,
// so tools/tests/test_netpool.py runs it on a PC together with the physhm core.
#pragma once

/* netpool core */
#define NP_NG 5
enum { NP_G_SCRATCH = 0, NP_G_WEIGHTS, NP_G_HISTORY, NP_G_CODE, NP_G_DEPTH };   /* in the order of the full canvas pool */
#define NP_ALL ((1u << NP_NG) - 1u)
#define NP_ALIGN 0x10000ull       /* every group: 64 KB, the alignment of the canvas DirectMemory pool */
#define NP_MIN_ALIGN 0x100ull     /* least alignment the GPU takes (T# base address, shader code: 256 bytes) */
enum { NP_OFF = 0, NP_PENDING, NP_READY, NP_FAILED };
#define NP_READY_US 6000000ull    /* wait for the creator's ready file after the send */
#define NP_STALE_US 5000000ull    /* wait for an older session's creator to leave */
#define NP_HOLD_US 6000000ull     /* the frame-120 set-up waits for a pending pool at most this long */
#define NP_BEAT_US 1000000ull
#define NP_SAMPLE_US 10000000ull
#define NP_DIR PH_D_DIR

/* ---- allocator: a bump arena over the pool ---- */
typedef struct {
    uint64_t size, used;
    uint32_t n;
} NpArena;

static void np_arena_init(NpArena *a, uint64_t size)
{
    a->size = size;
    a->used = 0;
    a->n = 0;
}

/* offset of a block of `bytes` aligned to `align` (a power of two, at least NP_MIN_ALIGN), or -1: the caller takes
   game memory for it. Nothing is ever given back: the pool lives as long as the game. */
static int64_t np_arena_alloc(NpArena *a, uint64_t bytes, uint64_t align)
{
    if (!bytes || align < NP_MIN_ALIGN || (align & (align - 1u))) return -1;
    if (a->used > a->size) return -1;
    uint64_t at = (a->used + align - 1u) & ~(align - 1u);
    if (at < a->used || at > a->size || bytes > a->size - at) return -1;
    a->used = at + bytes;
    a->n++;
    return (int64_t)at;
}

/* ---- what goes into a pool of a given size ---- */
typedef struct {
    uint32_t mask;                       /* bit g: group g lives in the pool */
    uint64_t off[NP_NG], bytes[NP_NG];   /* its offset in the pool */
    uint64_t used;                       /* end of the last group, from the same origin as off[] */
    uint64_t adj;                        /* np_plan_at: bytes skipped at the start of the view to reach the 64 KB grid */
} NpPlan;

/* Largest first, each group whole (a group is one allocation; one that does not fit stays in game memory):
   32 / 24 MB: all five; 16 MB: all but the 1080p history; 8 MB: the history alone; 4 MB: nothing (depth + code would
   save under 1 MB of game memory and leave a layout nothing else uses). */
static const uint8_t k_np_order[NP_NG] = { NP_G_SCRATCH, NP_G_HISTORY, NP_G_WEIGHTS, NP_G_DEPTH, NP_G_CODE };
static void np_plan(NpPlan *p, uint64_t pool, const uint64_t *grp)
{
    NpArena a;
    np_arena_init(&a, pool);
    p->mask = 0;
    p->adj = 0;
    for (int g = 0; g < NP_NG; g++) p->off[g] = p->bytes[g] = 0;
    for (int k = 0; k < NP_NG; k++) {
        int g = k_np_order[k];
        int64_t at = np_arena_alloc(&a, grp[g], NP_ALIGN);
        if (at < 0) continue;
        p->mask |= 1u << g;
        p->off[g] = (uint64_t)at;
        p->bytes[g] = grp[g];
    }
    if (!(p->mask & ((1u << NP_G_SCRATCH) | (1u << NP_G_HISTORY)))) {
        p->mask = 0;
        for (int g = 0; g < NP_NG; g++) p->off[g] = p->bytes[g] = 0;
        a.used = 0;
    }
    p->used = a.used;
}

/* The view the kernel gives is NOT on the 64 KB grid: on the console the 0x33 view of the pool always ended in 0x8000
   (203fe8000, 203ff8000, 2027e8000). The groups go on the grid by ABSOLUTE address: the first adj bytes of the view
   (0 or up to 64 KB - 256) stay unused, the plan is made for size - adj, and every offset is from the view start
   (off[g] = adj + offset in the aligned part), so va + off[g] is a 64 KB-aligned GPU address for every consumer.
   A view at ...8000 costs 32 KB: 32 / 24 MB still hold all five groups, 16 MB all but the history, 8 MB nothing
   (8 MB - 32 KB is under the 8 MB history) -> NP-POOL-TOO-SMALL. */
static uint64_t np_view_adj(uint64_t va) { return (NP_ALIGN - (va & (NP_ALIGN - 1u))) & (NP_ALIGN - 1u); }
static void np_plan_at(NpPlan *p, uint64_t va, uint64_t size, const uint64_t *grp)
{
    uint64_t adj = np_view_adj(va);
    np_plan(p, size > adj ? size - adj : 0u, grp);
    if (!p->mask) return;
    for (int g = 0; g < NP_NG; g++)
        if (p->mask & (1u << g)) p->off[g] += adj;
    p->used += adj;
    p->adj = adj;
}

/* ---- does the canvas fit: pool + free game memory ---- */
typedef struct {
    uint64_t scan;          /* the generated-frame scanout, rounded to 2 MB (always game DirectMemory: VideoOut) */
    uint64_t dm_big;        /* largest free DirectMemory block on the 2 MB grid */
    uint64_t dm_64k;        /* largest free DirectMemory block on the 64 KB grid */
    uint64_t flex;          /* free FlexibleMemory */
    uint64_t own;           /* control block + base block (game DirectMemory, CPU-written every frame) */
    uint64_t hist;          /* the 1080p history group */
    uint64_t lite_ring;     /* lite DirectMemory pool without the history (scratch | depth) */
    uint64_t lite_flex;     /* lite FlexibleMemory block (weights + code) */
    uint64_t flex_margin;   /* FlexibleMemory left to the game */
    int have_reserve;       /* the late display reserve already holds the scanout */
    uint64_t margin;        /* np_slim (main.c): the margin beside a fresh scanout; 0 = the 4 MB */
} NpFitIn;
enum { NP_FIT_NONE = 0, NP_FIT_ALL, NP_FIT_NOHIST, NP_FIT_HIST };

/* the rule of main.c canvas_dm_fits for `rest` bytes of game DirectMemory beside the scanout */
static int np_dm_fits(const NpFitIn *in, uint64_t rest)
{
    rest += in->own;
    if (in->have_reserve) return in->dm_64k >= rest;
    return in->dm_big >= in->scan + (in->margin ? in->margin : 0x400000u) && in->dm_big >= in->scan + rest;
}

/* NP_FIT_ALL: the whole canvas pool in the netpool, game memory only for scanout + control + base;
   NP_FIT_NOHIST: all but the history, which takes its own DirectMemory block;
   NP_FIT_HIST: the history in the netpool, the rest as the lite canvas without its history (DirectMemory scratch |
   depth, FlexibleMemory weights + code); NP_FIT_NONE: the pool does not help, decide as without it. */
static int np_fit(const NpPlan *p, const NpFitIn *in)
{
    const uint32_t hist = 1u << NP_G_HISTORY;
    if (p->mask == NP_ALL) return np_dm_fits(in, 0) ? NP_FIT_ALL : NP_FIT_NONE;
    if (p->mask == (NP_ALL & ~hist)) return np_dm_fits(in, in->hist) ? NP_FIT_NOHIST : NP_FIT_NONE;
    if (p->mask == hist)
        return np_dm_fits(in, in->lite_ring) && in->flex >= in->lite_flex + in->flex_margin ? NP_FIT_HIST : NP_FIT_NONE;
    return NP_FIT_NONE;
}

/* ---- flag file ---- */
static int np_tok_ch(char c) { return (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '*'; }

/* same: are two title ids one title (the exact id, or one regional family) */
static int np_flag_on(const char *body, const char *title, int (*same)(const char *, const char *))
{
    int first = 1;
    for (const char *s = body; *s;) {
        while (*s && !np_tok_ch(*s)) s++;
        const char *e = s;
        while (*e && np_tok_ch(*e)) e++;
        int n = (int)(e - s);
        if (!n) break;
        if (first && n == 1 && s[0] == '0') return 0;
        first = 0;
        if (n == 1 && (s[0] == '1' || s[0] == '*')) return 1;
        if (n == 3 && s[0] == 'a' && s[1] == 'l' && s[2] == 'l') return 1;
        if (n == 9 && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A') {
            char id[10];
            for (int i = 0; i < 9; i++) id[i] = s[i];
            id[9] = 0;
            if (same(id, title)) return 1;
        }
        s = e;
    }
    return 0;
}

/* ---- service ---- */
typedef struct {
    /* write the CPU-written groups once (NULL: that group is not in the pool); the canvas side of the plugin */
    void (*stage)(uint8_t *weights, uint8_t *code);
    /* one line of per-frame net GPU time since the last call, 0 = nothing to say */
    int (*stats)(char *buf, int n);
} NpX;

enum { NP_P_START = 0, NP_P_PEER, NP_P_STALE, NP_P_WAIT, NP_P_HOLD, NP_P_END };
typedef struct {
    int on, forced;                 /* forced: a classic-by-default title runs the canvas because of the pool */
    volatile int st;                /* NP_OFF / NP_PENDING / NP_READY / NP_FAILED, read by the game's threads */
    volatile int decided, claimed;  /* the canvas decision ran / took the pool */
    int phase, sent, peer_alive, late_logged, creator_left;
    char title[16];
    uint64_t grp[NP_NG];
    uint64_t t0, t_peer, t_wait, t_poll, t_beat, t_sample, t_ready;
    int64_t peer_beat;
    uint32_t beat;
    int fd;
    void *vg;                       /* the 0x33 view: CPU read/write + GPU read/write */
    uint64_t size;
    NpPlan plan;
    uint32_t staged;                /* groups whose contents this thread wrote */
    int64_t f0, d0, open_f, open_d;
    uint64_t stage_us, check_us;
} Np;
static Np g_np;

static void np_reset_state(void)
{
    char *p = (char *)&g_np;
    for (unsigned i = 0; i < sizeof(g_np); i++) p[i] = 0;
    g_np.fd = -1;
}

/* VirtualQuery of a view before the CPU touches it: logged; 0 only when the query answers and the view has no CPU read +
   write (prot & 3 != 3) - then nothing of ours reads or writes it (a failed query proceeds, as variant 51). */
static int np_vq_cpu_ok(const PhOps *o, const void *va, const char *tag)
{
    PhVq q;
    q.start = q.end = 0;
    q.prot = q.type = q.flex = q.direct = q.committed = 0;
    int rc = o->vquery(va, &q);
    ph_log(o, "VQ %s va %p -> rc 0x%08x range 0x%llx..0x%llx prot 0x%x type %d flexible %d direct %d committed %d", tag, va,
           (unsigned)rc, (unsigned long long)q.start, (unsigned long long)q.end, q.prot, q.type, q.flex, q.direct,
           q.committed);
    return rc != 0 || (q.prot & 0x3) == 0x3;
}

static void np_end(const PhOps *o, const char *res, const char *why)
{
    Np *n = &g_np;
    int rc, left = 0;
    if (n->vg) { rc = o->unmap(n->vg, n->size); ph_log(o, "munmap(0x33 view) -> 0x%08x", (unsigned)rc); if (rc) left = 1; else n->vg = 0; }
    if (!left && n->fd >= 0) { rc = o->close_fd(n->fd); ph_log(o, "close(fd %d) -> 0x%08x", n->fd, (unsigned)rc); n->fd = -1; }
    ph_log(o, "NETPOOL RESULT %s (%s)%s: the canvas decides as without the pool; nothing is retried in this launch", res, why,
           left ? "; a view is left mapped, fd kept until the game exits" : "");
    n->phase = NP_P_END;
    __atomic_store_n(&n->st, NP_FAILED, __ATOMIC_RELEASE);
}

static void np_beat(const PhOps *o, uint64_t now)
{
    Np *n = &g_np;
    char t[80];
    n->t_beat = now;
    ph_fmt(t, sizeof(t), "vcfg-phd-alive 1\npid %d\nbeat %u\n", o->pid(), ++n->beat);
    o->write_text(NP_DIR "/physhm-d.alive", t);
}

static void np_send(const PhOps *o, uint64_t now)
{
    Np *n = &g_np;
    n->sent = 1;
    ph_d_autostart(o);   /* D3: checks .bin against .sig, spoils an old ready file, one send; a refusal is in the log */
    n->phase = NP_P_WAIT;
    n->t_wait = now;
    n->t_poll = 0;
}

/* Open by name, check, map for the GPU, charge check, attach, place and write the CPU-written groups, publish. */
static void np_open(const PhOps *o, const NpX *x, uint64_t size, uint64_t now)
{
    Np *n = &g_np;
    const uint32_t pages = (uint32_t)(size / PH_PAGE), mb = (uint32_t)(size >> 20);
    int64_t f[4], m[4];
    n->size = size;
    f[0] = o->flex_av(); m[0] = o->dm_av();
    n->f0 = f[0]; n->d0 = m[0];
    static uint8_t used[PH_FD_SCAN];
    for (int i = 0; i < PH_FD_SCAN; i++) used[i] = (uint8_t)(o->fd_used(i) != 0);
    int err = 0;
    long fdl = o->sys_open(PH_D_NAME, 0x2, 0, 3, &err);
    ph_log(o, "physhm_open (syscall 629) %s O_RDWR 0 3 -> %ld errno %d; creator size %u MB; before: flex_av 0x%llx dm_free 0x%llx",
           PH_D_NAME, fdl, err, mb, (long long)f[0], (long long)m[0]);
    if (fdl < 0) {
        if (n->peer_alive && !n->sent) {   /* the live creator belongs to an older game session: its name is gone */
            o->write_text(NP_DIR "/physhm-d.done", "older session\n");
            n->peer_beat = ph_d_cbeat(o);
            n->t_peer = n->t_poll = now;
            n->phase = NP_P_STALE;
            ph_log(o, "the live creator is an older session's (open refused): told to leave, ours is sent once it is gone");
            return;
        }
        o->write_text(NP_DIR "/physhm-d.done", "open refused\n");
        np_end(o, "NP-OPEN-REFUSED", "physhm_open by name");
        return;
    }
    int fd = (int)fdl;
    {
        int64_t sz = -1;
        int mode = 0;
        int src = o->fstat_fd(fd, &sz, &mode);
        int ft = mode & PH_S_IFMT, was_free = fd >= 0 && fd < PH_FD_SCAN && !used[fd];
        int sz_ok = sz == (int64_t)size || sz == (int64_t)pages;
        ph_log(o, "fstat(fd %d) -> 0x%08x mode 0%o size %lld; fd %s before open", fd, (unsigned)src, (unsigned)mode,
               (long long)sz, was_free ? "was free" : "was IN USE");
        if (src != 0 || !sz_ok || ft == PH_S_IFDIR || (ft == PH_S_IFREG && !was_free)) {
            o->write_text(NP_DIR "/physhm-d.done", "not the creator's object\n");
            np_end(o, "NP-NOT-PHYSHM-FD", "the fd is not the creator's pool: not touched, not closed");
            return;
        }
    }
    n->fd = fd;
    {
        long ur = o->sys_unlink(PH_D_NAME, &err);
        ph_log(o, "physhm_unlink (syscall 630) %s right after open -> %ld errno %d", PH_D_NAME, ur, err);
    }
    f[1] = o->flex_av(); m[1] = o->dm_av();
    /* the creator's pattern through a short CPU view: one word per page (~6 ms for 32 MB on the console) */
    void *va = 0;
    uint64_t t0 = o->now_us();
    int rc = o->map(size, PH_PROT_CPU, PH_MAP_SHARED, fd, &va);
    if (rc || !va) {
        ph_log(o, "mmap 0x03 -> 0x%08x", (unsigned)rc);
        o->write_text(NP_DIR "/physhm-d.done", "stopped\n");
        np_end(o, "NP-STOPPED", "mmap 0x03");
        return;
    }
    if (!np_vq_cpu_ok(o, va, "cpu (0x03 view)")) {   /* before the first CPU read of the pool */
        rc = o->unmap(va, size);
        ph_log(o, "munmap(0x03 view) -> 0x%08x", (unsigned)rc);
        o->write_text(NP_DIR "/physhm-d.done", "stopped\n");
        np_end(o, "NP-NO-CPU-ACCESS", "VirtualQuery of the 0x03 view: no CPU read + write");
        return;
    }
    unsigned bad = 0;
    {
        volatile uint64_t *w = (volatile uint64_t *)va;
        o->cache_flush(va, size);
        for (unsigned i = 0; i < pages; i++)
            if (w[i * (PH_PAGE / 8u)] != (PH_D_PAT ^ i)) bad++;
    }
    f[2] = o->flex_av(); m[2] = o->dm_av();
    rc = o->unmap(va, size);
    n->check_us = o->now_us() - t0;
    ph_log(o, "creator pattern through a 0x03 view: %u pages, %u wrong, %llu us; munmap(0x03 view) -> 0x%08x", pages, bad,
           (unsigned long long)n->check_us, (unsigned)rc);
    if (bad) {
        o->write_text(NP_DIR "/physhm-d.done", "stopped\n");
        np_end(o, "NP-NOT-SAME-OBJECT", "the creator's pattern is not in the pool");
        return;
    }
    rc = o->map(size, PH_PROT_GPU, PH_MAP_SHARED, fd, &n->vg);
    ph_log(o, "mmap 0x33 -> 0x%08x va %p", (unsigned)rc, n->vg);
    if (rc || !n->vg) {
        n->vg = 0;
        o->write_text(NP_DIR "/physhm-d.done", "stopped\n");
        np_end(o, "NP-GPU-PROT-REFUSED", "mmap 0x33");
        return;
    }
    f[3] = o->flex_av(); m[3] = o->dm_av();
    if (!np_vq_cpu_ok(o, n->vg, "gpu (0x33 view)")) {   /* the weights and code are written through this view below */
        o->write_text(NP_DIR "/physhm-d.done", "stopped\n");
        np_end(o, "NP-NO-CPU-ACCESS", "VirtualQuery of the 0x33 view: no CPU read + write");
        return;
    }
    {
        uint64_t g = (uint64_t)(uintptr_t)n->vg;
        if ((g & (NP_MIN_ALIGN - 1u)) || ((g + size - 1u) >> 48)) {   /* the 64 KB grid is np_plan_at's: by absolute address */
            ph_log(o, "GPU view %p: not on the 256-byte grid or beyond 48 bits", n->vg);
            o->write_text(NP_DIR "/physhm-d.done", "stopped\n");
            np_end(o, "NP-GPU-VA-BAD", "address of the 0x33 view");
            return;
        }
    }
    /* who pays: only this window (open, the two maps, the touch of every page), a few ms. Long-session samples are
       information (np_hold): the game's own level load fell by exactly 32 MB in the first stage D runs. */
    int qbad = f[0] < 0 || m[0] < 0;
    n->open_f = n->open_d = 0;
    for (int k = 1; k < 4; k++) {
        if (f[k] < 0 || m[k] < 0) { qbad = 1; continue; }
        if (!qbad && f[0] - f[k] > n->open_f) n->open_f = f[0] - f[k];
        if (!qbad && m[0] - m[k] > n->open_d) n->open_d = m[0] - m[k];
    }
    int cf = ph_d_cls(n->open_f, size), cd = ph_d_cls(n->open_d, size);
    ph_log(o, "CHARGE at open + map (the only window that counts): game flex -%lld KB, game dm -%lld KB%s -> %s",
           (long long)n->open_f / 1024, (long long)n->open_d / 1024, qbad ? ", a query failed" : "",
           cf == 2 || cd == 2 ? "THE GAME PAYS" : (qbad || cf == 1 || cd == 1 ? "unclear (kept: under half the pool)" : "not the game"));
    if (cf == 2 || cd == 2) {
        o->write_text(NP_DIR "/physhm-d.done", "the game pays\n");
        np_end(o, "NP-GAME-PAYS", "the pool is charged to the game's own budget");
        return;
    }
    {   /* only now: the game holds its fd and the view (a creator in mode early leaves on this marker) */
        char t[64];
        ph_fmt(t, sizeof(t), "attached\npid %d\n", o->pid());
        o->write_text(NP_DIR "/physhm-d.attached", t);
    }
    np_beat(o, o->now_us());
    {
        uint64_t adj = np_view_adj((uint64_t)(uintptr_t)n->vg);
        np_plan_at(&n->plan, (uint64_t)(uintptr_t)n->vg, size, n->grp);
        ph_log(o, "GPU view %p, %u MB: groups on the 64 KB grid from %p (%llu KB of the view unused), %llu bytes usable",
               n->vg, mb, (void *)((uint8_t *)n->vg + adj), (unsigned long long)(adj / 1024u),
               (unsigned long long)(adj < size ? size - adj : 0u));
    }
    if (!n->plan.mask) {
        o->write_text(NP_DIR "/physhm-d.done", "too small\n");
        np_end(o, "NP-POOL-TOO-SMALL", "neither the scratch nor the history group fits the 64 KB-aligned part of the view");
        return;
    }
    /* CPU-written groups: written once, here, before any frame uses the pool (the frame path never writes them) */
    uint8_t *base = (uint8_t *)n->vg;
    uint8_t *w = (n->plan.mask & (1u << NP_G_WEIGHTS)) ? base + n->plan.off[NP_G_WEIGHTS] : 0;
    uint8_t *c = (n->plan.mask & (1u << NP_G_CODE)) ? base + n->plan.off[NP_G_CODE] : 0;
    uint64_t wb = (w ? n->plan.bytes[NP_G_WEIGHTS] : 0) + (c ? n->plan.bytes[NP_G_CODE] : 0);
    if (wb) {
        t0 = o->now_us();
        x->stage(w, c);
        if (w) o->cache_flush(w, n->plan.bytes[NP_G_WEIGHTS]);
        if (c) o->cache_flush(c, n->plan.bytes[NP_G_CODE]);
        n->stage_us = o->now_us() - t0;
        n->staged = (w ? 1u << NP_G_WEIGHTS : 0u) | (c ? 1u << NP_G_CODE : 0u);
        ph_log(o, "CPU-written groups (weights%s) written once on this thread: %llu bytes in %llu us = %llu KB/s", c ? " + code" : "",
               (unsigned long long)wb, (unsigned long long)n->stage_us,
               (unsigned long long)(n->stage_us ? wb * 1000000ull / n->stage_us / 1024u : 0));
    }
    static const char *const gname[NP_NG] = { "scratch (activations)", "weights", "history (frame A 1080p)", "code", "depth A/B" };
    for (int g = 0; g < NP_NG; g++)
        ph_log(o, "group %-24s %8llu bytes -> %s", gname[g], (unsigned long long)n->grp[g],
               (n->plan.mask & (1u << g)) ? "POOL" : "game memory");
    n->t_ready = n->t_sample = o->now_us();
    n->phase = NP_P_HOLD;
    ph_log(o, "NETPOOL READY title %s: pool %u MB at %p, %llu bytes placed (mask 0x%02x), %llu ms after the service start",
           n->title, mb, n->vg, (unsigned long long)n->plan.used, n->plan.mask, (unsigned long long)((n->t_ready - n->t0) / 1000u));
    __atomic_store_n(&n->st, NP_READY, __ATOMIC_RELEASE);
    (void)now;
}

/* Holding: heartbeat for the creator, information lines. Nothing here frees the pool: the game's exit does. */
static void np_hold(const PhOps *o, const NpX *x, uint64_t now)
{
    Np *n = &g_np;
    if (now - n->t_beat >= NP_BEAT_US) {
        np_beat(o, now);
        if (!n->creator_left) {
            char rb[32];
            int k = o->read_text(NP_DIR "/physhm-d.ready", rb, (int)sizeof(rb));
            if (k < 10 || rb[0] != 'v') {
                n->creator_left = 1;
                ph_log(o, "INFO the creator left (ready file gone) %llu ms after ready: the game keeps its fd and view",
                       (unsigned long long)((now - n->t_ready) / 1000u));
            }
        }
    }
    if (!n->late_logged && __atomic_load_n(&n->decided, __ATOMIC_ACQUIRE) && !__atomic_load_n(&n->claimed, __ATOMIC_ACQUIRE)) {
        n->late_logged = 1;
        ph_log(o, "NETPOOL the canvas decision did not take the pool (it came late, did not fit, or the canvas is not used): "
                  "the pool is held, unused, until the game exits");
    }
    if (now - n->t_sample >= NP_SAMPLE_US) {
        n->t_sample = now;
        char s[200];
        int64_t f = o->flex_av(), m = o->dm_av();
        ph_log(o, "SAMPLE +%llu s (information only): flex_av 0x%llx (%+lld KB vs before open) dm_free 0x%llx (%+lld KB) "
                  "creator %s beat %u", (unsigned long long)((now - n->t_ready) / 1000000u), (long long)f,
               (long long)(f - n->f0) / 1024, (long long)m, (long long)(m - n->d0) / 1024, n->creator_left ? "left" : "there",
               n->beat);
        s[0] = 0;
        if (x->stats(s, (int)sizeof(s)) > 0) { s[sizeof(s) - 1] = 0; ph_log(o, "STATS %s", s); }
    }
}

/* One step of the service; the thread calls it every ~50 ms while pending, every ~250 ms while holding. */
static void np_tick(const PhOps *o, const NpX *x, uint64_t now)
{
    Np *n = &g_np;
    if (!n->on || n->phase == NP_P_END) return;
    if (n->phase == NP_P_START) {
        n->t0 = now;
        char g[16];
        if (o->read_text(NP_DIR "/physhm-d.go", g, (int)sizeof(g)) < 0) {   /* the creator's size flag: ours if there is none */
            o->write_text(NP_DIR "/physhm-d.go", "32\n");
            ph_log(o, "no physhm-d.go: written as \"32\" (the creator's target, MB)");
        }
        n->peer_beat = ph_d_cbeat(o);
        if (n->peer_beat >= 0) {
            ph_log(o, "physhm-d.cbeat beat %lld: watching it for %llu ms before any send", (long long)n->peer_beat,
                   (unsigned long long)(PH_D_PEER_US / 1000u));
            n->t_peer = now;
            n->phase = NP_P_PEER;
            return;
        }
        np_send(o, now);
        return;
    }
    if (n->phase == NP_P_PEER) {
        if (now - n->t_peer < PH_D_PEER_US) return;
        int64_t b = ph_d_cbeat(o);
        if (b >= 0 && b != n->peer_beat) {
            ph_log(o, "a creator is alive (cbeat %lld -> %lld): not sent, its pool is tried", (long long)n->peer_beat, (long long)b);
            n->peer_alive = 1;
            n->phase = NP_P_WAIT;
            n->t_wait = now;
            n->t_poll = 0;
        } else {
            ph_log(o, "physhm-d.cbeat is stale (%lld -> %lld)", (long long)n->peer_beat, (long long)b);
            np_send(o, now);
        }
        return;
    }
    if (n->phase == NP_P_STALE) {   /* an older session's creator was told to leave: its cbeat file goes with it */
        if (now - n->t_poll < 500000u) return;
        n->t_poll = now;
        int64_t b = ph_d_cbeat(o);
        if (b < 0) {
            ph_log(o, "the older creator left after %llu ms", (unsigned long long)((now - n->t_peer) / 1000u));
            n->peer_alive = 0;
            np_send(o, now);
        } else if (now - n->t_peer >= NP_STALE_US) {
            np_end(o, "NP-STALE-CREATOR", "an older session's creator did not leave");
        }
        return;
    }
    if (n->phase == NP_P_WAIT) {
        char rb[160];
        int k = o->read_text(NP_DIR "/physhm-d.ready", rb, (int)sizeof(rb));
        static const char head[] = "vcfg-phd 1\n";
        int ready = k >= 11;
        for (int i = 0; ready && i < 11; i++) ready = rb[i] == head[i];
        if (!ready) {
            if (now - n->t_wait >= NP_READY_US)
                np_end(o, "NP-NO-CREATOR", "no ready file from the creator; nothing was taken");
            return;
        }
        if (k >= (int)sizeof(rb)) k = (int)sizeof(rb) - 1;
        rb[k] = 0;
        uint64_t size = ph_c_ready_size(rb);
        if (!size) {
            o->write_text(NP_DIR "/physhm-d.done", "bad ready file\n");
            np_end(o, "NP-BAD-READY", "the ready file names no size of 4/8/16/24/32 MB; nothing was taken");
            return;
        }
        np_open(o, x, size, now);
        return;
    }
    if (n->phase == NP_P_HOLD) np_hold(o, x, now);
}

/* The frame-120 set-up asks: wait for the pool? Only while it is pending, at most NP_HOLD_US from the first ask. */
static int np_hold_now(uint64_t now, uint64_t *t_first, int *over)
{
    Np *n = &g_np;
    if (!n->on || *over || __atomic_load_n(&n->st, __ATOMIC_ACQUIRE) != NP_PENDING) return 0;
    if (!*t_first) *t_first = now ? now : 1;
    if (now - *t_first >= NP_HOLD_US) { *over = 1; return 0; }
    return 1;
}

/* The canvas decision: the plan of a ready pool, else NULL. *va is the view start; plan->off[] already counts the
   np_plan_at skip, so va + off[g] is the group's 64 KB-aligned address. */
static const NpPlan *np_ready_plan(uint64_t *va, uint64_t *size, uint32_t *staged)
{
    Np *n = &g_np;
    if (!n->on || __atomic_load_n(&n->st, __ATOMIC_ACQUIRE) != NP_READY) return 0;
    *va = (uint64_t)(uintptr_t)n->vg;
    *size = n->size;
    *staged = n->staged;
    return &n->plan;
}
/* end netpool core */

// ---- PS4 side ----
#define VCFG_NETPOOL 1
#define NP_FLAG LOG_DIR "/netpool"
#define NP_LINES_MAX 6000u

// main.c, after canvas_live.h
static void canvas_np_stage(uint8_t *weights, uint8_t *code);
static int canvas_np_stats(char *buf, int n);

static uint32_t g_np_lines = 0;
static volatile uint32_t g_np_log_lock = 0;
// Own file /data/bb_probe/netpool-<TITLE>.txt (as physhm-<TITLE>.txt); the lines that are not periodic also go to the
// plugin's main log. Called from the service thread and, a few times per launch, from the frame-120 set-up.
static void np_ps4_log(const char *msg)
{
    if (g_in_crash) return;
    int periodic = !strncmp(msg, "SAMPLE", 6) || !strncmp(msg, "STATS", 5);
    if (!periodic) lg("netpool: %s\n", msg);
    if (g_np_lines >= NP_LINES_MAX) return;
    char line[400], path[64];
    uint64_t us = sceKernelGetProcessTime();
    int n = snprintf(line, sizeof(line), "%5llu.%03llu f:%u %s\n", (unsigned long long)(us / 1000000ull),
                     (unsigned long long)(us / 1000ull % 1000ull), g_flips, msg);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(line)) n = (int)sizeof(line) - 1;
    snprintf(path, sizeof(path), LOG_DIR "/netpool-%s.txt", g_title_id);
    while (__atomic_exchange_n(&g_np_log_lock, 1u, __ATOMIC_ACQUIRE)) sceKernelUsleep(50);
    int fd = sceKernelOpen(path, g_np_lines == 0 ? 0x601 : 0x209, 0666);   // first line truncates, then append
    g_np_lines++;
    if (fd >= 0) {
        sceKernelWrite(fd, line, (size_t)n);
        sceKernelClose(fd);
    }
    __atomic_store_n(&g_np_log_lock, 0u, __ATOMIC_RELEASE);
}
static void np_logf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void np_logf(const char *fmt, ...)
{
    char buf[300];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    buf[sizeof(buf) - 1] = 0;
    np_ps4_log(buf);
}

static int np_same_title(const char *a, const char *b)
{
#ifdef VCFG_TITLE_FAMILIES
    return strcmp(vcfg_title_family(a), vcfg_title_family(b)) == 0;
#else
    return strcmp(a, b) == 0;
#endif
}

static PhOps g_np_ops;
static const NpX g_np_x = { canvas_np_stage, canvas_np_stats };

// A classic-by-default title (cv_classic_title: the canvas never fitted its memory) that the flag lists starts as a
// canvas title, because only the pool makes the canvas possible there. If that launch ends without frame generation
// (no pool, or the canvas refused), /data/bb_probe/netpool-<TITLE>.nopool is left behind and the next launches are
// classic again, as before this file, until the owner deletes it.
static void np_strike_path(char *p, size_t n) { snprintf(p, n, LOG_DIR "/netpool-%s.nopool", g_title_id); }
static int np_strike_read(void)
{
    char p[64];
    np_strike_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0, 0);
    if (fd < 0) return 0;
    sceKernelClose(fd);
    return 1;
}
static void np_strike_write(const char *why)
{
    char p[64];
    np_strike_path(p, sizeof(p));
    int fd = sceKernelOpen(p, 0x601, 0666);
    if (fd < 0) return;
    sceKernelWrite(fd, why, strlen(why));
    sceKernelClose(fd);
}

// plugin_load, before the canvas / classic choice: one read of the flag file (raw kernel calls), nothing else.
// Returns 1 when the title must start as a canvas title although cv_classic_title() lists it.
static int np_install(int classic_title)
{
    static int done = 0, forced = 0;
    if (done) return forced;
    done = 1;
    np_reset_state();
    char body[512];
    int n = ph_ps4_read_text(NP_FLAG, body, (int)sizeof(body));
    if (n <= 0) return 0;
    body[n < (int)sizeof(body) ? n : (int)sizeof(body) - 1] = 0;
    if (!np_flag_on(body, g_title_id, np_same_title)) return 0;
    if (classic_title && np_strike_read()) {
        STAGE("netpool: %s is listed, but its last canvas launch got no frame generation (" LOG_DIR "/netpool-%s.nopool): "
              "classic frame generation as before; delete that file to try the pool again", g_title_id, g_title_id);
        return 0;
    }
    g_np.on = 1;
    g_np.forced = forced = classic_title;
    int i = 0;
    for (; g_title_id[i] && i < (int)sizeof(g_np.title) - 1; i++) g_np.title[i] = g_title_id[i];
    g_np.title[i] = 0;
    if (g_ph_on && g_ph_stage_d) {   // one owner of the creator and of "/vcfg-phd" per launch
        g_ph_on = 0;
        STAGE("netpool: the physhm probe stage D is not armed in this launch (the netpool service owns the creator's pool)");
    }
    STAGE("netpool: on for %s (" NP_FLAG ")%s", g_title_id,
          forced ? ": a classic-by-default title starts as a canvas title, the pool has to carry the canvas" : "");
    return forced;
}

static void *np_thread(void *arg)
{
    (void)arg;
    for (;;) {
        np_tick(&g_np_ops, &g_np_x, sceKernelGetProcessTime());
        if (g_np.phase == NP_P_END) break;
        sceKernelUsleep(g_np.phase == NP_P_HOLD ? 250000u : 50000u);
    }
    return NULL;
}

// The game's first flip (either flip hook): start the service thread once. Only for a canvas title: the classic path
// has no use for the pool.
static void np_start(void)
{
    static int started = 0;   // both flip hooks call this; their first flips may run at once on two threads
    if (!g_np.on || __atomic_exchange_n(&started, 1, __ATOMIC_ACQ_REL)) return;
    if (!g_canvas_mode) {
        g_np.on = 0;
        lg("netpool: listed, but this launch is not a canvas launch: the pool is not requested\n");
        return;
    }
    g_np_ops = g_ph_ops;
    g_np_ops.log = np_ps4_log;
    g_np.grp[NP_G_SCRATCH] = CV_WEIGHT_OFFSET;
    g_np.grp[NP_G_WEIGHTS] = CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET;
    g_np.grp[NP_G_HISTORY] = CV_CODE_OFFSET - CV_HISTORY_OFFSET;
    g_np.grp[NP_G_CODE] = CV_DEPTH_A_OFFSET - CV_CODE_OFFSET;
    g_np.grp[NP_G_DEPTH] = CV_POOL_BYTES - CV_DEPTH_A_OFFSET;
    __atomic_store_n(&g_np.st, NP_PENDING, __ATOMIC_RELEASE);
    np_logf("NETPOOL service start: title %s%s; one attempt: creator to 127.0.0.1:%d unless one is alive, ready file "
            "within %u s, the frame-120 set-up waits at most %u s for it", g_title_id,
            g_np.forced ? " (classic by default, canvas because of the pool)" : "", PH_D_PORT,
            (unsigned)(NP_READY_US / 1000000u), (unsigned)(NP_HOLD_US / 1000000u));
    OrbisPthread th;
    int r = scePthreadCreate(&th, NULL, np_thread, NULL, "bb_np");
    if (r != 0) {
        np_logf("NETPOOL RESULT NP-NO-THREAD (scePthreadCreate 0x%08x): the canvas decides as without the pool", (unsigned)r);
        g_np.phase = NP_P_END;
        __atomic_store_n(&g_np.st, NP_FAILED, __ATOMIC_RELEASE);
    }
}

// The frame-120 set-up (vout_fg_ctx_init) of a canvas title waits while the pool is on its way, bounded.
static uint64_t g_np_hold_t0 = 0;
static int g_np_hold_over = 0;
static int g_np_deferred = 0;   // the gnm flip hook: the set-up is waiting
static int np_hold_activation(void)
{
    if (!g_np.on) return 0;
    int was_over = g_np_hold_over;
    int h = np_hold_now(sceKernelGetProcessTime(), &g_np_hold_t0, &g_np_hold_over);
    if (g_np_hold_over && !was_over)
        np_logf("NETPOOL the frame-120 set-up waited %u s for the pool and goes on without it (a pool that comes now is not "
                "used in this launch)", (unsigned)(NP_HOLD_US / 1000000u));
    return h;
}
#define NP_CALL(x) do { if (g_np.on) { x; } } while (0)
#define NP_HOLD() np_hold_activation()
