// profile.c - see profile.h. Format v1 (little-endian), REPORT_NOTIFY.txt "profile format v1":
//   file    = "VCFGPRF1" record*
//   record  = u32 type, u32 len (payload bytes, a multiple of 4), payload
//   TEXT    = u64 t_us, char text[len - 8] (NUL padded)
//   SUBMITS = u32 round, u32 frame, u32 n, u32 cut, n x { u64 addr, u32 bytes, u16 call, u16 entry }
//   CHUNK   = u64 addr, u32 kind, u32 frame, u32 round, u16 call, u16 entry, u32 ndw, u32 data[ndw], u32 flags
//   END     = u64 t_us, char reason[]
#include "profile.h"
#include "probe_guard.h"   // crashfix: every read of game memory below runs under a fault guard
#include "../../overlay/vcfg_build.h"
#include <string.h>
#include <stdio.h>
#ifndef PROF_HOST
#include "plugin_common.h"
static uint64_t prof_now(void) { return sceKernelGetProcessTime(); }
#define PROF_DIR "/data/bb_probe"
static int prof_flag_read(char *b, int cap)
{
    int n = -1, fd = sceKernelOpen(PROF_DIR "/profile", 0, 0);
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, (size_t)cap); sceKernelClose(fd); }
    return n;
}
static int prof_open_file(const char *path, const char *old)
{
    sceKernelUnlink(old);
    rename(path, old);
    return sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
}
static int prof_write(int fd, const void *p, size_t n) { return (int)sceKernelWrite(fd, p, n); }
static void prof_close(int fd) { sceKernelClose(fd); }
#else
uint64_t prof_now(void);
int prof_flag_read(char *b, int cap);
int prof_open_file(const char *path, const char *old);
int prof_write(int fd, const void *p, size_t n);
void prof_close(int fd);
#define PROF_DIR "/data/bb_probe"
#endif

// A second instance of this writer (evpack_rounds.c: the evidence pack, evpack.h) includes this file with PROF_I_EVR
// and its own public names: own file / cap / rounds (runtime), memory attached only while it runs (FlexibleMemory), and a
// cross-round dedupe of unchanged chunks (SAME records). Every knob defaults to the profile: built alone this file is the
// profile exactly as before.
#ifndef PROF_I_CAP
#define PROF_I_CAP    PROF_CAP
#endif
#ifndef PROF_I_ROUNDS
#define PROF_I_ROUNDS PROF_ROUNDS
#endif
#ifndef PROF_I_MAGIC
#define PROF_I_MAGIC  PROF_MAGIC
#endif
#ifndef PROF_I_PON0
#define PROF_I_PON0   1
#endif

#define P_TYPE(h)  ((h) >> 30)
#define P_COUNT(h) (((h) >> 16) & 0x3FFFu)
#define P_OP(h)    (((h) >> 8) & 0xFFu)

// ---------------------------------------------------------------------------------------------------------------
// game thread
static volatile int g_pon = PROF_I_PON0;   // 0 = off (flag) / closed: nothing at all
static volatile int g_parm = 0;       // a capture wants the entry lists
static struct { prof_ent_t e[PROF_MAXE]; uint32_t n, ents, calls, cut; uint64_t dw; } g_pc;
static struct { volatile uint32_t seq; prof_ent_t e[PROF_MAXE]; uint32_t n, calls, cut, frame; } g_pub;
static volatile uint32_t g_pframe = 0, g_plk = 0, g_pcont = 0;   // g_plk: submits from several threads (try-lock)
static volatile uint32_t g_phist[4];                             // recent per-frame entry counts (4-frame window)
static struct { uint32_t frames, cmin, cmax, emax, hc[64], hdw[32]; uint64_t dwmin, dwmax, dwsum; } g_pst;

void prof_submit(uint32_t count, void *const dcb[], const uint32_t *dcbSz)
{
    if (!g_pon || !dcb || !dcbSz) return;
    if (__atomic_exchange_n(&g_plk, 1u, __ATOMIC_ACQUIRE)) { g_pcont++; return; }   // never wait on the game thread
    g_pc.calls++;
    g_pc.ents += count;
    for (uint32_t i = 0; i < count; i++) {
        g_pc.dw += dcbSz[i] / 4u;
        if (!g_parm) continue;
        if (g_pc.n < PROF_MAXE) {
            prof_ent_t *e = &g_pc.e[g_pc.n++];
            e->a = (uint64_t)(uintptr_t)dcb[i]; e->bytes = dcbSz[i]; e->call = (uint16_t)(g_pc.calls - 1u); e->entry = (uint16_t)i;
        } else g_pc.cut++;
    }
    __atomic_store_n(&g_plk, 0u, __ATOMIC_RELEASE);
}

