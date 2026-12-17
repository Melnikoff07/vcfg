/* C236T2: the classic 2.36 frame generation as a canvas tier, ON by default on a base PS4 canvas for the frames without
   trusted game vectors. Included by canvas_live.h (before canvas_harvest) when CV_C236 is 1 (main.c); host tests of
   canvas_live.h without it compile none of this.

   Override /data/bb_probe/c236tier (read once by plugin_load, raw kernel IO, cv_c236_on): no file = on; "0" / "off"
   as the first word = off (the own-flow tiers as before); a list of CUSA ids (any separators, a regional family counts)
   = only those titles; "all" / "1" / "*" / "on" = every title.
   Frame: the canvas runs a layout the tier can use (full or lite-with-history, 1080p: not the ring, not pc-lite, not
   canvas_720), the frame has NO game vectors (no vector target, no cam_mv / egomo frame, no shadow check: unconfirmed
   vectors keep the own flow, their check needs it; no c2_nonvec), and the budget governor is on its top tier
   (cv_gov_tier < CHEAP). canvas_build_locked then emits the passes of build_dcb_flow8: pyr8 me3 me2 gm8 fgs8 me1 mf8 |
   WaitFlipDone(mid) | phase8 warp8 [rcas8, the mid only, as post_mid_only()] writing the canvas scanout (mid), then the
   canvas's own retain_b (B -> history) and, with a game depth target, depth_near (the plausibility check of the depth
   goes on). Same shader code as the classic path (g_sh8_off, loaded in every mode by gpu_init), same dispatch sizes.
     work: its own 0x198000 bytes (W8_END 0x18C000, then W16 and the tr8 / warp8t code), taken at the canvas set-up (cv_c236_alloc: main.c
           safe_try_activate after the activation, the frame-120 thread; again from the io thread after the canvas pool
           came back from a hibernation), never on the submit path: the netpool block (main.c canvas_np_c236, right
           after the five canvas groups) when the pool layout has one, else FlexibleMemory (alloc_flex_gpu). Given back
           in canvas_forget_pool / canvas_close (cv_c236_release). Never the global work pointer, which is the net's
           pool scratch in canvas mode.
     clear: on every tier entry (the first tier frame after another route, a cold frame) the GPU zeroes the 2.36 field
           history in the work (V3 + the anchor history, V2, F A / F B, misc): me1 reads F prev as temporal predictors
           and fgs8 the anchor history before phase8 could drop a stale F. CP DMA fill, then L2 write-back + invalidate.
     P:    the canvas history = B of the previous canvas frame (retain_b is the last pass of every canvas order, also of
           this one), 1920 pitch, linear (tile 8), its own T#. A cold canvas frame (seq gap, new handle / format, the
           governor's cold request) has no valid history: P = B there.
     repeat (flags bit 1, phase8 t = 0: the mid is P): the first frame of the tier after any other route, a cold
           frame, and a period > 66.7 ms (the classic repeat guard).
     pyramid warm (FG8_FLAG_PYR_WARM, parity alternating): the previous canvas frame was this tier and seq is
           contiguous (its C is this P).
     t: phase8's own (adaptive with the 'phase' option, else 0.5); the canvas has no PLL t.
     governor: measured like every tier (cv_gov_sample, route 0 = the frames without game vectors). On that route the
           tier IS the top tier: cv_gov_cheaper steps from it to the own-flow CHEAP tier (LITE / FULL never run there),
           CHEAP to OFF only where OFF is a tier (60 fps, cv_gov_cheaper); cv_gov_dearer probes CHEAP back up to it.
     motion: gv_mvfg_note_motion is fed from the 2.36 frame statistics phase8 copies to the slot (dominant motion of
           gm8, foreground blocks of fgs8), as the own flow feeds it from cut_pause's luminance distance.
   c236fix (trp, E:/ngfg/port/scan/C236FIX_REPORT.md): the static arbiter of the 2.36 merge is replaced IN THE TIER ONLY by
     endpoint transport conservation x a layer prior. tr8 (between mf8 and the wait, 120 x 68 groups: one 64-lane group
     per 16-px F block, one lane per point of its 2-px lattice, the 4 sub-block sums in LDS) writes W16 (120x68 float, CV_C236_W16 in the work, V# +0x160 of the 2.36 table); warp8t (warp8 with
     ws = max(W16 * sat((0.264 - es) / 0.12), w_hud) instead of its es < 0.006 test and w_fgk veto) builds the mid. Both
     shaders are copied into the tier's work at the set-up (CV_C236_TR8_AT, CV_C236_W8T_AT; g_gpu has no room left), so
     the classic path, its shaders and build_dcb_flow8 are untouched. Live toggle /data/bb_probe/c236tr, re-read by the
     io thread every 2 s (cv_c236_tr_io): absent / anything else = trp + extsel (phase 5, below); "trp" = trp only
     (ff88c46); "0" / "off" as the first word = the old 2.36
     warp8 of g_gpu, no tr8. The stamp layout is the same either way (tr8's stamp is empty when off).
   c236fix phase 5 (EXTSEL, HOLES236; model E:/ngfg/port/scan/c236fix/extsel_gpu.py): before tr8, ext8 (120 x 68 groups,
     a lane per point like tr8) checks per 8x8 sub-block that the layer its vector claims can be at the mid pixel (where
     the layer's colour continues to B(x - v), A(x) = B(x - v); likewise A(x + v)); a layer that is behind takes the best
     candidate (0, 4 V2, 24 F8 sub-blocks around) as the block's 8x8 split vector, staged in FT (free after mf8), and xc8
     (128 x 1) copies the changed blocks into F cur, so tr8, warp8t and the next frame's search see the repaired field.
   c236fix phase 6 (c236tr "own", a live mode, not the default): + the own-flow stationarity map (canvas hud pass
     emit.py:707-741, HOLES236 xpp): pm8 (60 x 34 groups of 8x8 quarter cells, after xc8) marks a 4x4 cell protected
     when it is a luma edge, static now and static in the previous pair, dilated 3x3; warp8t then takes the static
     average there. Its state is one byte per cell in the work (CV_C236_PM): bit p = 'static now' of the pair of
     pyramid parity p, bit 2 = the map. 'Static in the previous pair' is valid only when that pair was an own-mode tier
     frame with the previous seq (table +0x190 bit 0); a tier entry, another mode or a gap starts without it.
   ORDGPU A1' + A2 (c236tr "ordA", a live mode for measuring the cost; the output is the default's, trp + extsel): the
     ORDSEL endpoint fields and order map of the port target d5gc (E:/ngfg/port/scan/newsearch/D5SA_SPEC.md sections 1-3,
     model 'gcza'): el3 (30 x 17 groups per image) writes the L3 colour images (8x8 box means, 16_16_16_16 UNORM, pitch
     256) into two slots of the work: B into slot r, A into slot r ^ 1 (r = the pyramid parity); when the previous pair
     ran ordA on seq - 1 its B is this A, so only B is built; el3's B groups also zero the event bins. ep8 (15 x 68
     groups: 8 x 2 cells x 4 points, the A grid then the B grid) runs twice with the round in COMPUTE_USER_DATA_2: seeds
     (0, camera, 4 V2, prev fB) -> F0, +-1 px refinement -> F1 (fA, fB, their costs; fB is the next pair's prev fB, used
     only with table +0x2C0 bit 0). ok8 (a thread per cell) marks fw-bw consistency, texture and 'ok'; ev8 finds the
     neighbour-layer occlusion events of the inconsistent textured cells and adds them, at 3 points along the back
     layer's path, into per-block bins (integer atomics); om8 box-sums the bins over 5x5 blocks into the order map
     (front / back vector, valid).
   ORDGPU A3a: ORDSEL's trigger (D5SA_SPEC section 4, d5gc in the GPU form port/scan/ordgpu/ordselg.py): el3 also writes
     the L2 images (2_10_10_10 UNORM, pitch 512, two slots like L3); ct8 (60 x 34 groups of 4x4 cells) the cell contrast,
     tg8 (one group per F block) per 8 px cell the extent violation of F8 (ext8's taps), its back-layer order, its 'q2'
     mid cost and the ambiguity -> WHY / C8 / E8 in the A3 state.
   ORDGPU cost fix (console 59599f6, static screen: 'ordA' 1.95 ms): el3 reads coalesced (a lane per L2 texel, L3 from
     LDS), the trigger is tgc (a lane per cell: c8, and the order / ambiguity terms only on textured cells) + tge (the
     extent of F8 only on F blocks with a vector >= 4 px) + dl8 (the dilations once per cell into WHY bits 4 / 5), ct8
     keeps its window in packed LDS (3.6 KB), om8 stops on blocks without events, gd8 also runs the winner's extent
     (the pass wx8 is gone), rs8 groups without an active cell skip their round.
   ORDGPU A3b: the re-search and the acceptance (sections 5, 6): rs8 (30 x 68 groups of 8 x 2 cells x 4 q2 points, round
     in COMPUTE_USER_DATA_2) seeds the triggered cells (dil_ev) -> S0, then refines the ones whose seed winner is another
     layer than F8 -> FMP[r]; wx8 refuses a winner that fails its own extent test; gd8 (a thread per cell) applies
     verify_vis, the high-pass support, the gain test (full 6x6 window on moved cells) and keep_front -> fM in FMP[r],
     the next pair's fM_prev (+0x2C0 bit 2). In "ordA" nothing reads fM; the time is in the 'ordA' column.
   ORDGPU A3c, c236tr "ord" (mode 5): ORDSEL d5gc stage A ('gcza') INSTEAD of EXTSEL: no ext8 / xc8 (and no pm8); after
     mf8 the ordA passes and pk8 (a thread per F block: 'edit 4' packing of the blocks with a changed quadrant, the old
     split's role kept) write the repaired field into F cur, which tr8, phase8 / warp8t and the next pair's me1 read
     (trp on, as in the model's variant). Nothing is packed on a fade frame (misc dword 7). "ordA" stays the debug mode
     (the same passes without pk8, the default's output).
   Leaving the tier: to game vectors / c2 one real B (t[60] = t[61] = 1) as before; to the own flow (the governor's CHEAP,
   a shadow check of unconfirmed vectors or egomo) warm: the history is B of the last 2.36 frame, the net's encode of A
   and zero_evidence4 are refreshed in place (cv_own_enc_stale / cv_own_zev_stale -> t[62]), so the shadow judges. */
#include "egomo.h"   /* ego_fx_fy_from_hfov (ZCAM) */
#define CV_C236_FILE "/data/bb_probe/c236tier"
#define CV_C236_WORK_BYTES 0x583000u
#define CV_C236_W16 W8_END       /* 120x68 float: tr8's arbiter map, read by warp8t (32,640 bytes) */
#define CV_C236_TR8_AT 0x194000u /* tr8 code (256-byte aligned, after W16) */
#define CV_C236_W8T_AT (CV_C236_TR8_AT + ((TR8_NWORDS * 4u + 0xFFu) & ~0xFFu))   /* warp8t code */
#define CV_C236_EXT8_AT (CV_C236_W8T_AT + ((WARP8T_NWORDS * 4u + 0xFFu) & ~0xFFu))  /* ext8 code (phase 5) */
#define CV_C236_XC8_AT (CV_C236_EXT8_AT + ((EXT8_NWORDS * 4u + 0xFFu) & ~0xFFu))    /* xc8 code */
#define CV_C236_PM8_AT (CV_C236_XC8_AT + ((XC8_NWORDS * 4u + 0xFFu) & ~0xFFu))      /* pm8 code (phase 6) */
#define CV_C236_PM 0x19C000u     /* 480 x 270 bytes: pm8's per-cell state (phase 6) */
#define CV_C236_EL3_AT 0x1BC000u                                                      /* ORDGPU code, after the map */
#define CV_C236_EP8_AT (CV_C236_EL3_AT + ((EL3_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_OK8_AT (CV_C236_EP8_AT + ((EP8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_EV8_AT (CV_C236_OK8_AT + ((OK8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_OM8_AT (CV_C236_EV8_AT + ((EV8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_CT8_AT (CV_C236_OM8_AT + ((OM8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_TGC_AT (CV_C236_CT8_AT + ((CT8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_TGE_AT (CV_C236_TGC_AT + ((TGC_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_DL8_AT (CV_C236_TGE_AT + ((TGE_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_RS8_AT (CV_C236_DL8_AT + ((DL8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_GD8_AT (CV_C236_RS8_AT + ((RS8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_PK8_AT (CV_C236_GD8_AT + ((GD8_NWORDS * 4u + 0xFFu) & ~0xFFu))
/* ZCAM (static-world check of the renderer, off by default): zs8 (camera-fit samples from F + depth), a copy of
   egomo_solve (the pose), zm8 (pose -> pixel model) after pk8; its data in the A3 region, which only the ORDSEL modes
   ("ord" / "ordA") write: ZCAM never runs in those modes */
