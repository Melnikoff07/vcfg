// pm4scan.c - see pm4scan.h. Every read of command-buffer memory goes through f->readable() first (top-level
// entries, nested IBs, descriptor tables); every packet size is checked against the end of its buffer; the walk
// stops at f->max_dwords or f->budget_us. Nothing here writes to game memory.
#include "pm4scan.h"
#include "probe_guard.h"
#include <string.h>
#include <emmintrin.h>
#include <smmintrin.h>

// One read of a game table into local memory. Descriptor tables may live in write-combined GPU memory, where every
// CPU load is an uncached bus read (~0.1 us on the console): the matchers below read each dword of a 128-dword table
// many times (T#, V#, constant buffers, nested pointers), which cost ~87 us per table in CUSA13323 (2379 tables =
// 207 ms a scan). MOVNTDQA fetches a whole 64-byte line of such memory at once; on ordinary memory it is a plain load.
// The 16-byte rounding of both ends stays inside the pages the caller checked (page size is a multiple of 16).
#define PM4_TBL_DW 128u
__attribute__((target("sse4.1")))
static void pm4_snap_raw(uint32_t *dst, const uint32_t *src, uint32_t dw)
{
    __m128i tmp[(PM4_TBL_DW * 4u + 32u) / 16u];
    if (dw > PM4_TBL_DW) dw = PM4_TBL_DW;
    uintptr_t a = (uintptr_t)src, s0 = a & ~(uintptr_t)15u, e0 = (a + (uintptr_t)dw * 4u + 15u) & ~(uintptr_t)15u;
    uint32_t n = (uint32_t)((e0 - s0) / 16u);
    if (n > sizeof(tmp) / sizeof(tmp[0])) n = (uint32_t)(sizeof(tmp) / sizeof(tmp[0]));
    for (uint32_t i = 0; i < n; i++) tmp[i] = _mm_stream_load_si128((__m128i *)(s0 + (uintptr_t)i * 16u));
    memcpy(dst, (const uint8_t *)tmp + (a - s0), (size_t)dw * 4u);
}
// crashfix (CUSA29533): every table read is pm4_snap_safe: pm4_snap_raw under the per-thread fault guard (probe_guard.h).
// The game can release the table's memory between readable_fresh and the read (its submit thread). A fault there sets
// the caller's dword count to 0 (nothing of the copy is used) and counts tables_gone. Inside pm4_walk_entry's guard
// (below) the nested call runs unguarded and a fault ends the whole entry instead (probe_guard.c: no nested slots).
typedef struct { uint32_t *d; const uint32_t *s; uint32_t dw; } pm4_snap_arg_t;
static void pm4_snap_fn(void *a) { pm4_snap_arg_t *c = (pm4_snap_arg_t *)a; pm4_snap_raw(c->d, c->s, c->dw); }
static void pm4_snap_safe(pm4_frame_t *f, uint32_t *dst, const uint32_t *src, uint32_t *dw)
{
    pm4_snap_arg_t c = { dst, src, *dw };
    if (vcfg_probe_call(pm4_snap_fn, &c)) return;
    f->tables_gone++;
    *dw = 0;
}

#define PKT_TYPE(h)   ((h) >> 30)
#define PKT_COUNT(h)  (((h) >> 16) & 0x3FFFu)
#define PKT_OP(h)     (((h) >> 8) & 0xFFu)

// PM4 type-3 opcodes (Mesa sid.h PKT3_*, shadPS4 PM4ItOpcode)
enum {
    OP_NOP = 0x10, OP_CLEAR_STATE = 0x12, OP_DISPATCH_DIRECT = 0x15, OP_DISPATCH_INDIRECT = 0x16,
    OP_DRAW_INDIRECT = 0x24, OP_DRAW_INDEX_INDIRECT = 0x25, OP_DRAW_INDEX_2 = 0x27, OP_DRAW_INDIRECT_MULTI = 0x2C,
    OP_DRAW_INDEX_AUTO = 0x2D, OP_DRAW_INDEX_IMMD = 0x2E, OP_DRAW_INDEX_MULTI_AUTO = 0x30,
    OP_INDIRECT_BUFFER_CONST = 0x33, OP_DRAW_INDEX_OFFSET_2 = 0x35, OP_DRAW_INDEX_INDIRECT_MULTI = 0x38,
    OP_INDIRECT_BUFFER = 0x3F, OP_DMA_DATA = 0x50, OP_LOAD_SH_REG = 0x5F, OP_LOAD_CONFIG_REG = 0x60,
    OP_LOAD_CONTEXT_REG = 0x61, OP_SET_CONTEXT_REG = 0x69, OP_SET_CONTEXT_REG_INDIRECT = 0x73, OP_SET_SH_REG = 0x76,
    OP_LOAD_SH_REG_INDEX = 0x63,
    OP_DRAW_INDIRECT_COUNT_MULTI = 0x9C, OP_DRAW_INDEX_INDIRECT_COUNT_MULTI = 0x9D,
};
// GNM driver payloads in NOP packets (shadPS4 PM4CmdNop::PayloadType)
#define NOP_MARKER_PUSH       0x68750001u
#define NOP_SET_TSHARP_UDATA  0x68750005u
#define NOP_COLOR_MARKER_PUSH 0x6875000Eu

uint32_t pm4_cb_bpp(uint32_t fmt)
{
    switch (fmt) {
    case 1: return 1;                                   // 8
    case 2: case 3: case 16: case 17: case 18: case 19: return 2;   // 16, 8_8, 5_6_5, 1_5_5_5, 5_5_5_1, 4_4_4_4
    case 4: case 5: case 6: case 7: case 8: case 9: case 10: case 20: case 21: return 4;
    case 11: case 12: case 22: return 8;                // 32_32, 16_16_16_16, X24_8_32_FLOAT
    case 14: return 16;                                 // 32_32_32_32
    default: return 0;
    }
}
uint32_t pm4_cb_nch(uint32_t fmt)
{
    switch (fmt) {
    case 1: case 2: case 4: return 1;
    case 3: case 5: case 11: case 20: case 21: case 22: return 2;
    case 6: case 7: case 16: return 3;
    case 8: case 9: case 10: case 12: case 14: case 17: case 18: case 19: return 4;
    default: return 0;
    }
}
const char *pm4_fmt_name(uint32_t depth, uint32_t fmt)
{
    if (depth) return fmt == 1 ? "Z16" : fmt == 2 ? "Z24" : fmt == 3 ? "Z32F" : "Z?";
    static const char *n[23] = { "INV", "8", "16", "8_8", "32", "16_16", "10_11_11", "11_11_10", "10_10_10_2",
                                 "2_10_10_10", "8_8_8_8", "32_32", "16_16_16_16", "?13", "32_32_32_32", "?15", "5_6_5",
                                 "1_5_5_5", "5_5_5_1", "4_4_4_4", "8_24", "24_8", "X24_8_32F" };
    return fmt < 23 ? n[fmt] : "?";
}
const char *pm4_num_name(uint32_t num)
{
    static const char *n[8] = { "UNORM", "SNORM", "USCALED", "SSCALED", "UINT", "SINT", "SRGB", "FLOAT" };
    return n[num & 7];
}
int pm4_desc_eq(const pm4_desc_t *a, const pm4_desc_t *b)
{
    return a->depth == b->depth && a->fmt == b->fmt && a->num == b->num && a->pitch == b->pitch &&
           a->alloc_h == b->alloc_h && a->tile == b->tile;
}

static void save_cs(const pm4_frame_t *f, pm4_csregs_t *o)
{
    for (int i = 0; i < PM4_NCS; i++) o->v[i] = f->sh[pm4_cs_reg_idx[i]];
    o->known = f->cs_seen;
}

// TAA detector: per-frame summary of descriptor tables (taa_table)
#define TAA_TC_N   256u
#define TAA_TC_TEX 4u
typedef struct { uint64_t p; uint32_t n; pm4_taa_tex_t tex[TAA_TC_TEX]; } taa_tc_t;
static taa_tc_t taa_tc[TAA_TC_N];
void pm4_frame_begin(pm4_frame_t *f)
{
    // keep configuration and the register shadow, clear the per-frame part
    f->cs_seen = 0;
    f->dwords = f->packets = f->ibs = f->ib_unreadable = f->draws = f->dispatches = f->passes = f->dma = 0;
    f->loads = f->clear_state = f->tsharp_hits = f->tables_read = f->rt_overflow = f->type0 = f->depth_max = 0;
    f->calls = f->entries = f->ce_entries = 0;
    f->zdecomp = 0;
    f->t_start = f->clock ? f->clock(f->user) : 0;
    f->us = 0; f->abort = 0; f->abort_at_dw = 0;
    f->badpkt = f->bad_hdr = f->bad_at_dw = 0;
    f->nrt = 0; f->nmark = 0; f->cur_mark = 0;
    memset(&f->trk, 0, sizeof(f->trk));
    f->trk.lw_entry = -1; f->trk.al_entry = -1;
    f->last_set = 0; f->pending_tsharp = 0;
    f->rs_skip = f->rs_on ? 1u : 0u; f->rs_mismatch = 0; f->rs_ev0 = f->rs_d0 = 0; f->pass_ev0 = 0;
    f->rs_drift = f->rs_inpass = f->rs_drifted = 0;
    f->xskip_now = f->xskipped = f->tbl_dirty = 0; f->last_dset = 0;
    f->cs_fset_ok = 0; f->pcs_ok = 0; f->xinj = 0;
    f->jumped = f->jump_dw = f->jump_try = 0; f->stop_entry = f->stop_off = f->stop_esz = f->stop_call = 0;
    f->stop_iboff = f->stop_ibsz = 0; f->jump_ib = 0;
    f->stop_d = 0;
    memset(f->stop_ch, 0, sizeof(f->stop_ch));
    memset(f->stop_doff, 0, sizeof(f->stop_doff));
    memset(f->stop_dsz, 0, sizeof(f->stop_dsz));
    memset(f->stop_dhdr, 0, sizeof(f->stop_dhdr));
    memset(f->stop_dbase, 0, sizeof(f->stop_dbase));
    f->cs_call = 0; f->cs_d = f->cs_disp = f->cs_pass = f->cs_pev0 = 0; f->cs_set = f->cs_dset = 0;
    f->tables_us = 0; f->mem_calls = f->mem_q = f->mem_gap = f->mem_us = 0;
    memset(f->seen_tbl, 0, sizeof(f->seen_tbl));
    f->ord_n = 0;
    f->nzop = 0; f->ncscopy = 0;
    f->ncam_cb = 0; f->ncam_z = 0; f->ncam_tbl = 0; f->watch_done = 0;
    f->ncam_tbl_ext = 0;
    f->taa_in = f->taa_nev = f->ntaa = f->taa_drop = 0;
    f->taa_n3232 = f->ntaa_pyr = 0;
    f->ntaa_src = f->taa_tbl_miss = 0;
    if (f->taa_on) memset(taa_tc, 0, sizeof(taa_tc));
    for (uint32_t w = 0; w < f->ncam_watch && w < PM4_MAX_CAM_WATCH; w++) {
        f->cam_watch[w].found = 0;
        f->cam_watch[w].nalt = 0;
        f->cam_watch[w].resolved_base = 0;
        f->cam_watch[w].resolved_bytes = 0;
    }
}

// jump resume: continue here (dword `at` of the current entry) with the counters of the stop point
static void rs_jump_here(pm4_frame_t *f, uint32_t at)
{
    f->draws = f->rs_jd; f->dispatches = f->rs_jdisp; f->passes = f->rs_jpass; f->pass_ev0 = f->rs_jpev0;
    f->last_set = f->rs_jset; f->last_dset = f->rs_jdset;
    f->rs_skip = 0; f->jumped = 1; f->jump_dw = at;
    f->rs_ev0 = f->draws + f->dispatches + 1u; f->rs_d0 = f->draws;
}

void pm4_call_begin(pm4_frame_t *f)
{
    f->calls++;
    uint32_t c = f->calls - 1u;
    f->xskip_now = 0; f->xinj = 0;
    if (f->rs_skip && f->rs_jump) {
        if (c < f->rs_jcall) { f->xskip_now = 1; f->xskipped++; }
        else if (c > f->rs_jcall) rs_jump_here(f, 0u);   // the cursor's entry was not in this frame's call: start here
    } else if (f->rs_skip && f->rs_xcall && f->rs_call) {   // call-anchored resume (see pm4scan.h rs_xcall)
        if (c < f->rs_call) { f->xskip_now = 1; f->xskipped++; }
        else if (c == f->rs_call) {                  // the counters at this call's start in the cursor's frame
            f->draws = f->rs_cd; f->dispatches = f->rs_cdisp; f->passes = f->rs_cpass; f->pass_ev0 = f->rs_cpev0;
            f->last_set = f->rs_cset; f->last_dset = f->rs_cdset;
            // the cursor's pass began in an earlier call (it was the current pass at this call's start): already in it
            if (f->rs_pass == f->rs_cpass) f->rs_inpass = f->rs_pass + 1u;
            f->xinj = 1;
        }
    }
    if (c < PM4_CALL_LOG) f->call_ev[c] = (f->xskip_now || f->xinj) ? ~0u : f->draws + f->dispatches;   // ~0u: unknown
    if (!f->xskip_now) {
        f->pcs_ok = f->cs_fset_ok && c > 0;
        f->pcs_call = f->cs_call; f->pcs_d = f->cs_d; f->pcs_disp = f->cs_disp; f->pcs_pass = f->cs_pass;
        f->pcs_pev0 = f->cs_pev0; f->pcs_set = f->cs_set; f->pcs_dset = f->cs_dset; f->pcs_fset = f->cs_fset;
        f->cs_call = c; f->cs_d = f->draws; f->cs_disp = f->dispatches; f->cs_pass = f->passes; f->cs_pev0 = f->pass_ev0;
        f->cs_set = f->last_set; f->cs_dset = f->last_dset;
        f->cs_fset = f->cs_fdset = 0; f->cs_fset_ok = 0;
    }
    // entry indices restart: a last write / alias found in an earlier call is now "before this call"
    if (f->trk.written) f->trk.lw_entry = -1;
    if (f->trk.aliased) f->trk.al_entry = -1;
}

// ---------------------------------------------------------------------------------------------------------------
static int ranges_overlap(uint64_t a, uint64_t as, uint64_t b, uint64_t bs)
{
    return as && bs && a < b + bs && b < a + as;
}

typedef struct { uint64_t base, size; pm4_desc_t d; uint32_t slot, w, h, bpp, flags, clr[2], cb_info, cb_attrib; } tgt_t;

static uint32_t br_x(uint32_t v) { return v & 0x7FFFu; }
static uint32_t br_y(uint32_t v) { return (v >> 16) & 0x7FFFu; }

static float bits_f32(uint32_t u)
{
    union { uint32_t u; float f; } x = { u };
    return x.f < 0.0f ? -x.f : x.f;
}

// Strip macro-tile vertical alignment padding when a 16:9 surface's allocation height was rounded up
// (e.g., 1920x1088 -> 1920x1080, 3840x2176 -> 3840x2160, 2560x1472 -> 2560x1440, 1600x928 -> 1600x900, 1280x736 -> 1280x720)
static uint32_t unpad_alloc_h(uint32_t w, uint32_t h)
{
    if (w >= 640u && (w * 9u) % 16u == 0u) {
        uint32_t h16 = (w * 9u) / 16u;
        if (h > h16 && h - h16 <= 64u && (h & 7u) == 0u) return h16;
    }
    return h;
}

static void active_area(const pm4_frame_t *f, uint32_t pitch, uint32_t ah, uint32_t *w, uint32_t *h)
{
    const uint16_t r[4] = { CTX_PA_SC_SCREEN_SCISSOR_BR, CTX_PA_SC_WINDOW_SCISSOR_BR, CTX_PA_SC_GENERIC_SCISSOR_BR,
                            CTX_PA_SC_VPORT_SCISSOR_0_BR };
    uint32_t mw = pitch, mh = ah;
    for (int i = 0; i < 4; i++) {
        if (i == 3 && !(f->ctx[CTX_PA_SC_MODE_CNTL_0] & 2u)) continue;   // VPORT_SCISSOR_ENABLE (PA_SC_MODE_CNTL_0 bit 1)
        uint32_t v = f->ctx[r[i]], x = br_x(v), y = br_y(v);
        if (x >= 8 && x < mw) mw = x;   // scissors that are "wide open" (0x4000) are clamped to the surface
        if (y >= 8 && y < mh) mh = y;
    }
    // Check PA_CL_VPORT_XSCALE / YSCALE for engines that apply dynamic resolution scaling via viewport transform
    // while leaving hardware scissors at full allocation size.
    if (f->ctx[CTX_PA_CL_VPORT_XSCALE] && f->ctx[CTX_PA_CL_VPORT_YSCALE]) {
        float xs = bits_f32(f->ctx[CTX_PA_CL_VPORT_XSCALE]);
        float xo = bits_f32(f->ctx[CTX_PA_CL_VPORT_XOFFSET]);
        float ys = bits_f32(f->ctx[CTX_PA_CL_VPORT_YSCALE]);
        float yo = bits_f32(f->ctx[CTX_PA_CL_VPORT_YOFFSET]);
        if (xs >= 160.0f && xs <= 4096.0f && ys >= 90.0f && ys <= 4096.0f) {
            float fw = (xo >= xs * 0.5f && xo <= xs * 1.5f) ? (xo + xs) : (xs * 2.0f);
            float fh = (yo >= ys * 0.5f && yo <= ys * 1.5f) ? (yo + ys) : (ys * 2.0f);
            uint32_t vw = (uint32_t)(fw + 0.5f), vh = (uint32_t)(fh + 0.5f);
            if (vw >= 320u && vw < mw) mw = vw;
            if (vh >= 180u && vh < mh) mh = vh;
        }
    }
    if (mh == ah) mh = unpad_alloc_h(mw, mh);
    *w = mw; *h = mh;
}

// bound targets of the current draw; returns the count (<= 9)
static int bound_targets(pm4_frame_t *f, tgt_t *t, uint32_t *zfunc_out, int *zon)
{
    int n = 0;
    uint32_t mode = (f->ctx[CTX_CB_COLOR_CONTROL] >> 4) & 7u, mask = f->ctx[CTX_CB_TARGET_MASK];
    // a slot that is enabled in CB_TARGET_MASK but not exported by the pixel shader (CB_SHADER_MASK) is not written
    // (idea from the bb_probe_85 variant). Only applied once the game has set a shader mask (shadow starts at 0)
    if (f->ctx[CTX_CB_SHADER_MASK]) mask &= f->ctx[CTX_CB_SHADER_MASK];
    if (mode != 0) {
        for (int i = 0; i < 8; i++) {
            if (!((mask >> (4 * i)) & 0xFu)) continue;
            const uint32_t *cb = f->ctx + CTX_CB_COLOR0_BASE + CB_STRIDE * i;
            uint32_t info = cb[CB_INFO], fmt = (info >> 2) & 0x1Fu;
            if (!fmt || !cb[CB_BASE]) continue;
            uint32_t bpp = pm4_cb_bpp(fmt);
            if (!bpp) continue;
            tgt_t *o = &t[n++];
            memset(o, 0, sizeof(*o));
            o->base = (uint64_t)cb[CB_BASE] << 8;                          // CB_COLORn_BASE = address >> 8
            o->d.depth = 0; o->d.fmt = fmt; o->d.num = (info >> 8) & 7u;
            o->d.pitch = ((cb[CB_PITCH] & 0x7FFu) + 1u) * 8u;                // TILE_MAX = pitch / 8 - 1
            uint32_t slice = (cb[CB_SLICE] & 0x3FFFFFu) + 1u;               // TILE_MAX = pitch * height / 64 - 1
            o->d.alloc_h = (uint32_t)((uint64_t)slice * 64u / o->d.pitch);
            o->d.tile = cb[CB_ATTRIB] & 0x1Fu;                               // TILE_MODE_INDEX
            o->bpp = bpp;
            o->size = (uint64_t)o->d.pitch * o->d.alloc_h * bpp;
            o->slot = (uint32_t)i;
            if (info & (1u << 13)) o->flags |= PM4RT_FASTCLEAR;
            if (info & (1u << 14)) o->flags |= PM4RT_COMPRESSED;
            if (mode != 1) o->flags |= PM4RT_ELIMINATE;
            if ((cb[CB_ATTRIB] >> 12) & 7u) o->flags |= PM4RT_MSAA;          // NUM_SAMPLES (log2)
            o->clr[0] = cb[CB_CLEAR0]; o->clr[1] = cb[CB_CLEAR1];
            o->cb_info = info; o->cb_attrib = cb[CB_ATTRIB];
            active_area(f, o->d.pitch, o->d.alloc_h, &o->w, &o->h);
        }
    }
    uint32_t zi = f->ctx[CTX_DB_Z_INFO], zf = zi & 3u, dc = f->ctx[CTX_DB_DEPTH_CONTROL];
    uint32_t rc = f->ctx[CTX_DB_RENDER_CONTROL];
    *zon = zf && (dc & 2u);                                       // Z_ENABLE
    *zfunc_out = (dc >> 4) & 7u;
    if (zf && (((dc & 2u) && (dc & 4u)) || (rc & 1u)) && f->ctx[CTX_DB_Z_WRITE_BASE]) {   // Z_WRITE_ENABLE / DEPTH_CLEAR
        tgt_t *o = &t[n++];
        memset(o, 0, sizeof(*o));
        uint32_t ds = f->ctx[CTX_DB_DEPTH_SIZE];
        o->base = (uint64_t)f->ctx[CTX_DB_Z_WRITE_BASE] << 8;
        o->d.depth = 1; o->d.fmt = zf; o->d.num = zf == 3 ? 7u : 0u;
        o->d.pitch = ((ds & 0x7FFu) + 1u) * 8u;                      // PITCH_TILE_MAX
        o->d.alloc_h = (((ds >> 11) & 0x7FFu) + 1u) * 8u;            // HEIGHT_TILE_MAX
        o->d.tile = (zi >> 20) & 7u;                                 // TILE_MODE_INDEX (3 bits on CIK)
        o->bpp = zf == 1 ? 2u : 4u;
        o->size = (uint64_t)o->d.pitch * o->d.alloc_h * o->bpp;
        o->slot = 8;
        if (zi & (1u << 29)) o->flags |= PM4RT_COMPRESSED;          // TILE_SURFACE_ENABLE (HTILE)
        if (rc & 1u) o->flags |= PM4RT_ZCLEAR;
        if ((zi >> 2) & 3u) o->flags |= PM4RT_MSAA;
        active_area(f, o->d.pitch, o->d.alloc_h, &o->w, &o->h);
    }
    return n;
}