void prof_flip(void)
{
    if (!g_pon) return;
    if (__atomic_exchange_n(&g_plk, 1u, __ATOMIC_ACQUIRE)) { g_pcont++; return; }
    if (g_pc.calls) {   // statistics of this frame
        uint32_t c = g_pc.calls;
        uint32_t en = g_pc.ents < PROF_MAXE ? g_pc.ents : PROF_MAXE;
        __atomic_store_n(&g_phist[g_pframe & 3u], en, __ATOMIC_RELAXED);
        if (!g_pst.frames || c < g_pst.cmin) g_pst.cmin = c;
        if (c > g_pst.cmax) g_pst.cmax = c;
        if (g_pc.n > g_pst.emax) g_pst.emax = g_pc.n;
        g_pst.hc[c < 63u ? c : 63u]++;
        uint32_t lg = 0; uint64_t d = g_pc.dw; while (d > 1u && lg < 31u) { d >>= 1; lg++; }
        g_pst.hdw[lg]++;
        if (!g_pst.frames || g_pc.dw < g_pst.dwmin) g_pst.dwmin = g_pc.dw;
        if (g_pc.dw > g_pst.dwmax) g_pst.dwmax = g_pc.dw;
        g_pst.dwsum += g_pc.dw;
        g_pst.frames++;
    }
    if (g_parm && g_pc.n) {   // publish (seqlock: odd while writing)
        __atomic_add_fetch(&g_pub.seq, 1u, __ATOMIC_ACQ_REL);
        memcpy(g_pub.e, g_pc.e, g_pc.n * sizeof(prof_ent_t));
        g_pub.n = g_pc.n; g_pub.calls = g_pc.calls; g_pub.cut = g_pc.cut; g_pub.frame = g_pframe;
        __atomic_add_fetch(&g_pub.seq, 1u, __ATOMIC_ACQ_REL);
    }
    g_pframe++;
    g_pc.n = 0; g_pc.ents = 0; g_pc.calls = 0; g_pc.cut = 0; g_pc.dw = 0;
    __atomic_store_n(&g_plk, 0u, __ATOMIC_RELEASE);
}

// ---------------------------------------------------------------------------------------------------------------
// IO thread
static int g_pst8 = 0;                // 0 not open, 1 open, 2 off / closed
static int g_pfd = -1;
static uint32_t g_pbytes = 0;
static int (*g_prd)(const void *p, size_t n) = NULL;
static uint32_t g_pgame = 0;          // the largest game frame (draws) a scan saw
static uint64_t g_popen_t = 0;
#ifdef PROF_I_EVR
// evpack: the large tables live in a block mapped only while the pack runs (prof_i_attach); NULL = no rounds
static struct { uint64_t a; uint32_t ndw; uint8_t kind, depth; } *g_pq = NULL;
#else
static struct { uint64_t a; uint32_t ndw; uint8_t kind, depth; } g_pq[PROF_MAXP];
#endif
static uint32_t g_pqn = 0, g_pqi = 0, g_pqc = 0;   // g_pqc: the constant-buffer pass (v2 camera)
#ifdef PROF_I_EVR
static uint64_t *g_pseen = NULL;
#else
static uint64_t g_pseen[PROF_SEEN];
#endif
static struct { uint64_t a, bytes; char desc[112]; } g_ptg[PROF_TGT_N];
static uint32_t g_ptgn = 0;
static uint32_t g_round = 0, g_next = 0, g_rgoal = 0, g_rdcb = 0, g_rmiss = 0;
static uint32_t g_rframe = ~0u, g_lastf = ~0u, g_tdone = 0, g_tblk = 0;
#ifdef PROF_I_EVR
static uint32_t *g_sh = NULL, *g_stage = NULL;
#define PROF_I_DD 4096u               // cross-round dedupe slots: {addr, ndw, hash} of single-slice chunks already written
static struct { uint64_t a; uint32_t ndw, hash; } *g_pdd = NULL;
#else
static uint32_t g_sh[0x400];          // SH register shadow of the parse (user-data pointers are often split in 2 writes)
static uint32_t g_stage[4096];        // 16 KB staging
#endif
static uint8_t g_wbuf[PROF_WBUF_SZ];  // 16 KB write buffer before sceKernelWrite
static uint32_t g_wlen = 0;
static uint64_t g_wflush_t = 0;

void prof_set_readable(int (*fn)(const void *p, size_t n)) { g_prd = fn; }
int prof_enabled(void) { return g_pon && g_pst8 != 2; }
void prof_game_frame(uint32_t draws) { if (draws > g_pgame) g_pgame = draws; }

static int prof_room(uint32_t n) { return g_pst8 == 1 && g_pbytes + n + 64u <= PROF_I_CAP; }
static void prof_flush(void)
{
    if (g_pfd >= 0 && g_wlen) prof_write(g_pfd, g_wbuf, g_wlen);
    g_wlen = 0;
}
static void prof_raw(const void *p, uint32_t n)
{
    if (g_pfd < 0 || !n) return;
    g_pbytes += n;
    const uint8_t *s = (const uint8_t *)p;
    while (n) {
        if (!g_wlen && n >= PROF_WBUF_SZ) {
            prof_write(g_pfd, s, PROF_WBUF_SZ);
            s += PROF_WBUF_SZ;
            n -= PROF_WBUF_SZ;
            continue;
        }
        uint32_t m = PROF_WBUF_SZ - g_wlen;
        if (m > n) m = n;
        memcpy(g_wbuf + g_wlen, s, m);
        g_wlen += m;
        s += m;
        n -= m;
        if (g_wlen == PROF_WBUF_SZ) prof_flush();
    }
}
static void prof_rec(uint32_t type, uint32_t len) { uint32_t h[2] = { type, len }; prof_raw(h, 8); }