#define CV_C236_ZS8_AT (CV_C236_PK8_AT + ((PK8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_ESV_AT (CV_C236_ZS8_AT + ((ZS8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_ZM8_AT (CV_C236_ESV_AT + ((EGOMO_SOLVE_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_W8Z_AT (CV_C236_ZM8_AT + ((ZM8_NWORDS * 4u + 0xFFu) & ~0xFFu))    /* warp8z = warp8t + zc8's bits */
#define CV_C236_ZC8_AT (CV_C236_PM8_AT + ((PM8_NWORDS * 4u + 0xFFu) & ~0xFFu))    /* zc8, in the gap before pm8's map */
#define CV_C236_ZG8_AT (CV_C236_ZC8_AT + ((ZC8_NWORDS * 4u + 0xFFu) & ~0xFFu))    /* zg8: zc8's tile gate */
#define CV_C236_ZD8_AT (CV_C236_W8Z_AT + ((WARP8Z_NWORDS * 4u + 0xFFu) & ~0xFFu)) /* zd8: min / max depth mips for zg8 */
#define CV_C236_ZCW_BYTES 0xBA000u /* + zg8 gate bytes 0x81000, open-tile count 0x88F00, zd8 mips 0x89000 / 0x99000, zc8 tile list 0x9A000 */               /* V#ZCW from ZCM: the model at 0, warp8z's stat bits at 0x1000 + 8 g,
                                                    its cut | hud | marker bits at 0x41000 + 8 g (g = 240 gy + gx) */
#define CV_C236_ZSAMP CV_C236_A3                 /* 3600 x {u, v, rho, w} (egomo's sample grid, 57,600 bytes) */
#define CV_C236_ZPOSE (CV_C236_A3 + 0x10000u)    /* ego_pose_t + egomo_solve's scratch (0x2800 bytes) */
#define CV_C236_ZCM (CV_C236_A3 + 0x13000u)      /* zm8's model: 16 floats {H[9], t[3], rs, inl, ok, 0} */
#define CV_C236_ZC_FILE "/data/bb_probe/zcam"
/* TBLEND, live /data/bb_probe/tblend "<mode> [px]": 1 = a frame after a pair whose field disagrees with the field
   before it by more than px (median |F - F prev| over the 120 x 68 blocks, full-res px; default 17) is the 50/50
   blend of the two frames (warp8t flags bit 3) instead of the warp; 2 = every frame (reference); 0 / no file = off */
#define CV_C236_TB_FILE "/data/bb_probe/tblend"
#define CV_C236_EP 0x1D0000u     /* ORDGPU: F(g, b) 120x68 float2 at (2g + b) x 65280, C(g, b) float at 261120 + ... */
#define CV_C236_EP_BYTES 391680u
#define CV_C236_ORD 0x230000u    /* bins 10 x 8160 i32 at 0, cell bytes 2 x 8160 at 0x50000, order map float4 at 0x54000,
                                    valid bytes at 0x74000 */
#define CV_C236_ORD_BYTES 0x76000u
#define CV_C236_L3 0x2A6000u     /* two slots of 240 x 135 texels, 16_16_16_16 UNORM, pitch 256 (el3 -> ep8 / ok8 / ev8) */
#define CV_C236_L3_SLOT 0x43800u
#define CV_C236_L2 0x32D000u     /* two slots of 480 x 270 texels, 2_10_10_10 UNORM, pitch 512 (el3 -> tg8 / rs8: 'q2' cost) */
#define CV_C236_L2_SLOT 0x87000u
#define CV_C236_A3 0x43B000u     /* WHY u8 240x136 at 0, C8 / E8 / CTEX / CB float at 0x8000 / 0x28000 / 0x48000 / 0x68000,
                                    FMP[2] float2 at 0x88000 + p x 0x40000 (fM of the pair of parity p), S0 float2 at 0x108000 */
#define CV_C236_A3_BYTES 0x148000u
#define CV_C236_TR_FILE "/data/bb_probe/c236tr"
#define CV_C236_N 15u        /* stamps after: pyr8 me3 me2 gm8 fgs8 me1 mf8 ext8+xc8 pm8 ordA (el3 ep8 ok8 ev8 om8) tr8 phase8 warp8 rcas8 retain_b [+ depth_near] */
#define CV_C236_WAIT 11u     /* WaitFlipDone(mid) before the 12th (phase8) */
#define CV_C236_LOG_US 20000000ull
#define CV_C236_CLEAR_AT W8_V3                  /* the field history cleared on a tier entry: V3 + anchors, V2, F A/B, misc */
#define CV_C236_CLEAR_BYTES (W8_S2 - W8_V3)
#define CV_C236_MOVE_FG 8u   /* foreground L2 blocks (of 60x34) that count as motion for gv_mvfg_note_motion (GUESS) */
#define CV_C236_KEEP_MAX 8u  /* a shadow-check excursion of at most this many frames keeps the 2.36 pyramid current */
_Static_assert(W8_END <= CV_C236_WORK_BYTES, "2.36 work layout fits its block");
_Static_assert(CV_C236_W16 + 120u * 68u * 4u <= CV_C236_TR8_AT && !(CV_C236_TR8_AT & 0xFFu), "W16 before the tier code");
_Static_assert(CV_C236_ZG8_AT + ZG8_NWORDS * 4u <= CV_C236_PM, "tr8 + warp8t + ext8 + xc8 + pm8 + zc8 before the map");
_Static_assert(CV_C236_PM + 480u * 270u <= CV_C236_WORK_BYTES, "pm8's map fits the tier's work");
_Static_assert(CV_C236_PM + 480u * 270u <= CV_C236_EL3_AT, "ORDGPU code after pm8's map");
_Static_assert(CV_C236_ZD8_AT + ZD8_NWORDS * 4u <= CV_C236_EP, "el3 ep8 ok8 ev8 om8 ct8 tgc tge dl8 rs8 gd8 pk8 zs8 solve zm8 code before the fields");
_Static_assert(3600u * 16u <= 0x10000u && 0x13000u + CV_C236_ZCW_BYTES <= CV_C236_A3_BYTES &&
               0x41000u + 240u * 135u * 8u <= CV_C236_ZCW_BYTES, "ZCAM data inside the A3 region");
_Static_assert(CV_C236_L3 + 2u * CV_C236_L3_SLOT <= CV_C236_L2 && CV_C236_L2_SLOT == 512u * 270u * 4u, "L2 slots after L3");
_Static_assert(CV_C236_L2 + 2u * CV_C236_L2_SLOT <= CV_C236_A3 && CV_C236_A3 + CV_C236_A3_BYTES <= CV_C236_WORK_BYTES, "A3 state");
_Static_assert(0x108000u + 0x40000u <= CV_C236_A3_BYTES && 240u * 136u * 8u <= 0x40000u, "A3 layout: FMP[2], S0");
/* R11: the A3 map (offsets in A3, end exclusive, the c236tr modes that write it; ZCAM = /data/bb_probe/zcam on, which
   never runs in ord / ordA). Users of the same mode set must not overlap: checked pairwise by tools/tests/test_camprod.py
   from this table; the asserts below cover the ends. CAMVEC is not in A3 any more (gv_camvec_block, review 2).
   X(name, start, end, modes): modes bit 0 = trp 0..3 (ZCAM frames), bit 1 = trp 4 / 5 (ORDSEL) */
#define CV_C236_A3_MAP(X) \
    X(WHY,   0x00000u, 0x08000u, 2u) \
    X(C8,    0x08000u, 0x28000u, 2u) \
    X(E8,    0x28000u, 0x48000u, 2u) \
    X(CTEX,  0x48000u, 0x68000u, 2u) \
    X(CB,    0x68000u, 0x88000u, 2u) \
    X(FMP0,  0x88000u, 0xC8000u, 2u) \
    X(FMP1,  0xC8000u, 0x108000u, 2u) \
    X(S0,    0x108000u, 0x148000u, 2u) \
    X(ZSAMP, 0x00000u, 0x0E100u, 1u) \
    X(ZPOSE, 0x10000u, 0x12800u, 1u) \
    X(ZCW,   0x13000u, 0x13000u + CV_C236_ZCW_BYTES, 1u)
#define CV_C236_A3_END(n, s, e, m) _Static_assert((s) < (e) && (e) <= CV_C236_A3_BYTES, "A3 user " #n " inside A3");
CV_C236_A3_MAP(CV_C236_A3_END)
_Static_assert(3600u * 16u <= 0x0E100u && 240u * 136u <= 0x8000u && 0x41000u + 240u * 135u * 8u <= CV_C236_ZCW_BYTES,
               "A3 map: ZSAMP / WHY / ZCAM stat bits sizes");
_Static_assert(CV_C236_EP_BYTES == 4u * 120u * 68u * 8u + 4u * 120u * 68u * 4u, "F0 F1 of both grids + their costs");
_Static_assert(CV_C236_EP + CV_C236_EP_BYTES <= CV_C236_ORD && CV_C236_ORD + CV_C236_ORD_BYTES <= CV_C236_L3, "fields, events");
_Static_assert(10u * 8160u * 4u <= 0x50000u && 0x50000u + 2u * 8160u <= 0x54000u && 0x54000u + 8160u * 16u <= 0x74000u &&
               0x74000u + 8160u <= CV_C236_ORD_BYTES, "bins, cell bytes, order map, valid bytes");
_Static_assert(CV_C236_L3_SLOT == 256u * 135u * 8u && !(CV_C236_L3 & 0xFFu), "L3 slot: pitch 256, 8 bytes per texel");

_Static_assert(W8_V3 < W8_V2 && W8_V2 < W8_FA && W8_FA < W8_FB && W8_FB < W8_MISC && W8_MISC < W8_S2, "2.36 field history is one range");
_Static_assert(CV_C236_N < CV_COUNT, "2.36 stamps fit the canvas stamp page (the wait stamp is CV_COUNT + 1)");

static int g_cv_c236;          /* 0 off, 1 on, memory at the canvas set-up, 2 on with its work, 3 on, the work given back
                                  with the canvas pool (the io thread takes it again) */
static uint8_t *cv_c236_work;  /* the tier's own 2.36 work memory */
static uint32_t cv_c236_flex;  /* 1: cv_c236_work is FlexibleMemory of its own (given back), 0: the netpool block */
static uint64_t cv_c236_pool;  /* main.c canvas_np_c236: the netpool block for the work (0: none) */
static uint32_t cv_c236_prev, cv_c236_pseq, cv_c236_par, cv_c236_zpass = 0xFFFFFFFFu;
static uint32_t cv_pend_c236;  /* the pending canvas frame: 0 another route, 1 a 2.36 frame, 2 a 2.36 repeat frame */
/* C236T2 excursions (console 20:24:43: an unconfirmed egomo check, 4 shadow frames every 32, cost a repeat and a cleared
   field on every return, a hitch about once a second): a shadow-check frame while the governor is on the tier is an
   excursion. pyr8 alone (0.17 ms) runs on it into the 2.36 table, so the 2.36 pyramid stays the one of the frame
   before; the field history (F, anchors, misc) is kept. The return is a warm 2.36 frame: no repeat, no clear. Only a
   real gap clears and repeats: a cold / seq gap, more than CV_C236_KEEP_MAX excursion frames in a row, any other route
   (game vectors, c2, the governor's CHEAP or OFF). cv_c236_keep: excursion frames in a row; cv_pend_c236x: the pending
   frame is a shadow check on the tier's ladder (not a sample of the governor: not the tier's cost). */
static uint32_t cv_c236_keep, cv_pend_c236x, cv_c236_exc_n;
static uint64_t cv_c236_ticks[CV_C236_N], cv_c236_fence, cv_c236_dcb, cv_c236_win, cv_c236_log_t;
static uint32_t cv_c236_n, cv_c236_rep_n, cv_c236_on_n, cv_c236_off_n, cv_c236_clears, cv_c236_moving_n;

/* c236fix: 5 = ord (ORDSEL d5gc stage A instead of EXTSEL: the ordA passes + pk8, then trp), 4 = ordA (trp + extsel + the ORDSEL endpoint fields, output unchanged), 3 = own (trp + extsel + pm8's
   stationarity map), 2 = trp + extsel (ext8 + xc8 + tr8 + warp8t, the default), 1 = trp (tr8 + warp8t), 0 = the old
   2.36 warp8; written by the io thread (cv_c236_tr_io), read per frame */
