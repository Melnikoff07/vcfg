// evpack.h - the open-beta "evidence pack": once per title and build, a small file set that lets an engineer check
// OFFLINE every per-title decision of the plugin (vector candidate / decode / give-up, depth pick, TAA pass, camera,
// LOCK) from data, not from format numbers. Files (all in /data/bb_probe, private: they hold game addresses):
//   evpack-<CUSA>-<ver>-a.bin  part A, early, crash-safe: written as soon as gameplay is seen (depthfix signal: the
//                              proven depth target / game-size scans), flushed after every record:
//                              decision snapshot (TEXT), N consecutive PM4 rounds (the profile v2 writer, a second
//                              instance: evpack_rounds.c, cross-round dedupe of unchanged chunks), one preview PAIR
//                              (gvpairs.h: 2 consecutive frames on the 160 x 90 grid: shown colour, chosen + other depth,
//                              every velocity candidate incl. 32_32 (bf16), TAA velocity / history) and the camera
//                              constant buffers of those two frames with their addresses (gvcam.h, when cam_cb runs).
//   evpack-<CUSA>-<ver>-b.bin  part B, at the outcome: when the search LOCKs (vectors / camera confirmed) or the vector
//                              search gives up (NONE / GIVE_UP), or 10 min of gameplay without either: snapshot + one
//                              preview pair of the decided targets (no motion hunt) + camera buffers.
//   evpack-<CUSA>.done         marker, one line per part and build: 'a <git> <ver>' before part A starts (a crash in
//                              it never repeats), 'A <git> <ver>' when it closed; 'b' / 'B' the same for part B.
// Format = profile v2 framing (u32 type, u32 len, payload; profile.c), magic VCFGEVP1, + SAME (7) and CAMCB (8)
// records. Reader: tools/evpack_read.py (PNG + JSON), tools/evpack_summary.py (what we know / what to do next).
// Limits: A <= 6 MB (rounds stop with room kept for the previews), B <= 2 MB, so <= 8 MB per title and build.
// Costs: game memory copies, parsing and file writes only on the IO thread (the profile writer's 5 ms budget per
// tick); the previews reuse the motion-pair probe (gvc8 over our own grid, no new shader, no new DirectMemory); the
// rounds' tables (~230 KB) are FlexibleMemory mapped only while part A runs and only with >= 4 MB more free, else the
// rounds are skipped with a line. Nothing while LOCKED: the LOCK is held back (<= 15 s, once per title and build) until
// the post-lock part is captured; after both parts (or with both marker lines) the plugin does no evpack work at all.
// Flag /data/bb_probe/evpack: absent = ON (the pack is on by default in every build that has it; list it in the release
// notes); 'off' = off; 'rounds=N' (1..8, default 4); 'again' = ignore the marker - DEV ONLY: it also ignores the 'a' / 'b'
// crash lines, so a part that crashed the game runs (and may crash) again on every launch.
// This header is the pure part (no PS4 calls; host-tested by tools/tests/test_evpack.py) + the writer interface.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>

#define EVP_MAGIC        "VCFGEVP1"
#define EVP_R_CAMCB      8u              // u32 slot, u32 watch, u64 va, u32 bytes, u32 frame, u32 how (1 cpu, 2 gpu), u32 0, data
#define EVP_CAP_A        (6u << 20)
#define EVP_CAP_B        (2u << 20)
#define EVP_RESERVE      (1900u << 10)   // part A: bytes kept after the rounds for the preview pair + camera + text
#define EVP_ROUNDS_DEF   4u
#define EVP_ROUNDS_MAX   8u
#define EVP_FLEX_MARGIN  (4u << 20)      // FlexibleMemory left to the game after the rounds' tables
#define EVP_ROUNDS_US    15000000ull     // part A: rounds not done by then -> on to the preview
#define EVP_HUNT_US      25000000ull     // part A: hunt a pair with camera motion this long, then take a still one
#define EVP_SHOT_US      3000000ull      // a preview without motion hunt (part B, or A under a held LOCK)
#define EVP_HOLD_MAX_US  15000000ull     // the LOCK is held back at most this long (once per title and build)
#define EVP_HOLD_ROUNDS_US 5000000ull    // under a held LOCK the rounds get at most this long
#define EVP_B_LATE_US    600000000ull    // part B without a verdict after 10 min of gameplay
#define EVP_GAME_SCANS   2u              // gameplay: the proven depth + this many game-size scans (or 4 without depth)