static void prof_text_t(uint32_t type, const char *s)
{
    size_t n = strlen(s), pad = (4u - ((n + 8u) & 3u)) & 3u;
    if (!prof_room((uint32_t)(n + 24u))) return;
    uint64_t t = prof_now();
    prof_rec(type, (uint32_t)(8u + n + pad));
    prof_raw(&t, 8); prof_raw(s, (uint32_t)n);
    static const char z[4] = { 0, 0, 0, 0 };
    prof_raw(z, (uint32_t)pad);
}
void prof_text(const char *line) { if (line && line[0]) prof_text_t(PROF_R_TEXT, line); }

void prof_target(uint64_t addr, uint64_t bytes, const char *desc)
{
    if (!addr || !bytes) return;
    for (uint32_t i = 0; i < g_ptgn; i++) if (g_ptg[i].a == addr) return;
    if (g_ptgn >= PROF_TGT_N) return;
    g_ptg[g_ptgn].a = addr; g_ptg[g_ptgn].bytes = bytes;
    snprintf(g_ptg[g_ptgn].desc, sizeof(g_ptg[0].desc), "%s", desc ? desc : "");
    g_ptgn++;
}

static int prof_seen(uint64_t a)   // dedupe of IBs / tables per round
{
    uint32_t h = (uint32_t)(((a >> 2) * 0x9E3779B97F4A7C15ull) >> 51);   // 13 bits
    for (int i = 0; i < 32; i++) {
        uint32_t j = (h + (uint32_t)i) & (PROF_SEEN - 1u);
        if (g_pseen[j] == a) return 1;
        if (!g_pseen[j]) { g_pseen[j] = a; return 0; }
    }
    return 1;   // full: treat as seen (bounded)
}
static void prof_push(uint64_t a, uint32_t ndw, int kind, int depth)
{
    if (!a || (a & 3u) || a < 0x100000ull || a >= (1ull << 47) || !ndw || g_pqn >= PROF_MAXP) return;
    if (prof_seen(a)) return;
    g_pq[g_pqn].a = a; g_pq[g_pqn].ndw = ndw; g_pq[g_pqn].kind = (uint8_t)kind; g_pq[g_pqn].depth = (uint8_t)depth;
    g_pqn++;
}

// v2 camera (CAMCB): a buffer resource V# of a constant buffer. Word 1 carries the stride in bits 16..29, so the old
// "8-byte pointer < 2^47" test never took one. Accepted: type 0 (buffer), data format 1..14, no swizzle / tiling bits,
// base_hi 16 bits, 64 .. 4096 bytes (num_records x stride, stride 0 = bytes): constant buffers, not vertex / index data.
int prof_vsharp_cb(const uint32_t w[4], uint64_t *base, uint32_t *ndw)
{
    if ((w[3] >> 30) != 0u) return 0;                                   // TYPE: buffer
    uint32_t dfmt = (w[3] >> 15) & 0xFu;
    if (dfmt < 1u || dfmt > 14u) return 0;
    if ((w[3] >> 23) & 1u) return 0;                                    // ADD_TID_ENABLE (bit 29 is MTYPE: GNM CBs set it,
                                                                        // e.g. w3 0x20077fac, so the review's 0x49 mask is not used)
    if (w[1] >> 30) return 0;                                           // cache swizzle / swizzle enable
    for (int c = 0; c < 4; c++) { uint32_t sel = (w[3] >> (3 * c)) & 7u; if (sel == 2u || sel == 3u) return 0; }
    uint64_t b = ((uint64_t)(w[1] & 0xFFFu) << 32) | (w[0] & ~3u);   // CAMLIVE: 44-bit GNM buffer VA (w1[15:12] MTYPE)
    uint32_t stride = (w[1] >> 16) & 0x3FFFu;
    uint64_t bytes = (uint64_t)w[2] * (stride ? stride : 1u);
    if (bytes < 64u || bytes > 4096u || b < 0x100000ull || b >= (1ull << 47)) return 0;
    *base = b;
    *ndw = bytes > PROF_CB_DW * 4u ? PROF_CB_DW : (uint32_t)((bytes + 3u) >> 2);
    return 1;
}

typedef struct {
    uint32_t rem, idx, nb, t, op, sh_off, ib[3];
    int depth, stop;
} prof_pstate_t;

