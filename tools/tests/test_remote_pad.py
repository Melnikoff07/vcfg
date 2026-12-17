#!/usr/bin/env python3
"""
Remote control for automated runs (classic/source/main.c, dev builds only): the real remote_rec / remote_play of the
plugin on the host.
  0. source guards: every use of the route buffer and of remote.txt lies inside '#if VCFG_DEV_REMOTE'; a public
     build gets empty macros; the build script keeps the dev build in its own folder.
  1. idle: packets are not touched, nobody stays 'inside'.
  2. recording: every button change, stick jitter below 4 units is not an event, moves at most every 16 ms; the
     packets the game reads are not changed.
  3. a press and a release inside ONE read (two packets) are two events, and a replay read one packet at a time
     shows the press in at least one read.
  4. one controller per session: a second handle is neither recorded nor replaced.
  5. the plugin's poll as the source: only when the game's reads are not hooked; then hooked reads are not mixed in.
  6. replay follows the route, holds the last state until the recorded length has passed, then mode 3 and the real
     pad; a second reader at the same time does not move the route backwards.
  7. a full buffer: no write past the end, the flag says so. A session longer than two hours: flagged, not recorded.
  8. a route file is refused: wrong magic, another title, short read, times going back, length before the last event.
  9. a recorder already inside: a second read waits, and if it cannot get in its loss is flagged (4).
 10. replay with a slow reader: every button change is delivered in order, the rest after the recorded length;
     a reader that stops: the route ends after the tail and counts what was not delivered; nothing is replaced
     before the first sample's time; two readers never move the position back.
 11. the first sample has its own 'given' mark: a late first read still gets it, a route that ends before it was
     given counts it; the longest delay of a change and the reads that kept the real pad are counted.
 12. game-state markers (PAD3) with a simulated game flip rate: markers 2..3 s after a change of the rate class; a
     replay with (a) the same timing passes every marker on time, (b) a loading 20 s longer waits at the marker and
     gives the press after it at the recorded offset, (c) a loading 10 s shorter jumps and counts the dropped samples,
     (d) a state that never comes ends the route after the wait limit with the real pad and the samples counted,
     (e) a button held across a marker stays held through the wait, (f) changes shorter than the hysteresis make no
     marker. Route files: PAD2 refused, a malformed marker refused.
"""
import json
import os
import pathlib
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
OUT = ROOT / "build" / "tests" / "remote_pad"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])

src = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
# 0. source guards
g0 = src.index("#if VCFG_DEV_REMOTE\ntypedef struct { uint32_t t_ms, buttons;")
g1 = src.index("#else\n#define REM_REC(handle, pkts, count) ((void)(handle))")
for word in ("g_rem_ev", 'LOG_DIR "/remote.txt"', "route-%s.bin", "remote_rec(", "remote_play(", "sceSystemServiceLoadExec"):
    at = [i for i in range(len(src)) if src.startswith(word, i)]
    assert at and all(g0 < i < g1 for i in at), word
assert "#define REM_PLAY(handle, pkts, count) ((void)(handle))" in src and "#define REM_IO_TICK(now) ((void)0)" in src
assert src.count("remote_io_tick(") == 3      # the guarded declaration, the definition, the macro
bps = (ROOT / "classic" / "build.ps1").read_text(encoding="utf-8")
assert "'classic-dev'" in bps and "-DVCFG_DEV_REMOTE=$([int][bool]$DevRemote)" in bps
pk = (ROOT / "launcher" / "build_pkg.ps1").read_text(encoding="utf-8")
assert "classic-dev" not in pk                 # a package never takes the dev build

a = src.index("typedef struct { uint32_t t_ms, buttons;")
b = src.index("/* end remote pad core */")
block = src[a:b]

C = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#define ASSERT(x) do { if (!(x)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #x); exit(1); } } while (0)
typedef struct {
    uint32_t buttons;
    uint8_t  lx, ly;
    uint8_t  rx, ry;
    uint8_t  l2, r2;
    uint16_t pad0;
    uint8_t  motion_touch_rest[0x44];
    uint64_t timestamp;
    uint8_t  tail[0x20];
} __attribute__((packed)) PadDataRaw;
static uint64_t sim_now;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
/* the game's flip counter: sim_fps10 flips per 10 s since sim_ft0, on top of sim_fbase. 27 fps lies between two
   bands of the game state: no state, no marker - the cases written before the markers run as they did */