static volatile uint32_t cv_c236_tr = 2u;
static uint32_t cv_c236_pm_seq;   /* seq + 1 of the last frame that ran pm8 (0: none) */
static uint32_t cv_c236_ep_seq;   /* ORDGPU: seq + 1 of the last frame that ran el3 + ep8 (0: none) */
/* ORDGPU cost probe: 14 bottom-of-pipe stamps after the ORDSEL passes (stamp indices CV_C236_DST..+12, unused by the
   tier's own CV_C236_N stamps) -> the 'C236 ord ms' line per pass; cv_c236_ordp: the pending frame wrote them */
#define CV_C236_DST 100u
#define CV_C236_DN 14u
_Static_assert(CV_C236_DST > CV_C236_N + 1u && CV_C236_DST + CV_C236_DN < CV_COUNT, "ORDSEL debug stamps inside the stamp page");
static uint32_t cv_c236_ordp, cv_c236_ord_n;
static uint64_t cv_c236_ord_ticks[CV_C236_DN];
/* ZCAM: /data/bb_probe/zcam "<mode> [hfov deg]": 0 / no file = off, 1 = the camera fit only (zs8 + egomo_solve + zm8,
   output unchanged, the pose in the log), 2 = fit + zc8 (when the build has it). Written by the io thread. Debug
   stamps CV_C236_ZST.. (before zs8, after zs8, after the solve, after zm8, before zc8, after zc8). */
#define CV_C236_ZST 114u
#define CV_C236_ZN 7u
_Static_assert(CV_C236_ZST >= CV_C236_DST + CV_C236_DN && CV_C236_ZST + CV_C236_ZN <= CV_COUNT, "ZCAM debug stamps inside the stamp page");
typedef struct { uint32_t *et; uint64_t za, zb; uint32_t mode, depth; } cv_c236_zc_t;   /* depth: 1 B only, 2 A and B */
static volatile uint32_t cv_c236_zc, cv_c236_zc_fx = 0x3FA69C53u, cv_c236_zc_fy = 0x401447C0u;   /* hfov 75 deg */
static uint32_t cv_c236_zc_logged = 0xFFFFFFFFu, cv_c236_zc_seq, cv_c236_zcp, cv_c236_zc_n, cv_c236_zc_okn, cv_c236_zc_hf = 750u;
static uint64_t cv_c236_zc_ticks[CV_C236_ZN];
static float cv_c236_zc_inl;
static uint64_t cv_c236_zc_tsum;      /* zg8's open tiles: sum, max, frames over zc8's cap of 2048 (rule silent) */
static uint32_t cv_c236_zc_tmax, cv_c236_zc_tcap;
static volatile uint32_t cv_c236_tb, cv_c236_tb_thr = 17u;
static uint32_t cv_c236_tb_logged = 0xFFFFFFFFu, cv_c236_tb_on, cv_c236_tb_n, cv_c236_tb_blend, cv_c236_tb_max, cv_c236_tb_sent;
static uint64_t cv_c236_tb_fc, cv_c236_tb_fp, cv_c236_tb_sum;   /* the last tier frame's F cur / F prev (0: no valid pair) */
static uint32_t cv_c236_zc_okprev;
#if CV_CAMCAP
/* CAMVEC (CAMCAP round 7, dev): /data/bb_probe/camvec (re-read by the io thread every 2 s): 0 / absent = off, 1 = me3c
   phase-A camera centre + me1c slot 9, 2 = me1c only, 3 = me3c only. Only with camcap, a game depth T# this frame, trp
   1..3 (the A3 tail it uses is ORDSEL's) and a valid pair from the follow at this build (gv_camvec_pair); else the frame
   is today's. Layout: CAM1 / CAM3 / code in the A3 tail after ZCAM (A3 + 0xD0000); the cv8 table (0x90 B) and the
   statistics (32 B) in the CANVAS page at 0xF00 / 0xFA0 (free: the egomo / ZCAM table ends at 0xF00, the stamps start
   at 0x1000); me3c / me1c read +0x2A0 V#CAM3, +0x2B0 V#CAM1, +0x2D0 V#CAMST of the 2.36 table: ORDSEL's slots, which
   nothing writes or reads in trp 1..3. R7b: round 7 had them at +0x300.. = g_gpu slot + 0xE00.., where main.c copies the
   flip tail (main.c:7215) after the build: the V#s, the cv8 table and the counters were overwritten by PM4 words. */
#define CV_C236_CVT_OFF 0xF00u   /* in the canvas page */
#define CV_C236_CVS_OFF 0xFA0u
/* R11 (review 2): CAMVEC's data and code in gv_camvec_block() (camcap.h, DirectMemory mapped at plugin load, never part of
   the tier's work): round 7-10 had them at A3 + 0xD0000, inside ORDSEL's FMP[1], which gd8 / rs8 rewrite in ord / ordA */
#define CV_C236_CVB_CAM1 0x0u                       /* 120 x 68 float2 = 65,280 B */
#define CV_C236_CVB_CAM3 0x10000u                   /* 30 x 17 float2 = 4,080 B */
#define CV_C236_CVB_CV8 0x11000u
#define CV_C236_CVB_ME3C (CV_C236_CVB_CV8 + ((CV8_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_CVB_ME1C (CV_C236_CVB_ME3C + ((ME3C_NWORDS * 4u + 0xFFu) & ~0xFFu))
#define CV_C236_CVB_ME3R (CV_C236_CVB_ME1C + ((ME1C_NWORDS * 4u + 0xFFu) & ~0xFFu))   /* R8: me3c + RULE RW */
#define CV_C236_CV_FILE "/data/bb_probe/camvec"
_Static_assert(120u * 68u * 8u <= CV_C236_CVB_CAM3 && CV_C236_CVB_CAM3 + 30u * 17u * 8u <= CV_C236_CVB_CV8, "CAM1 / CAM3 sizes");
_Static_assert(CV_C236_CVB_ME3R + ME3R_NWORDS * 4u <= GV_CAMVEC_BLOCK_BYTES, "CAMVEC code inside its block");
static uint8_t *cv_c236_cvb;                     /* gv_camvec_block(): CAM1 / CAM3 / code (NULL: camvec off) */
static volatile uint32_t cv_c236_cvm;
static uint32_t cv_c236_cvm_logged = 0xFFFFFFFFu, cv_c236_cv_code, cv_c236_cv_pend, cv_c236_cv_zrev;
static const uint32_t *cv_c236_cv_zt;            /* the canvas table's game-depth T# of this build, NULL: none */
static uint32_t cv_c236_cv_tier, cv_c236_cv_pairs, cv_c236_cv_fb, cv_c236_cv_me3f, cv_c236_cv_me1f;
static uint64_t cv_c236_cv_st[7];                /* the 7 statistics dwords (me3c / me3r / me1c headers) */
static uint8_t *cv_c236_cv_page;                 /* the canvas page of this build (canvas_live.h, CV_CAMCAP) */
static uint32_t cv_c236_cvv_seq, cv_c236_cvv_gen, cv_c236_cv_vpairs;   /* R10: cv8 ran for the CAMPROD vote */
static uint32_t cv_c236_cr_seq;                     /* camraw (dev): the emitted frame and the CPU addresses of its */
static uint64_t cv_c236_cr_l2, cv_c236_cr_fc, cv_c236_cr_zb;   /* L2 luma of B, F cur, depth_near of B */
static uint64_t cv_c236_cr_l2p;                     /* R11b: L2 luma of A (pyr8's V#L2prev, +0xB0) */
#endif   /* the last harvested frame had a camera model: only then the next frame pays for the rule */
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
/* dev builds: the samples + model of the frame logged every 20 s, copied on the submit path and written by the io
   thread to /data/bb_probe/zcam_dump_<k>.bin (k = 0..15, cycling) for the PC stand */
static uint8_t cv_c236_zc_dump[3600u * 16u + 64u];
static volatile uint32_t cv_c236_zc_dump_n, cv_c236_zc_dump_w;
#endif
static uint32_t cv_c236_tr_logged = 0xFFFFFFFFu;
static uint64_t cv_c236_tr_t;