// stream PM4 parse over copied g_stage slices only (never re-reads live game memory)
static void prof_parse_chunk(prof_pstate_t *ps, const uint32_t *p, uint32_t n, uint32_t after)
{
    if (ps->stop) return;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t w = p[i];
        if (!ps->rem) {
            uint32_t t = P_TYPE(w);
            if (t == 2u) continue;
            uint32_t pn = (t == 3u && P_OP(w) == 0x10u && P_COUNT(w) == 0x3FFFu) ? 1u : P_COUNT(w) + 2u;
            if ((t != 3u && t != 0u) || pn > (n - i) + after) { ps->stop = 1; return; }
            uint32_t op = P_OP(w);
            if (t == 3u && ((op >= 0x24u && op <= 0x2Eu) || op == 0x30u || op == 0x35u || op == 0x38u ||
                            op == 0x9Cu || op == 0x9Du || op == 0x15u || op == 0x16u)) {   // draw / dispatch
                static const uint32_t ud[7] = { 0x00Cu, 0x04Cu, 0x08Cu, 0x0CCu, 0x10Cu, 0x14Cu, 0x240u };   // PS VS GS ES HS LS CS
                for (int s = 0; s < 7; s++)
                    for (uint32_t k = 0; k + 1u < 16u; k++) {
                        uint64_t a = (uint64_t)g_sh[ud[s] + k] | ((uint64_t)g_sh[ud[s] + k + 1u] << 32);
                        if (!(a & 3u) && a >= 0x100000ull && a < (1ull << 47)) prof_push(a, PROF_TBL_DW, PROF_K_TABLE, ps->depth + 1);
                        uint64_t cb; uint32_t cn;   // v2 camera: an inline constant-buffer V# in user data
                        if (k + 3u < 16u && prof_vsharp_cb(&g_sh[ud[s] + k], &cb, &cn)) prof_push(cb, cn, PROF_K_TABLE, 3);
                    }
            }
            if (pn == 1u) continue;
            ps->t = t; ps->op = op; ps->nb = pn - 1u; ps->rem = pn - 1u; ps->idx = 0;
            continue;
        }
        if (ps->t == 3u && ps->op == 0x76u && ps->nb >= 2u) {                       // SET_SH_REG
            if (ps->idx == 0) ps->sh_off = w & 0xFFFFu;
            else if (ps->sh_off + ps->idx - 1u < 0x400u) g_sh[ps->sh_off + ps->idx - 1u] = w;
        } else if (ps->t == 3u && ps->op == 0x3Fu && ps->nb >= 3u && ps->depth < 2) {   // INDIRECT_BUFFER
            if (ps->idx < 3u) ps->ib[ps->idx] = w;
            if (ps->idx == 2u) {
                uint64_t a = (uint64_t)(ps->ib[0] & ~3u) | ((uint64_t)(ps->ib[1] & 0xFFFFu) << 32);
                // v2 camera: a CHAIN IB (bit 20) continues the same level (as pm4scan.c), it does not nest
                int chain = (int)((ps->ib[2] >> 20) & 1u);
                prof_push(a, ps->ib[2] & 0xFFFFFu, PROF_K_IB, chain ? (ps->depth ? ps->depth : 1) : ps->depth + 1);
            }
        }
        ps->idx++;
        ps->rem--;
    }
}

#ifdef PROF_I_EVR
// FNV-1a over 32-bit words, continued from h (2166136261 to start; tools/evpack_read.py computes the same over a
// CHUNK's data)
static uint32_t prof_i_hash(uint32_t h, const uint32_t *w, uint32_t n)
{
    for (uint32_t i = 0; i < n; i++) h = (h ^ w[i]) * 16777619u;
    return h;
}
// the hash of a chunk larger than one slice, read in place (each slice g_prd-checked first; only hashed, never
// parsed); 0 = a slice is not readable (no dedupe)
typedef struct { const uint32_t *src; uint32_t n, h; } prof_hl_t;
static void prof_i_hash_fn(void *a)   // under vcfg_probe_call: the page can vanish after g_prd said yes
{
    prof_hl_t *c = (prof_hl_t *)a;
    const volatile uint32_t *v = (const volatile uint32_t *)c->src;
    uint32_t h = c->h;
    for (uint32_t i = 0; i < c->n; i++) h = (h ^ v[i]) * 16777619u;
    c->h = h;
}
static uint32_t prof_i_hash_live(const uint32_t *src, uint32_t ndw)
{
    uint32_t h = 2166136261u;
    for (uint32_t o = 0; o < ndw; o += 4096u) {
        uint32_t n = ndw - o < 4096u ? ndw - o : 4096u;
        if (!g_prd(src + o, (size_t)n * 4u)) return 0;
        prof_hl_t c = { src + o, n, h };
        if (!vcfg_probe_call(prof_i_hash_fn, &c)) return 0;   // faulted mid-hash: no dedupe
        h = c.h;
    }
    return h ? h : 1u;
}
static uint32_t prof_i_slot(uint64_t a, uint32_t ndw, int put)
{
    uint32_t j0 = (uint32_t)(((a >> 2) * 0x9E3779B97F4A7C15ull) >> 52) & (PROF_I_DD - 1u);
    for (uint32_t i = 0; i < 16u; i++) {
        uint32_t j = (j0 + i) & (PROF_I_DD - 1u);
        if ((g_pdd[j].a == a && g_pdd[j].ndw == ndw) || (put && !g_pdd[j].a)) return j;
    }
    return ~0u;   // not there / full
}
// 1 = the same (address, size, content) was written in full before: a SAME record now
static int prof_i_dd_find(uint64_t a, uint32_t ndw, uint32_t hsh)
{
    uint32_t j = prof_i_slot(a, ndw, 0);
    return hsh && j != ~0u && g_pdd[j].hash == hsh;
}
static void prof_i_dd_put(uint64_t a, uint32_t ndw, uint32_t hsh)
{
    uint32_t j = prof_i_slot(a, ndw, 1);
    if (j == ~0u) return;
    g_pdd[j].a = a; g_pdd[j].ndw = ndw; g_pdd[j].hash = hsh;
}
#endif

// post-slice sample of the source against g_stage, under vcfg_probe_call (diff = 1: changed)
typedef struct { const uint32_t *src, *stage; uint32_t n, diff; } prof_cmp_t;
static void prof_cmp_fn(void *a)
{
    prof_cmp_t *c = (prof_cmp_t *)a;
    const volatile uint32_t *vsrc = (const volatile uint32_t *)c->src;
    uint32_t n = c->n, step = n > 16u ? (n + 15u) / 16u : 1u;
    for (uint32_t k = 0; k < n; k += step)
        if (vsrc[k] != c->stage[k]) { c->diff = 1; return; }
    if (vsrc[n - 1u] != c->stage[n - 1u]) c->diff = 1;
}

