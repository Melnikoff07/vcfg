// physhm probe, stage A: does the game process get physical shared memory (physhm_open, raw syscall 629) and which
// budget pays for it. Off unless /data/bb_probe/physhm_probe lists this title (whole word, e.g. "CUSA05571").
// Runs once on the plugin's io thread at the first wake with g_flips >= PH_FRAME (after the frame-120 setup), never on
// the flip path. Takes 2 MB: physhm_open -> fstat check -> physhm_unlink -> ftruncate -> mmap prot 0x03 (CPU
// writes/reads one word per 16 KB page) -> a second mmap prot 0x33 (map, VirtualQuery, unmap only: no CPU or GPU
// access through it) -> munmap -> close (unlink again only if the first one was refused). Flex and DirectMemory are
// logged after every step. Any refusal: free what was taken, stop.
// Never: /dev/dmem*, fork, budget syscalls, GPU work, MAP_FIXED, anything on the game's own memory.
// Output: /data/bb_probe/physhm-<TITLE>.txt (own file, like mem-<TITLE>.txt of memprobe.h).
// The core below talks to the kernel only through PhOps, so tools/tests/test_physhm_probe.py runs it on a PC.
// Idea only (no code taken): PS5 measurements in a GPL-3.0 project, see E:\ngfg\work\swarm\shm_gpu\SHM_GPU.txt 1.3, 5.
#pragma once
// Stage C (flag token "stage=c"): the creator's pool of 4..32 MB, CPU check, then one real GPU dispatch through the
// plugin's own submit path (vout_submit_dcb = the original sceGnmSubmitCommandBuffers, as the decoupled-flip FG uses)
// with the classic label fence (EOP write + CPU poll), see ph_run_c. Shader: classic/physhm_shaders/phc.ll, compiled by
// classic/gen_shaders.py into physhm_shader.h (committed, like shaders.h).
// Stage D (flag token "stage=d", wins over c and b; token "autostart" = D3): the creator's pool "/vcfg-phd" is held for
// the whole game session. The plugin opens it, maps it 0x03 and 0x33, writes physhm-d.attached (with the game pid) only
// then, runs the stage C GPU read/write once at once and once ~60 s later (same safe-moment rule), writes the heartbeat
// physhm-d.alive every ~1 s and logs flex/DM every ~10 s from the io thread. Mode early (creator's go flag, D2): the
// creator leaves right after attached; the plugin tells whether the object stays valid and who pays. D3: with
// "autostart" the plugin reads /data/bb_probe/physhm_creator.bin (+ .sig: size and a sha256 prefix) and sends it once to
// the GoldHEN BinLoader on 127.0.0.1:9090 from the io thread, unless a creator is alive (its physhm-d.cbeat counts).
#include "physhm_shader.h"

/* physhm core */
#define PH_FRAME 150u
#define PH_SIZE 0x200000u
#define PH_PAGE 0x4000u
#define PH_SIZE_PAGES (PH_SIZE / PH_PAGE) /* 128: what fstat reports for the object when it counts 16 KB pages */
#define PH_ANON ((const char *)1)   /* FreeBSD SHM_ANON: an anonymous object, no name */

// Syscall 629 arguments tried in order, first that opens wins (CUSA05571 run 1 on 11.02: the PS5 set -> EINVAL, so
// the call exists). Open sources only; no PS4 caller with arguments was found in open code (2026-11-09: GitHub code
// search "physhm_open"/"sys_physhm_open" gives syscall tables and NID stubs only).
//   PS5   = mihawk-99/PS5_MihawkOS native/pw_physical_shared.h:17,27@ee6f530 (GPL, idea only): physhm_open(name,
//           O_CREAT|O_EXCL|O_RDWR, 0600, 0x0c), 4th = "type", unlink right after open.
//   Sisr  = same project docs/PLAN.md:3990-3991@ee6f530: system object seen as type 3 by the game, type 0 by the system.
//   FBSD  = freebsd/freebsd-src sys/kern/uipc_shm.c@59bc2f0 (stable/9, PS4 kernel base, BSD): sys_shm_open accepts
//           O_RDONLY/O_RDWR + O_CREAT|O_EXCL|O_TRUNC only (:543-548), SHM_ANON = anonymous (:558), name must start
//           with '/' (:571).
//   hyp   = hypothesis, no source (asked for by the lead: argument order, name form).
typedef struct {
    int anon, noslash, shortname;
    long flags, a3, a4;
    const char *src;
} PhTry;
#define PH_NTRY 10
// Stage B: the creator (tools/physhm_creator/creator.c, a separate process) owns the object; handshake files.
#define PH_B_NAME "/vcfg-phb"
#define PH_B_PAT 0x5643464750484231ull   /* "VCFGPHB1" ^ page, written by the creator */
#define PH_B_WAIT 3600u                  /* frames after PH_FRAME to wait for the ready file (~2 min at 30 fps) */
#define PH_B_DIR "/data/bb_probe"
#define PH_FD_SCAN 1024             /* fd numbers checked (read-only) before the sweep */
// Stage C: the creator (tools/physhm_creator/creator.c, go flag physhm-c.go) keeps the largest of 4/8/16/24/32 MB it
// could size, map and touch, and names it in physhm-c.ready ("size <bytes>").
#define PH_C_NAME "/vcfg-phc"
#define PH_C_PAT 0x5643464750484331ull   /* "VCFGPHC1" ^ page, written by the creator */
#define PH_C_NEW 0x50484332u             /* the GPU writes PH_C_NEW ^ dword index over the whole pool */
#define PH_C_WAIT 9000u                  /* frames after PH_FRAME to wait for the ready file (~5 min at 30 fps) */
#define PH_C_MB_MAX 32u
#define PH_C_OWN 0x8000u                 /* plugin-owned block: shader, DCB, label, results */
#define PH_C_O_CODE 0x0u
#define PH_C_O_DCB 0x400u
#define PH_C_O_LABEL 0x800u
#define PH_C_O_OUT 0x1000u               /* out[0] sum, out[1] threads, out[16 + 2 * page + k] the page's first dwords */
#define PH_C_GPU_MS 3000u                /* label poll limit; past it nothing the GPU may still write is freed */
#define PH_C_SEQ 0x50480001u
#define PH_PKT3(op, nbody, st) (0xC0000000u | (((uint32_t)(nbody) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(st) << 1))
static const PhTry k_ph_try[PH_NTRY] = {
    { 0, 0, 0, 0x0a02, 0600, 0x0c, "PS5 10.01 exact" },
    { 0, 0, 0, 0x0a02, 0600, 3, "PS5 Sisr game-side type 3" },
    { 0, 0, 0, 0x0a02, 0600, 0, "PS5 Sisr system-side type 0 / 3-argument call" },
    { 0, 0, 0, 0x0202, 0600, 0x0c, "FBSD flags without O_EXCL, PS5 type" },
    { 0, 0, 0, 0x0202, 0600, 0, "FBSD flags without O_EXCL, type 0" },
    { 1, 0, 0, 0x0002, 0600, 0x0c, "FBSD SHM_ANON, PS5 type" },
    { 1, 0, 0, 0x0002, 0600, 0, "FBSD SHM_ANON, type 0" },
    { 0, 1, 0, 0x0a02, 0600, 0x0c, "hyp: name without leading '/'" },
    { 0, 0, 1, 0x0a02, 0600, 0x0c, "hyp: short name" },
    { 0, 0, 0, 0x0a02, 0x0c, 0600, "hyp: type third, mode fourth" },   /* last: an unknown "type" 0x180 (review) */
};
#define PH_PROT_CPU 0x03
#define PH_PROT_GPU 0x33
#define PH_MAP_SHARED 0x1
#define PH_PAT 0x5643464750485331ull   /* "VCFGPHS1" ^ page index */
#define PH_FULL 0x180000ll          /* a drop of >= 1.5 MB = the 2 MB object */
#define PH_ZERO 0x40000ll           /* within +-256 KB = nothing */
#define PH_S_IFMT 0170000
#define PH_S_IFREG 0100000
#define PH_S_IFDIR 0040000

typedef struct {
    uint64_t start, end;
    int prot, type, flex, direct, committed;
} PhVq;

typedef struct {
    int (*read_flag)(char *body, int n);                                   /* bytes read, < 0: no file */
    long (*sys_open)(const char *name, long flags, long mode, long arg4, int *err);   /* fd, or -1 and errno */
    long (*sys_unlink)(const char *name, int *err);
    int (*ftrunc)(int fd, uint64_t size);                                  /* 0 or SCE error code */
    int (*map)(uint64_t len, int prot, int flags, int fd, void **va);
    int (*unmap)(void *va, uint64_t len);
    int (*close_fd)(int fd);
    int64_t (*flex_av)(void);                                              /* -1: query refused */
    int64_t (*dm_av)(void);
    int (*vquery)(const void *va, PhVq *q);
    int (*pid)(void);
    void (*log)(const char *line);
    int (*fstat_fd)(int fd, int64_t *size, int *mode);                    /* 0 or SCE error code */
    int (*fd_used)(int fd);                                                /* read-only: 0 = no open fd there */
    int (*read_text)(const char *path, char *buf, int n);                  /* stage B handshake: bytes, < 0 none */
    int (*write_text)(const char *path, const char *text);
    /* stage C */
    int (*own_alloc)(uint64_t len, void **va);   /* plugin-owned CPU+GPU memory (prot 0x33): 0 or SCE error */
    int (*own_free)(void *va, uint64_t len);
    void (*cache_flush)(const volatile void *va, uint64_t len);   /* CPU cache lines written back + invalidated */
    /* submit ndw dwords and poll *label for seq up to timeout_ms: 0 done, 1 timeout, else the submit's error code */
    /* ... 2: not submitted (no safe moment, review C2d) */
    int (*gpu_run)(uint32_t *dcb, uint32_t ndw, volatile uint32_t *label, uint32_t seq, uint32_t timeout_ms);
    uint64_t (*now_us)(void);   /* process time, for the length of the CPU passes over the pool (review C3) */
    /* stage D (D3) */
    int (*read_bin)(const char *path, uint8_t *buf, int n);   /* bytes read (whole file up to n), < 0: no file */
    /* send n bytes to 127.0.0.1:port, then shutdown + close: 0 sent, < 0 refused at a step (why: which, errno) */
    int (*send_local)(uint16_t port, const uint8_t *buf, int n, char *why, int whyn);
} PhOps;

enum { PH_V_NONE = 0, PH_V_NO_PHYSHM, PH_V_CREATOR_ONCE, PH_V_CREATOR_DM, PH_V_NOT_IN_GAME, PH_V_MAPPER_PAYS, PH_V_UNCLEAR };

typedef struct {
    int ran, verdict, gpu_rc, mismatch;
    int64_t flex[10], dm[10];
} PhResult;

static int g_ph_on = 0;
static PhResult g_ph_res;
static char g_ph_title[16];
static int g_ph_stage_b = 0;      // flag token "stage=b": open the creator's object instead of creating one
static uint32_t g_ph_b_next = 0;  // next frame to look for the creator's ready file
static int g_ph_stage_c = 0;      // flag token "stage=c": the creator's 4..32 MB pool + one GPU read/write dispatch
static int g_ph_stage_d = 0;      // flag token "stage=d": the pool for the whole session (D1/D2), "autostart" (D3)
typedef struct {
    int st;                       /* 0 start, 1 autostart: watching a creator's cbeat, 2 waiting for ready, 3 holding, 4 ended */
    int autostart, early;
    uint32_t f_start, next_poll;
    int fd;
    void *va, *vg;
    uint64_t size;
    uint64_t t_peer, t_beat, t_sample, t_check1, t_left, t_hold;
    int64_t peer_beat;
    uint32_t beat;
    int gpu_stuck, creator_left, checked2, late;
    int64_t f0, d0, worst_f, worst_d;   /* before open; largest drop seen while holding (information only) */
    int qbad;
    /* the charge verdict looks only at short windows around our own events: open + both maps + the page touch (STEP D0
       -> D5, a few ms), and in mode early the one heartbeat (~1 s) in which the creator left. A long session's drift is
       the game's own loading (CUSA05571: 0x7100000 -> 0x5100000 -> 0x4d00000 with an 8 and a 32 MB pool alike). */
    int64_t open_f, open_d, there_f, there_d, left_f, left_d;
    int there_ok, left_ok;
} PhD;
static PhD g_ph_d;

/* betafix2 C: the netpool creator send found nothing listening on 127.0.0.1:9090 (ph_d_autostart, PH_SEND_NOCONN):
   nothing was sent, so no creator can come; main.c np_loader_gone() stops the frame-120 wait and tells the player once */
static volatile int g_ph_d_noconn = 0;
static void ph_reset_state(void)
{
    g_ph_d_noconn = 0;
    char *p = (char *)&g_ph_res;
    for (unsigned i = 0; i < sizeof(g_ph_res); i++) p[i] = 0;
    g_ph_on = 0;
    g_ph_title[0] = 0;
    g_ph_stage_b = 0;
    g_ph_b_next = 0;
    g_ph_stage_c = 0;
    g_ph_stage_d = 0;
    char *q = (char *)&g_ph_d;
    for (unsigned i = 0; i < sizeof(g_ph_d); i++) q[i] = 0;
    g_ph_d.fd = -1;
}