static int cv_c236_tok(char c) { return (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '*'; }
static int cv_c236_word(const char *s, uint32_t n, const char *w)
{
    uint32_t i = 0;
    for (; i < n && w[i]; i++) if ((s[i] | 0x20) != w[i]) return 0;
    return i == n && !w[i];
}
/* the override file's text (NULL: no file) -> is the tier on for this title */
static int __attribute__((unused)) cv_c236_on(const char *text, const char *title)
{
    if (!text) return 1;
    int first = 1, list = 0;
    for (const char *s = text; *s;) {
        while (*s && !cv_c236_tok(*s)) s++;
        const char *e = s;
        while (*e && cv_c236_tok(*e)) e++;
        uint32_t n = (uint32_t)(e - s);
        if (!n) break;
        if (first && ((n == 1u && s[0] == '0') || cv_c236_word(s, n, "off"))) return 0;
        first = 0;
        if ((n == 1u && (s[0] == '1' || s[0] == '*')) || cv_c236_word(s, n, "all") || cv_c236_word(s, n, "on")) return 1;
        if (n == 9u && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A') {
            list = 1;
            if (cv_title_token(s, n, title)) return 1;
        }
        s = e;
    }
    return !list;   /* a list without this title: off; an empty file or other words: the default */
}

/* /data/bb_probe/c236tr's text (NULL: no file) -> the mode: first word "0" / "off" = 0 (old 2.36), "trp" = 1 (trp only),
   "own" = 3 (trp + extsel + the own-flow stationarity map), "ord" = 5 (ORDSEL instead of EXTSEL), "ordA" = 4 (trp + extsel + the ORDSEL passes,
   output unchanged), anything else / no file = 2 (trp + extsel) */
static int __attribute__((unused)) cv_c236_tr_on(const char *text)
{
    if (!text) return 2;
    const char *s = text;
    while (*s && !cv_c236_tok(*s)) s++;
    const char *e = s;
    while (*e && cv_c236_tok(*e)) e++;
    uint32_t n = (uint32_t)(e - s);
    if ((n == 1u && s[0] == '0') || cv_c236_word(s, n, "off")) return 0;
    if (cv_c236_word(s, n, "own")) return 3;
    if (cv_c236_word(s, n, "orda")) return 4;
    if (cv_c236_word(s, n, "ord")) return 5;
    return cv_c236_word(s, n, "trp") ? 1 : 2;
}

/* io thread, every 2 s (no restart needed): the live A/B toggle of the arbiter, one line per change */
static void __attribute__((unused)) cv_c236_tr_io(void)
{
    uint64_t now = sceKernelGetProcessTime();
    if (cv_c236_tr_t && now - cv_c236_tr_t < 2000000u) return;
    cv_c236_tr_t = now;
    char w[16] = {0};
    int file = 0;
    FILE *f = fopen(CV_C236_TR_FILE, "r");
    if (f) {
        file = 1;
        if (!fgets(w, sizeof(w), f)) w[0] = 0;
        fclose(f);
    }
    uint32_t on = (uint32_t)cv_c236_tr_on(file ? w : NULL);
    __atomic_store_n(&cv_c236_tr, on, __ATOMIC_RELEASE);
    if (on != cv_c236_tr_logged) {
        lg("C236: arbiter %s (%s): %s\n", on == 5u ? "ord (ORDSEL d5gc stage A instead of EXTSEL, trp)" :
           on == 4u ? "ordA (trp+extsel + ORDSEL endpoint fields, output unchanged)" :
           on == 3u ? "own (trp+extsel+stationarity)" : on == 2u ? "trp+extsel" : on ? "trp" : "off",
           file ? "from " CV_C236_TR_FILE : "default, no " CV_C236_TR_FILE,
           on == 5u ? "el3 + ep8 x 2 + ok8 + ev8 + om8 + ct8 + tgc + tge + dl8 + rs8 x 2 + gd8 + pk8 (the repaired F; the 'ordA' column) + "
                      "tr8 + warp8t, no ext8 / xc8" :
           on == 4u ? "ext8 + xc8 + el3 + ep8 x 2 + ok8 + ev8 + om8 + ct8 + tgc + tge + dl8 + rs8 x 2 + gd8 (fields, order map, trigger, fM: the 'ordA' column; nothing "
                      "reads them yet) + tr8 + warp8t" :
           on == 3u ? "ext8 + xc8 + pm8 (own-flow stationarity map) + tr8 + warp8t" :
           on == 2u ? "ext8 + xc8 (layer order re-selection) + tr8 + warp8t" :
           on ? "tr8 + warp8t (endpoint transport x layer prior)" : "the old 2.36 warp8 (es < 0.006, w_fgk veto)");
        cv_c236_tr_logged = on;
    }
    /* TBLEND */
    {
        char b[24] = {0};
        FILE *g = fopen(CV_C236_TB_FILE, "r");
        if (g) { if (!fgets(b, sizeof(b), g)) b[0] = 0; fclose(g); }
        const char *q = b;
        while (*q == ' ' || *q == '\t') q++;
        uint32_t m = *q == '1' ? 1u : *q == '2' ? 2u : 0u, th = 0u;
        if (*q) q++;
        while (*q == ' ' || *q == '\t') q++;
        for (; *q >= '0' && *q <= '9'; q++) th = th * 10u + (uint32_t)(*q - '0');
        if (th < 2u || th > 200u) th = 17u;
        __atomic_store_n(&cv_c236_tb_thr, th, __ATOMIC_RELEASE);
        __atomic_store_n(&cv_c236_tb, m, __ATOMIC_RELEASE);
        if (m != cv_c236_tb_logged) {
            lg("C236: tblend %s (" CV_C236_TB_FILE "), threshold %u px\n", m == 2u ? "every frame" : m ? "after an unmatchable pair" : "off", th);
            cv_c236_tb_logged = m;
        }
    }
#if CV_CAMCAP
    {   /* CAMVEC. CAMPUB: the file is read only once the camera path runs (a title that never takes it: no read, no line) */
        uint32_t m = 0u;
        if (gv_camvec_allowed()) {   /* camcap, or CAMPROD (R9: normal path, trusted follow; CAMPUB: chosen at run time) */
            char b[16] = {0};
            FILE *g = fopen(CV_C236_CV_FILE, "r");
            int have = g != NULL;
            if (g) { if (!fgets(b, sizeof(b), g)) b[0] = 0; fclose(g); }
            const char *q = b;
            while (*q == ' ' || *q == '\t') q++;
            m = *q == '1' ? 1u : *q == '2' ? 2u : *q == '3' ? 3u : *q == '5' ? 5u : 0u;
            if (!m || !have) m = gv_camvec_mode(have ? b : NULL);   /* CAMPUB: no file / a CUSA list = 1, '0' = off */
        }
        __atomic_store_n(&cv_c236_cvm, m, __ATOMIC_RELEASE);
        if (m != cv_c236_cvm_logged && (m || cv_c236_cvm_logged != 0xFFFFFFFFu)) {
            lg("C236: camvec %s (" CV_C236_CV_FILE ")\n", m == 1u ? "me3 centre by the reach rule RW + me1 slot 9" :
               m == 5u ? "unconditional me3 centre (round 7) + me1 slot 9" : m == 2u ? "me1 slot 9 only" :
               m == 3u ? "me3 centre by the reach rule RW only" : "off");
            cv_c236_cvm_logged = m;
        }
    }
#endif
    /* ZCAM */
    char z[24] = {0};
    f = fopen(CV_C236_ZC_FILE, "r");
    if (f) {
        if (!fgets(z, sizeof(z), f)) z[0] = 0;
        fclose(f);
    }
    const char *q = z;
    while (*q == ' ' || *q == '\t') q++;
    uint32_t zm = *q == '1' ? 1u : *q == '2' ? 2u : 0u, hf = 0u, dec = 0u, frac = 0u;
    if (*q) q++;
    while (*q == ' ' || *q == '\t') q++;
    for (; (*q >= '0' && *q <= '9') || (*q == '.' && !dec); q++) {   /* hfov in tenths of a degree */
        if (*q == '.') { dec = 1u; continue; }
        if (!dec) hf = hf * 10u + (uint32_t)(*q - '0');
        else if (!frac) frac = (uint32_t)(*q - '0') + 1u;
    }
    hf = hf * 10u + (frac ? frac - 1u : 0u);
    if (hf < 350u || hf > 1350u) hf = 750u;
    if (hf != cv_c236_zc_hf || cv_c236_zc_logged == 0xFFFFFFFFu) {
        float fx, fy;
        ego_fx_fy_from_hfov((float)hf * 0.1f, &fx, &fy);
        uint32_t bx, by;
        memcpy(&bx, &fx, 4u); memcpy(&by, &fy, 4u);
        __atomic_store_n(&cv_c236_zc_fx, bx, __ATOMIC_RELEASE);
        __atomic_store_n(&cv_c236_zc_fy, by, __ATOMIC_RELEASE);
        cv_c236_zc_hf = hf;
    }
    __atomic_store_n(&cv_c236_zc, zm, __ATOMIC_RELEASE);
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
    {
        uint32_t dn = __atomic_load_n(&cv_c236_zc_dump_n, __ATOMIC_ACQUIRE);
        if (dn != cv_c236_zc_dump_w) {
            char nm[48];
            snprintf(nm, sizeof(nm), "/data/bb_probe/zcam_dump_%u.bin", (unsigned)((dn - 1u) & 15u));
            FILE *d = fopen(nm, "wb");
            if (d) { fwrite(cv_c236_zc_dump, 1, sizeof(cv_c236_zc_dump), d); fclose(d); }
            cv_c236_zc_dump_w = dn;
        }
    }
#endif
    if (zm != cv_c236_zc_logged) {
        lg("C236: zcam %s (%s), hfov %u.%u deg: %s\n", zm == 2u ? "fit + zc8" : zm ? "fit only" : "off",
           z[0] ? "from " CV_C236_ZC_FILE : "default", hf / 10u, hf % 10u,
           zm ? "depth_near before the 2.36 passes, zs8 + egomo_solve + zm8 after the field (needs game depth and the "
                "arbiter trp / trp+extsel / own)" : "no extra pass");
        cv_c236_zc_logged = zm;
    }
}

/* the canvas set-up (not the submit path): the 2.36 work memory, or the tier off for the session with one line.
   Only for a layout that can run it: nothing is taken for the ring, pc-lite or canvas_720. */
#if CV_CAMCAP
/* CAMVEC's shaders into its own block: at the tier's set-up when the camera path already runs (camcap, dev camprod_load),
   else (CAMPUB: the path is chosen at run time, after the set-up) at the first tier frame with a camvec mode - a one-time
   copy of ~10 KB of code, no allocation (the block was mapped when the path was chosen) */
static void cv_c236_cv_init(void)
{
    if (gv_camvec_allowed() && (cv_c236_cvb = (uint8_t *)gv_camvec_block()) != NULL) {   /* R11: its own block */
        memcpy(cv_c236_cvb + CV_C236_CVB_CV8, cv8_code, CV8_NWORDS * 4u);
        memcpy(cv_c236_cvb + CV_C236_CVB_ME3C, me3c_code, ME3C_NWORDS * 4u);
        memcpy(cv_c236_cvb + CV_C236_CVB_ME1C, me1c_code, ME1C_NWORDS * 4u);
        memcpy(cv_c236_cvb + CV_C236_CVB_ME3R, me3r_code, ME3R_NWORDS * 4u);
        CV_SFENCE();
        cv_c236_cv_code = 1u;
    }
}
#endif
static int cv_c236_alloc(const char *when)
{
    int st = __atomic_load_n(&g_cv_c236, __ATOMIC_ACQUIRE);
    if (st == 0 || st == 2) return st == 2;
    if (!((g_cv_lite == 0 || g_cv_lite == 1) && !g_cv_720)) {
        __atomic_store_n(&g_cv_c236, 0, __ATOMIC_RELEASE);
        lg("C236: tier off (%s): the canvas layout %s%s cannot run it (ring, pc-lite or canvas_720): no memory taken, "
           "the own-flow tiers\n", when, canvas_mode_name(), g_cv_720 ? " 720p" : g_cv_lite == 2 ? " ring" : "");
        return 0;
    }
    /* no shader check here: at frame 120 gpu_init copies the 2.36 shaders AFTER this set-up (submit path, same frame;
       console 2026-11-20 20:17): cv_c236_frame_ok checks them on every frame */
    uint8_t *w = NULL;
    uint32_t flex = 0u;
    size_t fa = 0;
    if (cv_c236_pool) {
        w = (uint8_t *)(uintptr_t)cv_c236_pool;   /* not touched on the CPU: the first tier frame clears it on the GPU */
    } else {
        if (((int32_t (*)(size_t *))(void *)sceKernelAvailableFlexibleMemorySize)(&fa) != 0 || fa < CV_C236_WORK_BYTES + (16u << 20)) {
            __atomic_store_n(&g_cv_c236, 0, __ATOMIC_RELEASE);
            lg("C236: tier off (%s): FlexibleMemory free 0x%zx < 0x%x + 16 MB kept for the game\n", when, fa, CV_C236_WORK_BYTES);
            return 0;
        }
        w = (uint8_t *)alloc_flex_gpu(CV_C236_WORK_BYTES, 0x10000u);
        flex = 1u;
    }
    if (!w) {
        __atomic_store_n(&g_cv_c236, 0, __ATOMIC_RELEASE);
        lg("C236: tier off (%s): no FlexibleMemory for the 2.36 work (0x%x bytes)\n", when, CV_C236_WORK_BYTES);
        return 0;
    }
    /* c236fix: the tier-only shaders into the work (after W8_END + W16; the field-history clear never reaches them) */
    memcpy(w + CV_C236_TR8_AT, tr8_code, TR8_NWORDS * 4u);
    memcpy(w + CV_C236_W8T_AT, warp8t_code, WARP8T_NWORDS * 4u);
    memcpy(w + CV_C236_EXT8_AT, ext8_code, EXT8_NWORDS * 4u);
    memcpy(w + CV_C236_XC8_AT, xc8_code, XC8_NWORDS * 4u);
    memcpy(w + CV_C236_PM8_AT, pm8_code, PM8_NWORDS * 4u);
    memcpy(w + CV_C236_EL3_AT, el3_code, EL3_NWORDS * 4u);
    memcpy(w + CV_C236_EP8_AT, ep8_code, EP8_NWORDS * 4u);
    memcpy(w + CV_C236_OK8_AT, ok8_code, OK8_NWORDS * 4u);
    memcpy(w + CV_C236_EV8_AT, ev8_code, EV8_NWORDS * 4u);
    memcpy(w + CV_C236_OM8_AT, om8_code, OM8_NWORDS * 4u);
    memcpy(w + CV_C236_CT8_AT, ct8_code, CT8_NWORDS * 4u);
    memcpy(w + CV_C236_TGC_AT, tgc_code, TGC_NWORDS * 4u);
    memcpy(w + CV_C236_TGE_AT, tge_code, TGE_NWORDS * 4u);
    memcpy(w + CV_C236_DL8_AT, dl8_code, DL8_NWORDS * 4u);
    memcpy(w + CV_C236_RS8_AT, rs8_code, RS8_NWORDS * 4u);
    memcpy(w + CV_C236_GD8_AT, gd8_code, GD8_NWORDS * 4u);
    memcpy(w + CV_C236_PK8_AT, pk8_code, PK8_NWORDS * 4u);
    memcpy(w + CV_C236_ZS8_AT, zs8_code, ZS8_NWORDS * 4u);
    memcpy(w + CV_C236_ESV_AT, egomo_solve_code, EGOMO_SOLVE_NWORDS * 4u);
    memcpy(w + CV_C236_ZM8_AT, zm8_code, ZM8_NWORDS * 4u);
    memcpy(w + CV_C236_W8Z_AT, warp8z_code, WARP8Z_NWORDS * 4u);
    memcpy(w + CV_C236_ZC8_AT, zc8_code, ZC8_NWORDS * 4u);
    memcpy(w + CV_C236_ZG8_AT, zg8_code, ZG8_NWORDS * 4u);
#if CV_CAMCAP
    cv_c236_cv_init();
#endif
    memcpy(w + CV_C236_ZD8_AT, zd8_code, ZD8_NWORDS * 4u);
    cv_c236_zc_seq = 0u;
    cv_c236_pm_seq = 0u;   /* new memory: no previous stationarity map */
    cv_c236_ep_seq = 0u;   /* ... and no previous endpoint fields / L3 image */
    CV_SFENCE();
    cv_c236_work = w;
    cv_c236_flex = flex;
    cv_c236_prev = 0u;
    __atomic_store_n(&g_cv_c236, 2, __ATOMIC_RELEASE);
    lg("C236: tier armed for %s (%s): work %p 0x%x bytes %s, P = the canvas history %010llx (%s), pool %s; frames "
       "without game vectors run the 2.36 passes on the governor's top tier; tr8 + warp8t (trp) in the work at +0x%x / +0x%x\n",
       g_title_id, when, (void *)w,
       CV_C236_WORK_BYTES, flex ? "FlexibleMemory (alloc_flex_gpu, own pointer, not the net's scratch)" : "in the netpool",
       (unsigned long long)cv_addr(CV_HISTORY_OFFSET),
       (g_cv_np & CV_NP_HISTORY) ? "netpool" : g_cv_hist ? "its own DirectMemory block" : g_cv_lite ? "lite pool" : "canvas pool",
       canvas_mode_name(), CV_C236_TR8_AT, (unsigned)CV_C236_W8T_AT);
    return 1;
}

/* canvas_forget_pool / canvas_close: the work goes back with the canvas pool (FlexibleMemory unmapped; the netpool block
   stays the pool's). The tier stays on: the io thread takes the work again once the canvas pool is back. */
static void cv_c236_release(const char *why)
{
    if (!cv_c236_work) return;
    if (cv_c236_flex) {
        void *p = cv_c236_work;
        long ph = -1L;
        size_t sz = CV_C236_WORK_BYTES;
        free_dm_block(&p, &ph, &sz, "2.36 tier work");
    }
    lg("C236: work %p (%s) given back with the canvas pool (%s)\n", (void *)cv_c236_work,
       cv_c236_flex ? "FlexibleMemory, unmapped" : "netpool block, kept for the pool", why);
    cv_c236_work = NULL;
    cv_c236_flex = 0u;
    cv_c236_prev = 0u;
    cv_c236_keep = 0u;
    int exp = 2;
    __atomic_compare_exchange_n(&g_cv_c236, &exp, 3, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
}

/* may this frame run the tier (the caller decided: no vectors / shadow / c2, the governor's top tier) */
static int cv_c236_frame_ok(void)
{
    return __atomic_load_n(&g_cv_c236, __ATOMIC_ACQUIRE) == 2 && cv_c236_work && (g_cv_lite == 0 || g_cv_lite == 1) &&
           !g_cv_720 && g_sh8_ok && g_sh8_off[0] && g_sh8_off[9] && g_sh8_off[5];
}

/* the canvas pass list index of depth_near (CV_COUNT: none) */
static uint32_t cv_c236_depth_pass(void)
{
    if (cv_c236_zpass == 0xFFFFFFFFu) {
        uint32_t i = 0;
        while (i < CV_COUNT && strcmp(cv_pass[i].name, "depth_near") != 0) i++;
        cv_c236_zpass = i;
    }
    return cv_c236_zpass;
}

/* the finished 2.36 frame moved (phase8's copy of the frame statistics in the slot: [1], [2] dominant motion of gm8 in
   L2 px, [3] foreground L2 blocks of fgs8; 0xFFFFFFFF = not written) */
static int cv_c236_moving(uint32_t slot)
{
    const volatile uint32_t *st = (const volatile uint32_t *)(g_gpu + SLOT0 + slot * SLOT_SZ + STATS_OFF);
    if (st[0] == 0xFFFFFFFFu) return 0;
    int mv = st[1] != 0u || st[2] != 0u || st[3] >= CV_C236_MOVE_FG;
    if (mv) cv_c236_moving_n++;
    return mv;
}

/* the 2.36 passes of build_dcb_flow8 into the canvas DCB (stamps ts[k + 1] after pass k, ts[CV_COUNT + 1] after the
   wait, as the canvas order loop). fresh: a tier entry, the field history is cleared first. NULL: WaitFlipDone refused
   (status in *wait_status) */
static uint32_t *cv_c236_emit(uint32_t *p, uint64_t ts, uint64_t B, uint64_t history, uint64_t mid, uint32_t pitch,
                              uint32_t tile, uint32_t dfmt, uint32_t slot, uint32_t seq, int32_t handle,
                              uint32_t mid_index, int cold, int repeat, int fresh, uint32_t *par_out, int32_t *wait_status,
                              const cv_c236_zc_t *zc)
{
    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint32_t *tb = (uint32_t *)(slotb + 0xB00u);   /* the slot's 2.36 table, as build_dcb_flow8 (unused by the canvas) */
    uint64_t tbl = (uint64_t)(uintptr_t)tb, gb = (uint64_t)(uintptr_t)g_gpu;
    volatile uint32_t *stats = (volatile uint32_t *)(slotb + STATS_OFF);
    for (int i = 0; i < 8; i++) stats[i] = 0xFFFFFFFFu;
    int warm = !cold && !fresh && cv_c236_pseq + 1u == seq;   /* the frame before wrote the 2.36 pyramid (tier / excursion) */
    uint32_t r = warm ? (cv_c236_par ^ 1u) : 0u;
    uint64_t P = cold ? B : history;
    uint32_t flags = fg8_c236_flags(warm, repeat);
    fill_table8_wh(tb, P, B, mid, 1920u, 1080u, pitch, tile, r, mid_index & 0x7FFFu, flags, cv_c236_work, g_mon, stats);
    uint32_t trp = __atomic_load_n(&cv_c236_tr, __ATOMIC_ACQUIRE);
    uint64_t wk = (uint64_t)(uintptr_t)cv_c236_work;
    make_v(tb + 88, wk + CV_C236_W16, 120u * 68u * 4u);   /* +0x160 V#W16: tr8 writes, warp8t reads (c236fix) */
    /* phase 6: +0x190 flags (bit 0 the previous pair ran pm8 on the previous seq, bit 1 parity r, bit 2 PERS on),
       +0x1A0 V#PM; written in every mode (bit 2 clear outside "own": warp8t ignores the map) */
    int pm_on = trp == 3u;
    uint32_t pm_prev = pm_on && warm && cv_c236_pm_seq == seq;   /* cv_c236_pm_seq = the last pm8 frame's seq + 1 */
    uint32_t tbm = trp ? __atomic_load_n(&cv_c236_tb, __ATOMIC_ACQUIRE) : 0u;
    uint32_t tbl_on = tbm == 2u || (tbm == 1u && cv_c236_tb_on);
    tb[100] = pm_prev | (r << 1) | ((uint32_t)pm_on << 2) | (tbl_on << 3);
    cv_c236_tb_sent = tbl_on;
    /* the CPU addresses of this pair's F cur / F prev (V# dword 0 + the low byte of dword 1) for the harvest */
    cv_c236_tb_fc = tbm && warm ? (uint64_t)tb[64] | ((uint64_t)(tb[65] & 0xFFu) << 32) : 0u;
    cv_c236_tb_fp = tbm && warm ? (uint64_t)tb[68] | ((uint64_t)(tb[69] & 0xFFu) << 32) : 0u;
    if (!tbm || !warm) cv_c236_tb_on = 0u;
#if CV_CAMCAP
    cv_c236_cr_seq = seq;   /* camraw: pyr8's V#L2cur (+0xA0), F cur (+0x100), ZCAM's depth_near of B (when on) */
    cv_c236_cr_l2 = (uint64_t)tb[40] | ((uint64_t)(tb[41] & 0xFFFFu) << 32);
    cv_c236_cr_l2p = (uint64_t)tb[44] | ((uint64_t)(tb[45] & 0xFFFFu) << 32);
    cv_c236_cr_fc = (uint64_t)tb[64] | ((uint64_t)(tb[65] & 0xFFFFu) << 32);
    cv_c236_cr_zb = zc && zc->mode && zc->depth ? zc->zb : 0u;
#endif
    make_v(tb + 104, wk + CV_C236_PM, 480u * 270u);
    cv_c236_pm_seq = pm_on ? seq + 1u : 0u;
    /* ORDGPU ("ordA" only): +0x260 / +0x280 T#L3 of the two slots, +0x2A0 V#L3, +0x2B0 V#EP, +0x2C0 flags (bit 0 the
       previous pair ran el3 + ep8 on the previous seq: its B's L3 image is this A's, its fB the seeds' prev fB; bit 1 r),
       +0x2D0 V#ORD (bins, cell bytes, order map) */
    int ep_on = trp == 4u || trp == 5u;
    uint32_t ep_prev = ep_on && warm && cv_c236_ep_seq == seq;
    if (ep_on) {
        for (uint32_t sl = 0; sl < 2u; sl++) {
            uint32_t *t = tb + 152 + 8u * sl;
            uint64_t a = wk + CV_C236_L3 + sl * CV_C236_L3_SLOT;
            t[0] = (uint32_t)(a >> 8);
            t[1] = (uint32_t)((a >> 40) & 0xFFu) | (12u << 20);                              /* 16_16_16_16, UNORM */
            t[2] = 239u | (134u << 14);
            t[3] = 4u | (5u << 3) | (6u << 6) | (7u << 9) | (8u << 20) | (9u << 28);         /* XYZW, linear aligned, 2D */
            t[4] = 255u << 13;
            t[5] = 0u; t[6] = 0u; t[7] = 0u;
        }
        make_v(tb + 168, wk + CV_C236_L3, 2u * CV_C236_L3_SLOT);
        make_v(tb + 172, wk + CV_C236_EP, CV_C236_EP_BYTES);
        tb[176] = ep_prev | (r << 1) | (ep_prev << 2);   /* bit 2: the previous pair's fM (gd8 ran there too) */
        make_v(tb + 180, wk + CV_C236_ORD, CV_C236_ORD_BYTES);
        /* A3: +0x1B0 V#L2 (el3's store), +0x1C0 / +0x1E0 T#L2 of the two slots, +0x2E0 V#A3 */
        make_v(tb + 108, wk + CV_C236_L2, 2u * CV_C236_L2_SLOT);
        for (uint32_t sl = 0; sl < 2u; sl++) {
            uint32_t *t = tb + 112 + 8u * sl;
            uint64_t a = wk + CV_C236_L2 + sl * CV_C236_L2_SLOT;
            t[0] = (uint32_t)(a >> 8);
            t[1] = (uint32_t)((a >> 40) & 0xFFu) | (9u << 20);                               /* 2_10_10_10, UNORM */
            t[2] = 479u | (269u << 14);
            t[3] = 4u | (5u << 3) | (6u << 6) | (7u << 9) | (8u << 20) | (9u << 28);         /* XYZW, linear aligned, 2D */
            t[4] = 511u << 13;
            t[5] = 0u; t[6] = 0u; t[7] = 0u;
        }
        make_v(tb + 184, wk + CV_C236_A3, CV_C236_A3_BYTES);
    }
    cv_c236_ep_seq = ep_on ? seq + 1u : 0u;
    /* the history has its own T# (1920 pitch, linear); all three with the data format read once by the caller */
    canvas_scene_texture(tb + 0, P, 1920u, 1080u, cold ? pitch : 1920u, cold ? tile : 8u, dfmt);
    canvas_scene_texture(tb + 8, B, 1920u, 1080u, pitch, tile, dfmt);
    canvas_scene_texture(tb + 16, mid, 1920u, 1080u, pitch, tile, dfmt);
    uint32_t rcas = fg8_c236_post(tb, slotb);
    const FgDim D = fg_dim(1920u, 1080u);
    if (fresh) {   /* the 2.36 field history of an older episode (or of new memory) is zeroed before me1 / fgs8 read it */
        uint64_t a = (uint64_t)(uintptr_t)cv_c236_work + CV_C236_CLEAR_AT;
        *p++ = PKT3(0x50, 6, 0);   /* DMA_DATA: CP_SYNC, SRC_SEL data (the fill word), DST_SEL memory, engine ME */
        *p++ = 0xC0000000u; *p++ = 0u; *p++ = 0u;
        *p++ = (uint32_t)a; *p++ = (uint32_t)(a >> 32) & 0xFFFFu;
        *p++ = 0x40000000u | (CV_C236_CLEAR_BYTES & 0x1FFFFFu);   /* RAW_WAIT, byte count */
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;   /* L2 wb + inv */
        cv_c236_clears++;
    }
#define C236_DISPATCH(x, y) do { *p++ = PKT3(0x15, 4, 1); *p++ = (x); *p++ = (y); *p++ = 1; *p++ = 1; } while (0)
#define C236_STAMP(k) do { p = canvas_stamp(p, ts + ((k) + 1u) * 8u, 1, 0); } while (0)
#define C236_SET_ABS(a, r1, r2) do { uint64_t pg_ = (a); \
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x20C; *p++ = (uint32_t)(pg_ >> 8); *p++ = (uint32_t)(pg_ >> 40); \
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x212; *p++ = (r1); *p++ = (r2); } while (0)
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;   /* inv scalar cache */
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
    SET_PASS(g_sh8_off[0], PYR8_RSRC1, PYR8_RSRC2);   C236_DISPATCH(D.px, D.py);   PASS_BARRIER(); C236_STAMP(0u);
#if CV_CAMCAP
    cv_c236_cv_pend = 0u;
    {   /* CAMVEC: this frame's camera pair -> cv8 (the camera vector per L1 / L3 block) before me3 */
        uint32_t cvm = __atomic_load_n(&cv_c236_cvm, __ATOMIC_ACQUIRE);
        float cvh[16];
        int cvpr = 0;   /* R10: 2 = consume (camcap, CAMPROD trusted), 1 = the vote only */
        cv_c236_cvv_seq = 0u;
        if (cvm && !cv_c236_cv_code) cv_c236_cv_init();   /* CAMPUB: the path chosen after the tier's set-up */
        if (cvm && cv_c236_cv_code && trp >= 1u && trp <= 3u) {
            cv_c236_cv_tier++;
            if (cv_c236_cv_zt && cv_c236_cv_page && cv_c236_cvb && (cvpr = gv_camvec_pair(seq, (int)cv_c236_cv_zrev, cvh)) != 0) {
                const uint64_t cvb = (uint64_t)(uintptr_t)cv_c236_cvb;
                uint32_t *ct = (uint32_t *)(cv_c236_cv_page + CV_C236_CVT_OFF);   /* the cv8 table (canvas page) */
                memcpy(ct, cv_c236_cv_zt, 32u);                /* +0x00 T# game depth */
                make_v(ct + 8, cvb + CV_C236_CVB_CAM1, 120u * 68u * 8u);
                make_v(ct + 12, cvb + CV_C236_CVB_CAM3, 30u * 17u * 8u);
                ct[16] = cv_c236_cv_zrev; ct[17] = ct[18] = ct[19] = 0u;
                memcpy(ct + 20, cvh, 64u);                     /* +0x50 H */
                volatile uint32_t *cst = (volatile uint32_t *)(cv_c236_cv_page + CV_C236_CVS_OFF);
                for (int i = 0; i < 8; i++) cst[i] = 0u;
                make_v(tb + 168, cvb + CV_C236_CVB_CAM3, 30u * 17u * 8u);       /* +0x2A0 V#CAM3 */
                make_v(tb + 172, cvb + CV_C236_CVB_CAM1, 120u * 68u * 8u);      /* +0x2B0 V#CAM1 */
                make_v(tb + 180, (uint64_t)(uintptr_t)cst, 32u);           /* +0x2D0 V#CAMST */
                {   /* R11: camcb.c cam_cv_route (gv_cv_route): 2 = me3r / me1c consume, 1 = the vote only (searching / a witness frame
                       after trust: me3 / me1 without the camera, the harvest hands CAM1 + F + L2 to the vote) */
                    uint32_t pend = 0u;
                    int vote = 0;
                    gv_cv_route(cvpr, cvm, &pend, &vote);
                    cv_c236_cv_pend = pend;
                    if (pend) cv_c236_cv_pairs++;
                    if (vote) { cv_c236_cvv_seq = seq; cv_c236_cvv_gen = gv_camvec_pair_gen(); cv_c236_cv_vpairs++; }
                }
                uint64_t ctab = (uint64_t)(uintptr_t)ct;
                *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)ctab; *p++ = (uint32_t)(ctab >> 32);
                C236_SET_ABS(cvb + CV_C236_CVB_CV8, CV8_RSRC1, CV8_RSRC2); C236_DISPATCH(15u, 12u); PASS_BARRIER();
                *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
            } else cv_c236_cv_fb++;
        }
    }
    if (cv_c236_cv_pend & 4u) { C236_SET_ABS((uint64_t)(uintptr_t)cv_c236_cvb + CV_C236_CVB_ME3C, ME3C_RSRC1, ME3C_RSRC2); cv_c236_cv_me3f++; }
    else if (cv_c236_cv_pend & 1u) { C236_SET_ABS((uint64_t)(uintptr_t)cv_c236_cvb + CV_C236_CVB_ME3R, ME3R_RSRC1, ME3R_RSRC2); cv_c236_cv_me3f++; }
    else
#endif
    SET_PASS(g_sh8_off[1], ME3_RSRC1, ME3_RSRC2);
    C236_DISPATCH(D.m3x, D.m3y); PASS_BARRIER(); C236_STAMP(1u);
    SET_PASS(g_sh8_off[2], ME2_RSRC1, ME2_RSRC2);     C236_DISPATCH(D.m2x, D.m2y); PASS_BARRIER(); C236_STAMP(2u);
    SET_PASS(g_sh8_off[7], GM8_RSRC1, GM8_RSRC2);     C236_DISPATCH(1, 1);         PASS_BARRIER(); C236_STAMP(3u);
    SET_PASS(g_sh8_off[8], FGS8_RSRC1, FGS8_RSRC2);   C236_DISPATCH(32, 1);        PASS_BARRIER(); C236_STAMP(4u);
#if CV_CAMCAP
    if (cv_c236_cv_pend & 2u) { C236_SET_ABS((uint64_t)(uintptr_t)cv_c236_cvb + CV_C236_CVB_ME1C, ME1C_RSRC1, ME1C_RSRC2); cv_c236_cv_me1f++; }
    else
#endif
    SET_PASS(g_sh8_off[3], ME1_RSRC1, ME1_RSRC2);
    C236_DISPATCH(D.px, D.py);   PASS_BARRIER(); C236_STAMP(5u);
    SET_PASS(g_sh8_off[9], MF8_RSRC1, MF8_RSRC2);     C236_DISPATCH(D.px, D.py);   PASS_BARRIER(); C236_STAMP(6u);
    if (trp >= 2u && trp <= 4u) {   /* EXTSEL: ext8 stages repaired blocks in FT, xc8 copies them into F cur */
        C236_SET_ABS(wk + CV_C236_EXT8_AT, EXT8_RSRC1, EXT8_RSRC2); C236_DISPATCH(120u, 68u); PASS_BARRIER();
        C236_SET_ABS(wk + CV_C236_XC8_AT, XC8_RSRC1, XC8_RSRC2);   C236_DISPATCH(128u, 1u);  PASS_BARRIER();
    }
    C236_STAMP(7u);
    if (pm_on) { C236_SET_ABS(wk + CV_C236_PM8_AT, PM8_RSRC1, PM8_RSRC2); C236_DISPATCH(60u, 34u); PASS_BARRIER(); }   /* map */
    C236_STAMP(8u);
    /* ZCAM: the camera model of this pair from the final field (after xc8) and B's near depth, on the slot's egomo
       table (free on a tier frame): zs8 -> ego_samp, egomo_solve (17 x 1, then 1 x 2) -> ego_pose, zm8 -> ZCM */
    uint32_t zcm = zc && zc->depth && trp && trp <= 3u ? zc->mode : 0u;
    cv_c236_zcp = zcm;
    if (!zcm) cv_c236_zc_okprev = 0u;
    /* warp8z + zd8 + zg8 + zc8: both depth maps, and a model on the frame before (the CPU sees a model one frame
       late; zc8 itself checks this frame's). Stretches without a model (fast turns, riding) pay for the fit only */
    int zc8on = zcm == 2u && zc->depth == 2u && cv_c236_zc_okprev;
    if (zcm) {
        uint32_t *et = zc->et;
        uint64_t etab = (uint64_t)(uintptr_t)et;
        int zwarm = warm && cv_c236_zc_seq == seq;
        memcpy(et + 0, tb + 0, 32u);     /* +0x00 T#A (the history) */
        memcpy(et + 8, tb + 8, 32u);     /* +0x20 T#B */
        memcpy(et + 24, tb + 24, 16u);   /* +0x60 S# (unnormalised) */
        et[28] = 1u | (zwarm ? 0u : 4u); et[29] = seq;
        et[30] = __atomic_load_n(&cv_c236_zc_fx, __ATOMIC_ACQUIRE); et[31] = __atomic_load_n(&cv_c236_zc_fy, __ATOMIC_ACQUIRE);
        memcpy(et + 32, tb + 64, 16u);                         /* +0x80 V#F cur */
        make_v(et + 36, zc->zb, 480u * 270u * 2u);             /* +0x90 V#ZB */
        make_v(et + 48, wk + CV_C236_ZSAMP, 3600u * 16u);      /* +0xC0 V# ego_samp */
        make_v(et + 52, wk + CV_C236_ZPOSE, 0x2800u);          /* +0xD0 V# ego_pose + scratch */
        make_v(et + 56, wk + CV_C236_ZCM, 64u);                /* +0xE0 V#ZCM */
        make_v(tb + 140, zc->za, 480u * 270u * 2u);            /* the 2.36 table for zc8: +0x230 V#ZA, +0x240 V#ZB, */
        make_v(tb + 144, zc->zb, 480u * 270u * 2u);            /* +0x250 V#ZCM, +0x2F0 flags */
        make_v(tb + 148, wk + CV_C236_ZCM, CV_C236_ZCW_BYTES);
        tb[188] = (uint32_t)warm | ((zcm == 2u && zc->depth == 2u) ? 2u : 0u);
        if (!zwarm) {   /* no pose of the pair before: the pose, the solver's scratch and the model start from zero */
            uint64_t a = wk + CV_C236_ZPOSE;
            *p++ = PKT3(0x50, 6, 0);
            *p++ = 0xC0000000u; *p++ = 0u; *p++ = 0u;
            *p++ = (uint32_t)a; *p++ = (uint32_t)(a >> 32) & 0xFFFFu;
            *p++ = 0x40000000u | ((CV_C236_ZCM + 64u - CV_C236_ZPOSE) & 0x1FFFFFu);
            *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0Au;
        }
#define C236_ZSTAMP(j) do { p = canvas_stamp(p, ts + (CV_C236_ZST + (j)) * 8u, 1, 0); } while (0)
        C236_ZSTAMP(0u);
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)etab; *p++ = (uint32_t)(etab >> 32);
        C236_SET_ABS(wk + CV_C236_ZS8_AT, ZS8_RSRC1, ZS8_RSRC2); C236_DISPATCH(10u, 6u); PASS_BARRIER(); C236_ZSTAMP(1u);
        C236_SET_ABS(wk + CV_C236_ESV_AT, EGOMO_SOLVE_RSRC1, EGOMO_SOLVE_RSRC2);
        C236_DISPATCH(17u, 1u); PASS_BARRIER();
        C236_DISPATCH(1u, 2u); PASS_BARRIER(); C236_ZSTAMP(2u);
        C236_SET_ABS(wk + CV_C236_ZM8_AT, ZM8_RSRC1, ZM8_RSRC2); C236_DISPATCH(1u, 1u); PASS_BARRIER(); C236_ZSTAMP(3u);
        *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
        *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
        if (zc8on) {   /* zc8's tile gate from the model, the field and the depth maps (stamp 6: zd8 + zg8) */
            C236_SET_ABS(wk + CV_C236_ZD8_AT, ZD8_RSRC1, ZD8_RSRC2); C236_DISPATCH(15u, 9u); PASS_BARRIER();
            C236_SET_ABS(wk + CV_C236_ZG8_AT, ZG8_RSRC1, ZG8_RSRC2); C236_DISPATCH(30u, 17u); PASS_BARRIER();
            C236_ZSTAMP(6u);
        }
#undef C236_ZSTAMP
        cv_c236_zc_seq = seq + 1u;
    } else cv_c236_zc_seq = 0u;