static pm4_rt_t *find_rt(pm4_frame_t *f, const tgt_t *t, int add)
{
    for (uint32_t i = 0; i < f->nrt; i++)
        if (f->rt[i].base == t->base && pm4_desc_eq(&f->rt[i].d, &t->d)) return &f->rt[i];
    if (!add) return NULL;
    if (f->nrt >= PM4_MAX_RT) { f->rt_overflow++; return NULL; }
    pm4_rt_t *r = &f->rt[f->nrt++];
    memset(r, 0, sizeof(*r));
    r->base = t->base; r->size = t->size; r->d = t->d; r->bpp = t->bpp;
    r->nch = t->d.depth ? 1u : pm4_cb_nch(t->d.fmt);
    r->first_draw = f->draws; r->first_pass = f->passes;
    r->mark = f->cur_mark;
    for (uint32_t i = 0; i < f->ndisplay; i++)
        if (ranges_overlap(f->display[i], 1, r->base, r->size)) r->flags |= PM4RT_DISPLAY;
    uint32_t ord = 0;   // ordinal among same-descriptor targets
    for (uint32_t i = 0; i + 1 < f->nrt; i++) if (pm4_desc_eq(&f->rt[i].d, &t->d)) ord++;
    r->ordinal = ord;
    return r;
}

// the same surface under another allocation height: a T# gives the height rounded to 8 (1080), CB_COLOR_SLICE the
// padded allocation (1088). Same base, format, number type, pitch and tile = the same memory layout
static int same_surface(const pm4_rt_t *r, uint64_t b, const pm4_desc_t *d)
{
    return r->base == b && r->d.depth == d->depth && r->d.fmt == d->fmt && r->d.num == d->num &&
           r->d.pitch == d->pitch && r->d.tile == d->tile;
}

// a draw / DMA wrote [b, b + s) with descriptor d: earlier-written targets that it overlaps are now aliased. A T#-only
// row (entered from a T#, no CB/DB write yet) written as the same surface is not an alias: that draw is its writer
// (NP10 CUSA13323: the velocity surface seen through a T# with allocH 1080 was flagged ALIASED by its own CB write
// with allocH 1088 and refused by the gv_wide gate)
static void mark_alias_full(pm4_frame_t *f, uint64_t b, uint64_t s, const pm4_desc_t *d)
{
    for (uint32_t i = 0; i < f->nrt; i++) {
        pm4_rt_t *r = &f->rt[i];
        if (r->draws && ranges_overlap(r->base, r->size, b, s) && (!d || r->base != b || !pm4_desc_eq(&r->d, d)) &&
            !(d && (r->flags & PM4RT_TSONLY) && !r->wdraws && !r->wzdraws && same_surface(r, b, d)))
            r->flags |= PM4RT_ALIASED;
    }
}

static void track_alias(pm4_frame_t *f, uint64_t b, uint64_t s)
{
    pm4_track_t *k = &f->trk;
    if (!f->trk_on || !k->written || k->aliased) return;
    if (!ranges_overlap(k->addr, k->size, b, s)) return;
    k->aliased = 1;
    k->al_entry = f->cur_entry;
    k->al_off = f->top_chained ? f->top_chain_off : f->cur_top_off;
    k->al_nested = f->cur_depth > 0 || f->top_chained;
    save_cs(f, &k->al_cs);
}

// Check if a T# descriptor is a single-mip 2D velocity or depth surface that can be discovered directly from
// shader user data (e.g., compute-written velocity buffers or surfaces bound without a prior CB/DB draw).
// ---- TAA resolve pass detector (pm4scan.h, pm4_taa_t). Only with f->taa_on (gv.c: velocity SEARCH): the T#s an event
// binds are classified while its user data / tables are scanned (taa_note, from tsharp_match), the event itself is
// judged once they are all in (taa_event), the 'written later' histories at the end of the frame (pm4_taa_finalize) ----
#define TAA_VEL   1u
#define TAA_DEPTH 2u
#define TAA_COLOR 3u
static uint32_t taa_class(uint32_t dfmt, uint32_t nfmt)
{
    if ((dfmt == 5u || dfmt == 11u) && nfmt == 7u) return TAA_VEL;          // 16_16 / 32_32 FLOAT
    if ((dfmt == 4u || dfmt == 22u) && nfmt == 7u) return TAA_DEPTH;        // 32 FLOAT (Z32F read as a texture)
    if (dfmt == 12u || dfmt == 10u || dfmt == 6u || dfmt == 7u || dfmt == 9u || dfmt == 13u || dfmt == 14u)
        return TAA_COLOR;                                                  // RGBA16, RGBA8, R11G11B10, RGB10A2, RGBA32
    return 0u;
}
static void taa_note(pm4_frame_t *f, const uint32_t *t, uint64_t base)
{
    if ((t[3] >> 28) != 9u) return;                                        // 2D only
    uint32_t dfmt = (t[1] >> 20) & 0x3Fu, nfmt = (t[1] >> 26) & 0xFu;
    if (!taa_class(dfmt, nfmt)) return;
    if (dfmt == 11u) {   // mv32: distinct 32_32 FLOAT surfaces of the event, any size (depth pyramid levels, taa_event)
        uint32_t j = 0;
        while (j < f->taa_n3232 && j < 4u && f->taa_b32[j] != base) j++;
        if (j == f->taa_n3232 && j < 4u) f->taa_b32[f->taa_n3232++] = base;
    }
    uint32_t w = (t[2] & 0x3FFFu) + 1u, h = ((t[2] >> 14) & 0x3FFFu) + 1u;
    uint32_t sw = f->taa_sw ? f->taa_sw : 1920u, sh = f->taa_sh ? f->taa_sh : 1080u;
    if (w * 2u < sw || h * 2u < sh || w > 2u * sw || h > 2u * sh) return;   // 1/2 .. 2 x the display
    for (uint32_t i = 0; i < f->taa_nev; i++) if (f->taa_ev[i].base == base) return;
    if (f->taa_nev >= PM4_TAA_EVT) return;
    pm4_taa_tex_t *x = &f->taa_ev[f->taa_nev++];
    x->base = base; x->dfmt = (uint16_t)dfmt; x->nfmt = (uint16_t)nfmt; x->w = (uint16_t)w; x->h = (uint16_t)h;
}
static int taa_written(const pm4_frame_t *f, uint64_t b)   // a CB / DB write of it was walked already this frame
{
    for (uint32_t i = 0; i < f->nrt; i++)
        if (f->rt[i].base == b && (f->rt[i].wdraws || f->rt[i].wzdraws)) return 1;
    return 0;
}
// Descriptor tables of the event: the scanner reads a table once per frame (tbl_seen) and stops reading new ones when
// its set is full (~230 tables: the late post-process passes of CUSA13323 are never read), so the detector keeps its
// own summary per table (the screen-size T#s of the table and of the tables its first 16 slots point to), read once
// per frame and replayed for every event that binds it. Only post-process events read it (a CS, or a draw writing 1..2
// colour targets and no depth). Module-global (one walking frame with taa_on at a time: gv.c's scan frame).
static uint32_t readable_table_dwords(pm4_frame_t *f, const uint32_t *tb);
static void taa_tex_add(pm4_frame_t *f, taa_tc_t *e, const uint32_t *t)
{
    uint32_t type = t[3] >> 28, dfmt = (t[1] >> 20) & 0x3Fu;
    if (type != 9u || !dfmt) return;
    uint64_t base = ((uint64_t)t[0] << 8) | ((uint64_t)(t[1] & 0x3Fu) << 40);
    if (base < 0x100000ull || base >= (1ull << 44) || ((t[1] >> 8) & 0xFFFu) != 0u) return;
    uint32_t n0 = f->taa_nev;
    taa_note(f, t, base);
    if (e && f->taa_nev > n0 && e->n < TAA_TC_TEX) e->tex[e->n++] = f->taa_ev[f->taa_nev - 1u];
    else if (e && f->taa_nev == n0 && e->n < TAA_TC_TEX) {   // already noted by this event: still part of the table
        for (uint32_t i = 0; i < f->taa_nev; i++)
            if (f->taa_ev[i].base == base) {
                int dup = 0;
                for (uint32_t k = 0; k < e->n; k++) dup |= e->tex[k].base == base;
                if (!dup) e->tex[e->n++] = f->taa_ev[i];
            }
    }
}
static void taa_table(pm4_frame_t *f, uint64_t p)
{
    uint32_t h = (uint32_t)(((p >> 3) * 0x9E3779B97F4A7C15ull) >> 56), slot = TAA_TC_N;
    for (uint32_t i = 0; i < 8u; i++) {
        uint32_t j = (h + i) & (TAA_TC_N - 1u);
        if (taa_tc[j].p == p) {   // read before this frame: replay its T#s
            for (uint32_t k = 0; k < taa_tc[j].n; k++) {
                const pm4_taa_tex_t *x = &taa_tc[j].tex[k];
                int dup = 0;
                for (uint32_t m = 0; m < f->taa_nev; m++) dup |= f->taa_ev[m].base == x->base;
                if (!dup && f->taa_nev < PM4_TAA_EVT) f->taa_ev[f->taa_nev++] = *x;
            }
            return;
        }
        if (!taa_tc[j].p) { slot = j; break; }
    }
    // taa2 (review T1): a full summary or the walk's table budget used up: nothing more is read (a table already
    // summarised still replays above); before, every miss of a full summary re-read up to 17 tables
    if (slot >= TAA_TC_N || f->taa_tbl_miss >= PM4_TAA_TBL_MAX) return;
    f->taa_tbl_miss++;
    taa_tc_t *e = &taa_tc[slot];
    e->p = p; e->n = 0;
    const uint32_t *tb = (const uint32_t *)(uintptr_t)p;
    uint32_t max_dw = readable_table_dwords(f, tb);
    uint32_t tl[PM4_TBL_DW];
    if (max_dw) { pm4_snap_safe(f, tl, tb, &max_dw); tb = tl; }
    for (uint32_t j = 0; j + 8u <= max_dw; j += 2u) taa_tex_add(f, e, tb + j);
    for (uint32_t j = 0; j + 2u <= max_dw && j < 32u; j += 2u) {
        uint64_t p2 = (uint64_t)tb[j] | ((uint64_t)tb[j + 1] << 32);
        if ((p2 & 7u) || p2 < 0x100000u || p2 >= (1ull << 47) || p2 == p) continue;
        if (f->taa_tbl_miss >= PM4_TAA_TBL_MAX) break;   // taa2-b (Z1): nested tables count against the budget too
        f->taa_tbl_miss++;
        const uint32_t *tb2 = (const uint32_t *)(uintptr_t)p2;
        uint32_t max_dw2 = readable_table_dwords(f, tb2);
        uint32_t tl2[PM4_TBL_DW];
        if (max_dw2) { pm4_snap_safe(f, tl2, tb2, &max_dw2); tb2 = tl2; }
        for (uint32_t k = 0; k + 8u <= max_dw2; k += 2u) taa_tex_add(f, e, tb2 + k);
    }
}
// t / n: the draw's bound targets (NULL / 0 for a dispatch)
static void taa_event(pm4_frame_t *f, const tgt_t *t, int n, int cs)
{
    uint32_t nev = f->taa_nev, n32 = f->taa_n3232;
    f->taa_nev = 0; f->taa_in = 0; f->taa_n3232 = 0;
    if (n32 >= 2u) {   // mv32: depth + several 32_32 FLOAT levels = a (min, max) depth pyramid (CUSA10249 wave5)
        int z = 0;
        for (uint32_t i = 0; i < nev; i++) z |= taa_class(f->taa_ev[i].dfmt, f->taa_ev[i].nfmt) == TAA_DEPTH;
        for (uint32_t i = 0; i < nev && z; i++) {
            if (f->taa_ev[i].dfmt != 11u) continue;
            uint32_t j = 0;
            while (j < f->ntaa_pyr && f->taa_pyr[j] != f->taa_ev[i].base) j++;
            if (j == f->ntaa_pyr && f->ntaa_pyr < 4u) f->taa_pyr[f->ntaa_pyr++] = f->taa_ev[i].base;
        }
    }
    // taa2: a draw writing one 2-channel FLOAT target from a 2-channel FLOAT one written earlier this frame (a
    // composed / dilated velocity made from the geometry velocity): remember the pair for gv.c (taa_scan)
    // taa2-b: every 2-channel FLOAT input (Z3: not only the first); whether it was written this frame by geometry is
    // judged on the merged table in gv.c taa_scan (Z2: its writes may be in an earlier piece of the walk)
    if (!cs && n == 1 && t[0].slot < 8u && (t[0].d.fmt == 5u || t[0].d.fmt == 11u) && t[0].d.num == 7u) {
        for (uint32_t i = 0; i < nev && f->ntaa_src < 4u; i++) {
            const pm4_taa_tex_t *x = &f->taa_ev[i];
            if (taa_class(x->dfmt, x->nfmt) != TAA_VEL || x->base == t[0].base) continue;
            uint32_t j = 0;
            while (j < f->ntaa_src && !(f->taa_src[j][0] == t[0].base && f->taa_src[j][1] == x->base)) j++;
            if (j == f->ntaa_src) { f->taa_src[j][0] = t[0].base; f->taa_src[j][1] = x->base; f->ntaa_src++; }
        }
    }
    if (nev < 4u) return;                                                  // velocity + depth + 2 colour at least
    int cout = 0, zout = 0;
    for (int i = 0; i < n; i++) { if (t[i].slot < 8u) cout++; else zout++; }
    if (!cs && (zout || cout < 1 || cout > 2)) return;                     // a resolve writes 1..2 colour, no depth
    int vi = -1, zi = -1, ncol = 0, pre[PM4_TAA_EVT], out[PM4_TAA_EVT];
    for (uint32_t i = 0; i < nev; i++) {
        const pm4_taa_tex_t *x = &f->taa_ev[i];
        uint32_t k = taa_class(x->dfmt, x->nfmt);
        out[i] = 0;
        for (int j = 0; j < n; j++) out[i] |= t[j].base == x->base;
        pre[i] = taa_written(f, x->base);
        if (k == TAA_VEL && !out[i]) {   // 16_16 before 32_32 (mv32), then the largest (full size before its half copies)
            const pm4_taa_tex_t *v = vi < 0 ? 0 : &f->taa_ev[vi];
            if (!v || (x->dfmt == 5u && v->dfmt != 5u) ||
                (x->dfmt == v->dfmt && (uint32_t)x->w * x->h > (uint32_t)v->w * v->h)) vi = (int)i;
        } else if (k == TAA_DEPTH && zi < 0) zi = (int)i;
        else if (k == TAA_COLOR) ncol++;
    }
    if (vi < 0 || zi < 0 || ncol < 2) return;
    uint64_t hist[2] = { 0, 0 }, cur = 0; uint8_t how[2] = { 0, 0 }; int nh = 0;
    for (uint32_t i = 0; i < nev && nh < 2; i++) {
        const pm4_taa_tex_t *x = &f->taa_ev[i];
        if (taa_class(x->dfmt, x->nfmt) != TAA_COLOR || out[i]) continue;
        if (pre[i]) { if (!cur) cur = x->base; continue; }
        uint8_t k = 1u;                                                    // pending: must be written later
        for (int j = 0; j < n && !cs; j++)
            if (t[j].slot < 8u && t[j].base != x->base && t[j].d.fmt == x->dfmt) k = 2u;
        for (uint32_t j = 0; j < nev && cs; j++) {
            const pm4_taa_tex_t *y = &f->taa_ev[j];
            if (j != i && !pre[j] && y->dfmt == x->dfmt && y->w == x->w && y->h == x->h) k = 3u;
        }
        hist[nh] = x->base; how[nh] = k; nh++;
    }
    if (!nh) return;
    const pm4_taa_tex_t *v = &f->taa_ev[vi];
    for (uint32_t r = 0; r < f->ntaa; r++) {
        pm4_taa_t *a = &f->taa[r];
        if (a->vel == v->base && a->hist[0] == hist[0]) { a->hits++; return; }
    }
    if (f->ntaa >= PM4_MAX_TAA) { f->taa_drop++; return; }
    pm4_taa_t *a = &f->taa[f->ntaa++];
    memset(a, 0, sizeof(*a));
    a->vel = v->base; a->depth = f->taa_ev[zi].base; a->cur = cur;
    a->hist[0] = hist[0]; a->hist[1] = hist[1]; a->how[0] = how[0]; a->how[1] = how[1];
    a->cs = (uint8_t)cs; a->vel_fmt = v->dfmt; a->vel_num = v->nfmt; a->vel_w = v->w; a->vel_h = v->h;
    a->ev = f->draws + f->dispatches; a->ev_d = f->draws - (cs ? 0u : 1u); a->hits = 1u;
}
int pm4_taa_finalize(pm4_frame_t *f)
{
    int best = -1;
    for (uint32_t r = 0; r < f->ntaa; r++) {
        pm4_taa_t *a = &f->taa[r];
        a->ok = 0;
        int pyr = 0;   // mv32: a 32_32 level of a depth pyramid this frame
        for (uint32_t j = 0; j < f->ntaa_pyr; j++) pyr |= f->taa_pyr[j] == a->vel;
        if (pyr && a->vel_fmt == 11u) continue;
        for (int k = 0; k < 2 && !a->ok; k++) {
            if (!a->hist[k]) continue;
            if (a->how[k] >= 2u) { a->ok = (uint8_t)(k + 1); break; }
            for (uint32_t i = 0; i < f->nrt; i++) {   // written after the event (a copy of the resolve for the next frame)
                const pm4_rt_t *x = &f->rt[i];
                if (x->base == a->hist[k] && (x->wdraws || x->wzdraws) && x->last_draw > a->ev_d) { a->ok = (uint8_t)(k + 1); break; }
            }
        }
    }
    uint32_t bh = 0;   // the velocity most confirmed events read (summed over its histories), then the largest one
    for (uint32_t r = 0; r < f->ntaa; r++) {
        const pm4_taa_t *a = &f->taa[r];
        if (!a->ok) continue;
        uint32_t h = 0;
        for (uint32_t q = 0; q < f->ntaa; q++) if (f->taa[q].ok && f->taa[q].vel == a->vel) h += f->taa[q].hits;
        if (best < 0 || h > bh ||
            (h == bh && (uint32_t)a->vel_w * a->vel_h > (uint32_t)f->taa[best].vel_w * f->taa[best].vel_h)) {
            best = (int)r; bh = h;
        }
    }
    return best;
}
static void taa_merge(pm4_frame_t *cur, const pm4_frame_t *acc)   // pieces: the records of the earlier pieces too
{
    for (uint32_t r = 0; r < acc->ntaa; r++) {
        const pm4_taa_t *b = &acc->taa[r];
        uint32_t j = 0;
        while (j < cur->ntaa && !(cur->taa[j].vel == b->vel && cur->taa[j].hist[0] == b->hist[0])) j++;
        if (j < cur->ntaa) { cur->taa[j].hits += b->hits; continue; }
        if (cur->ntaa >= PM4_MAX_TAA) { cur->taa_drop++; continue; }
        cur->taa[cur->ntaa++] = *b;
    }
    cur->taa_drop += acc->taa_drop;
    for (uint32_t j = 0; j < acc->ntaa_src; j++) {   // taa2: producer links of the earlier pieces
        uint32_t k = 0;
        while (k < cur->ntaa_src && !(cur->taa_src[k][0] == acc->taa_src[j][0] && cur->taa_src[k][1] == acc->taa_src[j][1])) k++;
        if (k == cur->ntaa_src && cur->ntaa_src < 4u) {
            cur->taa_src[k][0] = acc->taa_src[j][0]; cur->taa_src[k][1] = acc->taa_src[j][1]; cur->ntaa_src++;
        }
    }
    for (uint32_t j = 0; j < acc->ntaa_pyr; j++) {
        uint32_t k = 0;
        while (k < cur->ntaa_pyr && cur->taa_pyr[k] != acc->taa_pyr[j]) k++;
        if (k == cur->ntaa_pyr && cur->ntaa_pyr < 4u) cur->taa_pyr[cur->ntaa_pyr++] = acc->taa_pyr[j];
    }
}

static int tsharp_is_surface_candidate(const uint32_t *t, uint64_t base, tgt_t *out)
{
    uint32_t type = t[3] >> 28, dfmt = (t[1] >> 20) & 0x3Fu, nfmt = (t[1] >> 26) & 0xFu;
    if (type != 9u || base < 0x100000ull || base >= (1ull << 47) || (base & 0xFFull)) return 0;
    uint32_t base_lvl = (t[3] >> 12) & 0xFu, last_lvl = (t[3] >> 16) & 0xFu, tile = (t[3] >> 20) & 0x1Fu;
    if (base_lvl != 0u || last_lvl != 0u || tile == 8u) return 0;   // single-mip tiled 2D surface only
    if ((t[4] & 0x1FFFu) != 0u || (t[4] >> 27) != 0u || (t[5] & 0x1FFFFFu) != 0u) return 0;
    uint32_t w = (t[2] & 0x3FFFu) + 1u, h_raw = ((t[2] >> 14) & 0x3FFFu) + 1u;
    uint32_t pitch = ((t[4] >> 13) & 0x3FFFu) + 1u;
    uint32_t h = unpad_alloc_h(w, h_raw);
    if (w < 640u || w > 4096u || h < 360u || h > 2304u || pitch < w || pitch > 4096u || (pitch & 7u) != 0u) return 0;
    // Aspect ratio: |w * 1080 - h * 1920| <= 16 * 1080, ~16:9 (within 10%), or half-width 8:9 checkerboard
    int64_t ar_diff = (int64_t)w * 1080ll - (int64_t)h * 1920ll;
    if (ar_diff < 0) ar_diff = -ar_diff;
    uint64_t lhs = (uint64_t)w * 9u, rhs = (uint64_t)h * 16u;
    int ar_ok = ((uint64_t)ar_diff <= 16ull * 1080ull) ||
                (lhs * 100u >= rhs * 90u && lhs * 100u <= rhs * 110u) ||
                (lhs * 200u >= rhs * 95u && lhs * 200u <= rhs * 105u);
    if (!ar_ok) return 0;
    int is_vel = ((dfmt == 5u || dfmt == 12u) && (nfmt == 7u || nfmt == 1u || nfmt == 0u)) ||
                 (dfmt == 3u && (nfmt == 0u || nfmt == 1u)) ||
                 (dfmt == 11u && nfmt == 7u);
    int is_z32 = ((dfmt == 4u || dfmt == 22u) && nfmt == 7u);
    int is_z24 = ((dfmt == 20u || dfmt == 21u) && nfmt == 0u);
    int is_z16 = (dfmt == 2u && nfmt == 0u);
    if (!is_vel && !is_z32 && !is_z24 && !is_z16) return 0;
    memset(out, 0, sizeof(*out));
    out->base = base;
    out->d.depth = (is_z32 || is_z24 || is_z16) ? 1u : 0u;
    out->d.fmt = is_z32 ? 3u : is_z24 ? 2u : is_z16 ? 1u : dfmt;
    out->d.num = is_z32 ? 7u : (is_z24 || is_z16) ? 0u : nfmt;
    out->d.pitch = pitch;
    out->d.alloc_h = (h_raw + 7u) & ~7u;
    out->d.tile = tile;
    out->w = w;
    out->h = h;
    out->bpp = out->d.depth ? (is_z16 ? 2u : 4u) : pm4_cb_bpp(dfmt);
    out->size = (uint64_t)out->d.pitch * out->d.alloc_h * out->bpp;
    out->slot = out->d.depth ? 8u : 0u;
    return 1;
}

