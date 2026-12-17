#!/usr/bin/env python3
"""camlive gate (CAMLIVE_CARBON.md): why the camera never got trusted on the console in night10 (wave7) and the fixes.

 A. camcb + V# 44-bit VA: cam_refind2 finds ViewProj at distinct offsets in T-1 and T (CUSA00207 +72/+104/+0xf0 dw),
    cam_refind_at finds ViewProj in a single SRT copy for cam_mv follow, and GNM V# word-1 bits 15:12 (MTYPE metadata,
    e.g. 0x3009... / 0x7008...) are masked to 44-bit GPU VA in pm4_vsharp_cb and cam_vsharp_cb.
 B. gvcam watch rotation + cam_mv stage priority: watched bindings without snapshot pairs rotate out after 4 probes
    (gvcam_note_unseen), and CPU-readable VS / PS bindings outrank CS TAA ties when GVCAM_SPLIT_ON() (g_cammv) is active.
 C. cam_mv without depth_fg: cam_mv arms g_zfg_cam while gv_zfg_mbs() stays 0 ("squares" off), gv_zfg_target stops on
    CF.dead, and probe_tick uses GVS_CAM_ONLY_US (2.5 s) instead of ZFG_REFRESH_US (120 s) until gvcam sees gameplay/CBs.
 D. pm4scan EUD cache overflow + partial-pass camera CBs: >32 shared EUD tables (PM4_CAM_TBL_EXT) and >210 shadow EUD
    tables saturating seen_tbl[256] before geometry-pass ring SRTs (CUSA00207: 0 ranked -> ranked 405/405 zdraws), plus
    part_ok >= 10% && >= 16 zdraws so CUSA05571's 14..18% vs:4 256B camera V# is ranked.
 E. SRT full-copy CPU snapshot + cam_mv SRT refind: gvcam_snap_cpu_slot keeps the full <= 2 KB SRT copy when vp_known==1
    (while CAM_KIND_VSHARP stays 64 B) so cam_refind2 reaches 30/30 across shifting SRT offsets, and gv_cam_mv_capture
    skips a CS slot for a trusted VS slot and tracks shifting SRT offsets via cam_refind_at.
 F. evpack 5.8 KB truncation fix: gvevpack.h passes rounds_done=0 on EVP_WAIT -> EVP_A before evp_open_part('A') maps
    g_evp_blk (so EVP_SUB_ROUNDS is not skipped), and evp_wants_scan() keeps gvp_scan active during g_cam_only_scan.
"""
import importlib.util
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("test_camtrust", HERE / "test_camtrust.py")
CT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CT)
T = CT.T
SRC = T.SRC
INC = CT.INC

A_MAIN = CT.A_MAIN[:CT.A_MAIN.index("int main(void)")] + r"""
int main(void)
{
    static uint32_t w0[256], w1[256];
    uint32_t o1 = 0, o0 = 0; uint8_t lay = 9;
    memset(w0, 0, sizeof(w0)); memset(w1, 0, sizeof(w1));
    put_vp(w0, 72, 1.427989, 2.538648, 0.30, 0, 0.05);      /* T-1: the camera at +72 */
    put_vp(w1, 0, 1.427989, 2.538648, 0.32, 1, 0.05);       /* T: a camera-relative copy at +0 ... */
    put_vp(w1, 104, 1.427989, 2.538648, 0.32, 0, 0.05);     /* ... and the world camera at +104 */
    cam_vp_t h[CAM_MAX_HITS];
    int nh = cam_detect_vp(w1, 256, h, CAM_MAX_HITS);
    ASSERT(nh >= 2);
    uint8_t zm = h[0].zmode;
    ASSERT(!cam_refind(w0, 256, w1, 256, 1.427989, 2.538648, zm, &o1, &lay));   /* the old one-offset refind: lost */
    ASSERT(cam_refind2(w0, 256, w1, 256, 1.427989, 2.538648, zm, &o1, &o0, &lay) && o1 == 104 && o0 == 72 && lay == 0);
    ASSERT(!cam_refind2(w0, 256, w1, 256, 0.974278, 1.732050, zm, &o1, &o0, &lay));   /* another FOV */
    memset(w0, 0, sizeof(w0));
    ASSERT(!cam_refind2(w0, 256, w1, 256, 1.427989, 2.538648, zm, &o1, &o0, &lay));   /* T-1 without the camera */
    /* single-copy SRT refind for cam_mv follow: picks world (+104) ahead of camera-relative (+0) */
    uint32_t oa = 0; uint8_t la = 9;
    ASSERT(cam_refind_at(w1, 256, 1.427989, 2.538648, zm, &oa, &la) && oa == 104 && la == 0);
    /* GNM V# word-1 bits 15:12 hold MTYPE metadata (0x3008... / 0x7008...): mask to 44-bit GPU VA */
    uint32_t vs[4] = { 0xc6c48710u, 0x00103008u, 26u, 0x00074facu };   /* stride=16, num_records=26 (416 B), MTYPE=3 */
    uint64_t vb1 = 0, vb2 = 0; uint32_t vsz1 = 0, vcp1 = 0, vsz2 = 0;
    ASSERT(cam_vsharp_cb(vs, &vb1, &vsz1, &vcp1) && vb1 == 0x08c6c48710ull && vsz1 == 416u && vcp1 == 416u);
    ASSERT(pm4_vsharp_cb(vs, &vb2, &vsz2) && vb2 == 0x08c6c48710ull && vsz2 == 416u);
    printf("A refind2 + refind_at + 44-bit V# VA: +72/+104 found (world first), MTYPE bits 15:12 stripped\n");
    printf("DRIVER OK\n");
    return 0;
}
"""

B_MAIN = r"""
#define NB 16
#define CAMB 9
static pm4_frame_t f;
static void make_scan(int rot)
{
    memset(&f, 0, sizeof(f));
    f.draws = 1195;
    for (int i = 0; i < NB; i++) {
        int k = (i + rot) % NB;
        pm4_cam_cb_t *c = &f.cam_cb[i];
        c->base = 0x0201a00000ull + 0x1000u * (uint64_t)k;
        c->bytes = 256; c->flags = PM4_CAMF_VSHARP | PM4_CAMF_VS | PM4_CAMF_RING; c->stage = 0; c->ud_slot = (uint8_t)(k % 15);
        c->tbl_dw = (uint16_t)k; c->zdraws = 200; c->score = 150 - 5 * k;
    }
    f.ncam_cb = NB;
}
static int watched_cam(void)
{
    const gvcam_plan_t *pl = &g_cam_plans[g_cam_plan_i];
    for (int w = 0; w < pl->nwatch; w++) if (GCAM.cand[pl->watch_idx[w]].tbl_dw == CAMB) return 1;
    return 0;
}
int main(void)
{
    memset(&GCAM, 0, sizeof(GCAM));
    int found = -1, probes = 0;
    for (int s = 0; s < 40 && found < 0; s++) {
        make_scan(s * 3);
        gvcam_scan(&f, (uint32_t)s + 11u);
        for (int p = 0; p < 3 && found < 0; p++) {   /* wave7: many probes per scan, no snapshot pair for the watched */
            probes++;
            if (watched_cam()) { found = probes; break; }
            const gvcam_plan_t *pl = &g_cam_plans[g_cam_plan_i];
            int idx[PM4_MAX_CAM_WATCH], nw = pl->nwatch;
            for (int w = 0; w < nw; w++) idx[w] = pl->watch_idx[w];
            for (int w = 0; w < nw; w++) gvcam_note_unseen(&GCAM.cand[idx[w]]);
            gvcam_rebuild_watch();
        }
    }
    ASSERT(found > 0 && found <= 40);
    ASSERT(GCAM.unseen_checks > 0);
    /* With cam_mv (GVCAM_SPLIT_ON == 1), CPU-readable VS/PS bindings outrank CS TAA ties (120+25 > 140) */
    gvcam_cand_t cs_c, vs_c;
    memset(&cs_c, 0, sizeof(cs_c)); memset(&vs_c, 0, sizeof(vs_c));
    cs_c.used = 1; cs_c.stage = CAM_STAGE_CS; cs_c.flags = PM4_CAMF_CS | PM4_CAMF_SRT; cs_c.prefer_gpu = 1; cs_c.score = 140;
    vs_c.used = 1; vs_c.stage = CAM_STAGE_VS; vs_c.flags = PM4_CAMF_VS | PM4_CAMF_SRT; vs_c.prefer_gpu = 0; vs_c.score = 120;
    g_split_on = 0;
    ASSERT(gvcam_cand_prio(&cs_c) > gvcam_cand_prio(&vs_c));
    g_split_on = 1;
    ASSERT(gvcam_cand_prio(&vs_c) > gvcam_cand_prio(&cs_c));
    printf("B unseen rotation + cam_mv VS/PS priority: watched after %d probes (%u unseen checks), VS 120 beats CS 140\n",
           found, GCAM.unseen_checks);
    printf("DRIVER OK\n");
    return 0;
}
"""