#define C236_DSTAMP(j) do { p = canvas_stamp(p, ts + (CV_C236_DST + (j)) * 8u, 1, 0); } while (0)
    if (ep_on) {   /* ORDGPU: L3 images (B; A too unless it is the previous B) + zeroed bins, fA / fB, events, order map */
        C236_SET_ABS(wk + CV_C236_EL3_AT, EL3_RSRC1, EL3_RSRC2); C236_DISPATCH(60u, ep_prev ? 34u : 68u); PASS_BARRIER(); C236_DSTAMP(0u);
        C236_SET_ABS(wk + CV_C236_EP8_AT, EP8_RSRC1, EP8_RSRC2);
        for (uint32_t rd = 0; rd < 2u; rd++) {
            *p++ = PKT3(0x76, 2, 1); *p++ = 0x242; *p++ = rd;   /* COMPUTE_USER_DATA_2: 0 seeds, 1 refinement */
            C236_DISPATCH(15u, 68u); PASS_BARRIER(); C236_DSTAMP(1u + rd);
        }
        C236_SET_ABS(wk + CV_C236_OK8_AT, OK8_RSRC1, OK8_RSRC2); C236_DISPATCH(255u, 1u); PASS_BARRIER(); C236_DSTAMP(3u);
        C236_SET_ABS(wk + CV_C236_EV8_AT, EV8_RSRC1, EV8_RSRC2); C236_DISPATCH(255u, 1u); PASS_BARRIER(); C236_DSTAMP(4u);
        C236_SET_ABS(wk + CV_C236_OM8_AT, OM8_RSRC1, OM8_RSRC2); C236_DISPATCH(128u, 1u); PASS_BARRIER(); C236_DSTAMP(5u);
        C236_SET_ABS(wk + CV_C236_CT8_AT, CT8_RSRC1, CT8_RSRC2); C236_DISPATCH(60u, 34u); PASS_BARRIER(); C236_DSTAMP(6u);   /* A3a */
        C236_SET_ABS(wk + CV_C236_TGC_AT, TGC_RSRC1, TGC_RSRC2); C236_DISPATCH(30u, 17u); PASS_BARRIER(); C236_DSTAMP(7u);
        C236_SET_ABS(wk + CV_C236_TGE_AT, TGE_RSRC1, TGE_RSRC2); C236_DISPATCH(120u, 68u); PASS_BARRIER(); C236_DSTAMP(8u);
        C236_SET_ABS(wk + CV_C236_DL8_AT, DL8_RSRC1, DL8_RSRC2); C236_DISPATCH(510u, 1u); PASS_BARRIER(); C236_DSTAMP(9u);
        C236_SET_ABS(wk + CV_C236_RS8_AT, RS8_RSRC1, RS8_RSRC2);                                           /* A3b */
        for (uint32_t rd = 0; rd < 2u; rd++) {
            *p++ = PKT3(0x76, 2, 1); *p++ = 0x242; *p++ = rd;   /* COMPUTE_USER_DATA_2: 0 seeds, 1 refinement */
            C236_DISPATCH(30u, 68u); PASS_BARRIER(); C236_DSTAMP(10u + rd);
        }
        C236_SET_ABS(wk + CV_C236_GD8_AT, GD8_RSRC1, GD8_RSRC2); C236_DISPATCH(510u, 1u); PASS_BARRIER(); C236_DSTAMP(12u);
        if (trp == 5u) { C236_SET_ABS(wk + CV_C236_PK8_AT, PK8_RSRC1, PK8_RSRC2); C236_DISPATCH(128u, 1u); PASS_BARRIER(); }   /* A3c */
        C236_DSTAMP(13u);
    }
    cv_c236_ordp = (uint32_t)ep_on;
