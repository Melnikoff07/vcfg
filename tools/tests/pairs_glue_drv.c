/* test_pairs.py part E: classic/source/gvpairs.h on the host. The gv.c helpers it uses (mk_v, mk_t_target, ts_eop)
   are cut out of gv.c by the test (@GVHELPERS@); everything else gv.c owns is a small stub here. A PM4 emulator runs
   each fragment the submit thread hands out: packet structure, SET_SH_REG / DISPATCH / EOP / WAIT_REG_MEM, and gvc8 /
   pcopy8 semantics (sample points, packing, V# bounds) over synthetic game surfaces of a camera that pans. */
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#define PROF_HOST 1
#include "profile.c"
void prof_host_mid(void) {}   // carbon-auth1 test hook (profile.c PROF_HOST)
#include "profile_pairs.c"
#include "pm4scan.h"
#include "pm4scan.c"
#include "gv.h"
extern double sin(double);
extern double floor(double);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define PROT_GPU_READ 0x10
#define GVW_GAME_DRAWS 128u
#define PKT3(op, nbody, st) (0xC0000000u | (((uint32_t)(nbody) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(st) << 1))
#define GVA(ptr) ((uint64_t)(uintptr_t)(ptr))
#define gvw_note(...) ((void)0)   /* gv.c macro (logfix VERDICT/SUMMARY in gvpairs.h); host glue: no-op */

