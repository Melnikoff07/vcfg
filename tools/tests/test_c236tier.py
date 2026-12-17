#!/usr/bin/env python3
"""C236T2: the classic 2.36 frame generation as the default canvas tier for frames without game vectors
(classic/source/c236tier.h), on by default on a base PS4, /data/bb_probe/c236tier overrides it.

Compiles the real canvas_live.h (canvas_build + canvas_harvest + the governor) with the real c236tier.h, the real
fill_table8_wh of fg8_table.h and the gv.c slices of test_keepvec / test_gpu_governor, and checks:
  1. override off = unchanged: the same session (own flow, trusted game vectors, vectors lost and back) gives the same
     canvas DCB words, canvas table bytes and log in a build without the tier (CV_C236 0) and in a build with it and
     the tier off (g_cv_c236 0); the 2.36 table area of the slot page stays untouched.
  2. override parser cv_c236_on: no file / empty / "all" / "1" / "*" / "on" / the listed CUSA -> on; "0" / "off"
     first, a CUSA list without the title -> off.
  3. memory (cv_c236_alloc / cv_c236_release): taken at the canvas set-up, never by canvas_build; the netpool block
     when canvas_np_c236 placed one (no FlexibleMemory then), else FlexibleMemory; nothing for the ring, pc-lite or
     canvas_720 (tier off); given back by canvas_forget_pool / canvas_close (FlexibleMemory unmapped, state 3) and
     taken again; a failure turns the tier off with one line.
  4. the tier on an own-flow title: its passes pyr8 me3 me2 gm8 fgs8 me1 mf8 | WaitFlipDone(mid) | phase8 warp8 [rcas8]
     read the 2.36 table in the slot page, then retain_b and depth_near on the canvas table; every work V# lies in the
     tier's block, never in g_work; P = the history (B when cold); the first frame repeats P, the next are warm with
     alternating parity; every tier entry (first frame, cold frame) clears the field history (V3 .. misc) by a DMA fill
     before pyr8, warm frames do not; depth_near keeps the depth plausibility check going (cv_zok_seq advances);
     gv_mvfg_note_motion is fed from the 2.36 statistics (dominant motion / foreground blocks) on non-repeat frames.
  5. governor: 2.36 frames are sampled (route 0); its ladder there is 2.36 (FULL) -> CHEAP -> (OFF at 60 fps), never
     LITE; route 1 and the tier off keep FULL -> LITE -> CHEAP; a late window on the tier is measured first (one window
     without FG): our cost -> own-flow CHEAP (judged), the game's own load -> the tier stays; a probe from CHEAP goes
     back to the tier; 4 gpu_busy_skips on the tier -> CHEAP.
  6. egomo: an unconfirmed egomo check slice between 2.36 frames is warm (no copy-B: t[60] = t[61] = 0, t[62] refreshes
     encode + zero_evidence), so its samples are judged; the next frame is the tier again.
  7. vector title: the vector order while trusted, never the tier; vectors lost -> the tier at once; vectors back ->
     the vector order with one cold frame; every switch logged with its frame number.
  8. canvas_np_c236 (main.c, with the real netpool / poolbig cores): the block right after the five groups on the
     64 KB grid, the pool tail for the motion pairs starts after it; no room or a tail already given -> none.
 13. ORDGPU A1' + A2: c236tr "ordA" (mode 4) = trp + extsel + the ORDSEL endpoint fields and order map (d5gc), output
     unchanged: after ext8 + xc8 el3 (30 x 34 groups, or 30 x 17 when the previous pair ran ordA on seq - 1: only B's L3
     image), ep8 twice (15 x 68, COMPUTE_USER_DATA_2 = 0 seeds / 1 refinement), ok8 (255 x 1), ev8 (255 x 1), om8
     (128 x 1), all from the work; table +0x260 / +0x280 T#L3 (16_16_16_16 UNORM, 240 x 135, pitch 256, linear) of the
     two slots, +0x2A0 V#L3, +0x2B0 V#EP, +0x2C0 flags (bit 0 the previous pair ran ordA on seq - 1, bit 1 the pyramid
     parity), +0x2D0 V#ORD (0x76000 B); 15 stamps ('ordA' column), the wait before the 12th; the work 0x31D000 (code
     at 0x1BC000, fields at CV_C236_EP, events / order map at CV_C236_ORD, two L3 slots of 0x43800 at CV_C236_L3).
 14. ORDGPU A3a: "ordA" also runs ORDSEL's trigger: ct8 (60 x 34, the cell contrast) and tg8 (120 x 68: extent of F8,
     back layer, q2 cost, ambiguity -> WHY / C8 / E8) after om8; el3 also stores the L2 images (2_10_10_10 UNORM, 480 x
     270, pitch 512); table +0x1B0 V#L2, +0x1C0 / +0x1E0 T#L2 of the two slots, +0x2E0 V#A3 (0x148000 B); the work
     0x583000 (code region 0x1BC000..0x1D0000, fields 0x1D0000, order 0x230000, L3 0x2A6000, L2 0x32D000, A3 0x43B000).
 15. ORDGPU A3b: "ordA" also runs ORDSEL's re-search and acceptance: rs8 twice (30 x 68, COMPUTE_USER_DATA_2 = 0 seeds /
     1 refinement), wx8 (120 x 68, the winner's extent), gd8 (510 x 1, verify / high-pass / gain / keep_front) -> fM in
     FMP[r]; table +0x2C0 bit 2 (fM_prev of the previous ordA pair valid) = bit 0.
 16. ORDGPU A3c: c236tr "ord" (mode 5) = ORDSEL d5gc stage A replacing EXTSEL: no ext8 / xc8 / pm8; after mf8 the ordA
     passes and pk8 (128 x 1, 'edit 4' packing of fM into F cur), then tr8 + warp8t; "ordA" (4) stays the debug mode
     without pk8; the table and flags as ordA.
 17. ORDGPU cost fix (console: 'ordA' 1.95 ms on a static screen): el3 coalesced (60 x 34 / 68 groups of 8x8 L2 texels),
     the trigger as tgc (30 x 17, a lane per cell) + tge (120 x 68, the extent only on F blocks >= 4 px) + dl8 (510 x 1,
     the dilations into WHY bits 4 / 5); wx8 folded into gd8; 14 debug stamps (tgc, tge, dl8 separate).
 12. c236fix phase 6: c236tr "own" = trp + extsel + the own-flow stationarity map: pm8 (60 x 34 groups, code in the
     work) after xc8, before tr8; table +0x190 flags (bit 0 the previous pair ran pm8: contiguous own frames only, bit 1
     the pyramid parity, bit 2 PERS on) and +0x1A0 V#PM (480 x 270 bytes in the work at CV_C236_PM); the other modes
     leave bit 2 clear (warp8t ignores the map); 14 stamps, the wait before the 11th; the work 0x1BC000.
 11. c236fix phase 5 (EXTSEL): /data/bb_probe/c236tr absent (or anything but "trp" / "0" / "off") = trp + extsel: ext8
     (120 x 68 groups, the field re-selection, result staged in FT) and xc8 (128 x 1, FT -> F cur) between mf8 and tr8,
     both from the tier's work; "trp" = tr8 + warp8t only (ff88c46); "0" / "off" = the old 2.36; 13 stamps, the wait
     before the 10th; the work 0x19C000 holds tr8, warp8t, ext8, xc8 after W16.
 10. c236fix (trp): with the arbiter on (/data/bb_probe/c236tr absent / anything but "0" / "off", re-read every 2 s by
     the io thread) the tier runs tr8 (120 x 68 groups, one per F block, code in the tier's work) between mf8 and the wait and warp8t
     (the work's copy) instead of warp8, V#W16 (+0x160) in the work; off: the 2.36 passes as before (warp8 of g_gpu, no
     tr8); the stamp layout is the same either way (12 stamps, the wait before the 9th); the work is 0x198000 bytes in
     both placements (netpool block, FlexibleMemory) and holds W16 + the two shaders after W8_END, copied at the set-up.
  9. static: build_dcb_flow8 byte-identical to 59459d3; fg8_c236_flags = its base_flags; c236tier.h never names g_work;
     the novec mechanism is gone (novec.h, gv.c writer, plugin_load start, test_novec.py), the version-upgrade unlink of
     novec-<CUSA>.txt stays; plugin_load: no file = on; the work is taken in safe_try_activate / the io thread, never in
     canvas_build_locked; cut_blocks8 is read at the set-up.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
OUT = ROOT / "build" / "tests" / "c236tier"
MAIN_C = (SRC / "main.c").read_text(encoding="utf-8")
DESC = (SRC / "fg8_table.h").read_text(encoding="utf-8")

sys.path.insert(0, str(HERE))
import test_keepvec as KV  # noqa: E402
import test_gpu_governor as GOV  # noqa: E402

FLOW8_SHA_59459D3 = "251aba87383816a5d9a6bba6857c12e61aeeda40478206e1733f0d5c0323f148"
# c236fix: every shader array of shaders.h at 43b78d6 (the classic set), unchanged; only tr8 / warp8t are added
SHADERS_43B78D6_SHA = "d6b7e7afcf0c89834f37e7aeddcff9ca1c48b93e5b72113af2b11f1e8c9992c1"
WORK = 0x583000   # CV_C236_WORK_BYTES: ..., the pm8 map, ORDGPU code (80 KB), fields, events / order map, 2 L3 + 2 L2 slots, A3 state

C236_PRE = r"""
static uint8_t *c236buf;
static int c236_fail = 0, c236_allocs = 0;
#if C236_ON
#define CV_C236 1
static int g_sh8_ok = 1;
/* code offsets in g_gpu: pyr8 me3 me2 me1 phase8 warp8 dump8 gm8 fgs8 mf8 gv8 gvc8 warp8g gvz8 rcas8 osd8 pcopy8 */
static uint32_t g_sh8_off[17] = { 0x8000u, 0x8400u, 0x8800u, 0x8C00u, 0x9000u, 0x9400u, 0x9800u, 0x9C00u, 0xA000u,
                                  0xA400u, 0u, 0u, 0u, 0u, 0xA800u, 0xAC00u, 0xB000u };
#define PYR8_RSRC1 0xA001u
#define PYR8_RSRC2 0xA002u
#define ME3_RSRC1 0xA011u
#define ME3_RSRC2 0xA012u
#define ME2_RSRC1 0xA021u
#define ME2_RSRC2 0xA022u
#define ME1_RSRC1 0xA031u
#define ME1_RSRC2 0xA032u
#define PHASE8_RSRC1 0xA041u
#define PHASE8_RSRC2 0xA042u
#define WARP8_RSRC1 0xA051u
#define WARP8_RSRC2 0xA052u
#define GM8_RSRC1 0xA071u
#define GM8_RSRC2 0xA072u
#define FGS8_RSRC1 0xA081u
#define FGS8_RSRC2 0xA082u
#define MF8_RSRC1 0xA091u
#define MF8_RSRC2 0xA092u
#define RCAS8_RSRC1 0xA0E1u
#define RCAS8_RSRC2 0xA0E2u
#define TR8_RSRC1 0xA0F1u
#define TR8_RSRC2 0xA0F2u
#define WARP8T_RSRC1 0xA101u
#define WARP8T_RSRC2 0xA102u
#define TR8_NWORDS 512
#define WARP8T_NWORDS 2944
#define EXT8_RSRC1 0xA111u
#define EXT8_RSRC2 0xA112u
#define XC8_RSRC1 0xA121u
#define XC8_RSRC2 0xA122u
#define EXT8_NWORDS 1088
#define XC8_NWORDS 64
#define PM8_RSRC1 0xA131u
#define PM8_RSRC2 0xA132u
#define PM8_NWORDS 704
static const uint32_t pm8_code[PM8_NWORDS] = { 0x7EA87005u, 0xBF810000u };
#define EL3_RSRC1 0xA141u
#define EL3_RSRC2 0xA142u
#define EL3_NWORDS 256
#define EP8_RSRC1 0xA151u
#define EP8_RSRC2 0xA154u
#define EP8_NWORDS 576
#define OK8_RSRC1 0xA161u
#define OK8_RSRC2 0xA162u
#define OK8_NWORDS 448
#define EV8_RSRC1 0xA171u
#define EV8_RSRC2 0xA172u
#define EV8_NWORDS 960
#define OM8_RSRC1 0xA181u
#define OM8_RSRC2 0xA182u
#define OM8_NWORDS 768
static const uint32_t el3_code[EL3_NWORDS] = { 0x7EA87006u, 0xBF810000u };
static const uint32_t ep8_code[EP8_NWORDS] = { 0x7EA87007u, 0xBF810000u };
static const uint32_t ok8_code[OK8_NWORDS] = { 0x7EA87008u, 0xBF810000u };
static const uint32_t ev8_code[EV8_NWORDS] = { 0x7EA87009u, 0xBF810000u };
static const uint32_t om8_code[OM8_NWORDS] = { 0x7EA8700Au, 0xBF810000u };
#define CT8_RSRC1 0xA191u
#define CT8_RSRC2 0xA192u
#define CT8_NWORDS 256
#define TGC_RSRC1 0xA1A1u
#define TGC_RSRC2 0xA1A2u
#define TGC_NWORDS 704
#define TGE_RSRC1 0xA1F1u
#define TGE_RSRC2 0xA1F2u
#define TGE_NWORDS 512
#define DL8_RSRC1 0xA201u
#define DL8_RSRC2 0xA202u
#define DL8_NWORDS 192
static const uint32_t ct8_code[CT8_NWORDS] = { 0x7EA8700Bu, 0xBF810000u };
static const uint32_t tgc_code[TGC_NWORDS] = { 0x7EA8700Cu, 0xBF810000u };
static const uint32_t tge_code[TGE_NWORDS] = { 0x7EA87011u, 0xBF810000u };
static const uint32_t dl8_code[DL8_NWORDS] = { 0x7EA87012u, 0xBF810000u };
#define RS8_RSRC1 0xA1B1u
#define RS8_RSRC2 0xA1B4u
#define RS8_NWORDS 1792
#define GD8_RSRC1 0xA1D1u
#define GD8_RSRC2 0xA1D2u
#define GD8_NWORDS 1344
static const uint32_t rs8_code[RS8_NWORDS] = { 0x7EA8700Du, 0xBF810000u };
static const uint32_t gd8_code[GD8_NWORDS] = { 0x7EA8700Fu, 0xBF810000u };
#define PK8_RSRC1 0xA1E1u
#define PK8_RSRC2 0xA1E2u
#define PK8_NWORDS 2304
static const uint32_t pk8_code[PK8_NWORDS] = { 0x7EA87010u, 0xBF810000u };
#define ZS8_RSRC1 0xA211u
#define ZS8_RSRC2 0xA212u
#define ZS8_NWORDS 256
#define ZM8_RSRC1 0xA221u
#define ZM8_RSRC2 0xA222u
#define ZM8_NWORDS 128
static const uint32_t zs8_code[ZS8_NWORDS] = { 0x7EA87013u, 0xBF810000u };
static const uint32_t zm8_code[ZM8_NWORDS] = { 0x7EA87014u, 0xBF810000u };
#define ZC8_RSRC1 0xA241u
#define ZC8_RSRC2 0xA242u
#define ZC8_NWORDS 1664
#define ZG8_RSRC1 0xA261u
#define ZG8_RSRC2 0xA262u
#define ZG8_NWORDS 768
#define ZD8_RSRC1 0xA271u
#define ZD8_RSRC2 0xA272u
#define ZD8_NWORDS 256
static const uint32_t zg8_code[ZG8_NWORDS] = { 0x7EA87018u, 0xBF810000u };
static const uint32_t zd8_code[ZD8_NWORDS] = { 0x7EA87019u, 0xBF810000u };
#define WARP8Z_RSRC1 0xA251u
#define WARP8Z_RSRC2 0xA252u
#define WARP8Z_NWORDS 3008
static const uint32_t zc8_code[ZC8_NWORDS] = { 0x7EA87016u, 0xBF810000u };
static const uint32_t warp8z_code[WARP8Z_NWORDS] = { 0x7EA87017u, 0xBF810000u };
static const uint32_t tr8_code[TR8_NWORDS] = { 0x7EA87001u, 0xBF810000u };
static const uint32_t warp8t_code[WARP8T_NWORDS] = { 0x7EA87002u, 0xBF810000u };
static const uint32_t ext8_code[EXT8_NWORDS] = { 0x7EA87003u, 0xBF810000u };
static const uint32_t xc8_code[XC8_NWORDS] = { 0x7EA87004u, 0xBF810000u };
#define STATS_OFF 0x960u
static volatile uint32_t *g_mon;
static int g_t_prev_half16 = 0;
#include "fg_res.h"
@FG8_SLICE@
/* main.c helpers (the real ones read g_opt_* / g_cfg; checked against build_dcb_flow8 by the static part) */
static uint32_t st_rcas = 0u, st_flags_calls = 0u;
static uint32_t fg8_c236_flags(int pyr_warm, int force_repeat)
{
    st_flags_calls++;
    return (pyr_warm ? FG8_FLAG_PYR_WARM : 0u) | (force_repeat ? 2u : 0u) | (700u << 16);
}
static uint32_t fg8_c236_post(uint32_t *tb, uint8_t *slotb)
{
    (void)slotb;
    tb[136] = 0u; tb[137] = st_rcas; tb[138] = tb[139] = 0u;
    return st_rcas;
}
#endif
"""

C_BODY = r"""
static uint64_t fnv(uint64_t h, const void *p, size_t n)
{
    const uint8_t *b = (const uint8_t *)p;
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 0x100000001b3ull; }
    return h;
}
static uint64_t scen_h = 0xcbf29ce484222325ull;
static uint32_t scen_frames = 0;
static uint32_t st_gmx = 0u, st_fg = 0u;   /* phase8's statistics of the next harvested 2.36 frame */