// ---- T# (image resource) recognition for "was this target sampled later" ----
static void tsharp_match(pm4_frame_t *f, const uint32_t *t, int cs)
{
    uint32_t type = t[3] >> 28, dfmt = (t[1] >> 20) & 0x3Fu;
    if (!(type == 9 || type == 13 || type == 14 || type == 15) || !dfmt) return;   // 2D, 2D array, 2D MSAA (array)
    // T# word 0/1: BASE_ADDRESS is 38 bits (address >> 8) = word 0 + word 1 bits 5:0; bits 7:6 are MTYPE_L2
    // (shadPS4 AmdGpu::Image), so they must not take part in the address compare
    uint64_t base = ((uint64_t)t[0] << 8) | ((uint64_t)(t[1] & 0x3Fu) << 40);
    if (base < 0x100000ull || base >= (1ull << 44) || ((t[1] >> 8) & 0xFFFu) != 0u) return;
    if (f->taa_in) taa_note(f, t, base);
    if (!f->pro_disp.seen_t && f->ndisplay > 0u) {
        for (uint32_t di = 0; di < f->ndisplay; di++) {
            if (f->display[di] == base) {
                f->pro_disp.seen_t  = 1u;
                f->pro_disp.t_tile  = (t[3] >> 20) & 0x1Fu;
                f->pro_disp.t_dfmt  = dfmt;
                f->pro_disp.t_nfmt  = (t[1] >> 26) & 0xFu;
                f->pro_disp.t_w     = (t[2] & 0x3FFFu) + 1u;
                f->pro_disp.t_h     = ((t[2] >> 14) & 0x3FFFu) + 1u;
                f->pro_disp.t_pitch = ((t[4] >> 13) & 0x3FFFu) + 1u;
                f->pro_disp.t6      = t[6];
                break;
            }
        }
    }
    int matched = 0;
    for (uint32_t i = 0; i < f->nrt; i++) {
        pm4_rt_t *r = &f->rt[i];
        if (r->base != base || !r->draws) continue;
        matched = 1;
        if (!r->samp_draw) { r->samp_draw = f->draws + f->dispatches + 1u; memcpy(r->samp_t, t, sizeof(r->samp_t)); }
        r->samp_last = f->draws + f->dispatches + 1u;
        if (cs) r->samp_cs++; else r->samp_ps++;
        r->flags |= PM4RT_SAMPLED;
        // Refine active dimensions from the sampling T# when the draw scissors were left at full allocation size
        if (type == 9u) {
            uint32_t tw = (t[2] & 0x3FFFu) + 1u, th = unpad_alloc_h(tw, ((t[2] >> 14) & 0x3FFFu) + 1u);
            if (tw >= 320u && tw <= r->d.pitch && th >= 180u && th <= r->d.alloc_h &&
                (tw <= r->w && th <= r->h) && (tw < r->w || th < r->h)) {
                r->w = tw; r->h = th;
            }
        }
        f->tsharp_hits++;
    }
    if (!matched && (f->mode & PM4_FULL)) {
        tgt_t st;
        if (tsharp_is_surface_candidate(t, base, &st)) {
            for (uint32_t i = 0; i < f->ndisplay; i++)
                if (ranges_overlap(f->display[i], 1, st.base, st.size)) return;
            pm4_rt_t *r = find_rt(f, &st, 1);
            if (r) {
                if (!r->draws) {
                    r->flags |= PM4RT_TSONLY;   // the ranking still sees the placeholders; see pm4scan.h
                    r->draws = 20u;
                    r->zdraws = 20u;
                    r->w = st.w;
                    r->h = st.h;
                    r->slot_mask |= 1u << st.slot;
                    if (st.d.depth) r->zfunc[6] = 20u;
                }
                r->last_draw = f->draws;
                r->last_pass = f->passes;
                if (!r->samp_draw) {
                    r->samp_draw = f->draws + f->dispatches + 1u;
                    memcpy(r->samp_t, t, sizeof(r->samp_t));
                }
                r->samp_last = f->draws + f->dispatches + 1u;
                if (cs) r->samp_cs++; else r->samp_ps++;
                r->flags |= PM4RT_SAMPLED;
                f->tsharp_hits++;
            }
        }
    }
}

static int tbl_seen(pm4_frame_t *f, uint64_t p)
{
    uint32_t h = (uint32_t)((p >> 4) * 0x9E3779B1u) & 255u;
    // work-notify (gv_scan titles, budget_fine): the low 8 bits of the product depend only on the low 8 bits of p >> 4,
    // so tables 256 bytes apart land on 16 of the 256 slots and the set is 'full' after ~30 tables (later tables
    // counted as seen and skipped); the high bits of a 64-bit product spread them
    if (f->budget_fine) h = (uint32_t)(((p >> 3) * 0x9E3779B97F4A7C15ull) >> 56);
    for (int i = 0; i < 16; i++) {
        uint32_t j = (h + (uint32_t)i) & 255u;
        if (f->seen_tbl[j] == p) return 1;
        if (!f->seen_tbl[j]) { f->seen_tbl[j] = p; return 0; }
    }
    return 1;   // table full: treat as seen (bounds the work)
}

static uint32_t readable_table_dwords_(pm4_frame_t *f, const uint32_t *tb);
// crash2: the span pm4_snap_raw will read (rounded to 16 bytes at both ends, as pm4_snap_raw does) is checked again without the
// cache right before the read; a span that is gone or protected now is not read
static uint32_t readable_table_dwords(pm4_frame_t *f, const uint32_t *tb)
{
    uint32_t n = readable_table_dwords_(f, tb), n1 = n;
    if (n && f->region_end) {   // crashfix (CUSA29533): never read past the end of the readable region(s) the table is in
        uintptr_t a0 = (uintptr_t)tb, re = f->region_end(tb, f->user), re1 = re;
        // 7a: a table that crosses into the next VM region (adjacent mappings, both readable) is not cut at the first one's
        // end: follow region_end at each end while under the largest table read
        while (re > a0 && re - a0 < 128u * 4u) {
            uintptr_t nx = f->region_end((const void *)re, f->user);
            if (nx <= re) break;
            re = nx;
        }
        if (re > a0 && (re - a0) / 4u < n) n = (uint32_t)((re - a0) / 4u);
        if (re1 > a0 && (re1 - a0) / 4u < n1) n1 = (uint32_t)((re1 - a0) / 4u);
    }
    if (!n || !f->readable_fresh) return n;
    // 7a: the joined span first; when it is gone now, the first region's part alone, as before 7a
    for (uint32_t m = n; m; m = n1 < m ? n1 : 0u) {
        uintptr_t a = (uintptr_t)tb, s0 = a & ~(uintptr_t)15u, e0 = (a + (uintptr_t)m * 4u + 15u) & ~(uintptr_t)15u;
        if (f->readable_fresh((const void *)s0, (size_t)(e0 - s0), f->user)) return m;
    }
    f->tables_gone++;
    return 0;
}
static uint32_t readable_table_dwords_(pm4_frame_t *f, const uint32_t *tb)
{
    if (!f->readable) return 0;
    if (f->readable(tb, 128u * 4u, f->user)) return 128u;
    uint32_t dw_to_page = (uint32_t)((0x4000u - ((uintptr_t)tb & 0x3FFFu)) / 4u);
    if (dw_to_page >= 8u && dw_to_page < 128u && f->readable(tb, (size_t)dw_to_page * 4u, f->user))
        return dw_to_page;
    static const uint32_t probes[4] = { 64u, 32u, 16u, 8u };
    for (int k = 0; k < 4; k++) {
        if (f->readable(tb, (size_t)probes[k] * 4u, f->user)) return probes[k];
    }
    return 0;
}

// 4-dword V# constant buffer check (64..4096 B). Rejects ADD_TID_ENABLE (bit 23 of w[3]) ONLY;
// bit 29 (MTYPE, set by GNM in e.g. 0x20077fac) is NOT filtered.
static int pm4_vsharp_cb(const uint32_t *w, uint64_t *base_out, uint32_t *bytes_out)
{
    if ((w[3] >> 30) != 0u) return 0;
    uint32_t dfmt = (w[3] >> 15) & 0xFu;
    if (dfmt == 0u || dfmt == 15u) return 0;
    if ((w[3] >> 23) & 1u) return 0;
    if ((w[1] >> 30) != 0u) return 0;
    for (int c = 0; c < 4; c++) {
        uint32_t sel = (w[3] >> (3 * c)) & 7u;
        if (sel == 2u || sel == 3u) return 0;
    }
    uint64_t base = ((uint64_t)(w[1] & 0xFFFFu) << 32) | (uint64_t)(w[0] & ~3u);
    base &= (1ull << 44) - 1ull;   // CAMLIVE: GNM Gnm::Buffer stores MTYPE/RO in w1[15:12]; GPU VA is 44-bit
    uint32_t stride = (w[1] >> 16) & 0x3FFFu;
    uint64_t bytes = (uint64_t)w[2] * (stride ? (uint64_t)stride : 1ull);
    if (bytes < 64ull || bytes > 4096ull || base < 0x100000ull || base >= (1ull << 47)) return 0;
    *base_out = base;
    *bytes_out = (uint32_t)bytes;
    return 1;
}

static int cam_zslot_for(pm4_frame_t *f, uint64_t zbase)
{
    if (!zbase) return -1;
    for (uint32_t i = 0; i < f->ncam_z; i++)
        if (f->cam_z_base[i] == zbase) return (int)i;
    if (f->ncam_z >= PM4_CAM_ZSLOTS) return -1;
    uint32_t s = f->ncam_z++;
    f->cam_z_base[s] = zbase;
    return (int)s;
}

static void cam_touch_slot(pm4_frame_t *f, uint32_t idx, uint32_t stage_flag, int zslot, uint32_t ev_id)
{
    if (idx >= f->ncam_cb) return;
    pm4_cam_cb_t *c = &f->cam_cb[idx];
    c->flags |= stage_flag;
    if (c->last_ev == ev_id) return;
    c->last_ev = ev_id;
    if (stage_flag == PM4_CAMF_CS) {
        c->cs_disps++;
    } else if (zslot >= 0 && zslot < PM4_CAM_ZSLOTS) {
        if (c->zd_by_z[zslot] < 0xFFFFu) c->zd_by_z[zslot]++;
        c->zd_total++;
    }
}

static int cam_record_cb(pm4_frame_t *f, uint64_t base, uint32_t bytes, uint32_t kind_flag,
                         uint8_t stage, uint8_t ud_slot, uint16_t tbl_dw, int zslot, uint32_t ev_id)
{
    uint32_t stage_flag = (stage == 0u) ? PM4_CAMF_VS : (stage == 1u) ? PM4_CAMF_PS : PM4_CAMF_CS;
    uint32_t same_skip = 0;
    for (uint32_t i = 0; i < f->ncam_cb; i++) {
        pm4_cam_cb_t *c = &f->cam_cb[i];
        if (c->base != base || !(c->flags & kind_flag)) continue;
        if (stage == 0u && c->stage == 0u && c->ud_slot != ud_slot && c->tbl_dw == 0xFFFFu && tbl_dw == 0xFFFFu) {
            same_skip = 1;
            break;
        }
    }
    if (!same_skip)
    for (uint32_t i = 0; i < f->ncam_cb; i++) {
        if (f->cam_cb[i].base == base && (f->cam_cb[i].flags & kind_flag)) {
            if (bytes > f->cam_cb[i].bytes && bytes <= 4096u) f->cam_cb[i].bytes = bytes;
            if (stage == 0u && f->cam_cb[i].stage != 0u) {
                f->cam_cb[i].stage = 0u;
                f->cam_cb[i].ud_slot = ud_slot;
                f->cam_cb[i].tbl_dw = tbl_dw;
            }
            cam_touch_slot(f, i, stage_flag, zslot, ev_id);
            return (int)i;
        }
    }
    if (same_skip) {
        for (uint32_t i = 0; i < f->ncam_cb; i++) {
            pm4_cam_cb_t *c = &f->cam_cb[i];
            if (c->base == base && (c->flags & kind_flag) && c->stage == stage && c->ud_slot == ud_slot && c->tbl_dw == tbl_dw) {
                if (bytes > c->bytes && bytes <= 4096u) c->bytes = bytes;
                cam_touch_slot(f, i, stage_flag, zslot, ev_id);
                return (int)i;
            }
        }
    }
    // CAMFIX: ring-allocated / per-draw CBs and EUD tables (a fresh address every draw at the same binding: CUSA00207
    // VS ud 2 tables, CUSA05571 ud 2 / ud 12 in wave4) are one binding, as gvcam keys its candidates. Credit the binding
    // (kind, stage, ud_slot, tbl_dw; a V# also by size) so it can reach the >= 50 % main-depth share and does not fill
    // the 64-entry pool with 1-draw copies (wave4 replays: pool full after ~60 of 1080 / 1195 draws, 0 ranked).
    for (uint32_t i = 0; i < f->ncam_cb; i++) {
        pm4_cam_cb_t *c = &f->cam_cb[i];
        if (!(c->flags & kind_flag) || c->stage != stage || c->ud_slot != ud_slot || c->tbl_dw != tbl_dw) continue;
        if (kind_flag == PM4_CAMF_VSHARP) {
            if (c->bytes != bytes) continue;
        } else if (bytes < c->bytes && bytes >= 64u) {
            c->bytes = bytes;   // SRT: the smallest readable span of the binding (the watch checks exp_bytes readable)
        }
        c->flags |= PM4_CAMF_RING;
        cam_touch_slot(f, i, stage_flag, zslot, ev_id);
        return (int)i;
    }
    uint32_t idx = f->ncam_cb;
    if (idx >= PM4_MAX_CAM_CB) {
        // Evict an old 1-draw per-object CB so global/late CS TAA camera CBs are never starved
        int evict = -1;
        for (uint32_t i = 0; i < PM4_MAX_CAM_CB; i++) {
            const pm4_cam_cb_t *c = &f->cam_cb[i];
            if ((c->flags & PM4_CAMF_CSTAA) == 0u && zslot >= 0 && c->zd_total == 0u && c->cs_disps <= 1u && c->last_ev + 32u <= ev_id) {
                evict = (int)i;
                break;
            }
            if (c->zd_total <= 1u && c->cs_disps == 0u && f->draws > c->first_draw + 3u) {
                evict = (int)i;
                break;
            }
        }
        // CAMFIX: a pool full of small early-pass CBs (wave4 CUSA05571: 64 shadow-map per-object V#s of 2..9 draws by draw
        // 61 of 1195) must not lock out the geometry pass: evict the smallest idle one (<= 8 draws, untouched for 32 events)
        for (uint32_t j = 0; evict < 0 && j < PM4_MAX_CAM_CB; j++) {
            const pm4_cam_cb_t *d = &f->cam_cb[j];
            if (d->zd_total > 8u || d->cs_disps != 0u || d->last_ev + 32u > ev_id) continue;
            uint32_t k = j;   // the smallest (then the oldest) idle entry from here on
            for (uint32_t m = j + 1u; m < PM4_MAX_CAM_CB; m++) {
                const pm4_cam_cb_t *e = &f->cam_cb[m];
                if (e->zd_total > 8u || e->cs_disps != 0u || e->last_ev + 32u > ev_id) continue;
                if (e->zd_total < f->cam_cb[k].zd_total ||
                    (e->zd_total == f->cam_cb[k].zd_total && e->last_ev < f->cam_cb[k].last_ev)) k = m;
            }
            evict = (int)k;
        }
        // CAMLIVE2: if all 64 slots hold early-pass/shadow/compute CBs (e.g. CUSA00207 40+ shadow + CS bindings),
        // evict the smallest entry (< 16 zdraws) untouched for >= 64 events, or an idle 1-dispatch non-TAA CS V#
        for (uint32_t j = 0; evict < 0 && j < PM4_MAX_CAM_CB; j++) {
            const pm4_cam_cb_t *d = &f->cam_cb[j];
            int idle_cs = (zslot >= 0 && d->zd_total == 0u && d->cs_disps <= 1u && d->last_ev + 4u <= ev_id);
            if ((d->flags & PM4_CAMF_CSTAA) || (!idle_cs && (d->zd_total >= 16u || d->last_ev + 64u > ev_id))) continue;
            uint32_t k = j;
            for (uint32_t m = j + 1u; m < PM4_MAX_CAM_CB; m++) {
                const pm4_cam_cb_t *e = &f->cam_cb[m];
                int e_cs = (zslot >= 0 && e->zd_total == 0u && e->cs_disps <= 1u && e->last_ev + 4u <= ev_id);
                if ((e->flags & PM4_CAMF_CSTAA) || (!e_cs && (e->zd_total >= 16u || e->last_ev + 64u > ev_id))) continue;
                if (e->zd_total < f->cam_cb[k].zd_total ||
                    (e->zd_total == f->cam_cb[k].zd_total && e->last_ev < f->cam_cb[k].last_ev)) k = m;
            }
            evict = (int)k;
        }
        if (evict >= 0 && zslot < 0 && f->cam_cb[evict].zd_total > 1u) evict = -1;
        if (evict < 0) return -1;
        idx = (uint32_t)evict;
        for (uint32_t m = 0; m < f->ncam_tbl; m++) f->cam_tbl_mask[m] &= ~(1ull << idx);
        for (uint32_t m = 0; m < f->ncam_tbl_ext; m++) f->cam_tbl_ext_mask[m] &= ~(1ull << idx);
    } else {
        f->ncam_cb++;
    }
    pm4_cam_cb_t *c = &f->cam_cb[idx];
    memset(c, 0, sizeof(*c));
    c->base = base;
    c->bytes = bytes;
    c->flags = kind_flag | stage_flag;
    c->stage = stage;
    c->ud_slot = ud_slot;
    c->tbl_dw = tbl_dw;
    c->first_draw = f->draws;
    cam_touch_slot(f, idx, stage_flag, zslot, ev_id);
    return (int)idx;
}

static void cam_tbl_bind(pm4_frame_t *f, uint64_t tbl_ptr, int cb_idx)
{
    if (cb_idx < 0 || cb_idx >= 64) return;
    for (uint32_t m = 0; m < f->ncam_tbl; m++) {
        if (f->cam_tbl_ptr[m] == tbl_ptr) {
            f->cam_tbl_mask[m] |= (1ull << cb_idx);
            return;
        }
    }
    if (f->ncam_tbl < PM4_CAM_TBL_CACHE) {
        uint32_t m = f->ncam_tbl++;
        f->cam_tbl_ptr[m] = tbl_ptr;
        f->cam_tbl_mask[m] = (1ull << cb_idx);
        return;
    }
    for (uint32_t m = 0; m < f->ncam_tbl_ext; m++) {
        if (f->cam_tbl_ext_ptr[m] == tbl_ptr) {
            f->cam_tbl_ext_mask[m] |= (1ull << cb_idx);
            return;
        }
    }
    if (f->ncam_tbl_ext < PM4_CAM_TBL_EXT) {
        uint32_t m = f->ncam_tbl_ext++;
        f->cam_tbl_ext_ptr[m] = tbl_ptr;
        f->cam_tbl_ext_mask[m] = (1ull << cb_idx);
    }
}

static void cam_credit_tbl(pm4_frame_t *f, uint64_t tbl_ptr, uint8_t stage, int zslot, uint32_t ev_id)
{
    uint32_t stage_flag = (stage == 0u) ? PM4_CAMF_VS : (stage == 1u) ? PM4_CAMF_PS : PM4_CAMF_CS;
    for (uint32_t m = 0; m < f->ncam_tbl; m++) {
        if (f->cam_tbl_ptr[m] != tbl_ptr) continue;
        uint64_t mask = f->cam_tbl_mask[m];
        for (uint32_t idx = 0; mask && idx < f->ncam_cb; idx++) {
            if (mask & (1ull << idx)) {
                mask &= ~(1ull << idx);
                cam_touch_slot(f, idx, stage_flag, zslot, ev_id);
            }
        }
        return;
    }
    for (uint32_t m = 0; m < f->ncam_tbl_ext; m++) {
        if (f->cam_tbl_ext_ptr[m] != tbl_ptr) continue;
        uint64_t mask = f->cam_tbl_ext_mask[m];
        for (uint32_t idx = 0; mask && idx < f->ncam_cb; idx++) {
            if (mask & (1ull << idx)) {
                mask &= ~(1ull << idx);
                cam_touch_slot(f, idx, stage_flag, zslot, ev_id);
            }
        }
        return;
    }
    // CAMLIVE: seen_tbl[256] full (CUSA00207: 208 shadow EUD tables saturate open-addressing before geometry draws, so
    // every new geometry ring SRT gets tbl_seen==1 without ever entering cam_tbl_ext): match tbl_ptr against f->sh user
    // data for this stage and credit any already-discovered direct ring SRT binding of that (stage, ud_slot).
    const uint32_t *ud = f->sh + (stage == 0u ? SH_USER_DATA_VS_0 : stage == 1u ? SH_USER_DATA_PS_0 : SH_COMPUTE_USER_DATA_0);
    for (uint32_t s = 0; s + 2u <= 16u; s++) {
        if (((uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32)) != tbl_ptr) continue;
        for (uint32_t idx = 0; idx < f->ncam_cb; idx++) {
            const pm4_cam_cb_t *c = &f->cam_cb[idx];
            if ((c->flags & (PM4_CAMF_SRT | PM4_CAMF_RING)) == (PM4_CAMF_SRT | PM4_CAMF_RING) &&
                c->stage == stage && c->ud_slot == s && c->tbl_dw == 0xFFFFu)
                cam_touch_slot(f, idx, stage_flag, zslot, ev_id);
        }
        break;
    }
}

static void cam_watch_hit(pm4_cam_watch_t *cw, uint64_t b, uint32_t sz)
{
    if (!cw->found) {
        cw->resolved_base = b;
        cw->resolved_bytes = sz;
        cw->found = 1u;
        return;
    }
    uint8_t lim = cw->max_alt <= PM4_CAM_ALT_MAX ? cw->max_alt : PM4_CAM_ALT_MAX;
    if (cw->resolved_base == b || cw->nalt >= lim) return;
    for (uint32_t i = 0; i < cw->nalt; i++)
        if (cw->alt_base[i] == b) return;
    cw->alt_base[cw->nalt] = b;
    cw->alt_bytes[cw->nalt] = sz;
    cw->nalt++;
}