static void ph_log(const PhOps *o, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void ph_log(const PhOps *o, const char *fmt, ...)
{
    char buf[300];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    buf[sizeof(buf) - 1] = 0;
    o->log(buf);
}

static void ph_fmt(char *b, unsigned n, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
static void ph_fmt(char *b, unsigned n, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, n, fmt, ap);
    va_end(ap);
    b[n - 1] = 0;
}

static int ph_word_ch(char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_'; }

// Whole word, case-sensitive ("CUSA055711" or "xCUSA05571" do not list CUSA05571).
static int ph_listed(const char *body, const char *w)
{
    int n = 0;
    while (w[n]) n++;
    if (!n) return 0;
    for (int i = 0; body[i]; i++) {
        if (i > 0 && ph_word_ch(body[i - 1])) continue;
        int j = 0;
        while (j < n && body[i + j] == w[j]) j++;
        if (j == n && !ph_word_ch(body[i + n])) return 1;
    }
    return 0;
}

// Whole token separated by blanks (start/end of text, space, tab, CR, LF): "stage=b", not "stage=bx".
static int ph_blank(char c) { return c == 0 || c == ' ' || c == '\t' || c == '\r' || c == '\n'; }
static int ph_token(const char *body, const char *w)
{
    int n = 0;
    while (w[n]) n++;
    for (int i = 0; body[i]; i++) {
        if (i > 0 && !ph_blank(body[i - 1])) continue;
        int j = 0;
        while (j < n && body[i + j] == w[j]) j++;
        if (j == n && ph_blank(body[i + n])) return 1;
    }
    return 0;
}

// Plugin load: one read of the flag file, nothing else. Off: no kernel call, no log line, ever.
static void ph_init(const PhOps *o, const char *title)
{
    char body[256];
    int n = o->read_flag(body, (int)sizeof(body));
    if (n <= 0) return;
    if (n >= (int)sizeof(body)) n = (int)sizeof(body) - 1;
    body[n] = 0;
    if (!ph_listed(body, title)) return;
    int i = 0;
    for (; title[i] && i < (int)sizeof(g_ph_title) - 1; i++) g_ph_title[i] = title[i];
    g_ph_title[i] = 0;
    g_ph_on = 1;
    g_ph_stage_d = ph_token(body, "stage=d");
    g_ph_stage_c = !g_ph_stage_d && ph_token(body, "stage=c");
    g_ph_stage_b = !g_ph_stage_d && !g_ph_stage_c && ph_token(body, "stage=b");
    g_ph_d.autostart = g_ph_stage_d && ph_token(body, "autostart");
    g_ph_d.fd = -1;
    if (g_ph_stage_d)
        ph_log(o, "physhm probe armed: title %s, stage D%s: from frame %u the io thread waits for the creator's pool, "
                  "holds it for the whole session (GPU check at once and ~60 s later, heartbeat every ~1 s, flex/DM every "
                  "~10 s)", g_ph_title, g_ph_d.autostart ? " + autostart (sends the creator to 127.0.0.1:9090 once)" : "",
               PH_FRAME);
    else if (g_ph_stage_c)
        ph_log(o, "physhm probe armed: title %s, stage C: from frame %u the io thread waits up to %u frames for the "
                  "creator's ready file, then opens its pool once, checks it on the CPU and runs one GPU read/write "
                  "dispatch", g_ph_title, PH_FRAME, PH_C_WAIT);
    else if (g_ph_stage_b)
        ph_log(o, "physhm probe armed: title %s, stage B: from frame %u the io thread waits up to %u frames for the "
                  "creator's ready file, then opens its object once", g_ph_title, PH_FRAME, PH_B_WAIT);
    else
        ph_log(o, "physhm probe armed: title %s, runs once at frame >= %u on the io thread (2 MB, prot 0x03 then 0x33)",
               g_ph_title, PH_FRAME);
}

static const char *const k_ph_step[10] = { "before", "after physhm_open + unlink", "after ftruncate", "after mmap 0x03",
                                           "after CPU write", "after mmap 0x33", "after munmap 0x33",
                                           "after munmap 0x03", "after close", "end" };

static void ph_point(const PhOps *o, int k)
{
    PhResult *r = &g_ph_res;
    r->flex[k] = o->flex_av();
    r->dm[k] = o->dm_av();
    ph_log(o, "STEP %d %s: flex_av 0x%llx (%+lld KB vs before) dm_free 0x%llx (%+lld KB vs before)", k, k_ph_step[k],
           (long long)r->flex[k], (long long)(r->flex[k] - r->flex[0]) / 1024, (long long)r->dm[k],
           (long long)(r->dm[k] - r->dm[0]) / 1024);
}

static void ph_vq(const PhOps *o, const void *va, const char *tag)
{
    PhVq q;
    q.start = q.end = 0;
    q.prot = q.type = q.flex = q.direct = q.committed = 0;
    int rc = o->vquery(va, &q);
    ph_log(o, "VQ %s va %p -> rc 0x%08x range 0x%llx..0x%llx prot 0x%x type %d flexible %d direct %d committed %d", tag, va,
           (unsigned)rc, (unsigned long long)q.start, (unsigned long long)q.end, q.prot, q.type, q.flex, q.direct,
           q.committed);
}

static int ph_cls(int64_t drop) { return drop >= PH_FULL ? 2 : (drop <= PH_ZERO && drop >= -PH_ZERO ? 0 : 1); }

static int64_t ph_min3(int64_t a, int64_t b, int64_t c) { int64_t m = a < b ? a : b; return m < c ? m : c; }

static int ph_verdict(const PhResult *r)
{
    for (int k = 0; k <= 5; k++)
        if (r->flex[k] < 0 || r->dm[k] < 0) return PH_V_UNCLEAR;
    int cf = ph_cls(r->flex[0] - r->flex[2]), cd = ph_cls(r->dm[0] - r->dm[2]);
    int mf = ph_cls(r->flex[2] - ph_min3(r->flex[3], r->flex[4], r->flex[5]));
    int md = ph_cls(r->dm[2] - ph_min3(r->dm[3], r->dm[4], r->dm[5]));
    if (mf == 2 || md == 2) return PH_V_MAPPER_PAYS;
    if (cf == 1 || cd == 1 || mf == 1 || md == 1) return PH_V_UNCLEAR;
    if (cf == 2) return PH_V_CREATOR_ONCE;
    if (cd == 2) return PH_V_CREATOR_DM;
    return PH_V_NOT_IN_GAME;
}

static void ph_run(const PhOps *o, uint32_t flips)
{
    PhResult *r = &g_ph_res;
    char name[48], shown[48];
    int pid = o->pid();
    ph_log(o, "START title %s frame %u pid %d size 0x%x, up to %d syscall 629 variants", g_ph_title, flips, pid, PH_SIZE,
           PH_NTRY);
    ph_point(o, 0);
    // Review B4: FreeBSD fstat of shared memory reports S_IFREG (uipc_shm.c:229@59bc2f0), so a real physhm may look
    // like a file. Which fd numbers are taken is noted first (read-only); a S_IFREG answer is accepted only on a
    // number that was free before the sweep.
    static uint8_t used[PH_FD_SCAN];
    int nused = 0;
    for (int i = 0; i < PH_FD_SCAN; i++) { used[i] = (uint8_t)(o->fd_used(i) != 0); nused += used[i]; }
    ph_log(o, "fd numbers 0..%d in use before the sweep: %d", PH_FD_SCAN - 1, nused);
    int err = 0, errs[PH_NTRY], anon = 0;
    long fdl = -1;
    int k = 0;
    for (; k < PH_NTRY; k++) {
        const PhTry *t = &k_ph_try[k];
        if (t->shortname) ph_fmt(name, sizeof(name), "/vph%d", pid % 100);
        else ph_fmt(name, sizeof(name), "%svcfg-ph-%d-%d", t->noslash ? "" : "/", pid, k + 1);
        const char *arg = t->anon ? PH_ANON : name;
        ph_fmt(shown, sizeof(shown), "%s", t->anon ? "SHM_ANON" : name);
        err = 0;
        fdl = o->sys_open(arg, t->flags, t->a3, t->a4, &err);
        errs[k] = fdl < 0 ? err : 0;
        ph_log(o, "physhm_open (syscall 629) variant %d/%d %s: name %s args 0x%lx 0%lo 0x%lx -> %ld errno %d (%s)", k + 1,
               PH_NTRY, fdl < 0 ? "refused" : "OPENED", shown, t->flags, t->a3, t->a4, fdl, err, t->src);
        if (fdl >= 0) { anon = t->anon; break; }
    }
    if (fdl < 0) {
        char tab[160];
        int n = 0;
        for (int i = 0; i < PH_NTRY && n < (int)sizeof(tab) - 8; i++) {
            ph_fmt(tab + n, (unsigned)(sizeof(tab) - (unsigned)n), "%s%d:%d", i ? " " : "", i + 1, errs[i]);
            while (tab[n]) n++;
        }
        r->verdict = PH_V_NO_PHYSHM;
        ph_log(o, "errno table: %s", tab);
        ph_log(o, "VERDICT open: REFUSED for all %d variants: the game process cannot create physhm with them", PH_NTRY);
        ph_log(o, "RESULT NO-PHYSHM (nothing was taken)");
        return;
    }
    int fd = (int)fdl;
    // Review B1: 629 is known on PS4 only from emulator tables. Any fd >= 0 could be someone else's (a save file,
    // our log): before ftruncate/mmap/close touch it, it must look like a new empty object, not a file or directory.
    // Otherwise stop and leave the fd alone (no ftruncate, no close, no 630).
    {
        int64_t sz = -1;
        int mode = 0;
        int src = o->fstat_fd(fd, &sz, &mode);
        ph_log(o, "fstat(fd %d) -> 0x%08x mode 0%o size %lld", fd, (unsigned)src, (unsigned)mode, (long long)sz);
        int ft = mode & PH_S_IFMT;
        int was_free = fd >= 0 && fd < PH_FD_SCAN && !used[fd];
        ph_log(o, "fd %d %s", fd, was_free ? "was free before the sweep" : "was IN USE (or out of the scanned range) before the sweep");
        if (src != 0 || sz != 0 || ft == PH_S_IFDIR || (ft == PH_S_IFREG && !was_free)) {
            ph_log(o, "RESULT NOT-PHYSHM-FD (syscall 629 returned %d, which is not a new empty physhm object: "
                      "the probe stops and does not touch, truncate or close it)", fd);
            return;
        }
    }
    // Review B2: the name goes right away (an fd or a view keeps the object, as measured on PS5), so a crash on any
    // later step leaves nothing named in the kernel. Refused: tried again after close.
    int unlinked = 0;
    if (anon) {
        unlinked = 1;
        ph_log(o, "SHM_ANON object: no name, nothing to unlink");
    } else {
        long ur = o->sys_unlink(name, &err);
        ph_log(o, "physhm_unlink (syscall 630) right after open -> %ld errno %d", ur, err);
        unlinked = ur >= 0;
    }
    ph_point(o, 1);
    const char *stop = 0;
    int left = 0;
    void *va = 0;
    int rc = o->ftrunc(fd, PH_SIZE);
    ph_log(o, "ftruncate(fd %d, 0x%x) -> 0x%08x", fd, PH_SIZE, (unsigned)rc);
    ph_point(o, 2);
    if (rc) { stop = "ftruncate"; goto close_out; }
    rc = o->map(PH_SIZE, PH_PROT_CPU, PH_MAP_SHARED, fd, &va);
    ph_log(o, "mmap(NULL, 0x%x, prot 0x03, MAP_SHARED, fd %d, 0) -> 0x%08x va %p", PH_SIZE, fd, (unsigned)rc, va);
    if (rc || !va) { stop = "mmap 0x03"; va = 0; goto close_out; }
    ph_point(o, 3);
    ph_vq(o, va, "cpu");
    {
        volatile uint64_t *w = (volatile uint64_t *)va;
        const unsigned pages = PH_SIZE / PH_PAGE, step = PH_PAGE / 8u;
        for (unsigned i = 0; i < pages; i++) w[i * step] = PH_PAT ^ i;
        ph_point(o, 4);
        unsigned bad = 0;
        for (unsigned i = 0; i < pages; i++)
            if (w[i * step] != (PH_PAT ^ i)) bad++;
        ph_log(o, "CPU pattern: %u words written, %u read back wrong", pages, bad);
        if (bad) { r->mismatch = 1; stop = "pattern mismatch"; goto unmap_cpu; }
    }
    {
        void *vg = 0;
        rc = o->map(PH_SIZE, PH_PROT_GPU, PH_MAP_SHARED, fd, &vg);
        ph_log(o, "mmap(NULL, 0x%x, prot 0x33, MAP_SHARED, fd %d, 0) -> 0x%08x va %p", PH_SIZE, fd, (unsigned)rc, vg);
        r->gpu_rc = (rc || !vg) ? (rc ? rc : -1) : 0;
        if (r->gpu_rc == 0) {
            ph_point(o, 5);
            ph_vq(o, vg, "gpu");
            rc = o->unmap(vg, PH_SIZE);
            ph_log(o, "munmap(0x33 view) -> 0x%08x", (unsigned)rc);
            ph_point(o, 6);
            if (rc) { left = 1; stop = "munmap 0x33"; }
        } else {
            r->flex[5] = r->flex[6] = r->flex[4];
            r->dm[5] = r->dm[6] = r->dm[4];
        }
    }
unmap_cpu:
    rc = o->unmap(va, PH_SIZE);
    ph_log(o, "munmap(0x03 view) -> 0x%08x", (unsigned)rc);
    ph_point(o, 7);
    if (rc) { left = 1; if (!stop) stop = "munmap 0x03"; }
    if (left) {
        ph_log(o, "a view is left mapped: fd %d kept until the game exits (no close under a live view); name %s",
               fd, unlinked ? "already unlinked" : "STILL LINKED");
        ph_log(o, "RESULT STOPPED at %s", stop);
        return;
    }
close_out:
    rc = o->close_fd(fd);
    ph_log(o, "close(fd %d) -> 0x%08x", fd, (unsigned)rc);
    ph_point(o, 8);
    if (!unlinked) {
        long ur = o->sys_unlink(name, &err);
        ph_log(o, "physhm_unlink (syscall 630) again after close -> %ld errno %d", ur, err);
        unlinked = ur >= 0;
    }
    ph_point(o, 9);
    int freed;
    {
        int64_t df = r->flex[9] - r->flex[0], dd = r->dm[9] - r->dm[0];
        freed = r->flex[9] >= 0 && r->dm[9] >= 0 && ph_cls(-df) == 0 && ph_cls(-dd) == 0;
        ph_log(o, "VERDICT freed: %s (flex %+lld KB, dm %+lld KB vs before; name %s)", freed ? "yes" : "no",
               (long long)df / 1024, (long long)dd / 1024, unlinked ? "unlinked" : "STILL LINKED");
    }
    const char *leak = !unlinked ? "the name could not be unlinked" : (!freed ? "flex/DM did not come back" : 0);
    if (stop) { ph_log(o, "RESULT STOPPED at %s%s%s", stop, leak ? "; LEAK: " : "", leak ? leak : ""); return; }
    r->verdict = ph_verdict(r);
    {
        int64_t cf = r->flex[0] - r->flex[2], cd = r->dm[0] - r->dm[2];
        int64_t mf = r->flex[2] - ph_min3(r->flex[3], r->flex[4], r->flex[5]);
        int64_t md = r->dm[2] - ph_min3(r->dm[3], r->dm[4], r->dm[5]);
        static const char *const vn[] = { "-", "NO-PHYSHM", "CREATOR-PAYS-ONCE", "CREATOR-PAYS-ONCE-DM",
                                          "NOT-IN-GAME-FLEX", "MAPPER-PAYS", "UNCLEAR" };
        ph_log(o, "VERDICT charge: %s (ftruncate: flex -%lld KB dm -%lld KB; mmap+touch: flex -%lld KB dm -%lld KB)",
               vn[r->verdict], (long long)cf / 1024, (long long)cd / 1024, (long long)mf / 1024, (long long)md / 1024);
    }
    if (r->gpu_rc == 0) ph_log(o, "VERDICT gpu_prot: 0x33 ACCEPTED by mmap (no GPU access was made)");
    else ph_log(o, "VERDICT gpu_prot: 0x33 REFUSED rc 0x%08x", (unsigned)r->gpu_rc);
    // Review B3: in stage A the game is creator and mapper at once. OK only means stage B is worth doing; what a
    // mapping in ANOTHER process costs is answered by stage B alone.
    if (r->verdict == PH_V_MAPPER_PAYS) ph_log(o, "RESULT PATH-CLOSED (mapping physhm charges the game)");
    else if (r->gpu_rc) ph_log(o, "RESULT GPU-PROT-REFUSED");
    else if (r->verdict == PH_V_UNCLEAR) ph_log(o, "RESULT UNCLEAR (the game changed its memory during the probe: run again)");
    else if (leak) ph_log(o, "RESULT LEAK (%s: no OK while the object may still be held; repeat the probe)", leak);
    else if (r->verdict == PH_V_NOT_IN_GAME)
        ph_log(o, "RESULT OK-FOR-STAGE-B nothing-visible (neither sizing nor mapping showed in the game's flex/DM; "
                  "a pool the probe cannot see may still pay)");
    else
        ph_log(o, "RESULT OK-FOR-STAGE-B creator-paid (the game paid at ftruncate; stage A cannot tell what a mapping "
                  "in another process costs)");
    if (leak && (r->verdict == PH_V_MAPPER_PAYS || r->gpu_rc || r->verdict == PH_V_UNCLEAR))
        ph_log(o, "RESULT LEAK (%s)", leak);
}

// Once: the first call with flips >= PH_FRAME.
static const char *const k_ph_b_step[6] = { "before", "after open + unlink", "after mmap 0x03",
                                             "after reading all 128 pages", "after mmap 0x33", "after close" };
static void ph_point_b(const PhOps *o, int k)
{
    PhResult *r = &g_ph_res;
    r->flex[k] = o->flex_av();
    r->dm[k] = o->dm_av();
    ph_log(o, "STEP B%d %s: flex_av 0x%llx (%+lld KB vs before) dm_free 0x%llx (%+lld KB vs before)", k, k_ph_b_step[k],
           (long long)r->flex[k], (long long)(r->flex[k] - r->flex[0]) / 1024, (long long)r->dm[k],
           (long long)(r->dm[k] - r->dm[0]) / 1024);
}

// Stage B: open the creator's object by name (no O_CREAT), never size it; read its pattern; map 0x33; release.
// Markers: physhm-b.attached once the name is unlinked here, physhm-b.done at the end (the creator then frees).
static void ph_run_b(const PhOps *o, uint32_t flips)
{
    PhResult *r = &g_ph_res;
    const char *att = PH_B_DIR "/physhm-b.attached", *done = PH_B_DIR "/physhm-b.done";
    ph_log(o, "START stage B title %s frame %u: open %s (629 O_RDWR, mode 0, type 3), creator size 0x%x", g_ph_title,
           flips, PH_B_NAME, PH_SIZE);
    ph_point_b(o, 0);
    static uint8_t used[PH_FD_SCAN];
    int nused = 0;
    for (int i = 0; i < PH_FD_SCAN; i++) { used[i] = (uint8_t)(o->fd_used(i) != 0); nused += used[i]; }
    ph_log(o, "fd numbers 0..%d in use before open: %d", PH_FD_SCAN - 1, nused);
    int err = 0;
    long fdl = o->sys_open(PH_B_NAME, 0x2, 0, 3, &err);
    ph_log(o, "physhm_open (syscall 629) %s O_RDWR 0 3 -> %ld errno %d", PH_B_NAME, fdl, err);
    if (fdl < 0) {
        o->write_text(done, "open refused\n");
        ph_log(o, "RESULT B-OPEN-REFUSED errno %d (the game cannot open the creator's object by name)", err);
        return;
    }
    int fd = (int)fdl;
    {
        int64_t sz = -1;
        int mode = 0;
        int src = o->fstat_fd(fd, &sz, &mode);
        int ft = mode & PH_S_IFMT, was_free = fd >= 0 && fd < PH_FD_SCAN && !used[fd];
        ph_log(o, "fstat(fd %d) -> 0x%08x mode 0%o size %lld; fd %s before open", fd, (unsigned)src, (unsigned)mode,
               (long long)sz, was_free ? "was free" : "was IN USE");
        // Console 09.11 (CUSA05571): fstat on the creator's 2 MB object reported size 128 = PH_SIZE / 16 KB, i.e. this
        // object type counts its size in 16 KB pages, not bytes (stage A saw 0 before ftruncate either way). Both units
        // name the same object; anything else is not ours.
        int sz_ok = sz == (int64_t)PH_SIZE || sz == (int64_t)PH_SIZE_PAGES;
        if (src == 0 && sz_ok)
            ph_log(o, "size unit: %s (%lld == 0x%x %s)", sz == (int64_t)PH_SIZE ? "bytes" : "16K pages", (long long)sz,
                   PH_SIZE, sz == (int64_t)PH_SIZE ? "bytes" : "/ 0x4000");
        if (src != 0 || !sz_ok || ft == PH_S_IFDIR || (ft == PH_S_IFREG && !was_free)) {
            o->write_text(done, "not the creator's object\n");
            ph_log(o, "RESULT NOT-PHYSHM-FD (fd %d is not the creator's 2 MB object: not touched, not closed)", fd);
            return;
        }
    }
    {
        long ur = o->sys_unlink(PH_B_NAME, &err);
        ph_log(o, "physhm_unlink (syscall 630) %s right after open -> %ld errno %d (ENOENT 2 = the creator was first)",
               PH_B_NAME, ur, err);
    }
    o->write_text(att, "attached\n");
    ph_point_b(o, 1);
    void *va = 0;
    int rc = o->map(PH_SIZE, PH_PROT_CPU, PH_MAP_SHARED, fd, &va);
    ph_log(o, "mmap(NULL, 0x%x, prot 0x03, MAP_SHARED, fd %d, 0) -> 0x%08x va %p", PH_SIZE, fd, (unsigned)rc, va);
    const char *stop = 0;
    int left = 0;
    if (rc || !va) { stop = "mmap 0x03"; va = 0; goto close_b; }
    ph_point_b(o, 2);
    {
        volatile uint64_t *w = (volatile uint64_t *)va;
        const unsigned pages = PH_SIZE / PH_PAGE, step = PH_PAGE / 8u;
        unsigned bad = 0;
        for (unsigned i = 0; i < pages; i++)
            if (w[i * step] != (PH_B_PAT ^ i)) bad++;
        ph_log(o, "creator pattern: %u words, %u wrong", pages, bad);
        ph_point_b(o, 3);
        if (bad) { r->mismatch = 1; stop = "pattern"; goto unmap_b; }
    }
    {
        void *vg = 0;
        rc = o->map(PH_SIZE, PH_PROT_GPU, PH_MAP_SHARED, fd, &vg);
        ph_log(o, "mmap(NULL, 0x%x, prot 0x33, MAP_SHARED, fd %d, 0) -> 0x%08x va %p", PH_SIZE, fd, (unsigned)rc, vg);
        r->gpu_rc = (rc || !vg) ? (rc ? rc : -1) : 0;
        if (r->gpu_rc == 0) {
            ph_point_b(o, 4);
            ph_vq(o, vg, "gpu");
            rc = o->unmap(vg, PH_SIZE);
            ph_log(o, "munmap(0x33 view) -> 0x%08x", (unsigned)rc);
            if (rc) { left = 1; stop = "munmap 0x33"; }
        } else {
            r->flex[4] = r->flex[3];
            r->dm[4] = r->dm[3];
        }
    }
unmap_b:
    rc = o->unmap(va, PH_SIZE);
    ph_log(o, "munmap(0x03 view) -> 0x%08x", (unsigned)rc);
    if (rc) { left = 1; if (!stop) stop = "munmap 0x03"; }
    if (left) {
        o->write_text(done, "stopped\n");
        ph_log(o, "a view is left mapped: fd %d kept until the game exits; RESULT B-STOPPED at %s", fd, stop);
        return;
    }
close_b:
    rc = o->close_fd(fd);
    ph_log(o, "close(fd %d) -> 0x%08x", fd, (unsigned)rc);
    ph_point_b(o, 5);
    o->write_text(done, "done\n");
    if (stop && r->mismatch) { ph_log(o, "RESULT B-NOT-SAME-OBJECT (the creator's pattern was not there)"); return; }
    if (stop) { ph_log(o, "RESULT B-STOPPED at %s", stop); return; }
    {
        int64_t mf = 0, md = 0;
        int bad = 0;
        for (int k = 0; k <= 4; k++) {
            if (r->flex[k] < 0 || r->dm[k] < 0) bad = 1;
            if (r->flex[0] - r->flex[k] > mf) mf = r->flex[0] - r->flex[k];
            if (r->dm[0] - r->dm[k] > md) md = r->dm[0] - r->dm[k];
        }
        int cf = ph_cls(mf), cd = ph_cls(md);
        ph_log(o, "VERDICT B charge: game flex -%lld KB, game dm -%lld KB at most between open and the last mapping",
               (long long)mf / 1024, (long long)md / 1024);
        if (r->gpu_rc == 0) ph_log(o, "VERDICT gpu_prot: 0x33 ACCEPTED by mmap (no GPU access was made)");
        else ph_log(o, "VERDICT gpu_prot: 0x33 REFUSED rc 0x%08x", (unsigned)r->gpu_rc);
        // Order mirrors stage A (ph_run result): a budget charge closes the path first, then a refused GPU prot
        // (useless for canvas) wins over the success line, then noise, then success.
        if (cf == 2 || cd == 2)
            ph_log(o, "RESULT B-GAME-PAYS (opening/mapping the creator's object charged the game: path closed)");
        else if (r->gpu_rc)
            ph_log(o, "RESULT B-GPU-PROT-REFUSED (the game did not pay, but mmap 0x33 was refused: no GPU path for canvas)");
        else if (bad || cf == 1 || cd == 1)
            ph_log(o, "RESULT B-UNCLEAR (the game changed its memory during the probe, or a query failed: run again)");
        else
            ph_log(o, "RESULT B-OTHER-PROCESS-PAYS (the creator's 2 MB did not show in the game's flex/DM)");
    }
}

// ---- stage C ----
static const char *const k_ph_c_step[9] = { "before", "after open + unlink", "after mmap 0x03", "after the CPU check",
                                            "after mmap 0x33", "after the own block", "after the GPU dispatch",
                                            "after the CPU verify", "after release" };
static void ph_point_c(const PhOps *o, int k)
{
    PhResult *r = &g_ph_res;
    r->flex[k] = o->flex_av();
    r->dm[k] = o->dm_av();
    ph_log(o, "STEP C%d %s: flex_av 0x%llx (%+lld KB vs before) dm_free 0x%llx (%+lld KB vs before)", k, k_ph_c_step[k],
           (long long)r->flex[k], (long long)(r->flex[k] - r->flex[0]) / 1024, (long long)r->dm[k],
           (long long)(r->dm[k] - r->dm[0]) / 1024);
}

// "size <bytes>" of the ready file: 4, 8, 16, 24 or 32 MB, else 0.
static uint64_t ph_c_ready_size(const char *t)
{
    for (int i = 0; t[i]; i++) {
        if ((i == 0 || t[i - 1] == '\n') && t[i] == 's' && t[i + 1] == 'i' && t[i + 2] == 'z' && t[i + 3] == 'e' &&
            t[i + 4] == ' ') {
            uint64_t v = 0;
            int j = i + 5, n = 0;
            while (t[j] >= '0' && t[j] <= '9' && n < 12) { v = v * 10u + (uint64_t)(t[j] - '0'); j++; n++; }
            if (!n || (t[j] != '\n' && t[j] != 0)) return 0;
            uint64_t mb = v >> 20;
            if ((v & 0xFFFFFu) || !(mb == 4 || mb == 8 || mb == 16 || mb == 24 || mb == 32)) return 0;
            return v;
        }
    }
    return 0;
}

// One dispatch: group g = 16 KB page g of the pool (phc.ll). User data: V# pool (the 0x33 view), V# out (own block).
// Packets as the classic build_dcb: SET_SH_REG, DISPATCH_DIRECT, EOP label write (cache flush + 32-bit seq), WAIT_REG_MEM
// on it, SURFACE_SYNC; one SURFACE_SYNC before the dispatch so no stale line of the pool is read.
static uint32_t ph_c_dcb(uint32_t *p0, uint64_t code, uint64_t pool, uint32_t pool_sz, uint64_t out, uint32_t out_sz,
                         uint64_t lbl, uint32_t seq)
{
    uint32_t *p = p0;
    uint32_t vs[8] = { (uint32_t)pool, (uint32_t)(pool >> 32) & 0xFFFFu, pool_sz, 0x00027FACu,
                       (uint32_t)out, (uint32_t)(out >> 32) & 0xFFFFu, out_sz, 0x00027FACu };
    *p++ = PH_PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    *p++ = PH_PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(code >> 8); *p++ = (uint32_t)(code >> 40);
    *p++ = PH_PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = PHC_RSRC1; *p++ = PHC_RSRC2;
    *p++ = PH_PKT3(0x76, 4, 1); *p++ = 0x207; *p++ = 64; *p++ = 1; *p++ = 1;
    *p++ = PH_PKT3(0x76, 9, 1); *p++ = 0x240; for (int i = 0; i < 8; i++) *p++ = vs[i];
    *p++ = PH_PKT3(0x15, 4, 1); *p++ = pool_sz / PH_PAGE; *p++ = 1; *p++ = 1; *p++ = 1;
    *p++ = PH_PKT3(0x47, 5, 0); *p++ = 0x00000528u; *p++ = (uint32_t)lbl; *p++ = 0x40000000u | ((uint32_t)(lbl >> 32) & 0xFFFFu);
    *p++ = seq; *p++ = 0;
    *p++ = PH_PKT3(0x3C, 6, 0); *p++ = 0x13; *p++ = (uint32_t)lbl; *p++ = (uint32_t)(lbl >> 32); *p++ = seq;
    *p++ = 0xFFFFFFFFu; *p++ = 0x0A;
    *p++ = PH_PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
    return (uint32_t)(p - p0);
}

// Review C2/C2b: when to submit from the io thread. Nothing locks sceGnmSubmitCommandBuffers against the game's own
// submit on its render thread. g_flips grows at the START of the game's flip hook (main.c flip_inner_ex, on_sub),
// BEFORE the original submit is called, so "right after the change" is inside the game's submit window. The marks main.c
// sets after the original submit returns (g_rel_t, g_last_submit_enter_t) are declared after this header and are not
// visible here. 4 ms alone is not enough either (review C2c): in a frame-generation frame the hook may sleep after
// g_flips++ (shq wait up to 40 ms, the pacer, pre_hold), submits, holds about half a frame and submits again.
// So the moment needs all of: g_flips changed; PH_C_QUIET_US passed without another change; and no thread is inside a
// submit hook - main.c g_in_submit_tid[] (declared before this header) is non-zero for a thread between
// vcfg_in_submit_inc and _dec, which brackets flip_inner_ex in the SubmitAndFlip hooks and the original call in the
// SubmitCommandBuffers hooks. A change of g_flips starts the quiet time again. PH_C_FLIP_WAIT_US in all while no
// thread was seen in a hook (no flip, or flips too close together: the submit goes as before, logged). Review C2d: once
// a thread was seen in a hook after a flip, the search goes on (window after window) up to PH_C_BUSY_WAIT_US in all;
// no empty table after a flip by then = no_safe: nothing is submitted (RESULT C-NO-SAFE-MOMENT, all released).
#define PH_C_FLIP_WAIT_US 100000u
#define PH_C_BUSY_WAIT_US 1000000u
#define PH_C_QUIET_US 4000u
typedef struct {
    int seen, quiet;          /* a flip was seen; then PH_C_QUIET_US passed without another one */
    uint32_t f_from, f_flip;  /* g_flips at the start, at the last change seen */
    uint32_t again;           /* changes during a quiet time (each restarted it) */
    uint32_t busy_seen;       /* polls after the quiet time that found a thread inside a submit hook */
    int busy_last;            /* the last poll found one (a LIMIT end with a thread in a hook) */
    int no_safe;              /* review C2d: no moment, and a thread was seen in a hook after a flip: do not submit */
    uint64_t t_flip, t_end;   /* us from the start: last change seen, end of the wait */
} PhMoment;
static PhMoment ph_c_moment(uint32_t (*flips)(void), int (*in_hook)(void), uint64_t (*now)(void),
                            void (*nap)(uint32_t us))
{
    PhMoment m;
    m.seen = m.quiet = 0;
    m.again = m.busy_seen = 0;
    m.busy_last = m.no_safe = 0;
    m.t_flip = 0;
    uint64_t t0 = now(), t;
    uint32_t last = flips();
    m.f_from = m.f_flip = last;
    while ((t = now()) - t0 < (m.busy_seen ? PH_C_BUSY_WAIT_US : PH_C_FLIP_WAIT_US)) {
        uint32_t f = flips();
        if (f != last) {
            if (m.seen) m.again++;
            m.seen = 1;
            last = m.f_flip = f;
            m.t_flip = t - t0;
        } else if (m.seen && t - t0 - m.t_flip >= PH_C_QUIET_US) {
            m.busy_last = in_hook() != 0;
            if (!m.busy_last) { m.quiet = 1; break; }
            m.busy_seen++;
        }
        nap(100);
    }
    m.t_end = now() - t0;
    m.no_safe = !m.quiet && m.busy_seen > 0;
    return m;
}

// Stage C: open the creator's pool by name (no O_CREAT, never sized here), check it on the CPU, then one GPU dispatch
// reads all of it (checksum + the creator's per-page words into the own block) and writes a new pattern over all of it.
// Runs on the io thread, once. Any failure: release everything and stop; the game runs on. Only a GPU that has not
// answered (timeout / ambiguous submit error) keeps the views, the fd and the own block for the rest of the session.
static void ph_run_c(const PhOps *o, uint32_t flips, uint64_t size)
{
    PhResult *r = &g_ph_res;
    const char *att = PH_B_DIR "/physhm-c.attached", *done = PH_B_DIR "/physhm-c.done";
    const uint32_t pages = (uint32_t)(size / PH_PAGE), mb = (uint32_t)(size >> 20);
    ph_log(o, "START stage C title %s frame %u: open %s (629 O_RDWR, mode 0, type 3), creator size 0x%llx (%u MB, %u pages)",
           g_ph_title, flips, PH_C_NAME, (unsigned long long)size, mb, pages);
    ph_point_c(o, 0);
    static uint8_t used[PH_FD_SCAN];
    int nused = 0;
    for (int i = 0; i < PH_FD_SCAN; i++) { used[i] = (uint8_t)(o->fd_used(i) != 0); nused += used[i]; }
    ph_log(o, "fd numbers 0..%d in use before open: %d", PH_FD_SCAN - 1, nused);
    int err = 0;
    long fdl = o->sys_open(PH_C_NAME, 0x2, 0, 3, &err);
    ph_log(o, "physhm_open (syscall 629) %s O_RDWR 0 3 -> %ld errno %d", PH_C_NAME, fdl, err);
    if (fdl < 0) {
        o->write_text(done, "open refused\n");
        ph_log(o, "RESULT C-OPEN-REFUSED errno %d", err);
        return;
    }
    int fd = (int)fdl;
    {
        int64_t sz = -1;
        int mode = 0;
        int src = o->fstat_fd(fd, &sz, &mode);
        int ft = mode & PH_S_IFMT, was_free = fd >= 0 && fd < PH_FD_SCAN && !used[fd];
        ph_log(o, "fstat(fd %d) -> 0x%08x mode 0%o size %lld; fd %s before open", fd, (unsigned)src, (unsigned)mode,
               (long long)sz, was_free ? "was free" : "was IN USE");
        int sz_ok = sz == (int64_t)size || sz == (int64_t)pages;   // bytes, or 16 KB pages as on the console (stage B)
        if (src == 0 && sz_ok) ph_log(o, "size unit: %s", sz == (int64_t)size ? "bytes" : "16K pages");
        if (src != 0 || !sz_ok || ft == PH_S_IFDIR || (ft == PH_S_IFREG && !was_free)) {
            o->write_text(done, "not the creator's object\n");
            ph_log(o, "RESULT NOT-PHYSHM-FD (fd %d is not the creator's %u MB pool: not touched, not closed)", fd, mb);
            return;
        }
    }
    {
        long ur = o->sys_unlink(PH_C_NAME, &err);
        ph_log(o, "physhm_unlink (syscall 630) %s right after open -> %ld errno %d (ENOENT 2 = the creator was first)",
               PH_C_NAME, ur, err);
    }
    o->write_text(att, "attached\n");
    ph_point_c(o, 1);
    const char *stop = 0, *res = 0;
    int keep = 0, rc;
    void *va = 0, *vg = 0, *own = 0;
    uint32_t sum = 0;
    rc = o->map(size, PH_PROT_CPU, PH_MAP_SHARED, fd, &va);
    ph_log(o, "mmap(NULL, 0x%llx, prot 0x03, MAP_SHARED, fd %d, 0) -> 0x%08x va %p", (unsigned long long)size, fd,
           (unsigned)rc, va);
    if (rc || !va) { va = 0; stop = "mmap 0x03"; res = "C-STOPPED"; goto release; }
    ph_point_c(o, 2);
    {
        volatile uint64_t *w = (volatile uint64_t *)va;
        volatile uint32_t *d = (volatile uint32_t *)va;
        const unsigned step = PH_PAGE / 8u;
        unsigned bad = 0;
        uint64_t t0 = o->now_us();
        o->cache_flush(va, size);
        uint64_t t1 = o->now_us();
        for (unsigned i = 0; i < pages; i++)
            if (w[i * step] != (PH_C_PAT ^ i)) bad++;
        uint64_t t2 = o->now_us();
        for (uint64_t i = 0; i < size / 4u; i++) sum += d[i];
        uint64_t t3 = o->now_us();
        ph_log(o, "creator pattern: %u pages, %u wrong; CPU sum of all %llu dwords 0x%08x", pages, bad,
               (unsigned long long)(size / 4u), sum);
        ph_log(o, "CPU passes: clflush %llu us, pattern %llu us, sum of %u MB %llu us", (unsigned long long)(t1 - t0),
               (unsigned long long)(t2 - t1), mb, (unsigned long long)(t3 - t2));
        ph_point_c(o, 3);
        if (bad) { r->mismatch = 1; stop = "pattern"; res = "C-NOT-SAME-OBJECT"; goto release; }
    }
    rc = o->map(size, PH_PROT_GPU, PH_MAP_SHARED, fd, &vg);
    ph_log(o, "mmap(NULL, 0x%llx, prot 0x33, MAP_SHARED, fd %d, 0) -> 0x%08x va %p", (unsigned long long)size, fd,
           (unsigned)rc, vg);
    r->gpu_rc = (rc || !vg) ? (rc ? rc : -1) : 0;
    if (r->gpu_rc) { vg = 0; stop = "mmap 0x33"; res = "C-GPU-PROT-REFUSED"; goto release; }
    ph_point_c(o, 4);
    ph_vq(o, vg, "gpu");
    {
        uint64_t g = (uint64_t)(uintptr_t)vg;
        if ((g & 0xFFu) || ((g + size - 1u) >> 48)) {   // mmap gives 16 KB alignment; a V# base must be below 2^48
            ph_log(o, "0x33 view %p is not usable for a V# (alignment or above 48 bits)", vg);
            stop = "GPU VA"; res = "C-GPU-VA-BAD"; goto release;
        }
    }
    rc = o->own_alloc(PH_C_OWN, &own);
    ph_log(o, "own block 0x%x prot 0x33 -> 0x%08x va %p", PH_C_OWN, (unsigned)rc, own);
    if (rc || !own || ((uint64_t)(uintptr_t)own & 0xFFu) || (((uint64_t)(uintptr_t)own + PH_C_OWN - 1u) >> 48)) {
        if (!rc && own) { o->own_free(own, PH_C_OWN); }
        own = 0; stop = "own block"; res = "C-NO-OWN-MEM"; goto release;
    }
    ph_point_c(o, 5);
    {
        uint8_t *b = (uint8_t *)own;
        for (uint32_t i = 0; i < PH_C_OWN; i++) b[i] = 0;
        const uint32_t *code = phc_code;
        uint32_t *cd = (uint32_t *)(b + PH_C_O_CODE);
        for (uint32_t i = 0; i < PHC_NWORDS; i++) cd[i] = code[i];
        volatile uint32_t *out = (volatile uint32_t *)(b + PH_C_O_OUT);
        volatile uint32_t *label = (volatile uint32_t *)(b + PH_C_O_LABEL);
        uint32_t out_sz = 64u + pages * 8u;
        uint32_t *dcb = (uint32_t *)(b + PH_C_O_DCB);
        uint32_t ndw = ph_c_dcb(dcb, (uint64_t)(uintptr_t)cd, (uint64_t)(uintptr_t)vg, (uint32_t)size,
                                (uint64_t)(uintptr_t)out, out_sz, (uint64_t)(uintptr_t)label, PH_C_SEQ);
        o->cache_flush(va, size);   // nothing of the pool may wait in a CPU cache while the GPU reads it
        o->cache_flush(own, PH_C_OWN);
        rc = o->gpu_run(dcb, ndw, label, PH_C_SEQ, PH_C_GPU_MS);
        ph_log(o, "GPU dispatch: %u groups x 64 threads, %u dwords of commands -> %s rc 0x%08x label 0x%08x", pages, ndw,
               rc == 0 ? "done" : (rc == 1 ? "TIMEOUT" : (rc == 2 ? "NOT SUBMITTED (no safe moment)" : "SUBMIT FAILED")),
               (unsigned)rc, *label);
        ph_point_c(o, 6);
        if (rc == 2) {   // review C2d: the GPU got nothing, so everything can go
            stop = "no safe moment to submit"; res = "C-NO-SAFE-MOMENT";
            goto release;
        }
        if (rc) {
            keep = 1;
            stop = rc == 1 ? "GPU timeout" : "GPU submit";
            res = rc == 1 ? "C-GPU-TIMEOUT" : "C-GPU-SUBMIT-FAIL";
            goto release;
        }
        uint64_t t4 = o->now_us();
        o->cache_flush(own, PH_C_OWN);
        o->cache_flush(va, size);
        uint64_t t5 = o->now_us();
        uint32_t copy_bad = 0, wbad = 0;
        for (uint32_t i = 0; i < pages; i++) {
            uint64_t want = PH_C_PAT ^ i;
            if (out[16u + 2u * i] != (uint32_t)want || out[17u + 2u * i] != (uint32_t)(want >> 32)) copy_bad++;
        }
        int read_ok = out[0] == sum && out[1] == pages * 64u && !copy_bad;
        ph_log(o, "GPU read: sum 0x%08x (CPU 0x%08x), threads %u of %u, creator words wrong %u of %u -> %s", out[0], sum,
               out[1], pages * 64u, copy_bad, pages, read_ok ? "OK" : "FAIL");
        volatile uint32_t *d = (volatile uint32_t *)va;
        uint32_t first_bad = 0xFFFFFFFFu;
        for (uint32_t i = 0; i < (uint32_t)(size / 4u); i++)
            if (d[i] != (PH_C_NEW ^ i)) { if (!wbad) first_bad = i; wbad++; }
        uint64_t t6 = o->now_us();
        ph_log(o, "GPU write: %u of %u dwords wrong (first at dword %u) -> %s", wbad, (uint32_t)(size / 4u),
               wbad ? first_bad : 0u, wbad ? "FAIL" : "OK");
        ph_log(o, "CPU passes: clflush %llu us, read check + write check of %u MB %llu us", (unsigned long long)(t5 - t4),
               mb, (unsigned long long)(t6 - t5));
        ph_point_c(o, 7);
        if (!read_ok) { stop = "GPU read"; res = "C-GPU-READ-FAIL"; }
        else if (wbad) { stop = "GPU write"; res = "C-GPU-WRITE-FAIL"; }
    }
release:
    if (keep) {
        o->write_text(done, "gpu did not answer\n");
        ph_log(o, "the GPU may still use the pool and the own block: fd %d, both views and the own block are kept until "
                  "the game exits (nothing freed under a live GPU job)", fd);
        ph_log(o, "RESULT %s at %s", res, stop);
        return;
    }
    {
        int left = 0;
        if (own) { rc = o->own_free(own, PH_C_OWN); ph_log(o, "own block freed -> 0x%08x", (unsigned)rc); }
        if (vg) { rc = o->unmap(vg, size); ph_log(o, "munmap(0x33 view) -> 0x%08x", (unsigned)rc); if (rc) left = 1; }
        if (va) { rc = o->unmap(va, size); ph_log(o, "munmap(0x03 view) -> 0x%08x", (unsigned)rc); if (rc) left = 1; }
        if (left) {
            o->write_text(done, "stopped\n");
            ph_log(o, "a view is left mapped: fd %d kept until the game exits; RESULT C-STOPPED at munmap%s%s", fd,
                   stop ? " after " : "", stop ? stop : "");
            return;
        }
        rc = o->close_fd(fd);
        ph_log(o, "close(fd %d) -> 0x%08x", fd, (unsigned)rc);
        ph_point_c(o, 8);
        o->write_text(done, "done\n");
    }
    if (stop) { ph_log(o, "RESULT %s at %s", res, stop); return; }
    {
        int64_t mf = 0, md = 0;
        int bad = 0;
        for (int k = 0; k <= 7; k++) {
            if (r->flex[k] < 0 || r->dm[k] < 0) bad = 1;
            if (r->flex[0] - r->flex[k] > mf) mf = r->flex[0] - r->flex[k];
            if (r->dm[0] - r->dm[k] > md) md = r->dm[0] - r->dm[k];
        }
        int cf = ph_cls(mf), cd = ph_cls(md);
        ph_log(o, "VERDICT C charge: game flex -%lld KB, game dm -%lld KB at most between open and the CPU verify "
                  "(the own block is 0x%x)", (long long)mf / 1024, (long long)md / 1024, PH_C_OWN);
        ph_log(o, "VERDICT C gpu: the dispatch read all %u MB of the creator's pool and wrote all of it", mb);
        if (cf == 2 || cd == 2)
            ph_log(o, "RESULT C-GAME-PAYS %u (GPU read/write worked, but the pool charged the game: path closed)", mb);
        else if (bad || cf == 1 || cd == 1)
            ph_log(o, "RESULT C-UNCLEAR %u (GPU read/write worked; the game changed its memory or a query failed)", mb);
        else
            ph_log(o, "RESULT C-GPU-RW-OK %u (GPU read and wrote the creator's %u MB; not in the game's flex/DM)", mb, mb);
    }
}

// ---- stage D ----
#define PH_D_NAME "/vcfg-phd"
#define PH_D_PAT 0x5643464750484431ull   /* "VCFGPHD1" ^ page, written by the creator */
#define PH_D_FILL 0x44464C31u            /* the CPU fills the pool with PH_D_FILL ^ dword before check 2 */
#define PH_D_BEAT_US 1000000ull          /* heartbeat physhm-d.alive, creator-left check */
#define PH_D_SAMPLE_US 10000000ull       /* flex/DM line */
#define PH_D_CHECK2_US 60000000ull       /* second GPU check after the first */
#define PH_D_PEER_US 2000000ull          /* autostart: a live creator's cbeat changes within this time */
#define PH_D_BIN_MAX 0x10000             /* creator .bin size limit (the stage C one is 18 KB) */
#define PH_D_SHA_MIN 16                  /* hex digits of the sha256 prefix in the .sig file, at least */
#define PH_D_PORT 9090
#define PH_D_LINES 3000u                 /* log lines in stage D (a 10 s sample for 6 h is ~2200) */
#define PH_D_DIR PH_B_DIR
static const char *const k_ph_d_step[6] = { "before", "after open + unlink", "after mmap 0x03", "after the CPU check",
                                            "after mmap 0x33", "after attached" };
static void ph_point_d(const PhOps *o, int k)
{
    PhResult *r = &g_ph_res;
    r->flex[k] = o->flex_av();
    r->dm[k] = o->dm_av();
    ph_log(o, "STEP D%d %s: flex_av 0x%llx (%+lld KB vs before) dm_free 0x%llx (%+lld KB vs before)", k, k_ph_d_step[k],
           (long long)r->flex[k], (long long)(r->flex[k] - r->flex[0]) / 1024, (long long)r->dm[k],
           (long long)(r->dm[k] - r->dm[0]) / 1024);
}

// SHA-256 (FIPS 180-4), own code: the autostart checks the creator .bin against the prefix in its .sig file.
static const uint32_t k_ph_sha[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u };
static uint32_t ph_ror(uint32_t x, int r) { return (x >> r) | (x << (32 - r)); }
static void ph_sha_block(uint32_t *h, const uint8_t *p)
{
    uint32_t w[64], a[8];
    for (int i = 0; i < 16; i++)
        w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ph_ror(w[i - 15], 7) ^ ph_ror(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ph_ror(w[i - 2], 17) ^ ph_ror(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    for (int i = 0; i < 8; i++) a[i] = h[i];
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = a[7] + (ph_ror(a[4], 6) ^ ph_ror(a[4], 11) ^ ph_ror(a[4], 25)) + ((a[4] & a[5]) ^ (~a[4] & a[6])) +
                      k_ph_sha[i] + w[i];
        uint32_t t2 = (ph_ror(a[0], 2) ^ ph_ror(a[0], 13) ^ ph_ror(a[0], 22)) + ((a[0] & a[1]) ^ (a[0] & a[2]) ^ (a[1] & a[2]));
        a[7] = a[6]; a[6] = a[5]; a[5] = a[4]; a[4] = a[3] + t1; a[3] = a[2]; a[2] = a[1]; a[1] = a[0]; a[0] = t1 + t2;
    }
    for (int i = 0; i < 8; i++) h[i] += a[i];
}
static void ph_sha256(const uint8_t *m, uint32_t n, uint8_t *out)
{
    uint32_t h[8] = { 0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au, 0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u };
    uint8_t t[128];
    uint32_t i = 0;
    for (; i + 64 <= n; i += 64) ph_sha_block(h, m + i);
    uint32_t r = n - i, tl = r < 56 ? 64 : 128;
    for (uint32_t k = 0; k < tl; k++) t[k] = 0;
    for (uint32_t k = 0; k < r; k++) t[k] = m[i + k];
    t[r] = 0x80;
    uint64_t bits = (uint64_t)n * 8u;
    for (int k = 0; k < 8; k++) t[tl - 1 - k] = (uint8_t)(bits >> (8 * k));
    ph_sha_block(h, t);
    if (tl == 128) ph_sha_block(h, t + 64);
    for (int k = 0; k < 32; k++) out[k] = (uint8_t)(h[k / 4] >> (24 - 8 * (k % 4)));
}
// The decimal after "<key>" at a line start, or -1.
static int64_t ph_field(const char *b, const char *key)
{
    for (int i = 0; b[i]; i++) {
        if (i && b[i - 1] != '\n') continue;
        int j = 0;
        while (key[j] && b[i + j] == key[j]) j++;
        if (key[j]) continue;
        int64_t v = 0;
        int nd = 0;
        while (b[i + j] >= '0' && b[i + j] <= '9' && nd < 18) { v = v * 10 + (b[i + j] - '0'); j++; nd++; }
        if (nd) return v;
    }
    return -1;
}
static int64_t ph_d_cbeat(const PhOps *o)
{
    char b[96];
    if (o->read_text(PH_D_DIR "/physhm-d.cbeat", b, (int)sizeof(b)) < 0) return -1;
    return ph_field(b, "beat ");
}
static int ph_hexv(char c) { return c >= '0' && c <= '9' ? c - '0' : (c >= 'a' && c <= 'f' ? c - 'a' + 10 : (c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1)); }

// D3: read the creator .bin and its .sig ("size <bytes>\nsha256 <hex prefix, >= 16 digits>\n"), check both and that the
// file is a stage D creator (it names physhm-d.go), then send it once to the BinLoader. Never twice per game process.
// The buffer is a temporary own block (not a static array: 64 KB of .bss would sit in every game's memory for good).
#define PH_D_BIN_BUF 0x14000u
/* ph_d_autostart's answer: SENT the .bin went out; REFUSED checked here, nothing sent; NOCONN the connect to
   127.0.0.1:9090 failed (refused, SO_ERROR or no answer in 2 s: send_local -2), nothing sent, so no creator can come;
   FAILED any other send error (socket, or a part of the .bin went out) */
enum { PH_SEND_SENT = 0, PH_SEND_REFUSED, PH_SEND_NOCONN, PH_SEND_FAILED };
/* send_local's reason for -2 is ECONNREFUSED (errno 61): "connect (98) errno 61" or "connect (98) SO_ERROR 61 ..." */
static int ph_conn_refused(const char *m)
{
    static const char *const pre[] = { "connect (98) errno 61", "connect (98) SO_ERROR 61 " };
    for (int k = 0; k < 2; k++) {
        int i = 0;
        while (pre[k][i] && m[i] == pre[k][i]) i++;
        if (!pre[k][i] && (k == 1 || !m[i])) return 1;
    }
    return 0;
}
static void ph_d_autostart_in(const PhOps *o, uint8_t *g_ph_d_bin, int *res)
{
    *res = PH_SEND_REFUSED;
    const char *why = 0;
    char sig[160], m[96];
    int n = o->read_bin(PH_D_DIR "/physhm_creator.bin", g_ph_d_bin, PH_D_BIN_MAX + 1);
    int sn = o->read_text(PH_D_DIR "/physhm_creator.sig", sig, (int)sizeof(sig));
    uint8_t dg[32];
    int hex = 0, same = 1;
    if (n < 0) why = "no /data/bb_probe/physhm_creator.bin";
    else if (n > PH_D_BIN_MAX || n < 64) why = "creator .bin size out of range";
    else if (sn < 0) why = "no /data/bb_probe/physhm_creator.sig";
    if (!why) {
        if (sn >= (int)sizeof(sig)) sn = (int)sizeof(sig) - 1;
        sig[sn] = 0;
        if (ph_field(sig, "size ") != n) why = "size differs from the .sig";
    }
    if (!why) {
        ph_sha256(g_ph_d_bin, (uint32_t)n, dg);
        const char *h = 0;
        for (int i = 0; sig[i] && !h; i++)
            if ((i == 0 || sig[i - 1] == '\n') && sig[i] == 's' && sig[i + 1] == 'h' && sig[i + 2] == 'a' && sig[i + 3] == '2' &&
                sig[i + 4] == '5' && sig[i + 5] == '6' && sig[i + 6] == ' ')
                h = sig + i + 7;
        for (; h && hex < 64 && ph_hexv(h[hex]) >= 0; hex++)
            if (ph_hexv(h[hex]) != ((dg[hex / 2] >> (hex % 2 ? 0 : 4)) & 15)) same = 0;
        if (hex < PH_D_SHA_MIN) why = "no sha256 prefix of 16+ hex digits in the .sig";
        else if (!same) why = "sha256 differs from the .sig";
    }
    if (!why) {
        static const char tag[] = "physhm-d.go";
        int found = 0;
        for (int i = 0; i + 11 <= n && !found; i++) {
            int j = 0;
            while (j < 11 && g_ph_d_bin[i + j] == (uint8_t)tag[j]) j++;
            found = j == 11;
        }
        if (!found) why = "the .bin is not a stage D creator (no physhm-d.go in it)";
    }
    if (why) {
        ph_log(o, "AUTOSTART REFUSED: %s (nothing sent)", why);
        return;
    }
    ph_log(o, "autostart: creator .bin %d bytes, sha256 %02x%02x%02x%02x%02x%02x%02x%02x... matches %d hex digits of the .sig",
           n, dg[0], dg[1], dg[2], dg[3], dg[4], dg[5], dg[6], dg[7], hex);
    // a ready file of an older session must not be taken for the new creator's: spoil it before the send (the creator
    // removes it on start and writes its own)
    o->write_text(PH_D_DIR "/physhm-d.ready", "stale\n");
    m[0] = 0;
    int rc = o->send_local(PH_D_PORT, g_ph_d_bin, n, m, (int)sizeof(m));
    if (rc == 0) ph_log(o, "AUTOSTART SENT %d bytes to 127.0.0.1:%d", n, PH_D_PORT);
    else ph_log(o, "AUTOSTART SEND FAILED rc %d at %s (the game process may not reach 127.0.0.1:%d; nothing else tried)", rc,
                m, PH_D_PORT);
    if (rc == -2 && ph_conn_refused(m))
        ph_log(o, "AUTOSTART HINT: nothing listens on 127.0.0.1:%d (errno 61 = connection refused). Check: GoldHEN BinLoader is ON (Settings > GoldHEN > BinLoader Server) and no other tool holds port %d; then restart the game", PH_D_PORT, PH_D_PORT);
    else if (rc == -2)   // SO_ERROR other than 61, or no answer in 2 s: the reason is the one in the line above
        ph_log(o, "AUTOSTART HINT: no connection to 127.0.0.1:%d (see the reason above). Check: GoldHEN BinLoader is ON (Settings > GoldHEN > BinLoader Server) and no other tool holds port %d; then restart the game", PH_D_PORT, PH_D_PORT);
    *res = rc == 0 ? PH_SEND_SENT : rc == -2 ? PH_SEND_NOCONN : PH_SEND_FAILED;
}
static int ph_d_autostart(const PhOps *o)
{
    void *buf = 0;
    int rc = o->own_alloc(PH_D_BIN_BUF, &buf);
    if (rc || !buf) { ph_log(o, "AUTOSTART REFUSED: no buffer (0x%08x; nothing sent)", (unsigned)rc); return PH_SEND_REFUSED; }
    int r = PH_SEND_REFUSED;
    ph_d_autostart_in(o, (uint8_t *)buf, &r);
    o->own_free(buf, PH_D_BIN_BUF);
    if (r == PH_SEND_NOCONN) __atomic_store_n(&g_ph_d_noconn, 1, __ATOMIC_RELEASE);
    return r;
}

// One GPU read/write check of the held pool (stage C dispatch and verification). Check 1 reads the creator's page
// pattern; check 2 first verifies that the pool still holds check 1's GPU pattern (persist), then fills it with a new
// CPU pattern so that its GPU write is told apart from check 1's. Returns 0 OK, 1 read fail, 2 write fail, 3 GPU stuck
// (timeout / submit error: the own block is kept), 4 not submitted (no safe moment), 5 no own block.
static int ph_d_gpu(const PhOps *o, int run, uint32_t *persist_bad)
{
    PhD *d = &g_ph_d;
    const uint64_t size = d->size;
    const uint32_t pages = (uint32_t)(size / PH_PAGE), mb = (uint32_t)(size >> 20), ndw_pool = (uint32_t)(size / 4u);
    volatile uint32_t *dv = (volatile uint32_t *)d->va;
    uint64_t t0 = o->now_us();
    o->cache_flush(d->va, size);
    uint32_t sum = 0;
    if (run > 1) {   // one pass (a CPU read of 32 MB of physhm took ~1.5 s on the console): check, fill, sum of the fill
        uint32_t bad = 0, first = 0;
        for (uint32_t i = 0; i < ndw_pool; i++) {
            if (dv[i] != (PH_C_NEW ^ i)) { if (!bad) first = i; bad++; }
            dv[i] = PH_D_FILL ^ i;
            sum += PH_D_FILL ^ i;
        }
        *persist_bad = bad;
        ph_log(o, "check %d: the pool still holds check 1's GPU pattern: %u of %u dwords wrong (first at dword %u) -> %s",
               run, bad, ndw_pool, first, bad ? "LOST" : "OK");
        o->cache_flush(d->va, size);
    } else {
        for (uint32_t i = 0; i < ndw_pool; i++) sum += dv[i];
    }
    uint64_t t1 = o->now_us();
    ph_log(o, "check %d: CPU passes before the GPU %llu us (sum of %u MB 0x%08x)", run, (unsigned long long)(t1 - t0), mb, sum);
    void *own = 0;
    int rc = o->own_alloc(PH_C_OWN, &own);
    if (rc || !own || ((uint64_t)(uintptr_t)own & 0xFFu) || (((uint64_t)(uintptr_t)own + PH_C_OWN - 1u) >> 48)) {
        if (!rc && own) o->own_free(own, PH_C_OWN);
        ph_log(o, "check %d: own block 0x%x prot 0x33 -> 0x%08x: no GPU check", run, PH_C_OWN, (unsigned)rc);
        return 5;
    }
    uint8_t *b = (uint8_t *)own;
    for (uint32_t i = 0; i < PH_C_OWN; i++) b[i] = 0;
    uint32_t *cd = (uint32_t *)(b + PH_C_O_CODE);
    for (uint32_t i = 0; i < PHC_NWORDS; i++) cd[i] = phc_code[i];
    volatile uint32_t *out = (volatile uint32_t *)(b + PH_C_O_OUT);
    volatile uint32_t *label = (volatile uint32_t *)(b + PH_C_O_LABEL);
    uint32_t *dcb = (uint32_t *)(b + PH_C_O_DCB);
    uint32_t seq = PH_C_SEQ + (uint32_t)run;
    uint32_t ndw = ph_c_dcb(dcb, (uint64_t)(uintptr_t)cd, (uint64_t)(uintptr_t)d->vg, (uint32_t)size,
                            (uint64_t)(uintptr_t)out, 64u + pages * 8u, (uint64_t)(uintptr_t)label, seq);
    o->cache_flush(d->va, size);
    o->cache_flush(own, PH_C_OWN);
    rc = o->gpu_run(dcb, ndw, label, seq, PH_C_GPU_MS);
    ph_log(o, "check %d: GPU dispatch %u groups x 64 threads -> %s rc 0x%08x label 0x%08x", run, pages,
           rc == 0 ? "done" : (rc == 1 ? "TIMEOUT" : (rc == 2 ? "NOT SUBMITTED (no safe moment)" : "SUBMIT FAILED")),
           (unsigned)rc, *label);
    if (rc == 2) { o->own_free(own, PH_C_OWN); return 4; }
    if (rc) {
        ph_log(o, "check %d: the GPU may still use the pool and the own block: both are kept for the session", run);
        return 3;
    }
    o->cache_flush(own, PH_C_OWN);
    o->cache_flush(d->va, size);
    uint32_t copy_bad = 0, wbad = 0, first_bad = 0;
    for (uint32_t i = 0; i < pages; i++) {
        uint32_t lo, hi;
        if (run == 1) { uint64_t want = PH_D_PAT ^ i; lo = (uint32_t)want; hi = (uint32_t)(want >> 32); }
        else { lo = PH_D_FILL ^ (i * (PH_PAGE / 4u)); hi = PH_D_FILL ^ (i * (PH_PAGE / 4u) + 1u); }
        if (out[16u + 2u * i] != lo || out[17u + 2u * i] != hi) copy_bad++;
    }
    int read_ok = out[0] == sum && out[1] == pages * 64u && !copy_bad;
    ph_log(o, "check %d: GPU read: sum 0x%08x (CPU 0x%08x), threads %u of %u, page words wrong %u of %u -> %s", run, out[0],
           sum, out[1], pages * 64u, copy_bad, pages, read_ok ? "OK" : "FAIL");
    for (uint32_t i = 0; i < ndw_pool; i++)
        if (dv[i] != (PH_C_NEW ^ i)) { if (!wbad) first_bad = i; wbad++; }
    ph_log(o, "check %d: GPU write: %u of %u dwords wrong (first at dword %u) -> %s; CPU verify %llu us", run, wbad, ndw_pool,
           first_bad, wbad ? "FAIL" : "OK", (unsigned long long)(o->now_us() - t1));
    rc = o->own_free(own, PH_C_OWN);
    if (rc) ph_log(o, "check %d: own block free -> 0x%08x", run, (unsigned)rc);
    return !read_ok ? 1 : (wbad ? 2 : 0);
}
static const char *ph_d_gpu_name(int g)
{
    return g == 1 ? "GPU-READ-FAIL" : g == 2 ? "GPU-WRITE-FAIL" : g == 3 ? "GPU-STUCK" : g == 4 ? "NO-SAFE-MOMENT" : "NO-OWN-MEM";
}

// Release on a failure before the hold (the game runs on): views, fd, done marker (the creator then frees at once).
static void ph_d_release(const PhOps *o, const char *res, const char *stop)
{
    PhD *d = &g_ph_d;
    int rc, left = 0;
    if (d->vg) { rc = o->unmap(d->vg, d->size); ph_log(o, "munmap(0x33 view) -> 0x%08x", (unsigned)rc); if (rc) left = 1; else d->vg = 0; }
    if (d->va) { rc = o->unmap(d->va, d->size); ph_log(o, "munmap(0x03 view) -> 0x%08x", (unsigned)rc); if (rc) left = 1; else d->va = 0; }
    if (!left && d->fd >= 0) { rc = o->close_fd(d->fd); ph_log(o, "close(fd %d) -> 0x%08x", d->fd, (unsigned)rc); d->fd = -1; }
    o->write_text(PH_D_DIR "/physhm-d.done", "stopped\n");
    ph_log(o, "RESULT %s at %s%s", res, stop, left ? " (a view is left mapped: fd kept until the game exits)" : "");
    d->st = 4;
}

// The game heartbeat for the creator (mode keep): "beat N" grows by one per write.
static void ph_d_beat(const PhOps *o, uint64_t now)
{
    PhD *d = &g_ph_d;
    char t[80];
    d->t_beat = now;
    ph_fmt(t, sizeof(t), "vcfg-phd-alive 1\npid %d\nbeat %u\n", o->pid(), ++d->beat);
    o->write_text(PH_D_DIR "/physhm-d.alive", t);
}

// Open, check, map, attach, GPU check 1. Success -> holding (st 3).
static void ph_d_open(const PhOps *o, uint32_t flips, uint64_t size)
{
    PhD *d = &g_ph_d;
    const uint32_t pages = (uint32_t)(size / PH_PAGE), mb = (uint32_t)(size >> 20);
    d->size = size;
    ph_log(o, "START stage D title %s frame %u: open %s (629 O_RDWR, mode 0, type 3), creator size 0x%llx (%u MB), mode %s",
           g_ph_title, flips, PH_D_NAME, (unsigned long long)size, mb, d->early ? "early" : "keep");
    ph_point_d(o, 0);
    d->f0 = g_ph_res.flex[0];
    d->d0 = g_ph_res.dm[0];
    static uint8_t used[PH_FD_SCAN];
    for (int i = 0; i < PH_FD_SCAN; i++) used[i] = (uint8_t)(o->fd_used(i) != 0);
    int err = 0;
    long fdl = o->sys_open(PH_D_NAME, 0x2, 0, 3, &err);
    ph_log(o, "physhm_open (syscall 629) %s O_RDWR 0 3 -> %ld errno %d", PH_D_NAME, fdl, err);
    if (fdl < 0) {
        o->write_text(PH_D_DIR "/physhm-d.done", "open refused\n");
        ph_log(o, "RESULT D-OPEN-REFUSED errno %d", err);
        d->st = 4;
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
            o->write_text(PH_D_DIR "/physhm-d.done", "not the creator's object\n");
            ph_log(o, "RESULT NOT-PHYSHM-FD (fd %d is not the creator's %u MB pool: not touched, not closed)", fd, mb);
            d->st = 4;
            return;
        }
    }
    d->fd = fd;
    {
        long ur = o->sys_unlink(PH_D_NAME, &err);
        ph_log(o, "physhm_unlink (syscall 630) %s right after open -> %ld errno %d", PH_D_NAME, ur, err);
    }
    ph_point_d(o, 1);
    int rc = o->map(size, PH_PROT_CPU, PH_MAP_SHARED, fd, &d->va);
    ph_log(o, "mmap 0x03 -> 0x%08x va %p", (unsigned)rc, d->va);
    if (rc || !d->va) { d->va = 0; ph_d_release(o, "D-STOPPED", "mmap 0x03"); return; }
    ph_point_d(o, 2);
    {
        volatile uint64_t *w = (volatile uint64_t *)d->va;
        unsigned bad = 0;
        o->cache_flush(d->va, size);
        for (unsigned i = 0; i < pages; i++)
            if (w[i * (PH_PAGE / 8u)] != (PH_D_PAT ^ i)) bad++;
        ph_log(o, "creator pattern: %u pages, %u wrong", pages, bad);
        ph_point_d(o, 3);
        if (bad) { g_ph_res.mismatch = 1; ph_d_release(o, "D-NOT-SAME-OBJECT", "pattern"); return; }
    }
    rc = o->map(size, PH_PROT_GPU, PH_MAP_SHARED, fd, &d->vg);
    ph_log(o, "mmap 0x33 -> 0x%08x va %p", (unsigned)rc, d->vg);
    if (rc || !d->vg) { d->vg = 0; ph_d_release(o, "D-GPU-PROT-REFUSED", "mmap 0x33"); return; }
    ph_point_d(o, 4);
    ph_vq(o, d->vg, "gpu");
    {
        uint64_t g = (uint64_t)(uintptr_t)d->vg;
        if ((g & 0xFFu) || ((g + size - 1u) >> 48)) { ph_d_release(o, "D-GPU-VA-BAD", "GPU VA"); return; }
    }
    {   // only now: the game holds its fd and both mappings; in mode early the creator leaves on this marker
        char t[64];
        ph_fmt(t, sizeof(t), "attached\npid %d\n", o->pid());
        o->write_text(PH_D_DIR "/physhm-d.attached", t);
    }
    ph_point_d(o, 5);
    d->open_f = d->open_d = 0;
    for (int k = 1; k <= 5; k++) {   // the open window: the largest drop at any step of open / map / touch / map
        if (g_ph_res.flex[k] < 0 || g_ph_res.dm[k] < 0 || d->f0 < 0 || d->d0 < 0) { d->qbad = 1; continue; }
        if (d->f0 - g_ph_res.flex[k] > d->open_f) d->open_f = d->f0 - g_ph_res.flex[k];
        if (d->d0 - g_ph_res.dm[k] > d->open_d) d->open_d = d->d0 - g_ph_res.dm[k];
    }
    d->there_f = g_ph_res.flex[5]; d->there_d = g_ph_res.dm[5]; d->there_ok = d->there_f >= 0 && d->there_d >= 0;
    uint64_t now = o->now_us();
    d->t_hold = d->t_beat = d->t_sample = d->t_check1 = now;
    d->beat = 0;
    d->worst_f = d->worst_d = 0;
    ph_d_beat(o, now);   // the first beat before check 1 (it may hold the io thread a few seconds)
    uint32_t pb = 0;
    int g = ph_d_gpu(o, 1, &pb);
    if (g == 3) {
        d->gpu_stuck = 1;
        ph_log(o, "RESULT D-GPU-STUCK at check 1 (pool, views and the own block held for the session; no check 2)");
    } else if (g) {
        char res[32];
        ph_fmt(res, sizeof(res), "D-%s", ph_d_gpu_name(g));
        ph_d_release(o, res, "check 1");
        return;
    } else {
        ph_log(o, "check 1 OK: the GPU read and wrote all %u MB; holding the pool (check 2 in ~%u s)", mb,
               (unsigned)(PH_D_CHECK2_US / 1000000u));
    }
    d->t_check1 = o->now_us();
    d->st = 3;
}

static int ph_d_cls(int64_t drop, uint64_t size)
{
    int64_t pays = (int64_t)(size / 2u) > PH_FULL ? (int64_t)(size / 2u) : PH_FULL;
    return drop >= pays ? 2 : (drop <= PH_ZERO && drop >= -PH_ZERO ? 0 : 1);
}

static void ph_d_verdict(const PhOps *o, int g, uint32_t pb)
{
    PhD *d = &g_ph_d;
    const char *mode = d->early ? "EARLY" : "KEEP";
    uint32_t mb = (uint32_t)(d->size >> 20);
    int cf = ph_d_cls(d->open_f, d->size), cd = ph_d_cls(d->open_d, d->size);
    if (d->early && d->creator_left && d->left_ok) {   // the second short window: the heartbeat in which the creator left
        int lf = ph_d_cls(d->left_f, d->size), ld = ph_d_cls(d->left_d, d->size);
        if (lf > cf) cf = lf;
        if (ld > cd) cd = ld;
    }
    ph_log(o, "VERDICT D charge (short windows only): at open + map game flex -%lld KB, game dm -%lld KB; at the creator's "
              "leaving flex -%lld KB, dm -%lld KB%s%s; creator %s", (long long)d->open_f / 1024, (long long)d->open_d / 1024,
           (long long)d->left_f / 1024, (long long)d->left_d / 1024, d->left_ok ? "" : " (no such window)",
           d->qbad ? ", a query failed" : "", d->creator_left ? "left" : "still there");
    ph_log(o, "INFO long session: game flex -%lld KB, game dm -%lld KB at most while holding vs before open (information "
              "only: the game's own allocations are in it, not a charge verdict)", (long long)d->worst_f / 1024,
           (long long)d->worst_d / 1024);
    if (d->early && !d->creator_left)
        ph_log(o, "RESULT D-EARLY-CREATOR-STAYED %u (the creator did not leave: no early measurement)", mb);
    else if (pb)
        ph_log(o, "RESULT D-%s-LOST %u (the pool lost check 1's data: %u dwords changed%s)", mode, mb, pb,
               d->early ? " after the creator left" : "");
    else if (g == 1 || g == 2)
        ph_log(o, "RESULT D-%s-LOST %u (check 2 %s)", mode, mb, ph_d_gpu_name(g));
    else if (g)
        ph_log(o, "RESULT D-%s-%s %u (check 2 could not run on the GPU; data kept)", mode, ph_d_gpu_name(g), mb);
    else if (cf == 2 || cd == 2)
        ph_log(o, "RESULT D-%s-GAME-PAYS %u (the pool is valid, but the game paid for it)", mode, mb);
    else if (d->qbad || cf == 1 || cd == 1)
        ph_log(o, "RESULT D-%s-UNCLEAR %u (valid; the game's flex/DM moved or a query failed)", mode, mb);
    else
        ph_log(o, "RESULT D-%s-OK-NOT-GAME %u (valid for GPU read/write after %s, not in the game's flex/DM)", mode, mb,
               d->early ? "the creator left" : "60 s of holding");
}

// Holding: heartbeat, creator-left watch, samples, check 2. Nothing here frees the pool: the game exit does.
static void ph_d_hold(const PhOps *o, uint64_t now)
{
    PhD *d = &g_ph_d;
    if (now - d->t_beat >= PH_D_BEAT_US) {
        ph_d_beat(o, now);
        if (!d->creator_left) {
            char rb[32];
            int n = o->read_text(PH_D_DIR "/physhm-d.ready", rb, (int)sizeof(rb));
            int64_t f = o->flex_av(), m = o->dm_av();   // every beat while the creator is there: the window of its leaving
            if (n >= 10 && rb[0] == 'v') {
                d->there_f = f; d->there_d = m; d->there_ok = f >= 0 && m >= 0;
            } else {
                d->creator_left = 1;
                d->t_left = now;
                if (d->there_ok && f >= 0 && m >= 0) { d->left_f = d->there_f - f; d->left_d = d->there_d - m; d->left_ok = 1; }
                ph_log(o, "creator left (ready file gone) %llu ms after attach: flex_av 0x%llx (%+lld KB vs before open) "
                          "dm_free 0x%llx (%+lld KB)", (unsigned long long)((now - d->t_hold) / 1000u), (long long)f,
                       (long long)(f - d->f0) / 1024, (long long)m, (long long)(m - d->d0) / 1024);
                if (!d->early) ph_log(o, "WARNING: mode keep, but the creator released while the game runs");
            }
        }
    }
    if (now - d->t_sample >= PH_D_SAMPLE_US) {
        d->t_sample = now;
        int64_t f = o->flex_av(), m = o->dm_av();
        if (f < 0 || m < 0) d->qbad = 1;
        else {
            if (d->f0 - f > d->worst_f) d->worst_f = d->f0 - f;
            if (d->d0 - m > d->worst_d) d->worst_d = d->d0 - m;
        }
        ph_log(o, "D SAMPLE +%llu s: flex_av 0x%llx (%+lld KB vs before open) dm_free 0x%llx (%+lld KB) creator %s beat %u",
               (unsigned long long)((now - d->t_hold) / 1000000u), (long long)f, (long long)(f - d->f0) / 1024,
               (long long)m, (long long)(m - d->d0) / 1024, d->creator_left ? "left" : "there", d->beat);
        if (!d->late && f >= 0 && m >= 0 &&
            (ph_d_cls(d->f0 - f, d->size) == 2 || ph_d_cls(d->d0 - m, d->size) == 2)) {
            d->late = 1;   // once; not a RESULT: the false D-KEEP-GAME-PAYS / D-LATE-GAME-PAYS of the first D runs
            ph_log(o, "INFO long-session drift: the game's flex/DM is now lower than before open by half the %u MB pool or "
                      "more (information only: the game's own allocations, e.g. a level load, are not told apart; the "
                      "charge verdict uses the open + map window)", (uint32_t)(d->size >> 20));
        }
    }
    if (!d->checked2 && !d->gpu_stuck && now - d->t_check1 >= PH_D_CHECK2_US) {
        d->checked2 = 1;
        ph_d_beat(o, now);   // a fresh heartbeat first: check 2 may hold the io thread a few seconds (CPU passes, moment, label)
        uint32_t pb = 0;
        int g = ph_d_gpu(o, 2, &pb);
        if (g == 3) d->gpu_stuck = 1;
        ph_d_verdict(o, g, pb);
    }
}

static void ph_tick_d(const PhOps *o, uint32_t flips)
{
    PhD *d = &g_ph_d;
    if (d->st == 4 || flips < PH_FRAME) return;
    uint64_t now = o->now_us();
    if (d->st == 0) {
        d->f_start = d->next_poll = flips;
        d->st = 2;
        if (d->autostart) {
            d->peer_beat = ph_d_cbeat(o);
            if (d->peer_beat >= 0) {
                ph_log(o, "autostart: physhm-d.cbeat beat %lld, watching it for %llu ms before any send", (long long)d->peer_beat,
                       (unsigned long long)(PH_D_PEER_US / 1000u));
                d->t_peer = now;
                d->st = 1;
                return;
            }
            ph_d_autostart(o);
        }
    }
    if (d->st == 1) {
        if (now - d->t_peer < PH_D_PEER_US) return;
        int64_t b = ph_d_cbeat(o);
        if (b >= 0 && b != d->peer_beat)
            ph_log(o, "autostart: a creator is alive (cbeat %lld -> %lld): not sent", (long long)d->peer_beat, (long long)b);
        else {
            ph_log(o, "autostart: physhm-d.cbeat is stale (%lld -> %lld)", (long long)d->peer_beat, (long long)b);
            ph_d_autostart(o);
        }
        d->st = 2;
        d->next_poll = flips;
    }
    if (d->st == 2) {
        if (flips < d->next_poll) return;
        d->next_poll = flips + 30u;
        char rb[160];
        int n = o->read_text(PH_D_DIR "/physhm-d.ready", rb, (int)sizeof(rb));
        static const char head[] = "vcfg-phd 1\n";
        int ready = n >= 11;
        for (int i = 0; ready && i < 11; i++) ready = rb[i] == head[i];
        if (!ready) {
            if (flips >= d->f_start + PH_C_WAIT) {
                d->st = 4;
                ph_log(o, "RESULT D-NO-CREATOR (no ready file from the creator by frame %u; nothing was taken)", flips);
            }
            return;
        }
        if (n >= (int)sizeof(rb)) n = (int)sizeof(rb) - 1;
        rb[n] = 0;
        uint64_t size = ph_c_ready_size(rb);
        if (!size) {
            d->st = 4;
            o->write_text(PH_D_DIR "/physhm-d.done", "bad ready file\n");
            ph_log(o, "RESULT D-BAD-READY (the ready file names no size of 4/8/16/24/32 MB; nothing was taken)");
            return;
        }
        d->early = 0;
        for (int i = 0; rb[i]; i++)
            if ((i == 0 || rb[i - 1] == '\n') && rb[i] == 'm' && rb[i + 1] == 'o' && rb[i + 2] == 'd' && rb[i + 3] == 'e' &&
                rb[i + 4] == ' ' && rb[i + 5] == 'e' && rb[i + 6] == 'a' && rb[i + 7] == 'r' && rb[i + 8] == 'l' && rb[i + 9] == 'y')
                d->early = 1;
        ph_d_open(o, flips, size);
        return;
    }
    if (d->st == 3) ph_d_hold(o, now);
}

static void ph_tick(const PhOps *o, uint32_t flips)
{
    if (g_ph_on && g_ph_stage_d) { ph_tick_d(o, flips); return; }
    if (!g_ph_on || g_ph_res.ran || flips < PH_FRAME) return;
    if (g_ph_stage_c) {
        if (flips < g_ph_b_next) return;
        g_ph_b_next = flips + 30u;   // about once a second
        char rb[128];
        int n = o->read_text(PH_B_DIR "/physhm-c.ready", rb, (int)sizeof(rb));
        static const char head[] = "vcfg-phc 1\n";
        int ready = n >= 11;
        for (int i = 0; ready && i < 11; i++) ready = rb[i] == head[i];
        if (!ready) {
            if (flips >= PH_FRAME + PH_C_WAIT) {
                g_ph_res.ran = 1;
                ph_log(o, "RESULT C-NO-CREATOR (no ready file from the creator by frame %u; nothing was taken)", flips);
            }
            return;
        }
        if (n >= (int)sizeof(rb)) n = (int)sizeof(rb) - 1;
        rb[n] = 0;
        g_ph_res.ran = 1;
        uint64_t size = ph_c_ready_size(rb);
        if (!size) {
            o->write_text(PH_B_DIR "/physhm-c.done", "bad ready file\n");
            ph_log(o, "RESULT C-BAD-READY (the ready file names no size of 4/8/16/24/32 MB; nothing was taken)");
            return;
        }
        ph_run_c(o, flips, size);
        return;
    }
    if (g_ph_stage_b) {
        if (flips < g_ph_b_next) return;
        g_ph_b_next = flips + 30u;   // about once a second
        char rb[64];
        int n = o->read_text(PH_B_DIR "/physhm-b.ready", rb, (int)sizeof(rb));
        int ready = n >= 10 && rb[0] == 'v' && rb[1] == 'c' && rb[2] == 'f' && rb[3] == 'g' && rb[4] == '-' &&
                    rb[5] == 'p' && rb[6] == 'h' && rb[7] == 'b' && rb[8] == ' ' && rb[9] == '1';
        if (!ready) {
            if (flips >= PH_FRAME + PH_B_WAIT) {
                g_ph_res.ran = 1;
                ph_log(o, "RESULT B-NO-CREATOR (no ready file from the creator by frame %u; nothing was taken)", flips);
            }
            return;
        }
        g_ph_res.ran = 1;
        ph_run_b(o, flips);
        return;
    }
    g_ph_res.ran = 1;
    ph_run(o, flips);
}
/* end physhm core */

// ---- PS4 side ----
#define PH_CALL(x) do { if (g_ph_on) { x; } } while (0)

// Raw FreeBSD amd64 syscall: rax = number, args rdi rsi rdx r10; carry set -> rax = errno.
static long ph_syscall_raw(long n, long a1, long a2, long a3, long a4, int *err)
{
    long rax = n, rdi = a1, rsi = a2, rdx = a3;
    register long r10 __asm__("r10") = a4;
    unsigned char cf = 0;
    __asm__ __volatile__("syscall\n\tsetc %1"
                         : "+a"(rax), "=q"(cf), "+D"(rdi), "+S"(rsi), "+d"(rdx), "+r"(r10)
                         :
                         : "rcx", "r8", "r9", "r11", "memory", "cc");
    if (cf) { *err = (int)rax; return -1; }
    *err = 0;
    return rax;
}

// Stage D (D3) only: six arguments (sendto needs r8/r9). SIGSYS and SIGPIPE ignored around the call: an unknown
// syscall gives ENOSYS, a write to a closed socket gives EPIPE; neither raises a signal the crash handler would take.
static long ph_syscall6(long n, long a1, long a2, long a3, long a4, long a5, long a6, int *err)
{
    OrbisSigaction ign, old_sys, old_pipe;
    memset(&ign, 0, sizeof(ign));
    memset(&old_sys, 0, sizeof(old_sys));
    memset(&old_pipe, 0, sizeof(old_pipe));
    ign.sa_handler = (void (*)(int, void *, void *))(uintptr_t)1;   // SIG_IGN
    int s1 = sigaction(12 /*SIGSYS*/, &ign, &old_sys) == 0;
    int s2 = sigaction(13 /*SIGPIPE*/, &ign, &old_pipe) == 0;
    long rax = n, rdi = a1, rsi = a2, rdx = a3;
    register long r10 __asm__("r10") = a4;
    register long r8 __asm__("r8") = a5;
    register long r9 __asm__("r9") = a6;
    unsigned char cf = 0;
    __asm__ __volatile__("syscall\n\tsetc %1"
                         : "+a"(rax), "=q"(cf), "+D"(rdi), "+S"(rsi), "+d"(rdx), "+r"(r10), "+r"(r8), "+r"(r9)
                         :
                         : "rcx", "r11", "memory", "cc");
    if (s2) sigaction(13, &old_pipe, NULL);
    if (s1) sigaction(12, &old_sys, NULL);
    if (cf) { *err = (int)rax; return -1; }
    *err = 0;
    return rax;
}

// SIGSYS ignored around the call: a syscall the kernel does not have then returns ENOSYS instead of raising SIGSYS
// (the plugin's crash handler would end the game). The previous action (crash handler) is put back right after.
static long ph_syscall(long n, long a1, long a2, long a3, long a4, int *err)
{
    OrbisSigaction ign, old;
    memset(&ign, 0, sizeof(ign));
    memset(&old, 0, sizeof(old));
    ign.sa_handler = (void (*)(int, void *, void *))(uintptr_t)1;   // SIG_IGN
    int saved = sigaction(12 /*SIGSYS*/, &ign, &old) == 0;
    long r = ph_syscall_raw(n, a1, a2, a3, a4, err);
    if (saved) sigaction(12, &old, NULL);
    return r;
}

static int ph_ps4_read_flag(char *body, int n)
{
    int fd = sceKernelOpen(LOG_DIR "/physhm_probe", 0, 0);
    if (fd < 0) return -1;
    int got = (int)sceKernelRead(fd, body, (size_t)(n - 1));
    sceKernelClose(fd);
    return got;
}
static long ph_ps4_open(const char *name, long flags, long mode, long arg4, int *err)
{
    return ph_syscall(629, (long)(uintptr_t)name, flags, mode, arg4, err);
}
static long ph_ps4_unlink(const char *name, int *err) { return ph_syscall(630, (long)(uintptr_t)name, 0, 0, 0, err); }
static int ph_ps4_ftrunc(int fd, uint64_t size) { return sceKernelFtruncate(fd, (off_t)size); }
static int ph_ps4_map(uint64_t len, int prot, int flags, int fd, void **va)
{
    return sceKernelMmap(NULL, (size_t)len, prot, flags, fd, 0, va);
}
static int ph_ps4_unmap(void *va, uint64_t len) { return sceKernelMunmap(va, (size_t)len); }
static int ph_ps4_close(int fd) { return sceKernelClose(fd); }
// 1 = an open fd has this number (fstat answers), 0 = EBADF (0x80020009), anything else counted as in use.
static int ph_ps4_read_text(const char *path, char *buf, int n)
{
    int fd = sceKernelOpen(path, 0, 0);
    if (fd < 0) return -1;
    int got = (int)sceKernelRead(fd, buf, (size_t)(n - 1));
    sceKernelClose(fd);
    if (got >= 0) buf[got] = 0;
    return got;
}
static int ph_ps4_write_text(const char *path, const char *text)
{
    int fd = sceKernelOpen(path, 0x601, 0666);
    if (fd < 0) return fd;
    sceKernelWrite(fd, text, strlen(text));
    sceKernelClose(fd);
    return 0;
}
static int ph_ps4_fd_used(int fd)
{
    union { OrbisKernelStat st; uint8_t raw[512]; } u;
    memset(&u, 0, sizeof(u));
    int rc = sceKernelFstat(fd, &u.st);
    return rc == (int)0x80020009 ? 0 : 1;
}
static int ph_ps4_fstat(int fd, int64_t *size, int *mode)
{
    union { OrbisKernelStat st; uint8_t raw[512]; } u;   // room to spare if the kernel struct is larger
    memset(&u, 0, sizeof(u));
    int rc = sceKernelFstat(fd, &u.st);
    *size = rc == 0 ? (int64_t)u.st.st_size : -1;
    *mode = rc == 0 ? (int)u.st.st_mode : 0;
    return rc;
}
static int64_t ph_ps4_flex(void)
{
    size_t v = mp_flex_av();
    return v == (size_t)-1 ? -1 : (int64_t)v;
}
// DirectMemory not allocated = pool size - sum of the chunks the DirectMemoryQuery walk returns (a 2 MB charge shows
// even when it comes from a hole that is not the largest one).
static int64_t ph_ps4_dm(void)
{
    uint64_t dm = sceKernelGetDirectMemorySize(), pos = 0, used = 0;
    for (int n = 0; n < 8192 && pos < dm; n++) {
        MpDmq q;
        memset(&q, 0, sizeof(q));
        if (sceKernelDirectMemoryQuery((off_t)pos, 1, &q, sizeof(q)) != 0) return (int64_t)(dm - used);
        if (q.end <= pos || q.start >= q.end || q.end > dm || q.start < pos) return -1;
        used += q.end - q.start;
        pos = q.end;
    }
    return (int64_t)(dm - used);
}
static int ph_ps4_vquery(const void *va, PhVq *q)
{
    OrbisKernelVirtualQueryInfo vq;
    memset(&vq, 0, sizeof(vq));
    int rc = mp_vquery_raw(va, &vq);
    if (rc == 0) {
        q->start = (uint64_t)(uintptr_t)vq.unk01;
        q->end = (uint64_t)(uintptr_t)vq.unk02;
        q->prot = vq.unk04;
        q->type = vq.unk05;
        q->flex = vq.isFlexibleMemory;
        q->direct = vq.isDirectMemory;
        q->committed = vq.isCommitted;
    }
    return rc;
}
static int ph_ps4_pid(void)
{
    int err = 0;
    long p = ph_syscall_raw(20 /*getpid*/, 0, 0, 0, 0, &err);
    return p < 0 ? 0 : (int)p;
}
#define PH_LINES_MAX 300u
static uint32_t g_ph_lines = 0;
static void ph_ps4_log(const char *msg)
{
    if (g_in_crash || g_ph_lines >= (g_ph_stage_d ? PH_D_LINES : PH_LINES_MAX)) return;
    char line[400], path[64];
    uint64_t us = sceKernelGetProcessTime();
    int n = snprintf(line, sizeof(line), "%5llu.%03llu f:%u %s\n", (unsigned long long)(us / 1000000ull),
                     (unsigned long long)(us / 1000ull % 1000ull), g_flips, msg);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(line)) n = (int)sizeof(line) - 1;
    snprintf(path, sizeof(path), LOG_DIR "/physhm-%s.txt", g_title_id);
    int fd = sceKernelOpen(path, g_ph_lines == 0 ? 0x601 : 0x209, 0666);   // first line truncates, then append
    g_ph_lines++;
    if (fd < 0) return;
    sceKernelWrite(fd, line, (size_t)n);
    sceKernelClose(fd);
}

// Stage C. Own block: FlexibleMemory prot 0x33 like alloc_flex_gpu (g_own_alloc marks it as the plugin's own).
static int ph_ps4_own_alloc(uint64_t len, void **va)
{
    *va = NULL;
    __atomic_add_fetch(&g_own_alloc, 1, __ATOMIC_ACQ_REL);   // io thread: atomic, the game's threads read it (review C4)
    int rc = sceKernelMapFlexibleMemory(va, (size_t)len, 0x33 /*PROT_CPU_RW | PROT_GPU_RW*/, 0);
    __atomic_sub_fetch(&g_own_alloc, 1, __ATOMIC_ACQ_REL);
    return rc;
}
static int ph_ps4_own_free(void *va, uint64_t len) { return sceKernelMunmap(va, (size_t)len); }
static void ph_ps4_cache_flush(const volatile void *va, uint64_t len)
{
    __asm__ volatile("mfence" ::: "memory");
    for (uint64_t a = (uint64_t)(uintptr_t)va & ~63ull, e = (uint64_t)(uintptr_t)va + len; a < e; a += 64u)
        __asm__ volatile("clflush (%0)" : : "r"((const void *)(uintptr_t)a) : "memory");
    __asm__ volatile("mfence" ::: "memory");
}
static uint64_t ph_ps4_now_us(void) { return sceKernelGetProcessTime(); }
// The plugin's own submit path (main.c): the original sceGnmSubmitCommandBuffers, one DCB, no CCB, on the game's
// graphics ring, as the decoupled-flip frame generation submits its compute DCB. Defined after this header.
static int32_t vout_submit_dcb(uint32_t *mine, uint32_t n_dwords);
// The moment of the submit: ph_c_moment (core, review C2b) on g_flips; the frame path is not touched.
static uint32_t ph_ps4_flips(void) { return __atomic_load_n(&g_flips, __ATOMIC_ACQUIRE); }
// Review C2c: any thread inside a submit hook (main.c g_in_submit_tid[], read atomically; our own thread is never in one
// here, vout_submit_dcb comes after the wait).
static int ph_ps4_in_hook(void)
{
    for (int i = 0; i < VCFG_TLS_SLOTS; i++)
        if (__atomic_load_n(&g_in_submit_tid[i], __ATOMIC_ACQUIRE) != 0) return 1;
    return 0;
}
static void ph_ps4_nap(uint32_t us) { sceKernelUsleep(us); }
static int ph_ps4_gpu_run(uint32_t *dcb, uint32_t ndw, volatile uint32_t *label, uint32_t seq, uint32_t timeout_ms)
{
    char m[300];
    PhMoment mo = ph_c_moment(ph_ps4_flips, ph_ps4_in_hook, ph_ps4_now_us, ph_ps4_nap);
    int32_t rc = 0;
    if (!mo.no_safe) {
        __asm__ volatile("mfence" ::: "memory");
        rc = vout_submit_dcb(dcb, ndw);
    }
    snprintf(m, sizeof(m), "submit moment: %s; g_flips %u -> %u, last change at +%llu us, %u change(s) in a quiet time, "
             "%u poll(s) saw a thread in a submit hook, %s at +%llu us (quiet %u us, limits %u / %u us), rc 0x%08x",
             mo.quiet ? "QUIET after a flip, no thread in a submit hook"
                      : (mo.no_safe ? "NO SAFE MOMENT (a thread was in a submit hook after every flip)"
                                    : (!mo.seen ? "LIMIT, NO flip" : "LIMIT, flips kept coming")),
             mo.f_from, mo.f_flip, (unsigned long long)mo.t_flip, mo.again, mo.busy_seen,
             mo.no_safe ? "NOT submitted, gave up" : "submit", (unsigned long long)mo.t_end, PH_C_QUIET_US,
             PH_C_FLIP_WAIT_US, PH_C_BUSY_WAIT_US, (unsigned)rc);
    ph_ps4_log(m);
    if (mo.no_safe) return 2;
    if (rc != 0) return (rc == 1 || rc == 2) ? -1 : (int)rc;
    uint64_t t0 = sceKernelGetProcessTime(), dl = t0 + (uint64_t)timeout_ms * 1000u;
    while (*label != seq && sceKernelGetProcessTime() < dl) sceKernelUsleep(500);
    if (*label != seq) return 1;
    snprintf(m, sizeof(m), "GPU label seen after %llu us", (unsigned long long)(sceKernelGetProcessTime() - t0));
    ph_ps4_log(m);
    return 0;
}

// Stage D (D3): the whole file, read in a loop.
static int ph_ps4_read_bin(const char *path, uint8_t *buf, int n)
{
    int fd = sceKernelOpen(path, 0, 0);
    if (fd < 0) return -1;
    int got = 0;
    while (got < n) {
        int r = (int)sceKernelRead(fd, buf + got, (size_t)(n - got));
        if (r <= 0) break;
        got += r;
    }
    sceKernelClose(fd);
    return got;
}
// Stage D (D3): a plain TCP send to 127.0.0.1:port from the io thread, raw BSD syscalls (socket 97, fcntl 92,
// connect 98, poll 209, getsockopt 118, setsockopt 105, sendto 133, shutdown 134, close 6) through ph_syscall6: no new
// library import in the prx (a missing NID would stop the whole plugin from loading in every game), every refusal is an
// errno in the log. Connect is non-blocking with a 2 s poll, sends have a 3 s timeout, MSG_NOSIGNAL; never a signal.
static int ph_ps4_send_local(uint16_t port, const uint8_t *buf, int n, char *why, int whyn)
{
    int err = 0, rc = 0;
    long s = ph_syscall6(97, 2 /*AF_INET*/, 1 /*SOCK_STREAM*/, 0, 0, 0, 0, &err);
    if (s < 0) { snprintf(why, (size_t)whyn, "socket (97) errno %d", err); return -1; }
    struct { uint8_t len, family; uint8_t port[2]; uint8_t addr[4]; uint8_t zero[8]; } sa;
    memset(&sa, 0, sizeof(sa));
    sa.len = 16; sa.family = 2;
    sa.port[0] = (uint8_t)(port >> 8); sa.port[1] = (uint8_t)port;
    sa.addr[0] = 127; sa.addr[3] = 1;
    struct { int64_t sec, usec; } tv = { 3, 0 };
    int one = 1;
    ph_syscall6(105, s, 0xffff /*SOL_SOCKET*/, 0x1005 /*SO_SNDTIMEO*/, (long)(uintptr_t)&tv, (long)sizeof(tv), 0, &err);
    ph_syscall6(105, s, 0xffff, 0x0800 /*SO_NOSIGPIPE*/, (long)(uintptr_t)&one, (long)sizeof(one), 0, &err);
    long fl = ph_syscall6(92, s, 3 /*F_GETFL*/, 0, 0, 0, 0, &err);
    if (fl >= 0) ph_syscall6(92, s, 4 /*F_SETFL*/, fl | 4 /*O_NONBLOCK*/, 0, 0, 0, &err);
    long r = ph_syscall6(98, s, (long)(uintptr_t)&sa, 16, 0, 0, 0, &err);
    if (r < 0 && err == 36 /*EINPROGRESS*/) {
        struct { int fd; short events, revents; } pfd = { (int)s, 4 /*POLLOUT*/, 0 };
        long pr = ph_syscall6(209, (long)(uintptr_t)&pfd, 1, 2000, 0, 0, 0, &err);
        int soerr = 0, slen = (int)sizeof(soerr);
        if (pr <= 0) { snprintf(why, (size_t)whyn, "connect (98) poll %ld errno %d", pr, err); rc = -2; }
        else if (ph_syscall6(118, s, 0xffff, 0x1007 /*SO_ERROR*/, (long)(uintptr_t)&soerr, (long)(uintptr_t)&slen, 0, &err) < 0 || soerr) {
            snprintf(why, (size_t)whyn, "connect (98) SO_ERROR %d errno %d", soerr, err); rc = -2;
        }
    } else if (r < 0) { snprintf(why, (size_t)whyn, "connect (98) errno %d", err); rc = -2; }
    if (!rc && fl >= 0) ph_syscall6(92, s, 4, fl, 0, 0, 0, &err);
    for (int off = 0; !rc && off < n;) {
        long w = ph_syscall6(133, s, (long)(uintptr_t)(buf + off), n - off, 0x20000 /*MSG_NOSIGNAL*/, 0, 0, &err);
        if (w <= 0) { snprintf(why, (size_t)whyn, "sendto (133) at byte %d errno %d", off, err); rc = -3; }
        else off += (int)w;
    }
    if (!rc) ph_syscall6(134, s, 1 /*SHUT_WR*/, 0, 0, 0, 0, &err);
    ph_syscall6(6, s, 0, 0, 0, 0, 0, &err);
    if (!rc) snprintf(why, (size_t)whyn, "sent");
    return rc;
}

static const PhOps g_ph_ops = { ph_ps4_read_flag, ph_ps4_open, ph_ps4_unlink, ph_ps4_ftrunc, ph_ps4_map, ph_ps4_unmap,
                                ph_ps4_close, ph_ps4_flex, ph_ps4_dm, ph_ps4_vquery, ph_ps4_pid, ph_ps4_log,
                                ph_ps4_fstat, ph_ps4_fd_used, ph_ps4_read_text, ph_ps4_write_text,
                                ph_ps4_own_alloc, ph_ps4_own_free, ph_ps4_cache_flush, ph_ps4_gpu_run, ph_ps4_now_us,
                                ph_ps4_read_bin, ph_ps4_send_local };

// debug_hooks_install(), after mp_install(): reads the flag file only.
static void ph_install(void) { ph_init(&g_ph_ops, g_title_id); }
// io thread loop (main.c io_thread), through PH_CALL.
static void ph_io_tick(void) { ph_tick(&g_ph_ops, g_flips); }