static void stamp_and_harvest(uint32_t gpu_us, uint32_t slack_us, float reset)
{
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    /* one monotone timeline (1 tick = 1 us): the passes share gpu_us, the wait before pass cv_pend_wait takes slack_us */
    uint64_t base = sim_now, n = cv_pend_count ? cv_pend_count : 1u;
    for (unsigned i = 0; i <= cv_pend_count; i++)
        t[i] = base + (uint64_t)gpu_us * i / n + (i > cv_pend_wait ? slack_us : 0u);
    t[CV_COUNT + 1u] = t[cv_pend_wait] + slack_us;
    if (cv_ego_pend) {
        volatile uint64_t *es = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_EGO_STAMP);
        es[0] = base; es[1] = base + 10u;
    }
    float *st = (float *)(g_work + CV_GMV_STATS_OFFSET);
    for (unsigned j = 0; j < 64u; j++) {
        st[4 * j] = 0.02f; st[4 * j + 1] = 0.10f; st[4 * j + 2] = 2.0f; st[4 * j + 3] = 0.5f;
        st[512 + 4 * j + 1] = 0.10f;
    }
    *(float *)(g_work + CV_RESET_OFFSET) = reset;
#if C236_ON
    if (cv_pend_c236) {   /* phase8 copies the frame statistics to the slot (the GPU does it on the console) */
        volatile uint32_t *sv = (volatile uint32_t *)(g_gpu + SLOT0 + cv_pending_slot * SLOT_SZ + STATS_OFF);
        sv[0] = 12u; sv[1] = st_gmx; sv[2] = 0u; sv[3] = st_fg;
    }
#endif
    *cv_label = cv_pending_seq;
    canvas_harvest();
}

static uint32_t last_n = 0, last_slot = 0, last_seq = 0;
static uint32_t build_only(uint32_t dt_us)
{
    sim_now += dt_us;
    fill_plausible_depth();
    last_slot = seq % 4u; last_seq = seq;
    uint32_t n = canvas_build(&dcb, B_ADDR, MID_ADDR, 1920, 8, last_slot, seq, dt_us, 1, 1, 15, tail);
    seq++;
    last_n = n;
    if (n) {
        scen_h = fnv(scen_h, dcb, n * 4u);
        scen_h = fnv(scen_h, cv_ctl + cv_pending_slot * CV_SLOT_BYTES, 0xE00u);
        scen_frames++;
    }
    return n;
}
static uint32_t run_one(uint32_t dt_us, uint32_t gpu_us, uint32_t slack_us, float reset)
{
    uint32_t n = build_only(dt_us);
    if (n) stamp_and_harvest(gpu_us, slack_us, reset);
    return n;
}

static void arm_std_mv(void)
{
    reset_session("01.32", 0);
    strcpy(g_title, "CUSA08519"); strcpy(g_title_id, "CUSA08519");
    arm_z_direct();
    g_scan.nrt = 1u; g_scan.draws = 1200u;
    memset(&g_scan.rt[0], 0, sizeof(g_scan.rt[0]));
    g_scan.rt[0].base = AV_MAIN; g_scan.rt[0].w = 1920u; g_scan.rt[0].h = 1080u;
    g_scan.rt[0].d.fmt = 5u; g_scan.rt[0].d.num = 7u; g_scan.rt[0].d.pitch = 1920u;
    g_scan.rt[0].d.alloc_h = 1088u; g_scan.rt[0].d.tile = 14u;
    g_scan.rt[0].draws = g_scan.rt[0].zdraws = 600u; g_scan.rt[0].flags = 0x501u;
    g_scan.rt[0].slot_mask = 1u; g_scan.rt[0].samp_ps = 2u;
    P.scans++;
    mv_collect(&g_scan);
    mvfg_pick();
    ASSERT(V.ok && !V.wide);
    for (int i = 0; i < 95; i++) run_one(33367u, 5300u, 8000u, 0.f);
    ASSERT(gv_mvfg_trusted(V.gen) && cv_rate >= 950u && cv_rate <= 1050u);
}
static void arm_ownflow(void)
{
    reset_session("01.00", 0);
    strcpy(g_title, "CUSA05571"); strcpy(g_title_id, "CUSA05571");
    arm_z_direct();
    V.ok = 0;
    for (int i = 0; i < 95; i++) run_one(33367u, 5500u, 6000u, 0.f);
    ASSERT(cv_rate >= 950u && cv_rate <= 1050u && cv_gov_tier == CV_GOV_FULL);
}

/* one session, the same in every build: own flow, trusted vectors, vectors lost and back */
static void scenario(void)
{
    arm_ownflow();
    for (int i = 0; i < 40; i++) run_one(33367u, 5500u, 6000u, 0.f);
    arm_std_mv();
    for (int i = 0; i < 40; i++) run_one(33367u, 5300u, 8000u, 0.f);
    V.ok = 0;
    for (int i = 0; i < 20; i++) run_one(33367u, 5500u, 6000u, 0.f);
    V.ok = 1;
    for (int i = 0; i < 20; i++) run_one(33367u, 5300u, 8000u, 0.f);
    uint8_t zero[0x400];
    memset(zero, 0, sizeof(zero));
    for (uint32_t s = 0; s < 4u; s++)   /* the 2.36 table area of every slot page is never written */
        ASSERT(memcmp(g_gpu + SLOT0 + s * SLOT_SZ + 0xB00u, zero, 0x400u) == 0);
    printf("SCENARIO frames %u dcb %016llx log %016llx\n", scen_frames, (unsigned long long)scen_h,
           (unsigned long long)fnv(0xcbf29ce484222325ull, logbuf, logn));
}

#if C236_ON
/* ---- PM4 walk of the last canvas DCB ---- */
typedef struct { uint64_t code, table; uint32_t gx, gy, wait, ud2; } Disp;
static Disp dl[64];
static uint32_t dn = 0, dma_n = 0, dma_ctl = 0, dma_bytes = 0, dma_first = 0;
static uint64_t dma_dst = 0;
static void walk(const uint32_t *p, uint32_t words)
{
    uint64_t code = 0, table = 0;
    uint32_t k = 0, ud2 = 0xFFFFFFFFu;
    dn = 0; dma_n = 0; dma_ctl = dma_bytes = 0; dma_dst = 0; dma_first = 0;
    while (k < words) {
        uint32_t hdr = p[k];
        ASSERT((hdr >> 30) == 3u);
        uint32_t op = (hdr >> 8) & 0xFFu, cnt = ((hdr >> 16) & 0x3FFFu) + 1u;
        if (op == 0x76u && p[k + 1] == 0x20Cu) code = ((uint64_t)p[k + 2] << 8) | ((uint64_t)p[k + 3] << 40);
        if (op == 0x76u && p[k + 1] == 0x240u) table = (uint64_t)p[k + 2] | ((uint64_t)p[k + 3] << 32);
        if (op == 0x76u && p[k + 1] == 0x240u && cnt >= 4u) ud2 = p[k + 4];
        if (op == 0x76u && p[k + 1] == 0x242u) ud2 = p[k + 2];
        if (op == 0x15u) { ASSERT(dn < 64u); dl[dn].code = code; dl[dn].table = table; dl[dn].gx = p[k + 1]; dl[dn].gy = p[k + 2]; dl[dn].wait = 0; dl[dn].ud2 = ud2; dn++; }
        if (op == 0x10u && cnt == 6u) { ASSERT(dn < 64u); memset(&dl[dn], 0, sizeof(dl[dn])); dl[dn].wait = 1; dn++; }
        if (op == 0x50u) {   /* DMA_DATA: the tier's clear */
            ASSERT(cnt == 6u);
            if (!dma_n) dma_first = dn;
            dma_n++; dma_ctl = p[k + 1]; dma_dst = (uint64_t)p[k + 4] | ((uint64_t)(p[k + 5] & 0xFFFFu) << 32);
            dma_bytes = p[k + 6] & 0x1FFFFFu;
        }
        k += 1u + cnt;
    }
    ASSERT(k == words);
}
static uint64_t t_addr(const uint32_t *t) { return ((uint64_t)t[0] << 8) | ((uint64_t)(t[1] & 0xFFu) << 40); }
static uint64_t v_addr(const uint32_t *v) { return (uint64_t)v[0] | ((uint64_t)(v[1] & 0xFFFFu) << 32); }
static int in_range(uint64_t a, const uint8_t *b, size_t n) { return a >= (uint64_t)(uintptr_t)b && a < (uint64_t)(uintptr_t)b + n; }
static uint64_t sh(uint32_t i) { return (uint64_t)(uintptr_t)g_gpu + g_sh8_off[i]; }