/* ---- host stand-ins for the platform and for gv.c's own state */
static uint64_t tnow = 1000000;
uint64_t prof_now(void) { return tnow; }
static uint64_t sceKernelGetProcessTime(void) { return tnow; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *fo;
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; fo = fopen("@OUT@/glue_profile.bin", "wb"); return fo ? 3 : -1; }
int prof_write(int fd, const void *p, size_t n) { (void)fd; return (int)fwrite(p, 1, n, fo); }
void prof_close(int fd) { (void)fd; if (fo) fclose(fo); fo = 0; }
void lg(const char *fmt, ...) { va_list a; va_start(a, fmt); printf("  lg: "); vprintf(fmt, a); va_end(a); }
static const char *flag_pairs = NULL, *flag_full = NULL;
static FILE *pf_out; static const char *rd_text; static int rd_pos;
static int sceKernelOpen(const char *path, int flags, int mode)
{
    (void)mode;
    if (flags == 0) {
        const char *t = strstr(path, "/pairs_full") ? flag_full : strstr(path, "/pairs") ? flag_pairs : NULL;
        if (!t) return -1;
        rd_text = t; rd_pos = 0; return 10;
    }
    pf_out = fopen("@OUT@/glue_pairs.bin", "wb");
    return pf_out ? 11 : -1;
}
static int64_t sceKernelRead(int fd, void *b, size_t n)
{
    (void)fd; size_t l = strlen(rd_text + rd_pos); if (l > n) l = n; memcpy(b, rd_text + rd_pos, l); rd_pos += (int)l; return (int64_t)l;
}
static int64_t sceKernelWrite(int fd, const void *p, size_t n) { (void)fd; return (int64_t)fwrite(p, 1, n, pf_out); }
static int sceKernelClose(int fd) { if (fd == 11 && pf_out) { fclose(pf_out); pf_out = 0; } return 0; }
static int sceKernelUnlink(const char *p) { (void)p; return 0; }
static size_t flex_free = 400u << 20; static uint32_t maps = 0, unmaps = 0;
static void *map_raw[8]; static void *map_al[8];
int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = flex_free; return 0; }
static int32_t sceKernelMapFlexibleMemory(void **a, size_t len, int prot, int flags)
{
    (void)prot; (void)flags;
    void *r = malloc(len + 0x10000); if (!r) return -1;
    void *al = (void *)(((uintptr_t)r + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
    map_raw[maps & 7] = r; map_al[maps & 7] = al; maps++;
    *a = al; return 0;
}
static int sceKernelMunmap(void *a, size_t len)
{
    (void)len;
    for (int i = 0; i < 8; i++) if (map_al[i] == a) { free(map_raw[i]); map_al[i] = 0; unmaps++; return 0; }
    ASSERT(0 && "munmap of an unknown block");
    return -1;
}
static int g_gv_neo = 0;
static struct { uint32_t frames; } R;
static struct { int depth_ok; pm4_desc_t zcap, zd; uint64_t zaddr; uint32_t zw, zh; int zrev; } S;
static struct { volatile int ok; pm4_desc_t d; uint64_t addr; uint32_t w, h; } V;   /* gv's own (trusted) target */
static uint64_t g_disp[8]; static int g_ndisp = 2;
static uint32_t g_dw = 1920, g_dh = 1080;
static volatile uint32_t g_pd_flip_idx = 0, g_pd_dpitch = 1920, g_pd_dtile = 13, g_pd_dfmt = 10, g_pd_rate = 1000;
static uint8_t *g_gpu_ = (uint8_t *)(uintptr_t)0x7000000000ull; static uint32_t g_off_gvc8 = 0x9000;
uint32_t gv_rsrc_gvc8[2] = { 0x111, 0x222 };
static volatile int g_probe_idle = 0, g_scan_blocked = 0; static int g_gvscan = 0;
static char g_title[16] = "CUSA99999", g_appver[8] = "01.00";
static uint64_t refuse_addr = 0x1900000000ull;
static uint32_t memok_calls = 0;
static int mem_ok(uintptr_t a, size_t n, int32_t need) { (void)n; (void)need; memok_calls++; return a != refuse_addr; }
static int gv_same_title(const char *a, const char *b) { return strcmp(a, b) == 0; }
@GVHELPERS@
#include "gvpairs.h"

/* ---- synthetic game: a smooth texture under a camera that moves by v(n) px per frame */
static double TX[2000], TY[2000];   /* camera position at frame n */
static double vx_of(uint32_t n) { return n < 150 ? 0.0 : 6.0 + 3.0 * (double)((n / 300u) % 5u); }
static double vy_of(uint32_t n) { return n < 150 ? 0.0 : 5.0 - (double)((n / 300u) % 3u) * 4.0; }
static double tex(double x, double y)
{
    return 128 + 30 * sin(x * 0.031 + y * 0.017) + 25 * sin(x * 0.011 - y * 0.043 + 1.0) + 20 * sin(x * 0.053 + y * 0.029 + 2.0) +
           15 * sin(-x * 0.023 + y * 0.061 + 3.0);
}
static double colour(uint32_t n, double x, double y) { return tex(x + TX[n], y + TY[n]); }
static uint16_t f2h(float f)
{
    union { float f; uint32_t u; } v = { f };
    uint32_t s = (v.u >> 16) & 0x8000u, e = (v.u >> 23) & 0xFFu, m = v.u & 0x7FFFFFu;
    if (e < 103) return (uint16_t)s;
    if (e > 142) return (uint16_t)(s | 0x7BFFu);
    if (e < 113) { m |= 0x800000u; uint32_t sh = 126u - e; return (uint16_t)(s | ((m + (1u << (sh - 1))) >> sh)); }
    return (uint16_t)(s | ((e - 112u) << 10) | ((m + 0x1000u) >> 13));
}
#define A_VEL  0x1200000000ull   /* 16_16 FLOAT 960x540, uv current -> previous */
#define A_RGBA 0x1400000000ull   /* 16_16_16_16 FLOAT: xy HDR junk, zw = (-Fy / 540, Fx / 960) */
#define A_Z    0x1100000000ull
#define A_CTL  0x1B00000000ull   /* gv's trusted target, never in a scan: 16_16 FLOAT 1920x1080, -uv (positive control) */
static uint32_t surf_raw(uint64_t a, uint32_t n, int x, int y, uint32_t ch[4])   /* the 4 channel bit patterns */
{
    double fx = vx_of(n), fy = vy_of(n);   /* colour(n, p) = colour(n - 1, p + v): flow current -> previous = +v */
    if (a == A_CTL) { ch[0] = f2h((float)(-fx / 1920)); ch[1] = f2h((float)(-fy / 1080)); ch[2] = ch[3] = 0; return 1; }
    if (a == A_VEL) { ch[0] = f2h((float)(fx / 1920)); ch[1] = f2h((float)(fy / 1080)); ch[2] = ch[3] = 0; return 1; }
    if (a == A_RGBA) {
        ch[0] = f2h((float)(1.0 + 0.001 * x)); ch[1] = f2h((float)(2.0 + 0.002 * y));
        ch[2] = f2h((float)(-fy / 540)); ch[3] = f2h((float)(fx / 960)); return 1;
    }
    return 0;
}
static float depth_at(int x, int y) { return 0.05f + 0.0001f * (float)x + 0.00002f * (float)y; }

/* ---- PM4 emulator for one fragment */
static uint32_t emu_frags = 0, emu_disp_gvc8 = 0, emu_disp_pcopy = 0, emu_waits = 0, emu_labels = 0, emu_maxdw = 0;
static uint8_t *blk_lo, *blk_hi;   /* every GPU write must land inside our blocks */
static void chk_write(const void *p, size_t n)
{
    const uint8_t *b = (const uint8_t *)p;
    int ok = (g_gpm && b >= g_gpm && b + n <= g_gpm + g_gpm_sz) || (g_gpf && b >= g_gpf && b + n <= g_gpf + g_gpf_sz) ||
             (g_gpg && b >= g_gpg && b + n <= g_gpg + g_gpg_sz);
    if (!ok) printf("write outside our blocks: %p + %zu\n", p, n);
    ASSERT(ok);
}
static uint64_t t_base(const uint32_t *t) { return ((uint64_t)t[0] | ((uint64_t)(t[1] & 0xFFu) << 32)) << 8; }
static int src(int p, float s) { return (int)floor(((double)p + 0.5) * (double)s); }
static void emu_gvc8(const uint32_t *tb, uint32_t gx, uint32_t gy, uint32_t frame)
{
    const uint32_t *t = tb;
    uint64_t a = t_base(t), out = (uint64_t)tb[8] | ((uint64_t)(tb[9] & 0xFFFFu) << 32);
    uint32_t nrec = tb[10], mode = tb[16];
    float sx, sy; memcpy(&sx, &tb[18], 4); memcpy(&sy, &tb[19], 4);
    uint32_t w = (t[2] & 0x3FFFu) + 1u, h = ((t[2] >> 14) & 0x3FFFu) + 1u;
    uint32_t dsx = t[3] & 7u, dsy = (t[3] >> 3) & 7u, nfmt = (t[1] >> 26) & 0xFu;
    volatile uint32_t *st = (volatile uint32_t *)(uintptr_t)((uint64_t)tb[12] | ((uint64_t)(tb[13] & 0xFFFFu) << 32));
    for (uint32_t cy = 0; cy < gy * 8u; cy++)
        for (uint32_t cx = 0; cx < gx * 8u; cx++) {
            if (cx >= 480u || cy >= 270u) continue;
            int px = src((int)cx * 4 + 2, sx), py = src((int)cy * 4 + 2, sy);
            int in = px >= 0 && py >= 0 && (uint32_t)px < w && (uint32_t)py < h;
            uint32_t idx = cy * 480u + cx, nz = 0;
            if (mode == 3) {   /* colour centre sample, grey RGBA8 */
                double v = in ? colour(frame, px, py) : 0;
                uint32_t q = (uint32_t)(v < 0 ? 0 : v > 255 ? 255 : v + 0.5);
                uint32_t pk = in ? (q | (q << 8) | (q << 16) | 0xFF000000u) : 0;
                ASSERT((idx + 1u) * 4u <= nrec); chk_write((void *)(uintptr_t)(out + idx * 4u), 4);
                *(uint32_t *)(uintptr_t)(out + idx * 4u) = pk; nz = pk != 0;
            } else if (mode == 1) {   /* depth min / max of 4 x 4 */
                float mn = 0, mx = 0; int first = 1;
                for (int j = 0; j < 4; j++) for (int i = 0; i < 4; i++) {
                    int qx = src((int)cx * 4 + i, sx), qy = src((int)cy * 4 + j, sy);
                    float z = (qx >= 0 && qy >= 0 && (uint32_t)qx < w && (uint32_t)qy < h) ? depth_at(qx, qy) : 0.0f;
                    if (first || z < mn) mn = z; if (first || z > mx) mx = z; first = 0;
                }
                ASSERT((idx + 1u) * 8u <= nrec); chk_write((void *)(uintptr_t)(out + idx * 8u), 8);
                float *o = (float *)(uintptr_t)(out + idx * 8u); o[0] = mn; o[1] = mx; nz = mn != 0 || mx != 0;
            } else if (mode == 4) {   /* raw: UINT T#, DST_SEL picks the channels */
                ASSERT(nfmt == 4u);
                uint32_t ch[4] = { 0, 0, 0, 0 }, sel[8] = { 0, 1, 0, 0, 0, 1, 2, 3 };
                if (in) ASSERT(surf_raw(a, frame, px, py, ch));
                uint32_t lo = dsx >= 4u ? ch[sel[dsx]] : 0, hi = dsy >= 4u ? ch[sel[dsy]] : 0;
                uint32_t pk = in ? ((lo & 0xFFFFu) | (hi << 16)) : 0;
                ASSERT((idx + 1u) * 4u <= nrec); chk_write((void *)(uintptr_t)(out + idx * 4u), 4);
                *(uint32_t *)(uintptr_t)(out + idx * 4u) = pk; nz = pk != 0;
            } else ASSERT(0 && "gvc8 mode");
            st[1] += nz;
        }
}
static void emu_pcopy(const uint32_t *tb, uint32_t gx, uint32_t gy, uint32_t frame)
{
    uint32_t mode = tb[28];
    const uint32_t *tc = tb + 8, *to = tb + 16;
    uint32_t w = (tc[2] & 0x3FFFu) + 1u, h = ((tc[2] >> 14) & 0x3FFFu) + 1u;
    ASSERT(gx * 8u >= w && gy * 8u >= h);
    if (mode == 1) {
        uint64_t v = (uint64_t)tb[24] | ((uint64_t)(tb[25] & 0xFFFFu) << 32);
        uint32_t nrec = tb[26], pitch = tb[29];
        for (uint32_t y = 0; y < h && y < tb[31]; y++)
            for (uint32_t x = 0; x + 1u < w && x < tb[30]; x += 2u) {
                double a0 = colour(frame, x, y), a1 = colour(frame, x + 1, y);
                uint32_t q0 = (uint32_t)(a0 < 0 ? 0 : a0 > 255 ? 255 : a0 + 0.5), q1 = (uint32_t)(a1 < 0 ? 0 : a1 > 255 ? 255 : a1 + 0.5);
                uint32_t pk = q0 | (q1 << 8) | (128u << 16) | (128u << 24);
                uint64_t off = ((uint64_t)y * pitch + x) * 2u;
                ASSERT(off + 4u <= nrec); chk_write((void *)(uintptr_t)(v + off), 4);
                *(uint32_t *)(uintptr_t)(v + off) = pk;
            }
    } else {
        ASSERT(mode == 0);
        uint64_t ob = t_base(to);
        uint32_t ow = (to[2] & 0x3FFFu) + 1u, oh = ((to[2] >> 14) & 0x3FFFu) + 1u, op = (to[4] >> 13) + 1u;
        ASSERT(((to[3] >> 20) & 0x1Fu) == 8u && ((to[1] >> 20) & 0x3Fu) == 4u && ow == w && oh == h && op >= w && op % 64u == 0);
        for (uint32_t y = 0; y < h; y++)
            for (uint32_t x = 0; x < w; x++) {
                chk_write((void *)(uintptr_t)(ob + ((uint64_t)y * op + x) * 4u), 4);
                *(float *)(uintptr_t)(ob + ((uint64_t)y * op + x) * 4u) = depth_at((int)x, (int)y);
            }
    }
}
/* pairs4 barrier order (review REVIEW_PAIRS3_CARBON #1 / #2): DB / CB meta flushes before the drain label, a CB/DB
   ACQUIRE_MEM (0x86007FC0) over every game target before the first dispatch that reads it, an L2 0x80C40000 before
   the dispatches and another one after the last dispatch and before the done label */
static uint32_t emu_acq_cbdb = 0, emu_acq_l2 = 0;
static void emulate(const uint32_t *p, uint32_t ndw, uint32_t frame)
{
    uint64_t pgm = 0, tbl = 0;
    uint32_t i = 0;
    int meta_db = 0, meta_cb = 0, drained = 0, l2_before = 0, l2_after = 0, ndisp = 0;
    uint64_t acq[32]; uint32_t nacq = 0;
    emu_frags++;
    if (ndw > emu_maxdw) emu_maxdw = ndw;
    while (i < ndw) {
        uint32_t h = p[i];
        ASSERT((h >> 30) == 3u);
        uint32_t n = ((h >> 16) & 0x3FFFu) + 1u, op = (h >> 8) & 0xFFu;
        ASSERT(i + 1u + n <= ndw);
        const uint32_t *b = p + i + 1;
        if (op == 0x76) {
            if (b[0] == 0x240) tbl = (uint64_t)b[1] | ((uint64_t)b[2] << 32);
            if (b[0] == 0x20C) pgm = ((uint64_t)b[1] << 8) | ((uint64_t)(b[2] & 0xFFu) << 40);
        } else if (op == 0x15) {
            ASSERT(tbl && pgm && n == 4);
            ASSERT(drained && l2_before && !l2_after);
            {   /* the target this dispatch reads was acquired (CB/DB action over its base) */
                const uint32_t *tt = (const uint32_t *)(uintptr_t)tbl;
                uint64_t ta = pgm == GVA(g_gpu_ + g_off_gvc8) ? t_base(tt) : t_base(tt + 8);
                int hit = 0;
                for (uint32_t q = 0; q < nacq; q++) hit |= acq[q] == ta;
                ASSERT(hit);
            }
            ndisp++;
            if (pgm == GVA(g_gpu_ + g_off_gvc8)) { emu_gvc8((const uint32_t *)(uintptr_t)tbl, b[0], b[1], frame); emu_disp_gvc8++; }
            else { ASSERT(g_gp_off_pcopy && pgm == GVA(g_gpu_ + g_gp_off_pcopy)); emu_pcopy((const uint32_t *)(uintptr_t)tbl, b[0], b[1], frame); emu_disp_pcopy++; }
        } else if (op == 0x47) {
            ASSERT(n == 5 && b[0] == 0x528);
            if ((b[2] >> 29) == 2u && !drained) { ASSERT(meta_db && meta_cb); drained = 1; }
            else if ((b[2] >> 29) == 2u) ASSERT(ndisp && l2_after);   /* the done label: after the L2 write-back */
            uint64_t a = (uint64_t)b[1] | ((uint64_t)(b[2] & 0xFFFFu) << 32);
            chk_write((void *)(uintptr_t)a, 8);
            if ((b[2] >> 29) == 3u) *(volatile uint64_t *)(uintptr_t)a = tnow * 1000u + emu_labels;   /* "GPU ticks" */
            else { ASSERT((b[2] >> 29) == 2u); *(volatile uint64_t *)(uintptr_t)a = (uint64_t)b[3] | ((uint64_t)b[4] << 32); }
            emu_labels++;
        } else if (op == 0x3C) {
            ASSERT(n == 6);
            uint64_t a = (uint64_t)b[1] | ((uint64_t)b[2] << 32);
            ASSERT((uint32_t)*(volatile uint64_t *)(uintptr_t)a == b[3]);   /* the label it waits for was written before */
            emu_waits++;
        } else if (op == 0x46) {
            if (b[0] == 0x2Cu) { ASSERT(!drained); meta_db = 1; }
            if (b[0] == 0x2Eu) { ASSERT(!drained); meta_cb = 1; }
        } else if (op == 0x58) {
            ASSERT(n == 6);
            if (b[0] == 0x86007FC0u) {
                ASSERT(drained && !ndisp && nacq < 32);
                acq[nacq++] = ((uint64_t)b[3] << 8) | ((uint64_t)(b[4] & 0xFFu) << 40);
                emu_acq_cbdb++;
            } else if (b[0] == 0x80C40000u) {
                if (!ndisp) { ASSERT(drained); l2_before = 1; } else l2_after = 1;
                emu_acq_l2++;
            } else ASSERT(b[0] == 0x88400000u);
        } else ASSERT(0 && "unexpected packet");
        i += 1u + n;
    }
    ASSERT(i == ndw);
    ASSERT(drained && l2_before && l2_after && ndisp);
}

/* one game-size scan frame: depth, the two velocity candidates, a refused one, a display and a too-small target */
static pm4_frame_t scanf_;
static void scan_frame(void)
{
    pm4_frame_t *f = &scanf_;
    memset(f, 0, sizeof(*f));
    f->draws = 400;
    pm4_rt_t *r = f->rt;
    r[0].base = A_Z; r[0].d = (pm4_desc_t){ 1, 3, 7, 1920, 1088, 2 }; r[0].w = 1920; r[0].h = 1080; r[0].flags = PM4RT_COMPRESSED;
    r[1].base = A_VEL; r[1].d = (pm4_desc_t){ 0, 5, 7, 960, 544, 14 }; r[1].w = 960; r[1].h = 540; r[1].score = 80; r[1].draws = 50;
    r[2].base = A_RGBA; r[2].d = (pm4_desc_t){ 0, 12, 7, 1920, 1080, 14 }; r[2].w = 1920; r[2].h = 1080; r[2].score = 60; r[2].draws = 90;
    r[3].base = refuse_addr; r[3].d = (pm4_desc_t){ 0, 5, 0, 1920, 1080, 14 }; r[3].w = 1920; r[3].h = 1080; r[3].score = 10; r[3].draws = 9;
    r[4].base = 0x0900000000ull; r[4].d = (pm4_desc_t){ 0, 5, 7, 1920, 1080, 14 }; r[4].w = 1920; r[4].h = 1080; r[4].flags = PM4RT_DISPLAY;
    r[5].base = 0x1A00000000ull; r[5].d = (pm4_desc_t){ 0, 5, 7, 640, 360, 14 }; r[5].w = 640; r[5].h = 360;
    f->nrt = 6;
    gvp_scan(f);
}

static void run(uint32_t nframes, uint32_t skip_every)
{
    for (uint32_t n = 1; n < nframes; n++) {
        TX[n] = TX[n - 1] + vx_of(n); TY[n] = TY[n - 1] + vy_of(n);
        tnow += 33333;
        R.frames = n;   /* frame_begin */
        if (!(skip_every && n % skip_every == 0)) {   /* first submit call of this frame (3 game entries) */
            void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
            if (g_gp_pend >= 0) {
                int s = g_gp_pend;
                uint32_t k = gvp_prepend(od, os, oc, ocs, 3, 0);
                if (k) { ASSERT(k == 1 && od[0] == (void *)GVP_FRAG(s) && os[0] % 4u == 0 && os[0] <= GVP_FRAG_DW * 4u && !oc[0] && !ocs[0]);
                         emulate((const uint32_t *)od[0], os[0] / 4u, GPS[s].frame); }
            }
        }
        g_pd_flip_idx = n & 1u;   /* flip of frame n */
        gvp_frame_end();
        if (n % 600u == 1u) scan_frame();
        gvp_tick(tnow);   /* the IO thread */
        if (GQ.fw_on) for (int k = 0; k < 400 && GQ.fw_on; k++) gvp_fw_tick();   /* host: no time budget to wait for */
    }
}

int main(void)
{
    for (int i = 0; i < 8; i++) g_disp[i] = 0x0900000000ull + (uint64_t)i * 0x1000000u;
    S.depth_ok = 1; S.zcap = (pm4_desc_t){ 1, 3, 7, 1920, 1088, 2 }; S.zd = S.zcap; S.zaddr = A_Z; S.zw = 1920; S.zh = 1080; S.zrev = 1;
    prof_io_tick("CUSA99999", "01.00", tnow);
    ASSERT(prof_enabled());
    flag_pairs = "n=5"; flag_full = "@FULLFLAG@";
    V.ok = 1; V.addr = A_CTL; V.d = (pm4_desc_t){ 0, 5, 7, 1920, 1080, 14 }; V.w = 1920; V.h = 1080;
    static uint8_t *poolraw; poolraw = (uint8_t *)malloc((4u << 20) + 0x10000);
    if (@POOL@) gv_pairs_set_pool((void *)(((uintptr_t)poolraw + 0xFFFFu) & ~(uintptr_t)0xFFFFu), 4u << 20);
    gv_pairs_set_pcopy(0xA000, 0x333, 0x444);
    run(@FRAMES@, @SKIP@);
    printf("E probes %u kept %u scenes %u rej static %u cut %u flat %u local %u fail emit %u gap %u timeouts %u nomem %u | "
           "fragments %u (max %u dw), gvc8 dispatches %u, pcopy8 %u, waits %u, labels %u, maps %u unmaps %u, off %d stuck %d\n",
           GQ.probes, GQ.kept, GQ.scenes, GQ.rej[1], GQ.rej[2], GQ.rej[3], GQ.rej[4], GQ.fail_emit, GQ.fail_gap, GQ.timeouts,
           GQ.nomem, emu_frags, emu_maxdw, emu_disp_gvc8, emu_disp_pcopy, emu_waits, emu_labels, maps, unmaps, GQ.off, GQ.stuck);
    ASSERT(GQ.kept == 5 && !GQ.stuck && !GQ.timeouts && GQ.off == 1 && maps == unmaps && !g_gpm && !g_gpf && !g_gpg);
    ASSERT(g_gpg_pool == (@POOL@));
    ASSERT(maps == (@POOL@ ? 1u : 2u) + (strlen("@FULLFLAG@") ? 1u : 0u));   /* control [+ grids] [+ full] */
    ASSERT(GQ.rej[1] > 0);           /* the static start was probed and rejected */
    ASSERT(emu_waits == emu_frags && emu_labels == 4u * emu_frags);   /* ts0, drain, ts1, done */
    ASSERT(emu_acq_l2 == 2u * emu_frags && emu_acq_cbdb >= emu_frags);
    printf("E barriers: %u CB/DB acquires (one per distinct target), %u L2 actions (2 per fragment)\n", emu_acq_cbdb, emu_acq_l2);
    prof_end("glue end");
    printf("DRIVER OK\n");
    return 0;
}