typedef struct { int on, again; uint32_t rounds; } evp_cfg_t;

static inline void evp_cfg_parse(evp_cfg_t *c, const char *text)
{
    c->on = 1; c->again = 0; c->rounds = EVP_ROUNDS_DEF;
    if (!text) return;
    for (const char *q = text; *q; q++) {
        int start = q == text || q[-1] == ' ' || q[-1] == ',' || q[-1] == '\n' || q[-1] == '\r' || q[-1] == '\t';
        if (!start) continue;
        if (!strncmp(q, "off", 3) || (q[0] == '0' && (q[1] == 0 || q[1] == '\n' || q[1] == ' '))) c->on = 0;
        else if (!strncmp(q, "again", 5)) c->again = 1;
        else if (!strncmp(q, "rounds=", 7)) {
            uint32_t n = 0;
            for (const char *d = q + 7; *d >= '0' && *d <= '9' && n < 100u; d++) n = n * 10u + (uint32_t)(*d - '0');
            c->rounds = n < 1u ? 1u : n > EVP_ROUNDS_MAX ? EVP_ROUNDS_MAX : n;
        }
    }
}

// marker text: does it hold a line '<phase> <sha>' (phase one letter, sha the build's git short sha)?
static inline int evp_marker_has(const char *text, char phase, const char *sha)
{
    if (!text || !sha || !sha[0]) return 0;
    size_t n = strlen(sha);
    for (const char *q = text; *q; ) {
        if (q[0] == phase && q[1] == ' ' && !strncmp(q + 2, sha, n) && (q[2 + n] == ' ' || q[2 + n] == '\n' ||
                                                                         q[2 + n] == '\r' || q[2 + n] == 0))
            return 1;
        while (*q && *q != '\n') q++;
        if (*q) q++;
    }
    return 0;
}
static inline int evp_marker_line(char *out, size_t cap, char phase, const char *sha, const char *ver)
{
    if (cap < 8u) return 0;
    size_t o = 0;
    out[o++] = phase; out[o++] = ' ';
    for (const char *s = sha && sha[0] ? sha : "unknown"; *s && o + 3u < cap; s++) out[o++] = *s;
    out[o++] = ' ';
    for (const char *s = ver && ver[0] ? ver : "?"; *s && o + 2u < cap; s++) out[o++] = *s;
    out[o++] = '\n'; out[o] = 0;
    return (int)o;
}

// EVPACK-b (review M1): the marker file grows by up to 4 lines per build; it is scanned line by line in pieces of any
// size (no fixed buffer: a line of this build anywhere in the file is found). has: 1 'a', 2 'A', 4 'b', 8 'B'
typedef struct { char line[96]; uint32_t n, has; int over; } evp_mscan_t;
static inline void evp_mscan_line(evp_mscan_t *m, const char *sha)
{
    m->line[m->n] = 0;
    if (!m->over) {
        static const char ph[4] = { 'a', 'A', 'b', 'B' };
        for (int i = 0; i < 4; i++) if (evp_marker_has(m->line, ph[i], sha)) m->has |= 1u << i;
    }
    m->n = 0; m->over = 0;
}
static inline void evp_mscan_feed(evp_mscan_t *m, const char *p, size_t n, const char *sha)
{
    for (size_t i = 0; i < n; i++) {
        if (p[i] == '\n') { evp_mscan_line(m, sha); continue; }
        if (m->n + 1u < sizeof(m->line)) m->line[m->n++] = p[i];
        else m->over = 1;   // longer than any marker line: never matches
    }
}
static inline uint32_t evp_mscan_end(evp_mscan_t *m, const char *sha)
{
    if (m->n) evp_mscan_line(m, sha);
    return m->has;
}