/* the last built frame is a 2.36 frame: passes, tables, buffers; fresh: a tier entry (the field history cleared) */
static uint32_t last_z = 0u;
static uint32_t zpass(void) { uint32_t i = 0; while (i < CV_COUNT && strcmp(cv_pass[i].name, "depth_near")) i++; return i; }
static int expect_tr = 2;   /* c236fix: 2 = trp + extsel (no /data/bb_probe/c236tr), 1 = trp, 0 = old 2.36, 3 own, 4 ordA, 5 ord */
static int expect_ep_prev = 0;   /* ORDGPU A1': ordA with the previous pair's fB / L3 of B (el3 builds only B) */
static void check_c236_frame_f(int expect_rcas, int expect_cold, int expect_rep, int expect_fresh)
{
    walk(dcb, last_n);
    uint64_t tbl = (uint64_t)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    uint64_t ctab = (uint64_t)(uintptr_t)(cv_ctl + last_slot * CV_SLOT_BYTES);
    static const uint32_t idx[9] = { 0u, 1u, 2u, 7u, 8u, 3u, 9u, 4u, 5u };
    static const uint32_t gx[9] = { 30u, 30u, 15u, 1u, 32u, 30u, 30u, 1u, 240u }, gy[9] = { 68u, 17u, 34u, 1u, 1u, 68u, 68u, 1u, 135u };
    uint32_t z = (dn && zpass() < CV_COUNT && dl[dn - 1u].code == cv_addr(CV_CODE_OFFSET) + cv_pass[zpass()].offset) ? 1u : 0u;
    last_z = z;
    uint32_t tr = expect_tr ? 1u : 0u;   /* c236fix: tr8 after mf8 */
    uint32_t ex = (expect_tr >= 2 && expect_tr <= 4) ? 2u : 0u;   /* phase 5: ext8 + xc8 before tr8 (not in "ord") */
    uint32_t pm = expect_tr == 3 ? 1u : 0u;   /* phase 6: pm8 after xc8 ("own") */
    uint32_t ep = expect_tr == 4 ? 13u : expect_tr == 5 ? 14u : 0u;   /* ORDGPU: el3 2 x ep8 ok8 ev8 om8 ct8 tgc tge dl8 2 x rs8 gd8 [pk8] */
    uint32_t ndis = ex + pm + ep;
    uint32_t want = 9u + ndis + tr + 1u + (expect_rcas ? 1u : 0u) + 1u + z;   /* [+ ext8 xc8] [+ tr8] + the wait, [+ rcas8], + retain_b [+ depth_near] */
    if (dn != want) printf("dispatches %u, want %u\n", dn, want);
    ASSERT(dn == want);
    uint64_t wk = (uint64_t)(uintptr_t)cv_c236_work;
    for (uint32_t j = 0, d = 0; j < 9u; j++, d++) {
        if (j == 7u) {
            if (ex) {   /* ext8: one 64-lane group per F block; xc8: FT -> F cur, one thread per block */
                ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_EXT8_AT && dl[d].table == tbl && dl[d].gx == 120u && dl[d].gy == 68u);
                d++;
                ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_XC8_AT && dl[d].table == tbl && dl[d].gx == 128u && dl[d].gy == 1u);
                d++;
                if (pm) {   /* pm8: one group per 8x8 quarter cells */
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_PM8_AT && dl[d].table == tbl && dl[d].gx == 60u && dl[d].gy == 34u);
                    d++;
                }
            }
            {
                if (ep) {   /* ORDGPU: el3 (8x8 L3 texels per group; B only when warm), ep8 rounds 0, 1 (8 x 2 cells x 4 points),
                               ok8 / ev8 (a thread per cell of both grids), om8 (a thread per block) */
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_EL3_AT && dl[d].table == tbl && dl[d].gx == 60u &&
                           dl[d].gy == (expect_ep_prev ? 34u : 68u));
                    d++;
                    for (uint32_t rd = 0; rd < 2u; rd++, d++)
                        ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_EP8_AT && dl[d].table == tbl && dl[d].gx == 15u &&
                               dl[d].gy == 68u && dl[d].ud2 == rd);
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_OK8_AT && dl[d].table == tbl && dl[d].gx == 255u && dl[d].gy == 1u);
                    d++;
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_EV8_AT && dl[d].table == tbl && dl[d].gx == 255u && dl[d].gy == 1u);
                    d++;
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_OM8_AT && dl[d].table == tbl && dl[d].gx == 128u && dl[d].gy == 1u);
                    d++;
                    /* A3a: ct8 (4x4 cells per group), tgc (a lane per cell, 8x8 per group), tge (one group per F block), dl8 */
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_CT8_AT && dl[d].table == tbl && dl[d].gx == 60u && dl[d].gy == 34u);
                    d++;
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_TGC_AT && dl[d].table == tbl && dl[d].gx == 30u && dl[d].gy == 17u);
                    d++;
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_TGE_AT && dl[d].table == tbl && dl[d].gx == 120u && dl[d].gy == 68u);
                    d++;
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_DL8_AT && dl[d].table == tbl && dl[d].gx == 510u && dl[d].gy == 1u);
                    d++;
                    /* A3b: rs8 seeds / refinement (8 x 2 cells x 4 points per group), wx8 (per F block), gd8 (a thread per cell) */
                    for (uint32_t rd = 0; rd < 2u; rd++, d++)
                        ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_RS8_AT && dl[d].table == tbl && dl[d].gx == 30u &&
                               dl[d].gy == 68u && dl[d].ud2 == rd);
                    ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_GD8_AT && dl[d].table == tbl && dl[d].gx == 510u && dl[d].gy == 1u);
                    d++;
                    if (expect_tr == 5) {   /* A3c "ord": pk8 packs fM into F cur (a thread per block) */
                        ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_PK8_AT && dl[d].table == tbl && dl[d].gx == 128u && dl[d].gy == 1u);
                        d++;
                    }
                }
            }
            if (tr) {   /* tr8: the tier's own code in its work, the 2.36 table, one 64-lane group per 16-px F block (phase 3) */
                ASSERT(!dl[d].wait && dl[d].code == wk + CV_C236_TR8_AT && dl[d].table == tbl && dl[d].gx == 120u && dl[d].gy == 68u);
                d++;
            }
            ASSERT(dl[d].wait); d++;   /* WaitFlipDone(mid) between mf8 [tr8] and phase8 */
        }
        uint64_t want_code = (j == 8u && tr) ? wk + CV_C236_W8T_AT : sh(idx[j]);   /* warp8t (the work's copy) / warp8 */
        ASSERT(!dl[d].wait && dl[d].code == want_code && dl[d].table == tbl && dl[d].gx == gx[j] && dl[d].gy == gy[j]);
    }
    if (expect_rcas) ASSERT(dl[10u + ndis + tr].code == sh(14u) && dl[10u + ndis + tr].table == tbl && dl[10u + ndis + tr].gx == 240u && dl[10u + ndis + tr].gy == 135u);
    if (tr) {   /* V#W16 at +0x160: tr8 writes it, warp8t reads it; the shaders were copied into the work at the set-up */
        const uint32_t *tw = (const uint32_t *)(uintptr_t)tbl;
        ASSERT(v_addr(tw + 88) == wk + CV_C236_W16 && ((tw[90]) >= 120u * 68u * 4u));
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_TR8_AT) == 0x7EA87001u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_W8T_AT) == 0x7EA87002u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_EXT8_AT) == 0x7EA87003u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_XC8_AT) == 0x7EA87004u);
        ASSERT(v_addr(tw + 96) == wk + W8_FT && v_addr(tw + 60) == wk + W8_V2);   /* FT staging, V2 for 4 V2 */
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_PM8_AT) == 0x7EA87005u);
        ASSERT(v_addr(tw + 104) == wk + CV_C236_PM && tw[106] == 480u * 270u);   /* V#PM */
        ASSERT(((tw[100] >> 2) & 1u) == (uint32_t)(expect_tr == 3));   /* PERS on only in "own" */
        ASSERT(((tw[100] >> 1) & 1u) == tw[28]);                       /* the pyramid parity */
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_EL3_AT) == 0x7EA87006u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_EP8_AT) == 0x7EA87007u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_OK8_AT) == 0x7EA87008u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_EV8_AT) == 0x7EA87009u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_OM8_AT) == 0x7EA8700Au);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_CT8_AT) == 0x7EA8700Bu);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_TGC_AT) == 0x7EA8700Cu);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_TGE_AT) == 0x7EA87011u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_DL8_AT) == 0x7EA87012u);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_RS8_AT) == 0x7EA8700Du);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_GD8_AT) == 0x7EA8700Fu);
        ASSERT(*(const uint32_t *)(uintptr_t)(wk + CV_C236_PK8_AT) == 0x7EA87010u);
        if (ep) {   /* ORDGPU: the L3 slots as textures, their store V#, the fields V#, the flags, the events / order V# */
            for (uint32_t s = 0; s < 2u; s++) {
                const uint32_t *tt = tw + 152 + 8 * s;
                ASSERT(t_addr(tt) == wk + CV_C236_L3 + s * CV_C236_L3_SLOT && ((tt[1] >> 20) & 63u) == 12u && ((tt[1] >> 26) & 15u) == 0u);
                ASSERT((tt[2] & 0x3FFFu) == 239u && ((tt[2] >> 14) & 0x3FFFu) == 134u && ((tt[3] >> 20) & 31u) == 8u);
                ASSERT((((tt[4] >> 13) & 0x3FFFu) + 1u) == 256u && (tt[3] >> 28) == 9u);
            }
            ASSERT(v_addr(tw + 168) == wk + CV_C236_L3 && tw[170] == 2u * CV_C236_L3_SLOT);
            ASSERT(v_addr(tw + 172) == wk + CV_C236_EP && tw[174] == 391680u);
            ASSERT((tw[176] & 1u) == (uint32_t)expect_ep_prev && ((tw[176] >> 1) & 1u) == tw[28]);
            ASSERT(((tw[176] >> 2) & 1u) == (uint32_t)expect_ep_prev);   /* A3b: fM_prev of the previous ordA pair */
            ASSERT(v_addr(tw + 180) == wk + CV_C236_ORD && tw[182] == 0x76000u);
            /* A3: the L2 slots (2_10_10_10 UNORM 480 x 270, pitch 512) as textures and their store V#, the A3 state V# */
            for (uint32_t s = 0; s < 2u; s++) {
                const uint32_t *tt = tw + 112 + 8 * s;
                ASSERT(t_addr(tt) == wk + CV_C236_L2 + s * CV_C236_L2_SLOT && ((tt[1] >> 20) & 63u) == 9u && ((tt[1] >> 26) & 15u) == 0u);
                ASSERT((tt[2] & 0x3FFFu) == 479u && ((tt[2] >> 14) & 0x3FFFu) == 269u && ((tt[3] >> 20) & 31u) == 8u);
                ASSERT((((tt[4] >> 13) & 0x3FFFu) + 1u) == 512u && (tt[3] >> 28) == 9u);
            }
            ASSERT(v_addr(tw + 108) == wk + CV_C236_L2 && tw[110] == 2u * CV_C236_L2_SLOT);
            ASSERT(v_addr(tw + 184) == wk + CV_C236_A3 && tw[186] == 0x148000u);
        }
    }
    Disp *rb = &dl[dn - 1u - z];
    ASSERT(rb->code == cv_addr(CV_CODE_OFFSET) + cv_pass[CV_RETAIN_PASS].offset && rb->table == ctab);
    ASSERT(rb->gx == cv_pass[CV_RETAIN_PASS].gx && rb->gy == cv_pass[CV_RETAIN_PASS].gy);
    if (z) {   /* depth_near after retain_b, on the canvas table: the depth check goes on (review canvas_live.h:2896) */
        Disp *zd = &dl[dn - 1u];
        ASSERT(zpass() < CV_COUNT && zd->code == cv_addr(CV_CODE_OFFSET) + cv_pass[zpass()].offset && zd->table == ctab);
    }
    /* a tier entry clears V3 + anchors, V2, F A/B, misc of the tier's work before pyr8 (review c236tier.h:130) */
    if (expect_fresh) {
        ASSERT(dma_n == 1u && dma_first == 0u && dma_ctl == 0xC0000000u);
        ASSERT(dma_dst == (uint64_t)(uintptr_t)c236buf + W8_V3 && dma_bytes == W8_S2 - W8_V3);
        ASSERT(W8_V3 + 2048u >= W8_V3 && W8_FA >= W8_V3 && W8_FB + 120u * 68u * 8u <= W8_S2 && W8_MISC < W8_S2);
    } else {
        ASSERT(dma_n == 0u);
    }
    const uint32_t *tb = (const uint32_t *)(uintptr_t)tbl;
    /* P = the canvas history (B when cold), C = B, out = the scanout */
    ASSERT(t_addr(tb + 0) == (expect_cold ? B_ADDR : cv_addr(CV_HISTORY_OFFSET)));
    ASSERT(t_addr(tb + 8) == B_ADDR && t_addr(tb + 16) == MID_ADDR);
    if (!expect_cold) ASSERT((((tb[4] >> 13) & 0x3FFFu) + 1u) == 1920u && ((tb[3] >> 20) & 31u) == 8u);   /* history: its own T# */
    /* every work V# in the tier's own memory, none in g_work (the net's scratch) */
    static const uint32_t vofs[14] = { 32, 36, 40, 44, 48, 52, 56, 60, 64, 68, 72, 80, 84, 96 };
    for (uint32_t i = 0; i < 14u; i++) {
        uint64_t a = v_addr(tb + vofs[i]);
        ASSERT(in_range(a, cv_c236_work, CV_C236_WORK_BYTES));
        ASSERT(!in_range(a, g_work, CV_POOL_BYTES));
    }
    ASSERT(cv_c236_work == c236buf);
    ASSERT(cv_pend_c236 == (expect_rep ? 2u : 1u) && cv_pend_order == 0 && cv_pend_count == CV_C236_N && cv_pend_wait == CV_C236_WAIT);
}
static void check_c236_frame(int expect_rcas, int expect_cold, int expect_rep)
{
    check_c236_frame_f(expect_rcas, expect_cold, expect_rep, expect_cold);
}

static void test_parser(void)
{
    ASSERT(cv_c236_on(0, "CUSA08519"));                 /* no file: on (the default) */
    ASSERT(cv_c236_on("", "CUSA08519"));
    ASSERT(cv_c236_on("\r\n", "CUSA08519"));
    ASSERT(cv_c236_on("all", "CUSA08519"));
    ASSERT(cv_c236_on("all\n", "CUSA00207"));
    ASSERT(cv_c236_on("1", "CUSA08519") && cv_c236_on("*", "CUSA08519") && cv_c236_on("on", "CUSA08519"));
    ASSERT(cv_c236_on("CUSA08519", "CUSA08519"));
    ASSERT(cv_c236_on("CUSA00207, CUSA08519\r\n", "CUSA08519"));
    ASSERT(!cv_c236_on("CUSA00207", "CUSA08519"));      /* a list without the title */
    ASSERT(!cv_c236_on("0", "CUSA08519") && !cv_c236_on("0\n", "CUSA08519") && !cv_c236_on("0 CUSA08519", "CUSA08519"));
    ASSERT(!cv_c236_on("off", "CUSA08519") && !cv_c236_on("OFF\n", "CUSA08519") && !cv_c236_on("Off", "CUSA00207"));
    ASSERT(!cv_c236_on("CUSA085190", "CUSA08519") == 0);   /* not a CUSA id: no list, the default */
    printf("C236 override: no file / empty / all / on / listed -> on; 0 / off / a list without the title -> off: ok\n");
    /* c236fix: /data/bb_probe/c236tr, the transport arbiter inside the tier */
    ASSERT(cv_c236_tr_on(0) == 2 && cv_c236_tr_on("") == 2 && cv_c236_tr_on("\n") == 2 && cv_c236_tr_on("1") == 2);
    ASSERT(cv_c236_tr_on("on") == 2 && cv_c236_tr_on("ext") == 2 && cv_c236_tr_on("10") == 2 && cv_c236_tr_on("trpx") == 2);
    ASSERT(cv_c236_tr_on("trp") == 1 && cv_c236_tr_on("TRP\r\n") == 1 && cv_c236_tr_on(" trp x") == 1);
    ASSERT(cv_c236_tr_on("own") == 3 && cv_c236_tr_on("OWN\r\n") == 3 && cv_c236_tr_on("owner") == 2);
    ASSERT(cv_c236_tr_on("ordA") == 4 && cv_c236_tr_on("orda\n") == 4 && cv_c236_tr_on(" ORDA x") == 4 && cv_c236_tr_on("ordAx") == 2);
    ASSERT(cv_c236_tr_on("ord") == 5 && cv_c236_tr_on("ORD\r\n") == 5 && cv_c236_tr_on(" ord x") == 5 && cv_c236_tr_on("ordx") == 2);
    ASSERT(!cv_c236_tr_on("0") && !cv_c236_tr_on("0\n") && !cv_c236_tr_on(" 0") && !cv_c236_tr_on("\t0 x"));
    ASSERT(!cv_c236_tr_on("off") && !cv_c236_tr_on("OFF\r\n") && !cv_c236_tr_on("Off"));
    ASSERT(cv_c236_tr == 2u);   /* the default before the io thread read the file: trp + extsel */
    printf("C236 c236tr: absent / anything else -> trp + extsel; trp -> trp only; 0 / off -> the old 2.36: ok\n");
}