// copy ndw dwords at a into a CHUNK record via <= 16 KB slices; g_prd checked right before each slice, parsed from g_stage.
// Flags: PROF_F_CHANGED if a g_prd-guarded post-slice sample differs from g_stage; PROF_F_CUT if capped or unmapped mid-copy
// crashfix: g_prd and the read are not atomic (the game decommits / re-protects pages while it streams), so every read
// of src (first slice, later slices, the sample) runs under vcfg_probe_copy / vcfg_probe_call: a fault there is
// recovered by the crash handler and counts as unmapped (no record yet: 0; mid-copy: PROF_F_CUT; sample: CHANGED)
static volatile uint32_t g_pfault = 0;   // prof_copy source reads that faulted (recovered by the probe guard)
static int prof_pcopy(void *d, const void *s, size_t n)
{
    if (vcfg_probe_copy(d, s, n)) return 1;
    __atomic_add_fetch(&g_pfault, 1u, __ATOMIC_RELAXED);
    return 0;
}

static int prof_copy(uint64_t a, uint32_t ndw, int kind, uint16_t call, uint16_t entry, int depth)
{
    if (!g_prd || !ndw || (a & 3u)) return 0;
    uint32_t flags = 0;
    if (ndw > PROF_IB_MAX) { ndw = PROF_IB_MAX; flags |= PROF_F_CUT; }
    if (!prof_room(ndw * 4u + 40u)) return 0;
#ifdef PROF_I_EVR
    if (g_pbytes + ndw * 4u + 40u + PROF_I_RESERVE > PROF_I_CAP) return 0;   // evpack: the previews' room stays free
#endif
    const uint32_t *src = (const uint32_t *)(uintptr_t)a;
    uint32_t n0 = ndw < 4096u ? ndw : 4096u;
    if (!g_prd(src, (size_t)n0 * 4u) || !prof_pcopy(g_stage, src, (size_t)n0 * 4u)) return 0;
    int same = 0;
    uint32_t hsh = 0, hw = 2166136261u;
    (void)hw;   // only read under PROF_I_EVR
#ifdef PROF_I_EVR
    // evpack: a chunk whose address, size and content were already written in full in an earlier round becomes a
    // 36-byte SAME record (the reader takes the data from that CHUNK); it is still copied slice by slice and parsed
    // for what it references. One slice: hashed from g_stage; larger: hashed in place first (reads only)
    if (g_pdd) {
        hsh = ndw <= 4096u ? prof_i_hash(2166136261u, g_stage, ndw) : prof_i_hash_live(src, ndw);
        same = prof_i_dd_find(a, ndw, hsh);
    }
#endif
    if (same) prof_rec(PROF_R_SAME, 36u);
    else prof_rec(PROF_R_CHUNK, 28u + ndw * 4u + 4u);
    struct { uint64_t a; uint32_t kind, frame, round; uint16_t call, entry; uint32_t ndw; } h =
        { a, (uint32_t)kind, g_rframe, g_round, call, entry, ndw };
    prof_raw(&h, 28);
    prof_pstate_t ps;
    memset(&ps, 0, sizeof(ps));
    ps.depth = depth;
    int cut_mid = 0;
    for (uint32_t o = 0; o < ndw; o += 4096u) {
        uint32_t n = ndw - o < 4096u ? ndw - o : 4096u;
        if (o > 0) {
            if (cut_mid || !g_prd(src + o, (size_t)n * 4u) || !prof_pcopy(g_stage, src + o, (size_t)n * 4u)) {
                cut_mid = 1;
                flags |= PROF_F_CUT;
                memset(g_stage, 0, (size_t)n * 4u);
            }
        }
        if (!cut_mid) {
#ifdef PROF_HOST
            { extern void prof_host_mid(void); prof_host_mid(); }   // test hook: rewrite or unmap between copy and check
#endif
            if (!(flags & PROF_F_CHANGED)) {
                prof_cmp_t cs = { src + o, g_stage, n, 0u };
                if (!g_prd(src + o, (size_t)n * 4u) || !vcfg_probe_call(prof_cmp_fn, &cs) || cs.diff)
                    flags |= PROF_F_CHANGED;
            }
            if (!(flags & PROF_F_CHANGED)) {
                if (kind == PROF_K_DCB || kind == PROF_K_IB)
                    prof_parse_chunk(&ps, g_stage, n, ndw - o - n);
                else if (kind == PROF_K_TABLE && depth <= 2 && o == 0) {   // nested tables (EUD) + CB V# from g_stage
                    for (uint32_t k = 0; k + 1u < n && k + 1u < 32u; k += 2u) {
                        uint64_t ta = (uint64_t)g_stage[k] | ((uint64_t)g_stage[k + 1u] << 32);
                        if (!(ta & 7u) && ta >= 0x100000ull && ta < (1ull << 47)) prof_push(ta, PROF_TBL_DW, PROF_K_TABLE, depth + 1);
                    }
                    for (uint32_t k = 0; k + 3u < n; k += 4u) {   // v2 camera: constant-buffer V# in the table (depth 3: leaf)
                        uint64_t cb; uint32_t cn;
                        if (prof_vsharp_cb(&g_stage[k], &cb, &cn)) prof_push(cb, cn, PROF_K_TABLE, 3);
                    }
                }
            }
        }
        if (!same) {
            prof_raw(g_stage, n * 4u);
#ifdef PROF_I_EVR
            if (g_pdd) hw = prof_i_hash(hw, g_stage, n);
#endif
        }
    }
#ifdef PROF_I_EVR
    if (!same && g_pdd) prof_i_dd_put(a, ndw, hw);   // the hash of what was written (the reader's)
#endif
    if (same) prof_raw(&hsh, 4);
    prof_raw(&flags, 4);
    return 1;
}