// crash3: the camera watch walks read a V# (16 bytes) or a nested pointer (8 bytes) of game memory in place: the same
// uncached second check as readable_table_dwords (a cached yes from earlier in the frame is not enough)
static int watch_rd(pm4_frame_t *f, const void *p, size_t n)
{
    if (!f->readable(p, n, f->user)) return 0;
    if (f->readable_fresh && !f->readable_fresh(p, n, f->user)) { f->tables_gone++; return 0; }
    return 1;
}
static int cam_watch_step_v2(pm4_frame_t *f, uint8_t stage, const uint32_t *ud)
{
    int use_v2 = 0;
    for (uint32_t w = 0; w < f->ncam_watch && w < PM4_MAX_CAM_WATCH; w++)
        if (f->cam_watch[w].max_alt > 0u || f->cam_watch[w].kind != 0u) { use_v2 = 1; break; }
    if (!use_v2) return 0;
    for (uint32_t w = 0; w < f->ncam_watch && w < PM4_MAX_CAM_WATCH; w++) {
        pm4_cam_watch_t *cw = &f->cam_watch[w];
        uint8_t lim = cw->max_alt <= PM4_CAM_ALT_MAX ? cw->max_alt : PM4_CAM_ALT_MAX;
        if (cw->stage != stage || (cw->found >= 1u && cw->nalt >= lim)) continue;
        if (stage == 2u && f->draws < cw->min_draws) continue;
        uint32_t s = cw->ud_slot;
        if (cw->kind == 0u) {
            if (cw->tbl_dw == 0xFFFFu) {
                if (s + 4u > 16u) continue;
                uint64_t b = 0; uint32_t sz = 0;
                if (pm4_vsharp_cb(ud + s, &b, &sz) && (!cw->exp_bytes || sz == cw->exp_bytes))
                    cam_watch_hit(cw, b, sz);
            } else if (s + 2u <= 16u && f->readable) {
                uint64_t p = (uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32);
                if ((p & 3u) || p < 0x100000ull || p >= (1ull << 47)) continue;
                const uint32_t *vp = (const uint32_t *)(uintptr_t)(p + (uint64_t)cw->tbl_dw * 4u);
                if (!watch_rd(f, vp, 16u)) continue;
                uint64_t b = 0; uint32_t sz = 0;
                if (pm4_vsharp_cb(vp, &b, &sz) && (!cw->exp_bytes || sz == cw->exp_bytes))
                    cam_watch_hit(cw, b, sz);
            }
        } else if (cw->tbl_dw != 0xFFFFu && (cw->tbl_dw & PM4_CAM_NESTED)) {
            if (s + 2u > 16u || !f->readable) continue;
            uint64_t p = (uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32);
            if ((p & 3u) || p < 0x100000ull || p >= (1ull << 47)) continue;
            const uint32_t *tp = (const uint32_t *)(uintptr_t)(p + (uint64_t)(cw->tbl_dw & ~PM4_CAM_NESTED) * 4u);
            if (!watch_rd(f, tp, 8u)) continue;
            uint64_t p2 = (uint64_t)tp[0] | ((uint64_t)tp[1] << 32);
            uint32_t sz = cw->exp_bytes ? cw->exp_bytes : 256u;
            if ((p2 & 15u) || p2 < 0x10000000ull || p2 >= (1ull << 47)) continue;
            if (f->readable((const void *)(uintptr_t)p2, sz, f->user))
                cam_watch_hit(cw, p2, sz);
        } else {
            if (s + 2u > 16u || !f->readable) continue;
            uint64_t p = (uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32);
            uint32_t sz = cw->exp_bytes ? cw->exp_bytes : 512u;
            if ((p & 15u) || p < 0x10000000ull || p >= (1ull << 47)) continue;
            if (f->readable((const void *)(uintptr_t)p, sz, f->user))
                cam_watch_hit(cw, p, sz);
        }
    }
    if (f->watch_only && f->ncam_watch) {
        int done = 1;
        for (uint32_t w = 0; w < f->ncam_watch && w < PM4_MAX_CAM_WATCH; w++) {
            uint8_t lim = f->cam_watch[w].max_alt <= PM4_CAM_ALT_MAX ? f->cam_watch[w].max_alt : PM4_CAM_ALT_MAX;
            if (!f->cam_watch[w].found || f->cam_watch[w].nalt < lim) { done = 0; break; }
        }
        f->watch_done = done;
    }
    return 1;
}

static void cam_watch_step(pm4_frame_t *f, uint8_t stage, const uint32_t *ud)
{
    if (cam_watch_step_v2(f, stage, ud)) return;
    for (uint32_t w = 0; w < f->ncam_watch && w < PM4_MAX_CAM_WATCH; w++) {
        pm4_cam_watch_t *cw = &f->cam_watch[w];
        if (cw->stage != stage || cw->found >= 1u) continue;
        if (stage == 2u && f->draws < cw->min_draws) continue;
        uint32_t s = cw->ud_slot;
        if (cw->kind == 0u) {   // V# constant buffer
            if (cw->tbl_dw == 0xFFFFu) {
                if (s + 4u > 16u) continue;
                uint64_t b = 0; uint32_t sz = 0;
                if (pm4_vsharp_cb(ud + s, &b, &sz) && (!cw->exp_bytes || sz == cw->exp_bytes)) {
                    cw->resolved_base = b; cw->resolved_bytes = sz; cw->found = 1u;
                }
            } else if (s + 2u <= 16u && f->readable) {
                uint64_t p = (uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32);
                if ((p & 3u) || p < 0x100000ull || p >= (1ull << 47)) continue;
                const uint32_t *vp = (const uint32_t *)(uintptr_t)(p + (uint64_t)cw->tbl_dw * 4u);
                if (!watch_rd(f, vp, 16u)) continue;
                uint64_t b = 0; uint32_t sz = 0;
                if (pm4_vsharp_cb(vp, &b, &sz) && (!cw->exp_bytes || sz == cw->exp_bytes)) {
                    cw->resolved_base = b; cw->resolved_bytes = sz; cw->found = 1u;
                }
            }
        } else if (cw->tbl_dw != 0xFFFFu && (cw->tbl_dw & PM4_CAM_NESTED)) {   // camtrust: pointer at table dword
            if (s + 2u > 16u || !f->readable) continue;
            uint64_t p = (uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32);
            if ((p & 3u) || p < 0x100000ull || p >= (1ull << 47)) continue;
            const uint32_t *tp = (const uint32_t *)(uintptr_t)(p + (uint64_t)(cw->tbl_dw & ~PM4_CAM_NESTED) * 4u);
            if (!watch_rd(f, tp, 8u)) continue;
            uint64_t p2 = (uint64_t)tp[0] | ((uint64_t)tp[1] << 32);
            uint32_t sz = cw->exp_bytes ? cw->exp_bytes : 256u;
            if ((p2 & 7u) || p2 < 0x100000ull || p2 >= (1ull << 47)) continue;
            if (f->readable((const void *)(uintptr_t)p2, sz, f->user)) {
                cw->resolved_base = p2; cw->resolved_bytes = sz; cw->found = 1u;
            }
        } else {                // direct 2-dword SRT pointer
            if (s + 2u > 16u || !f->readable) continue;
            uint64_t p = (uint64_t)ud[s] | ((uint64_t)ud[s + 1u] << 32);
            uint32_t sz = cw->exp_bytes ? cw->exp_bytes : 512u;
            if ((p & 3u) || p < 0x100000ull || p >= (1ull << 47)) continue;
            if (f->readable((const void *)(uintptr_t)p, sz, f->user)) {
                cw->resolved_base = p; cw->resolved_bytes = sz; cw->found = 1u;
            }
        }
    }
    if (f->watch_only && f->ncam_watch) {
        int done = 1;
        for (uint32_t w = 0; w < f->ncam_watch && w < PM4_MAX_CAM_WATCH; w++)
            if (!f->cam_watch[w].found) { done = 0; break; }
        f->watch_done = done;
    }
}

// 16 user-data dwords of a shader stage: inline T# (8 dwords) or a pointer (2 dwords) to a table of descriptors.
// GNM puts small resource sets inline in user SGPRs and larger ones behind a pointer (Gnm::InputUsageSlot
// kShaderInputUsageImmResource / kShaderInputUsagePtrResourceTable / ExtendedUserData). We do not know the shader's
// input usage table, so both readings are tried; inside EUD tables, descriptors are 2-dword (8-byte) aligned because
// 64-bit pointers occupy 2 dwords before 8-dword T# descriptors.
typedef struct { uint64_t base, bytes; } cs_vbuf_t;

static void cscopy_add(pm4_frame_t *f, uint64_t a, uint64_t b, uint64_t bytes)
{
    if (a == b) return;
    for (uint32_t i = 0; i < f->ncscopy; i++)
        if (f->cscopy[i].bytes == bytes &&
            ((f->cscopy[i].a == a && f->cscopy[i].b == b) || (f->cscopy[i].a == b && f->cscopy[i].b == a)))
            return;
    if (f->ncscopy < PM4_MAX_CSCOPY) {
        f->cscopy[f->ncscopy].a = a;
        f->cscopy[f->ncscopy].b = b;
        f->cscopy[f->ncscopy].bytes = bytes;
        f->ncscopy++;
    }
}

// Recognise a 256B-aligned GCN7 V# buffer descriptor (SQ_BUF_RSRC_WORD0..3) covering a surface-sized byte range.
// On PS4 GNM, word 1 bits 11:0 hold BASE_ADDRESS_HI (44-bit GPU VA) while bits 15:12 hold Gnm::Buffer metadata.
static void vsharp_collect(cs_vbuf_t *vb, uint32_t *nvb, uint32_t cap, const uint32_t *v)
{
    if ((v[0] & 0xFFu) != 0u || (v[3] >> 30) != 0u) return;
    uint32_t dfmt = (v[3] >> 15) & 0xFu, nfmt = (v[3] >> 12) & 7u;
    if (dfmt == 0u || dfmt == 15u || nfmt == 7u) return;   // raw copy V# uses integer nfmt, not FLOAT (7)
    uint64_t base = (uint64_t)v[0] | ((uint64_t)(v[1] & 0xFFFu) << 32);
    if (base < 0x100000ull || base >= (1ull << 44)) return;
    uint32_t stride = (v[1] >> 16) & 0x3FFFu;
    if (!(stride == 0u || stride == 1u || stride == 2u || stride == 4u || stride == 8u || stride == 16u)) return;
    uint64_t bytes = stride ? (uint64_t)stride * v[2] : (uint64_t)v[2];
    if (bytes < 640ull * 360ull * 2ull || bytes > (64ull << 20)) return;
    for (uint32_t i = 0; i < *nvb; i++)
        if (vb[i].base == base && vb[i].bytes == bytes) return;
    if (*nvb < cap) { vb[*nvb].base = base; vb[*nvb].bytes = bytes; (*nvb)++; }
}

static void zop_record(pm4_frame_t *f, uint64_t base, uint32_t pitch, uint32_t fmt, int is_decomp)
{
    uint32_t k = 0;
    for (; k < f->nzop; k++) {
        if (f->zop[k].base == base && f->zop[k].fmt == fmt &&
            (!f->zop[k].pitch || !pitch || f->zop[k].pitch == pitch)) {
            if (!f->zop[k].pitch && pitch) f->zop[k].pitch = pitch;
            break;
        }
    }
    if (k == f->nzop) {
        if (f->nzop >= PM4_MAX_ZOP) return;
        k = f->nzop++;
        memset(&f->zop[k], 0, sizeof(f->zop[k]));
        f->zop[k].base = base; f->zop[k].pitch = pitch; f->zop[k].fmt = fmt;
    }
    if (is_decomp) { f->zop[k].ndec++; f->zop[k].end_c = 0; }
    else { f->zop[k].has_c = 1; f->zop[k].end_c = 1; }
}

static void zop_sync_rt(pm4_frame_t *f, int include_tsonly)
{
    for (uint32_t i = 0; i < f->nrt; i++) {
        pm4_rt_t *r = &f->rt[i];
        if (!r->d.depth || (!include_tsonly && !r->wdraws)) continue;
        for (uint32_t k = 0; k < f->nzop; k++) {
            if (f->zop[k].base == r->base && f->zop[k].fmt == r->d.fmt &&
                (!f->zop[k].pitch || f->zop[k].pitch == r->d.pitch)) {
                if (f->zop[k].ndec && r->wdraws) {
                    r->flags |= PM4RT_DECOMP;
                    if (f->zop[k].ndec > r->decomp) r->decomp = f->zop[k].ndec;
                }
                if (f->zop[k].ndec && f->zop[k].end_c) r->flags |= PM4RT_HTILE_DIRTY;
                else r->flags &= ~PM4RT_HTILE_DIRTY;
                break;
            }
        }
    }
}

static void scan_user_data_(pm4_frame_t *f, const uint32_t *ud, uint8_t stage, int zslot, uint64_t *t0p);
static void scan_user_data(pm4_frame_t *f, const uint32_t *ud, uint8_t stage, int zslot)
{
    uint64_t t0 = 0;   // time of the first table this call reads (tables_us, the cost the budget mostly goes to)
    scan_user_data_(f, ud, stage, zslot, &t0);
    if (t0) { f->tables_us += (uint32_t)(f->clock(f->user) - t0); if (f->budget_fine) f->tbl_dirty = 1; }
}
static void scan_user_data_(pm4_frame_t *f, const uint32_t *ud, uint8_t stage, int zslot, uint64_t *t0p)
{
#define t0 (*t0p)
    int cs = (stage == 2u);
    int cam = f->cam_on && (zslot >= 0 || cs);
    uint32_t ev_id = f->draws + f->dispatches;
    cs_vbuf_t vb[16];
    uint32_t nvb = 0;
    for (int i = 0; i + 8 <= 16; i++) tsharp_match(f, ud + i, cs);
    if (cs) for (int i = 0; i + 4 <= 16; i++) vsharp_collect(vb, &nvb, 16u, ud + i);
    if (cam) {
        for (int i = 0; i + 4 <= 16; i++) {
            uint64_t cb_base = 0; uint32_t cb_bytes = 0;
            if (pm4_vsharp_cb(ud + i, &cb_base, &cb_bytes))
                cam_record_cb(f, cb_base, cb_bytes, PM4_CAMF_VSHARP, stage, (uint8_t)i, 0xFFFFu, zslot, ev_id);
        }
    }
    for (int i = 0; i + 2 <= 16; i++) {
        uint64_t p = (uint64_t)ud[i] | ((uint64_t)ud[i + 1] << 32);
        if ((p & 3u) || p < 0x100000u || p >= (1ull << 47)) continue;
        if (f->taa_in) {   // taa2-b (Z1): its table time counts in tables_us / tbl_dirty (budget_fine clock)
            if (!t0 && f->clock) t0 = f->clock(f->user);
            taa_table(f, p);
        }
        if (f->tables_read >= 4096 || tbl_seen(f, p)) {
            if (cam) cam_credit_tbl(f, p, stage, zslot, ev_id);
            continue;
        }
        const uint32_t *tb = (const uint32_t *)(uintptr_t)p;
        if (!t0 && f->clock) t0 = f->clock(f->user);
        uint32_t max_dw = readable_table_dwords(f, tb);
        if (!max_dw) continue;
        uint32_t tl[PM4_TBL_DW];
        pm4_snap_safe(f, tl, tb, &max_dw); tb = tl;   // one read of the game's table; everything below works on the copy
        f->tables_read++;
        uint32_t th_tb0 = f->tsharp_hits;
        for (uint32_t j = 0; j + 8u <= max_dw; j += 2u) tsharp_match(f, tb + j, cs);
        if (cs) for (uint32_t j = 0; j + 4u <= max_dw; j += 2u) vsharp_collect(vb, &nvb, 16u, tb + j);
        if (cam) {
            uint32_t nvsh = 0;
            for (uint32_t j = 0; j + 4u <= max_dw; j += 2u) {
                uint64_t cb_base = 0; uint32_t cb_bytes = 0;
                if (pm4_vsharp_cb(tb + j, &cb_base, &cb_bytes)) {
                    nvsh++;
                    int cbi = cam_record_cb(f, cb_base, cb_bytes, PM4_CAMF_VSHARP, stage, (uint8_t)i, (uint16_t)j, zslot, ev_id);
                    cam_tbl_bind(f, p, cbi);
                }
            }
            if (!(p & 15u) && p >= 0x10000000ull)
            if (max_dw >= 16u) {
                uint32_t srt_sz = max_dw * 4u;
                if (srt_sz > 2048u) srt_sz = 2048u;
                int srti = cam_record_cb(f, p, srt_sz, PM4_CAMF_SRT, stage, (uint8_t)i, 0xFFFFu, zslot, ev_id);
                if (srti >= 0 && nvsh + (f->tsharp_hits - th_tb0) >= 2u) f->cam_cb[srti].flags |= PM4_CAMF_EUDTBL;
                cam_tbl_bind(f, p, srti);
            }
        }
        // Support 1 level of nested EUD -> ResourceTable pointer indirection in the first 16 EUD slots
        for (uint32_t j = 0; j + 2u <= max_dw && j < 32u; j += 2u) {
            uint64_t p2 = (uint64_t)tb[j] | ((uint64_t)tb[j + 1] << 32);
            if ((p2 & 7u) || p2 < 0x100000u || p2 >= (1ull << 47)) continue;
            if (f->tables_read >= 4096 || tbl_seen(f, p2)) {
                if (cam) cam_credit_tbl(f, p2, stage, zslot, ev_id);
                continue;
            }
            const uint32_t *tb2 = (const uint32_t *)(uintptr_t)p2;
            uint32_t max_dw2 = readable_table_dwords(f, tb2);
            if (!max_dw2) continue;
            uint32_t tl2[PM4_TBL_DW];
            pm4_snap_safe(f, tl2, tb2, &max_dw2); tb2 = tl2;
            f->tables_read++;
            uint32_t th_tb2 = f->tsharp_hits;
            uint32_t nvsh2 = 0;
            for (uint32_t k = 0; k + 8u <= max_dw2; k += 2u) tsharp_match(f, tb2 + k, cs);
            if (cs) for (uint32_t k = 0; k + 4u <= max_dw2; k += 2u) vsharp_collect(vb, &nvb, 16u, tb2 + k);
            if (cam) {
                for (uint32_t k = 0; k + 4u <= max_dw2; k += 2u) {
                    uint64_t cb_base = 0; uint32_t cb_bytes = 0;
                    if (pm4_vsharp_cb(tb2 + k, &cb_base, &cb_bytes)) {
                        nvsh2++;
                        int cbi = cam_record_cb(f, cb_base, cb_bytes, PM4_CAMF_VSHARP, stage, (uint8_t)i, 0xFFFEu, zslot, ev_id);
                        cam_tbl_bind(f, p, cbi);
                        cam_tbl_bind(f, p2, cbi);
                    }
                }
            }
            // camtrust: the pointed-to block itself as a constant-table candidate (CUSA00207: a pointer in the EUD table
            // whose block holds the ViewProj at +0x0, 70 references a round): binding = the table dword of the pointer,
            // tbl_dw = PM4_CAM_NESTED | j (cam_watch_step reads the pointer there on the live frame)
            if (!(p2 & 15u) && p2 >= 0x10000000ull)
            if (cam && max_dw2 >= 16u) {
                uint32_t nsz = max_dw2 * 4u;
                if (nsz > 1024u) nsz = 1024u;
                int nbi = cam_record_cb(f, p2, nsz, PM4_CAMF_SRT, stage, (uint8_t)i, (uint16_t)(PM4_CAM_NESTED | j), zslot, ev_id);
                cam_tbl_bind(f, p, nbi);
                cam_tbl_bind(f, p2, nbi);   // CAMTRUST-b T1: a shared p2 seen again (tbl_seen) credits the block too
                if (nbi >= 0 && nvsh2 + (f->tsharp_hits - th_tb2) >= 2u) f->cam_cb[nbi].flags |= PM4_CAMF_EUDTBL;
            }
        }
    }
    if (cs && nvb >= 2u) {
        for (uint32_t u = 0; u < nvb; u++)
            for (uint32_t w = u + 1u; w < nvb; w++)
                if (vb[u].base != vb[w].base && vb[u].bytes == vb[w].bytes)
                    cscopy_add(f, vb[u].base, vb[w].base, vb[u].bytes);
    }
}
#undef t0

// resumable walk: called at every event after its pass bookkeeping. 1 = still before the cursor (writes only, or the
// frame changed: f->abort RESYNC), 0 = walk this event fully (the first one: rs_ev0 / rs_d0)
static int rs_before(pm4_frame_t *f, int is_draw)
{
    if (!f->rs_skip) return 0;
    uint32_t ev = f->draws + f->dispatches;
    // rs_weak (gv_scan): the same targets at other addresses (a ping-pong pair), only at the exact pass number
    int weak = f->rs_weak && f->rs_dset && f->last_set != f->rs_set && f->last_dset == f->rs_dset && f->passes == f->rs_pass;
    if (!f->rs_inpass && (f->last_set == f->rs_set || weak)) {
        // a pass with the cursor's target set: the same pass number (as before), or within +-PM4_RS_PASS_WIN passes
        // when the cursor's event index lands within PM4_RS_SLACK events of where it was (passes split / merged earlier)
        uint32_t at = f->pass_ev0 + f->rs_off;
        int exact = f->passes == f->rs_pass;
        int near = f->rs_ev && at + PM4_RS_SLACK >= f->rs_ev && at <= f->rs_ev + PM4_RS_SLACK;
        int inwin = f->passes + PM4_RS_PASS_WIN >= f->rs_pass && f->passes <= f->rs_pass + PM4_RS_PASS_WIN;
        if (exact || (inwin && near)) f->rs_inpass = f->passes + 1u;   // +1: pass 0 (before the first draw) is valid
        if (weak && f->rs_inpass) f->rs_drift = 1;
        if (!exact && f->rs_inpass) f->rs_drift = 1;
    }
    if (f->rs_inpass) {
        if (f->passes + 1u != f->rs_inpass) goto resume;   // that pass had fewer events this frame: the next pass
        if (ev - f->pass_ev0 < f->rs_off) return 1;
        goto resume;
    }
    if (f->passes > f->rs_pass + PM4_RS_PASS_WIN && (!f->rs_ev || ev > f->rs_ev + PM4_RS_SLACK)) {
        f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC;   // the cursor's target set is not around its place: another frame
    }
    return 1;
resume:
    f->rs_skip = 0;   // at the cursor (or the cursor's pass had fewer events this frame: the next pass)
    f->rs_drifted = f->rs_drift;
    f->rs_ev0 = f->draws + f->dispatches;
    f->rs_d0 = f->draws - (is_draw ? 1u : 0u);
    return 0;
}

