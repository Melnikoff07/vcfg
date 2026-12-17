// profile_pairs.h - profile v2 "motion pairs": the pure part (no PS4 calls, host-tested by tools/tests/test_pairs.py).
// The GPU / thread glue is classic/source/gvpairs.h (included by gv.c). Format and costs: REPORT_PAIRS.txt.
//
// A pair = two consecutive game frames (T-1, T) at a moment of real camera motion. Per frame, on a common screen grid
// (160 x 90 by default, 240 x 135 with grid=240), gvc8 (no new shader) stores: the shown colour (RGBA8 centre sample),
// the main depth (min / max of 16 samples per cell) and the raw 16-bit channels of the 16_16 / 16_16_16_16 velocity
// candidates (.xy and, for 4-channel targets, .zw). The IO thread keeps a pair only when the luma of the two colour
// grids says "the camera moves": pp_motion below. pairs_full adds full-resolution colour (YCoCg 4:2:0 from pcopy8) +
// depth of T in a separate file (pairs-<CUSA>-<ver>.bin) for the vectorless-game gate (VCFG/Тупики.md, 11.11).
#pragma once
#include <stdint.h>
#include <stddef.h>

#define PP_FULL_MAGIC "VCFGPRS1"      // pairs-<CUSA>-<ver>.bin: same record framing as the profile (u32 type, u32 len)
#define PP_R_TEXT  1u                 // u64 t_us, text (as the profile)
#define PP_R_SCENE 6u                 // full-resolution scene (pp_scene_hdr_t + planes)
#define PP_MAXCAP  12u                // grid captures per frame (colour + depth + <= 8 velocity + spare)
#define PP_MAXVEL  8u                 // velocity captures per frame (a 4-channel target takes 2: .xy, .zw)
enum { PP_K_COLOUR = 0, PP_K_DEPTH = 1, PP_K_VXY = 2, PP_K_VZW = 3,
       PP_K_V32 = 4,    // evpack: a 32_32 target read as 16_16_16_16 UINT, .y / .w = the high halves of x / y (bfloat16)
       PP_K_RGBA = 5 }; // evpack: a game colour target (TAA history), centre sample clamped to [0, 1] as RGBA8

typedef struct {
    int on;              // grid pairs (flag /data/bb_probe/pairs: absent = on while the profile is on; "off" = off)
    uint32_t n;          // pairs to keep (n=4..6, default 5)
    uint32_t gap_s;      // seconds between kept pairs (gap=, >= 10)
    uint32_t hunt_ms;    // a probe (2 frames) every hunt_ms while a pair is due (default 1000, 250..5000)
    uint32_t probes;     // at most this many probes per session (default 900: 15 min of hunting at 1 s)
    uint32_t k;          // grid factor: 3 = 160 x 90, 2 = 240 x 135 (grid=240)
    float mad_lo, mad_hi;    // mean |dY| band of a camera move (0..255 luma; lo=, hi=)
    float move_frac;     // fraction of cells with |dY| > PP_MOVE_DY (the move covers the screen, not one object)
    float ystd_min;      // both frames textured (not a black / flat loading screen)
    float dmean_max;     // |mean Y1 - mean Y0| above this = fade / cut
    int full;            // pairs_full lists the title
    uint32_t scenes;     // full scenes to keep (scenes=, default 15, 1..24)
    uint32_t full_cap_mb;    // pairs file cap (cap=, default 200)
} pp_cfg_t;
#define PP_MOVE_DY 6

void pp_cfg_default(pp_cfg_t *c);
// /data/bb_probe/pairs (NULL = no file): "off" / "0" = off; n= gap= hunt= probes= grid=160|240 lo= hi= move=
void pp_cfg_pairs(pp_cfg_t *c, const char *text);
// /data/bb_probe/pairs_full (NULL = no file = off): CUSA ids (same = the title or its regional family), '*', scenes=,
// cap=, gap= (applies to full scenes). Returns c->full.
int pp_cfg_full(pp_cfg_t *c, const char *text, const char *title, int (*same)(const char *a, const char *b));

// grid geometry for factor k: gw x gh cells, dispatch gx x gy groups of 8 x 8, rows written (gy * 8), captures of one
// bytes-per-cell size share a block (k captures side by side in each row of 480 cells)
typedef struct { uint32_t k, gw, gh, gx, gy, rows, per_block, blk4, blk8, n4max, slot_bytes; } pp_grid_t;
int pp_grid(uint32_t k, pp_grid_t *g);   // 0 = k not 2 / 3
// byte offset of capture j (j-th of its bpc size) inside a slot, and its V# size
uint32_t pp_cap_off(const pp_grid_t *g, uint32_t bpc, uint32_t j);
uint32_t pp_cap_bytes(const pp_grid_t *g, uint32_t bpc, uint32_t j);