static void prof_end(const char *why)
{
    if (g_pst8 != 1) return;
    char s[160];
    prof_stats(s, sizeof(s));
    prof_text(s);
    g_pbytes = 0;   // room for the END record
    prof_text_t(PROF_R_END, why);
    prof_flush();
    prof_close(g_pfd); g_pfd = -1; g_pst8 = 2; g_parm = 0;
}

static void prof_i_quiesce_core(void)
{
    __atomic_store_n(&g_pon, 0, __ATOMIC_RELEASE);
    g_parm = 0;
    while (__atomic_exchange_n(&g_plk, 1u, __ATOMIC_ACQUIRE)) {}
    __atomic_store_n(&g_plk, 0u, __ATOMIC_RELEASE);
}

#ifndef PROF_I_EVR
// crashfix: FG is inert this boot (LADDER classic_refused / scan_only / classic_memo): the copier has no use and its reads
// of game memory are a crash risk, so it ends for the rest of the boot (an open file gets its END record). IO thread.
void prof_stop(const char *why)
{
    prof_i_quiesce_core();   // g_pon 0, g_parm 0, then the game thread's try-lock is taken once and released
    if (g_pst8 == 1) prof_end(why && why[0] ? why : "stopped");
    g_pst8 = 2;
}
#endif

size_t prof_stats(char *out, size_t cap)
{
    int k = snprintf(out, cap, "STATS frames %u, submit calls / frame %u..%u, entries recorded max %u, contended %u, dw / "
                     "frame %llu..%llu (avg %llu), faults guard %u copy %u | calls hist:", g_pst.frames, g_pst.cmin, g_pst.cmax, g_pst.emax,
                     g_pcont, (unsigned long long)g_pst.dwmin, (unsigned long long)g_pst.dwmax,
                     (unsigned long long)(g_pst.frames ? g_pst.dwsum / g_pst.frames : 0), vcfg_probe_hits(),
                     __atomic_load_n(&g_pfault, __ATOMIC_RELAXED));
    size_t o = k > 0 ? (size_t)k : 0;
    for (uint32_t c = 0; c < 64u && o + 12u < cap; c++)
        if (g_pst.hc[c]) { k = snprintf(out + o, cap - o, " %u:%u", c, g_pst.hc[c]); if (k > 0) o += (size_t)k; }
    return o;
}

static volatile int g_pflush_req = 0;

void prof_flush_now(void)
{
    __atomic_store_n(&g_pflush_req, 1, __ATOMIC_RELEASE);
    if (g_pst8 == 1 && g_pfd >= 0 && g_wlen) {
        prof_flush();
        g_wflush_t = prof_now();
    }
}