void pm4_resume_cursor(const pm4_frame_t *f, uint32_t *pass, uint64_t *set, uint32_t *off)
{
    *pass = f->passes; *set = f->last_set;
    *off = f->draws + f->dispatches - f->pass_ev0 + 1u;
}

static void on_draw(pm4_frame_t *f)
{
    f->draws++;
    tgt_t t[9];
    uint32_t zfunc = 0; int zon = 0;
    int n = bound_targets(f, t, &zfunc, &zon);
    uint64_t set = 0x9E3779B97F4A7C15ull, dset = 0x9E3779B97F4A7C15ull;
    for (int i = 0; i < n; i++) set = (set ^ (t[i].base + t[i].slot)) * 0x100000001B3ull;
    for (int i = 0; i < n; i++)
        dset = (dset ^ ((uint64_t)t[i].d.fmt | ((uint64_t)t[i].d.num << 5) | ((uint64_t)t[i].d.depth << 8) |
                        ((uint64_t)t[i].slot << 9) | ((uint64_t)t[i].d.pitch << 16) | ((uint64_t)t[i].d.alloc_h << 32) |
                        ((uint64_t)t[i].d.tile << 48))) * 0x100000001B3ull;
    int newpass = set != f->last_set;
    if (newpass) { f->passes++; f->last_set = set; f->last_dset = dset; f->pass_ev0 = f->draws + f->dispatches; }
    if (!f->cs_fset_ok) {   // the first draw of this call: its identity (call-anchored resume)
        f->cs_fset_ok = 1; f->cs_fset = set; f->cs_fdset = dset;
        if (f->xinj && f->rs_cfset && set != f->rs_cfset) {   // strong: a ping-pong first target needs gap 5 parity
            f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC;   // another call at the cursor's call index
            return;
        }
    }
    int skip = rs_before(f, 1);
    if (f->abort) return;
    if (skip && (f->rs_xcall || f->rs_jump)) return;   // call-anchored / jump resume: no facts before the cursor
    int ncb = 0, zslot = -1, trk_hit = 0;
    for (int i = 0; i < n; i++) ncb += t[i].slot < 8;
    for (int i = 0; i < n; i++) {
        if (f->cam_on && (f->mode & PM4_FULL) && zon && t[i].d.depth) zslot = cam_zslot_for(f, t[i].base);
        if (f->mode & PM4_FULL) {
            if (newpass) mark_alias_full(f, t[i].base, t[i].size, &t[i].d);
            pm4_rt_t *r = find_rt(f, &t[i], 1);
            if (r) {
                r->draws++;
                if (zon) r->zdraws++;
                r->wdraws++;
                if (zon) r->wzdraws++;
                r->last_draw = f->draws; r->last_pass = f->passes;
                if (!r->w || (t[i].w >= 320u && t[i].h >= 180u &&
                              !((r->flags & PM4RT_SAMPLED) && r->w < t[i].w) &&
                              !(r->w >= 640u && r->h >= 360u && r->w < r->d.pitch && t[i].w == r->d.pitch) &&
                              !(r->wdraws > 64u && (uint64_t)t[i].w * t[i].h * 2u < (uint64_t)r->w * r->h))) {
                    r->w = t[i].w; r->h = t[i].h;
                }
                r->slot_mask |= 1u << t[i].slot;
                r->flags |= t[i].flags;
                if (ncb > 1 && t[i].slot < 8) r->flags |= PM4RT_WITHMRT;
                if (t[i].d.depth) {
                    r->zfunc[zfunc]++;
                    if ((t[i].flags & PM4RT_COMPRESSED) && !(f->ctx[CTX_DB_RENDER_CONTROL] & 0x6Cu))
                        zop_record(f, t[i].base, t[i].d.pitch, t[i].d.fmt, 0);
                }
                r->clear_word[0] = t[i].clr[0]; r->clear_word[1] = t[i].clr[1];
                r->flags &= ~PM4RT_ALIASED;      // written again: the alias (if any) was before this epoch
                if ((r->flags & PM4RT_DISPLAY) && !t[i].d.depth && !f->pro_disp.seen_cb) {
                    f->pro_disp.seen_cb   = 1u;
                    f->pro_disp.cb_fmt    = t[i].d.fmt;
                    f->pro_disp.cb_num    = t[i].d.num;
                    f->pro_disp.cb_tile   = t[i].d.tile;
                    f->pro_disp.cb_pitch  = t[i].d.pitch;
                    f->pro_disp.cb_alloch = t[i].d.alloc_h;
                    f->pro_disp.cb_info   = t[i].cb_info;
                    f->pro_disp.cb_attrib = t[i].cb_attrib;
                }
            }
        }
        if (f->trk_on) {
            pm4_track_t *k = &f->trk;
            if (pm4_desc_eq(&t[i].d, &f->trk_desc)) {
                uint32_t o = 0;
                while (o < f->ord_n && f->ord_addr[o] != t[i].base) o++;
                if (o == f->ord_n && f->ord_n < 8) f->ord_addr[f->ord_n++] = t[i].base;
                k->ord_seen = f->ord_n;
                if (o == f->trk_ordinal) {
                    if (k->aliased) { k->rewritten++; k->aliased = 0; k->al_entry = -1; }
                    k->written = 1; k->addr = t[i].base; k->size = t[i].size;
                    if (!k->w || (t[i].w >= 320u && t[i].h >= 180u)) { k->w = t[i].w; k->h = t[i].h; }
                    k->lw_entry = f->cur_entry;
                    k->lw_end = f->top_chained ? 0xFFFFFFFFu : f->cur_top_end;   // after a chain: no cut inside
                    if (zon) trk_hit = 1;
                    continue;
                }
            }
            track_alias(f, t[i].base, t[i].size);
        }
    }
    if (f->cam_on && (f->mode & PM4_FULL) && zon && zslot < 0) {
        // Z-prepass engines shade with Z_ENABLE=1, Z_WRITE_ENABLE=0 against DB_Z_READ_BASE / DB_Z_WRITE_BASE
        uint32_t zr = f->ctx[CTX_DB_Z_READ_BASE] ? f->ctx[CTX_DB_Z_READ_BASE] : f->ctx[CTX_DB_Z_WRITE_BASE];
        if (zr) zslot = cam_zslot_for(f, (uint64_t)zr << 8);
    }
    if (f->ncam_watch && !trk_hit && zon && f->trk_on && f->trk.written) {
        uint32_t zr = f->ctx[CTX_DB_Z_READ_BASE] ? f->ctx[CTX_DB_Z_READ_BASE] : f->ctx[CTX_DB_Z_WRITE_BASE];
        if (((uint64_t)zr << 8) == f->trk.addr) trk_hit = 1;
    }
    if (f->ncam_watch && trk_hit) {
        cam_watch_step(f, 0u, f->sh + SH_USER_DATA_VS_0);
        cam_watch_step(f, 1u, f->sh + SH_USER_DATA_PS_0);
    }
    if (f->mode & PM4_FULL) {
        // HTILE decompress / depth copy (GFX7 DB_RENDER_CONTROL: bit 2 DEPTH_COPY, 3 STENCIL_COPY,
        // 5 STENCIL_COMPRESS_DISABLE, 6 DEPTH_COMPRESS_DISABLE). Such a pass may not write Z, so it is matched
        // against the targets already in the table by the bound DB_Z_WRITE_BASE.
        uint32_t rc = f->ctx[CTX_DB_RENDER_CONTROL], zb = f->ctx[CTX_DB_Z_WRITE_BASE];
        uint32_t zi = f->ctx[CTX_DB_Z_INFO];
        if ((rc & 0x6Cu) && zb && (zi & 3u)) {
            uint32_t ds = f->ctx[CTX_DB_DEPTH_SIZE];
            uint32_t zp = ds ? (((ds & 0x7FFu) + 1u) * 8u) : 0u;
            f->zdecomp++;
            zop_record(f, (uint64_t)zb << 8, zp, zi & 3u, 1);
            for (uint32_t i = 0; i < f->nrt; i++)
                if (f->rt[i].d.depth && f->rt[i].base == ((uint64_t)zb << 8)) { f->rt[i].flags |= PM4RT_DECOMP; f->rt[i].decomp++; }
        }
        zop_sync_rt(f, 0);
        if (!skip) {
            if (f->taa_on) {   // TAA detector: post-process draws only (1..2 colour targets, no depth write)
                int co = 0, zo = 0;
                for (int i = 0; i < n; i++) { if (t[i].slot < 8u) co++; else zo++; }
                f->taa_in = co >= 1 && co <= 2 && !zo; f->taa_nev = 0; f->taa_n3232 = 0;
            }
            if (f->cam_on) {
                scan_user_data(f, f->sh + SH_USER_DATA_VS_0, 0u, zslot);
                scan_user_data(f, f->sh + SH_USER_DATA_PS_0, 1u, zslot);
            } else {
                scan_user_data(f, f->sh + SH_USER_DATA_PS_0, 1u, -1);
                scan_user_data(f, f->sh + SH_USER_DATA_VS_0, 0u, -1);
            }
            if (f->taa_in) taa_event(f, t, n, 0);
        }
    }
}

static void on_dispatch(pm4_frame_t *f)
{
    f->dispatches++;
    if (f->ncam_watch) cam_watch_step(f, 2u, f->sh + SH_COMPUTE_USER_DATA_0);
    if (rs_before(f, 0)) return;   // resumable walk: before the cursor (or the frame changed)
    if (f->mode & PM4_FULL) {
        uint32_t th0 = f->tsharp_hits;
        uint32_t ev_id = f->draws + f->dispatches;
        if (f->taa_on) { f->taa_in = 1; f->taa_nev = 0; f->taa_n3232 = 0; }
        scan_user_data(f, f->sh + SH_COMPUTE_USER_DATA_0, 2u, -1);
        if (f->taa_in) taa_event(f, NULL, 0, 1);
        if (f->cam_on && f->tsharp_hits > th0) {
            for (uint32_t i = 0; i < f->ncam_cb; i++) {
                if ((f->cam_cb[i].flags & PM4_CAMF_EUDTBL) || f->cam_cb[i].base < 0x10000000ull || (f->cam_cb[i].base & 15ull)) continue;
                if (f->cam_cb[i].last_ev == ev_id && (f->cam_cb[i].flags & PM4_CAMF_CS)) {
                    f->cam_cb[i].cs_taa++;
                    f->cam_cb[i].flags |= PM4_CAMF_CSTAA;
                }
            }
        }
    }
}

static void on_dma(pm4_frame_t *f, const uint32_t *b, uint32_t nb)
{
    if (nb < 6) return;
    f->dma++;
    uint32_t dst_sel = (b[0] >> 20) & 3u, src_sel = (b[0] >> 29) & 3u;
    if (dst_sel != 0) return;                                    // 0 = DST_ADDR (memory); 1 = GDS
    uint64_t dst = (uint64_t)b[3] | ((uint64_t)(b[4] & 0xFFFFu) << 32);
    uint64_t nbytes = b[5] & 0x1FFFFFu;
    if ((f->mode & PM4_FULL) && !(f->rs_skip && (f->rs_xcall || f->rs_jump))) {
        for (uint32_t i = 0; i < f->nrt; i++) {
            pm4_rt_t *r = &f->rt[i];
            if (!ranges_overlap(r->base, r->size, dst, nbytes)) continue;
            r->flags |= src_sel == 2 ? PM4RT_DMACLEAR : PM4RT_DMAWRITE;   // 2 = DATA (fill)
            if (r->draws) r->flags |= PM4RT_ALIASED;
        }
    }
    track_alias(f, dst, nbytes);
}

static void set_regs(uint32_t *regs, uint32_t off, const uint32_t *v, uint32_t n)
{
    for (uint32_t i = 0; i < n && off + i < 0x400u; i++) regs[off + i] = v[i];
}

static void on_load_regs(pm4_frame_t *f, uint32_t *regs, const uint32_t *b, uint32_t nb, int is_sh)
{
    f->loads++;
    if (nb < 4 || !f->readable) return;
    uint64_t base = (uint64_t)(b[0] & ~3u) | ((uint64_t)(b[1] & 0xFFFFu) << 32);
    if ((base & 3u) || base < 0x100000ull || base >= (1ull << 47)) return;
    for (uint32_t k = 2; k + 1 < nb; k += 2) {
        uint32_t off = b[k] & 0xFFFFu, cnt = b[k + 1] & 0x3FFFu;
        if (!cnt || cnt > 0x400u || off + cnt > 0x400u) continue;
        // GNM LOAD_CONTEXT_REG / LOAD_SH_REG: values sit at base + off*4 (or at base if single range at offset 0)
        const uint32_t *src = (const uint32_t *)(uintptr_t)(base + (uint64_t)off * 4u);
        if (!f->readable(src, (size_t)cnt * 4u, f->user)) {
            src = (const uint32_t *)(uintptr_t)base;
            if (k != 2 || !f->readable(src, (size_t)cnt * 4u, f->user)) continue;
        }
        set_regs(regs, off, src, cnt);
        if (is_sh) {
            for (int i = 0; i < PM4_NCS; i++)
                if (pm4_cs_reg_idx[i] >= off && pm4_cs_reg_idx[i] < off + cnt) f->cs_seen |= 1u << i;
        }
    }
}

static void on_load_sh_index(pm4_frame_t *f, const uint32_t *b, uint32_t nb)
{
    f->loads++;
    // AMD CIK PM4 0x63 = LOAD_SH_REG_INDEX: b[0]&1 INDEX (1 = SH_REG_BASE indirect -> unshadowed),
    // b[2] bit 31 DATA_FORMAT (1 = OFFSET contiguous at base, 0 = OFFSET_AND_SIZE at base + off*4)
    if (nb < 4 || !f->readable || (b[0] & 1u)) return;
    uint64_t base = (uint64_t)(b[0] & ~3u) | ((uint64_t)(b[1] & 0xFFFFu) << 32);
    if ((base & 3u) || base < 0x100000ull || base >= (1ull << 47)) return;
    uint32_t df = b[2] >> 31;
    if (df) {
        uint32_t off = b[2] & 0xFFFFu, cnt = b[3] & 0x3FFFu;
        if (!cnt || cnt > 0x400u || off + cnt > 0x400u) return;
        const uint32_t *src = (const uint32_t *)(uintptr_t)base;
        if (!f->readable(src, (size_t)cnt * 4u, f->user)) return;
        set_regs(f->sh, off, src, cnt);
        for (int i = 0; i < PM4_NCS; i++)
            if (pm4_cs_reg_idx[i] >= off && pm4_cs_reg_idx[i] < off + cnt) f->cs_seen |= 1u << i;
        return;
    }
    for (uint32_t k = 2; k + 1 < nb; k += 2) {
        uint32_t off = b[k] & 0xFFFFu, cnt = b[k + 1] & 0x3FFFu;
        if (!cnt || cnt > 0x400u || off + cnt > 0x400u) continue;
        const uint32_t *src = (const uint32_t *)(uintptr_t)(base + (uint64_t)off * 4u);
        if (!f->readable(src, (size_t)cnt * 4u, f->user)) continue;
        set_regs(f->sh, off, src, cnt);
        for (int i = 0; i < PM4_NCS; i++)
            if (pm4_cs_reg_idx[i] >= off && pm4_cs_reg_idx[i] < off + cnt) f->cs_seen |= 1u << i;
    }
}

static void on_marker(pm4_frame_t *f, const uint32_t *b, uint32_t nb, int color)
{
    if (!(f->mode & PM4_FULL) || f->nmark >= PM4_MAX_MARK) return;
    uint32_t first = color ? 2u : 1u;                          // colour marker: one colour dword before the text
    if (nb <= first) return;
    const char *s = (const char *)(b + first);
    size_t maxc = (size_t)(nb - first) * 4u, k = 0;
    char *o = f->marks[f->nmark];
    while (k < maxc && k + 1 < PM4_MAX_PASSNAME && s[k]) { char c = s[k]; o[k] = (c >= 32 && c < 127) ? c : '?'; k++; }
    o[k] = 0;
    if (k) f->cur_mark = ++f->nmark;
}

static int budget_hit(pm4_frame_t *f)
{
    if (f->dwords > f->max_dwords) { f->abort = PM4_ABORT_SIZE; return 1; }
    if (f->clock && f->budget_us && ((f->packets & (f->budget_fine ? 63u : 511u)) == 0 || f->tbl_dirty)) {
        f->tbl_dirty = 0;
        if (f->jumped && f->draws == f->rs_jd && f->dispatches == f->rs_jdisp && f->dwords < 2048u) return 0;
        uint64_t now = f->clock(f->user);   // walking time of this frame = earlier entries + this one so far
        if (f->us + (now - f->t_start) > f->budget_us) { f->abort = PM4_ABORT_TIME; return 1; }
    }
    return 0;
}

static uint32_t pm4_eff_chunk_sz(const uint32_t *buf, uint32_t sz)
{
    for (uint32_t q = 0; q < sz; ) {
        uint32_t h = buf[q], t = PKT_TYPE(h), n;
        if (t == 2u) { q++; continue; }
        n = (t == 3u && PKT_OP(h) == OP_NOP && PKT_COUNT(h) == 0x3FFFu) ? 1u : PKT_COUNT(h) + 2u;
        if (t == 1u || n > sz - q) return q ? q : sz;
        if (t == 3u && PKT_OP(h) == OP_INDIRECT_BUFFER && n >= 4u && ((buf[q + 3u] >> 20) & 1u)) return q + n;
        q += n;
    }
    return sz;
}

static int pm4_chain_advance(pm4_frame_t *f, const uint32_t **base_io, const uint32_t **p_io, const uint32_t **end_io,
                             const uint32_t *const *anc_base, int d, uint32_t hops, uint32_t *entry_ibs, uint32_t *first_off)
{
    const uint32_t *cur = *base_io;
    uint32_t sz = (uint32_t)(*end_io - *base_io);
    for (uint32_t hop = 0; hop < hops; hop++) {
        uint32_t q = 0;
        int ok = 0;
        for (q = 0; q < sz; ) {
            uint32_t h = cur[q], t = PKT_TYPE(h), n;
            if (t == 2u) { q++; continue; }
            n = (t == 3u && PKT_OP(h) == OP_NOP && PKT_COUNT(h) == 0x3FFFu) ? 1u : PKT_COUNT(h) + 2u;
            if (t == 1u || n > sz - q) break;
            if (t == 3u && PKT_OP(h) == OP_INDIRECT_BUFFER && n >= 4u && ((cur[q + 3u] >> 20) & 1u)) { ok = 1; break; }
            q += n;
        }
        if (!ok) return 0;
        if (hop == 0u && first_off) *first_off = q;
        uint64_t a = (uint64_t)(cur[q + 1u] & ~3u) | ((uint64_t)(cur[q + 2u] & 0xFFFFu) << 32);
        uint32_t nsz = cur[q + 3u] & 0xFFFFFu;
        f->ibs++;
        if (!nsz) return 0;
        if ((a & 3u) || a < 0x100000ull || a >= (1ull << 47) || ++(*entry_ibs) > 4096u) {
            f->ib_unreadable++;
            return 0;
        }
        const uint32_t *ib = (const uint32_t *)(uintptr_t)a;
        int cyclic = (ib == cur);
        for (int k = 0; !cyclic && k < d; k++) if (anc_base[k] == ib) cyclic = 1;
        if (cyclic || !f->readable || !f->readable(ib, (size_t)nsz * 4u, f->user)) {
            f->ib_unreadable++;
            return 0;
        }
        cur = ib;
        sz = nsz;
    }
    *base_io = cur;
    *p_io = cur;
    *end_io = cur + sz;
    return 1;
}

static uint32_t pm4_sync_level(const uint32_t *buf, uint32_t sz, uint32_t ref_off, uint32_t ref_sz, int want_ib_call)
{
    uint32_t eff = pm4_eff_chunk_sz(buf, sz);
    if (!eff) return 0u;
    uint64_t from = ref_sz ? (uint64_t)ref_off * eff / ref_sz : ref_off;
    if (from >= eff) from = eff - 1u;
    uint32_t at = pm4_sync(buf, eff, (uint32_t)from, 1024u, 8u);
    if (at == ~0u && eff >= 4u) {
        uint32_t s0 = eff > 32u ? eff - 32u : 0u;
        at = pm4_sync(buf, eff, s0, eff - s0, 1u);
    }
    if (want_ib_call && at != ~0u) {
        for (uint32_t q = at; q < eff && q - at <= 32u; ) {
            uint32_t h = buf[q], t = PKT_TYPE(h), n;
            if (t == 2u) { q++; continue; }
            n = (t == 3u && PKT_OP(h) == OP_NOP && PKT_COUNT(h) == 0x3FFFu) ? 1u : PKT_COUNT(h) + 2u;
            if (t == 1u || n > eff - q) break;
            if (t == 3u && PKT_OP(h) == OP_INDIRECT_BUFFER && n >= 4u && !((buf[q + 3u] >> 20) & 1u)) return q;
            q += n;
        }
    }
    return at;
}

static int pm4_jump_level_ok(const pm4_frame_t *f, int d, const uint32_t *base, uint32_t sz, uint32_t at)
{
    uint32_t eff = pm4_eff_chunk_sz(base, sz);
    uint32_t ref_sz = f->rs_jdsz_s[d];
    if (!eff || !ref_sz) return 0;
    if (eff * 2u < ref_sz || ref_sz * 2u < eff) return 0;
    uint64_t rba = f->rs_jdbase[d], ba = (uint64_t)(uintptr_t)base;
    if (rba && ((ba ^ rba) >> 32)) return 0;
    uint32_t rh = f->rs_jdhdr[d];
    if (!rh) return 1;
    uint32_t want_op = PKT_OP(rh), want_t = PKT_TYPE(rh);
    uint32_t lo = at > 16u ? at - 16u : 0u;
    if (ba == rba && eff == ref_sz) {
        return at == f->rs_jdoff_s[d] && at < eff && base[at] == rh;
    }
    for (uint32_t q = lo; q < eff && q <= at + 32u; q++) {
        uint32_t h = base[q];
        if (PKT_TYPE(h) == want_t && (want_t != 3u || PKT_OP(h) == want_op)) return 1;
    }
    return 0;
}