// luma (0..255, (54 R + 183 G + 19 B + 128) >> 8) of an RGBA8 grid (gvc8 mode 3: R in the low byte), rows stride_cells apart
void pp_luma(const uint32_t *rgba, uint32_t stride_cells, uint32_t w, uint32_t h, uint8_t *y);

enum { PP_OK = 0, PP_STATIC = 1, PP_CUT = 2, PP_FLAT = 3, PP_LOCAL = 4 };
const char *pp_why_name(int why);
typedef struct { float mad, moving, ystd0, ystd1, mean0, mean1; int why; } pp_motion_t;
// the camera-motion test of one pair: why = PP_OK when kept
int pp_motion(const uint8_t *y0, const uint8_t *y1, uint32_t w, uint32_t h, const pp_cfg_t *c, pp_motion_t *m);

// full-resolution codecs, one row at a time (IO thread, streamed into the pairs file)
// pcopy8 mode 1 words: (y * pitch + x) * 2 bytes = {Y(x), Y(x + 1), Co, Cg} for even x, chroma = 2 x 2 box (odd rows
// repeat the even row's chroma, so only even rows are stored: lossless with respect to what the GPU wrote)
void pp_ycocg_y_row(const uint32_t *pk, uint32_t w, uint8_t *y);         // w luma bytes
void pp_ycocg_c_row(const uint32_t *pk, uint32_t w, uint8_t *cocg);      // (w / 2) x {Co, Cg}
void pp_depth24_row(const uint32_t *fbits, uint32_t w, uint8_t *out);      // the top 24 bits of each float, little-endian

// record layouts (little-endian, packed by construction: only 4 / 8-byte fields, 8-aligned)
typedef struct {
    uint32_t index, gw, gh, k;
    uint32_t frame0, frame1, flags, ncap;     // flags: 1 = a full scene of these frames is in the pairs file
    uint64_t t0_us, t1_us;                    // process time at the end of each frame (gv_frame_end)
    float mad, moving, ystd0, ystd1;
    float gpu_ms0, gpu_ms1;                   // our fragment of each frame (GPU timestamps; -1 unknown)
    uint32_t disp_w, disp_h;
} pp_pair_hdr_t;                              // 80 bytes
typedef struct {
    uint16_t kind, bpc;                       // kind PP_K_*; bpc 4 (colour RGBA8 / velocity raw16x2) or 8 (depth min, max f32)
    uint32_t fmt, num, w, h, pitch, tile, alloc_h;   // colour: fmt = T# data format of the scanout (10 8_8_8_8, 9 2_10_10_10)
    uint64_t addr;
    uint32_t rtflags; int32_t score; uint32_t zrev, emitted;   // emitted: bit 0 frame T-1, bit 1 frame T
    uint32_t nz0, nz1;                        // gvc8 statistics: cells with a non-zero value per frame
} pp_cap_hdr_t;                               // 64 bytes; then per capture: frame T-1 cells, frame T cells (gw*gh*bpc each)
typedef struct {
    uint32_t index, w, h, flags;              // flags: 1 depth present, 2 reversed Z, 4 depth HTILE without decompress seen
    uint32_t frame0, frame1;
    uint64_t t0_us, t1_us;
    float mad, moving, gpu_ms0, gpu_ms1;
    uint32_t zw, zh, zfmt, colour_codec, depth_codec, pair_index;   // codec 1 = Y8 plane + CoCg 4:2:0 plane; 1 = f32 top 24 bits
} pp_scene_hdr_t;                             // 80 bytes; then Y0, C0, Y1, C1, depth(T), zero pad to 4
uint64_t pp_scene_bytes(uint32_t w, uint32_t h, uint32_t zw, uint32_t zh);   // payload size (header included, padded)
// the free tail of a netpool view for the grids: va = the view (NOT 64 KB aligned on the console: 0x2014b4000), used = end
// of the canvas groups FROM THE VIEW START (np_plan_at), size = the view. The tail starts at the next 64 KB-aligned
// ABSOLUTE address. 0 = no room.
int pp_pool_tail(uint64_t va, uint64_t size, uint64_t used, uint64_t *tail_va, uint64_t *tail_bytes);