void prof_io_tick(const char *title, const char *ver, uint64_t now)
{
    if (!g_pon || g_pst8 == 2) return;
    uint64_t t0 = prof_now();
#ifdef PROF_I_EVR
    (void)title; (void)ver;
    if (g_pst8 == 0) return;   // opened by prof_i_open only
#else
    if (g_pst8 == 0) {
        if (!title || !title[0] || !strncmp(title, "UNKNOWN", 7)) return;
        if (!g_popen_t) g_popen_t = now;
        if ((!ver || !ver[0]) && now - g_popen_t < 30000000ull) return;   // the version from gv (30 s at most)
        char b[32];
        int n = prof_flag_read(b, (int)sizeof(b) - 1);
        if (n > 0) {
            b[n] = 0;
            for (int i = 0; b[i]; i++) if (b[i] >= 'A' && b[i] <= 'Z') b[i] = (char)(b[i] - 'A' + 'a');
            if (strstr(b, "off")) { g_pon = 0; g_pst8 = 2; return; }
        }
        char path[112], old[120];
        snprintf(path, sizeof(path), PROF_DIR "/profile-%s-%s.bin", title, ver && ver[0] ? ver : "unknown");
        snprintf(old, sizeof(old), PROF_DIR "/profile-%s-%s.old.bin", title, ver && ver[0] ? ver : "unknown");
        g_pfd = prof_open_file(path, old);
        if (g_pfd < 0) { g_pon = 0; g_pst8 = 2; return; }
        g_pst8 = 1;
        g_wlen = 0;
        g_wflush_t = now;
        memset(g_pseen, 0, PROF_SEEN * sizeof(g_pseen[0]));
        g_rgoal = 0; g_rdcb = 0; g_rmiss = 0; g_tdone = 0; g_tblk = 0;
        prof_raw(PROF_MAGIC, 8);
        char t[200];
        snprintf(t, sizeof(t), "OPEN profile v2 title %s ver %s git %s boot %08x cap %u MB rounds %u",
                 title, ver && ver[0] ? ver : "?", VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(),
                 PROF_CAP >> 20, PROF_ROUNDS);
        prof_text(t);
    }
#endif
    int freq = __atomic_exchange_n(&g_pflush_req, 0, __ATOMIC_ACQ_REL);
    if (g_wlen && (freq || now - g_wflush_t >= 1000000ull)) { prof_flush(); g_wflush_t = now; }
#ifdef PROF_I_EVR
    if (!g_pq) return;   // no memory attached: text and records only
    if (g_round < PROF_I_ROUNDS && g_pbytes + PROF_I_RESERVE > PROF_I_CAP) {   // room kept for the previews
        char t[160];
        snprintf(t, sizeof(t), "ROUNDS stopped at round %u: %u bytes + %u kept for the previews > cap %u", g_round,
                 g_pbytes, (unsigned)PROF_I_RESERVE, (unsigned)PROF_I_CAP);
        prof_text(t);
        g_round = PROF_I_ROUNDS;
        g_parm = 1;   // 'CAPTURE done' below
    }
#else
    if (g_pbytes + (1u << 20) > PROF_CAP) { prof_end("cap reached"); return; }
#endif
    if (g_round >= PROF_I_ROUNDS) { if (g_parm) { g_parm = 0; prof_text("CAPTURE done"); prof_flush(); } return; }
    if (g_pgame < 64u || !g_prd) { g_parm = 0; return; }   // gameplay only (a game-size scan seen)
    g_parm = 1;
    if (g_rgoal == 0 || g_next < g_rgoal) {   // latest published frame for round start / DCB capture
        uint32_t s1 = __atomic_load_n(&g_pub.seq, __ATOMIC_ACQUIRE);
        if (s1 & 1u) return;
        static prof_ent_t e[PROF_MAXE];
        if (g_rgoal) { g_lastf = g_pub.frame; goto latched; }   // v2 camera: entries latched at the round start (one
                                                                // frame); frames published meanwhile count as seen
        uint32_t n = g_pub.n, fr = g_pub.frame, cut = g_pub.cut;
        if (n > PROF_MAXE) return;
        memcpy(e, g_pub.e, n * sizeof(prof_ent_t));
        if (__atomic_load_n(&g_pub.seq, __ATOMIC_ACQUIRE) != s1 || !n) return;
        if (fr == g_lastf) return;
        g_lastf = fr;
        uint32_t wmax = n;
        for (uint32_t k = 0; k < 4u; k++) {
            uint32_t hk = __atomic_load_n(&g_phist[k], __ATOMIC_RELAXED);
            if (hk > wmax) wmax = hk;
        }
        if (g_rgoal == 0) {   // wait up to 3 frames if this frame dipped below recent max
            if (n < wmax && ++g_rmiss < 4u) return;
            g_rmiss = 0;
            g_rgoal = n;
            g_rdcb = 0;
            g_rframe = fr;
            uint32_t len = 16u + n * 16u;
            if (!prof_room(len)) { prof_end("cap reached"); return; }
            prof_rec(PROF_R_SUBMITS, len);
            uint32_t hd[4] = { g_round, fr, n, cut };
            prof_raw(hd, 16);
            prof_raw(e, n * 16u);
            memset(g_sh, 0, 0x400u * sizeof(g_sh[0]));
            g_pqc = 0;
        }
    latched:
        while (g_next < g_rgoal && prof_now() - t0 < PROF_BUDGET_US) {
            const prof_ent_t *x = &e[g_next++];
            if (prof_copy(x->a, x->bytes / 4u, PROF_K_DCB, x->call, x->entry, 0)) g_rdcb++;
        }
        if (g_next < g_rgoal) return;
    }
    // v2 camera: constant buffers (depth 3, <= 2 KB) first, before ring buffers on the CPU side move on: whenever an IB /
    // table queued some, they are copied before the next IB / table, all within the one tick budget
    for (;;) {
        while (g_pqc < g_pqn && prof_now() - t0 < PROF_BUDGET_US) {
            uint32_t i = g_pqc++;
            if (g_pq[i].depth != 3u || !g_pq[i].ndw) continue;
            prof_copy(g_pq[i].a, g_pq[i].ndw, g_pq[i].kind, 0xFFFFu, 0xFFFFu, g_pq[i].depth);
            g_pq[i].ndw = 0;   // done
        }
        if (g_pqc < g_pqn) return;                 // budget used up
        while (g_pqi < g_pqn && g_pq[g_pqi].depth == 3u) g_pqi++;   // constant buffers: copied above
        if (g_pqi >= g_pqn) break;
        if (prof_now() - t0 >= PROF_BUDGET_US) return;
        uint32_t i = g_pqi++;                      // one IB / table, then its constant buffers
        prof_copy(g_pq[i].a, g_pq[i].ndw, g_pq[i].kind, 0xFFFFu, 0xFFFFu, g_pq[i].depth);
    }
    while (g_tdone < g_ptgn && prof_now() - t0 < PROF_BUDGET_US) {   // candidate target blocks within shared tick budget
        uint32_t t = g_tdone, k = g_tblk++;
        if (k == 0) {
            char d[160];
            snprintf(d, sizeof(d), "TARGET %010llx bytes %llu round %u: %s", (unsigned long long)g_ptg[t].a,
                     (unsigned long long)g_ptg[t].bytes, g_round, g_ptg[t].desc);
            prof_text(d);
        }
        uint64_t off = g_ptg[t].bytes / PROF_TGT_BLK * k;
        off &= ~(uint64_t)(PROF_TGT_BB - 1u);
        prof_copy(g_ptg[t].a + off, PROF_TGT_BB / 4u, PROF_K_TARGET, (uint16_t)t, (uint16_t)k, 0);
        if (g_tblk >= PROF_TGT_BLK) { g_tdone++; g_tblk = 0; }
    }
    if (g_tdone < g_ptgn) return;
    char s[96];
    snprintf(s, sizeof(s), "ROUND %u done: %u entries, %u IBs / tables, %u targets, %u bytes so far", g_round, g_rdcb,
             g_pqn, g_ptgn, g_pbytes);
    prof_text(s);
    memset(g_pseen, 0, PROF_SEEN * sizeof(g_pseen[0]));
    g_round++; g_next = 0; g_rgoal = 0; g_rdcb = 0; g_rmiss = 0; g_pqn = 0; g_pqi = 0; g_pqc = 0; g_tdone = 0; g_tblk = 0;
    if (g_round >= PROF_I_ROUNDS) { g_parm = 0; prof_text("CAPTURE done"); prof_flush(); }
}