D_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, n, p) ((3u << 30) | (((uint32_t)(n) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(p) & 1u))
static uint64_t g_rd[64][2]; static int g_nrd = 0;
static int rd_cb(const void *p, size_t n, void *u)
{
    (void)u; uint64_t a = (uint64_t)(uintptr_t)p;
    for (int i = 0; i < g_nrd; i++) if (a >= g_rd[i][0] && a + n <= g_rd[i][0] + g_rd[i][1]) return 1;
    return 0;
}
static uint64_t clk_cb(void *u) { (void)u; static uint64_t t = 100; return t += 1; }
static uint32_t *emit_z(uint32_t *p, uint64_t zb, uint32_t w, uint32_t h)
{
    uint32_t pitch_tm = w / 8u - 1u, height_tm = h / 8u - 1u, slice_tm = (w * h) / 64u - 1u;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_DB_RENDER_CONTROL; *p++ = 0u;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *p++ = (h << 16) | w;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_PA_SC_WINDOW_SCISSOR_BR; *p++ = (h << 16) | w;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_PA_SC_GENERIC_SCISSOR_BR; *p++ = (h << 16) | w;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_PA_SC_MODE_CNTL_0; *p++ = 0u;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_CB_COLOR_CONTROL; *p++ = 0u;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_CB_TARGET_MASK; *p++ = 0u;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_DB_DEPTH_CONTROL; *p++ = (1u << 1) | (1u << 2) | (4u << 4);
    *p++ = PKT3(0x69, 10, 0); *p++ = CTX_DB_DEPTH_INFO;
    *p++ = 0u; *p++ = 3u | (6u << 20); *p++ = 0u;
    *p++ = (uint32_t)(zb >> 8); *p++ = 0u; *p++ = (uint32_t)(zb >> 8); *p++ = 0u;
    *p++ = pitch_tm | (height_tm << 11); *p++ = slice_tm;
    return p;
}
static uint32_t *emit_vs_ptr(uint32_t *p, uint32_t slot, uint64_t ptr)
{
    *p++ = PKT3(0x76, 3, 0); *p++ = SH_USER_DATA_VS_0 + slot;
    *p++ = (uint32_t)ptr; *p++ = (uint32_t)(ptr >> 32);
    return p;
}
static uint32_t *emit_vs_vsharp(uint32_t *p, uint32_t slot, uint64_t cb_va, uint32_t bytes)
{
    *p++ = PKT3(0x76, 5, 0); *p++ = SH_USER_DATA_VS_0 + slot;
    *p++ = (uint32_t)cb_va;
    *p++ = ((uint32_t)(cb_va >> 32) & 0xFFFu) | (16u << 16);
    *p++ = bytes / 16u;
    *p++ = (4u << 12) | (14u << 15);
    return p;
}
static uint32_t *emit_draw(uint32_t *p)
{
    *p++ = PKT3(0x2D, 2, 0); *p++ = 3u; *p++ = 0u;
    return p;
}
int main(void)
{
    /* Allocate aligned backing memory for EUD tables, camera CBs, and command buffer */
    uint8_t * raw_mem = (uint8_t *)malloc((4u << 20) + 256u);
    uint8_t * mem = (uint8_t *)(((uintptr_t)raw_mem + 255u) & ~(uintptr_t)255u);
    memset(mem, 0, 4u << 20);
    g_rd[0][0] = (uint64_t)(uintptr_t)mem; g_rd[0][1] = 4u << 20; g_nrd = 1;
    uint8_t *srt_pool = mem;                       /* 512 B * 1024 = 512 KB */
    uint8_t *cb_pool  = mem + (512u << 10);        /* 256 B camera V#s */
    uint32_t *dcb     = (uint32_t *)(mem + (1u << 20));

    /* Case 1 (CUSA00207 shape): 220 shadow draws on shadow Z (1024x1024) with 220 distinct EUD SRTs at VS ud=2,
       saturating both cam_tbl_ptr[32] and seen_tbl[256]; then 200 geometry draws on main Z (1920x1080) with fresh
       ring SRTs at VS ud=2 every draw. Before CAMLIVE: 0 geometry zdraws credited -> VS ud=2 SRT not ranked! */
    uint32_t *p = dcb;
    p = emit_z(p, 0x0890000000ull, 1024u, 1024u);
    for (uint32_t d = 0; d < 220u; d++) {
        uint64_t srt = (uint64_t)(uintptr_t)(srt_pool + d * 512u);
        p = emit_vs_ptr(p, 2u, srt);
        p = emit_draw(p);
    }
    p = emit_z(p, 0x08d05f0000ull, 1920u, 1080u);
    for (uint32_t d = 0; d < 200u; d++) {
        uint64_t srt = (uint64_t)(uintptr_t)(srt_pool + (300u + d) * 512u);
        p = emit_vs_ptr(p, 2u, srt);
        if (d < 30u) {   /* Case 2 (CUSA05571 shape): vs:4 256B camera V# bound on 30/200 (15%) of main-Z draws */
            uint64_t cb = (uint64_t)(uintptr_t)(cb_pool + 0u);
            p = emit_vs_vsharp(p, 4u, cb, 256u);
        } else {
            uint64_t cb_other = (uint64_t)(uintptr_t)(cb_pool + 512u);
            p = emit_vs_vsharp(p, 4u, cb_other, 512u);
        }
        p = emit_draw(p);
    }
    static pm4_frame_t f;
    memset(&f, 0, sizeof(f));
    f.mode = PM4_FULL; f.cam_on = 1; f.readable = rd_cb; f.clock = clk_cb; f.max_dwords = 1u << 20;
    pm4_frame_begin(&f);
    pm4_call_begin(&f);
    pm4_walk_entry(&f, dcb, (uint32_t)(p - dcb), 0);
    pm4_rank(&f, 1920u, 1080u);
    ASSERT(f.cam_main_ok && f.cam_main_zdraws == 200u);
    int got_srt = 0, got_vs4 = 0;
    for (uint32_t i = 0; i < f.ncam_cb; i++) {
        const pm4_cam_cb_t *c = &f.cam_cb[i];
        if ((c->flags & PM4_CAMF_SRT) && c->stage == 0u && c->ud_slot == 2u && c->zdraws == 200u) got_srt = 1;
        if ((c->flags & PM4_CAMF_VSHARP) && c->stage == 0u && c->ud_slot == 4u && c->bytes == 256u && c->zdraws == 30u) got_vs4 = 1;
    }
    ASSERT(got_srt && got_vs4);
    free(raw_mem);
    printf("D pm4scan: ring SRT after 220 shadow EUD tables credited 200/200 main-Z draws; 15%% (30/200) vs:4 256B V# ranked\n");
    printf("DRIVER OK\n");
    return 0;
}
"""

E_MAIN = CT.A_MAIN[:CT.A_MAIN.index("int main(void)")] + r"""
int main(void)
{
    static gvcam_cpu_t cpu_blk;
    static camfol_mem_t cfm_blk;
    memset(&cpu_blk, 0, sizeof(cpu_blk));
    memset(&cfm_blk, 0, sizeof(cfm_blk));
    memset(&GCAM, 0, sizeof(GCAM));
    memset(&CF, 0, sizeof(CF));
    g_gcc = &cpu_blk;
    g_cfm = &cfm_blk;
    g_cammv = 1;

    /* Prepare a 512B SRT buffer and a 512B V# buffer in readable host memory */
    static uint32_t srt_buf[128], vsh_buf[128];
    memset(srt_buf, 0, sizeof(srt_buf));
    memset(vsh_buf, 0, sizeof(vsh_buf));
    put_vp(srt_buf, 104, 1.427989, 2.538648, 0.25, 0, 0.05);   /* ViewProj moved from off_dw=72 to +104 in this SRT! */
    put_vp(vsh_buf, 16, 1.427989, 2.538648, 0.25, 0, 0.05);

    gvcam_plan_t pl;
    memset(&pl, 0, sizeof(pl));
    pl.nwatch = 2;
    /* Slot 0: CAM_KIND_SRT with vp_known=1 at old off_dw=72 -> must STILL copy full 512 B so cam_refind2 sees +104! */
    pl.watch[0].kind = CAM_KIND_SRT; pl.watch[0].stage = CAM_STAGE_VS;
    pl.vp_known[0] = 1; pl.off_dw[0] = 72; pl.prev_dw[0] = -1; pl.bytes[0] = 512;
    /* Slot 1: CAM_KIND_VSHARP with vp_known=1 at off_dw=16 -> keeps fast 64 B slice copy */
    pl.watch[1].kind = CAM_KIND_VSHARP; pl.watch[1].stage = CAM_STAGE_VS;
    pl.vp_known[1] = 1; pl.off_dw[1] = 16; pl.prev_dw[1] = -1; pl.bytes[1] = 512;

    GCAM.slot_nwatch[0][0] = 2;
    GCAM.slot_va[0][0][0] = (uint64_t)(uintptr_t)srt_buf; GCAM.slot_bytes[0][0][0] = 512;
    GCAM.slot_va[0][0][1] = (uint64_t)(uintptr_t)vsh_buf; GCAM.slot_bytes[0][0][1] = 512;
    gvcam_snap_cpu_slot(0, 0, &pl);
    ASSERT(GCAM.slot_cpu_copied[0][0][0] == 512u && GCAM.slot_cpu_bytes[0][0][0] == 512u);
    ASSERT(GCAM.slot_cpu_copied[0][0][1] == 64u);

    /* gv_cam_mv_capture: slot 0 is a trusted CS candidate, slot 1 is a trusted VS SRT candidate whose ViewProj
       shifts from +72 (frame 10) to +104 (frame 11). Must skip CS without dying and produce valid h[16]! */
    memset(&pl, 0, sizeof(pl));
    pl.nwatch = 2;
    pl.watch_idx[0] = 0; pl.vp_known[0] = 1; pl.flags[0] = PM4_CAMF_CS | PM4_CAMF_SRT;
    pl.watch[0].stage = CAM_STAGE_CS; pl.watch[0].kind = CAM_KIND_SRT; pl.prefer_gpu[0] = 1;
    GCAM.cand[0].used = 1; GCAM.cand[0].tr.trusted = 1;

    pl.watch_idx[1] = 1; pl.vp_known[1] = 1; pl.flags[1] = PM4_CAMF_VS | PM4_CAMF_SRT;
    pl.watch[1].stage = CAM_STAGE_VS; pl.watch[1].kind = CAM_KIND_SRT;
    pl.base[1] = (uint64_t)(uintptr_t)srt_buf; pl.bytes[1] = 512; pl.off_dw[1] = 72; pl.prev_dw[1] = -1;
    GCAM.cand[1].used = 1; GCAM.cand[1].tr.trusted = 1;
    GCAM.cand[1].fx = 1.427989f; GCAM.cand[1].fy = 2.538648f;

    cam_vp_t h0[CAM_MAX_HITS];
    int nh0 = cam_detect_vp(srt_buf, 128, h0, CAM_MAX_HITS);
    ASSERT(nh0 >= 1);
    GCAM.cand[1].zmode = h0[0].zmode;
    GCAM.trusted_any = 1;
    g_cam_plans[0] = pl; g_cam_plans[1] = pl; g_cam_plan_i = 0;

    memset(srt_buf, 0, sizeof(srt_buf));
    put_vp(srt_buf, 72, 1.427989, 2.538648, 0.20, 0, 0.05);    /* seq 10: ViewProj at +72 */
    float hom[16] = {0};
    ASSERT(!gv_cam_mv_capture(10u, hom) && !CF.dead && CF.ok == 1);   /* first frame primes CF.vp */
    memset(srt_buf, 0, sizeof(srt_buf));
    put_vp(srt_buf, 104, 1.427989, 2.538648, 0.25, 0, 0.05);   /* seq 11: ViewProj shifted to +104! */
    ASSERT(gv_cam_mv_capture(11u, hom) == 1 && !CF.dead && CF.used == 1);
    printf("E SRT full 512B CPU snapshot (V# stays 64B) + cam_mv skips CS slot and follows +72 -> +104 SRT shift\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_a() -> None:
    out = T.run_c("camlive_a", INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + A_MAIN)
    print([x for x in out.splitlines() if x.startswith("A ")][0])


def part_b() -> None:
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    head = g[g.index("#define GVCAM_CTL_SZ"):g.index("static void gvcam_say(")]
    fns = "".join(T.cut_fn(g, h) for h in ("static void gvcam_plan_publish(", "static void gvcam_note_empty(",
                                            "static void gvcam_moved(", "static void gvcam_note_unseen(",
                                            "static int gvcam_cand_prio(", "static int gvcam_camz_age(",
                                            "static void gvcam_rebuild_watch(", "static void gvcam_scan("))
    drv = (INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + CT.B_PRE +
           "static int g_split_on = 0;\n#define GVCAM_SPLIT_ON() g_split_on\n" + head +
           "#define GVCAM_CAMZ_EXPIRE 3u\n#define GVCAM_UNSEEN_MAX 4u\n" + fns + B_MAIN)
    out = T.run_c("camlive_b", drv)
    print([x for x in out.splitlines() if x.startswith("B ")][0])


def part_c() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    cf = (SRC / "camfollow.h").read_text(encoding="utf-8")
    cl = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    assert "int gv_zfg_mbs(void) { return g_scan_mbs && !g_zfg_cam; }" in gv
    assert "if (g_gvscan && !g_scan_mbs && !g_cammv && __atomic_load_n(&g_mv_done" in gv
    assert "if (g_zfg_cam && CF.dead) return 0;" in gv
    assert "int cam_need = g_zfg_cam && g_camcb" in gv and "(g_cam_only_scan || cam_need) ? GVS_CAM_ONLY_US" in gv
    i = cf.index("if (g_cammv && !g_zfg) {")
    assert "g_zfg = 1;" in cf[i:i + 300] and "g_zfg_cam = 1;" in cf[i:i + 300]
    assert "if (!gv_zfg_mbs()) zf[1] = 0u;" in cl, "depth_mbs must exit when gv_zfg_mbs is 0"
    assert "gv_cam_mv_capture(seq, camh) && zread" in cl
    print("C cam_mv without depth_fg: depth_mbs off, CF.dead drops depth, cam_need avoids 120 s ZFG_REFRESH_US stall")


def part_d() -> None:
    out = T.run_c("camlive_d", INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n' + D_MAIN)
    print([x for x in out.splitlines() if x.startswith("D ")][0])


def part_e() -> None:
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    cf = (SRC / "camfollow.h").read_text(encoding="utf-8")
    head = g[g.index("#define GVCAM_CTL_SZ"):g.index("static void gvcam_say(")]
    snap_fn = T.cut_fn(g, "static void gvcam_snap_cpu_slot(")
    plan_rd = T.cut_fn(g, "static void gvcam_plan_read(")
    trk_fn = T.cut_fn(g, "static void gvcam_trk_pick(")
    cf_defs = cf[cf.index("#define CF_WALK_US"):cf.index("void gv_cam_mv_load(")]
    cf_fns = "".join(T.cut_fn(cf, h) for h in ("static void camfol_die(", "static int camfol_on(", "int gv_cam_mv_capture("))
    pre = r"""
#define PROT_CPU_READ 1u
#define MEM_WB_ONION  2u
static int g_cammv = 1, g_cammv_conf = 0, g_zfg = 1, g_zfg_cam = 1, g_scan_mbs = 0;
static uint32_t g_lock = 0;
static uintptr_t g_hm0 = 0, g_hm1 = 0;
static int mem_ok(uintptr_t a, size_t n, uint32_t flg) { (void)flg; return g_hm0 ? (a >= g_hm0 && a + n <= g_hm1) : (a >= 0x10000u); }
static int pm4_readable(const void *p, size_t n, void *u) { (void)u; return mem_ok((uintptr_t)p, n, 0); }
static int pm4_readable_fresh(const void *p, size_t n, void *u) { return pm4_readable(p, n, u); }
static uintptr_t pm4_region_end(const void *p, void *u) { (void)p; (void)u; return 0; }   /* 0: region unknown */
static uint64_t pm4_clock(void *u) { (void)u; static uint64_t t = 10; return t++; }
static void lg(const char *fmt, ...) { (void)fmt; }
"""
    post = """
static uint8_t fake_gcm[2 * 1024 * 1024];
#undef GVCAM_CB
#define GVCAM_CB(b, s, w) (fake_gcm + ((b) * 8 + (s) * 4 + (w)) * 4096)
static void gvcam_depth_snap(gvcam_zsnap_t *z) { memset(z, 0, sizeof(*z)); }
"""
    drv = (INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + CT.B_PRE + pre +
           head + post + plan_rd + trk_fn + snap_fn + cf_defs + cf_fns + E_MAIN)
    out = T.run_c("camlive_e", drv)
    print([x for x in out.splitlines() if x.startswith("E ")][0])


def part_f() -> None:
    ge = (SRC / "gvevpack.h").read_text(encoding="utf-8")
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    assert "static int evp_wants_scan(void)" in ge
    assert "if (!g_cam_only_scan || evp_wants_scan()) gvp_scan(f);" in gv
    # Compile the actual rounds_done expression from gvevpack.h against evpack.h and verify EVP_WAIT -> EVP_A
    rd_line = [ln.strip() for ln in ge.splitlines() if "in.rounds_done =" in ln][0]
    code = INC + '#include "evpack.h"\n' + f"""
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)
typedef struct {{ int (*rounds_done)(void); }} fake_evo_t;
static int fake_rd(void) {{ return 0; }}
int main(void)
{{
    evp_t EVP; evp_in_t in;
    void *g_evp_blk = NULL;   /* NULL before evp_open_part('A') maps the writer block! */
    fake_evo_t evo = {{ fake_rd }}, *g_evo = &evo;
    evp_init(&EVP, 1, 0, 0);
    memset(&in, 0, sizeof(in));
    in.now = 5000000ull; in.gameplay = 1;
    {rd_line}
    uint32_t a = evp_step(&EVP, &in);
    ASSERT(a == (EVP_DO_OPEN_A | EVP_DO_ROUNDS) && EVP.st == EVP_A && EVP.sub == EVP_SUB_ROUNDS);
    printf("F evpack: EVP_WAIT -> EVP_A enters EVP_SUB_ROUNDS (no 5.8 KB skip), evp_wants_scan keeps gvp_scan live\\n");
    printf("DRIVER OK\\n");
    return 0;
}}
"""
    out = T.run_c("camlive_f", code)
    print([x for x in out.splitlines() if x.startswith("F ")][0])


G_MAIN = r"""
#include <windows.h>
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uint64_t g_rd2[4][2];
static int g_nrd2 = 0;
static int g_ok(const void *p, size_t n, void *u)
{
    (void)u; uint64_t a = (uint64_t)(uintptr_t)p;
    for (int i = 0; i < g_nrd2; i++) if (a >= g_rd2[i][0] && a + n <= g_rd2[i][0] + g_rd2[i][1]) return 1;
    return 0;
}
static uint64_t g_clk(void *u) { (void)u; static uint64_t t = 1; return t++; }
static uint32_t pkt3(uint32_t op, uint32_t nb) { return 0xC0000000u | (((nb - 1u) & 0x3FFFu) << 16) | (op << 8); }

int main(void)
{
    /* CUSA05571 regression:
     * 1) CPU .text subroutine pointer < 0x10000000 and unaligned SGPR pair must NOT enter cam_cb as SRT / CSTAA.
     * 2) 512B EUD descriptor table holding >= 2 V#/T#s gets PM4_CAMF_EUDTBL (score 75) below inline 256B V# (score 90). */
    static pm4_frame_t f;
    memset(&f, 0, sizeof(f));
    uint8_t *raw = (uint8_t *)malloc((2u << 20) + 256u);
    uint8_t *mem = (uint8_t *)(((uintptr_t)raw + 255u) & ~(uintptr_t)255u);
    memset(mem, 0, 2u << 20);
    ASSERT((uint64_t)(uintptr_t)mem >= 0x10000000ull && (uint64_t)(uintptr_t)mem < (1ull << 44));
    g_rd2[g_nrd2][0] = (uint64_t)(uintptr_t)mem; g_rd2[g_nrd2][1] = 2u << 20; g_nrd2++;

    void *low_p = NULL;
    for (uintptr_t try_a = 0x02000000u; try_a < 0x0F000000u && !low_p; try_a += 0x00800000u)
        low_p = VirtualAlloc((void *)try_a, 65536u, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    ASSERT(low_p != NULL && (uint64_t)(uintptr_t)low_p < 0x10000000ull);
    memset(low_p, 0, 65536u);
    g_rd2[g_nrd2][0] = (uint64_t)(uintptr_t)low_p; g_rd2[g_nrd2][1] = 65536u; g_nrd2++;
    uint64_t low_va = (uint64_t)(uintptr_t)low_p;

    uint32_t *eud_a = (uint32_t *)(mem + 0x0000u);
    uint32_t *eud_b = (uint32_t *)(mem + 0x1000u);
    uint64_t va_a   = (uint64_t)(uintptr_t)(mem + 0x2000u);
    uint64_t va_b   = (uint64_t)(uintptr_t)(mem + 0x3000u);
    uint64_t unal   = (uint64_t)(uintptr_t)(mem + 0x4008u);   /* 8B-aligned but NOT 16B-aligned */
    uint32_t *dcb   = (uint32_t *)(mem + 0x10000u);

    uint32_t vsh0[4] = { (uint32_t)va_a, ((uint32_t)(va_a >> 32) & 0xFFFu) | (16u << 16), 16u, (4u << 12) | (14u << 15) };
    uint32_t vsh1[4] = { (uint32_t)va_b, ((uint32_t)(va_b >> 32) & 0xFFFu) | (16u << 16), 16u, (4u << 12) | (14u << 15) };
    uint32_t tsh0[8] = { (uint32_t)(0x08aac30000ull >> 8), (4u << 20) | (7u << 26), 1919u | (1079u << 14),
                         (9u << 28) | (6u << 20), (2047u << 13), 0u, 0u, 0u };
    memcpy(&eud_a[8], tsh0, 32); memcpy(&eud_a[16], tsh0, 32);
    memcpy(&eud_b[8], tsh0, 32); memcpy(&eud_b[16], tsh0, 32);

    uint32_t *w = dcb;
    uint32_t ptm = 2048u / 8u - 1u, htm = 1152u / 8u - 1u, stm = (2048u * 1152u) / 64u - 1u;
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_DB_RENDER_CONTROL; *w++ = 0u;
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_PA_SC_WINDOW_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_PA_SC_GENERIC_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_PA_SC_MODE_CNTL_0; *w++ = 0u;
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_CB_COLOR_CONTROL; *w++ = 0u;
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_CB_TARGET_MASK; *w++ = 0u;
    *w++ = pkt3(0x69u, 2u); *w++ = CTX_DB_DEPTH_CONTROL; *w++ = 6u | (4u << 4);
    *w++ = pkt3(0x69u, 10u); *w++ = CTX_DB_DEPTH_INFO;
    *w++ = 0u; *w++ = 3u | (6u << 20); *w++ = 0u;
    *w++ = (uint32_t)(0x08aac30000ull >> 8); *w++ = 0u; *w++ = (uint32_t)(0x08aac30000ull >> 8); *w++ = 0u;
    *w++ = ptm | (htm << 11); *w++ = stm;

    uint64_t p_ea = (uint64_t)(uintptr_t)eud_a, p_eb = (uint64_t)(uintptr_t)eud_b;
    for (int d = 0; d < 100; d++) {
        uint64_t pe = (d & 1) ? p_eb : p_ea;
        *w++ = pkt3(0x76u, 3u); *w++ = SH_USER_DATA_VS_0 + 0u; *w++ = (uint32_t)pe; *w++ = (uint32_t)(pe >> 32);
        *w++ = pkt3(0x76u, 3u); *w++ = SH_USER_DATA_PS_0 + 4u; *w++ = (uint32_t)low_va; *w++ = (uint32_t)(low_va >> 32);
        *w++ = pkt3(0x76u, 3u); *w++ = SH_USER_DATA_PS_0 + 6u; *w++ = (uint32_t)unal; *w++ = (uint32_t)(unal >> 32);
        if (d < 35) {
            const uint32_t *cv = (d & 1) ? vsh1 : vsh0;
            *w++ = pkt3(0x76u, 5u); *w++ = SH_USER_DATA_VS_0 + 4u;
            *w++ = cv[0]; *w++ = cv[1]; *w++ = cv[2]; *w++ = cv[3];
        } else {
            *w++ = pkt3(0x76u, 5u); *w++ = SH_USER_DATA_VS_0 + 4u; *w++ = 0u; *w++ = 0u; *w++ = 0u; *w++ = 0u;
        }
        *w++ = pkt3(0x2Du, 2u); *w++ = 3u; *w++ = 0u;
    }

    f.mode = PM4_FULL; f.cam_on = 1; f.readable = g_ok; f.clock = g_clk; f.max_dwords = 1u << 20;
    pm4_frame_begin(&f);
    pm4_call_begin(&f);
    ASSERT(pm4_walk_entry(&f, dcb, (uint32_t)(w - dcb), 0) == PM4_OK);
    pm4_rank(&f, 1920, 1080);

    for (uint32_t i = 0; i < f.ncam_cb; i++)
        ASSERT(f.cam_cb[i].base != low_va && f.cam_cb[i].base != unal);
    ASSERT(f.ncam_cb >= 2u);
    /* Rank #0 must be the vs:4:65535 256B V# (score 90), ahead of the vs:0 EUD descriptor table (score 75)! */
    ASSERT(f.cam_cb[0].stage == 0u && f.cam_cb[0].ud_slot == 4u && f.cam_cb[0].tbl_dw == 0xFFFFu);
    ASSERT(f.cam_cb[0].bytes == 256u && f.cam_cb[0].score > f.cam_cb[1].score);
    printf("G CUSA05571: low <256MB & unaligned SRT rejected, EUD descriptor table demoted below vs:4 256B ring V#\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_g() -> None:
    out = T.run_c("camlive_g", INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n' + G_MAIN)
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    gc = (SRC / "gvcam.h").read_text(encoding="utf-8")
    gu_fn = T.cut_fn(gv, "static void gvs_cam_giveup(")
    assert "cam_on ? PM4_RS_PIECES_MAX : PM4_RS_PIECES" in gu_fn, "gvs_cam_giveup must use PM4_RS_PIECES_MAX (64)"
    rs_fn = T.cut_fn(gc, "static void gvcam_resolve_slot(")
    assert "budget_us = 2500u" in rs_fn, "gvcam_resolve_slot watch budget must reach geometry draws after shadows"
    print([x for x in out.splitlines() if x.startswith("G ")][0])


H_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)

static void put_vp_h(uint32_t *w, uint32_t off_dw, double fx, double fy, double yaw, int crel)
{
    double c = cos(yaw), s = sin(yaw);
    double px = crel ? 0.0 : 14.0, py = crel ? 0.0 : 3.5, pz = crel ? 0.0 : -22.0;
    double tx = -(c * px + s * pz), ty = -py, tz = -(-s * px + c * pz);
    float m[16] = {0};
    m[0] = (float)(fx * c);    m[2] = (float)(fx * s);   m[3] = (float)(fx * tx);
    m[5] = (float)fy;                                    m[7] = (float)(fy * ty);
    m[8] = (float)(1.01 * -s); m[10] = (float)(1.01 * c); m[11] = (float)(1.01 * tz - 0.1);
    m[12] = (float)(-s);       m[14] = (float)c;          m[15] = (float)tz;
    memcpy(w + off_dw, m, 64);
}
static uint32_t pkt3_h(uint32_t op, uint32_t nb) { return 0xC0000000u | (((nb - 1u) & 0x3FFFu) << 16) | (op << 8); }

int main(void)
{
    static gvcam_cpu_t cpu_blk;
    static camfol_mem_t cfm_blk;
    memset(&cpu_blk, 0, sizeof(cpu_blk));
    memset(&cfm_blk, 0, sizeof(cfm_blk));
    memset(&GCAM, 0, sizeof(GCAM));
    memset(&CF, 0, sizeof(CF));
    g_gcc = &cpu_blk;
    g_cfm = &cfm_blk;
    g_cammv = 1;

    /* H1 (CUSA00207): 400-draw Z-prepass (Z_WRITE=1) + 22-draw (5.5%) forward pass (Z_ENABLE=1, Z_WRITE=0)
     * binding VS SGPRs via 0x76 (SET_SH_REG, as in wave8 CUSA00207) with 3 ring 416B V#s: #0 empty, #1 cam_rel, #2 WORLD VP! */
    static pm4_frame_t f, fw;
    uint8_t *hraw = (uint8_t *)malloc((2u << 20) + 256u);
    uint8_t *hmem = (uint8_t *)(((uintptr_t)hraw + 255u) & ~(uintptr_t)255u);
    memset(hmem, 0, 2u << 20);
    g_hm0 = (uintptr_t)hmem; g_hm1 = g_hm0 + (2u << 20);
    ASSERT((uint64_t)(uintptr_t)hmem < (1ull << 44));
    uint32_t *cb0 = (uint32_t *)(hmem + 0x0000u);
    uint32_t *cb1 = (uint32_t *)(hmem + 0x1000u);
    uint32_t *cb2 = (uint32_t *)(hmem + 0x2000u);
    uint32_t *dcb = (uint32_t *)(hmem + 0x10000u);
    memset(&f, 0, sizeof(f)); memset(&fw, 0, sizeof(fw));
    put_vp_h(cb1, 0, 1.4280, 2.5386, 0.15, 1);   /* draw #1: cam_rel */
    put_vp_h(cb2, 76, 1.4280, 2.5386, 0.15, 0);  /* draw #2: WORLD ViewProj at +76 dw! */

    uint64_t v2 = (uint64_t)(uintptr_t)cb2;

    uint32_t *w = dcb;
    uint32_t ptm = 2048u / 8u - 1u, htm = 1152u / 8u - 1u, stm = (2048u * 1152u) / 64u - 1u;
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_DB_RENDER_CONTROL; *w++ = 0u;
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_PA_SC_WINDOW_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_PA_SC_GENERIC_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_PA_SC_MODE_CNTL_0; *w++ = 0u;
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_CB_COLOR_CONTROL; *w++ = 0u;
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_CB_TARGET_MASK; *w++ = 0u;
    *w++ = pkt3_h(0x69u, 10u); *w++ = CTX_DB_DEPTH_INFO;
    *w++ = 0u; *w++ = 3u | (6u << 20); *w++ = 0u;
    *w++ = (uint32_t)(0x08d05f0000ull >> 8); *w++ = 0u; *w++ = (uint32_t)(0x08d05f0000ull >> 8); *w++ = 0u;
    *w++ = ptm | (htm << 11); *w++ = stm;
    /* Z-prepass: 400 draws with Z_ENABLE=1, Z_WRITE_ENABLE=1 (dc = 6) */
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_DB_DEPTH_CONTROL; *w++ = 6u | (2u << 4);
    for (int d = 0; d < 400; d++) { *w++ = pkt3_h(0x2Du, 2u); *w++ = 3u; *w++ = 0u; }

    /* Shading pass: 22 draws (5.5% of 400) with Z_ENABLE=1, Z_WRITE_ENABLE=0 (dc = 2)! */
    *w++ = pkt3_h(0x69u, 2u); *w++ = CTX_DB_DEPTH_CONTROL; *w++ = 2u | (3u << 4);
    uint64_t vas[2] = { (uint64_t)(uintptr_t)cb0, (uint64_t)(uintptr_t)cb1 };
    for (int d = 0; d < 2; d++) {
        uint64_t vd = vas[d];
        *w++ = pkt3_h(0x76u, 5u); *w++ = SH_USER_DATA_VS_0 + 4u;
        *w++ = (uint32_t)vd; *w++ = ((uint32_t)(vd >> 32) & 0xFFFu) | (16u << 16);
        *w++ = 26u; *w++ = (4u << 12) | (14u << 15);
        *w++ = pkt3_h(0x2Du, 2u); *w++ = 3u; *w++ = 0u;
    }
    /* Remaining 20 draws bind vs:4 via opcode 0x76 (SET_SH_REG, real CUSA00207 packet) pointing to cb2 (WORLD VP) */
    *w++ = pkt3_h(0x76u, 5u); *w++ = SH_USER_DATA_VS_0 + 4u;
    *w++ = (uint32_t)v2; *w++ = ((uint32_t)(v2 >> 32) & 0xFFFu) | (16u << 16);
    *w++ = 26u; *w++ = (4u << 12) | (14u << 15);
    for (int d = 0; d < 20; d++) { *w++ = pkt3_h(0x2Du, 2u); *w++ = 3u; *w++ = 0u; }
    uint32_t ndw_dcb = (uint32_t)(w - dcb);

    f.mode = PM4_FULL; f.cam_on = 1; f.readable = pm4_readable; f.clock = pm4_clock; f.max_dwords = 1u << 20;
    pm4_frame_begin(&f); pm4_call_begin(&f);
    ASSERT(pm4_walk_entry(&f, dcb, ndw_dcb, 0) == PM4_OK);
    pm4_rank(&f, 1920, 1080);
    ASSERT(f.ncam_cb == 1u && f.cam_cb[0].stage == 0u && f.cam_cb[0].ud_slot == 4u && f.cam_cb[0].bytes == 416u);
    ASSERT(f.cam_cb[0].zdraws == 22u && (f.cam_cb[0].flags & PM4_CAMF_RING));

    /* Resolve watch on Z_WRITE=0 shading draws: must collect alt_base[] and pick cb2 (WORLD) over cb0 (empty) & cb1 (cam_rel) */
    fw.mode = PM4_TRACK; fw.watch_only = 1; fw.readable = pm4_readable; fw.clock = pm4_clock; fw.max_dwords = 1u << 20;
    fw.trk_on = 1; fw.trk_desc = f.rt[0].d; fw.trk_ordinal = 0;
    fw.ncam_watch = 1;
    fw.cam_watch[0].stage = 0; fw.cam_watch[0].ud_slot = 4; fw.cam_watch[0].kind = 0;
    fw.cam_watch[0].tbl_dw = 0xFFFFu; fw.cam_watch[0].exp_bytes = 416u;
#ifdef PM4_CAM_ALT_MAX
    fw.cam_watch[0].max_alt = PM4_CAM_ALT_MAX;
#endif
    pm4_frame_begin(&fw); pm4_call_begin(&fw);
    ASSERT(pm4_walk_entry(&fw, dcb, ndw_dcb, 0) == PM4_OK);
    ASSERT(fw.cam_watch[0].found == 1u);

    gvcam_plan_t pl;
    memset(&pl, 0, sizeof(pl));
    pl.nwatch = 1; pl.watch[0] = fw.cam_watch[0]; pl.bytes[0] = 416u; pl.flags[0] = f.cam_cb[0].flags;
    GCAM.slot_nwatch[0][0] = 1;
    GCAM.slot_va[0][0][0] = fw.cam_watch[0].resolved_base;
    GCAM.slot_bytes[0][0][0] = fw.cam_watch[0].resolved_bytes;
#ifdef PM4_CAM_ALT_MAX
    ASSERT(fw.cam_watch[0].nalt >= 2u);
    GCAM.slot_nalt[0][0][0] = fw.cam_watch[0].nalt;
    for (uint32_t a = 0; a < fw.cam_watch[0].nalt; a++) {
        GCAM.slot_alt_va[0][0][0][a] = fw.cam_watch[0].alt_base[a];
        GCAM.slot_alt_bytes[0][0][0][a] = fw.cam_watch[0].alt_bytes[a];
    }
#endif
    gvcam_snap_cpu_slot(0, 0, &pl);
    ASSERT(GCAM.slot_va[0][0][0] == v2 && GCAM.slot_cpu_copied[0][0][0] == 416u);

    /* H2: PM4_CAMF_RING V# with vp_known=1 copies full 416B and gv_cam_mv_capture tracks +76 -> +0 dw shift */
    pl.vp_known[0] = 1u; pl.off_dw[0] = 76u; pl.prev_dw[0] = -1; pl.base[0] = v2;
    pl.watch_idx[0] = 0;
    GCAM.slot_cpu_copied[0][0][0] = 0;
    gvcam_snap_cpu_slot(0, 0, &pl);
    ASSERT(GCAM.slot_cpu_copied[0][0][0] == 416u);

    cam_vp_t h2[4];
    ASSERT(cam_detect_vp(cb2, 104, h2, 4) >= 1 && !h2[0].cam_rel);
    GCAM.cand[0].used = 1; GCAM.cand[0].tr.trusted = 1;
    GCAM.cand[0].fx = 1.4280f; GCAM.cand[0].fy = 2.5386f; GCAM.cand[0].zmode = h2[0].zmode;
    GCAM.trusted_any = 1;
    pl.need_watch = 0u;
    g_cam_plans[0] = pl; g_cam_plans[1] = pl; g_cam_plan_i = 0;
    float hom[16] = {0};
    ASSERT(!gv_cam_mv_capture(20u, hom) && !CF.dead && CF.ok == 1);
    memset(cb2, 0, 416);
    put_vp_h(cb2, 0, 1.4280, 2.5386, 0.22, 0);   /* next frame: WORLD ViewProj moved to +0 dw inside 416B ring V#! */
    ASSERT(gv_cam_mv_capture(21u, hom) == 1 && !CF.dead && CF.used == 1);

    /* H3: Untrusted false matrix hitting 2 GVCAM RESETs (2 * CAM_BAD_RESET bad checks) is marked dead=1, vp_known=0, and banned */
    memset(&GCAM, 0, sizeof(GCAM));
    GCAM.ncand = 2;
    gvcam_cand_t *c = &GCAM.cand[0];
    c->used = 1; c->base = v2; c->bytes = 416; c->stage = 0; c->ud_slot = 6; c->tbl_dw = 4; c->kind = 0;
    c->vp_known = 1; c->pair_checked = 1; c->off_dw = 0; c->prev_dw = -1; c->score = 120;
    c->layout = h2[0].layout; c->zmode = h2[0].zmode; c->fx = 1.4280f; c->fy = 2.5386f;
    GCAM.cand[1].used = 1; GCAM.cand[1].base = v2 + 0x1000ull; GCAM.cand[1].bytes = 416;
    GCAM.cand[1].stage = 0; GCAM.cand[1].ud_slot = 4; GCAM.cand[1].tbl_dw = 0xFFFFu; GCAM.cand[1].score = 90;
    static uint32_t bad0[104], bad1[104];
    memset(bad0, 0, sizeof(bad0)); memset(bad1, 0, sizeof(bad1));
    put_vp_h(bad0, 0, 1.4280, 2.5386, 0.00, 0);
    put_vp_h(bad1, 0, 1.4280, 2.5386, -0.05, 0);  /* opposite yaw vs y0->y1 motion -> bad check! */
    memcpy(g_gcc->cb_cpu[0][0][0], bad0, 416);
    memcpy(g_gcc->cb_cpu[0][1][0], bad1, 416);
    GCAM.slot_nwatch[0][0] = GCAM.slot_nwatch[0][1] = 1;
    GCAM.slot_watch_idx[0][0][0] = GCAM.slot_watch_idx[0][1][0] = 0;
    GCAM.slot_cpu_mask[0][0] = GCAM.slot_cpu_mask[0][1] = 1u;
    GCAM.slot_cpu_bytes[0][0][0] = GCAM.slot_cpu_bytes[0][1][0] = 416u;
    static uint8_t y_grid0[80 * 45], y_grid1[80 * 45];
    static float z_grid[480 * 45 * 2];
    for (int cy = 0; cy < 45; cy++)
        for (int cx = 0; cx < 80; cx++)
            y_grid0[cy * 80 + cx] = (uint8_t)(128.0 + 100.0 * sin(cx * 0.18) * cos(cy * 0.22));
    for (int cy = 0; cy < 45; cy++)
        for (int cx = 0; cx < 80; cx++)
            y_grid1[cy * 80 + cx] = (uint8_t)(128.0 + 100.0 * sin((cx - 1) * 0.18) * cos(cy * 0.22));
    for (int i = 0; i < 480 * 45 * 2; i += 2) { z_grid[i] = 0.5f; z_grid[i + 1] = 0.5f; }
    for (int r = 0; r < 2 * (int)CAM_BAD_RESET && !c->dead; r++)
        gvcam_eval_grids(0, y_grid0, y_grid1, z_grid, 0, 80, 45, "test");
    ASSERT(c->dead == 1u && c->vp_known == 0u && GCAM.nwatch == 1 && g_cam_plans[g_cam_plan_i].watch_idx[0] == 1);
    ASSERT(cam_ban_is(&GCAM.ban, cam_bind_key(c->stage, c->kind, c->ud_slot, c->tbl_dw, c->bytes)));

    printf("H CUSA00207: Z_WRITE=0 5.5%% + 0x76 SET_SH_REG + multi-draw WORLD pick + 416B ring V# +76->+0dw + 2x RESET ban\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_h() -> None:
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    cf = (SRC / "camfollow.h").read_text(encoding="utf-8")
    head = g[g.index("#define GVCAM_CTL_SZ"):g.index("static void gvcam_say(")]
    fns = "".join(T.cut_fn(g, h) for h in (
        "static void gvcam_plan_publish(", "static void gvcam_plan_read(", "static void gvcam_trk_pick(",
        "static void gvcam_note_empty(", "static void gvcam_moved(", "static void gvcam_note_unseen(",
        "static int gvcam_cand_prio(", "static int gvcam_camz_age(", "static void gvcam_rebuild_watch(",
        "static void gvcam_snap_cpu_slot(", "static void gvcam_eval_grids("))
    cf_defs = cf[cf.index("#define CF_WALK_US"):cf.index("void gv_cam_mv_load(")]
    cf_fns = "".join(T.cut_fn(cf, h) for h in ("static void camfol_die(", "static int camfol_on(", "int gv_cam_mv_capture("))
    pre = r"""
#include <math.h>
#define PROT_CPU_READ 1u
#define MEM_WB_ONION  2u
#define GVCAM_CAMZ_EXPIRE 3u
#define GVCAM_UNSEEN_MAX 4u
static int g_split_on = 0;
#define GVCAM_SPLIT_ON() g_split_on
enum { VN_CAM = 1 };
static uint32_t g_dw = 1920, g_dh = 1080;
static int g_cammv = 1, g_cammv_conf = 0, g_zfg = 1, g_zfg_cam = 1, g_scan_mbs = 0;
static char g_gvc_cam[160];
static int g_gvc_cam_dirty = 0;
static uint32_t g_lock = 0;
static uintptr_t g_hm0 = 0, g_hm1 = 0;
static int mem_ok(uintptr_t a, size_t n, uint32_t flg) { (void)flg; return g_hm0 ? (a >= g_hm0 && a + n <= g_hm1) : (a >= 0x10000u); }
static int pm4_readable(const void *p, size_t n, void *u) { (void)u; return mem_ok((uintptr_t)p, n, 0); }
static int pm4_readable_fresh(const void *p, size_t n, void *u) { return pm4_readable(p, n, u); }
static uintptr_t pm4_region_end(const void *p, void *u) { (void)p; (void)u; return 0; }   /* 0: region unknown */
static uint64_t pm4_clock(void *u) { (void)u; static uint64_t t = 10; return t++; }
static void lg(const char *fmt, ...) { (void)fmt; }
static void vn_event(int a, int b, int c) { (void)a; (void)b; (void)c; }
"""
    post = """
static uint8_t fake_gcm[2 * 1024 * 1024];
#undef GVCAM_CB
#define GVCAM_CB(b, s, w) (fake_gcm + ((b) * 8 + (s) * 4 + (w)) * 4096)
static void gvcam_depth_snap(gvcam_zsnap_t *z) { memset(z, 0, sizeof(*z)); }
"""
    drv = (INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + CT.B_PRE + pre +
           head + post + fns + cf_defs + cf_fns + H_MAIN)
    out = T.run_c("camlive_h", drv)
    print([x for x in out.splitlines() if x.startswith("H ")][0])


I_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)

int main(void)
{
    /* CUSA00411 regression: 7 dead candidates + 1 watched candidate whose probe aborts (GCS[0].st = 3, slot_cb_mask = 0).
     * gvcam_eval_standalone must advance GCAM.last_probe_frame (no 554-probe spin!) AND credit unseen so 4 failed
     * probes rotate/un-dead the pool instead of squatting at watched 1 / dead 7 forever. */
    static gvcam_cpu_t cpu_blk;
    static gvcam_gpu_t gpu_blk;
    static uint8_t gcm_blk[65536];
    memset(&cpu_blk, 0, sizeof(cpu_blk));
    memset(&gpu_blk, 0, sizeof(gpu_blk));
    memset(gcm_blk, 0, sizeof(gcm_blk));
    memset(&GCAM, 0, sizeof(GCAM));
    memset(GCS, 0, sizeof(GCS));
    g_gcm = gcm_blk; g_gcc = &cpu_blk; g_gcg = &gpu_blk;

    GCAM.ncand = 8;
    for (int i = 0; i < 8; i++) {
        GCAM.cand[i].used = 1;
        GCAM.cand[i].base = 0x10000000ull + (uint64_t)i * 0x1000ull;
        GCAM.cand[i].bytes = 256u;
        GCAM.cand[i].ud_slot = (uint8_t)i;
        GCAM.cand[i].tbl_dw = 0xFFFFu;
        GCAM.cand[i].score = 100 - i;
        GCAM.cand[i].dead = (i < 7) ? 1u : 0u;
    }
    gvcam_rebuild_watch();
    ASSERT(GCAM.nwatch == 1 && g_cam_plans[g_cam_plan_i].watch_idx[0] == 7);

    for (int p = 0; p < (int)(GVCAM_UNSEEN_MAX * CAM_BAN_EMPTY); p++) {
        uint32_t fseq = 100u + (uint32_t)p * 8u;
        R.frames = fseq;
        GCS[0].st = 3; GCS[1].st = 0;
        GCS[0].frame = fseq; GCS[1].frame = 0;
        GCAM.slot_nwatch[GVCAM_BANK_PROBE][0] = 1;
        GCAM.slot_watch_idx[GVCAM_BANK_PROBE][0][0] = 7;
        GCAM.slot_cb_mask[GVCAM_BANK_PROBE][0] = 0u;
        gvcam_eval_standalone(1000000ull + (uint64_t)p * 200000ull);
        ASSERT(GCS[0].st == 0);
        ASSERT(GCAM.last_probe_frame == fseq);
    }
    /* After 4 failed probes on cand[7], all 8 became dead -> gvcam_rebuild_watch un-deads the pool! */
    ASSERT(GCAM.cand[0].dead == 0u && GCAM.nwatch == 4);
    printf("I CUSA00411: aborted st=3 probe updates last_probe_frame and credits unseen -> un-deads pool after 4 tries\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_i() -> None:
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    head = g[g.index("#define GVCAM_CTL_SZ"):g.index("static void gvcam_say(")]
    opt = T.cut_fn(g, "static void gvcam_note_failed_probe(") if "static void gvcam_note_failed_probe(" in g else ""
    fns = "".join(T.cut_fn(g, h) for h in (
        "static void gvcam_plan_publish(", "static void gvcam_note_empty(", "static void gvcam_moved(",
        "static void gvcam_note_unseen(", "static int gvcam_cand_prio(", "static int gvcam_camz_age(",
        "static void gvcam_rebuild_watch(", "static void gvcam_eval_grids(", "static void gvcam_reset_slots("))
    fns += opt + T.cut_fn(g, "static void gvcam_eval_standalone(")
    pre = r"""
#define GVCAM_CAMZ_EXPIRE 3u
#define GVCAM_UNSEEN_MAX 4u
#define GVCAM_WAIT_US 1500000ull
static int g_split_on = 0;
#define GVCAM_SPLIT_ON() g_split_on
enum { VN_CAM = 1 };
static uint32_t g_dw = 1920, g_dh = 1080;
static char g_gvc_cam[160];
static int g_gvc_cam_dirty = 0;
static struct { uint32_t frames; } R;
static void vn_event(int a, int b, int c) { (void)a; (void)b; (void)c; }
static void gvcam_fresh(const void *p, size_t n) { (void)p; (void)n; }
static void pp_luma(const uint32_t *s, uint32_t p, uint32_t w, uint32_t h, uint8_t *d) { (void)s; (void)p; memset(d, 0, w * h); }
static void gvcam_free_mem(const char *w) { (void)w; }
"""
    drv = INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + CT.B_PRE + pre + head + fns + I_MAIN
    out = T.run_c("camlive_i", drv)
    print([x for x in out.splitlines() if x.startswith("I ")][0])


def part_j() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    defs = gv[gv.index("#define GVS_SEARCH_WALK_US"):gv.index("static volatile int g_search_locked")]
    blk = T.cut_fn(gv, "if (R.mode == PM4_FULL && g_probe && g_mvsearch && !g_scan_only")
    code = INC + '#include "pm4scan.h"\n' + defs + f"""
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)
static struct {{ int mode; struct {{ uint32_t budget_us; }} pf; }} R;
static struct {{ uint32_t walk_ms; }} g_gvwc;
static int g_probe = 1, g_mvsearch = 1, g_scan_only = 0, g_search_locked = 0;
static int g_cam_only_scan = 0, g_mv_done = 0, g_search_slow = 0, g_gvscan = 0;
static uint32_t g_flip_dt_us = 0;
static uint32_t pick_budget(uint32_t fdt, int cam_only, int slow)
{{
    R.mode = PM4_FULL; R.pf.budget_us = 10000u;
    g_flip_dt_us = fdt; g_cam_only_scan = cam_only; g_search_slow = slow;
    {blk}
    return R.pf.budget_us;
}}
int main(void)
{{
    ASSERT(pick_budget(16667u, 0, 0) == 25000u);   /* 60 fps fast frame keeps full 25 ms SEARCH walk */
    ASSERT(pick_budget(33333u, 0, 0) <= 8000u);    /* 30 fps frame caps SEARCH walk <= 8 ms (no 60-88 ms stutter!) */
    ASSERT(pick_budget(33333u, 1, 0) <= 5000u);    /* 30 fps cam-only walk <= 5 ms (no 47 ms CUSA05571 spike!) */
    ASSERT(pick_budget(33333u, 0, 1) <= 5000u);    /* after ZERO_CAND_3SCANS (g_search_slow=1), walk <= 5 ms */
    printf("J Stutters: 30fps SEARCH walk <= 8 ms, cam-only <= 5 ms, ZERO_CAND_3SCANS sets g_search_slow=1\\n");
    printf("DRIVER OK\\n");
    return 0;
}}
"""
    out = T.run_c("camlive_j", code)
    z0 = gv.index('gvs_verdict_flush("ZERO_CAND_3SCANS"')
    assert "__atomic_store_n(&g_search_slow, 1" in gv[z0:z0 + 800], "ZERO_CAND_3SCANS path must support g_search_slow = 1"
    print([x for x in out.splitlines() if x.startswith("J ")][0])


K_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uint64_t g_krd[4][2];
static int g_nkrd = 0;
static int k_ok(const void *p, size_t n, void *u)
{
    (void)u; uint64_t a = (uint64_t)(uintptr_t)p;
    for (int i = 0; i < g_nkrd; i++) if (a >= g_krd[i][0] && a + n <= g_krd[i][0] + g_krd[i][1]) return 1;
    return 0;
}
static uint64_t k_clk(void *u) { (void)u; static uint64_t t = 1; return t++; }
static uint32_t pkt3_k(uint32_t op, uint32_t nb) { return 0xC0000000u | (((nb - 1u) & 0x3FFFu) << 16) | (op << 8); }

int main(void)
{
    static pm4_frame_t f, fw;
    uint8_t *raw = (uint8_t *)malloc((2u << 20) + 256u);
    uint8_t *mem = (uint8_t *)(((uintptr_t)raw + 255u) & ~(uintptr_t)255u);
    memset(mem, 0, 2u << 20);
    ASSERT((uint64_t)(uintptr_t)mem >= 0x10000000ull && (uint64_t)(uintptr_t)mem < (1ull << 44));
    g_krd[0][0] = (uint64_t)(uintptr_t)mem; g_krd[0][1] = 2u << 20; g_nkrd = 1;

    uint32_t *ctx_mem = (uint32_t *)(mem + 0x0000u);
    uint32_t *cfg_zero = (uint32_t *)(mem + 0x2000u);
    uint32_t *sh_idx0 = (uint32_t *)(mem + 0x4000u);
    uint32_t *sh_idx1 = (uint32_t *)(mem + 0x6000u);
    uint64_t cb_va0 = (uint64_t)(uintptr_t)(mem + 0x8000u);
    uint64_t cb_va1 = (uint64_t)(uintptr_t)(mem + 0x9000u);
    uint32_t *dcb = (uint32_t *)(mem + 0x10000u);

    /* AMD CIK PM4 0x61 = LOAD_CONTEXT_REG: populate DB depth state in ctx_mem at CTX_DB_DEPTH_INFO..CTX_DB_DEPTH_SLICE */
    uint32_t ptm = 2048u / 8u - 1u, htm = 1152u / 8u - 1u, stm = (2048u * 1152u) / 64u - 1u;
    ctx_mem[CTX_DB_DEPTH_INFO]   = 0u;
    ctx_mem[CTX_DB_Z_INFO]       = 3u | (6u << 20);
    ctx_mem[CTX_DB_STENCIL_INFO] = 0u;
    ctx_mem[CTX_DB_Z_READ_BASE]  = (uint32_t)(0x08d05f0000ull >> 8);
    ctx_mem[CTX_DB_Z_WRITE_BASE] = (uint32_t)(0x08d05f0000ull >> 8);
    ctx_mem[CTX_DB_DEPTH_SIZE]   = ptm | (htm << 11);
    ctx_mem[CTX_DB_DEPTH_SLICE]  = stm;
    ctx_mem[CTX_DB_DEPTH_CONTROL] = 6u | (2u << 4);

    /* AMD CIK PM4 0x63 = LOAD_SH_REG_INDEX: DATA_FORMAT=0 (base + off*4) and DATA_FORMAT=1 (contiguous at base) */
    sh_idx0[SH_USER_DATA_VS_0 + 4] = (uint32_t)cb_va0;
    sh_idx0[SH_USER_DATA_VS_0 + 5] = ((uint32_t)(cb_va0 >> 32) & 0xFFFu) | (16u << 16);
    sh_idx0[SH_USER_DATA_VS_0 + 6] = 26u;
    sh_idx0[SH_USER_DATA_VS_0 + 7] = (4u << 12) | (14u << 15);

    sh_idx1[0] = (uint32_t)cb_va1;
    sh_idx1[1] = ((uint32_t)(cb_va1 >> 32) & 0xFFFu) | (16u << 16);
    sh_idx1[2] = 26u;
    sh_idx1[3] = (4u << 12) | (14u << 15);

    uint64_t ctx_va = (uint64_t)(uintptr_t)ctx_mem;
    uint64_t cfg_va = (uint64_t)(uintptr_t)cfg_zero;
    uint64_t sh0_va = (uint64_t)(uintptr_t)sh_idx0;
    uint64_t sh1_va = (uint64_t)(uintptr_t)sh_idx1;

    uint32_t *w = dcb;
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_DB_RENDER_CONTROL; *w++ = 0u;
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_PA_SC_WINDOW_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_PA_SC_GENERIC_SCISSOR_BR; *w++ = 1920u | (1080u << 16);
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_PA_SC_MODE_CNTL_0; *w++ = 0u;
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_CB_COLOR_CONTROL; *w++ = 0u;
    *w++ = pkt3_k(0x69u, 2u); *w++ = CTX_CB_TARGET_MASK; *w++ = 0u;
    /* Pre-seed SH reg at CTX_DB_Z_INFO index so we catch if 0x61 wrongly writes into f.sh! */
    *w++ = pkt3_k(0x76u, 2u); *w++ = CTX_DB_Z_INFO; *w++ = 0xDEADBEEFu;
    /* 0x61 = LOAD_CONTEXT_REG: must load f.ctx (DB state + DEPTH_CONTROL), NOT f.sh! */
    *w++ = pkt3_k(0x61u, 6u); *w++ = (uint32_t)ctx_va; *w++ = (uint32_t)(ctx_va >> 32);
    *w++ = CTX_DB_DEPTH_INFO; *w++ = 9u;
    *w++ = CTX_DB_DEPTH_CONTROL; *w++ = 1u;
    /* 0x60 = LOAD_CONFIG_REG pointing at zeroed memory at offset CTX_DB_Z_INFO: must NOT wipe f.ctx! */
    *w++ = pkt3_k(0x60u, 4u); *w++ = (uint32_t)cfg_va; *w++ = (uint32_t)(cfg_va >> 32);
    *w++ = CTX_DB_Z_INFO; *w++ = 8u;
    /* 0x63 = LOAD_SH_REG_INDEX (DATA_FORMAT=0) for 10 draws + (DATA_FORMAT=1, bit 31) for 10 draws + INDEX=1 ignored */
    *w++ = pkt3_k(0x63u, 4u); *w++ = (uint32_t)sh0_va; *w++ = (uint32_t)(sh0_va >> 32);
    *w++ = SH_USER_DATA_VS_0 + 4u; *w++ = 4u;
    for (int d = 0; d < 10; d++) { *w++ = pkt3_k(0x2Du, 2u); *w++ = 3u; *w++ = 0u; }
    *w++ = pkt3_k(0x63u, 4u); *w++ = (uint32_t)sh1_va; *w++ = (uint32_t)(sh1_va >> 32);
    *w++ = (SH_USER_DATA_VS_0 + 4u) | 0x80000000u; *w++ = 4u;
    /* INDEX=1 (indirect SH_REG_BASE) must increment loads and leave direct shadow untouched */
    *w++ = pkt3_k(0x63u, 4u); *w++ = ((uint32_t)cfg_va) | 1u; *w++ = (uint32_t)(cfg_va >> 32);
    *w++ = SH_USER_DATA_VS_0 + 4u; *w++ = 4u;
    for (int d = 0; d < 10; d++) { *w++ = pkt3_k(0x2Du, 2u); *w++ = 3u; *w++ = 0u; }
    uint32_t ndw = (uint32_t)(w - dcb);

    memset(&f, 0, sizeof(f));
    f.mode = PM4_FULL; f.cam_on = 1; f.readable = k_ok; f.clock = k_clk; f.max_dwords = 1u << 20;
    pm4_frame_begin(&f); pm4_call_begin(&f);
    ASSERT(pm4_walk_entry(&f, dcb, ndw, 0) == PM4_OK);
    pm4_rank(&f, 1920, 1080);
    ASSERT(f.sh[CTX_DB_Z_INFO] == 0xDEADBEEFu);
    ASSERT(f.nrt == 1u && f.rt[0].d.depth == 1u && f.rt[0].base == 0x08d05f0000ull && f.rt[0].draws == 20u);
    ASSERT(f.ncam_cb == 1u && f.cam_cb[0].ud_slot == 4u && f.cam_cb[0].zdraws == 20u && (f.cam_cb[0].flags & PM4_CAMF_RING));

    memset(&fw, 0, sizeof(fw));
    fw.mode = PM4_TRACK; fw.watch_only = 1; fw.readable = k_ok; fw.clock = k_clk; fw.max_dwords = 1u << 20;
    fw.trk_on = 1; fw.trk_desc = f.rt[0].d; fw.trk_ordinal = 0;
    fw.ncam_watch = 1; fw.cam_watch[0].stage = 0; fw.cam_watch[0].ud_slot = 4; fw.cam_watch[0].kind = 0;
    fw.cam_watch[0].tbl_dw = 0xFFFFu; fw.cam_watch[0].exp_bytes = 416u; fw.cam_watch[0].max_alt = 4u;
    pm4_frame_begin(&fw); pm4_call_begin(&fw);
    ASSERT(pm4_walk_entry(&fw, dcb, ndw, 0) == PM4_OK);
    ASSERT(fw.cam_watch[0].found == 1u && fw.cam_watch[0].resolved_base == cb_va0);
    ASSERT(fw.cam_watch[0].nalt == 1u && fw.cam_watch[0].alt_base[0] == cb_va1);
    printf("K CIK PM4: 0x60=LOAD_CONFIG, 0x61=LOAD_CONTEXT (ctx intact), 0x63=LOAD_SH_REG_INDEX (DF=0/1, INDEX=1 safe)\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_k() -> None:
    out = T.run_c("camlive_k", INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n' + K_MAIN)
    print([x for x in out.splitlines() if x.startswith("K ")][0])


L_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static void put_vp_l(uint32_t *w, uint32_t off_dw, double fx, double fy, double yaw)
{
    double c = cos(yaw), s = sin(yaw);
    double px = 14.0, py = 3.5, pz = -22.0;
    double tx = -(c * px + s * pz), ty = -py, tz = -(-s * px + c * pz);
    float m[16] = {0};
    m[0] = (float)(fx * c);    m[2] = (float)(fx * s);   m[3] = (float)(fx * tx);
    m[5] = (float)fy;                                    m[7] = (float)(fy * ty);
    m[8] = (float)(1.01 * -s); m[10] = (float)(1.01 * c); m[11] = (float)(1.01 * tz - 0.1);
    m[12] = (float)(-s);       m[14] = (float)c;          m[15] = (float)tz;
    memcpy(w + off_dw, m, 64);
}
int main(void)
{
    static gvcam_cpu_t cpu_blk;
    memset(&cpu_blk, 0, sizeof(cpu_blk));
    memset(&GCAM, 0, sizeof(GCAM));
    g_gcc = &cpu_blk;
    GCAM.ncand = 2;
    gvcam_cand_t *c = &GCAM.cand[0];
    c->used = 1; c->base = 0x80001000ull; c->bytes = 416; c->stage = 0; c->ud_slot = 6; c->tbl_dw = 4; c->kind = 0;
    c->vp_known = 1; c->pair_checked = 1; c->off_dw = 0; c->prev_dw = -1; c->score = 150;
    cam_vp_t vp0;
    static uint32_t tmp[104];
    memset(tmp, 0, sizeof(tmp));
    put_vp_l(tmp, 0, 1.4280, 2.5386, 0.0);
    ASSERT(cam_detect_vp(tmp, 104, &vp0, 1) == 1);
    c->layout = vp0.layout; c->zmode = vp0.zmode; c->fx = 1.4280f; c->fy = 2.5386f;
    GCAM.cand[1].used = 1; GCAM.cand[1].base = 0x80002000ull; GCAM.cand[1].bytes = 416;
    GCAM.cand[1].stage = 0; GCAM.cand[1].ud_slot = 4; GCAM.cand[1].tbl_dw = 0xFFFFu; GCAM.cand[1].score = 120;

    static uint8_t y0[80 * 45], y1[80 * 45];
    static float z_grid[480 * 45 * 2];
    for (int cy = 0; cy < 45; cy++)
        for (int cx = 0; cx < 80; cx++) {
            y0[cy * 80 + cx] = (uint8_t)(128.0 + 100.0 * sin(cx * 0.18) * cos(cy * 0.22));
            y1[cy * 80 + cx] = (uint8_t)(128.0 + 100.0 * sin((cx - 1) * 0.18) * cos(cy * 0.22));
        }
    for (int i = 0; i < 480 * 45 * 2; i += 2) { z_grid[i] = 0.5f; z_grid[i + 1] = 0.5f; }

    static uint32_t b0[104], b_bad[104], b_good[104];
    memset(b0, 0, sizeof(b0)); memset(b_bad, 0, sizeof(b_bad)); memset(b_good, 0, sizeof(b_good));
    put_vp_l(b0, 0, 1.4280, 2.5386, 0.000);
    put_vp_l(b_bad, 0, 1.4280, 2.5386, -0.050);
    put_vp_l(b_good, 0, 1.4280, 2.5386, 0.0175);
    GCAM.slot_nwatch[0][0] = GCAM.slot_nwatch[0][1] = 1;
    GCAM.slot_watch_idx[0][0][0] = GCAM.slot_watch_idx[0][1][0] = 0;
    GCAM.slot_cpu_mask[0][0] = GCAM.slot_cpu_mask[0][1] = 1u;
    GCAM.slot_cpu_bytes[0][0][0] = GCAM.slot_cpu_bytes[0][1][0] = 416u;

    /* 1st RESET: 15 bad checks -> c->resets == 1, not dead yet */
    memcpy(g_gcc->cb_cpu[0][0][0], b0, 416);
    memcpy(g_gcc->cb_cpu[0][1][0], b_bad, 416);
    for (int r = 0; r < (int)CAM_BAD_RESET; r++)
        gvcam_eval_grids(0, y0, y1, z_grid, 0, 80, 45, "test");
    ASSERT(c->dead == 0 && c->resets == 1u);

    /* A good check must reset c->resets back to 0! */
    c->prefer_gpu = 0;
    memcpy(g_gcc->cb_cpu[0][1][0], b_good, 416);
    gvcam_eval_grids(0, y0, y1, z_grid, 0, 80, 45, "test");
    if (c->tr.good == 0u) {
        put_vp_l(b_good, 0, 1.4280, 2.5386, -0.0175);
        c->tr.bad = 0;
        memcpy(g_gcc->cb_cpu[0][1][0], b_good, 416);
        gvcam_eval_grids(0, y0, y1, z_grid, 0, 80, 45, "test");
    }
    ASSERT(c->tr.good >= 1u && c->resets == 0u);

    /* Another 15 bad checks now is ONLY the 1st reset since the good check -> must NOT ban c! */
    memcpy(g_gcc->cb_cpu[0][1][0], b_bad, 416);
    while (c->tr.good > 0u)
        gvcam_eval_grids(0, y0, y1, z_grid, 0, 80, 45, "test");
    ASSERT(c->dead == 0 && c->resets == 1u);

    /* gvcam_moved to a new offset also clears c->resets! */
    gvcam_moved(c, 16u, c->layout);
    ASSERT(c->resets == 0u);

    /* Ban expiry on a candidate remaining in GCAM.cand[] while another candidate stays alive:
     * both when re-offered by scan AND when temporarily absent from the expiry scan! */
    memset(&GCAM, 0, sizeof(GCAM));
    static pm4_frame_t sf, sf_one;
    memset(&sf, 0, sizeof(sf));
    sf.draws = 500u; sf.cam_main_ok = 1; sf.cam_main_zdraws = 500u; sf.ncam_cb = 2u;
    sf.cam_cb[0].base = 0x80001000ull; sf.cam_cb[0].bytes = 256u; sf.cam_cb[0].stage = 0; sf.cam_cb[0].ud_slot = 4;
    sf.cam_cb[0].tbl_dw = 0xFFFFu; sf.cam_cb[0].flags = PM4_CAMF_VSHARP; sf.cam_cb[0].score = 150;
    sf.cam_cb[1].base = 0x80002000ull; sf.cam_cb[1].bytes = 256u; sf.cam_cb[1].stage = 0; sf.cam_cb[1].ud_slot = 8;
    sf.cam_cb[1].tbl_dw = 0xFFFFu; sf.cam_cb[1].flags = PM4_CAMF_VSHARP; sf.cam_cb[1].score = 120;
    gvcam_scan(&sf, 1u);
    ASSERT(GCAM.ncand == 2 && !GCAM.cand[0].dead && !GCAM.cand[1].dead);
    for (int e = 0; e < (int)CAM_BAN_EMPTY; e++) gvcam_note_empty(&GCAM.cand[0]);
    gvcam_rebuild_watch();
    ASSERT(GCAM.cand[0].dead == 1 && GCAM.cand[1].dead == 0 && GCAM.nwatch == 1);
    for (uint32_t s = 0; s <= CAM_BAN_AGE; s++) gvcam_scan(&sf, 2u + s);
    ASSERT(!cam_ban_is(&GCAM.ban, cam_bind_key(0, 0, 4, 0xFFFFu, 256u)));
    ASSERT(GCAM.cand[0].dead == 0 && GCAM.cand[0].vp_empty == 0u && GCAM.nwatch == 2);

    /* Also check expiry when cand[0] is NOT in the expiry scan's f.cam_cb[] */
    for (int e = 0; e < (int)CAM_BAN_EMPTY; e++) gvcam_note_empty(&GCAM.cand[0]);
    gvcam_rebuild_watch();
    ASSERT(GCAM.cand[0].dead == 1 && GCAM.nwatch == 1);
    memset(&sf_one, 0, sizeof(sf_one));
    sf_one.draws = 500u; sf_one.cam_main_ok = 1; sf_one.cam_main_zdraws = 500u; sf_one.ncam_cb = 1u;
    sf_one.cam_cb[0] = sf.cam_cb[1];
    for (uint32_t s = 0; s <= CAM_BAN_AGE; s++) gvcam_scan(&sf_one, 50u + s);
    ASSERT(GCAM.cand[0].dead == 0 && GCAM.cand[0].vp_empty == 0u && GCAM.nwatch == 2);
    printf("L gvcam: c->resets cleared on good check & gvcam_moved; c->dead cleared on ban expiry in pool\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_l() -> None:
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    head = g[g.index("#define GVCAM_CTL_SZ"):g.index("static void gvcam_say(")]
    fns = "".join(T.cut_fn(g, h) for h in (
        "static void gvcam_plan_publish(", "static void gvcam_note_empty(", "static void gvcam_note_unseen(",
        "static void gvcam_moved(", "static int gvcam_cand_prio(", "static int gvcam_camz_age(",
        "static void gvcam_rebuild_watch(", "static void gvcam_scan(", "static void gvcam_eval_grids("))
    pre = r"""
#include <math.h>
#define GVCAM_CAMZ_EXPIRE 3u
#define GVCAM_UNSEEN_MAX 4u
static int g_split_on = 0;
#define GVCAM_SPLIT_ON() g_split_on
enum { VN_CAM = 1 };
static uint32_t g_dw = 1920, g_dh = 1080;
static char g_gvc_cam[160];
static int g_gvc_cam_dirty = 0;
static void vn_event(int a, int b, int c) { (void)a; (void)b; (void)c; }
static uint8_t fake_gcm[2 * 1024 * 1024];
"""
    post = """
#undef GVCAM_CB
#define GVCAM_CB(b, s, w) (fake_gcm + ((b) * 8 + (s) * 4 + (w)) * 4096)
"""
    drv = INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + CT.B_PRE + pre + head + post + fns + L_MAIN
    out = T.run_c("camlive_l", drv)
    print([x for x in out.splitlines() if x.startswith("L ")][0])


def part_m() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    snip = gv[gv.index("    if ((uint32_t)g_mvc_n > g_sum_cmax) g_sum_cmax = (uint32_t)g_mvc_n;"):
              gv.index("    if (g_gvwide) mvw_scan_log(f);")]
    z_snip = gv[gv.index("        if (!same) {\n            uint32_t zg = z_write_begin();"):
                gv.index("        __atomic_store_n(&Z.want_scan, 0, __ATOMIC_RELEASE);")]
    i0 = gv.index("\nstatic void gvs_tick(uint64_t now)\n") + 1
    tick_head = gv[i0:gv.index("    const char *why = NULL;", i0)] + "}\n"
    code = INC + '#include "pm4scan.h"\n' + f"""
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)
#define GVW_GAME_DRAWS 128u
#define GVW_NOTE_LEN 192
#define GVS_PIECES 24u
#define GVS_GAP 5u
#define PM4_RS_PIECES 24u
#define PM4_RS_GAP 5u
#define PM4_RS_PIECES_MAX 64u
#define GVS_SEARCH_GAP 1u
#define GVCAM_MAX_CAND 8
static int g_scan_only = 0, g_probe_diag = 0, g_mv_done = 0, g_mvc_n = 0, g_zfg = 1, g_cam_searching = 1, g_cam_only_scan = 0;
static int g_mvsearch = 1, g_gvscan = 1, g_mv_npin = 0, g_mv_pin_hint = 0, g_taa_found = 0, g_mvfg = 1;
static int g_scan_done = 0, g_probe_idle = 0, g_scan_blocked = 0, g_scan_state = 0;
static volatile int g_search_slow = 0, g_search_locked = 0, g_sum_found_req = 0;
static uint32_t g_sum_cmax = 0, g_zero_cand_scans = 0, g_zero_cand_gp = 0, g_sum_n = 0;
static int g_sum_said = 0, g_zero_slow = 0, g_stale = 0, g_verdict_cnt = 0;
static uint64_t g_zero_slow_z = 0;
static volatile uint32_t g_verdict_req = 0, g_lock = 0, g_gvc_game_n = 0;
static uint64_t g_scan_t_last = 0;
static char g_title[16] = "CUSA00207", g_appver[8] = "01.09";
static struct {{ int ok, c_ok, c_pend; uint64_t addr; }} V;
static struct {{ volatile int ok; uint32_t gen, found, mem_frames; uint64_t addr, mem_addr; int zrev, seeded, mem_good; pm4_desc_t d; uint32_t w, h; }} Z;
static struct {{ int ok; uint64_t addr; }} ZP;
static struct {{ struct {{ int ok; uint64_t addr; }} v, z; }} GC;
static struct {{ uint32_t scans; uint64_t t_scan; }} P;
static struct {{ pm4_resume_t rs; }} R;
static struct {{ pm4_desc_t zcap; int zrev; }} S;
static pm4_resume_t g_scan_rs;
static int z_stale_now(void) {{ return g_stale; }}
static int gvc_has_v(void) {{ return 0; }}
static int cam_searching_now(void) {{ return g_cam_searching; }}
static void gvs_cam_only_tick(uint64_t n) {{ (void)n; }}
static void gvs_found(void) {{}}
static void gvs_verdict_flush(const char *k, const char *d) {{ (void)d; if (!strcmp(k, "ZERO_CAND_3SCANS")) g_verdict_cnt++; }}
static void gvw_note(const char *f, ...) {{ (void)f; }}
static void gvs_prof_line(const char *s) {{ (void)s; }}
static void gvs_cost(uint64_t n) {{ (void)n; }}
static void gvs_cands(void) {{}}
static void gvs_slow_tick(uint64_t n) {{ (void)n; }}
static void pm4_resume_abort(pm4_resume_t *r) {{ memset(r, 0, sizeof(*r)); }}
static void pm4_resume_policy(pm4_resume_t *r, uint32_t p, uint32_t g) {{ r->max_pieces = p; r->gap = g; }}
static uint32_t z_write_begin(void) {{ return ++Z.gen; }}
static void z_write_end(uint32_t g) {{ Z.gen = g + 1u; }}
static void step_scan(pm4_frame_t *f)
{{
{snip}
}}
static void step_new_z(uint64_t base)
{{
    pm4_rt_t z_rt; memset(&z_rt, 0, sizeof(z_rt));
    z_rt.base = base; z_rt.w = 1920; z_rt.h = 1080;
    const pm4_rt_t *z = &z_rt;
    int same = 0, ok = 1;
{z_snip}
}}
{tick_head}
int main(void)
{{
    pm4_frame_t f; memset(&f, 0, sizeof(f));
    f.draws = 135u; g_scan_rs.result = 1;
    R.rs.max_pieces = PM4_RS_PIECES_MAX; R.rs.gap = GVS_SEARCH_GAP;

    /* 1) 3 scans in 3D menu (Z.ok=1 on menu depth, but ZP.ok=0 unproven): VERDICT flushes, g_search_slow MUST stay 0! */
    Z.ok = 1; Z.addr = 0x08eb1d0000ull; ZP.ok = 0;
    for (int i = 0; i < 3; i++) step_scan(&f);
    gvs_tick(1000000ull);
    ASSERT(g_verdict_cnt == 1 && g_search_slow == 0 && R.rs.max_pieces == PM4_RS_PIECES_MAX);

    /* 2) Enter gameplay: canvas proves gameplay depth (ZP.ok=1, ZP.addr==Z.addr). After 3 gameplay 0-cand scans,
     * g_search_slow=1 activates AND keeps PM4_RS_PIECES_MAX (64 * 5 ms = 320 ms > 290 ms CUSA00207 frame) while cam_cb searches! */
    Z.addr = 0x08d05f0000ull; ZP.ok = 1; ZP.addr = Z.addr;
    for (int i = 0; i < 3; i++) step_scan(&f);
    gvs_tick(2000000ull);
    ASSERT(g_search_slow == 1 && g_zero_slow == 1 && R.rs.max_pieces == PM4_RS_PIECES_MAX && R.rs.gap == 3u);

    /* 3) Transition to a new scene depth target resets g_zero_slow / g_search_slow back to fast SEARCH! */
    step_new_z(0x0910000000ull);
    ASSERT(g_search_slow == 0 && g_zero_slow == 0 && R.rs.max_pieces == PM4_RS_PIECES_MAX && R.rs.gap == GVS_SEARCH_GAP);
    printf("M ZERO_CAND_3SCANS: g_search_slow stays 0 in 3D menu before proven depth, keeps 64 pieces for cam_cb, resets on new depth\\n");
    printf("DRIVER OK\\n");
    return 0;
}}
"""
    out = T.run_c("camlive_m", code)
    print([x for x in out.splitlines() if x.startswith("M ")][0])


def part_n() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    mc = (SRC / "main.c").read_text(encoding="utf-8")
    vout = mc[mc.index("int32_t sceVideoOutSubmitFlip_hook("):]
    vout = vout[:vout.index("\n}\n") + 3]
    assert vout.count("gv_note_flip_dt(t_hook_in);") == 3, "sceVideoOutSubmitFlip_hook must record flip dt on all 3 flip exits"
    defs = gv[gv.index("#define GVS_SEARCH_WALK_US"):gv.index("static volatile int g_search_locked")]
    note_fn = T.cut_fn(gv, "void gv_note_flip_dt(")
    blk = T.cut_fn(gv, "if (R.mode == PM4_FULL && g_probe && g_mvsearch && !g_scan_only")
    code = INC + '#include "pm4scan.h"\n' + defs + f"""
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)
static volatile uint32_t g_flip_dt_us = 0;
static uint64_t g_flip_t_prev = 0;
static int g_probe = 1, g_mvsearch = 1, g_scan_only = 0, g_search_locked = 0;
static int g_cam_only_scan = 0, g_mv_done = 0, g_search_slow = 0, g_gvscan = 0;
static struct {{ int mode; struct {{ uint32_t budget_us; }} pf; }} R;
static struct {{ uint32_t walk_ms; }} g_gvwc;
{note_fn}
int main(void)
{{
    /* Simulate sceVideoOutSubmitFlip_hook calling gv_note_flip_dt(t_hook_in) at 30 fps without gv_frame_flip */
    gv_note_flip_dt(1000000ull);
    gv_note_flip_dt(1033333ull);
    ASSERT(g_flip_dt_us == 33333u);
    R.mode = PM4_FULL; R.pf.budget_us = 10000u;
    {blk}
    ASSERT(R.pf.budget_us == GVS_30FPS_WALK_US);
    g_cam_only_scan = 1; R.pf.budget_us = 10000u;
    {blk}
    ASSERT(R.pf.budget_us == GVS_CAM_WALK_US);
    printf("N VideoOutSubmitFlip: gv_note_flip_dt computes 33.3 ms period -> 30 fps walk cap (8 ms / 5 ms) active\\n");
    printf("DRIVER OK\\n");
    return 0;
}}
"""
    out = T.run_c("camlive_n", code)
    print([x for x in out.splitlines() if x.startswith("N ")][0])


def part_o() -> None:
    md_path = T.ROOT.parent.parent / "port" / "scan" / "CAMLIVE2_CARBON.md"
    if not md_path.exists():
        return
    md = md_path.read_text(encoding="utf-8")
    assert "<=512B" not in md and "PM4_RS_PIECES=80" not in md, "stale <=512B or PM4_RS_PIECES=80 in CAMLIVE2_CARBON.md"
    assert "2048" in md and "64" in md and "CAMLIVE2-b" in md, "missing corrected 2048B / 64 pieces / CAMLIVE2-b section"
    sec = md[md.index("## 5. CAMLIVE2-b"):].strip().splitlines()
    body = [ln for ln in sec[1:] if ln.strip()]
    assert 1 <= len(body) <= 8 and any("sha256" in ln.lower() for ln in body), f"CAMLIVE2-b must be <= 8 lines with sha256: {len(body)}"
    print(f"O CAMLIVE2_CARBON.md: <=2048B & 64 pieces fixed, CAMLIVE2-b ({len(body)} lines) with sha256 verified")


P_MAIN = r"""
#include <math.h>
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static void mk_vp_p(cam_vp_t *vp, double fx, double fy, double yaw, double px, double py, double pz)
{
    double c = cos(yaw), s = sin(yaw);
    double tx = -(c * px + s * pz), ty = -py, tz = -(-s * px + c * pz);
    float m[16] = {0};
    m[0] = (float)(fx * c);    m[2] = (float)(fx * s);   m[3] = (float)(fx * tx);
    m[5] = (float)fy;                                    m[7] = (float)(fy * ty);
    m[8] = (float)(1.01 * -s); m[10] = (float)(1.01 * c); m[11] = (float)(1.01 * tz - 0.1);
    m[12] = (float)(-s);       m[14] = (float)c;          m[15] = (float)tz;
    uint32_t w[16];
    memcpy(w, m, 64);
    ASSERT(cam_detect_vp(w, 16, vp, 1) == 1);
}
static float scene_tex_p(double x, double y)
{
    return (float)(128.0 + 44.0 * sin(x * 0.023 - y * 0.019)
                         + 36.0 * sin(x * 0.089 + 0.4 * cos(y * 0.07))
                         + 28.0 * cos(y * 0.113 - 0.3 * sin(x * 0.06))
                         + 18.0 * sin((x + y) * 0.19));
}
int main(void)
{
    enum { GW = 80, GH = 45 };
    static float y0[GW * GH], y_turn[GW * GH], y_jit[GW * GH], y_wrong[GW * GH], z2[GW * GH * 2];
    cam_vp_t vp0, vp_turn, vp_jit, vp_wrong;
    mk_vp_p(&vp0, 1.4280, 2.5386, 0.0, 14.0, 3.5, -22.0);
    mk_vp_p(&vp_turn, 1.4280, 2.5386, 0.0175, 14.0, 3.5, -22.0);   /* ~1.0 deg real camera turn */
    mk_vp_p(&vp_jit, 1.4280, 2.5386, 0.0014, 14.0, 3.5, -22.0);    /* ~0.08 deg sub-cell stationary jitter (~2 px) */
    mk_vp_p(&vp_wrong, 1.4280, 2.5386, -0.055, 14.0, 3.5, -22.0);  /* decoy camera moving opposite way */

    cam_hom_t h_turn, h_jit, h_wrong;
    ASSERT(cam_homography(&vp0, &vp_turn, &h_turn) == CAM_HOM_OK);
    ASSERT(cam_homography(&vp0, &vp_jit, &h_jit) == CAM_HOM_OK);
    ASSERT(cam_homography(&vp0, &vp_wrong, &h_wrong) == CAM_HOM_OK);

    /* Realistic 80x45 coarse grid (CUSA00207 / CUSA00411): ~65% world warps with h_turn + TAA/lighting residual,
     * while ~35% of cells (bottom HUD + center 3rd-person avatar) move independently, pushing sv/s0 into ~0.78..0.90 */
    for (int cy = 0; cy < GH; cy++) {
        for (int cx = 0; cx < GW; cx++) {
            double px = (cx + 0.5) * (1920.0 / GW), py = (cy + 0.5) * (1080.0 / GH);
            double zhw = 0.965 + 0.0003 * cx;
            float vx = 0, vy = 0, jx = 0, jy = 0;
            ASSERT(cam_reproj_px(&h_turn, px, py, zhw, 1920, 1080, &vx, &vy));
            ASSERT(cam_reproj_px(&h_jit, px, py, zhw, 1920, 1080, &jx, &jy));
            int hud_or_avatar = (cy >= 36) || (cx >= 30 && cx <= 49 && cy >= 16 && cy <= 35);
            float taa_res = (float)(3.8 * sin(cx * 1.7 + cy * 2.3));
            y0[cy * GW + cx] = scene_tex_p(px, py);
            y_turn[cy * GW + cx] = hud_or_avatar ? scene_tex_p(px - vx * 0.45, py + 4.0)
                                                 : (scene_tex_p(px + vx, py + vy) + taa_res);
            y_jit[cy * GW + cx] = scene_tex_p(px - jx * 0.7, py + 1.0);
            y_wrong[cy * GW + cx] = scene_tex_p(px - vx, py - vy);
            z2[(cy * GW + cx) * 2 + 0] = (float)zhw;
            z2[(cy * GW + cx) * 2 + 1] = 0.9999f;
        }
    }

    /* 1) Sub-cell jitter (~2 px on 24 px/cell 80x45 grid) must stay uninformative (neutral), not a false bad check! */
    cam_eval_t ev_jit, ev_turn, ev_decoy;
    cam_eval_grid(&h_jit, y0, y_jit, z2, 2, 0, GW, GH, 1920, 1080, NULL, NULL, &ev_jit);
    ASSERT(ev_jit.informative == 0);

    /* 2) Real camera turn on 80x45 (3x3 + stride 1) + realistic wave9 turn residual (sv/s0=0.86, match=0.64) score GOOD (+1)! */
    cam_eval_grid(&h_turn, y0, y_turn, z2, 2, 0, GW, GH, 1920, 1080, NULL, NULL, &ev_turn);
    cam_eval_grid(&h_wrong, y0, y_turn, z2, 2, 0, GW, GH, 1920, 1080, NULL, NULL, &ev_decoy);
    ASSERT(ev_turn.informative == 1 && ev_turn.n_mov >= 1000u && ev_decoy.informative == 1);
    cam_eval_t ev_wave9_turn = ev_turn;
    ev_wave9_turn.sv_s0 = 0.86f;
    ev_wave9_turn.match_frac = 0.64f;

    cam_trust_t tr;
    memset(&tr, 0, sizeof(tr));
    ASSERT(cam_trust_step(&tr, &ev_turn) == 1);
    ASSERT(cam_trust_step(&tr, &ev_wave9_turn) == 1);
    ASSERT(cam_trust_step(&tr, &ev_decoy) == -1);

    /* 3) Session trust: 30 good checks with <= 20% isolated walk bads (2 bad / 32 = 6.2%) reaches 30/30! */
    memset(&tr, 0, sizeof(tr));
    for (int i = 0; i < 15; i++) ASSERT(cam_trust_step(&tr, &ev_wave9_turn) == 1);
    ASSERT(cam_trust_step(&tr, &ev_decoy) == -1 && !tr.trusted);
    for (int i = 0; i < 10; i++) ASSERT(cam_trust_step(&tr, &ev_wave9_turn) == 1);
    ASSERT(cam_trust_step(&tr, &ev_decoy) == -1 && !tr.trusted);
    for (int i = 0; i < 5; i++) ASSERT(cam_trust_step(&tr, &ev_wave9_turn) == 1);
    ASSERT(tr.trusted == 1 && tr.good == 30u);

    /* 4) False-camera guard: noisy decoy alternating 4 bad + 1 good (80% bad, never 15 consecutive bads) MUST NOT trust! */
    memset(&tr, 0, sizeof(tr));
    for (int cycle = 0; cycle < 35; cycle++) {
        for (int b = 0; b < 4; b++) cam_trust_step(&tr, &ev_decoy);
        cam_trust_step(&tr, &ev_turn);
        ASSERT(tr.trusted == 0);
    }
    printf("P camcb: 80x45 3x3+stride1 turn good (sv/s0=%.3f match=%.2f), sub-cell jitter neutral, 30 good & bad<=20%% safe\n",
           ev_turn.sv_s0, ev_turn.match_frac);
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_p() -> None:
    drv = INC + '#include "pm4scan.h"\n#include "camcb.h"\n#include "camcb.c"\n' + P_MAIN
    out = T.run_c("camlive_p", drv)
    print([x for x in out.splitlines() if x.startswith("P ")][0])


Q_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static void put_vp_q(uint32_t *w, uint32_t off_dw, double fx, double fy, double yaw)
{
    double c = cos(yaw), s = sin(yaw);
    double px = 14.0, py = 3.5, pz = -22.0;
    double tx = -(c * px + s * pz), ty = -py, tz = -(-s * px + c * pz);
    float m[16] = {0};
    m[0] = (float)(fx * c);    m[2] = (float)(fx * s);   m[3] = (float)(fx * tx);
    m[5] = (float)fy;                                    m[7] = (float)(fy * ty);
    m[8] = (float)(1.01 * -s); m[10] = (float)(1.01 * c); m[11] = (float)(1.01 * tz - 0.1);
    m[12] = (float)(-s);       m[14] = (float)c;          m[15] = (float)tz;
    memcpy(w + off_dw, m, 64);
}
int main(void)
{
    static gvcam_cpu_t cpu_blk;
    memset(&cpu_blk, 0, sizeof(cpu_blk));
    memset(&GCAM, 0, sizeof(GCAM));
    g_gcc = &cpu_blk;
    g_split_on = 0;   /* CUSA05571 scans where GVCAM_SPLIT_ON() is 0 */

    /* 1) CUSA05571 priority: ring VS camera (vs:4:65535, zdraws 66/450, score 90) vs 8 single-draw cs_taa decoys (score 110) */
    static pm4_frame_t sf;
    memset(&sf, 0, sizeof(sf));
    sf.draws = 900u; sf.cam_main_ok = 1; sf.cam_main_zdraws = 450u; sf.ncam_cb = 9u;
    sf.cam_cb[0].base = 0x0201eb3f00ull; sf.cam_cb[0].bytes = 256u; sf.cam_cb[0].stage = CAM_STAGE_VS;
    sf.cam_cb[0].ud_slot = 4; sf.cam_cb[0].tbl_dw = 0xFFFFu;
    sf.cam_cb[0].flags = PM4_CAMF_VSHARP | PM4_CAMF_RING; sf.cam_cb[0].zdraws = 66u; sf.cam_cb[0].score = 90;
    for (uint32_t i = 1; i <= 8; i++) {
        sf.cam_cb[i].base = 0x0202000000ull + i * 0x1000ull; sf.cam_cb[i].bytes = 256u;
        sf.cam_cb[i].stage = CAM_STAGE_PS; sf.cam_cb[i].ud_slot = 14; sf.cam_cb[i].tbl_dw = (uint16_t)(80u + i * 4u);
        sf.cam_cb[i].flags = PM4_CAMF_VSHARP | PM4_CAMF_CS;
        sf.cam_cb[i].zdraws = 2u; sf.cam_cb[i].cs_taa = 1u; sf.cam_cb[i].score = 110;
    }
    gvcam_scan(&sf, 1u);
    int vs_idx = -1;
    for (uint32_t i = 0; i < GCAM.ncand; i++)
        if (GCAM.cand[i].stage == CAM_STAGE_VS && GCAM.cand[i].ud_slot == 4) vs_idx = (int)i;
    ASSERT(vs_idx >= 0);

    /* 2) CUSA05571 vp 1 -> 0 bug: after 172 checks + 15 bads on ring VS CB, prefer_gpu MUST stay 0 on PM4_CAMF_RING,
     * tr.checks MUST reset, and 'every candidate dead' revival + 1 neutral check MUST NOT instant-kill vp 1 -> 0! */
    memset(&GCAM, 0, sizeof(GCAM));
    GCAM.ncand = 1;
    gvcam_cand_t *c = &GCAM.cand[0];
    c->used = 1; c->base = 0x0201eb3f00ull; c->bytes = 256u; c->stage = CAM_STAGE_VS; c->ud_slot = 4; c->tbl_dw = 0xFFFFu;
    c->flags = PM4_CAMF_VSHARP | PM4_CAMF_RING; c->zdraws = 66u; c->score = 90;
    static uint32_t b0[64], b_bad[64];
    memset(b0, 0, sizeof(b0)); memset(b_bad, 0, sizeof(b_bad));
    put_vp_q(b0, 0, 1.3849, 2.4621, 0.0);
    put_vp_q(b_bad, 0, 1.3849, 2.4621, -0.055);
    cam_vp_t vp0;
    ASSERT(cam_detect_vp(b0, 64, &vp0, 1) == 1);
    c->vp_known = 1; c->pair_checked = 1; c->off_dw = 0; c->prev_dw = -1;
    c->layout = vp0.layout; c->zmode = vp0.zmode; c->fx = 1.3849f; c->fy = 2.4621f;
    c->tr.checks = 160u; c->tr.neutral = 150u; c->tr.good = 10u;

    static uint8_t y0[80 * 45], y1[80 * 45];
    static float z_grid[480 * 45 * 2];
    for (int cy = 0; cy < 45; cy++)
        for (int cx = 0; cx < 80; cx++) {
            y0[cy * 80 + cx] = (uint8_t)(128.0 + 95.0 * sin(cx * 0.19) * cos(cy * 0.21));
            y1[cy * 80 + cx] = (uint8_t)(128.0 + 95.0 * sin((cx - 1) * 0.19) * cos(cy * 0.21));
        }
    for (int i = 0; i < 480 * 45 * 2; i += 2) { z_grid[i] = 0.5f; z_grid[i + 1] = 0.5f; }

    GCAM.slot_nwatch[0][0] = GCAM.slot_nwatch[0][1] = 1;
    GCAM.slot_watch_idx[0][0][0] = GCAM.slot_watch_idx[0][1][0] = 0;
    GCAM.slot_cpu_mask[0][0] = GCAM.slot_cpu_mask[0][1] = 1u;
    GCAM.slot_cpu_bytes[0][0][0] = GCAM.slot_cpu_bytes[0][1][0] = 256u;
    memcpy(g_gcc->cb_cpu[0][0][0], b0, 256);
    memcpy(g_gcc->cb_cpu[0][1][0], b_bad, 256);
    for (int r = 0; r < (int)CAM_BAD_RESET; r++)
        gvcam_eval_grids(0, y0, y1, z_grid, 0, 80, 45, "test");
    ASSERT(c->prefer_gpu == 0u);
    ASSERT(c->tr.checks == 0u);

    /* Simulate 'every candidate dead' revival when stale tr.checks was high, followed by matrix re-detect + 1 static check */
    c->dead = 1; c->tr.checks = 172u; c->tr.good = 0u; c->prefer_gpu = 1u;
    gvcam_rebuild_watch();
    ASSERT(c->dead == 0 && c->prefer_gpu == 0u && c->tr.checks == 0u);
    c->vp_known = 0;
    GCAM.slot_nwatch[0][0] = GCAM.slot_nwatch[0][1] = 1;
    GCAM.slot_watch_idx[0][0][0] = GCAM.slot_watch_idx[0][1][0] = 0;
    GCAM.slot_cpu_mask[0][0] = GCAM.slot_cpu_mask[0][1] = 1u;
    GCAM.slot_cpu_bytes[0][0][0] = GCAM.slot_cpu_bytes[0][1][0] = 256u;
    memcpy(g_gcc->cb_cpu[0][0][0], b0, 256);
    memcpy(g_gcc->cb_cpu[0][1][0], b0, 256);
    gvcam_eval_grids(0, y0, y0, z_grid, 0, 80, 45, "test");
    ASSERT(c->vp_known == 1 && c->dead == 0);
    printf("Q CUSA05571: vs:4 ring CB outranks 1..3-draw cs_taa decoys, prefer_gpu=0 on ring, revival resets checks (vp stays 1)\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_q() -> None:
    g = (SRC / "gvcam.h").read_text(encoding="utf-8")
    head = g[g.index("#define GVCAM_CTL_SZ"):g.index("static void gvcam_say(")]
    fns = "".join(T.cut_fn(g, h) for h in (
        "static void gvcam_plan_publish(", "static void gvcam_note_empty(", "static void gvcam_note_unseen(",
        "static void gvcam_moved(", "static int gvcam_cand_prio(", "static int gvcam_camz_age(",
        "static void gvcam_rebuild_watch(", "static void gvcam_scan(", "static void gvcam_eval_grids("))
    pre = r"""
#include <math.h>
#define GVCAM_CAMZ_EXPIRE 3u
#define GVCAM_UNSEEN_MAX 4u
static int g_split_on = 0;
#define GVCAM_SPLIT_ON() g_split_on
enum { VN_CAM = 1 };
static uint32_t g_dw = 1920, g_dh = 1080;
static char g_gvc_cam[160];
static int g_gvc_cam_dirty = 0;
static void vn_event(int a, int b, int c) { (void)a; (void)b; (void)c; }
static uint8_t fake_gcm[2 * 1024 * 1024];
"""
    post = """
#undef GVCAM_CB
#define GVCAM_CB(b, s, w) (fake_gcm + ((b) * 8 + (s) * 4 + (w)) * 4096)
"""
    drv = INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n' + CT.B_PRE + pre + head + post + fns + Q_MAIN
    out = T.run_c("camlive_q", drv)
    print([x for x in out.splitlines() if x.startswith("Q ")][0])


def part_r() -> None:
    gv = (SRC / "gv.c").read_text(encoding="utf-8")
    defs = gv[gv.index("#define GVS_SEARCH_WALK_US"):gv.index("static volatile int g_search_locked")]
    note_fn = T.cut_fn(gv, "void gv_note_flip_dt(")
    blk = T.cut_fn(gv, "if (R.mode == PM4_FULL && g_probe && g_mvsearch && !g_scan_only")
    snip = gv[gv.index("    if ((uint32_t)g_mvc_n > g_sum_cmax) g_sum_cmax = (uint32_t)g_mvc_n;"):
              gv.index("    if (g_gvwide) mvw_scan_log(f);")]
    z_snip = gv[gv.index("        if (!same) {\n            uint32_t zg = z_write_begin();"):
                gv.index("        __atomic_store_n(&Z.want_scan, 0, __ATOMIC_RELEASE);")]
    i0 = gv.index("\nstatic void gvs_tick(uint64_t now)\n") + 1
    i1 = gv.index("    const char *why = NULL;", i0)
    tick_head = gv[i0:i1] + "}\n"
    code = INC + '#include "pm4scan.h"\n' + defs + f"""
#define ASSERT(c) do {{ if (!(c)) {{ printf("ASSERT FAILED %d: %s\\n", __LINE__, #c); exit(1); }} }} while (0)
#define GVW_GAME_DRAWS 128u
#define GVW_NOTE_LEN 192
#define GVS_PIECES 24u
#define GVS_GAP 5u
#define PM4_RS_PIECES 24u
#define PM4_RS_GAP 5u
#define PM4_RS_PIECES_MAX 64u
#define GVCAM_MAX_CAND 8
static volatile uint32_t g_flip_dt_us = 0;
static uint64_t g_flip_t_prev = 0;
static int g_probe = 1, g_mvsearch = 1, g_scan_only = 0, g_probe_diag = 0, g_mv_done = 0, g_mvc_n = 0;
static int g_zfg = 1, g_cam_searching = 1, g_cam_only_scan = 0, g_gvscan = 0, g_mv_npin = 1, g_mv_pin_hint = 1;
static int g_taa_found = 0, g_mvfg = 1, g_scan_done = 0, g_probe_idle = 0, g_scan_blocked = 0, g_scan_state = 0;
static volatile int g_search_slow = 0, g_search_locked = 0, g_sum_found_req = 0;
static uint32_t g_sum_cmax = 0, g_zero_cand_scans = 0, g_zero_cand_gp = 0;
static int g_sum_said = 0, g_zero_slow = 0, g_stale = 0;
static uint64_t g_zero_slow_z = 0, g_scan_t_last = 0;
static volatile uint32_t g_verdict_req = 0, g_lock = 0;
static char g_title[16] = "CUSA00207", g_appver[8] = "01.09";
static struct {{ int ok, c_ok, c_pend; uint64_t addr; }} V;
static struct {{ volatile int ok; uint32_t gen, found, mem_frames; uint64_t addr, mem_addr; int zrev, seeded, mem_good; pm4_desc_t d; uint32_t w, h; }} Z;
static struct {{ int ok; uint64_t addr; }} ZP;
static struct {{ struct {{ int ok; uint64_t addr; }} v, z; }} GC;
static struct {{ uint32_t scans; uint64_t t_scan; }} P;
static struct {{ int mode; struct {{ uint32_t budget_us; }} pf; pm4_resume_t rs; }} R;
static struct {{ pm4_desc_t zcap; int zrev; }} S;
static struct {{ uint32_t walk_ms; }} g_gvwc;
static pm4_resume_t g_scan_rs;
static int z_stale_now(void) {{ return g_stale; }}
static int gvc_has_v(void) {{ return 0; }}
static int cam_searching_now(void) {{ return g_cam_searching; }}
static void gvs_cam_only_tick(uint64_t n) {{ (void)n; }}
static void gvs_found(void) {{}}
static void gvs_verdict_flush(const char *k, const char *d) {{ (void)k; (void)d; }}
static void gvw_note(const char *f, ...) {{ (void)f; }}
static void gvs_prof_line(const char *s) {{ (void)s; }}
static void gvs_cost(uint64_t n) {{ (void)n; }}
static void gvs_cands(void) {{}}
static void gvs_slow_tick(uint64_t n) {{ (void)n; }}
static void pm4_resume_abort(pm4_resume_t *r) {{ memset(r, 0, sizeof(*r)); }}
static void pm4_resume_policy(pm4_resume_t *r, uint32_t p, uint32_t g) {{ r->max_pieces = p; r->gap = g; }}
static uint32_t z_write_begin(void) {{ return ++Z.gen; }}
static void z_write_end(uint32_t g) {{ Z.gen = g + 1u; }}
{note_fn}
static void step_scan(pm4_frame_t *f) {{ {snip} }}
static void step_new_z(uint64_t base)
{{
    pm4_rt_t z_rt; memset(&z_rt, 0, sizeof(z_rt));
    z_rt.base = base; z_rt.w = 1920; z_rt.h = 1080;
    const pm4_rt_t *z = &z_rt;
    int same = 0, ok = 1;
{z_snip}
}}
{tick_head}
int main(void)
{{
    (void)g_mv_pin_hint;
    /* 1) CUSA00207 30 fps walk cap is 5 ms, and a 20 ms catch-up frame after a 42 ms delayed scan frame MUST NOT uncap to 25 ms! */
    ASSERT(GVS_30FPS_WALK_US <= 5000u);
    uint64_t t = 1000000ull;
    gv_note_flip_dt(t);
    t += 33333ull; gv_note_flip_dt(t);
    t += 42000ull; gv_note_flip_dt(t);   /* piece 1 delayed flip */
    t += 20000ull; gv_note_flip_dt(t);   /* catch-up flip (< 28 ms raw dt!) */
    ASSERT(g_flip_dt_us >= GVS_SLOW_FRAME_DT_US);
    R.mode = PM4_FULL; R.pf.budget_us = 10000u;
    {blk}
    ASSERT(R.pf.budget_us <= 5000u);

    /* 2) CUSA00207 family hint pin (g_mv_npin=1, g_mv_pin_hint=1) MUST NOT block ZERO_CAND_3SCANS g_search_slow=1,
     * and returning from a temporary copy-depth flap (08eb1d0000 -> 08d05f0000) re-enters g_search_slow=1! */
    pm4_frame_t f; memset(&f, 0, sizeof(f));
    f.draws = 900u; g_scan_rs.result = 1;
    Z.ok = 1; Z.addr = 0x08d05f0000ull; ZP.ok = 1; ZP.addr = Z.addr;
    for (int i = 0; i < 3; i++) step_scan(&f);
    gvs_tick(2000000ull);
    ASSERT(g_search_slow == 1 && R.rs.gap == 3u);

    step_new_z(0x08eb1d0000ull);
    ASSERT(g_search_slow == 0);
    step_new_z(0x08d05f0000ull);
    ZP.ok = 1; ZP.addr = Z.addr;
    for (int i = 0; i < 3; i++) step_scan(&f);
    gvs_tick(3000000ull);
    ASSERT(g_search_slow == 1 && R.rs.gap == 3u);

    /* Own pin (g_mv_pin_hint=0) still blocks g_search_slow as intended */
    g_search_slow = 0; g_zero_slow = 0; g_zero_cand_gp = 0; g_mv_pin_hint = 0;
    for (int i = 0; i < 3; i++) step_scan(&f);
    gvs_tick(4000000ull);
    ASSERT(g_search_slow == 0);
    printf("R CUSA00207: 30 fps catch-up smoothed (budget %u us <= 5 ms), family pin hint enters/re-enters g_search_slow\\n",
           (unsigned)R.pf.budget_us);
    printf("DRIVER OK\\n");
    return 0;
}}
"""
    out = T.run_c("camlive_r", code)
    print([x for x in out.splitlines() if x.startswith("R ")][0])


def main() -> None:
    part_a()
    part_b()
    part_c()
    part_d()
    part_e()
    part_f()
    part_g()
    part_h()
    part_i()
    part_j()
    part_k()
    part_l()
    part_m()
    part_n()
    part_o()
    part_p()
    part_q()
    part_r()
    print("test_camlive: OK")


if __name__ == "__main__":
    main()