static int pm4_walk_entry_raw(pm4_frame_t *f, const uint32_t *dcb, uint32_t ndw, int32_t entry)
{
    if (f->abort) return f->abort;
    f->entries++;
    if (f->xskip_now) return PM4_OK;   // call-anchored resume: a call before the cursor's, not read at all
    int jump_entry = 0;
    if (f->rs_skip && f->rs_jump && f->calls - 1u == f->rs_jcall) {
        if ((uint32_t)entry < f->rs_jentry) { f->xskipped++; return PM4_OK; }   // an entry before the cursor's
        jump_entry = 1;   // the cursor's entry (or the first one after it, when this call has fewer)
    }
    f->cur_entry = entry;
    f->t_start = f->clock ? f->clock(f->user) : 0;   // t_start = start of THIS entry, f->us = time of earlier ones
    f->top_chained = 0;
    if (entry >= 0 && entry < PM4_MAX_ENTRY) save_cs(f, &f->entry_cs[entry]);
    if (!dcb || !ndw) return PM4_OK;
    if (((uintptr_t)dcb & 3u) || !f->readable || !f->readable(dcb, (size_t)ndw * 4u, f->user)) {
        f->abort = PM4_ABORT_UNREADABLE; f->abort_at_dw = f->dwords; return f->abort;
    }
    struct { const uint32_t *base, *p, *end; } st[PM4_MAX_DEPTH + 1];
    int d = 0;
    uint32_t entry_ibs = 0;
    uint32_t ch_cnt[PM4_MAX_DEPTH + 1] = { 0 }, pkt_off[PM4_MAX_DEPTH + 1] = { 0 };
    int jump_stk = 0;
    st[0].base = dcb; st[0].p = dcb; st[0].end = dcb + ndw;
    if (jump_entry) {
        uint32_t at = 0;
        if ((uint32_t)entry == f->rs_jentry && f->rs_jesz) {
            uint64_t from = f->rs_jesz ? (uint64_t)f->rs_jdoff * ndw / f->rs_jesz : f->rs_jdoff;   // same relative place
            at = from < ndw ? pm4_sync(dcb, ndw, (uint32_t)from, 1024u, 8u) : ~0u;
            f->jump_try = 1;
            if (at == ~0u) { f->abort = PM4_ABORT_BADPKT; f->abort_at_dw = f->dwords; return f->abort; }
        }
        rs_jump_here(f, at);
        f->jump_ib = (uint32_t)entry == f->rs_jentry && f->rs_jesz && f->rs_jibsz;   // and into the IB at that packet
        st[0].p = dcb + at;
        if ((uint32_t)entry == f->rs_jentry && f->rs_jesz && f->rs_jdsz_s[0] && !f->rs_jch[0] &&
            !f->rs_jd_stk && !pm4_jump_level_ok(f, 0, dcb, ndw, at)) {
            f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC; f->abort_at_dw = f->dwords; return f->abort;
        }
        if ((uint32_t)entry == f->rs_jentry && f->rs_jesz &&
            (f->rs_jch[0] > 0u || f->rs_jd_stk > 1u || (f->rs_jd_stk == 1u && f->rs_jch[1] > 0u))) {
            f->jump_ib = 0;
            st[0].base = dcb; st[0].p = dcb; st[0].end = dcb + ndw;
            if (f->rs_jch[0] > 0u) {
                uint32_t coff0 = 0;
                if (!pm4_chain_advance(f, &st[0].base, &st[0].p, &st[0].end, NULL, 0, f->rs_jch[0], &entry_ibs, &coff0)) {
                    f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC; f->abort_at_dw = f->dwords; return f->abort;
                }
                f->top_chained = 1;
                f->top_chain_off = coff0;
                ch_cnt[0] = f->rs_jch[0];
            }
            if (st[0].p < st[0].end) {
                uint32_t sz0 = (uint32_t)(st[0].end - st[0].base);
                uint32_t at0 = pm4_sync_level(st[0].base, sz0, f->rs_jdoff_s[0], f->rs_jdsz_s[0], f->rs_jd_stk > 0u);
                if (at0 == ~0u || !pm4_jump_level_ok(f, 0, st[0].base, sz0, at0)) {
                    f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC; f->abort_at_dw = f->dwords; return f->abort;
                }
                st[0].p = st[0].base + at0;
                f->jump_dw = at0;
                jump_stk = (f->rs_jd_stk > 0u);
            }
        }
    }
    while (d >= 0) {
        if (st[d].p >= st[d].end) { d--; continue; }
        const uint32_t *p = st[d].p;
        uint32_t h = p[0], avail = (uint32_t)(st[d].end - p), type = PKT_TYPE(h), n;
        f->cur_depth = (uint32_t)d;
        if (type == 2) { st[d].p++; f->dwords++; continue; }              // type-2 filler: one dword
        n = PKT_COUNT(h) + 2u;                                             // header + (count + 1) body dwords
        if (type == 3 && PKT_OP(h) == OP_NOP && PKT_COUNT(h) == 0x3FFFu) n = 1;   // 0xFFFF1000: 1-dword NOP
        if (type == 1 || n > avail) {                                      // type 1 does not exist on GCN; or the
            if (f->trk_on) { f->abort = PM4_ABORT_BADPKT; break; }       // packet runs past its buffer. Tracking:
            if (!f->badpkt) { f->bad_hdr = h; f->bad_at_dw = f->dwords; }  // a hidden write must stop the splice.
            f->badpkt++;                                                   // Discovery: end this IB level only,
            st[d].p = st[d].end;                                           // the rest of the frame is still walked
            continue;
        }
        if (d == 0 && !f->top_chained) { f->cur_top_off = (uint32_t)(p - dcb); f->cur_top_end = f->cur_top_off + n; }
        pkt_off[d] = (uint32_t)(p - st[d].base);
        f->packets++;
        f->dwords += n;
        if (budget_hit(f)) break;
        st[d].p += n;
        const uint32_t *b = p + 1;
        uint32_t nb = n - 1;
        if (type == 0) {                                                   // register writes by absolute index
            f->type0++;
            uint32_t reg = h & 0xFFFFu;
            if (reg >= 0xA000u && reg < 0xA400u) set_regs(f->ctx, reg - 0xA000u, b, nb);
            else if (reg >= 0x2C00u && reg < 0x3000u) set_regs(f->sh, reg - 0x2C00u, b, nb);
            continue;
        }
        switch (PKT_OP(h)) {
        case OP_SET_CONTEXT_REG:
            if (nb >= 2) set_regs(f->ctx, b[0] & 0xFFFFu, b + 1, nb - 1);
            break;
        case OP_SET_SH_REG:
            if (nb >= 2) {
                uint32_t off = b[0] & 0xFFFFu;
                set_regs(f->sh, off, b + 1, nb - 1);
                for (int i = 0; i < PM4_NCS; i++)
                    if (pm4_cs_reg_idx[i] >= off && pm4_cs_reg_idx[i] < off + nb - 1) f->cs_seen |= 1u << i;
                if ((f->mode & PM4_FULL) && nb - 1 >= 8 && !f->rs_skip) {
                    if (f->pending_tsharp) tsharp_match(f, b + 1, off >= 0x200);
                    else {
                        for (uint32_t j = 0; j + 8u <= nb - 1u; j += 8u)
                            tsharp_match(f, b + 1 + j, off >= 0x200);
                    }
                }
            }
            f->pending_tsharp = 0;
            break;
        case OP_CLEAR_STATE:
            f->clear_state++;
            memset(f->ctx, 0, sizeof(f->ctx));
            break;
        case OP_LOAD_CONTEXT_REG:
            on_load_regs(f, f->ctx, b, nb, 0);
            break;
        case OP_LOAD_SH_REG:
            on_load_regs(f, f->sh, b, nb, 1);
            break;
        case OP_LOAD_SH_REG_INDEX:
            on_load_sh_index(f, b, nb);
            break;
        case OP_LOAD_CONFIG_REG: case OP_SET_CONTEXT_REG_INDIRECT:
            f->loads++;                    // state loaded from memory: our shadow may be wrong (logged)
            break;
        case OP_DRAW_INDIRECT: case OP_DRAW_INDEX_INDIRECT: case OP_DRAW_INDEX_2: case OP_DRAW_INDIRECT_MULTI:
        case OP_DRAW_INDEX_AUTO: case OP_DRAW_INDEX_IMMD: case OP_DRAW_INDEX_MULTI_AUTO: case OP_DRAW_INDEX_OFFSET_2:
        case OP_DRAW_INDEX_INDIRECT_MULTI: case OP_DRAW_INDIRECT_COUNT_MULTI: case OP_DRAW_INDEX_INDIRECT_COUNT_MULTI:
            if (jump_stk) jump_stk = 0;
            on_draw(f);
            break;
        case OP_DISPATCH_DIRECT: case OP_DISPATCH_INDIRECT:
            if (jump_stk) jump_stk = 0;
            on_dispatch(f);
            break;
        case OP_DMA_DATA:
            on_dma(f, b, nb);
            break;
        case OP_NOP:
            if (nb >= 1) {
                if (b[0] == NOP_SET_TSHARP_UDATA) f->pending_tsharp = 1;
                else if (b[0] == NOP_MARKER_PUSH) on_marker(f, b, nb, 0);
                else if (b[0] == NOP_COLOR_MARKER_PUSH) on_marker(f, b, nb, 1);
            }
            break;
        case OP_INDIRECT_BUFFER_CONST:
            f->ce_entries++;               // constant-engine IB: no render target state in it
            break;
        case OP_INDIRECT_BUFFER: {
            if (nb < 3) break;
            uint64_t a = (uint64_t)(b[0] & ~3u) | ((uint64_t)(b[1] & 0xFFFFu) << 32);   // IB_BASE_LO 31:2, HI 15:0
            uint32_t sz = b[2] & 0xFFFFFu, chain = (b[2] >> 20) & 1u;                    // IB_SIZE 19:0, CHAIN bit 20
            f->ibs++;
            if (!sz) break;
            if ((a & 3u) || a < 0x100000ull || a >= (1ull << 47) || ++entry_ibs > 4096u) {
                f->ib_unreadable++;
                if (f->trk_on) { f->abort = PM4_ABORT_UNREADABLE; f->abort_at_dw = f->dwords; }
                break;
            }
            const uint32_t *ib = (const uint32_t *)(uintptr_t)a;
            int cyclic = 0;
            for (int k = 0; k <= d; k++) if (st[k].base == ib) { cyclic = 1; break; }
            if (cyclic || !f->readable || !f->readable(ib, (size_t)sz * 4u, f->user)) {
                f->ib_unreadable++;
                if (f->trk_on) { f->abort = PM4_ABORT_UNREADABLE; f->abort_at_dw = f->dwords; }   // could hide a write
                break;
            }
            if (chain) {                   // the rest of this buffer is not executed: continue in the target
                if (d == 0) { f->top_chained = 1; f->top_chain_off = f->cur_top_off; }
                st[d].base = ib; st[d].p = ib; st[d].end = ib + sz;
                ch_cnt[d]++;
            } else if (d < PM4_MAX_DEPTH) {
                d++; st[d].base = ib; st[d].p = ib; st[d].end = ib + sz;
                ch_cnt[d] = 0; pkt_off[d] = 0;
                if (f->jump_ib && d == 1) {   // jump resume: the stop point was inside this IB
                    f->jump_ib = 0;
                    uint64_t from = (uint64_t)f->rs_jiboff * sz / f->rs_jibsz;
                    uint32_t at = from < sz ? pm4_sync(ib, sz, (uint32_t)from, 1024u, 8u) : ~0u;
                    if (at != ~0u) { st[d].p = ib + at; f->jump_dw = at; }
                    if (at == ~0u || (f->rs_jdsz_s[1] && !pm4_jump_level_ok(f, 1, ib, sz, at))) {
                        f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC; break;
                    }
                }
                if (jump_stk && (uint32_t)d <= f->rs_jd_stk) {
                    const uint32_t *anc[PM4_MAX_DEPTH + 1];
                    for (int k = 0; k < d; k++) anc[k] = st[k].base;
                    if (f->rs_jch[d] > 0u) {
                        if (!pm4_chain_advance(f, &st[d].base, &st[d].p, &st[d].end, anc, d, f->rs_jch[d], &entry_ibs, NULL)) {
                            f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC; break;
                        }
                        ch_cnt[d] = f->rs_jch[d];
                    }
                    if (st[d].p < st[d].end) {
                        uint32_t szd = (uint32_t)(st[d].end - st[d].base);
                        uint32_t atd = pm4_sync_level(st[d].base, szd, f->rs_jdoff_s[d], f->rs_jdsz_s[d], (uint32_t)d < f->rs_jd_stk);
                        if (atd == ~0u || !pm4_jump_level_ok(f, d, st[d].base, szd, atd)) {
                            f->rs_mismatch = 1; f->abort = PM4_ABORT_RESYNC; break;
                        }
                        st[d].p = st[d].base + atd;
                        f->jump_dw = atd;
                        if ((uint32_t)d == f->rs_jd_stk) jump_stk = 0;
                    }
                }
                if ((uint32_t)d > f->depth_max) f->depth_max = (uint32_t)d;
            } else {
                f->ib_unreadable++;        // deeper than we follow: treat as unknown
                if (f->trk_on) { f->abort = PM4_ABORT_UNREADABLE; f->abort_at_dw = f->dwords; }
            }
            break;
        }
        default:
            break;
        }
        if (f->abort || f->watch_done) break;
    }
    if (f->clock) f->us += (uint32_t)(f->clock(f->user) - f->t_start);
    if (f->abort && !f->abort_at_dw) f->abort_at_dw = f->dwords;
    if (f->abort) {   // the stop point (jump resume): this top-level entry and the packet the walk stopped at
        f->stop_call = f->calls ? f->calls - 1u : 0u; f->stop_entry = entry >= 0 ? (uint32_t)entry : 0u;
        f->stop_off = f->top_chained ? f->top_chain_off : f->cur_top_off; f->stop_esz = ndw;
        if (d >= 1 && !f->top_chained) {   // inside a first-level IB: the place in it too
            f->stop_iboff = (uint32_t)(st[1].p - st[1].base); f->stop_ibsz = (uint32_t)(st[1].end - st[1].base);
        }
        uint32_t sd = d >= 0 ? (uint32_t)d : 0u;
        f->stop_d = sd;
        for (uint32_t k = 0; k <= sd && k <= PM4_MAX_DEPTH; k++) {
            uint32_t lsz = (uint32_t)(st[k].end - st[k].base);
            f->stop_ch[k] = ch_cnt[k];
            f->stop_doff[k] = pkt_off[k];
            f->stop_dsz[k] = pm4_eff_chunk_sz(st[k].base, lsz);
            f->stop_dhdr[k] = pkt_off[k] < lsz ? st[k].base[pkt_off[k]] : 0u;
            f->stop_dbase[k] = (uint64_t)(uintptr_t)st[k].base;
        }
    }
    return f->abort;
}

// crashfix (CUSA29533): the walk reads the DCB, its IBs (headers, packet bodies, pm4_sync / chain scans, the stop
// point), LOAD_*_REG sources and camera-watch V# / pointers in place, each after f->readable(); the game can decommit
// such a page between that check and the read. The whole entry runs under one per-thread fault guard (probe_guard.h):
// one setjmp + thread-id lookup per walked entry, no copy and no per-dword cost; a successful walk is unchanged. A fault
// (here or in a nested pm4_snap_safe) ends this entry like an unreadable DCB: PM4_ABORT_UNREADABLE (never TIME, so the
// resume cursor does not use the half-written stop point), tables_gone++, the entry's walk time still counted.
typedef struct { pm4_frame_t *f; const uint32_t *dcb; uint32_t ndw; int32_t entry; int rc; } pm4_walk_arg_t;
static void pm4_walk_fn(void *a)
{
    pm4_walk_arg_t *c = (pm4_walk_arg_t *)a;
    c->rc = pm4_walk_entry_raw(c->f, c->dcb, c->ndw, c->entry);
}
int pm4_walk_entry(pm4_frame_t *f, const uint32_t *dcb, uint32_t ndw, int32_t entry)
{
    if (f->abort || f->xskip_now || !dcb || !ndw) return pm4_walk_entry_raw(f, dcb, ndw, entry);   // reads nothing
    uint32_t us0 = f->us;
    pm4_walk_arg_t c = { f, dcb, ndw, entry, PM4_OK };
    if (vcfg_probe_call(pm4_walk_fn, &c)) return c.rc;
    f->tables_gone++;
    if (f->clock) f->us = us0 + (uint32_t)(f->clock(f->user) - f->t_start);
    f->abort = PM4_ABORT_UNREADABLE; f->abort_at_dw = f->dwords;
    f->stop_call = f->calls ? f->calls - 1u : 0u; f->stop_entry = entry >= 0 ? (uint32_t)entry : 0u;
    return f->abort;
}

// ---------------------------------------------------------------------------------------------------------------
void pm4_defer_reset(pm4_defer_t *q) { q->n = 0; q->calls = 0; }

int pm4_defer_call(pm4_defer_t *q, uint32_t count, void *const dcb[], const uint32_t *dcbSz)
{
    if (!count || count > PM4_DEFER_MAX - q->n || q->calls >= 0xFFFFu) return 0;
    for (uint32_t i = 0; i < count; i++) {
        q->p[q->n] = dcb[i]; q->bytes[q->n] = dcbSz[i];
        q->call[q->n] = (uint16_t)q->calls; q->entry[q->n] = (uint16_t)i;
        q->n++;
    }
    q->calls++;
    return 1;
}

int pm4_defer_walk(pm4_frame_t *f, pm4_defer_t *q)
{
    for (uint32_t k = 0; k < q->n && !f->abort && !f->watch_done; k++) {
        if (k == 0 || q->call[k] != q->call[k - 1]) pm4_call_begin(f);
        uint32_t sz = q->bytes[k];
        if (!q->p[k] || (sz & 3u) || sz > (16u << 20)) { f->abort = PM4_ABORT_BADPKT; break; }
        pm4_walk_entry(f, (const uint32_t *)q->p[k], sz / 4u, (int32_t)q->entry[k]);
    }
    q->n = 0; q->calls = 0;
    return f->abort;
}

uint32_t pm4_top_count(const uint32_t *p, uint32_t ndw, uint32_t *ibs, uint32_t *draws)
{
    uint32_t i = 0, np = 0;
    *ibs = *draws = 0;
    while (i < ndw) {
        uint32_t h = p[i], type = PKT_TYPE(h), n;
        if (type == 2) { i++; continue; }
        if (type == 1) break;
        n = PKT_COUNT(h) + 2u;
        if (type == 3 && PKT_OP(h) == OP_NOP && PKT_COUNT(h) == 0x3FFFu) n = 1;
        if (n > ndw - i) break;
        np++;
        if (type == 3) {
            switch (PKT_OP(h)) {
            case OP_INDIRECT_BUFFER: (*ibs)++; break;
            case OP_DRAW_INDIRECT: case OP_DRAW_INDEX_INDIRECT: case OP_DRAW_INDEX_2: case OP_DRAW_INDIRECT_MULTI:
            case OP_DRAW_INDEX_AUTO: case OP_DRAW_INDEX_IMMD: case OP_DRAW_INDEX_MULTI_AUTO: case OP_DRAW_INDEX_OFFSET_2:
            case OP_DRAW_INDEX_INDIRECT_MULTI: case OP_DRAW_INDIRECT_COUNT_MULTI: case OP_DRAW_INDEX_INDIRECT_COUNT_MULTI:
                (*draws)++; break;
            default: break;
            }
        }
        i += n;
    }
    return np;
}

static void cam_merge_pieces(pm4_frame_t *cur, const pm4_frame_t *acc)
{
    if (!cur->cam_on && !acc->cam_on) return;
    int zmap[PM4_CAM_ZSLOTS];
    for (uint32_t s = 0; s < PM4_CAM_ZSLOTS; s++)
        zmap[s] = (s < acc->ncam_z) ? cam_zslot_for(cur, acc->cam_z_base[s]) : -1;

    uint32_t n0 = cur->ncam_cb;
    for (uint32_t i = 0; i < acc->ncam_cb; i++) {
        const pm4_cam_cb_t *a = &acc->cam_cb[i];
        uint32_t akind = a->flags & (PM4_CAMF_VSHARP | PM4_CAMF_SRT);
        pm4_cam_cb_t *r = NULL;
        for (uint32_t j = 0; j < n0 && !r; j++)
            if (cur->cam_cb[j].base == a->base && (cur->cam_cb[j].flags & akind)) r = &cur->cam_cb[j];
        // Ring-buffered CB/SRT across multi-piece scans: match shared bindings by (kind, stage, ud_slot, tbl_dw, bytes)
        if (!r && (a->zd_total >= 4u || a->cs_disps > 0u)) {
            for (uint32_t j = 0; j < n0 && !r; j++) {
                pm4_cam_cb_t *c = &cur->cam_cb[j];
                if ((c->flags & akind) && c->stage == a->stage && c->ud_slot == a->ud_slot &&
                    c->tbl_dw == a->tbl_dw && c->bytes == a->bytes && (c->zd_total >= 4u || c->cs_disps > 0u))
                    r = c;
            }
        }
        if (!r) {
            if (cur->ncam_cb >= PM4_MAX_CAM_CB) continue;
            r = &cur->cam_cb[cur->ncam_cb++];
            *r = *a;
            memset(r->zd_by_z, 0, sizeof(r->zd_by_z));
            for (uint32_t s = 0; s < acc->ncam_z && s < PM4_CAM_ZSLOTS; s++)
                if (zmap[s] >= 0) r->zd_by_z[zmap[s]] = a->zd_by_z[s];
            continue;
        }
        r->flags |= a->flags;
        if (a->bytes > r->bytes && a->bytes <= 4096u) r->bytes = a->bytes;
        r->zd_total += a->zd_total;
        r->cs_disps += a->cs_disps;
        r->cs_taa += a->cs_taa;
        if (a->first_draw < r->first_draw) r->first_draw = a->first_draw;
        for (uint32_t s = 0; s < acc->ncam_z && s < PM4_CAM_ZSLOTS; s++) {
            if (zmap[s] < 0) continue;
            uint32_t sum = (uint32_t)r->zd_by_z[zmap[s]] + (uint32_t)a->zd_by_z[s];
            r->zd_by_z[zmap[s]] = sum > 0xFFFFu ? 0xFFFFu : (uint16_t)sum;
        }
    }
}