// ---- the state machine (IO thread). States and what the glue does on each action (gvevpack.h).
enum { EVP_OFF = 0, EVP_WAIT = 1, EVP_A = 2, EVP_GAP = 3, EVP_B = 4, EVP_DONE = 5 };
enum { EVP_SUB_ROUNDS = 0, EVP_SUB_PREVIEW = 1 };
enum { EVP_WHY_LOCK = 1, EVP_WHY_FAIL = 2, EVP_WHY_LATE = 3 };
enum {
    EVP_DO_OPEN_A   = 1u << 0,   // marker 'a', rounds memory, file A, snapshot
    EVP_DO_ROUNDS   = 1u << 1,   // the writer's io tick (game memory copies within its budget)
    EVP_DO_PREVIEW  = 1u << 2,   // a preview pair is due (motion hunt allowed)
    EVP_DO_SHOT     = 1u << 3,   // a preview pair is due, no motion hunt (first completed pair is kept)
    EVP_DO_CLOSE_A  = 1u << 4,   // snapshot, END, marker 'A', memory unmapped
    EVP_DO_OPEN_B   = 1u << 5,   // marker 'b', file B, snapshot
    EVP_DO_CLOSE_B  = 1u << 6,   // snapshot, END, marker 'B'
    EVP_DO_HOLD     = 1u << 7,   // searchmode must not LOCK in this tick
};
typedef struct {
    int st, sub, a_skip, b_skip, why;
    int hunt_off;                // the preview of part A turned into a shot (a LOCK is held / hunt timed out)
    uint64_t t_game, t_sub, t_hold;
} evp_t;
typedef struct {
    uint64_t now;
    int gameplay;                // depthfix gameplay signal (proven depth + game-size scans)
    int want_lock;               // searchmode would LOCK now (vectors / camera confirmed)
    int verdict_fail;            // the velocity search gave up (NONE / GIVE_UP)
    int locked;                  // LOCKED already: nothing may run
    int rounds_done;             // the writer's rounds are done (or impossible: no memory)
    int preview;                 // 0 pending, 1 written, -1 impossible (no probe possible / failed)
} evp_in_t;

static inline void evp_init(evp_t *e, int on, int a_skip, int b_skip)
{
    memset(e, 0, sizeof(*e));
    e->a_skip = a_skip; e->b_skip = b_skip;
    e->st = (!on || (a_skip && b_skip)) ? EVP_OFF : EVP_WAIT;
}
static inline int evp_quiet(const evp_t *e) { return e->st == EVP_OFF || e->st == EVP_DONE; }