#undef C236_DSTAMP
    C236_STAMP(9u);
    if (trp) { C236_SET_ABS(wk + CV_C236_TR8_AT, TR8_RSRC1, TR8_RSRC2); C236_DISPATCH(120u, 68u); PASS_BARRIER(); }   /* W16 */
    C236_STAMP(10u);
    int32_t status = insert_wait_flip_done(p, 7, handle, mid_index);   /* the mid is off screen before it is written */
    if (status != 0) { *wait_status = status; return NULL; }
    p += 7;
    p = canvas_stamp(p, ts + (CV_COUNT + 1u) * 8u, 1, 0);
    if (flags & 1u) { *p++ = PKT3(0x58, 6, 0); *p++ = 0x80C40000; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0A; }
    SET_PASS(g_sh8_off[4], PHASE8_RSRC1, PHASE8_RSRC2); C236_DISPATCH(1, 1);       PASS_BARRIER(); C236_STAMP(11u);
    if (zc8on) C236_SET_ABS(wk + CV_C236_W8Z_AT, WARP8Z_RSRC1, WARP8Z_RSRC2);   /* ZCAM: warp8t + the bits zc8 reads */
    else if (trp) C236_SET_ABS(wk + CV_C236_W8T_AT, WARP8T_RSRC1, WARP8T_RSRC2);   /* warp8t: the arbiter's merge */
    else SET_PASS(g_sh8_off[5], WARP8_RSRC1, WARP8_RSRC2);
    C236_DISPATCH(D.wx, D.wy);   PASS_BARRIER(); C236_STAMP(12u);
    if (zc8on) {   /* ZCAM: the static-world / depth rule rewrites the mid in place (each lane its own px) */
        p = canvas_stamp(p, ts + (CV_C236_ZST + 4u) * 8u, 1, 0);
        C236_SET_ABS(wk + CV_C236_ZC8_AT, ZC8_RSRC1, ZC8_RSRC2); C236_DISPATCH(128u, 16u); PASS_BARRIER();   /* round 2: 2048 groups over zg8.s open-tile list */
        p = canvas_stamp(p, ts + (CV_C236_ZST + 5u) * 8u, 1, 0);
    }
    if (rcas) { SET_PASS(g_sh8_off[14], RCAS8_RSRC1, RCAS8_RSRC2); C236_DISPATCH(D.wx, D.wy); PASS_BARRIER(); }
    if (zc8on) cv_c236_zcp = 3u;
    C236_STAMP(13u);