/* cv_c236_alloc / cv_c236_release: the canvas set-up, never canvas_build */
static void test_memory(void)
{
    int a0 = c236_allocs;
    /* a layout the tier cannot run: nothing taken, the tier off for the session */
    static const int lites[3] = { 2, 3, 4 };
    for (int i = 0; i < 4; i++) {
        g_cv_c236 = 1; cv_c236_work = 0; cv_c236_pool = 0;
        if (i < 3) { g_cv_lite = lites[i]; g_cv_720 = 0; } else { g_cv_lite = 0; g_cv_720 = 1; }
        log_clear();
        ASSERT(cv_c236_alloc("test") == 0 && g_cv_c236 == 0 && !cv_c236_work && c236_allocs == a0);
        ASSERT(seen("C236: tier off (test): the canvas layout"));
    }
    g_cv_lite = 0; g_cv_720 = 0;
    /* FlexibleMemory failure: the tier off with one line */
    g_cv_c236 = 1; c236_fail = 1; log_clear();
    ASSERT(cv_c236_alloc("test") == 0 && g_cv_c236 == 0 && c236_allocs == a0 + 1 && seen("C236: tier off (test): no FlexibleMemory"));
    c236_fail = 0;
    /* FlexibleMemory free under the margin: nothing asked */
    g_cv_c236 = 1; flex_avail = CV_C236_WORK_BYTES + (8u << 20); log_clear();
    ASSERT(cv_c236_alloc("test") == 0 && g_cv_c236 == 0 && c236_allocs == a0 + 1 && seen("16 MB kept for the game"));
    flex_avail = 64u << 20;
    /* the netpool block: no FlexibleMemory */
    g_cv_c236 = 1; cv_c236_pool = (uint64_t)(uintptr_t)c236buf; log_clear();
    ASSERT(cv_c236_alloc("test") == 1 && g_cv_c236 == 2 && cv_c236_work == c236buf && !cv_c236_flex && c236_allocs == a0 + 1);
    ASSERT(seen("in the netpool"));
    int f0 = c236_frees;
    canvas_forget_pool();   /* the pool block stays the pool's: nothing unmapped, the tier wanted again */
    ASSERT(!cv_c236_work && g_cv_c236 == 3 && c236_frees == f0);
    ASSERT(cv_c236_alloc("again") == 1 && cv_c236_work == c236buf && g_cv_c236 == 2 && c236_allocs == a0 + 1);
    cv_c236_pool = 0;
    canvas_forget_pool();
    /* FlexibleMemory: taken at the set-up, unmapped by canvas_forget_pool, taken again by the io thread's call */
    log_clear();
    ASSERT(cv_c236_alloc("the canvas set-up") == 1 && g_cv_c236 == 2 && cv_c236_flex && c236_allocs == a0 + 2);
    ASSERT(seen("C236: tier armed") && seen("FlexibleMemory"));
    canvas_forget_pool();
    ASSERT(!cv_c236_work && g_cv_c236 == 3 && c236_frees == f0 + 1 && seen("given back with the canvas pool"));
    ASSERT(cv_c236_alloc("io thread") == 1 && g_cv_c236 == 2 && c236_allocs == a0 + 3);
    ASSERT(cv_c236_alloc("twice") == 1 && c236_allocs == a0 + 3);   /* never twice */
    /* canvas_build never takes memory: a whole session of tier frames */
    arm_ownflow();
    for (int i = 0; i < 20; i++) ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u && cv_pend_c236);
    ASSERT(c236_allocs == a0 + 3);
    /* canvas_close gives it back too (canvas_forget_pool) */
    canvas_close();
    ASSERT(!cv_c236_work && g_cv_c236 == 3 && c236_frees == f0 + 2);
    ASSERT(cv_c236_alloc("again") == 1);
    canvas_forget_pool();
    g_cv_c236 = 0;
    printf("C236 memory: netpool block or FlexibleMemory at the set-up, none for ring / pc-lite / 720, given back by "
           "canvas_forget_pool / canvas_close, taken again: ok\n");
}

static void test_ownflow_tier(void)
{
    arm_ownflow();
    for (int i = 0; i < 5; i++) run_one(33367u, 5500u, 6000u, 0.f);
    ASSERT(cv_pend_order == NULL && cv_pend_c236 == 0u);
    log_clear();
    canvas_forget_pool();
    g_cv_c236 = 1;
    ASSERT(cv_c236_alloc("the canvas set-up") == 1);
    ASSERT(g_cv_c236 == 2 && cv_c236_work == c236buf && seen("C236: tier armed") && seen("0x583000") && seen("alloc_flex_gpu"));
    ASSERT(CV_C236_WORK_BYTES == 0x583000u && CV_C236_W16 == W8_END && CV_C236_TR8_AT >= CV_C236_W16 + 120u * 68u * 4u);
    /* ORDGPU: el3 ep8 ok8 ev8 om8 code after the pm8 map, then the fields, the events / order map, the two L3 slots last */
    ASSERT(CV_C236_EL3_AT >= CV_C236_PM + 480u * 270u && !(CV_C236_EL3_AT & 0xFFu));
    ASSERT(CV_C236_EP8_AT >= CV_C236_EL3_AT + EL3_NWORDS * 4u && !(CV_C236_EP8_AT & 0xFFu));
    ASSERT(CV_C236_OK8_AT >= CV_C236_EP8_AT + EP8_NWORDS * 4u && !(CV_C236_OK8_AT & 0xFFu));
    ASSERT(CV_C236_EV8_AT >= CV_C236_OK8_AT + OK8_NWORDS * 4u && !(CV_C236_EV8_AT & 0xFFu));
    ASSERT(CV_C236_OM8_AT >= CV_C236_EV8_AT + EV8_NWORDS * 4u && !(CV_C236_OM8_AT & 0xFFu) && CV_C236_OM8_AT + OM8_NWORDS * 4u <= CV_C236_EP);
    ASSERT(CV_C236_CT8_AT >= CV_C236_OM8_AT + OM8_NWORDS * 4u && !(CV_C236_CT8_AT & 0xFFu));
    ASSERT(CV_C236_TGC_AT >= CV_C236_CT8_AT + CT8_NWORDS * 4u && !(CV_C236_TGC_AT & 0xFFu));
    ASSERT(CV_C236_TGE_AT >= CV_C236_TGC_AT + TGC_NWORDS * 4u && !(CV_C236_TGE_AT & 0xFFu));
    ASSERT(CV_C236_DL8_AT >= CV_C236_TGE_AT + TGE_NWORDS * 4u && !(CV_C236_DL8_AT & 0xFFu));
    ASSERT(CV_C236_RS8_AT >= CV_C236_DL8_AT + DL8_NWORDS * 4u && !(CV_C236_RS8_AT & 0xFFu));
    ASSERT(CV_C236_GD8_AT >= CV_C236_RS8_AT + RS8_NWORDS * 4u && !(CV_C236_GD8_AT & 0xFFu) && CV_C236_GD8_AT + GD8_NWORDS * 4u <= CV_C236_EP);
    ASSERT(CV_C236_PK8_AT >= CV_C236_GD8_AT + GD8_NWORDS * 4u && !(CV_C236_PK8_AT & 0xFFu) && CV_C236_PK8_AT + PK8_NWORDS * 4u <= CV_C236_EP);
    ASSERT(memcmp(c236buf + CV_C236_PK8_AT, pk8_code, PK8_NWORDS * 4u) == 0);
    ASSERT(memcmp(c236buf + CV_C236_RS8_AT, rs8_code, RS8_NWORDS * 4u) == 0 && memcmp(c236buf + CV_C236_DL8_AT, dl8_code, DL8_NWORDS * 4u) == 0 &&
           memcmp(c236buf + CV_C236_GD8_AT, gd8_code, GD8_NWORDS * 4u) == 0);
    ASSERT(CV_C236_EP == 0x1D0000u && CV_C236_L2_SLOT == 512u * 270u * 4u && CV_C236_L3 + 2u * CV_C236_L3_SLOT <= CV_C236_L2);
    ASSERT(CV_C236_L2 + 2u * CV_C236_L2_SLOT <= CV_C236_A3 && CV_C236_A3 + 0x148000u == CV_C236_WORK_BYTES);
    ASSERT(memcmp(c236buf + CV_C236_CT8_AT, ct8_code, CT8_NWORDS * 4u) == 0 && memcmp(c236buf + CV_C236_TGC_AT, tgc_code, TGC_NWORDS * 4u) == 0 &&
           memcmp(c236buf + CV_C236_TGE_AT, tge_code, TGE_NWORDS * 4u) == 0);
    ASSERT(CV_C236_EP + 391680u <= CV_C236_ORD && CV_C236_ORD + 0x76000u <= CV_C236_L3 && !(CV_C236_L3 & 0xFFFu));
    ASSERT(CV_C236_L3_SLOT == 256u * 135u * 8u);
    ASSERT(memcmp(c236buf + CV_C236_EL3_AT, el3_code, EL3_NWORDS * 4u) == 0 && memcmp(c236buf + CV_C236_EP8_AT, ep8_code, EP8_NWORDS * 4u) == 0);
    ASSERT(memcmp(c236buf + CV_C236_OK8_AT, ok8_code, OK8_NWORDS * 4u) == 0 && memcmp(c236buf + CV_C236_EV8_AT, ev8_code, EV8_NWORDS * 4u) == 0 &&
           memcmp(c236buf + CV_C236_OM8_AT, om8_code, OM8_NWORDS * 4u) == 0);
    ASSERT(CV_C236_PM8_AT >= CV_C236_XC8_AT + XC8_NWORDS * 4u && !(CV_C236_PM8_AT & 0xFFu));
    ASSERT(CV_C236_PM >= CV_C236_PM8_AT + PM8_NWORDS * 4u && CV_C236_PM + 480u * 270u <= CV_C236_WORK_BYTES);
    ASSERT(memcmp(c236buf + CV_C236_PM8_AT, pm8_code, PM8_NWORDS * 4u) == 0);
    ASSERT(CV_C236_EXT8_AT >= CV_C236_W8T_AT + WARP8T_NWORDS * 4u && CV_C236_XC8_AT >= CV_C236_EXT8_AT + EXT8_NWORDS * 4u);
    ASSERT(!(CV_C236_EXT8_AT & 0xFFu) && !(CV_C236_XC8_AT & 0xFFu) && CV_C236_XC8_AT + XC8_NWORDS * 4u <= CV_C236_WORK_BYTES);
    ASSERT(memcmp(c236buf + CV_C236_EXT8_AT, ext8_code, EXT8_NWORDS * 4u) == 0 &&
           memcmp(c236buf + CV_C236_XC8_AT, xc8_code, XC8_NWORDS * 4u) == 0);
    ASSERT(!(CV_C236_TR8_AT & 0xFFu) && !(CV_C236_W8T_AT & 0xFFu) && CV_C236_W8T_AT >= CV_C236_TR8_AT + TR8_NWORDS * 4u);
    ASSERT(CV_C236_W8T_AT + WARP8T_NWORDS * 4u <= CV_C236_WORK_BYTES);
    ASSERT(memcmp(c236buf + CV_C236_TR8_AT, tr8_code, TR8_NWORDS * 4u) == 0 &&
           memcmp(c236buf + CV_C236_W8T_AT, warp8t_code, WARP8T_NWORDS * 4u) == 0);   /* copied at the set-up */
    uint32_t tier0 = cv_gov_tier, allocs0 = c236_allocs, n0 = cv_gov_n;
    /* first frame: the tier on, a repeat of P (the previous real frame: the history), the field history cleared */
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    ASSERT(c236_allocs == allocs0);
    printf("  log: %s", logbuf);
    {
        char want[64];
        snprintf(want, sizeof(want), "C236: seq %u: tier on", last_seq);
        ASSERT(seen(want));
    }
    check_c236_frame_f(0, 1, 1, 1);   /* the first frame after the set-up: cold (P = B), repeat, cleared */
    ASSERT(last_z == 1u);   /* the depth target stays read on tier frames: depth_near after retain_b */
    const uint32_t *tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    ASSERT((tb[30] & 2u) && !(tb[30] & FG8_FLAG_PYR_WARM) && tb[28] == 0u);   /* entry: repeat, cold pyramid */
    uint32_t zs0 = cv_zok_seq;
    uint32_t par = tb[28];
    /* warm frames: the pyramid parity alternates, P = history */
    for (int i = 0; i < 6; i++) {
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
        check_c236_frame(0, 0, 0);
        tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
        ASSERT(!(tb[30] & 2u) && (tb[30] & FG8_FLAG_PYR_WARM) && tb[28] == (par ^ 1u));
        par = tb[28];
    }
    /* the depth plausibility check advanced on tier frames (depth_near ran, harvest judged it) */
    ASSERT(cv_zok_seq != zs0 && cv_zok_seq == last_seq);
    /* gv_mvfg_note_motion from the 2.36 statistics: dominant motion or 8+ foreground blocks; nothing on a still frame */
    {
        uint64_t m0 = g_mvw_mov_us;
        st_gmx = 0u; st_fg = 0u;
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u && cv_pend_c236 == 1u);
        ASSERT(g_mvw_mov_us == m0);
        st_gmx = 1u;
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
        ASSERT(g_mvw_mov_us == m0 + 33367u);
        st_gmx = 0u; st_fg = 8u;
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
        ASSERT(g_mvw_mov_us == m0 + 2u * 33367u);
        st_fg = 7u;
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
        ASSERT(g_mvw_mov_us == m0 + 2u * 33367u);
        st_gmx = 1u; st_fg = 0u;
    }
    tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    par = tb[28];
    /* c236fix: the live toggle (the io thread's c236tr read): off -> warp8 of g_gpu, no tr8, the same stamp layout */
    cv_c236_tr = 0u; expect_tr = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    ASSERT(cv_pend_count == CV_C236_N && cv_pend_wait == CV_C236_WAIT && CV_C236_N == 15u && CV_C236_WAIT == 11u);
    cv_c236_tr = 1u; expect_tr = 1;   /* "trp": ff88c46's passes */
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    ASSERT(cv_pend_count == CV_C236_N && cv_pend_wait == CV_C236_WAIT);
    cv_c236_tr = 3u; expect_tr = 3;   /* "own": + pm8; the first own frame has no previous map, the next one has */
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    {
        const uint32_t *tq = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
        ASSERT((tq[100] & 1u) == 0u);
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
        check_c236_frame(0, 0, 0);
        tq = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
        ASSERT((tq[100] & 1u) == 1u);
    }
    cv_c236_tr = 2u; expect_tr = 2;   /* back to the default: ext8 + xc8 + tr8 */
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    cv_c236_tr = 3u; expect_tr = 3;   /* own again after a non-own frame: no previous map */
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    {
        const uint32_t *tq = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
        ASSERT((tq[100] & 1u) == 0u);
    }
    cv_c236_tr = 2u; expect_tr = 2;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    /* ORDGPU "ordA": the first ordA frame builds both L3 images and seeds without a previous fB, the next ones only
       B's (A = the previous B) with it; a non-ordA frame in between drops it again */
    cv_c236_tr = 4u; expect_tr = 4; expect_ep_prev = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    expect_ep_prev = 1;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    cv_c236_tr = 2u; expect_tr = 2;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    cv_c236_tr = 4u; expect_tr = 4; expect_ep_prev = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    cv_c236_tr = 2u; expect_tr = 2; expect_ep_prev = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    /* A3c "ord": no ext8 / xc8, the ORDSEL passes + pk8, then tr8 + warp8t; warm ord frames reuse the previous pair */
    cv_c236_tr = 5u; expect_tr = 5; expect_ep_prev = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    expect_ep_prev = 1;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    cv_c236_tr = 4u; expect_tr = 4; expect_ep_prev = 1;   /* ordA after ord: the same passes before pk8, the pair continues */
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    cv_c236_tr = 2u; expect_tr = 2; expect_ep_prev = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    printf("C236 c236tr live: off -> the old warp8 without tr8, on -> tr8 + warp8t, own -> + pm8, ordA -> + el3 + ep8 + ok8 + ev8 + om8 + ct8 + tgc + tge + dl8 + rs8 + gd8, ord -> ORDSEL + pk8 instead of ext8, warm, no clear: ok\n");
    tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    par = tb[28];
    /* rcas8 on the mid when the post-process is on */
    st_rcas = 1u;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(1, 0, 0);
    st_rcas = 0u;
    /* a period > 66.7 ms: the classic repeat guard (the mid is P = the history), the pyramid stays warm */
    ASSERT(run_one(70000u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 1);
    tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    ASSERT((tb[30] & 2u) && (tb[30] & FG8_FLAG_PYR_WARM));
    /* a cold canvas frame (no valid history): P = B, repeat, cold pyramid; the next one is warm again */
    __atomic_store_n(&cv_need_cold, 1, __ATOMIC_RELEASE);
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 1, 1);
    tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    ASSERT((tb[30] & 2u) && !(tb[30] & FG8_FLAG_PYR_WARM) && tb[28] == 0u);
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    check_c236_frame(0, 0, 0);
    tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    ASSERT(!(tb[30] & 2u) && (tb[30] & FG8_FLAG_PYR_WARM) && tb[28] == 1u);
    /* the governor samples 2.36 frames (route 0) and keeps the tier while on time */
    ASSERT(cv_gov_tier == tier0 && tier0 == CV_GOV_FULL && cv_gov_route_id == 0u && (cv_gov_n > n0 || cv_gov_n == CV_GOV_WIN));
    ASSERT(c236_allocs == allocs0);   /* canvas_build never takes memory */
    /* 20 s of frames: the 'C236 ms:' line, PASSES counts the 2.36 frames in its canvas total; in "ord" (ORDGPU cost
       probe) also the per-pass 'C236 ord ms:' line from the 13 debug stamps of the ORDSEL passes */
    log_clear();
    for (int i = 0; i < 640; i++) { cv_c236_tr = 5u; run_one(33367u, 3000u, 6000u, 0.f); }   /* (the io thread re-reads c236tr) */
    cv_c236_tr = 2u;
    ASSERT(seen("C236 ms: pyr8 ") && seen(" ext8 ") && seen(" ordA ") && seen(" tr8 ") && seen(" retain_b ") && seen("canvas total"));
    ASSERT(seen("C236 ord ms: el3 ") && seen(" ep8 ") && seen(" ct8 ") && seen(" tgc ") && seen(" tge ") && seen(" dl8 ") && seen(" rs8 ") &&
           seen(" gd8 ") && seen(" pk8 ") && seen("(ord frames "));
    {
        /* the stamps: 14 bottom-of-pipe writes at stamp indices 100..113 after the ORDSEL passes of an ord frame */
        ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
        cv_c236_tr = 5u;
        ASSERT(build_only(33367u) > 0u);
        uint64_t sb = (uint64_t)(uintptr_t)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
        uint32_t found = 0;
        for (uint32_t k = 0; k + 3u < last_n; k++)
            if ((dcb[k] >> 8 & 0xFFu) == 0x47u && dcb[k + 1] == 0x528u) {
                uint64_t a = (uint64_t)dcb[k + 2] | ((uint64_t)(dcb[k + 3] & 0xFFFFu) << 32);
                if (a >= sb + 100u * 8u && a <= sb + 113u * 8u && !((a - sb) & 7u)) found |= 1u << (uint32_t)((a - sb) / 8u - 100u);
            }
        ASSERT(found == 0x3FFFu);
        stamp_and_harvest(3000u, 6000u, 0.f);
        cv_c236_tr = 2u;
    }
    {
        extern char *strchr(const char *, int);
        const char *cl = strstr(logbuf, "C236 ms:"), *ce = strchr(cl, '\n');
        printf("  log: %.*s\n", (int)(ce - cl), cl);
    }
    {
        const char *pl = strstr(logbuf, "PASSES ms: mode full canvas ");
        ASSERT(pl);
        float c = 0.f;
        extern int sscanf(const char *, const char *, ...);
        ASSERT(sscanf(pl, "PASSES ms: mode full canvas %f", &c) == 1 && c > 2.5f && c < 3.5f);
    }
    ASSERT(cv_gov_tier == tier0 && cv_gov_n == CV_GOV_WIN);
    ASSERT(g_mvw_mov_us > 600u * 33367u);   /* moving frames counted */
    /* gpu_busy_skips of a 2.36 frame: NOCHEAP (owner decision 2026-12-01): 0 -> 1 (own-flow LITE), never tier 2 */
    log_clear();
    ASSERT(build_only(33367u) > 0u && cv_pend_c236);
    for (int i = 0; i < 6; i++) ASSERT(build_only(33367u) == 0u);
    ASSERT(cv_gov_tier == CV_GOV_LITE && seen("4 gpu_busy_skips: tier 0 -> 1"));
    stamp_and_harvest(3000u, 6000u, 0.f);
    ASSERT(run_one(33367u, 2800u, 6000u, 0.f) > 0u && cv_pend_c236 == 0u && cv_pend_order == cv_lite_order);
    {
        char want[64];
        snprintf(want, sizeof(want), "C236: seq %u: tier off: the budget governor", last_seq);
        ASSERT(seen(want));
    }
    printf("C236 own-flow title: tier on, own work, warm parity, entry clears, depth check, motion, governor sampled, "
           "busy skips -> LITE: ok\n");

    /* control: the tier off (override "0"): the own-flow ladder FULL -> LITE as before */
    g_cv_c236 = 0;
    cv_gov_reset();
    for (int i = 0; i < 3; i++) run_one(33367u, 5500u, 6000u, 0.f);
    ASSERT(cv_pend_c236 == 0u && cv_pend_order == NULL && cv_gov_tier == CV_GOV_FULL);
    ASSERT(build_only(33367u) > 0u);
    for (int i = 0; i < 6; i++) build_only(33367u);
    ASSERT(cv_gov_tier == CV_GOV_LITE);
    stamp_and_harvest(5500u, 6000u, 0.f);
    printf("C236 control: tier off, own-flow busy skips step FULL -> LITE as before: ok\n");
    g_cv_c236 = 2;
    cv_gov_reset();
}