static inline uint32_t evp_step(evp_t *e, const evp_in_t *in)
{
    uint32_t a = 0;
    if (evp_quiet(e)) return 0;
    uint64_t now = in->now;
    if (e->st == EVP_WAIT) {
        if (!(in->gameplay || in->want_lock)) return 0;
        e->t_game = now;
        if (!e->a_skip && !in->locked) { e->st = EVP_A; e->sub = EVP_SUB_ROUNDS; e->t_sub = now; a |= EVP_DO_OPEN_A; }
        else e->st = EVP_GAP;
    }
    if (e->st == EVP_A) {
        if (in->locked) {   // never under LOCK: what is written stays, part A is closed now
            e->st = EVP_GAP;
            return a | EVP_DO_CLOSE_A;
        }
        if (e->sub == EVP_SUB_ROUNDS) {
            int cut = in->want_lock && e->t_hold && now - e->t_hold >= EVP_HOLD_ROUNDS_US;   // a LOCK waits
            if (!in->rounds_done && !cut && now - e->t_sub < EVP_ROUNDS_US) a |= EVP_DO_ROUNDS;
            else { e->sub = EVP_SUB_PREVIEW; e->t_sub = now; }
        }
        if (e->sub == EVP_SUB_PREVIEW) {
            if (in->want_lock && !e->hunt_off) { e->hunt_off = 1; e->t_sub = now; }   // a LOCK waits: no hunt
            uint64_t lim = e->hunt_off ? EVP_SHOT_US : EVP_HUNT_US;
            if (in->preview == 0 && now - e->t_sub < lim) a |= e->hunt_off ? EVP_DO_SHOT : EVP_DO_PREVIEW;
            else if (in->preview == 0 && !e->hunt_off) { e->hunt_off = 1; e->t_sub = now; a |= EVP_DO_SHOT; }
            else { e->st = EVP_GAP; a |= EVP_DO_CLOSE_A; }
        }
    }
    if (e->st == EVP_GAP && !(a & EVP_DO_CLOSE_A)) {
        if (e->b_skip) { e->st = EVP_DONE; return a; }
        int why = in->want_lock ? EVP_WHY_LOCK : in->verdict_fail ? EVP_WHY_FAIL :
                  (now - e->t_game >= EVP_B_LATE_US ? EVP_WHY_LATE : 0);
        if (why && !in->locked) { e->st = EVP_B; e->why = why; e->t_sub = now; a |= EVP_DO_OPEN_B; }
        else if (why && in->locked) { e->st = EVP_DONE; return a; }   // LOCKED without a hold (cap reached): no B
    }
    if (e->st == EVP_B && !(a & EVP_DO_OPEN_B)) {
        if (in->locked || in->preview != 0 || now - e->t_sub >= EVP_SHOT_US) { e->st = EVP_DONE; a |= EVP_DO_CLOSE_B; }
        else a |= EVP_DO_SHOT;
    } else if (a & EVP_DO_OPEN_B) a |= EVP_DO_SHOT;
    // the LOCK waits while a part runs or B is due at this LOCK, at most EVP_HOLD_MAX_US once
    if (in->want_lock && !in->locked && (e->st == EVP_A || e->st == EVP_B) && !(a & (EVP_DO_CLOSE_A | EVP_DO_CLOSE_B))) {
        if (!e->t_hold) e->t_hold = now ? now : 1u;
        if (now - e->t_hold < EVP_HOLD_MAX_US) a |= EVP_DO_HOLD;
    }
    if ((a & EVP_DO_CLOSE_A) && in->want_lock && !in->locked && !e->b_skip) {   // B right after A at this LOCK
        if (!e->t_hold) e->t_hold = now ? now : 1u;
        if (now - e->t_hold < EVP_HOLD_MAX_US) a |= EVP_DO_HOLD;
    }
    return a;
}

// ---- the writer (evpack_rounds.c: the profile writer, second instance). IO thread except submit / flip.
typedef struct {
    size_t (*mem_need)(void);
    void (*attach)(void *blk);                          // NULL = detach; only after quiesce
    int (*open)(const char *path, const char *old, const char *open_line);   // 1 = open (rounds reset, magic, line)
    void (*close)(const char *why);                     // STATS + END, closed, game thread quiet
    void (*quiesce)(void);
    int (*is_open)(void);
    void (*io_tick)(uint64_t now);                      // rounds (5 ms budget)
    void (*game_frame)(uint32_t draws);                 // >= 64 arms the rounds
    void (*set_rounds)(uint32_t n, uint32_t cap, uint32_t reserve);
    int (*rounds_done)(void);
    uint32_t (*round)(void);
    uint32_t (*bytes)(void);
    void (*text)(const char *line);
    void (*flush)(void);
    int (*rec_open)(uint32_t type, uint32_t len);
    void (*rec_put)(const void *p, uint32_t n);
    void (*rec_close)(void);
    void (*set_readable)(int (*fn)(const void *p, size_t n));
    void (*submit)(uint32_t count, void *const dcb[], const uint32_t *dcbSz);   // game thread
    void (*flip)(void);                                                        // game thread
} evp_ops_t;
const evp_ops_t *evr_ops(void);                         // evpack_rounds.c