#undef C236_SET_ABS
#undef C236_STAMP
#undef C236_DISPATCH
    *par_out = r;
    return p;
}

/* an excursion frame (a shadow check while the governor is on the tier): pyr8 alone into the 2.36 table, after the
   canvas order, so the next 2.36 frame finds this pair's pyramid (P = the history = this B) warm, parity going on.
   The field history is left as it is; no stats, no output. */
static uint32_t *cv_c236_keep_emit(uint32_t *p, uint64_t B, uint64_t history, uint64_t mid, uint32_t pitch, uint32_t tile,
                                   uint32_t dfmt, uint32_t slot, uint32_t seq, uint32_t mid_index, uint32_t *par_out)
{
    uint8_t *slotb = g_gpu + SLOT0 + slot * SLOT_SZ;
    uint32_t *tb = (uint32_t *)(slotb + 0xB00u);
    uint64_t tbl = (uint64_t)(uintptr_t)tb, gb = (uint64_t)(uintptr_t)g_gpu;   /* SET_PASS: code in g_gpu */
    int warm = cv_c236_pseq + 1u == seq;
    uint32_t r = warm ? (cv_c236_par ^ 1u) : 0u;
    fill_table8_wh(tb, history, B, mid, 1920u, 1080u, pitch, tile, r, mid_index & 0x7FFFu, fg8_c236_flags(warm, 1), cv_c236_work,
                   g_mon, 0);
    canvas_scene_texture(tb + 0, history, 1920u, 1080u, 1920u, 8u, dfmt);
    canvas_scene_texture(tb + 8, B, 1920u, 1080u, pitch, tile, dfmt);
    canvas_scene_texture(tb + 16, mid, 1920u, 1080u, pitch, tile, dfmt);
    const FgDim D = fg_dim(1920u, 1080u);
    *p++ = PKT3(0x58, 6, 0); *p++ = 0x88400000u; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0x0au;
    *p++ = PKT3(0x76, 3, 1); *p++ = 0x240; *p++ = (uint32_t)tbl; *p++ = (uint32_t)(tbl >> 32);
    SET_PASS(g_sh8_off[0], PYR8_RSRC1, PYR8_RSRC2);
    *p++ = PKT3(0x15, 4, 1); *p++ = D.px; *p++ = D.py; *p++ = 1; *p++ = 1;
    PASS_BARRIER();
    *par_out = r;
    return p;
}

/* harvest of a 2.36 frame: its own pass times (not the net's cv_pass_ticks; retain_b [+ depth_near] goes to the
   retain_b column) and one line every 20 s */