/* the ladder of the frames without game vectors, measured before any step */
static void test_governor(void)
{
    arm_ownflow();   /* the tier on: tier frames from here */
    ASSERT(g_cv_c236 == 2 && cv_pend_c236 && cv_gov_route_id == 0u);
    /* NOCHEAP (owner decision 2026-12-01): route 0 ladder is 0 (2.36) -> 1 (own-flow LITE) -> OFF, never tier 2 */
    ASSERT(cv_gov_cheaper(CV_GOV_FULL) == CV_GOV_LITE && cv_gov_cheaper(CV_GOV_LITE) == CV_GOV_LITE);
    ASSERT(cv_gov_dearer(CV_GOV_LITE) == CV_GOV_FULL && cv_gov_dearer(CV_GOV_CHEAP) == CV_GOV_LITE);
    ASSERT(cv_gov_cheaper(CV_GOV_CHEAP) == CV_GOV_LITE);   /* a 30 fps game: stays on LITE (never CHEAP or OFF) */
    cv_gov_is60 = 1u; ASSERT(cv_gov_cheaper(CV_GOV_LITE) == CV_GOV_OFF && cv_gov_dearer(CV_GOV_OFF) == CV_GOV_LITE); cv_gov_is60 = 0u;
    cv_gov_route_id = 1u;   /* game vectors: FULL -> LITE -> CHEAP as before */
    ASSERT(cv_gov_cheaper(CV_GOV_FULL) == CV_GOV_LITE && cv_gov_dearer(CV_GOV_CHEAP) == CV_GOV_LITE);
    cv_gov_route_id = 0u;
    g_cv_c236 = 0;   /* the tier off: as before */
    ASSERT(cv_gov_cheaper(CV_GOV_FULL) == CV_GOV_LITE && cv_gov_dearer(CV_GOV_CHEAP) == CV_GOV_LITE);
    g_cv_c236 = 2;
    /* our cost: late with the tier, on time without it -> measured, then LITE judged by its own window (never CHEAP) */
    uint32_t seen_t = 0u, own_lite = 0u, meas = 0u;
    log_clear();
    for (int i = 0; i < 400 && !(cv_gov_tier == CV_GOV_LITE && !cv_gov_trial); i++) {
        int off = cv_gov_tier == CV_GOV_OFF;
        uint32_t dt = (cv_gov_tier < CV_GOV_LITE) ? 50050u : 33367u;   /* the tier costs the game its period */
        if (off) meas = 1u;
        run_one(dt, 3000u, 1000u, 0.f);
        seen_t |= 1u << cv_gov_tier;
        if (last_n && cv_pend_order == cv_lite_order) own_lite++;
    }
    printf("  governor log:\n%s", logbuf);
    ASSERT(meas && seen("one window without FG to measure") && seen("measured tier 0"));
    ASSERT(cv_gov_tier == CV_GOV_LITE && !(seen_t & (1u << CV_GOV_CHEAP)) && own_lite > 0u && cv_gov_c236_dear == 1u);
    for (int i = 0; i < 30; i++) {
        ASSERT(run_one(33367u, 2800u, 6000u, 0.f) > 0u && cv_pend_c236 == 0u && cv_pend_order == cv_lite_order);
        ASSERT(cv_gov_tier == CV_GOV_LITE);
    }
    /* a probe up after 15 s on time: back to the tier (1 -> 0, never CHEAP) */
    log_clear();
    for (int i = 0; i < 1200 && !cv_pend_c236; i++) {
        run_one(33367u, cv_gov_tier < CV_GOV_LITE ? 3000u : 2800u, 6000u, 0.f);
        ASSERT(cv_gov_tier != CV_GOV_CHEAP);
    }
    ASSERT(cv_pend_c236 && seen("probe tier 1 -> 0") && seen("tier on"));
    printf("C236 governor: late on the tier -> measured -> our cost -> LITE (judged, never CHEAP), probe -> the tier: ok\n");
    /* the game's own load: late with and without -> the tier stays */
    arm_ownflow();
    log_clear();
    seen_t = 0u; meas = 0u;
    /* GOVFULL: the suspicion needs a long window free of arm_ownflow's 6 ms-slack frames (96), the window without FG
       48 and the tier's own fresh window 96 frames (was 200 frames for 24 + 24 + 24) */
    for (int i = 0; i < 400; i++) {
        if (cv_gov_tier == CV_GOV_OFF) meas = 1u;
        run_one(50050u, 3000u, 1000u, 0.f);
        seen_t |= 1u << cv_gov_tier;
    }
    ASSERT(meas && seen("the game's own load") && cv_gov_tier == CV_GOV_FULL && !(seen_t & (1u << CV_GOV_LITE)));
    ASSERT(run_one(50050u, 3000u, 1000u, 0.f) > 0u && cv_pend_c236);
    printf("C236 governor: the game's own load measured -> the tier stays: ok\n");
    cv_gov_reset();
}

/* an unconfirmed egomo check slice between 2.36 frames (console 20:24:43: 4 shadow frames every 32, each return a
   repeat + a cleared field = a hitch a second). The slice is a short excursion: the own-flow CHEAP shadow order (the
   cheapest check), warm (no copy-B), and pyr8 alone keeps the 2.36 pyramid current, so the return is warm: no repeat,
   no clear, the pyramid parity goes on. Only a real gap (> CV_C236_KEEP_MAX frames, a seq gap, the governor's CHEAP /
   OFF) clears and repeats. The slices are not charged to the tier by the governor. */