void pm4_merge(pm4_frame_t *cur, const pm4_frame_t *acc)
{
    for (uint32_t i = 0; i < acc->nrt; i++) {
        const pm4_rt_t *a = &acc->rt[i];
        pm4_rt_t *r = NULL;
        for (uint32_t j = 0; j < cur->nrt && !r; j++)
            if (cur->rt[j].base == a->base && pm4_desc_eq(&cur->rt[j].d, &a->d)) r = &cur->rt[j];
        if (!r) {   // a T#-only row of an earlier piece, or a target this frame did not write
            if (cur->nrt >= PM4_MAX_RT) { cur->rt_overflow++; continue; }
            pm4_rt_t *n = &cur->rt[cur->nrt];
            *n = *a;
            // another surface written over its memory after it was entered (this piece saw every write): aliased, as
            // mark_alias_full would have flagged it in a walk of the whole frame (never written itself: no reset)
            if (!(n->flags & PM4RT_ALIASED) && (n->flags & PM4RT_TSONLY) && !n->wdraws && !n->wzdraws)
                for (uint32_t j = 0; j < cur->nrt; j++) {
                    const pm4_rt_t *w = &cur->rt[j];
                    uint32_t real = (w->flags & PM4RT_TSONLY) ? w->wdraws + w->wzdraws : w->draws;
                    if (real && w->last_draw > n->first_draw && ranges_overlap(w->base, w->size, n->base, n->size) &&
                        !same_surface(n, w->base, &w->d))
                        n->flags |= PM4RT_ALIASED;
                }
            cur->nrt++;
            continue;
        }
        if ((a->flags & PM4RT_TSONLY) && a->first_draw < r->first_draw) {
            // a walk of the whole frame would have entered this row from that earlier T# (placeholders 20 / 20, see
            // tsharp_match) and counted this piece's writes on top: the same here. cur's row came from a write before
            // the cursor (no T# matching there) or from a later T# (placeholders already in it)
            if (!(r->flags & PM4RT_TSONLY)) {
                r->flags |= PM4RT_TSONLY;
                r->draws += a->draws - a->wdraws; r->zdraws += a->zdraws - a->wzdraws;
                if (r->d.depth) r->zfunc[6] += a->zfunc[6];
                r->slot_mask |= a->slot_mask;
            }
            r->first_draw = a->first_draw; r->first_pass = a->first_pass; r->mark = a->mark;
            // never written: last_draw is where the row was entered (later sightings do not move it)
            if (!r->wdraws && !r->wzdraws) { r->last_draw = a->last_draw; r->last_pass = a->last_pass; }
        } else if (a->last_draw > r->last_draw) { r->last_draw = a->last_draw; r->last_pass = a->last_pass; }
        if (a->samp_draw && (!r->samp_draw || a->samp_draw < r->samp_draw)) {
            r->samp_draw = a->samp_draw;
            memcpy(r->samp_t, a->samp_t, sizeof(r->samp_t));
        }
        if (a->samp_last > r->samp_last) r->samp_last = a->samp_last;
        r->samp_ps += a->samp_ps; r->samp_cs += a->samp_cs;
        r->flags |= a->flags & PM4RT_SAMPLED;
        if (!r->w || !r->h) { r->w = a->w; r->h = a->h; }
    }
    cam_merge_pieces(cur, acc);
    if (acc->ntaa || acc->taa_drop || acc->ntaa_pyr || acc->ntaa_src) taa_merge(cur, acc);
    cur->tables_read += acc->tables_read;
    cur->tsharp_hits += acc->tsharp_hits; cur->us += acc->us; cur->tables_us += acc->tables_us;
    cur->mem_calls += acc->mem_calls; cur->mem_q += acc->mem_q; cur->mem_gap += acc->mem_gap; cur->mem_us += acc->mem_us;
    for (uint32_t i = 0; i < acc->ncscopy; i++)
        cscopy_add(cur, acc->cscopy[i].a, acc->cscopy[i].b, acc->cscopy[i].bytes);
    if (!cur->pro_disp.seen_cb && acc->pro_disp.seen_cb) {
        cur->pro_disp.seen_cb   = 1u;
        cur->pro_disp.cb_fmt    = acc->pro_disp.cb_fmt;
        cur->pro_disp.cb_num    = acc->pro_disp.cb_num;
        cur->pro_disp.cb_tile   = acc->pro_disp.cb_tile;
        cur->pro_disp.cb_pitch  = acc->pro_disp.cb_pitch;
        cur->pro_disp.cb_alloch = acc->pro_disp.cb_alloch;
        cur->pro_disp.cb_info   = acc->pro_disp.cb_info;
        cur->pro_disp.cb_attrib = acc->pro_disp.cb_attrib;
    }
    if (!cur->pro_disp.seen_t && acc->pro_disp.seen_t) {
        cur->pro_disp.seen_t  = 1u;
        cur->pro_disp.t_tile  = acc->pro_disp.t_tile;
        cur->pro_disp.t_dfmt  = acc->pro_disp.t_dfmt;
        cur->pro_disp.t_nfmt  = acc->pro_disp.t_nfmt;
        cur->pro_disp.t_w     = acc->pro_disp.t_w;
        cur->pro_disp.t_h     = acc->pro_disp.t_h;
        cur->pro_disp.t_pitch = acc->pro_disp.t_pitch;
        cur->pro_disp.t6      = acc->pro_disp.t6;
    }
}

// work-notify: additive merge (see pm4scan.h). cur walked [cursor, end of the piece) fully and nothing before it, acc
// holds [frame start, cursor): every count is the sum, first / last in order, flags united. A T#-only row keeps its
// placeholders once (the larger of the two). ALIASED: cur's state for a row cur wrote (its writes are the latest);
// an older row cur did not write is aliased when a surface cur wrote overlaps it (cur's writes are all later), as
// mark_alias_full would have done in a walk of the whole frame. A T#-only row of cur (no write in cur) whose base an
// earlier piece saw written (or under another descriptor) is that row's sampling: tsharp_match matches by base, so a
// walk of the whole frame would have counted it there; its samp facts go to acc's row and cur's row is dropped.
void pm4_merge_add(pm4_frame_t *cur, const pm4_frame_t *acc)
{
    uint32_t n0 = cur->nrt;
    int16_t fold[PM4_MAX_RT]; uint8_t gone[PM4_MAX_RT];
    for (uint32_t j = 0; j < n0; j++) {
        const pm4_rt_t *s = &cur->rt[j];
        fold[j] = -1; gone[j] = 0;
        if (!(s->flags & PM4RT_TSONLY) || s->wdraws || s->wzdraws) continue;
        for (uint32_t i = 0; i < acc->nrt && fold[j] < 0; i++) {
            const pm4_rt_t *a = &acc->rt[i];
            if (a->base == s->base && a->draws && (a->wdraws || a->wzdraws || !pm4_desc_eq(&a->d, &s->d))) fold[j] = (int16_t)i;
        }
    }
    for (uint32_t i = 0; i < acc->nrt; i++) {
        const pm4_rt_t *a = &acc->rt[i];
        pm4_rt_t *r = NULL;
        for (uint32_t j = 0; j < n0 && !r; j++)
            if (fold[j] < 0 && cur->rt[j].base == a->base && pm4_desc_eq(&cur->rt[j].d, &a->d)) r = &cur->rt[j];
        if (!r) {
            if (cur->nrt >= PM4_MAX_RT) { cur->rt_overflow++; continue; }
            r = &cur->rt[cur->nrt++];
            *r = *a;
            r->flags &= ~PM4RT_ALIASED;
            r->flags |= a->flags & PM4RT_ALIASED;
        } else {
            uint32_t pa = a->draws - a->wdraws, pr = r->draws - r->wdraws;          // T#-only placeholders
            uint32_t za = a->zdraws - a->wzdraws, zr = r->zdraws - r->wzdraws;
            uint32_t written_cur = r->wdraws + r->wzdraws, cw = r->wdraws;
            r->draws = (pa > pr ? pa : pr) + a->wdraws + r->wdraws;
            r->zdraws = (za > zr ? za : zr) + a->wzdraws + r->wzdraws;
            r->wdraws += a->wdraws; r->wzdraws += a->wzdraws;
            for (int k = 0; k < 8; k++) {
                if (k == 6 && r->d.depth && (r->flags & PM4RT_TSONLY) && (a->flags & PM4RT_TSONLY)) {
                    uint32_t x = a->zfunc[6], y = r->zfunc[6];   // both rows carry the 20 placeholder once
                    r->zfunc[6] = x + y >= 20u ? x + y - 20u : x + y;
                } else r->zfunc[k] += a->zfunc[k];
            }
            r->decomp += a->decomp;
            r->slot_mask |= a->slot_mask;
            uint32_t keep_alias = r->flags & PM4RT_ALIASED;
            r->flags |= a->flags;
            r->flags &= ~PM4RT_ALIASED;
            r->flags |= written_cur ? keep_alias : (keep_alias | (a->flags & PM4RT_ALIASED));
            if (a->first_draw <= r->first_draw) { r->first_draw = a->first_draw; r->first_pass = a->first_pass; r->mark = a->mark; }
            if (!written_cur && !(r->wdraws + r->wzdraws)) { r->last_draw = a->last_draw; r->last_pass = a->last_pass; }
            else if (a->last_draw > r->last_draw) { r->last_draw = a->last_draw; r->last_pass = a->last_pass; }
            // (never written: last_draw is where the row was entered, acc's; tsharp_match does not move it later)
            if (a->samp_draw && (!r->samp_draw || a->samp_draw < r->samp_draw)) {
                r->samp_draw = a->samp_draw;
                memcpy(r->samp_t, a->samp_t, sizeof(r->samp_t));
            }
            if (a->samp_last > r->samp_last) r->samp_last = a->samp_last;
            r->samp_ps += a->samp_ps; r->samp_cs += a->samp_cs;
            if (!written_cur) { r->w = a->w; r->h = a->h; }   // the size of its last write / its entry (acc's)
            else if (!r->w || !r->h) { r->w = a->w; r->h = a->h; }
            else if (r->wdraws > 64u && cw <= 64u && (uint64_t)r->w * r->h * 2u < (uint64_t)a->w * a->h) {
                r->w = a->w; r->h = a->h;
            }
            if (!written_cur) { r->clear_word[0] = a->clear_word[0]; r->clear_word[1] = a->clear_word[1]; }
        }
        for (uint32_t j = 0; j < n0; j++) {   // cur's T#-only sightings of this target: its sampling
            if (fold[j] != (int16_t)i) continue;
            const pm4_rt_t *s = &cur->rt[j];
            if (s->samp_draw && (!r->samp_draw || s->samp_draw < r->samp_draw)) {
                r->samp_draw = s->samp_draw;
                memcpy(r->samp_t, s->samp_t, sizeof(r->samp_t));
            }
            if (s->samp_last > r->samp_last) r->samp_last = s->samp_last;
            r->samp_ps += s->samp_ps; r->samp_cs += s->samp_cs;
            r->flags |= s->flags & PM4RT_SAMPLED;
            if (s->w && s->h && s->w <= r->d.pitch && s->h <= r->d.alloc_h && s->w <= r->w && s->h <= r->h &&
                (s->w < r->w || s->h < r->h)) { r->w = s->w; r->h = s->h; }   // tsharp_match's refinement
            gone[j] = 1;
        }
        // an older row that cur did not write: a surface cur wrote over its memory (later) aliases it
        if (!(r->flags & PM4RT_ALIASED) && !(r->wdraws + r->wzdraws > a->wdraws + a->wzdraws))
            for (uint32_t j = 0; j < n0; j++) {
                const pm4_rt_t *w = &cur->rt[j];
                if (w == r || !(w->wdraws + w->wzdraws)) continue;
                if (ranges_overlap(w->base, w->size, r->base, r->size) && !same_surface(r, w->base, &w->d) &&
                    w->first_draw >= a->last_draw)
                    r->flags |= PM4RT_ALIASED;
            }
    }
    {   // drop the folded rows (order kept)
        uint32_t o = 0;
        for (uint32_t j = 0; j < cur->nrt; j++) {
            if (j < n0 && gone[j]) continue;
            if (o != j) cur->rt[o] = cur->rt[j];
            o++;
        }
        cur->nrt = o;
    }
    // ordinals: n-th distinct address of a descriptor in first-write order, as one walk of the frame numbers them
    for (uint32_t i = 0; i < cur->nrt; i++) {
        uint32_t o = 0;
        for (uint32_t j = 0; j < cur->nrt; j++)
            if (j != i && pm4_desc_eq(&cur->rt[j].d, &cur->rt[i].d) &&
                (cur->rt[j].first_draw < cur->rt[i].first_draw || (cur->rt[j].first_draw == cur->rt[i].first_draw && j < i)))
                o++;
        cur->rt[i].ordinal = o;
    }
    cam_merge_pieces(cur, acc);
    if (acc->ntaa || acc->taa_drop || acc->ntaa_pyr || acc->ntaa_src) taa_merge(cur, acc);
    cur->tables_read += acc->tables_read;
    cur->tsharp_hits += acc->tsharp_hits; cur->us += acc->us; cur->tables_us += acc->tables_us;
    cur->mem_calls += acc->mem_calls; cur->mem_q += acc->mem_q; cur->mem_gap += acc->mem_gap; cur->mem_us += acc->mem_us;
    cur->zdecomp += acc->zdecomp; cur->dma += acc->dma; cur->badpkt += acc->badpkt;
    {
        pm4_zop_t orig[PM4_MAX_ZOP];
        uint32_t norig = cur->nzop;
        memcpy(orig, cur->zop, norig * sizeof(orig[0]));
        memcpy(cur->zop, acc->zop, acc->nzop * sizeof(orig[0]));
        cur->nzop = acc->nzop;
        for (uint32_t i = 0; i < norig; i++) {
            uint32_t k = 0;
            for (; k < cur->nzop; k++) {
                if (cur->zop[k].base == orig[i].base && cur->zop[k].fmt == orig[i].fmt &&
                    (!cur->zop[k].pitch || !orig[i].pitch || cur->zop[k].pitch == orig[i].pitch)) {
                    if (!cur->zop[k].pitch && orig[i].pitch) cur->zop[k].pitch = orig[i].pitch;
                    break;
                }
            }
            if (k == cur->nzop) {
                if (cur->nzop >= PM4_MAX_ZOP) continue;
                cur->zop[cur->nzop++] = orig[i];
            } else {
                cur->zop[k].ndec += orig[i].ndec;
                cur->zop[k].has_c |= orig[i].has_c;
                if (orig[i].ndec || orig[i].has_c) cur->zop[k].end_c = orig[i].end_c;
            }
        }
        zop_sync_rt(cur, 0);
    }
    for (uint32_t i = 0; i < acc->ncscopy; i++)
        cscopy_add(cur, acc->cscopy[i].a, acc->cscopy[i].b, acc->cscopy[i].bytes);
    if (!cur->pro_disp.seen_cb && acc->pro_disp.seen_cb) {
        cur->pro_disp.seen_cb   = 1u;
        cur->pro_disp.cb_fmt    = acc->pro_disp.cb_fmt;
        cur->pro_disp.cb_num    = acc->pro_disp.cb_num;
        cur->pro_disp.cb_tile   = acc->pro_disp.cb_tile;
        cur->pro_disp.cb_pitch  = acc->pro_disp.cb_pitch;
        cur->pro_disp.cb_alloch = acc->pro_disp.cb_alloch;
        cur->pro_disp.cb_info   = acc->pro_disp.cb_info;
        cur->pro_disp.cb_attrib = acc->pro_disp.cb_attrib;
    }
    if (!cur->pro_disp.seen_t && acc->pro_disp.seen_t) {
        cur->pro_disp.seen_t  = 1u;
        cur->pro_disp.t_tile  = acc->pro_disp.t_tile;
        cur->pro_disp.t_dfmt  = acc->pro_disp.t_dfmt;
        cur->pro_disp.t_nfmt  = acc->pro_disp.t_nfmt;
        cur->pro_disp.t_w     = acc->pro_disp.t_w;
        cur->pro_disp.t_h     = acc->pro_disp.t_h;
        cur->pro_disp.t_pitch = acc->pro_disp.t_pitch;
        cur->pro_disp.t6      = acc->pro_disp.t6;
    }
}

// a known PM4 type-3 opcode (GCN / GNM command streams): the header chain of pm4_sync
static int pm4_known_op(uint32_t op)
{
    switch (op) {
    case 0x10: case 0x11: case 0x12: case 0x13: case 0x15: case 0x16: case 0x17: case 0x18: case 0x19: case 0x1A:
    case 0x1B: case 0x1C: case 0x1D: case 0x1E: case 0x1F: case 0x20: case 0x21: case 0x22: case 0x23: case 0x24:
    case 0x25: case 0x26: case 0x27: case 0x28: case 0x29: case 0x2A: case 0x2C: case 0x2D: case 0x2E: case 0x2F:
    case 0x30: case 0x31: case 0x32: case 0x33: case 0x34: case 0x35: case 0x37: case 0x38: case 0x39: case 0x3A:
    case 0x3B: case 0x3C: case 0x3D: case 0x3E: case 0x3F: case 0x40: case 0x41: case 0x42: case 0x43: case 0x44:
    case 0x45: case 0x46: case 0x47: case 0x48: case 0x49: case 0x4A: case 0x4B: case 0x4C: case 0x50: case 0x51:
    case 0x58: case 0x59: case 0x5A: case 0x5B: case 0x5D: case 0x5E: case 0x5F: case 0x60: case 0x61: case 0x63:
    case 0x64: case 0x65: case 0x66: case 0x68: case 0x69: case 0x6A: case 0x6B: case 0x6D: case 0x6E: case 0x6F:
    case 0x71: case 0x72: case 0x73: case 0x74: case 0x76: case 0x77: case 0x78: case 0x79: case 0x7A: case 0x7B:
    case 0x7C: case 0x7D: case 0x7E: case 0x7F: case 0x80: case 0x81: case 0x82: case 0x83: case 0x84: case 0x85:
    case 0x86: case 0x87: case 0x88: case 0x89: case 0x8A: case 0x8B: case 0x8C: case 0x8D: case 0x8E: case 0x9C:
    case 0x9D: case 0xA0: case 0xA1: case 0xA2: case 0xA3: case 0xA4: case 0xA5: case 0xA6: case 0xA7:
        return 1;
    default:
        return 0;
    }
}

uint32_t pm4_sync(const uint32_t *p, uint32_t ndw, uint32_t from, uint32_t window, uint32_t chain)
{
    for (uint32_t s = from; s < ndw && s - from < window; s++) {
        uint32_t q = s, k = 0;
        while (k < chain && q < ndw) {
            uint32_t h = p[q];
            if (PKT_TYPE(h) == 2u) { q++; k++; continue; }                   // filler
            if (PKT_TYPE(h) != 3u || (h & 0xFCu) || !pm4_known_op(PKT_OP(h))) break;
            uint32_t n = (PKT_OP(h) == OP_NOP && PKT_COUNT(h) == 0x3FFFu) ? 1u : PKT_COUNT(h) + 2u;
            if (n > ndw - q) break;
            q += n; k++;
        }
        if (k >= chain || (k > 0 && q == ndw)) return s;                     // the chain (or the buffer's end)
    }
    return ~0u;
}

void pm4_resume_policy_j(pm4_resume_t *rs, uint32_t jump) { rs->jump = jump; }
static void rs_cursor_j(pm4_resume_t *rs, const pm4_frame_t *cur)
{
    int same = rs->jcall == cur->stop_call && rs->jentry == cur->stop_entry && rs->jdoff == cur->stop_off &&
               rs->jiboff == cur->stop_iboff && cur->rs_jump;
    rs->stuck_same = same ? rs->stuck_same + 1u : 0u;
    if (same) {
        int dsame = (rs->jd_stk == cur->stop_d);
        for (uint32_t k = 0; dsame && k <= cur->stop_d && k <= PM4_MAX_DEPTH; k++)
            dsame = (rs->jch[k] == cur->stop_ch[k] && rs->jdoff_s[k] == cur->stop_doff[k]);
        if (!dsame) rs->stuck_same = 0u;
    }
    rs->jcall = cur->stop_call; rs->jentry = cur->stop_entry; rs->jdoff = cur->stop_off; rs->jesz = cur->stop_esz;
    rs->jiboff = cur->stop_iboff; rs->jibsz = cur->stop_ibsz;
    rs->jd_stk = cur->stop_d;
    memcpy(rs->jch, cur->stop_ch, sizeof(rs->jch));
    memcpy(rs->jdoff_s, cur->stop_doff, sizeof(rs->jdoff_s));
    memcpy(rs->jdsz_s, cur->stop_dsz, sizeof(rs->jdsz_s));
    memcpy(rs->jdhdr, cur->stop_dhdr, sizeof(rs->jdhdr));
    memcpy(rs->jdbase, cur->stop_dbase, sizeof(rs->jdbase));
    rs->jd = cur->draws; rs->jdisp = cur->dispatches; rs->jpass = cur->passes; rs->jpev0 = cur->pass_ev0;
    rs->jset = cur->last_set; rs->jdset = cur->last_dset;
}

void pm4_resume_arm(const pm4_resume_t *rs, pm4_frame_t *cur)
{
    cur->rs_on = rs->active ? 1u : 0u;
    cur->rs_pass = rs->pass; cur->rs_set = rs->set; cur->rs_off = rs->off; cur->rs_ev = rs->ev;
    cur->rs_xcall = rs->active && rs->xcall ? 1u : 0u; cur->rs_weak = rs->weak ? 1u : 0u; cur->budget_fine = rs->fine ? 1u : 0u;
    cur->rs_call = rs->call; cur->rs_cd = rs->cd; cur->rs_cdisp = rs->cdisp; cur->rs_cpass = rs->cpass;
    cur->rs_cpev0 = rs->cpev0; cur->rs_cset = rs->cset; cur->rs_cdset = rs->cdset; cur->rs_dset = rs->dset;
    cur->rs_cfset = rs->cfset; cur->rs_cfdset = rs->cfdset;
    cur->rs_jump = rs->active && rs->jump ? 1u : 0u;
    if (cur->rs_jump) cur->rs_xcall = 0;   // the jump replaces the event-anchored call resume
    cur->rs_jcall = rs->jcall; cur->rs_jentry = rs->jentry; cur->rs_jdoff = rs->jdoff; cur->rs_jesz = rs->jesz;
    cur->rs_jiboff = rs->jiboff; cur->rs_jibsz = rs->jibsz;
    cur->rs_jd_stk = rs->jd_stk;
    memcpy(cur->rs_jch, rs->jch, sizeof(cur->rs_jch));
    memcpy(cur->rs_jdoff_s, rs->jdoff_s, sizeof(cur->rs_jdoff_s));
    memcpy(cur->rs_jdsz_s, rs->jdsz_s, sizeof(cur->rs_jdsz_s));
    memcpy(cur->rs_jdhdr, rs->jdhdr, sizeof(cur->rs_jdhdr));
    memcpy(cur->rs_jdbase, rs->jdbase, sizeof(cur->rs_jdbase));
    cur->rs_jd = rs->jd; cur->rs_jdisp = rs->jdisp; cur->rs_jpass = rs->jpass; cur->rs_jpev0 = rs->jpev0;
    cur->rs_jset = rs->jset; cur->rs_jdset = rs->jdset;
}