static void cv_c236_harvest(volatile uint64_t *t, uint64_t before_gather, uint64_t fence)
{
    uint64_t sum = 0;
    for (uint32_t k = 0; k < CV_C236_N; ++k) {
        uint64_t start = k == CV_C236_WAIT ? before_gather : t[k];
        uint64_t d = t[k + 1] >= start ? t[k + 1] - start : 0;
        cv_c236_ticks[k] += d;
        if (k + 1u < CV_C236_N) sum += d;
        else cv_pass_ticks[CV_RETAIN_PASS] += d;
    }
    cv_c236_win += sum;
#if CV_CAMCAP
    if (cv_c236_zcp && cv_c236_work && gv_camvec_allowed() && (cv_c236_n & 7u) == 0u) {   /* camcap R7: every 8th tier frame, */
        const volatile float *zsm = (const volatile float *)(cv_c236_work + CV_C236_ZSAMP);   /* the most-moving one kept */
        cv_np_fresh(zsm, 3600u * 16u);
        gv_camcap_check(zsm, 3600u, 80u, 24.f);
    }
    if (cv_c236_cvv_seq && cv_c236_cvv_seq == cv_pending_seq && cv_c236_cr_seq == cv_pending_seq && cv_c236_cr_fc &&
        cv_c236_cr_l2 && cv_c236_cvb) {   /* R10: the CAMPROD pixel vote of the candidate pair (IO thread computes it) */
        const volatile float *c1 = (const volatile float *)(cv_c236_cvb + CV_C236_CVB_CAM1);
        const volatile float *fc = (const volatile float *)(uintptr_t)cv_c236_cr_fc;
        const volatile uint8_t *l2 = (const volatile uint8_t *)(uintptr_t)cv_c236_cr_l2;
        const volatile uint8_t *l2p = cv_c236_cr_l2p ? (const volatile uint8_t *)(uintptr_t)cv_c236_cr_l2p : NULL;
        cv_np_fresh(c1, 120u * 68u * 8u); cv_np_fresh(fc, 120u * 68u * 8u); cv_np_fresh(l2, 480u * 270u);
        if (l2p) cv_np_fresh(l2p, 480u * 270u);
        gv_camtrust_harvest(cv_c236_cvv_gen, c1, fc, l2, l2p);
    }
    if (cv_c236_cv_pend && cv_c236_cr_seq == cv_pending_seq) {   /* CAMVEC: the harvested frame ran cv8 */
        const volatile uint32_t *cst = (const volatile uint32_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_C236_CVS_OFF);
        for (int i = 0; i < 7; i++) cv_c236_cv_st[i] += cst[i];
    }
    if (gv_camraw_on() && cv_c236_cr_seq && cv_c236_cr_seq == cv_pending_seq) {   /* camraw (dev): read only */
        const volatile uint8_t *l2 = cv_c236_cr_l2 ? (const volatile uint8_t *)(uintptr_t)cv_c236_cr_l2 : NULL;
        const volatile uint16_t *zb = cv_c236_cr_zb ? (const volatile uint16_t *)(uintptr_t)cv_c236_cr_zb : NULL;
        const volatile float *fc = cv_c236_cr_fc ? (const volatile float *)(uintptr_t)cv_c236_cr_fc : NULL;
        if (l2) cv_np_fresh(l2, 480u * 270u);
        if (zb) cv_np_fresh(zb, 480u * 270u * 2u);
        if (fc) cv_np_fresh(fc, 120u * 68u * 8u);
        gv_camraw_harvest(cv_pending_seq, l2, zb, fc);
    }
#endif
    cv_c236_fence += fence;
    cv_c236_dcb += t[CV_C236_N] > t[0] && t[CV_C236_N] - t[0] > fence ? t[CV_C236_N] - t[0] - fence : 0;
    cv_c236_n++;
    if (cv_pend_c236 == 2u) cv_c236_rep_n++;
    if (cv_c236_ordp) {   /* ORDGPU: the per-pass debug stamps (pass 0 starts at the tier's stamp 9, after pm8) */
        for (uint32_t j = 0; j < CV_C236_DN; ++j) {
            uint64_t a = j ? t[CV_C236_DST + j - 1u] : t[9], b = t[CV_C236_DST + j];
            cv_c236_ord_ticks[j] += b >= a ? b - a : 0;
        }
        cv_c236_ord_n++;
    }
    if (cv_c236_tb_fc && cv_c236_tb_fp) {   /* TBLEND: median |F - F prev| of the harvested pair (1 px bins, 0..127) */
        const volatile float *fc = (const volatile float *)(uintptr_t)cv_c236_tb_fc;
        const volatile float *fp = (const volatile float *)(uintptr_t)cv_c236_tb_fp;
        cv_np_fresh(fc, 8160u * 8u); cv_np_fresh(fp, 8160u * 8u);
        uint16_t hist[128];
        memset(hist, 0, sizeof(hist));
        for (uint32_t i = 0; i < 8160u; ++i) {
            float dx = fc[i * 2u] - fp[i * 2u], dy = fc[i * 2u + 1u] - fp[i * 2u + 1u];
            float d2 = dx * dx + dy * dy;
            uint32_t b = 0u;
            if (d2 == d2) b = d2 < 16129.f ? (uint32_t)__builtin_sqrtf(d2) : 127u;
            hist[b]++;
        }
        uint32_t acc = 0u, med = 0u;
        for (; med < 127u; ++med) { acc += hist[med]; if (acc > 4080u) break; }
        cv_c236_tb_on = med >= __atomic_load_n(&cv_c236_tb_thr, __ATOMIC_ACQUIRE);
        cv_c236_tb_n++; cv_c236_tb_sum += med; if (med > cv_c236_tb_max) cv_c236_tb_max = med;
        if (cv_c236_tb_sent) cv_c236_tb_blend++;
    }
    if (cv_c236_zcp && cv_c236_work) {   /* ZCAM: its stamps and the model zm8 wrote for this frame */
        for (uint32_t j = 1; j < 4u; ++j) {
            uint64_t a = t[CV_C236_ZST + j - 1u], b = t[CV_C236_ZST + j];
            cv_c236_zc_ticks[j] += b >= a ? b - a : 0;
        }
        if (cv_c236_zcp == 3u) {   /* the frame ran zc8 */
            uint64_t a = t[CV_C236_ZST + 4u], b = t[CV_C236_ZST + 5u];
            cv_c236_zc_ticks[5] += b >= a ? b - a : 0;
            a = t[CV_C236_ZST + 3u]; b = t[CV_C236_ZST + 6u];
            cv_c236_zc_ticks[6] += b >= a ? b - a : 0;
            cv_c236_zc_ticks[0]++;
            const volatile uint32_t *zt = (const volatile uint32_t *)(cv_c236_work + CV_C236_ZCM + 0x88F00u);
            cv_np_fresh(zt, 4u);
            uint32_t nt = *zt;
            cv_c236_zc_tsum += nt; if (nt > cv_c236_zc_tmax) cv_c236_zc_tmax = nt; if (nt > 2048u) cv_c236_zc_tcap++;
        }
        const volatile float *zm = (const volatile float *)(cv_c236_work + CV_C236_ZCM);
        cv_np_fresh(zm, 64u);
        float inl = zm[13];
        cv_c236_zc_okprev = zm[14] > 0.5f;
        if (cv_c236_zc_okprev) cv_c236_zc_okn++;
        if (inl >= 0.f && inl <= 1.f) cv_c236_zc_inl += inl;
        cv_c236_zc_n++;
    }
    uint64_t now = sceKernelGetProcessTime();
    if (!cv_c236_log_t) cv_c236_log_t = now;
    if (!cv_rate || now < cv_c236_log_t + CV_C236_LOG_US) return;
    double s = 1.0 / ((double)cv_rate * cv_c236_n);
    const uint64_t *k = cv_c236_ticks;
    double pyr = s * k[0], mot = s * (k[1] + k[2] + k[3] + k[4] + k[5] + k[6] + k[7] + k[8] + k[9] + k[10]),
           wp = s * (k[11] + k[12] + k[13]);
    lg("C236 ms: pyr8 %.3f me3 %.3f me2 %.3f gm8+fgs8 %.3f me1 %.3f mf8 %.3f ext8 %.3f pm8 %.3f ordA %.3f tr8 %.3f fence %.3f "
       "phase8 %.3f %s %.3f rcas8 %.3f retain_b %.3f | pyramid %.2f + motion %.2f + warp/post %.2f = %.2f ms, canvas total %.2f ms "
       "(frames %u, repeats %u, switches on %u off %u, clears %u, moving %u, excursions %u, governor tier %u, %u s)\n", s * k[0],
       s * k[1], s * k[2], s * (k[3] + k[4]), s * k[5], s * k[6], s * k[7], s * k[8], s * k[9], s * k[10], s * cv_c236_fence,
       s * k[11], __atomic_load_n(&cv_c236_tr, __ATOMIC_RELAXED) ? "warp8t" : "warp8", s * k[12], s * k[13], s * k[14], pyr, mot, wp,
       pyr + mot + wp, s * cv_c236_dcb, cv_c236_n, cv_c236_rep_n, cv_c236_on_n, cv_c236_off_n, cv_c236_clears,
       cv_c236_moving_n, cv_c236_exc_n, cv_gov_tier, (uint32_t)((now - cv_c236_log_t) / 1000000ull));
#if CV_CAMCAP
    if (cv_c236_cv_tier) {
        const uint64_t *q = cv_c236_cv_st;
        lg("C236 camvec: mode %u | frames with a pair %u of %u tier frames | me3: the camera centre won and differs from zero and "
           "temporal by > 1 L3 px in %.1f %% of %llu blocks with a camera vector (offered: passed the reach test %.1f %%, won at all "
           "%.1f %%, %u me3 camera frames) | me1: slot 9 won "
           "with the camera > 1 L1 px from gm8 in %.1f %% of %llu blocks (%u me1c frames, gm8 fallback frames %u) | mean |camera - gm8| "
           "%.2f L1 px | vote-only cv8 frames %u | cv8 11,520 lanes x 4 depth loads per frame, in the me3 column\n",
           __atomic_load_n(&cv_c236_cvm, __ATOMIC_RELAXED), cv_c236_cv_pairs, cv_c236_cv_tier, q[1] ? 100.0 * (double)q[0] / (double)q[1] : 0.0, (unsigned long long)q[1],
           q[1] ? 100.0 * (double)(__atomic_load_n(&cv_c236_cvm, __ATOMIC_RELAXED) == 5u ? q[1] : q[6]) / (double)q[1] : 0.0,
           q[1] ? 100.0 * (double)q[5] / (double)q[1] : 0.0, cv_c236_cv_me3f, q[3] ? 100.0 * (double)q[2] / (double)q[3] : 0.0,
           (unsigned long long)q[3], cv_c236_cv_me1f, cv_c236_cv_fb, q[3] ? (double)q[4] / (double)q[3] : 0.0, cv_c236_cv_vpairs);
        cv_c236_cv_tier = cv_c236_cv_pairs = cv_c236_cv_fb = cv_c236_cv_me3f = cv_c236_cv_me1f = cv_c236_cv_vpairs = 0u;
        for (int i = 0; i < 7; i++) cv_c236_cv_st[i] = 0u;
    }
#endif
    if (cv_c236_ord_n) {
        double so = 1.0 / ((double)cv_rate * cv_c236_ord_n), tot = 0;
        const uint64_t *o = cv_c236_ord_ticks;
        for (uint32_t j = 0; j < CV_C236_DN; ++j) tot += so * o[j];
        lg("C236 ord ms: el3 %.3f ep8 %.3f+%.3f ok8 %.3f ev8 %.3f om8 %.3f ct8 %.3f tgc %.3f tge %.3f dl8 %.3f rs8 %.3f+%.3f "
           "gd8 %.3f pk8 %.3f = %.3f (ord frames %u)\n", so * o[0], so * o[1], so * o[2], so * o[3], so * o[4], so * o[5], so * o[6],
           so * o[7], so * o[8], so * o[9], so * o[10], so * o[11], so * o[12], so * o[13], tot, cv_c236_ord_n);
        memset(cv_c236_ord_ticks, 0, sizeof(cv_c236_ord_ticks));
        cv_c236_ord_n = 0u;
    }
    if (cv_c236_tb_n) {
        lg("C236 tblend: field change median avg %u max %u px over %u pairs, blended frames %u\n",
           (unsigned)(cv_c236_tb_sum / cv_c236_tb_n), cv_c236_tb_max, cv_c236_tb_n, cv_c236_tb_blend);
        cv_c236_tb_n = cv_c236_tb_blend = cv_c236_tb_max = 0u; cv_c236_tb_sum = 0u;
    }
    if (cv_c236_zc_n && cv_c236_work) {
        double sz = 1.0 / ((double)cv_rate * cv_c236_zc_n);
        const volatile float *zm = (const volatile float *)(cv_c236_work + CV_C236_ZCM);
        const volatile float *zs = (const volatile float *)(cv_c236_work + CV_C236_ZSAMP);
        cv_np_fresh(zs, 3600u * 16u);
#if CV_CAMCAP
#endif
        uint32_t nw = 0u, nz = 0u, in15 = 0u, in15z = 0u, in4z = 0u;
        float mh[12];
        for (uint32_t i = 0; i < 12u; ++i) mh[i] = zm[i];
        /* the last frame's samples against its model: |v - e(c, rho)| <= 1.5 px (all valid samples; those with depth
           > 0 = not the sky; and <= 4 px for those) */
        for (uint32_t i = 0; i < 3600u; ++i) if (zs[i * 4u + 3u] > 0.5f) {
            float u = zs[i * 4u], v = zs[i * 4u + 1u], rho = zs[i * 4u + 2u];
            float x = (float)(i % 80u) * 24.f + 12.f, y = (float)(i / 80u) * 24.f + 12.f;
            float w = mh[6] * x + mh[7] * y + mh[8] + rho * mh[11];
            float ex = 1e9f, ey = 1e9f;
            if (w > 1e-6f || w < -1e-6f) {
                ex = (mh[0] * x + mh[1] * y + mh[2] + rho * mh[9]) / w - x - u;
                ey = (mh[3] * x + mh[4] * y + mh[5] + rho * mh[10]) / w - y - v;
            }
            float d2 = ex * ex + ey * ey;
            nw++;
            if (d2 <= 2.25f) in15++;
            if (rho > 0.f) { nz++; if (d2 <= 2.25f) in15z++; if (d2 <= 16.f) in4z++; }
        }
        if (cv_c236_zc_ticks[0])
            lg("C236 zcam tiles: open avg %u max %u of 32400, over the cap of 2048 (rule silent) on %u of %u frames\n",
               (unsigned)(cv_c236_zc_tsum / cv_c236_zc_ticks[0]), cv_c236_zc_tmax, cv_c236_zc_tcap, (unsigned)cv_c236_zc_ticks[0]);
        lg("C236 zcam ms: zs8 %.3f solve %.3f zm8 %.3f = %.3f, gate %.3f zc8 %.3f (%u frames) | model ok %u of %u frames, inl %.2f, hfov %u.%u; last frame: "
           "samples %u (%u within 1.5 px), %u with depth > 0 (%u within 1.5 px, %u within 4 px), H (%.5f %.5f %.2f | %.5f %.5f %.2f | %.3g %.3g %.5f) t (%.3g %.3g %.3g) inl %.2f ok %d\n",
           sz * cv_c236_zc_ticks[1], sz * cv_c236_zc_ticks[2], sz * cv_c236_zc_ticks[3],
           sz * (cv_c236_zc_ticks[1] + cv_c236_zc_ticks[2] + cv_c236_zc_ticks[3]),
           cv_c236_zc_ticks[0] ? (double)cv_c236_zc_ticks[6] / ((double)cv_rate * (double)cv_c236_zc_ticks[0]) : 0.0,
           cv_c236_zc_ticks[0] ? (double)cv_c236_zc_ticks[5] / ((double)cv_rate * (double)cv_c236_zc_ticks[0]) : 0.0,
           (unsigned)cv_c236_zc_ticks[0], cv_c236_zc_okn, cv_c236_zc_n,
           (double)cv_c236_zc_inl / cv_c236_zc_n, cv_c236_zc_hf / 10u, cv_c236_zc_hf % 10u, nw, in15, nz, in15z, in4z,
           (double)zm[0], (double)zm[1], (double)zm[2], (double)zm[3], (double)zm[4], (double)zm[5], (double)zm[6], (double)zm[7],
           (double)zm[8], (double)zm[9], (double)zm[10], (double)zm[11], (double)zm[13], zm[14] > 0.5f);
#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE
        if (__atomic_load_n(&cv_c236_zc_dump_n, __ATOMIC_ACQUIRE) == cv_c236_zc_dump_w) {   /* the io thread is not writing */
            memcpy(cv_c236_zc_dump, (const void *)zs, 3600u * 16u);
            memcpy(cv_c236_zc_dump + 3600u * 16u, (const void *)zm, 64u);
            __atomic_store_n(&cv_c236_zc_dump_n, cv_c236_zc_dump_w + 1u, __ATOMIC_RELEASE);
        }
#endif
        memset(cv_c236_zc_ticks, 0, sizeof(cv_c236_zc_ticks));
        cv_c236_zc_n = cv_c236_zc_okn = 0u; cv_c236_zc_inl = 0.f;
        cv_c236_zc_tsum = 0u; cv_c236_zc_tmax = cv_c236_zc_tcap = 0u;
    }
    memset(cv_c236_ticks, 0, sizeof(cv_c236_ticks));
    cv_c236_fence = cv_c236_dcb = 0;
    cv_c236_n = cv_c236_rep_n = cv_c236_on_n = cv_c236_off_n = cv_c236_clears = cv_c236_moving_n = cv_c236_exc_n = 0u;
    cv_c236_log_t = now;
}