static int has_pyr8_on_c236_table(void)
{
    uint64_t tbl = (uint64_t)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
    for (uint32_t i = 0; i < dn; i++) if (!dl[i].wait && dl[i].code == sh(0u) && dl[i].table == tbl) return 1;
    return 0;
}
static void test_egomo(void)
{
    ego_on = 1;
    arm_ownflow();
    log_clear();
    uint32_t sh = 0u, cold = 0u, back = 0u, back_warm = 0u, rep = 0u, kept = 0u, cheap = 0u, prev_ego = 0u, par = 0u, have = 0u;
    uint32_t sub0 = ego_submits, forced = 0u, forced_fresh = 0u, force_next = 0u;
    for (int i = 0; i < 128; i++) {
        ASSERT(build_only(33367u) > 0u);
        walk(dcb, last_n);
        const uint32_t *pg = (const uint32_t *)(cv_ctl + last_slot * CV_SLOT_BYTES);
        const uint32_t *tb = (const uint32_t *)(uintptr_t)(g_gpu + SLOT0 + last_slot * SLOT_SZ + 0xB00u);
        uint32_t ego = !cv_pend_c236 && cv_ego_spend;
        if (ego) {   /* an egomo shadow slice */
            sh++;
            if (pg[60] || pg[61]) cold++;
            if (cv_pend_order == cv_sh_cheap_order) cheap++;
            if (has_pyr8_on_c236_table()) {   /* the 2.36 pyramid kept current, parity going on */
                kept++;
                ASSERT((tb[30] & FG8_FLAG_PYR_WARM) && have && tb[28] == (par ^ 1u));
                par = tb[28];
            }
            if (i > 60 && !forced && !prev_ego) { cv_c236_keep = CV_C236_KEEP_MAX; forced = 1u; force_next = 1u; }
        } else if (cv_pend_c236) {
            if (cv_pend_c236 == 2u) rep++;
            if (prev_ego) {
                back++;
                if (force_next) {   /* the excursion was longer than CV_C236_KEEP_MAX: a real gap */
                    if (dma_n == 1u && cv_pend_c236 == 2u) forced_fresh++;
                    force_next = 0u;
                } else if (dma_n == 0u && cv_pend_c236 == 1u && (tb[30] & FG8_FLAG_PYR_WARM) && tb[28] == (par ^ 1u)) {
                    back_warm++;
                }
            }
            par = tb[28]; have = 1u;
        }
        prev_ego = ego;
        stamp_and_harvest(3000u, 6000u, 0.f);
    }
    printf("C236 egomo: %u check slices (%u cold, %u on the CHEAP shadow order, %u kept the 2.36 pyramid), %u returns to "
           "the tier (%u warm), %u repeats, forced long gap %u -> fresh %u, samples submitted %u\n", sh, cold, cheap, kept,
           back, back_warm, rep, forced, forced_fresh, ego_submits - sub0);
    ASSERT(sh >= 12u && cold == 0u && cheap == sh && kept + 3u >= sh && back >= 3u);
    ASSERT(back_warm == back - forced && forced == 1u && forced_fresh == 1u && rep == forced);
    ASSERT(ego_submits - sub0 >= sh);
    {   /* a slice is not a switch of the tier: no 'tier on / off' lines for it */
        uint32_t lines = 0u;
        for (const char *q = logbuf; (q = strstr(q, "C236: seq")) != 0; q++) lines++;
        ASSERT(lines <= 2u * forced);
    }
    printf("C236 egomo: check slices are short excursions: CHEAP shadow, warm, the 2.36 pyramid kept, the return warm "
           "(no repeat, no clear); a long gap still clears: ok\n");

    /* the governor: check slices are not sampled (not the tier's cost); tier frames are */
    cv_gov_reset();
    log_clear();
    uint32_t tier_n = 0u, slice_n = 0u;
    cv_ego_good = cv_ego_bad = cv_ego_neutral = cv_ego_run = 0u; cv_ego_drops = 3u;   /* stays unconfirmed: 240 good needed */
    for (int i = 0; i < 400 && !cv_ego_conf; i++) {
        ASSERT(build_only(33367u) > 0u);
        uint32_t h0 = cv_gov_hold, slice = !cv_pend_c236 && cv_ego_spend, tier = cv_pend_c236 == 1u;
        if (slice) { slice_n++; cv_pending_dt = 50050u; }   /* a late slice */
        stamp_and_harvest(3000u, 1000u, 0.f);
        if (slice) ASSERT(cv_gov_hold == h0);                     /* not a sample */
        if (tier) { tier_n++; ASSERT(cv_gov_hold == h0 + 1u || cv_gov_hold == 0u); }   /* a sample */
    }
    printf("  governor window: %u slices, %u tier samples, tier %u, egomo confirmed %u\n", slice_n, tier_n, cv_gov_tier,
           cv_ego_conf);
    ASSERT(slice_n >= 12u && tier_n >= 60u && !seen("one window without FG") && cv_gov_tier == CV_GOV_FULL);
    ego_on = 0;
    for (int i = 0; i < 200 && !seen("one window without FG"); i++) {
        if (build_only(50050u)) stamp_and_harvest(3000u, 1000u, 0.f);
    }
    ASSERT(seen("one window without FG to measure"));
    printf("C236 governor: egomo check slices are not charged to the tier (%u slices, %u tier samples); late tier frames "
           "are measured: ok\n", slice_n, tier_n);
    ego_on = 0;
    cv_ego_drops = 0u;
    cv_gov_reset();
}

/* the governor's CHEAP from the vector route is not a verdict on the 2.36 tier: back on route 0 the tier runs again;
   a CHEAP measured on the 2.36 tier itself stays */
static void test_route_reset(void)
{
    arm_ownflow();
    for (int i = 0; i < 5; i++) ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u && cv_pend_c236);
    cv_gov_route_id = 1u; cv_gov_tier = CV_GOV_CHEAP; cv_gov_c236_dear = 0u;   /* as left by game vectors on CHEAP */
    log_clear();
    ASSERT(run_one(33367u, 1500u, 6000u, 0.f) > 0u && !cv_pend_c236);   /* built on CHEAP, sampled on route 0 */
    ASSERT(cv_gov_route_id == 0u && cv_gov_tier == CV_GOV_FULL && seen("back to the 2.36 tier"));
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u && cv_pend_c236);
    /* measured on the tier itself: NOCHEAP (owner decision 2026-12-01): tier 2 falls back to tier 1 (LITE), not 2 */
    cv_gov_route_id = 1u; cv_gov_tier = CV_GOV_CHEAP; cv_gov_c236_dear = 1u;
    ASSERT(run_one(33367u, 1500u, 6000u, 0.f) > 0u && !cv_pend_c236);
    ASSERT(cv_gov_route_id == 0u && cv_gov_tier == CV_GOV_LITE);
    cv_gov_reset();
    ASSERT(cv_gov_c236_dear == 0u);
    printf("C236 governor: CHEAP from the vector route -> the tier again on route 0; dear=1 falls back to LITE: ok\n");
}

static void test_vectors_and_switch(void)
{
    arm_std_mv();
    ASSERT(g_cv_c236 == 2);
    log_clear();
    for (int i = 0; i < 10; i++) {
        ASSERT(run_one(33367u, 5300u, 8000u, 0.f) > 0u);
        ASSERT(cv_pend_c236 == 0u && cv_pend_order != NULL && cv_pend_order != (const uint8_t *)0);
    }
    ASSERT(!seen("C236: seq"));
    /* vectors lost mid-session: the tier at once, logged with the frame number */
    V.ok = 0;
    ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u);
    {
        char want[64];
        snprintf(want, sizeof(want), "C236: seq %u: tier on", last_seq);
        ASSERT(seen(want));
    }
    ASSERT(cv_pend_c236 == 2u || cv_pend_c236 == 1u);
    walk(dcb, last_n);
    ASSERT(dma_n == 1u);   /* the entry clears the field history */
    for (int i = 0; i < 4; i++) { ASSERT(run_one(33367u, 3000u, 6000u, 0.f) > 0u); check_c236_frame(0, 0, 0); }
    /* vectors back: the vector order, one cold frame (the net / gather restart), logged */
    V.ok = 1;
    ASSERT(run_one(33367u, 5300u, 8000u, 0.f) > 0u);
    {
        char want[64];
        snprintf(want, sizeof(want), "C236: seq %u: tier off", last_seq);
        ASSERT(seen(want));
    }
    ASSERT(cv_pend_c236 == 0u && cv_pend_order != NULL && cv_gov_pend_cold == 1u);
    ASSERT(run_one(33367u, 5300u, 8000u, 0.f) > 0u && cv_pend_c236 == 0u && cv_gov_pend_cold == 0u);
    printf("C236 vector title: vector order kept, clean switches both ways: ok\n");
}

/* NOCHEAP (owner decision 2026-12-01) on the C236-armed route (CV_C236 == 1):
   tier 0 = 2.36 passes, tier 1 = own-flow LITE (cv_lite_order, warm), OFF = tier 3; tier 2 (CHEAP) never runs. */
static void test_nocheap_c236(void)
{
    /* (a) owner_1201_00207b L1391..1878 replay on C236-armed no-vector title -> 0 (C236) -> 1 (own-flow LITE) -> 0 */
    arm_ownflow();
    ASSERT(g_cv_c236 == 2 && cv_pend_c236 && cv_gov_route_id == 0u);
    log_clear();
    uint32_t seen_t = 0u, max_gen = 0u, lite_n = 0u, cheap_n = 0u, warm_t62 = 0u;
    for (int i = 0; i < 200 && !cv_gov_meas; i++) {
        run_one(35250u, 4400u, 10u, 0.f);
        seen_t |= 1u << cv_gov_tier;
    }
    ASSERT(cv_gov_meas == 1u);
    for (int i = 0; i < 100 && cv_gov_meas; i++) run_one(33113u, 0u, 10u, 0.f);
    ASSERT(!cv_gov_meas && cv_gov_tier == CV_GOV_FULL && cv_gov_trial == 3u);
    for (int i = 0; i < 260 && !cv_gov_bound; i++) {
        uint32_t dt = cv_gov_tier == CV_GOV_FULL ? 38300u : 35870u;
        uint32_t g = cv_gov_tier == CV_GOV_FULL ? 4500u : (cv_gov_tier == CV_GOV_LITE ? 2800u : 1500u);
        if (run_one(dt, g, 10u, 0.f) > 0u) {
            if (!cv_pend_c236 && cv_pend_order == cv_lite_order) {
                lite_n++;
                const uint32_t *pg = (const uint32_t *)(cv_ctl + last_slot * CV_SLOT_BYTES);
                if (lite_n == 1u && pg[60] == 0u && pg[61] == 0u && (pg[62] & 1u)) warm_t62 = 1u;
            }
            if (!cv_pend_c236 && cv_pend_order == cv_cheap_order) cheap_n++;
        }
        seen_t |= 1u << cv_gov_tier;
        if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
    }
    for (int i = 0; i < 700; i++) {
        uint32_t g = cv_gov_tier == CV_GOV_FULL ? 3070u : (cv_gov_tier == CV_GOV_LITE ? 2800u : 1500u);
        if (run_one(33650u, g, 10u, 0.f) > 0u) {
            if (!cv_pend_c236 && cv_pend_order == cv_lite_order) lite_n++;
            if (!cv_pend_c236 && cv_pend_order == cv_cheap_order) cheap_n++;
        }
        seen_t |= 1u << cv_gov_tier;
        if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
    }
    printf("C236 nocheap a (owner_1201_00207b): seen=0x%x max_gen=%u lite=%u cheap=%u warm_t62=%u end_tier=%u c236=%u\n",
           seen_t, max_gen, lite_n, cheap_n, warm_t62, cv_gov_tier, cv_pend_c236);
    ASSERT(!(seen_t & (1u << CV_GOV_CHEAP)) && max_gen == CV_GOV_LITE && lite_n > 0u && cheap_n == 0u && warm_t62 == 1u);
    ASSERT(cv_gov_tier == CV_GOV_FULL && cv_pend_c236 != 0u && seen("own-flow LITE") &&
           (seen("probe tier 1 -> 0") || seen("no faster than tier 0")));   /* GOVTRIAL: a trial that buys nothing goes back at once */

    /* (b) GPU-busy burst on C236 title -> 0 -> 1 (own-flow LITE), never 2, never OFF, recovers 1 -> 0 (C236) */
    arm_ownflow();
    while (cv_samples != 0u) run_one(33367u, 3000u, 6000u, 0.f);
    log_clear();
    uint32_t off0 = cv_gov_busy_off_n;
    seen_t = 0u; max_gen = 0u; lite_n = 0u; cheap_n = 0u;
    ASSERT(build_only(33367u) > 0u && cv_pend_c236);
    for (int k = 0; k < 4; k++) { ASSERT(build_only(33367u) == 0u); seen_t |= 1u << cv_gov_tier; }
    stamp_and_harvest(3000u, 1000u, 0.f);
    for (int k = 0; k < 40; k++) {
        if (build_only(33367u) > 0u) {
            if (!cv_pend_c236 && cv_pend_order == cv_lite_order) lite_n++;
            if (!cv_pend_c236 && cv_pend_order == cv_cheap_order) cheap_n++;
            if (k & 1) { ASSERT(build_only(33367u) == 0u); }
            stamp_and_harvest(2800u, 1000u, 0.f);
        }
        seen_t |= 1u << cv_gov_tier;
        if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
    }
    for (int k = 0; k < 900; k++) {
        run_one(33367u, 2800u, 6000u, 0.f);
        seen_t |= 1u << cv_gov_tier;
        if (cv_gov_tier < CV_GOV_OFF && cv_gov_tier > max_gen) max_gen = cv_gov_tier;
    }
    printf("C236 nocheap b (busy burst): seen=0x%x max_gen=%u lite=%u cheap=%u end_tier=%u c236=%u offs=%u\n",
           seen_t, max_gen, lite_n, cheap_n, cv_gov_tier, cv_pend_c236, cv_gov_busy_off_n - off0);
    ASSERT(!(seen_t & (1u << CV_GOV_CHEAP)) && max_gen == CV_GOV_LITE && lite_n > 0u && cheap_n == 0u);
    ASSERT(cv_gov_busy_off_n == off0 && cv_gov_tier == CV_GOV_FULL && cv_pend_c236 != 0u &&
           seen("4 gpu_busy_skips: tier 0 -> 1"));

    /* (c) CUSA10249 steady 45/90 skips on C236 title -> 0 -> 1 -> OFF -> probe 3 -> 1 -> 2nd OFF (memo), never 2 */
    arm_ownflow();
    while (cv_samples != 0u) run_one(33367u, 3000u, 6000u, 0.f);
    log_clear();
    off0 = cv_gov_busy_off_n;
    seen_t = 0u;
    uint32_t probes = 0u, probe_to = 99u, built_in_win = 0u;
    uint64_t ts = sim_now, t_off1 = 0ull, t_probe = 0ull, t_off2 = 0ull;
    for (int k = 0; k < 40000 && cv_gov_busy_off_n - off0 < 2u; k++) {
        uint32_t tp = cv_gov_tier;
        if (cv_gov_tier == CV_GOV_OFF) {
            run_one(33367u, 0u, 100u, 0.f);
        } else {
            uint32_t n = build_only(33367u);
            if (n && built_in_win < 45u && cv_gov_tier != CV_GOV_OFF) {
                (void)build_only(33367u);   /* busy skip: previous frame still pending */
            }
            if (cv_pending_seq) stamp_and_harvest(1000u, 100u, 0.f);
            built_in_win = (built_in_win + 1u) % 90u;
        }
        seen_t |= 1u << cv_gov_tier;
        if (tp == CV_GOV_OFF && cv_gov_tier != CV_GOV_OFF) {
            probes++;
            if (!t_probe) { t_probe = sim_now - ts; probe_to = cv_gov_tier; }
        }
        if (!t_off1 && cv_gov_busy_off_n - off0 == 1u) t_off1 = sim_now - ts;
        if (!t_off2 && cv_gov_busy_off_n - off0 == 2u) t_off2 = sim_now - ts;
    }
    printf("C236 nocheap c (CUSA10249 45/90): OFF1 %.1f s, probe %.1f s (-> tier %u), OFF2 (memo) %.1f s, seen=0x%x\n",
           t_off1 / 1e6, t_probe / 1e6, probe_to, t_off2 / 1e6, seen_t);
    ASSERT(!(seen_t & (1u << CV_GOV_CHEAP)) && t_off1 && probes >= 1u && probe_to == CV_GOV_LITE && t_off2 &&
           cv_gov_busy_off_n - off0 == 2u);

    /* (d) Vector title with C236 built in still reaches tier 2; losing vectors drops tier 2 cleanly (0 warm CHEAP) */
    arm_std_mv();
    for (int i = 0; i < 600 && cv_gov_tier != CV_GOV_CHEAP; i++) {
        uint32_t dt = cv_gov_tier == CV_GOV_OFF ? 33367u : (cv_gov_tier < CV_GOV_CHEAP ? 42000u : 33367u);
        run_one(dt, 4000u, 10u, 0.f);
    }
    ASSERT(cv_gov_tier == CV_GOV_CHEAP && cv_gov_route_id == 1u);
    cv_gov_c236_dear = 1u;   /* even if 2.36 tier was previously marked dear, losing vectors falls back to tier 1, not 2 */
    V.ok = 0;
    cheap_n = 0u;
    for (int i = 0; i < 6; i++) {
        ASSERT(run_one(33367u, 2800u, 6000u, 0.f) > 0u);
        if (!cv_pend_c236 && cv_pend_order == cv_cheap_order) cheap_n++;
    }
    printf("C236 nocheap d (vector tier 2 -> vectors lost, dear=1): tier=%u route=%u cheap=%u\n",
           cv_gov_tier, cv_gov_route_id, cheap_n);
    ASSERT(cv_gov_route_id == 0u && cv_gov_tier == CV_GOV_LITE && cheap_n == 0u && cv_pend_order == cv_lite_order);
    cv_gov_reset();
}