// ---------------------------------------------------------------------------------------------------------------
// v2: records of other modules (gvpairs.h), IO thread, synchronous open .. put .. close
static uint32_t g_precl = 0;   // bytes still due in the open record
int prof_rec_open(uint32_t type, uint32_t len)
{
    if (g_precl || (len & 3u) || !prof_room(len + 8u)) return 0;
    prof_rec(type, len);
    g_precl = len;
    return 1;
}
void prof_rec_put(const void *p, uint32_t n)
{
    if (n > g_precl) n = g_precl;
    prof_raw(p, n);
    g_precl -= n;
}
void prof_rec_close(void)
{
    static const uint8_t z[256];
    while (g_precl) { uint32_t n = g_precl < 256u ? g_precl : 256u; prof_raw(z, n); g_precl -= n; }
}

#ifdef PROF_I_EVR
// ---------------------------------------------------------------------------------------------------------------
// evpack instance API (evpack_rounds.c). IO thread only, except prof_i_quiesce's wait for the game thread's try-lock.
size_t prof_i_mem_need(void)
{
    return (size_t)PROF_MAXP * sizeof(g_pq[0]) + (size_t)PROF_SEEN * 8u + 0x400u * 4u + 4096u * 4u +
           (size_t)PROF_I_DD * sizeof(g_pdd[0]);
}
// blk: prof_i_mem_need() bytes (zeroed here), NULL = detach (rounds off). Only while the game thread is quiet (g_pon 0).
void prof_i_attach(void *blk)
{
    if (!blk) { g_pq = NULL; g_pseen = NULL; g_sh = NULL; g_stage = NULL; g_pdd = NULL; return; }
    uint8_t *b = (uint8_t *)blk;
    memset(b, 0, prof_i_mem_need());
    g_pq = (void *)b;                      b += (size_t)PROF_MAXP * sizeof(g_pq[0]);
    g_pseen = (uint64_t *)(void *)b;       b += (size_t)PROF_SEEN * 8u;
    g_sh = (uint32_t *)(void *)b;          b += 0x400u * 4u;
    g_stage = (uint32_t *)(void *)b;       b += 4096u * 4u;
    g_pdd = (void *)b;
}
// the game thread stops touching this instance: g_pon 0, then the try-lock is taken once (held for microseconds by a
// submit / flip in progress) and released
void prof_i_quiesce(void) { prof_i_quiesce_core(); }
// a new file: every capture state reset (rounds, queues, targets, statistics), magic + OPEN line; 1 = open
int prof_i_open(const char *path, const char *old, const char *open_line)
{
    prof_i_quiesce();
    if (g_pfd >= 0) { prof_flush(); prof_close(g_pfd); g_pfd = -1; }
    g_pst8 = 0; g_pbytes = 0; g_wlen = 0; g_precl = 0;
    g_pqn = g_pqi = g_pqc = 0; g_ptgn = 0;
    g_round = g_next = g_rgoal = g_rdcb = g_rmiss = 0; g_rframe = ~0u; g_lastf = ~0u; g_tdone = g_tblk = 0;
    g_pgame = 0; g_pcont = 0;
    memset(&g_pst, 0, sizeof(g_pst));
    memset((void *)g_phist, 0, sizeof(g_phist));
    __atomic_store_n(&g_pub.seq, 0u, __ATOMIC_RELEASE);
    g_pc.n = g_pc.ents = g_pc.calls = g_pc.cut = 0; g_pc.dw = 0;
    if (g_pseen) memset(g_pseen, 0, PROF_SEEN * sizeof(g_pseen[0]));
    if (g_pdd) memset(g_pdd, 0, PROF_I_DD * sizeof(g_pdd[0]));
    g_pfd = prof_open_file(path, old);
    if (g_pfd < 0) { g_pst8 = 2; return 0; }
    g_pst8 = 1;
    g_wflush_t = prof_now();
    prof_raw(PROF_I_MAGIC, 8);
    if (open_line && open_line[0]) prof_text(open_line);
    prof_flush();
    __atomic_store_n(&g_pon, 1, __ATOMIC_RELEASE);   // the game thread may publish entry lists again
    return 1;
}
void prof_i_close(const char *why)
{
    prof_i_quiesce();
    prof_end(why);
}
int prof_i_is_open(void) { return g_pst8 == 1 && g_pfd >= 0; }
int prof_i_rounds_done(void) { return g_round >= PROF_I_ROUNDS; }
uint32_t prof_i_round(void) { return g_round; }
uint32_t prof_i_bytes(void) { return g_pbytes; }
#endif