static uint64_t sim_ft0, sim_fbase;
static uint32_t sim_fps10 = 270u;
static uint32_t rem_game_flips(void) { return (uint32_t)(sim_fbase + (sim_now - sim_ft0) * sim_fps10 / 10000000ull); }
static void sim_set_fps(uint32_t fps10) { sim_fbase = rem_game_flips(); sim_ft0 = sim_now; sim_fps10 = fps10; }
''' + block + r'''
/* the "real" pad of the recording session at time t (ms): a walk forward with jitter, a jump at 1 s, a camera turn */
static void real_pad(PadDataRaw *p, uint32_t t)
{
    memset(p, 0, sizeof(*p));
    p->lx = 0x80; p->ly = 0x80; p->rx = 0x80; p->ry = 0x80;
    if (t >= 200u) p->ly = (uint8_t)(0x20 + (t % 3u));          /* forward, 0..2 units of jitter */
    if (t >= 1000u && t < 1100u) p->buttons |= 0x4000u;          /* a 100 ms press */
    if (t >= 1500u && t < 2500u) p->rx = (uint8_t)(0x80 + (t - 1500u) / 10u);   /* a slow turn: 100 units in 1 s */
    if (t >= 2600u) { p->ly = 0x80; }
}
static void neutral(PadDataRaw *p) { memset(p, 0, sizeof(*p)); p->lx = p->ly = p->rx = p->ry = 0x80; }
static void start(uint32_t mode, int32_t handle, uint64_t t0)
{
    sim_now = t0; g_rem_t0 = t0; g_rem_handle = handle; g_rem_pos = 0; g_rem_full = 0; g_rem_wr = 0;
    g_rem_first = 0; g_rem_late = 0; g_rem_missed = 0; g_rem_skipped = 0;
    sim_ft0 = t0; sim_fbase = 0;
    if (mode == 1u) { g_rem_n = 0; rem_rec_prep(); }
    else rem_play_prep();                                         /* as the IO thread does after loading a route */
    g_rem_mode = mode;
}
/* ---- game-state markers: a simulated game whose flip rate follows a schedule, a pad read every 16 ms ---- */
typedef struct { uint32_t t_ms, fps10; } Seg;                     /* from t_ms on the game flips at fps10 / 10 */
static const Seg *g_sched; static uint32_t g_nsched; static uint64_t T0;
static void sim_at(uint32_t t_ms)
{
    uint32_t f = g_sched[0].fps10;
    for (uint32_t i = 0; i < g_nsched; i++) if (t_ms >= g_sched[i].t_ms) f = g_sched[i].fps10;
    sim_now = T0 + (uint64_t)t_ms * 1000ull;
    if (f != sim_fps10) sim_set_fps(f);
}
#define BX 0x4000u                                                /* cross */
#define BO 0x2000u                                                /* circle */
#define BT 0x1000u                                                /* triangle */
#define REAL 0x00100000u                                          /* a bit only the real pad has: the real pad is back */
static uint32_t press_main(uint32_t t)
{
    uint32_t b = 0;
    if (t >= 10000u && t < 10200u) b |= BX;                       /* menu: a tap */
    if (t >= 55000u && t < 55200u) b |= BT;                       /* during the second loading: a tap that does nothing */
    if (t >= 63500u && t < 65500u) b |= BX;                       /* the scene: 'hold X to skip' */
    if (t >= 80000u && t < 80200u) b |= BO;                       /* back in the game: a tap */
    return b;
}
static uint32_t press_hold(uint32_t t) { return (t >= 25000u && t < 40000u) ? BX : 0u; }   /* held across a state change */
static uint32_t press_none(uint32_t t) { (void)t; return 0u; }
static RemEv g_route[REM_MAX]; static uint32_t g_route_n, g_route_dur;
static void record(const Seg *s, uint32_t ns, uint32_t (*press)(uint32_t), uint32_t dur)
{
    g_sched = s; g_nsched = ns; T0 = 50000000ull;
    start(1u, REM_ANY, T0);
    sim_fps10 = s[0].fps10;
    for (uint32_t t = 0; t <= dur; t += 16u) {
        sim_at(t);
        PadDataRaw p; neutral(&p); p.buttons = press(t);
        remote_rec(7, &p, 1);
    }
    g_rem_mode = 0u;
    g_route_n = g_rem_n; g_route_dur = dur;
    memcpy(g_route, g_rem_ev, sizeof(RemEv) * g_route_n);
}
static uint32_t g_out[20000]; static uint8_t g_outm[20000]; static uint32_t g_out_n;
static RemPass g_pass[64]; static uint32_t g_npass;
static void replay(const Seg *s, uint32_t ns, uint32_t until)
{
    g_sched = s; g_nsched = ns; T0 = 90000000ull;
    memcpy(g_rem_ev, g_route, sizeof(RemEv) * g_route_n);
    g_rem_n = g_route_n; g_rem_dur = g_route_dur;
    start(2u, REM_ANY, T0);
    sim_fps10 = s[0].fps10;
    uint32_t r = 0, after = 0;
    g_npass = 0; g_out_n = 0;
    for (uint32_t t = 0; t <= until && after < 10u; t += 16u) {
        sim_at(t);
        PadDataRaw p; neutral(&p); p.buttons = REAL;
        remote_play(7, &p, 1);
        g_out[g_out_n] = p.buttons; g_outm[g_out_n] = (uint8_t)g_rem_mode; g_out_n++;
        while (r != g_rem_pass_w) { ASSERT(g_npass < 64u); g_pass[g_npass++] = g_rem_pass[r % REM_PASS_N]; r++; }
        if (g_rem_mode == 3u) after++;
    }
    ASSERT(g_rem_in == 0u && g_rem_wr == 0u);
}
/* the first read at or after t0 whose packet has `mask` (or REAL) while the route is playing; ~0 if none */
static uint32_t first_with(uint32_t mask, uint32_t t0)
{
    for (uint32_t i = t0 / 16u; i < g_out_n; i++) if (g_outm[i] == 2u && (g_out[i] & mask)) return i * 16u;
    return 0xffffffffu;
}
static uint32_t first_without(uint32_t mask, uint32_t t0)
{
    for (uint32_t i = t0 / 16u; i < g_out_n; i++) if (!(g_out[i] & mask)) return i * 16u;
    return 0xffffffffu;
}
static uint32_t mark_idx(uint32_t k)   /* event index of the k-th marker (1-based) of the route */
{
    for (uint32_t i = 0, c = 0; i < g_route_n; i++) if (rem_is_mark(&g_route[i]) && ++c == k) return i;
    return 0xffffffffu;
}
static const RemPass *pass_of(uint32_t idx)
{
    for (uint32_t i = 0; i < g_npass; i++) if (g_pass[i].idx == idx) return &g_pass[i];
    return NULL;
}
int main(void)
{
    PadDataRaw p[2], keep;
    /* 1. idle */
    real_pad(&p[0], 1050u);
    keep = p[0];
    remote_rec(7, p, 1); remote_play(7, p, 1);
    ASSERT(!memcmp(&keep, &p[0], sizeof(keep)) && g_rem_in == 0 && g_rem_n == 0);

    /* 2. record 3 s at 250 reads per second; 4. another controller reads in between and is not recorded */
    start(1u, REM_ANY, 5000000ull);
    for (uint32_t t = 0; t <= 3000u; t += 4u) {
        sim_now = 5000000ull + (uint64_t)t * 1000ull;
        real_pad(&p[0], t);
        keep = p[0];
        remote_rec(7, p, 1);
        ASSERT(!memcmp(&keep, &p[0], sizeof(keep)));              /* recording does not change what the game reads */
        neutral(&p[1]); p[1].buttons = 0x8000u ^ (t & 4u);        /* controller 2: buttons changing all the time */
        remote_rec(9, &p[1], 1);
    }
    g_rem_mode = 0u;
    ASSERT(g_rem_handle == 7 && g_rem_in == 0 && g_rem_wr == 0);
    uint32_t n = g_rem_n, presses = 0, last_t = 0;
    ASSERT(n >= 20u && n <= 120u);                                /* 751 reads: jitter and repeats are not events */
    for (uint32_t i = 0; i < n; i++) {
        ASSERT(!(g_rem_ev[i].buttons & 0x8000u));                 /* nothing of controller 2 */
        if (i && g_rem_ev[i].buttons != g_rem_ev[i - 1u].buttons) presses++;
        else if (i) ASSERT(g_rem_ev[i].t_ms - last_t >= 16u);     /* a stick event: at most every 16 ms */
        ASSERT(g_rem_ev[i].t_ms >= last_t);
        last_t = g_rem_ev[i].t_ms;
    }
    ASSERT(presses == 2u);                                        /* down and up */
    g_rem_dur = 3000u;

    /* 6. replay over a neutral pad, 60 reads per second, two packets per read; controller 2 keeps its own pad */
    start(2u, REM_ANY, 90000000ull);
    uint32_t pressed_ms = 0, turned = 0;
    for (uint32_t t = 0; t <= 2990u; t += 16u) {
        sim_now = 90000000ull + (uint64_t)t * 1000ull;
        neutral(&p[0]); neutral(&p[1]);
        remote_play(7, p, 2);
        ASSERT(g_rem_mode == 2u);
        PadDataRaw r; real_pad(&r, t);
        if (p[1].buttons & 0x4000u) pressed_ms += 16u;
        int dly = (int)p[1].ly - (int)r.ly, drx = (int)p[1].rx - (int)r.rx;
        ASSERT(dly > -4 && dly < 4);                              /* the stick follows within the dead band */
        ASSERT(drx > -6 && drx < 6);                              /* a moving stick: the band plus 16 ms of motion */
        if (p[1].rx >= 0x80 + 90) turned = 1u;
        uint32_t pos = g_rem_pos;
        PadDataRaw o; neutral(&o); o.buttons = 0x1111u; keep = o;
        remote_play(9, &o, 1);
        ASSERT(!memcmp(&keep, &o, sizeof(o)) && g_rem_pos == pos);
        g_rem_pos = pos;
    }
    ASSERT(pressed_ms >= 80u && pressed_ms <= 128u && turned && g_rem_handle == 7);
    /* the last state is held until the recorded length has passed, then the real pad */
    sim_now = 90000000ull + 2999000ull;
    neutral(&p[0]); p[0].buttons = 0x2000u;
    remote_play(7, p, 1);
    ASSERT(g_rem_mode == 2u && p[0].buttons == g_rem_ev[n - 1u].buttons);
    sim_now = 90000000ull + 3000000ull;
    real_pad(&p[0], 1050u);
    keep = p[0];
    remote_play(7, p, 1);
    ASSERT(g_rem_mode == 3u && !memcmp(&keep, &p[0], sizeof(keep)) && g_rem_in == 0);
    remote_play(7, p, 1);
    ASSERT(!memcmp(&keep, &p[0], sizeof(keep)));

    /* 3. a press and a release inside one read */
    start(1u, REM_ANY, 1000000ull);
    neutral(&p[0]); neutral(&p[1]);
    remote_rec(7, p, 1);
    sim_now += 8000ull;
    p[0].buttons = 0x4000u;                                       /* packet 0: down, packet 1: up again */
    remote_rec(7, p, 2);
    g_rem_mode = 0u;
    ASSERT(g_rem_n == 3u && g_rem_ev[1].buttons == 0x4000u && g_rem_ev[2].buttons == 0u && g_rem_ev[1].t_ms == g_rem_ev[2].t_ms);
    g_rem_dur = 100u;
    start(2u, REM_ANY, 2000000ull);
    uint32_t seen = 0;
    for (uint32_t t = 0; t < 100u; t += 16u) {
        sim_now = 2000000ull + (uint64_t)t * 1000ull;
        neutral(&p[0]);
        remote_play(7, p, 1);
        if (p[0].buttons & 0x4000u) seen++;
    }
    ASSERT(seen == 1u);                                           /* the press reached the game, once */
    g_rem_mode = 0u;

    /* 5. the poll as the source */
    start(1u, REM_POLL, 1000000ull);
    neutral(&p[0]); p[0].buttons = 0x10u;
    remote_rec(7, p, 1);                                          /* a hooked read: not the chosen source */
    ASSERT(g_rem_n == 0u && g_rem_handle == REM_POLL);
    remote_rec(REM_POLL, p, 1);
    ASSERT(g_rem_n == 1u && g_rem_ev[0].buttons == 0x10u);
    start(1u, REM_ANY, 1000000ull);
    remote_rec(REM_POLL, p, 1);                                   /* the game's reads are hooked: the poll stays out */
    ASSERT(g_rem_n == 0u && g_rem_handle == REM_ANY);
    start(2u, REM_ANY, 1000000ull);
    g_rem_n = 1u; g_rem_dur = 50u; keep = p[0];
    remote_play(REM_POLL, p, 1);                                  /* a replay never takes the poll thread's copy */
    ASSERT(g_rem_handle == REM_ANY && !memcmp(&keep, &p[0], sizeof(keep)));
    g_rem_mode = 0u;

    /* 9. a recorder already inside */
    start(1u, REM_ANY, 1000000ull);
    g_rem_wr = 1u;
    remote_rec(7, p, 1);
    ASSERT(g_rem_n == 0u && g_rem_wr == 1u && g_rem_in == 0u && (g_rem_full & 4u));   /* the lost read is flagged */
    g_rem_wr = 0u;

    /* 7. a full buffer, then a session that is too long */
    start(1u, REM_ANY, 1000000ull);
    for (uint32_t i = 0; i < REM_MAX + 50u; i++) {
        sim_now += 1000ull;
        neutral(&p[0]); p[0].buttons = (i & 1u) ? 0x4000u : 0u;
        remote_rec(7, p, 1);
    }
    ASSERT(g_rem_n == REM_MAX && (g_rem_full & 1u) && g_rem_ev[REM_MAX - 1u].t_ms <= REM_MAX);
    start(1u, REM_ANY, 1000000ull);
    sim_now = 1000000ull + ((uint64_t)REM_MAX_MS + 5u) * 1000ull;
    remote_rec(7, p, 1);
    ASSERT(g_rem_n == 0u && (g_rem_full & 2u));
    g_rem_mode = 0u;

    /* 8. route files */
    {
        RemHdr h; RemEv ev[3];
        memset(&h, 0, sizeof(h)); memset(ev, 0, sizeof(ev));
        h.magic = REM_MAGIC; h.n = 3; h.dur_ms = 500; strcpy(h.title, "CUSA08519");
        ev[0].t_ms = 0; ev[1].t_ms = 100; ev[2].t_ms = 400;
        ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 0);
        ASSERT(rem_route_bad(&h, ev, 3, "CUSA13323") == 2);
        ASSERT(rem_route_bad(&h, ev, 2, "CUSA08519") == 3);
        h.magic = 0x31444150u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 1); h.magic = REM_MAGIC;
        h.magic = REM_MAGIC_OLD; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 1); h.magic = REM_MAGIC;   /* PAD2: refused */
        /* PAD3: a marker is pad[0] = 'M', pad[1] = state 1..4; a sample has both zero */
        ev[1].pad[0] = REM_MARK; ev[1].pad[1] = 3u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 0);
        ev[1].pad[1] = 0u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 6);           /* no state */
        ev[1].pad[1] = REM_GS_TOP + 1u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 6);
        ev[1].pad[1] = 3u; ev[2].pad[0] = REM_MARK; ev[2].pad[1] = 3u;
        ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 6);                              /* the same state twice */
        ev[2].pad[1] = 2u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 0);
        ev[2].pad[0] = 0x41u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 6);         /* neither sample nor marker */
        ev[2].pad[0] = 0u; ev[2].pad[1] = 0u; ev[1].pad[0] = 0u; ev[1].pad[1] = 1u;
        ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 6);                              /* a sample with pad[1] set */
        ev[1].pad[1] = 0u; ev[0].pad[0] = REM_MARK; ev[0].pad[1] = 2u;
        ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 6);                              /* a marker first */
        ev[0].pad[0] = 0u; ev[0].pad[1] = 0u;
        h.n = REM_MAX + 1u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 1); h.n = 3;
        ev[1].t_ms = 401; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 4); ev[1].t_ms = 100;
        h.dur_ms = 399; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 5);
        h.dur_ms = REM_MAX_MS + 1u; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 5);
        ev[2].t_ms = 0xfffffff0u; h.dur_ms = 0xffffffffu; ASSERT(rem_route_bad(&h, ev, 3, "CUSA08519") == 5);
    }
    /* 10. second review: a slow reader, the tail after the recorded length, the first sample, the position */
    {
        /* five button changes inside 40 ms, the game reads once every 30 ms: each change still reaches it, the last
           ones after the recorded length (one per read), then the real pad */
        memset(g_rem_ev, 0, sizeof(RemEv) * 6u);
        for (uint32_t i = 0; i < 6u; i++) { g_rem_ev[i].t_ms = i * 8u; g_rem_ev[i].buttons = (i & 1u) ? 0x4000u : 0u; g_rem_ev[i].lx = (uint8_t)(0x10 + i); }
        g_rem_ev[0].t_ms = 0;
        start(2u, REM_ANY, 3000000ull);
        g_rem_n = 6u; g_rem_dur = 60u; g_rem_skipped = 0;
        uint32_t got = 0, last_lx = 0;
        for (uint32_t t = 0; t <= 300u && g_rem_mode == 2u; t += 30u) {
            sim_now = 3000000ull + (uint64_t)t * 1000ull;
            neutral(&p[0]); p[0].lx = 0xEE;
            remote_play(7, p, 1);
            if (p[0].lx != 0xEE) { ASSERT(p[0].lx >= last_lx); if (p[0].lx != last_lx) got++; last_lx = p[0].lx; }
        }
        ASSERT(g_rem_mode == 3u && got == 6u && g_rem_skipped == 0u && g_rem_pos == 5u);   /* all six, in order */
        ASSERT(g_rem_late >= 100u);                                   /* ...but late, and the replay says so */
        /* a game that almost stops reading: after REM_TAIL_MS the route ends and says how much was left */
        start(2u, REM_ANY, 3000000ull);
        g_rem_n = 6u; g_rem_dur = 60u; g_rem_skipped = 0;
        neutral(&p[0]);
        remote_play(7, p, 1);
        sim_now = 3000000ull + (60ull + REM_TAIL_MS) * 1000ull;
        neutral(&p[0]); keep = p[0];
        remote_play(7, p, 1);
        ASSERT(g_rem_mode == 3u && g_rem_skipped == 5u && !memcmp(&keep, &p[0], sizeof(keep)));
        /* nothing is replaced before the time of the first recorded sample */
        g_rem_ev[0].t_ms = 50u; g_rem_ev[1].t_ms = 60u;
        start(2u, REM_ANY, 3000000ull);
        g_rem_n = 2u; g_rem_dur = 200u;
        sim_now = 3000000ull + 10000ull;
        neutral(&p[0]); keep = p[0];
        remote_play(7, p, 1);
        ASSERT(g_rem_mode == 2u && !memcmp(&keep, &p[0], sizeof(keep)));
        sim_now = 3000000ull + 50000ull;
        remote_play(7, p, 1);
        ASSERT(p[0].lx == g_rem_ev[0].lx);
        /* a second reader while one is inside: its packet stays real, the position does not move */
        g_rem_wr = 1u; uint32_t pos0 = g_rem_pos;
        sim_now = 3000000ull + 100000ull;
        neutral(&p[0]); keep = p[0];
        remote_play(7, p, 1);
        ASSERT(!memcmp(&keep, &p[0], sizeof(keep)) && g_rem_pos == pos0 && g_rem_in == 0u);
        ASSERT(g_rem_missed == 1u);                                   /* a read that kept the real pad is counted */
        g_rem_wr = 0u; g_rem_mode = 0u;
        /* 11. third review: one event at 50 ms, length 60 ms, the first read at 70 ms - the event is still given, and
           a route that ends without having given its first sample counts it as not delivered */
        g_rem_ev[0].t_ms = 50u; g_rem_ev[0].buttons = 0x4000u; g_rem_ev[0].lx = 0x33;
        start(2u, REM_ANY, 3000000ull);
        g_rem_n = 1u; g_rem_dur = 60u;
        sim_now = 3000000ull + 70000ull;
        neutral(&p[0]);
        remote_play(7, p, 1);
        ASSERT(g_rem_mode == 2u && p[0].buttons == 0x4000u && p[0].lx == 0x33 && g_rem_first == 1u && g_rem_late == 20u);
        sim_now += 16000ull;
        neutral(&p[0]); keep = p[0];
        remote_play(7, p, 1);
        ASSERT(g_rem_mode == 3u && g_rem_skipped == 0u && !memcmp(&keep, &p[0], sizeof(keep)));
        start(2u, REM_ANY, 3000000ull);
        g_rem_n = 1u; g_rem_dur = 60u;
        sim_now = 3000000ull + (60ull + REM_TAIL_MS) * 1000ull;       /* the first read comes after everything */
        neutral(&p[0]); keep = p[0];
        remote_play(7, p, 1);
        ASSERT(g_rem_mode == 3u && g_rem_skipped == 1u && !memcmp(&keep, &p[0], sizeof(keep)));
        /* a late first read gives the first sample itself, not the one after it */
        g_rem_ev[0].t_ms = 0u; g_rem_ev[0].buttons = 0x10u; g_rem_ev[1].t_ms = 10u; g_rem_ev[1].buttons = 0x20u;
        start(2u, REM_ANY, 3000000ull);
        g_rem_n = 2u; g_rem_dur = 500u;
        sim_now = 3000000ull + 100000ull;
        neutral(&p[0]);
        remote_play(7, p, 1);
        ASSERT(p[0].buttons == 0x10u && g_rem_pos == 0u);
        remote_play(7, p, 1);
        ASSERT(p[0].buttons == 0x20u && g_rem_pos == 1u);
        g_rem_mode = 0u;
    }
    /* 12. game-state markers (PAD3). The recording: menu at 24 fps, from 30 s a loading at 30 fps, from 60 s a
       scene at 24 fps ('hold X to skip' at 63.5 s), from 75 s the game at 30 fps (a circle at 80 s); a triangle
       pressed during the loading (55 s) */
    static const Seg S_REC[] = { {0u, 240u}, {30000u, 300u}, {60000u, 240u}, {75000u, 300u} };
    record(S_REC, 4u, press_main, 90000u);
    uint32_t m1 = mark_idx(1u), m2 = mark_idx(2u), m3 = mark_idx(3u), m4 = mark_idx(4u);
    ASSERT(m4 != 0xffffffffu && mark_idx(5u) == 0xffffffffu);      /* four markers: the first state and three changes */
    ASSERT(m1 > 0u && g_route[m1].pad[1] == 2u && g_route[m2].pad[1] == 3u && g_route[m3].pad[1] == 2u && g_route[m4].pad[1] == 3u);
    ASSERT(g_route[m1].t_ms >= 2000u && g_route[m1].t_ms <= 3100u);   /* latency 2..3 s after the change */
    ASSERT(g_route[m2].t_ms >= 32000u && g_route[m2].t_ms <= 33100u);
    ASSERT(g_route[m3].t_ms >= 62000u && g_route[m3].t_ms <= 63100u);
    ASSERT(g_route[m4].t_ms >= 77000u && g_route[m4].t_ms <= 78100u);
    for (uint32_t k = 1u; k <= 4u; k++) {                         /* a marker carries the pad of the sample before it */
        const RemEv *mm = &g_route[mark_idx(k)], *pv = mm - 1;
        ASSERT(mm->buttons == pv->buttons && mm->lx == pv->lx && mm->ly == pv->ly && mm->pad[0] == REM_MARK);
    }
    {
        RemHdr h; memset(&h, 0, sizeof(h));
        h.magic = REM_MAGIC; h.n = g_route_n; h.dur_ms = g_route_dur; strcpy(h.title, "CUSA08519");
        ASSERT(rem_route_bad(&h, g_route, g_route_n, "CUSA08519") == 0);
    }
    uint32_t x_rec = 0xffffffffu, o_rec = 0xffffffffu, x_up_rec = 0xffffffffu;   /* recorded times of the presses */
    for (uint32_t i = 0; i < g_route_n; i++) {
        if (rem_is_mark(&g_route[i])) continue;
        if ((g_route[i].buttons & BX) && g_route[i].t_ms > 60000u && x_rec == 0xffffffffu) x_rec = g_route[i].t_ms;
        if (!(g_route[i].buttons & BX) && g_route[i].t_ms > 63600u && x_up_rec == 0xffffffffu) x_up_rec = g_route[i].t_ms;
        if ((g_route[i].buttons & BO) && o_rec == 0xffffffffu) o_rec = g_route[i].t_ms;
    }
    ASSERT(x_rec == 63504u && o_rec == 80000u && x_up_rec == 65504u);
    uint32_t samples_after_m3 = 0;
    for (uint32_t i = m3 + 1u; i < g_route_n; i++) if (!rem_is_mark(&g_route[i])) samples_after_m3++;
    ASSERT(samples_after_m3 == 4u);                               /* X down, X up, circle down, circle up */

    /* (a) the same timing: every marker on time, every press where it was */
    replay(S_REC, 4u, 100000u);
    ASSERT(g_npass == 4u && g_rem_marks == 4u && g_rem_waited == 0u && g_rem_jumped == 0u && g_rem_dropped == 0u);
    for (uint32_t i = 0; i < 4u; i++) ASSERT(g_pass[i].kind == 1u && g_pass[i].wait_ms == 0u && g_pass[i].jump_ms == 0u);
    ASSERT(first_with(BX, 60000u) == 63504u && first_with(BO, 70000u) == 80000u && first_with(BT, 50000u) == 55008u);
    ASSERT(g_rem_mode == 3u && g_rem_skipped == 0u && g_rem_lost == 0u && g_rem_late <= 16u);
    ASSERT(g_out[g_out_n - 1u] == REAL);                          /* then the real pad */
    uint32_t late_a = g_rem_late;

    /* (b) the second loading 20 s longer: the route stands at marker 3 until the scene comes; the hold of X follows
       the arrival by the recorded offset; nothing of X reaches the loading */
    static const Seg S_B[] = { {0u, 240u}, {30000u, 300u}, {80000u, 240u}, {95000u, 300u} };
    replay(S_B, 4u, 130000u);
    uint32_t waited_b = g_rem_waited;
    {
        const RemPass *p3 = pass_of(m3), *p4 = pass_of(m4);
        ASSERT(p3 && p4 && g_npass == 4u);
        ASSERT(p3->wait_ms >= 19000u && p3->wait_ms <= 21100u && p3->jump_ms == 0u && p3->rt_ms == g_route[m3].t_ms);
        uint32_t tx = first_with(BX, 60000u);
        ASSERT(tx > p3->el_ms && tx - p3->el_ms == x_rec - g_route[m3].t_ms);      /* the same offset after the marker */
        ASSERT(first_without(BX, tx) - tx == x_up_rec - x_rec);                     /* held as long as recorded */
        uint32_t to = first_with(BO, p3->el_ms);
        ASSERT(to - p4->el_ms == o_rec - g_route[m4].t_ms);
        ASSERT(first_with(BT, 50000u) == 55008u);                 /* before the marker the route ran on time */
        ASSERT(g_rem_mode == 3u && g_rem_skipped == 0u && g_rem_lost == 0u && g_rem_dropped == 0u);
        ASSERT(g_rem_late <= late_a + 16u);                       /* 'late' is route time: the 20 s wait is not in it */
        ASSERT(g_rem_waited >= 19000u);
        for (uint32_t t = 60000u; t < p3->el_ms; t += 16u) ASSERT(!(g_out[t / 16u] & (BX | REAL)));   /* held: neutral */
    }

    /* (c) the second loading 10 s shorter: the scene comes before the route reaches marker 3, the route jumps; the
       triangle pressed in the recorded loading is dropped and counted, never given in the scene */
    static const Seg S_C[] = { {0u, 240u}, {30000u, 300u}, {50000u, 240u}, {65000u, 300u} };
    replay(S_C, 4u, 100000u);
    {
        const RemPass *p3 = pass_of(m3);
        ASSERT(p3 && p3->jump_ms >= 9000u && p3->jump_ms <= 11100u && p3->dropped == 2u && p3->wait_ms == 0u);
        ASSERT(g_rem_dropped == 2u && g_rem_jumped >= 9000u);
        ASSERT(first_with(BT, 0u) == 0xffffffffu);
        uint32_t tx = first_with(BX, 40000u);
        ASSERT(tx != 0xffffffffu && tx - p3->el_ms == x_rec - g_route[m3].t_ms);
        ASSERT(g_rem_mode == 3u && g_rem_skipped == 0u && g_rem_lost == 0u);
    }

    /* (d) the scene never comes: the route waits at marker 3 for 3 x the recorded gap (90 s here), then gives up:
       the real pad again, and the samples after the marker are counted as not delivered */
    static const Seg S_D[] = { {0u, 240u}, {30000u, 300u} };
    replay(S_D, 2u, 200000u);
    {
        uint32_t lim = 3u * (g_route[m3].t_ms - g_route[m2].t_ms);
        ASSERT(lim >= REM_WAIT_MIN_MS && lim <= REM_WAIT_MAX_MS);
        uint32_t tl = 0xffffffffu;
        for (uint32_t i = 0; i < g_out_n; i++) if (g_outm[i] == 3u) { tl = i * 16u; break; }
        ASSERT(tl >= g_route[m3].t_ms + lim && tl <= g_route[m3].t_ms + lim + 32u);
        ASSERT(g_rem_lost == m3 + 1u && g_rem_skipped == samples_after_m3 && pass_of(m3) == NULL);
        ASSERT(g_rem_lost_ms > lim && g_rem_lost_ms <= lim + 32u);
        ASSERT(first_with(BX, 60000u) == 0xffffffffu && first_with(BO, 60000u) == 0xffffffffu);
        ASSERT(g_out[tl / 16u] == REAL && g_out[g_out_n - 1u] == REAL);   /* the real pad from the read that gave up */
        ASSERT(!(g_out[tl / 16u - 1u] & REAL));                  /* until then the route's pad, held */
    }

    /* (e) X held across a state change, the change 20 s late: X stays held through the wait (never released and
       pressed again), and is released the recorded time after the state came */
    static const Seg S_E_REC[] = { {0u, 240u}, {30000u, 300u} };
    record(S_E_REC, 2u, press_hold, 50000u);
    {
        uint32_t e2 = mark_idx(2u), up_rec = 0xffffffffu;
        ASSERT(e2 != 0xffffffffu && mark_idx(3u) == 0xffffffffu && g_route[e2].pad[1] == 3u && (g_route[e2].buttons & BX));
        for (uint32_t i = e2 + 1u; i < g_route_n; i++) if (!(g_route[i].buttons & BX)) { up_rec = g_route[i].t_ms; break; }
        ASSERT(up_rec == 40000u);
        static const Seg S_E_PLAY[] = { {0u, 240u}, {50000u, 300u} };
        replay(S_E_PLAY, 2u, 80000u);
        const RemPass *p2 = pass_of(e2);
        ASSERT(p2 && p2->wait_ms >= 19000u && p2->wait_ms <= 21100u);
        uint32_t down = first_with(BX, 0u), up = first_without(BX, down), edges = 0;
        ASSERT(down == 25008u && up - p2->el_ms == up_rec - g_route[e2].t_ms);
        for (uint32_t i = 1; i < g_out_n; i++) if (g_outm[i] == 2u && ((g_out[i] ^ g_out[i - 1u]) & BX)) edges++;
        ASSERT(edges == 2u);                                      /* one press, one release */
        ASSERT(g_rem_mode == 3u && g_rem_skipped == 0u && g_rem_lost == 0u);
    }

    /* (f) flicker shorter than the hysteresis: dips to 24 fps for 1.5 s, a stall of 0.9 s, 5 s between two bands -
       no marker but the first state */
    static const Seg S_F[] = { {0u, 300u}, {10000u, 240u}, {11500u, 300u}, {15000u, 240u}, {16500u, 300u}, {20000u, 240u},
                               {21500u, 300u}, {25000u, 50u}, {25900u, 300u}, {30000u, 270u}, {35000u, 300u} };
    record(S_F, 11u, press_none, 40000u);
    ASSERT(mark_idx(1u) != 0xffffffffu && mark_idx(2u) == 0xffffffffu && g_route[mark_idx(1u)].pad[1] == 3u);
    /* and a dip of 3.5 s is a change: two more markers */
    static const Seg S_G[] = { {0u, 300u}, {10000u, 240u}, {13500u, 300u} };
    record(S_G, 3u, press_none, 20000u);
    ASSERT(mark_idx(3u) != 0xffffffffu && mark_idx(4u) == 0xffffffffu && g_route[mark_idx(2u)].pad[1] == 2u);
    sim_fps10 = 270u;
    g_rem_mode = 0u;
    printf("test_remote_pad: game-state markers: recorded at 2..3 s after a change, same timing on time, a loading 20 s "
           "longer waited %u ms, 10 s shorter jumped, a state that never came ended the route, a hold across a marker, "
           "no marker for flicker: OK\n", waited_b);
    printf("test_remote_pad: %u events for 3 s of pad, replay within the dead band and to the recorded length, a press "
           "inside one read, one controller, poll source, full buffer, route file checks: OK\n", n);
    return 0;
}
'''

OUT.mkdir(parents=True, exist_ok=True)
cf = OUT / "remote_pad.c"
cf.write_text(C, encoding="utf-8")
bc = OUT / "remote_pad.bc"
subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-w", "-emit-llvm", "-c", str(cf), "-o", str(bc)],
               check=True)
subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], check=True)