#endif

int main(int argc, char **argv)
{
    (void)argv;
    work = fixed_alloc(0x3000000000ull, CV_POOL_BYTES);
    gpu = fixed_alloc(0x3100000000ull, GPU_SZ);
    ctl = fixed_alloc(0x3200000000ull, 0x20000u);
    egoflex = fixed_alloc(0x3300000000ull, 0x180000u);
    c236buf = fixed_alloc(0x3400000000ull, @WORK@u);
    g_gpu = gpu; g_work = work; g_pre_work = work;
#if C236_ON
    g_mon = (volatile uint32_t *)(gpu + 0xE00u);
#endif
    tail[0] = PKT3(0x10, 63, 0);
    if (argc == 2) {   /* the flag-absent session */
        scenario();
        return 0;
    }
#if C236_ON
    test_parser();
    test_memory();
    test_ownflow_tier();
    test_governor();
    test_egomo();
    test_route_reset();
    test_vectors_and_switch();
    test_nocheap_c236();
    printf("test_c236tier: all checks passed\n");
#endif
    return 0;
}
"""


def fn_text(src: str, sig: str) -> str:
    return src.split(sig, 1)[1].split("\n}\n", 1)[0]


def static_checks() -> None:
    flow8 = fn_text(MAIN_C, "static uint32_t build_dcb_flow8(")
    assert hashlib.sha256(flow8.encode()).hexdigest() == FLOW8_SHA_59459D3, "build_dcb_flow8 changed"
    assert "fill_table8_wh(tb, P, C, M1, g_bw, g_bh, pitch, tidx, r, mid1_packed, base_flags, g_work, g_mon, stats);" in flow8
    m = re.search(r"uint32_t base_flags = (.*?);\n", flow8, re.S)
    assert m, "base_flags expression"
    base = re.sub(r"\s+", "", m.group(1))
    helper = fn_text(MAIN_C, "static uint32_t fg8_c236_flags(int pyr_warm, int force_repeat)")
    m2 = re.search(r"return (.*?);\s*$", helper, re.S)
    assert m2, "fg8_c236_flags return"
    assert re.sub(r"\s+", "", m2.group(1)) == base, "fg8_c236_flags differs from build_dcb_flow8's base_flags"
    c236 = (SRC / "c236tier.h").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", c236, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    assert "g_work" not in code, "c236tier.h names g_work"
    assert "fill_table8_wh(" in code and "cv_c236_work" in code
    i_def, i_inc = MAIN_C.find("#define CV_C236 1"), MAIN_C.find('#include "canvas_live.h"')
    assert 0 <= i_def < i_inc, "main.c: CV_C236 1 before canvas_live.h"
    live = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    assert "#ifndef CV_C236\n#define CV_C236 0" in live
    # plugin_load: no override file = on (cv_c236_on(NULL)), base PS4 only, the memory never there
    pl = MAIN_C[MAIN_C.find("s32 attr_public __attribute__((force_align_arg_pointer)) plugin_load("):]
    blk = pl[pl.find("g_cv_c236 = 0;"):pl.find("if (g_canvas_mode) {", pl.find("g_cv_c236 = 0;"))]
    assert "if (m == 8 && !g_bench_enabled && g_is_neo <= 0) {" in blk and "sceKernelOpen(CV_C236_FILE, 0, 0)" in blk
    assert "g_cv_c236 = cv_c236_on(cfd >= 0 ? ct : NULL, g_title_id) ? 1 : 0;" in blk, "no file: on"
    assert "alloc" not in re.sub(r"//[^\n]*", "", blk), "plugin_load takes no tier memory"
    # the work is taken at the canvas set-up (safe_try_activate, the io thread), never by canvas_build_locked
    build_fn = live[live.find("static uint32_t canvas_build_locked("):]
    build_fn = build_fn[:build_fn.find("\n}\n")]
    for bad in ("cv_c236_alloc", "alloc_flex_gpu", "cv_c236_setup", "cut_blocks8"):
        assert bad not in build_fn, f"canvas_build_locked calls {bad}"
    emit = fn_text(code, "static uint32_t *cv_c236_emit(")
    assert "alloc" not in emit and "lg(" not in emit and "STAGE" not in emit, "no allocation / log on the submit path"
    act = MAIN_C[MAIN_C.find("static void safe_try_activate(uint32_t handle)"):MAIN_C.find("static uint64_t g_pace_next")]
    assert act.count('canvas_c236_setup("the canvas set-up at frame 120")') == 1
    assert act.rfind("canvas_c236_setup(") > act.rfind('STAGE("safe mode activated'), "after the activation"
    setup = fn_text(MAIN_C, "static void canvas_c236_setup(const char *when)")
    assert "(void)cut_blocks8();" in setup and "cv_c236_alloc(when);" in setup, "cut_blocks8 read at the set-up"
    io = MAIN_C[MAIN_C.find("static void *io_thread(void *arg)"):]
    io = io[:io.find("\n}\n")]
    assert 'canvas_c236_setup("the canvas pool came back (io thread)")' in io and "== 3" in io
    # console 2026-11-20 20:17 (run auto-20261120-201735): the set-up at frame 120 ran 2 ms BEFORE gpu_init copied the
    # mode-8 shaders (gpu_init is called from the submit path at the same frame), so a shader check in the set-up turned
    # the tier off for the whole session. The shaders are checked per frame, the set-up only takes the memory.
    c236h = (SRC / "c236tier.h").read_text(encoding="utf-8")
    alloc = c236h[c236h.find("static int cv_c236_alloc("):]
    alloc = alloc[:alloc.find("\n}\n")]
    assert "g_sh8_ok" not in alloc, "no shader check at the set-up: gpu_init runs after it at frame 120"
    fok = c236h[c236h.find("static int cv_c236_frame_ok(void)"):]
    fok = fok[:fok.find("\n}\n")]
    assert "g_sh8_ok" in fok and "g_sh8_off[5]" in fok, "the tier frame needs the loaded 2.36 shaders"
    forget = fn_text(live, "static void canvas_forget_pool(void)")
    assert 'cv_c236_release("canvas_forget_pool");' in forget
    assert "canvas_forget_pool();" in fn_text(live, "static void canvas_close(void)")
    choose = MAIN_C[MAIN_C.find("static int canvas_np_choose(size_t one)"):MAIN_C.find("// Once per launch, after the activation")]
    assert "if (form != NP_FIT_SCAN) canvas_np_c236(pl, va, size);" in choose
    # novec removed: the note, its writer / deleter, the plugin_load classic start, the refused marker, its test
    assert not (SRC / "novec.h").exists() and not (HERE / "test_novec.py").exists(), "novec.h / test_novec.py removed"
    gv_c = (SRC / "gv.c").read_text(encoding="utf-8")
    gv_h = (SRC / "gv.h").read_text(encoding="utf-8")
    assert "novec" not in gv_c and "novec" not in gv_h, "gv.c / gv.h: no novec writer"
    nv = [ln.strip() for ln in MAIN_C.splitlines() if "novec" in ln]
    assert len(nv) == 2 and nv[1] == 'snprintf(p, sizeof(p), LOG_DIR "/novec-%s.txt", g_title_id);', nv
    upg = fn_text(MAIN_C, "static void check_title_version_upgrade(void)")
    i = upg.find('LOG_DIR "/novec-%s.txt"')
    assert i > 0 and upg[i:].split("\n")[1].strip() == "sceKernelUnlink(p);", "a stale note is deleted on a new version"
    for gone in ("g_ladder_novec_boot", "g_novec_drop_req", "novec_note_read", "novec_note_drop", "gv_novec_arm", "novec.h"):
        assert gone not in MAIN_C, gone
    # c236fix: the classic shaders byte-identical (every array of 43b78d6's shaders.h), tr8 / warp8t only added, never
    # in g_gpu (gpu_init's code[17], gen_shaders' region list); warp8t = warp8 but the ws line; c236tr re-read by the io thread
    shd = (SRC / "shaders.h").read_text(encoding="utf-8")
    arrs = {m.group(1): m.group(0) for m in re.finditer(r"#define (\w+?)_RSRC1[^\n]*\n#define \w+_RSRC2[^\n]*\n#define \w+_NWORDS[^\n]*\n"
                                                         r"static const uint32_t \w+_code\[\d+\] = \{.*?\};", shd, re.S)}
    assert set(arrs) >= {"TR8", "WARP8T"}, "shaders.h: tr8 / warp8t"
    base = {k: v for k, v in arrs.items() if k not in ("TR8", "WARP8T", "EXT8", "XC8", "PM8", "EL3", "EP8", "OK8", "EV8", "OM8", "CT8", "TGC", "TGE", "DL8", "RS8", "GD8", "PK8", "ZS8", "ZM8", "ZC8", "WARP8Z", "ZG8", "ZD8", "CV8", "ME3C", "ME1C", "ME3R")}   # CAMCAP R11: the camvec shaders (added)
    assert hashlib.sha256("".join(base[k] for k in sorted(base)).encode()).hexdigest() == SHADERS_43B78D6_SHA, \
        "a classic shader array changed"
    gi = fn_text(MAIN_C, "static void gpu_init(")
    assert "tr8_code" not in gi and "warp8t_code" not in gi, "tier shaders are not in g_gpu"
    gen = (ROOT / "classic" / "gen_shaders.py").read_text(encoding="utf-8")
    assert "'tr8'" not in gen and "'warp8t'" not in gen
    sdir = ROOT / "classic" / "shaders"
    w8, w8t = (sdir / "warp8.ll").read_text(encoding="utf-8").splitlines(), (sdir / "warp8t.ll").read_text(encoding="utf-8").splitlines()
    gone = {"  %ws0_s = fmul float %ws0, %ws_keep", "  %ws = call float @llvm.maxnum.f32(float %ws0_s, float %w_hud)"}
    it = iter(w8t)
    assert all(any(l == m for m in it) for l in w8 if l not in gone and not l.startswith(";")), "warp8t.ll: warp8.ll + the arbiter only"
    assert "  %ws_a = call float @llvm.maxnum.f32(float %ws_t, float %w_hud)" in w8t
    assert "  %ws = call float @llvm.maxnum.f32(float %ws_a, float %wsp)" in w8t, "warp8t: PERS on top (phase 6)"
    pm8 = (sdir / "pm8.ll").read_text(encoding="utf-8")
    assert "; tgid_y=1" in pm8 and "i64 400" in pm8 and "i64 416" in pm8 and "raw.buffer.store.i8" in pm8, "pm8: flags, V#PM"
    assert "PM8" in arrs and "pm8_code" not in gi, "pm8 not in g_gpu"
    # ORDGPU A1' + A2: el3 / ep8 / ok8 / ev8 / om8 tier-only (never g_gpu); ep8 takes the round in user SGPR 2
    el3 = (sdir / "el3.ll").read_text(encoding="utf-8")
    ep8 = (sdir / "ep8.ll").read_text(encoding="utf-8")
    assert not (sdir / "el2.ll").exists(), "el2 (A1's L2 images) replaced by el3"
    assert "; user_sgprs=2" in el3 and "; tgid_y=1" in el3 and "i64 672" in el3 and "i64 704" in el3 and "i64 720" in el3, "el3: V#L3, flags, V#ORD"
    assert "i64 432" in el3, "el3: V#L2 (A3)"
    for nm in ("ok8", "ev8", "om8", "tgc", "rs8", "gd8", "pk8"):
        t_ = (sdir / f"{nm}.ll").read_text(encoding="utf-8")
        assert ("; user_sgprs=3" if nm == "rs8" else "; user_sgprs=2") in t_, f"{nm}: user SGPRs"
        assert "i64 720" in t_, f"{nm}: V#ORD"
        assert f"{nm}_code" not in gi and nm.upper() in arrs, f"{nm}: tier-only"
    for nm in ("tge", "dl8"):
        t_ = (sdir / f"{nm}.ll").read_text(encoding="utf-8")
        assert "; user_sgprs=2" in t_ and "i64 736" in t_ and f"{nm}_code" not in gi and nm.upper() in arrs, f"{nm}: V#A3, tier-only"
    assert not (sdir / "tg8.ll").exists() and not (sdir / "wx8.ll").exists(), "tg8 / wx8 replaced (tgc + tge + dl8, gd8)"
    assert "raw.buffer.atomic.add.i32" in (sdir / "ev8.ll").read_text(encoding="utf-8"), "ev8: integer atomics into the bins"
    assert "; user_sgprs=3" in ep8 and "; tgid_y=1" in ep8, "ep8: tbl + round"
    assert "define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %rd, i32 inreg %gx, i32 inreg %gy, i32 %tid)" in ep8
    for off in ("i64 96", "i64 240", "i64 288", "i64 608", "i64 640", "i64 688", "i64 704"):
        assert off in ep8, f"ep8: table {off}"
    assert "EL3" in arrs and "EP8" in arrs and "el3_code" not in gi and "ep8_code" not in gi, "el3 / ep8 not in g_gpu"
    ep8_r2 = int(re.search(r"#define EP8_RSRC2 (0x[0-9A-Fa-f]+)", shd).group(1), 16)
    assert (ep8_r2 >> 1) & 31 == 3, "ep8: 3 user SGPRs (tbl + round)"
    rs8_r2 = int(re.search(r"#define RS8_RSRC2 (0x[0-9A-Fa-f]+)", shd).group(1), 16)
    assert (rs8_r2 >> 1) & 31 == 3, "rs8: 3 user SGPRs (tbl + round)"
    for nm in ("EXT8", "XC8"):
        assert nm in arrs, f"shaders.h: {nm}"
    assert "ext8_code" not in gi and "xc8_code" not in gi, "tier shaders are not in g_gpu"
    ext8 = (sdir / "ext8.ll").read_text(encoding="utf-8")
    assert "; tgid_y=1" in ext8 and "i64 384" in ext8 and "i64 240" in ext8 and "i64 256" in ext8, "ext8: FT, V2, F"
    assert ext8.count("define internal void @ph") == 4 and "define internal <2 x i32> @ph5(" in ext8, "ext8 phases"
    xc8 = (sdir / "xc8.ll").read_text(encoding="utf-8")
    assert "i64 384" in xc8 and "i64 256" in xc8 and "8160" in xc8, "xc8: FT -> F"
    tr8 = (sdir / "tr8.ll").read_text(encoding="utf-8")
    assert "i64 352" in tr8 and "i64 256" in tr8, "tr8: V#F at +0x100, V#W16 at +0x160"
    # phase 3 (cost): one group per F block (tgid x, y), one lane per point, the 4 sub-block sums in LDS
    assert "; tgid_y=1" in tr8 and "addrspace(3) global" in tr8 and "@llvm.amdgcn.s.barrier" in tr8, "tr8: lane per point"
    assert tr8.count("@llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15") == 1, "tr8: 4 fetches per lane through one @smp"
    w8tq = (sdir / "warp8t.ll").read_text(encoding="utf-8")
    wst = w8tq[w8tq.index("define internal float @ws_tr("):]
    wst = wst[:wst.index("\n}\n")]
    assert wst.count("raw.buffer.load.v2f32") == 2 and "raw.buffer.load.f32" not in wst, "warp8t: 2 paired W16 loads"
    c236h2 = (SRC / "c236tier.h").read_text(encoding="utf-8")
    assert re.search(r"#define CV_C236_WORK_BYTES 0x%Xu" % WORK, c236h2), "CV_C236_WORK_BYTES"
    assert '#define CV_C236_TR_FILE "/data/bb_probe/c236tr"' in c236h2
    assert "cv_c236_tr_io();" in io, "the io thread re-reads /data/bb_probe/c236tr"
    print("C236 static: build_dcb_flow8 byte-identical to 59459d3 (g_work, own P), flags expression shared; default on, "
          "memory at the set-up only, released with the pool; novec gone, its stale note unlinked on a new version: ok")


def build(on: int) -> pathlib.Path:
    OUT.mkdir(parents=True, exist_ok=True)
    h = KV.HARNESS
    for a, b in (("static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];",
                  "static uint8_t *work, *gpu, *ctl;"),
                 ("static void free_dm_block(void **p, long *a, size_t *b, const char *tag) { (void)tag; *p = 0; *a = 0; *b = 0; }",
                  "static int c236_frees = 0;\nstatic void free_dm_block(void **p, long *a, size_t *b, const char *tag)\n"
                  "{ if (tag && tag[0] == '2' && tag[1] == '.' && *p && *a == -1L && *b == @WORK@u) c236_frees++; "
                  "*p = 0; *a = 0; *b = 0; }"),
                 ("static uint8_t *g_gpu = gpu, *g_work = work;", "static uint8_t *g_gpu, *g_work;"),
                 ("static void *g_pre_work = work;", "static void *g_pre_work;"),
                 ("return n == sizeof(ctl) ? ctl : 0;", "return n == 0x20000u ? ctl : 0;")):
        assert a in h, a
        h = h.replace(a, b)
    tm = KV.TEST_MAIN[:KV.TEST_MAIN.index("int main(void)")].replace(
        "return CV_POOL_BYTES;", "return g_cv_lite == 3 ? CV_PCL_POOL_HY : CV_POOL_BYTES;")
    gov = GOV.C_TEST
    old_sub = "void gv_egomo_submit_samples(const void *s, uint32_t q) { (void)s; (void)q; }"
    assert old_sub in gov
    gov = gov.replace(old_sub, "static uint32_t ego_submits = 0;\n"
                      "void gv_egomo_submit_samples(const void *s, uint32_t q) { (void)s; (void)q; ego_submits++; }")
    old_alloc = "static void *alloc_flex_gpu(size_t bytes, size_t align) { (void)bytes; (void)align; return egoflex; }"
    assert old_alloc in gov
    gov = gov.replace(old_alloc, C236_PRE.replace("@FG8_SLICE@", fg8_slice()) +
                      "static void *alloc_flex_gpu(size_t bytes, size_t align)\n{\n    (void)align;\n"
                      "    if (bytes == @WORK@u) { c236_allocs++; return c236_fail ? 0 : c236buf; }\n"
                      "    return egoflex;\n}\n")
    decls = KV.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = KV.between("#define PD_DIR", "static const char *pdz_name")
    wide = KV.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    gv_dfg = KV.between("// ---- depth_fg:", "void gv_scan_gate")
    gv_mfg = KV.between("int gv_mvfg_target(", "int gv_scan_only_on(")
    gvc_blk = KV.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    dfix = KV.between("// ---- depthfix:", "// ---- depthfix end")
    fg_tbl = DESC[DESC.index("static uint64_t g_scan_lin_lo"):DESC.index("static inline void fill_pcopy8_table")]
    funcs = KV.fn("mk_t_target") + KV.fn("mv_score") + KV.fn("mv_collect") + wide + KV.fn("mvfg_pick") + KV.fn("mvw_target")
    src = (f"#define C236_ON {on}\n" + KV.macro("PKT3") + h + fg_tbl + KV.macro("PASS_BARRIER") + KV.macro("SET_PASS") +
           decls + pstruct + funcs + gv_dfg + gv_mfg + gvc_blk + dfix + gov + tm + C_BODY).replace("@WORK@", hex(WORK))
    c_path, bc_path = OUT / f"c236_{on}.c", OUT / f"c236_{on}.bc"
    c_path.write_text(src, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O1", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(c_path), "-o", str(bc_path)], check=True)
    return bc_path


NP_C236 = r"""
static int g_cv_c236 = 1;
static uint64_t cv_c236_pool = 0;
#define CV_C236 1
#define CV_C236_WORK_BYTES @WORK@u
static int np_lines = 0;
static void np_logf(const char *fmt, ...) { (void)fmt; np_lines++; }
@NP_C236_FN@
#define MB 0x100000ull
static const uint64_t GRP[NP_NG] = { CV_WEIGHT_OFFSET, CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET, CV_CODE_OFFSET - CV_HISTORY_OFFSET,
                                     CV_DEPTH_A_OFFSET - CV_CODE_OFFSET, CV_POOL_BYTES - CV_DEPTH_A_OFFSET };