static uint32_t rs_limit(const pm4_resume_t *rs)
{
    return rs->max_pieces ? (rs->max_pieces < PM4_RS_PIECES_MAX ? rs->max_pieces : PM4_RS_PIECES_MAX) : PM4_RS_PIECES;
}
static uint32_t rs_gap(const pm4_resume_t *rs) { return rs->gap ? rs->gap : PM4_RS_GAP; }
void pm4_resume_abort(pm4_resume_t *rs)
{
    uint32_t mp = rs->max_pieces, gp = rs->gap, xc = rs->xcall, wk = rs->weak, fn = rs->fine, jp = rs->jump;
    memset(rs, 0, sizeof(*rs));
    rs->max_pieces = mp; rs->gap = gp; rs->xcall = xc; rs->weak = wk; rs->fine = fn; rs->jump = jp;
}
void pm4_resume_policy(pm4_resume_t *rs, uint32_t max_pieces, uint32_t gap) { rs->max_pieces = max_pieces; rs->gap = gap; }
void pm4_resume_policy_x(pm4_resume_t *rs, uint32_t xcall, uint32_t weak, uint32_t fine)
{
    rs->xcall = xcall; rs->weak = weak; rs->fine = fine;
}
// the cursor's call start and descriptor set (xcall / weak), next to pm4_resume_cursor
static void rs_cursor_x(pm4_resume_t *rs, const pm4_frame_t *cur)
{
    rs->dset = cur->last_dset;
    if (!cur->cs_fset_ok && cur->pcs_ok) {   // stopped before the first draw of its call: anchor at the call before
        rs->call = cur->pcs_call; rs->cd = cur->pcs_d; rs->cdisp = cur->pcs_disp; rs->cpass = cur->pcs_pass;
        rs->cpev0 = cur->pcs_pev0; rs->cset = cur->pcs_set; rs->cdset = cur->pcs_dset; rs->cfset = cur->pcs_fset;
        rs->cfdset = 0;
        return;
    }
    rs->call = cur->cs_call; rs->cd = cur->cs_d; rs->cdisp = cur->cs_disp; rs->cpass = cur->cs_pass;
    rs->cpev0 = cur->cs_pev0; rs->cset = cur->cs_set; rs->cdset = cur->cs_dset;
    rs->cfset = cur->cs_fset_ok ? cur->cs_fset : 0; rs->cfdset = cur->cs_fset_ok ? cur->cs_fdset : 0;
    if (!cur->cs_fset_ok) rs->call = 0;   // no call with a known identity: the prefix from the frame start (as scan2)
}
// a structure change (diagnostics): the first submit call whose start differs between acc (the published frame so far)
// and cur, with the events of both there
static void rs_change_note(pm4_resume_t *rs, const pm4_frame_t *cur, const pm4_frame_t *acc)
{
    rs->chg_n++;
    rs->chg_call = ~0u; rs->chg_old = acc->draws + acc->dispatches; rs->chg_new = cur->draws + cur->dispatches;
    rs->chg_ev = cur->rs_ev;
    (void)acc;
    uint32_t n = rs->ncall0 < cur->calls ? rs->ncall0 : cur->calls;   // against the scan's first piece (whole calls)
    if (n > PM4_CALL_LOG) n = PM4_CALL_LOG;
    for (uint32_t c = 0; c < n; c++)
        if (cur->call_ev[c] != ~0u && rs->call_ev0[c] != cur->call_ev[c]) {
            rs->chg_call = c; rs->chg_old = rs->call_ev0[c]; rs->chg_new = cur->call_ev[c];
            return;
        }
    if (cur->rs_mismatch && cur->xskipped) { rs->chg_call = cur->rs_call; return; }   // another first target set there
    if (rs->ncall0 != cur->calls) rs->chg_call = n;
}

static void rs_piece(pm4_resume_t *rs, const pm4_frame_t *cur, uint32_t ev0, uint32_t d0)
{
    if (rs->npiece >= rs_limit(rs)) return;
    pm4_piece_t *k = &rs->piece[rs->npiece++];
    k->ev0 = ev0; k->ev1 = cur->draws + cur->dispatches; k->d0 = d0; k->d1 = cur->draws;
    k->pass = cur->rs_pass; k->us = cur->us;
    k->call = cur->rs_jump ? cur->rs_jcall : cur->rs_xcall ? cur->rs_call : 0u; k->skipped = cur->xskipped;
    k->dw = cur->dwords; k->calls = cur->calls;
    k->abort = cur->abort;
}

int pm4_resume_step(pm4_resume_t *rs, pm4_frame_t *cur, pm4_frame_t *acc)
{
    if (!rs->active) {   // the first piece: a walk from the frame start (a new scan, or a restart)
        memcpy(acc, cur, sizeof(*acc));
        rs->ncall0 = cur->calls < PM4_CALL_LOG ? cur->calls : PM4_CALL_LOG;
        memcpy(rs->call_ev0, cur->call_ev, sizeof(rs->call_ev0));
        if (!rs->again) rs->restarts = 0;   // a new scan (not a restart of this one)
        rs->again = 0;
        rs->npiece = 0; rs->pieces = 1; rs->wait = 0;
        rs_piece(rs, cur, 1u, 0u);
        rs->piece[0].pass = 0;
        rs->covered = cur->draws; rs->total = cur->draws;
        if (cur->abort != PM4_ABORT_TIME) { rs->result = PM4_RS_ONE; return 1; }
        rs->active = 1; rs->drifts = 0;
        pm4_resume_cursor(cur, &rs->pass, &rs->set, &rs->off);
        rs->jcall = ~0u; rs_cursor_x(rs, cur); rs_cursor_j(rs, cur); rs->jumps = rs->nojump = 0; rs->stuck_same = 0;
        rs->ev = cur->draws + cur->dispatches + 1u;
        rs->wait = rs_gap(rs);
        return 0;
    }
    rs->pieces++;
    rs->xskipped = cur->xskipped;
    if (cur->rs_jump) {   // round 2: jump resume (no event matching)
        if (cur->jumped) rs->jumps++;
        if (cur->rs_skip && !cur->abort) {   // the frame ended before the cursor's call / entry: its tail is walked
            rs_piece(rs, cur, rs->ev, rs->jd);
            rs->piece[rs->npiece ? rs->npiece - 1u : 0].d1 = rs->jd;
            rs->active = 0; rs->result = PM4_RS_DONE; rs->wait = 0;
            return 1;                                            // acc: the scan so far (complete up to its end)
        }
        if (cur->abort == PM4_ABORT_BADPKT && cur->jump_try && !cur->jumped) { rs->nojump++; }
    }
    if (cur->rs_mismatch || (cur->rs_skip && !cur->abort)) {   // the pass of the cursor is gone: another frame
        rs_change_note(rs, cur, acc);
        rs->active = 0;
        if (rs->restarts < PM4_RS_RESTARTS) { rs->restarts++; rs->again = 1; rs->wait = rs_gap(rs); return 0; }
        rs->result = PM4_RS_CHANGED; rs->wait = 0;   // (above: start over from the frame start on a later frame)
        return 1;                                              // acc: what the earlier pieces collected
    }
    if (cur->rs_skip) { rs->active = 0; rs->result = PM4_RS_STUCK; rs->wait = 0; return 1; }
    rs_piece(rs, cur, cur->rs_ev0, cur->rs_d0);
    rs->drifts += cur->rs_drifted;
    rs->covered += cur->draws - cur->rs_d0; rs->total = cur->draws;
    if (cur->rs_xcall || cur->rs_jump) pm4_merge_add(cur, acc); else pm4_merge(cur, acc);
    memcpy(acc, cur, sizeof(*acc));
    int done = !cur->abort ? PM4_RS_DONE : cur->abort != PM4_ABORT_TIME ? PM4_RS_OTHER :
               rs->pieces >= rs_limit(rs) ? PM4_RS_LIMIT : -1;
    if (done >= 0) { rs->active = 0; rs->result = done; rs->wait = 0; return 1; }
    pm4_resume_cursor(cur, &rs->pass, &rs->set, &rs->off);
    rs_cursor_x(rs, cur); rs_cursor_j(rs, cur);
    if (rs->stuck_same >= 2u) { rs->active = 0; rs->result = PM4_RS_STUCK; rs->wait = 0; return 1; }   // jump: no progress
    rs->ev = cur->draws + cur->dispatches + 1u;
    rs->wait = rs_gap(rs);
    return 0;
}

int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *tile, uint32_t *pitch)
{
    if (!r->samp_draw) return 0;
    const uint32_t *t = r->samp_t;
    uint32_t type = t[3] >> 28, dfmt = (t[1] >> 20) & 0x3Fu;
    if (type != 9) return 0;
    int fmt_ok = 0;
    if (r->d.depth) {
        if (r->d.fmt == 3) fmt_ok = (dfmt == 4u || dfmt == 22u);        // Z32F: 32 or X24_8_32_FLOAT
        else if (r->d.fmt == 2) fmt_ok = (dfmt == 20u || dfmt == 21u);  // Z24: 8_24 or 24_8
        else if (r->d.fmt == 1) fmt_ok = (dfmt == 2u);                  // Z16: 16
    } else {
        fmt_ok = (r->d.fmt != 0u && dfmt == r->d.fmt);
    }
    if (!fmt_ok) return 0;
    uint32_t p = ((t[4] >> 13) & 0x3FFFu) + 1u, w = (t[2] & 0x3FFFu) + 1u;
    if (p < w || p > 16384u) return 0;
    *tile = (t[3] >> 20) & 0x1Fu;
    *pitch = p;
    return 1;
}

// ---------------------------------------------------------------------------------------------------------------
// Candidate ranking. Thresholds and what breaks them: docs/VELOCITY_RU.md, section B.
static int near_ratio(uint32_t a, uint32_t b, uint32_t num, uint32_t den)   // a ~ b * num / den within 3 %
{
    uint64_t t = (uint64_t)b * num, x = (uint64_t)a * den;
    return x * 100u >= t * 97u && x * 100u <= t * 103u;
}

static int ar_match(uint32_t w, uint32_t h, uint32_t sw, uint32_t sh)
{
    int64_t d = (int64_t)w * (int64_t)sh - (int64_t)h * (int64_t)sw;
    if (d < 0) d = -d;
    if ((uint64_t)d <= 16ull * (uint64_t)sh) return 1;
    return near_ratio(w * 9u, h * 16u, 1, 1) || near_ratio(w * sh, h * sw, 1, 1);
}

void pm4_rank(pm4_frame_t *f, uint32_t sw, uint32_t sh)
{
    zop_sync_rt(f, 1);
    for (uint32_t c = 0; c < f->ncscopy; c++) {
        uint64_t a = f->cscopy[c].a, b = f->cscopy[c].b, bytes = f->cscopy[c].bytes;
        for (int dir = 0; dir < 2; dir++) {
            uint64_t sb = dir ? b : a, db = dir ? a : b;
            const pm4_rt_t *src = NULL;
            for (uint32_t i = 0; i < f->nrt; i++) {
                const pm4_rt_t *r = &f->rt[i];
                if (r->d.depth && r->base == sb && r->wdraws > 0 && !(r->flags & PM4RT_MSAA) && r->size == bytes) {
                    src = r;
                    break;
                }
            }
            if (!src) continue;
            for (uint32_t j = 0; j < f->nrt; j++) {
                pm4_rt_t *dst = &f->rt[j];
                if (dst->d.depth && dst->base == db && (dst->flags & PM4RT_TSONLY) && !dst->wdraws &&
                    (dst->flags & PM4RT_SAMPLED) && !(dst->flags & PM4RT_ALIASED) &&
                    dst->d.tile < 8u && dst->d.tile == src->d.tile &&
                    dst->d.fmt == src->d.fmt && dst->d.num == src->d.num && dst->d.pitch == src->d.pitch &&
                    bytes >= dst->size) {
                    dst->flags |= PM4RT_ZCOPY;
                    if (src->zfunc[1] + src->zfunc[3] + src->zfunc[4] + src->zfunc[6] > 0u)
                        memcpy(dst->zfunc, src->zfunc, sizeof(dst->zfunc));
                }
            }
        }
    }
    uint32_t tot = f->draws ? f->draws : 1u;
    uint32_t z_w = 0, z_h = 0, z_best_draws = 0;
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *r = &f->rt[i];
        if (r->d.depth && !(r->flags & PM4RT_MSAA) && r->w >= 640u && r->h >= 360u &&
            ar_match(r->w, r->h, sw, sh) && r->draws >= z_best_draws) {
            z_best_draws = r->draws;
            z_w = r->w;
            z_h = r->h;
        }
    }
    for (uint32_t i = 0; i < f->nrt; i++) {
        pm4_rt_t *r = &f->rt[i];
        int s = 0;
        int full = near_ratio(r->w, sw, 1, 1) && near_ratio(r->h, sh, 1, 1);
        int half = near_ratio(r->w, sw, 1, 2) && near_ratio(r->h, sh, 1, 2);
        int ar16_9 = ar_match(r->w, r->h, sw, sh);
        // Dynamic resolution: 50%..100% of display resolution, 1280x720..3840x2160 16:9 (including PS4 Pro neo=1
        // supersampling or sub-4K DRS), or horizontal DRS / checkerboard (50%..100% width at full height).
        int dyn_hi = !full && !half && ar16_9 &&
                     ((r->w * 100u >= sw * 63u && r->w <= sw && r->h * 100u >= sh * 63u && r->h <= sh) ||
                      (r->w >= 1248u && r->w <= 3840u && r->h >= 702u && r->h <= 2160u));
        int dyn_lo = !full && !half && !dyn_hi &&
                     ((ar16_9 && r->w * 2u >= sw && r->w <= sw && r->h * 2u >= sh && r->h <= sh) ||
                      (near_ratio(r->h, sh, 1, 1) && r->w * 2u >= sw && r->w <= sw));
        int dyn = dyn_hi || dyn_lo;
        if (r->d.depth) {
            if (full) s += 40; else if (dyn) s += 30; else if (half) s += 20; else s -= 40;
            if (r->d.fmt == 3) s += 10;
            else if (r->d.fmt == 2) s += 8;                             // Z24 depth buffer
            if (r->draws >= 50) s += 20; else if (r->draws >= 10) s += 10;
            if (r->flags & PM4RT_SAMPLED) s += 10;
            if (r->flags & PM4RT_MSAA) s -= 50;
            if (!(r->flags & PM4RT_ZCOPY) && r->first_draw * 2u > tot) s -= 10;   // depth of a late pass (shadow / UI)
            if (r->flags & PM4RT_ZCOPY) s += 15;                        // clean CS copy of DB depth sampled as T#
            if (r->flags & PM4RT_HTILE_DIRTY) s -= 15;                  // HTILE re-dirtied after last decompress
        } else {
            if (r->flags & PM4RT_DISPLAY) { r->score = -1000; continue; }
            if (r->nch == 2) s += 40;
            else if (r->nch == 4 && r->bpp == 8) s += 15;               // RGBA16: velocity in .xy or .zw
            else if (r->nch == 1) s -= 20;
            else if (r->nch == 4 && r->bpp == 4) s -= 5;                // RGBA8 G-buffer (packed velocity: rare)
            if (r->d.num == 7 || r->d.num == 1) s += 10; else if (r->d.num == 0) s += 5;
            else if (r->d.num == 6) s -= 30; else s -= 5;
            if (full || dyn_hi) s += 25; else if (half || dyn_lo) s += 20; else s -= 30;
            if (z_w && z_h && r->w == z_w && r->h == z_h && (r->zdraws * 2u >= r->draws || (r->flags & PM4RT_SAMPLED)))
                s += 10;                                                // matches primary 3D scene depth resolution
            if (r->draws >= 100) s += 15; else if (r->draws >= 20) s += 10; else if (r->draws <= 2) s -= 15;
            if (r->zdraws * 2u >= r->draws && r->draws) s += 15;         // rasterised geometry with depth test
            else if (r->zdraws == 0 && r->draws < 15) s -= 20;          // 2D post-TAA / UI pass without depth test
            if (r->flags & PM4RT_WITHMRT) s += 5;
            if (r->flags & PM4RT_SAMPLED) s += 10;                       // read later (TAA / motion blur)
            if (r->first_draw * 2u < tot) s += 5;                        // written in the first half of the frame
            if (r->flags & PM4RT_MSAA) s -= 50;
            if (r->bpp >= 16) s -= 10;
        }
        r->score = s;
    }

    // ---- Camera constant-buffer / SRT candidate filtering & ranking ----
    if (!f->cam_on) { f->ncam_cb = 0; return; }
    int bz = -1, bd = -1;
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *z = &f->rt[i];
        if (!z->d.depth) continue;
        if (z->score >= 50 && (bz < 0 || z->score > f->rt[bz].score)) bz = (int)i;
        if (z->w >= 640u && (bd < 0 || z->zdraws > f->rt[bd].zdraws)) bd = (int)i;
    }
    if (bz < 0) bz = bd;
    // CAMFIX: rank against the geometry pass, i.e. the display-shaped depth with the most z-draws, not the highest gv score
    // (wave4 CUSA00207: score picked 08eb1d0000, 20 z-test draws of a copy pass, over 08d05f0000 with 405 z-draws, so the
    // camera bindings of the geometry pass had a 0 % share and the watch was anchored to the 20-draw pass)
    int bg = -1;
    uint32_t bg_zd = 0;
    for (uint32_t i = 0; i < f->nrt; i++) {
        const pm4_rt_t *z = &f->rt[i];
        if (!z->d.depth || z->w < 640u || z->h < 360u) continue;
        if (sw && sh) {   // display aspect within 20 % (excludes square shadow maps / cube faces)
            uint64_t a = (uint64_t)z->w * sh, b = (uint64_t)z->h * sw;
            if ((a > b ? a - b : b - a) * 5u > b) continue;
        }
        uint32_t zd = (z->flags & PM4RT_TSONLY) ? z->wzdraws : z->zdraws;
        if (bg < 0 || zd > bg_zd || (zd == bg_zd && z->score > f->rt[bg].score)) { bg = (int)i; bg_zd = zd; }
    }
    if (bg >= 0 && bg_zd > 0u) bz = bg;
    int main_zslot = -1;
    uint32_t main_zdraws = 0;
    f->cam_main_ok = 0;
    if (bz >= 0) {
        main_zdraws = (f->rt[bz].flags & PM4RT_TSONLY) ? f->rt[bz].wzdraws : f->rt[bz].zdraws;
        for (uint32_t s = 0; s < f->ncam_z; s++)
            if (f->cam_z_base[s] == f->rt[bz].base) { main_zslot = (int)s; break; }
        f->cam_main_ok = 1;
        f->cam_main_base = f->rt[bz].base;
        f->cam_main_desc = f->rt[bz].d;
        f->cam_main_ord = f->rt[bz].ordinal;
        f->cam_main_zdraws = main_zdraws;
    }

    uint32_t nkeep = 0;
    for (uint32_t i = 0; i < f->ncam_cb; i++) {
        pm4_cam_cb_t c = f->cam_cb[i];
        c.zdraws = (main_zslot >= 0) ? c.zd_by_z[main_zslot] : 0u;
        c.flags &= ~PM4_CAMF_MAINZ;
        int overlap = 0;
        for (uint32_t d = 0; d < f->ndisplay && !overlap; d++)
            if (ranges_overlap(f->display[d], 1u, c.base, c.bytes)) overlap = 1;
        for (uint32_t r = 0; r < f->nrt && !overlap; r++)
            if (f->rt[r].draws && ranges_overlap(f->rt[r].base, f->rt[r].size, c.base, c.bytes)) overlap = 1;
        if (overlap) continue;

        int mainz_ok = (main_zdraws > 0u && c.zdraws * 2u >= main_zdraws);
        // CAMFIX: engines with several shader layouts split the geometry pass between bindings (wave4 CUSA05571: the
        // matrix V# at VS ud 4 is in 109 of 457 z-draws, 24 %): more than a fifth of the pass still qualifies, ranked lower
        int part_ok = !mainz_ok && main_zdraws > 0u && c.zdraws * 5u > main_zdraws;
        // CAMLIVE: geometry passes split across >= 3 shader layouts (CUSA05571 vs:4 256B = 14..18 %, CUSA00207 vs:2 SRT = 14 %)
        if (!mainz_ok && !part_ok && main_zdraws > 0u && c.zdraws >= 16u && c.zdraws * 10u >= main_zdraws) part_ok = 1;
        // CAMLIVE2: V# camera CBs on multi-layout engines down to 5% of main-Z draws (CUSA00207 vs:4 416B V# = 34/619 = 5.5 %)
        if (!mainz_ok && !part_ok && main_zdraws > 0u && c.zdraws >= 16u && (c.flags & PM4_CAMF_VSHARP) && c.zdraws * 20u >= main_zdraws) part_ok = 1;
        int cs_ok = (c.cs_taa > 0u) || (c.cs_disps > 0u && (c.flags & PM4_CAMF_VSHARP));
        if (!mainz_ok && !part_ok && !cs_ok) continue;

        int32_t sc = 0;
        if (mainz_ok) {
            c.flags |= PM4_CAMF_MAINZ;
            sc += 100;
            if (c.zdraws * 4u >= main_zdraws * 3u) sc += 20;
        } else if (part_ok) {
            sc += 60;
        }
        if (c.flags & PM4_CAMF_CSTAA) sc += 70;
        else if (c.cs_disps > 0u) sc += 25;
        if (c.flags & PM4_CAMF_VSHARP) sc += 30;
        if (c.bytes >= 128u && c.bytes <= 1024u) sc += 10;
        if (c.flags & PM4_CAMF_RING) sc -= 10;   // CAMFIX: a stable-address CB wins a tie (per-object decoys are rings)
        if (c.flags & PM4_CAMF_EUDTBL) sc -= 45; // CAMLIVE2: descriptor table full of V#/T#s ranks below V# camera CBs
        c.score = sc;
        f->cam_cb[nkeep++] = c;
    }
    for (uint32_t i = 1; i < nkeep; i++) {
        pm4_cam_cb_t cur = f->cam_cb[i];
        uint32_t j = i;
        while (j > 0) {
            const pm4_cam_cb_t *prev = &f->cam_cb[j - 1u];
            int better = (cur.score > prev->score) ||
                         (cur.score == prev->score && cur.zdraws > prev->zdraws) ||
                         (cur.score == prev->score && cur.zdraws == prev->zdraws && cur.cs_taa > prev->cs_taa);
            if (!better) break;
            f->cam_cb[j] = f->cam_cb[j - 1u];
            j--;
        }
        f->cam_cb[j] = cur;
    }
    f->ncam_cb = nkeep > PM4_CAM_OUT_MAX ? PM4_CAM_OUT_MAX : nkeep;
}