int main(void)
{
    static const uint64_t vas[4] = { 0x20ba18000ull, 0x200000000ull, 0x2014b4000ull, 0x203ff8000ull };
    for (int v = 0; v < 4; v++) {
        NpPlan p;
        np_plan_at(&p, vas[v], 32 * MB, GRP);
        ASSERT(p.mask == NP_ALL);
        g_np_tail_st = 0; g_np_scan_end = 0; cv_c236_pool = 0;
        canvas_np_c236(&p, vas[v], 32 * MB);
        uint64_t at = cv_c236_pool - vas[v];
        printf("NPC236 va 0x%llx used 0x%llx -> work at +0x%llx (va 0x%llx), tail from 0x%llx\n", (unsigned long long)vas[v],
               (unsigned long long)p.used, (unsigned long long)at, (unsigned long long)cv_c236_pool,
               (unsigned long long)np_tail_from(p.used));
        ASSERT(cv_c236_pool && !(cv_c236_pool & 0xFFFFull) && at >= p.used && at - p.used < 0x10000u);
        for (int g = 0; g < NP_NG; g++) ASSERT(p.off[g] + p.bytes[g] <= at);   /* after every canvas group */
        ASSERT(at + CV_C236_WORK_BYTES <= 32 * MB);
        /* the motion pairs' tail starts after it (np_tail_from of the io thread) */
        uint64_t tva = 0, tsz = 0, from = np_tail_from(p.used);
        ASSERT(from == at + CV_C236_WORK_BYTES && pp_pool_tail(vas[v], 32 * MB, from, &tva, &tsz));
        ASSERT(tva >= cv_c236_pool + CV_C236_WORK_BYTES && tva + tsz == vas[v] + 32 * MB);
    }
    {   /* no room after the groups: none (FlexibleMemory at the set-up), the tail untouched */
        NpPlan p;
        np_plan_at(&p, 0x200000000ull, 25 * MB, GRP);
        ASSERT(p.mask == NP_ALL);
        g_np_tail_st = 0; g_np_scan_end = 0; cv_c236_pool = 0;
        canvas_np_c236(&p, 0x200000000ull, 25 * MB);
        ASSERT(!cv_c236_pool && g_np_tail_st == 0 && np_tail_from(p.used) == p.used);
    }
    {   /* the tail already given to the motion pairs: none */
        NpPlan p;
        np_plan_at(&p, 0x200000000ull, 32 * MB, GRP);
        g_np_tail_st = 0; g_np_scan_end = 0; cv_c236_pool = 0;
        ASSERT(np_tail_from(p.used) == p.used);
        canvas_np_c236(&p, 0x200000000ull, 32 * MB);
        ASSERT(!cv_c236_pool);
    }
    {   /* the tier off: nothing claimed */
        NpPlan p;
        np_plan_at(&p, 0x200000000ull, 32 * MB, GRP);
        g_np_tail_st = 0; g_np_scan_end = 0; cv_c236_pool = 0; g_cv_c236 = 0;
        canvas_np_c236(&p, 0x200000000ull, 32 * MB);
        ASSERT(!cv_c236_pool && g_np_tail_st == 0);
    }
    printf(g_fail ? "C236 netpool block: FAILED\n" : "C236 netpool block: right after the five groups, the tail after it: ok\n");
    return g_fail;
}
"""


def np_c236_check() -> None:
    import test_netpool as tn  # noqa: E402
    fn = "static void canvas_np_c236(const NpPlan *pl, uint64_t va, uint64_t size)"
    assert fn in MAIN_C, "main.c: canvas_np_c236"
    body = fn + MAIN_C.split(fn, 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    pp = (SRC / "profile_pairs.c").read_text(encoding="utf-8")
    pp_tail = "static " + tn.between(pp, "int pp_pool_tail(", "\n}\n") + "\n}\n"
    core = tn.between(tn.NP_H, "/* netpool core */", "/* end netpool core */")
    core += tn.between(MAIN_C, "/* poolbig core */", "/* end poolbig core */")
    src = (tn.PRELUDE + tn.PH_SHADER_H.replace("#pragma once", "") + tn.PH_CORE + tn.CV_DEFS + pp_tail + core +
           NP_C236.replace("@NP_C236_FN@", body).replace("@WORK@", hex(WORK)))
    OUT.mkdir(parents=True, exist_ok=True)
    c_path, bc_path = OUT / "np_c236.c", OUT / "np_c236.bc"
    c_path.write_text(src, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-w", "-fno-builtin", "-emit-llvm",
                    "-c", str(c_path), "-o", str(bc_path)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc_path)], capture_output=True, text=True)
    print(r.stdout, end="")
    if r.returncode != 0:
        print(r.stderr[-3000:])
        raise SystemExit("test_c236tier: np_c236 exit %d" % r.returncode)


def fg8_slice() -> str:
    return DESC[DESC.index("// work memory layout of mode 8"):DESC.index("#undef WA") + len("#undef WA")] + "\n"


def run(bc: pathlib.Path, args: list[str]) -> str:
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)] + args, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-6000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"test_c236tier: {bc.name} exit {r.returncode}")
    return r.stdout


def main() -> None:
    static_checks()
    np_c236_check()
    off, on = build(0), build(1)
    s0, s1 = run(off, ["scenario"]).strip(), run(on, ["scenario"]).strip()
    print("without the tier:", s0)
    print("tier, override off:", s1)
    assert s0.startswith("SCENARIO frames ") and s0 == s1, "override off must be byte-for-byte the own-flow tiers"
    print("C236 override off: identical DCBs, canvas tables and log: ok")
    print(run(on, []), end="")


if __name__ == "__main__":
    main()
