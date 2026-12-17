#!/usr/bin/env python3
"""CAMPROD (CAMCAP round 9): the camera on the normal (non-camcap) path of a title without game vectors.

 A. The watchdog (camcb.c cam_cap_vote + cam_wd_vote) on real self-checks (camcb.c cam_cap_check on the ZCAM-like samples
    of test_camcap part B, an infinite reversed-Z camera, 0.3 px noise, 6 % moving-object outliers):
      - a correct moving camera for 60 checks, every 3rd one with 70 % object outliers (a check that fails): never trips;
      - then the followed buffer holds ANOTHER camera (turning the other way): dropped within CAM_WD_FAIL moving checks;
      - a frozen matrix (the buffer stopped updating) while the game camera moves: dropped within CAM_WD_FAIL checks;
      - a still camera for 300 checks (right or frozen matrix): never trips (still checks do not vote).
 B. Wiring (read in the sources): camcap's camera rules apply on the normal path only in the no-vector state
    (gvcam_no_vectors: not searched for vectors, or the search gave up), so a title with game vectors keeps the old rules
    until its search ends; the follow's copy rules only with the self-check (camcap / CAMPROD), cam_mv keeps its own; the follow for camvec runs only with the camvec file at load, without camcap and cam_mv,
    trusted (30/30) only, never read by the canvas; the production LOCK rule is untouched (no LOCK vote from CAMPROD);
    the watchdog kills the follow (camfol_die) so camvec gets no pairs; the self-check gets the pair also when the canvas
    build captured (round 7's camvec starved it); dev-only arming.
 D. R10 CAMTRUST: the trust state machine (camcb.c cam_ts_vote: K passes in a row, a fail resets, M fails switch the
    candidate, then the watchdog), candidates by buffer + offset (cam_same_buffer), the pixel vote (cam_vote_pair) on
    synthetic fields, and the wiring (vote-only cv8 frames, the harvest mailbox, LOCK). The camraw proof itself:
    camcap/r10/camvote_offline.py + parity.py (C == Python on 9 real pairs).
 E. R11 integration: the frame kind + the route of c236tier.h + the state machine over a session (a camera that goes
    wrong after trust is dropped through the witness frames), and the A3 map (no overlap within a mode, from the table
    the code's asserts use; ORDSEL's offsets from gd8 / rs8; CAMVEC outside the tier's work).
 G. R12b: the stream scan (camcb.c cam_ud_first) on synthetic PM4 streams, and the follow over a session against
    fee26a0 (the console case: the game one frame ahead at an even 30, walks that time out -> the cascade).
 H. R12c: transition fails count as one episode, a candidate that never votes is dropped and the search goes round.
 C. R9b memory (the real gv.c gvcam_map_block / gvcam_unmap_block on stubs): enough FlexibleMemory -> FlexibleMemory as
    today; below need + 16 MB on the no-vector path -> DirectMemory (main.c alloc_gv_dm_only: its 256 MB margin, no
    FlexibleMemory fallback), kept mapped and reused; refused -> NULL and 'not mapped' (the camera stays off); a title
    with vectors, camcap or no helper -> today's refusal.
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_cammv as T    # noqa: E402
import test_camcap as C   # noqa: E402  (the camera construction and the ZCAM-like samples of its part B)

SRC = T.SRC
ROOT = T.ROOT

A_MAIN = r"""
static int wd_run(cam_wd_t *wd, const proj_t *pr, const pose_t *game0, const pose_t *game1, const pose_t *fol0,
                  const pose_t *fol1, double outl)
{
    double M0[16], M1[16];
    cam_vp_t v0, v1;
    cam_cap_check_t k;
    make_samples(pr, game0, game1, 0.3, outl);
    vp_of(pr, fol0, M0, &v0); vp_of(pr, fol1, M1, &v1);
    int st = cam_cap_check(&v0, &v1, samp, 3600, 80, 24.f, 1, 1920, 1080, &k);
    int vote = cam_cap_vote(st, &k);
    return cam_wd_vote(wd, vote) ? 100 + vote : vote;
}
static pose_t pose_at(int k)
{   /* a walk with turns: yaw rate changes sign every 9 frames, forward motion 0.2 m per frame */
    pose_t p = { 0.1, 0.02, { 10, 1.7, -4 } };
    double yaw = 0.1;
    for (int i = 0; i < k; i++) { yaw += ((i / 9) % 2 ? -0.03 : 0.035); p.c[0] += 0.2 * dsin(yaw); p.c[2] += 0.2 * dcos(yaw); }
    p.yaw = yaw; p.pitch = 0.02 + 0.002 * (double)(k % 10);   /* (the Taylor dsin of test_camcap has no range reduction) */
    return p;
}
int main(void)
{
    proj_t inf = { 0.8552, 0.8552 * 16.0 / 9.0, 0, 0.2, 1 };
    cam_wd_t wd;
    memset(&wd, 0, sizeof(wd));
    int fails_ok = 0, trip_at = -1;
    for (int k = 1; k <= 60; k++) {
        pose_t a = pose_at(k - 1), b = pose_at(k);
        int r = wd_run(&wd, &inf, &a, &b, &a, &b, (k % 3) == 0 ? 0.7 : 0.06);
        if (r >= 100) trip_at = k;
        if (r % 100 == CAM_VOTE_FAIL) fails_ok++;
    }
    printf("A correct moving camera: 60 checks, pass %u fail %u still %u none %u (every 3rd with 70 %% object outliers), tripped %d\n",
           wd.pass, wd.fail, wd.still, wd.none, wd.tripped);
    ASSERT(!wd.tripped && trip_at < 0 && wd.pass >= 35u && fails_ok >= 15);
    /* the followed buffer now holds another camera: it turns the other way and stands elsewhere */
    int n_after = 0;
    for (int k = 61; k <= 80 && !wd.tripped; k++) {
        pose_t a = pose_at(k - 1), b = pose_at(k);
        pose_t oa = a, ob = b;
        oa.yaw = -a.yaw + 0.4; ob.yaw = -b.yaw + 0.4; oa.c[0] += 30; ob.c[0] += 30;
        int r = wd_run(&wd, &inf, &a, &b, &oa, &ob, 0.06);
        n_after++;
        if (r >= 100) trip_at = k;
    }
    printf("A another camera from check 61: tripped after %d moving checks (CAM_WD_FAIL %u, window %u)\n", n_after, CAM_WD_FAIL,
           CAM_WD_WIN);
    ASSERT(wd.tripped && n_after <= (int)CAM_WD_FAIL);
    /* a frozen matrix while the game camera moves */
    memset(&wd, 0, sizeof(wd));
    for (int k = 1; k <= 20; k++) { pose_t a = pose_at(k - 1), b = pose_at(k); (void)wd_run(&wd, &inf, &a, &b, &a, &b, 0.06); }
    ASSERT(!wd.tripped);
    n_after = 0;
    pose_t fz = pose_at(20);
    for (int k = 21; k <= 40 && !wd.tripped; k++) {
        pose_t a = pose_at(k - 1), b = pose_at(k);
        (void)wd_run(&wd, &inf, &a, &b, &fz, &fz, 0.06);
        n_after++;
    }
    printf("A frozen matrix from check 21 while the game moves: tripped after %d moving checks\n", n_after);
    ASSERT(wd.tripped && n_after <= (int)CAM_WD_FAIL);
    /* a still camera: right matrix, then a frozen (equally still) one */
    memset(&wd, 0, sizeof(wd));
    pose_t s = pose_at(5);
    for (int k = 0; k < 300; k++) (void)wd_run(&wd, &inf, &s, &s, &s, &s, k % 2 ? 0.06 : 0.0);
    printf("A still camera: 300 checks, still %u pass %u fail %u none %u, tripped %d\n", wd.still, wd.pass, wd.fail, wd.none,
           wd.tripped);
    ASSERT(!wd.tripped && wd.fail == 0u && wd.still >= 250u);
    /* the vote rule is camcap's (round 3): the thresholds */
    cam_cap_check_t k0;
    memset(&k0, 0, sizeof(k0));
    k0.n_far = 63; ASSERT(cam_cap_vote(CAM_HOM_OK, &k0) == CAM_VOTE_NONE);
    k0.n_far = 64; k0.med_cam_far = 0.9f; k0.med_zero_far = 0.9f; ASSERT(cam_cap_vote(CAM_HOM_OK, &k0) == CAM_VOTE_STILL);
    k0.med_cam_far = 5.f; k0.med_far = 2.0f; k0.in2_far = 0.5f; ASSERT(cam_cap_vote(CAM_HOM_OK, &k0) == CAM_VOTE_PASS);
    k0.in2_far = 0.49f; ASSERT(cam_cap_vote(CAM_HOM_OK, &k0) == CAM_VOTE_FAIL);
    ASSERT(cam_cap_vote(CAM_HOM_CUT, &k0) == CAM_VOTE_NONE);
    printf("A vote thresholds = camcap round 3 (64 far samples, still < 1 px, pass <= 2 px with >= 50 %% within 2 px)\n");
    return 0;
}
"""


def part_a():
    pre = C.B_MAIN.split('int main(void)')[0]
    out = T.run_c('camprod_a', T.PRE + '#include <string.h>\n' + pre + A_MAIN)
    print(out, end='')


def part_b():
    gv = (SRC / 'gv.c').read_text(encoding='utf-8')
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    cf = (SRC / 'camfollow.h').read_text(encoding='utf-8')
    ct = (SRC / 'c236tier.h').read_text(encoding='utf-8')
    gc = (SRC / 'gvcam.h').read_text(encoding='utf-8')
    # the no-vector state and the rules
    nv = gv[gv.index('static int gvcam_no_vectors(void)\n{'):]
    nv = nv[:nv.index('\n}\n')]
    # R11 (review 5): the retry window after a give-up is not the no-vector state
    assert 'return !g_mvfg || (__atomic_load_n(&g_mvw_gaveup, __ATOMIC_RELAXED) && !g_mvw_retry_pend) ||' in nv
    # R11 (review 3 / 4): the gvcam rules and the zfix only for camcap and CAMPROD (a public build runs 5832004's gvcam)
    assert '#define GVCAM_RULES() (g_camcap ? !g_camcap_r2 : (g_camrun && gvcam_no_vectors()))' in gv
    assert '#define GVCAM_ZFIX_ON() (g_camcap || (g_camrun && gvcam_no_vectors()))' in gv
    assert '#define GVCAM_ZFIX_ON() 0' in gc and 'if (GVCAM_ZFIX_ON() && (curr_vp.zmode == CAM_Z_STD) == (z_rev != 0))' in gc
    for m in ('#define CF_CPU_NEED (CF_RULES() ? PROT_CPU_READ : (PROT_CPU_READ | MEM_WB_ONION))',
              '#define CF_RULES() (g_camcap ? !g_camcap_r2 : (g_camrun && !g_cammv && gvcam_no_vectors()))',
              '#define CF_GPU_ONLY(flags, stage, prefer) (CF_RULES() ? \\',
              '#define GVCAM_STUCK_RETRY(st0, st1, d0, d1) (GVCAM_RULES() && gvcam_mem_kept() && camcap_stuck_retry((st0), (st1), (d0), (d1)))',
              '#define GVCAM_STRICT_WATCH() (GVCAM_RULES())',
              '#define CF_RUN() (g_cammv || (g_camrun && gvcam_no_vectors()))'):
        assert m in gv, m
    # the old branch of every rule is the default of gvcam.h / camfollow.h (a title with vectors keeps it)
    assert '(((flags) & PM4_CAMF_CS) || (stage) == CAM_STAGE_CS || (prefer)))' in gv
    assert '#define GVCAM_STRICT_WATCH() 0' in gc and '#define GVCAM_STUCK_RETRY(st0, st1, d0, d1) 0' in gc
    assert '#define CF_CPU_NEED (PROT_CPU_READ | MEM_WB_ONION)' in cf and '#define CF_RUN() (g_cammv)' in cf
    # margins and the untrusted follow stay camcap-only
    assert '#define GVCAM_MAP_MARGIN() (g_camcap ? (2u << 20) : (16u << 20))' in gv
    # R10: CAMPROD follows the voted candidate before trust (read-only); camcap / cam_mv as before (part D)
    assert '(GCAM.trusted_any || (g_camcap && !g_camcap_r2 && camcap_untrusted_ok()))' in gv
    # the follow's gates
    assert 'return CF_RUN() && g_camcb && !g_scan_only && CF_FOLLOW_ARMED() && !CF.dead;' in cf
    assert 'g_cammv' not in cf[cf.index('static int camfol_on(void)'):cf.index('int gv_cam_mv_capture(')].replace(
        'g_cammv_conf', ''), 'every follow gate goes through CF_RUN()'
    assert 'int gv_cam_mv_on(void) { return g_cammv && !g_camcap; }' in gv, 'the canvas reads cam_mv only'
    # arming: dev build, the camvec file at load, no camcap, no cam_mv; LOCK rule untouched (only camcap votes)
    ld = cc[cc.index('static void camprod_load(void)'):cc.index('void gv_camcap_load(void)')]
    assert '#if defined(VCFG_DEV_REMOTE) && VCFG_DEV_REMOTE' in ld and 'GV_DIR "/camvec"' in ld
    assert ld.index('if (fd < 0) return;') < ld.index('g_camrun = 1;') and ld.index('if (g_cammv) {') < ld.index('g_camrun = 1;')
    assert 'if (g_camcap || !g_camcb || g_scan_only) return;' in ld
    for s in ('g_mvfg', 'g_egomo', 'g_cammv = 1', 'MARGIN'):
        assert s not in ld.replace('if (g_cammv) {', ''), s
    ck = cc[cc.index('void gv_camcap_check('):cc.index('static const char *camcap_state(void)')]
    assert ck.index('if (g_camrun) {') < ck.index('gv_cam_mv_confirm(conf)') and 'return;\n    }\n    // the vote for SEARCH' in ck
    assert 'camfol_die("CAMPROD watchdog: the followed camera failed the self-check");' in ck
    assert 'cam_wd_vote(&CC.wd, vote)' in ck and 'cam_cap_vote(a.status, &a)' in ck and '(ha && GCAM.trusted_any)' in ck
    # the self-check's pair when the canvas build captured
    vp = cc[cc.index('int gv_camvec_pair('):cc.index('static int camcap_ring_get(')]
    assert 'camcap_note(fs, got, &old, old_ok);' in vp and 'uint32_t fs = CC.seq + 1u;' in vp and \
        'if (!(g_camcap || g_camrun) || !g_cfm || !camfol_on()) return 0;' in vp
    # camvec on the tier: camcap or CAMPROD
    assert ct.count('gv_camvec_allowed()') == 3 and 'gv_camcap_on()' not in ct
    assert 'int gv_camvec_allowed(void) { return g_camcap || g_camrun; }' in cc
    # the 20 s line
    assert '"CAMPROD %s | cand #%d %010llx +%u dw fx %.3f' in cc and 'CAMPROD watchdog tripped' in cc   # R10 line
    print('B wiring: rules only in the no-vector state (vector titles keep the old rules), follow for camvec trusted-only, '
          'no canvas use, no LOCK vote, watchdog -> camfol_die, self-check pair from the build, dev-only arming')


C_MAIN = r"""
#include <stdio.h>
#include <string.h>
#include "camcb.c"
static size_t fake_flex = 0; static int fake_fq = 0, novec = 1, g_camcap = 0, g_camrun = 1, flex_maps = 0, munmaps = 0;
static char lastsay[256];
static uint8_t arena[8][0xc0000];
static int na = 0;
static int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = fake_flex; return fake_fq ? 0 : -1; }
static void gvp_say(const char *s) { strncpy(lastsay, s, 255); }
static void *gvp_map(size_t sz, size_t margin, const char *what)
{   /* gvpairs.h: refuses below need + margin, logs it */
    if (!fake_fq || fake_flex < sz + margin) { snprintf(lastsay, 255, "PAIRS %s: ... not mapped", what); return NULL; }
    flex_maps++; return arena[na++];
}
static int sceKernelMunmap(void *p, size_t sz) { (void)p; (void)sz; munmaps++; return 0; }
static int gvcam_no_vectors(void) { return novec; }
@FNS@
int main(void)
{
    const size_t CPU = 0xc0000, M16 = 16u << 20;
    /* the pure rule */
    ASSERT(cam_mem_pick(1, CPU + M16, CPU, M16, 1) == CAM_MEM_FLEX);
    ASSERT(cam_mem_pick(1, CPU + M16 - 1, CPU, M16, 1) == CAM_MEM_DIRECT);
    ASSERT(cam_mem_pick(1, CPU + M16 - 1, CPU, M16, 0) == CAM_MEM_OFF);
    ASSERT(cam_mem_pick(0, 1u << 30, CPU, M16, 0) == CAM_MEM_OFF && cam_mem_pick(0, 1u << 30, CPU, M16, 1) == CAM_MEM_DIRECT);
    ASSERT(cam_mem_pick(1, 100, CPU, M16, 1) == CAM_MEM_DIRECT);   /* free < need: no unsigned wrap */
    /* the real gvcam_map_block / gvcam_unmap_block (gv.c); R11: DirectMemory only from blocks camprod_load preallocated */
    g_gvdm[0].p = arena[6]; g_gvdm[0].sz = CPU; g_gvdm[1].p = arena[7]; g_gvdm[1].sz = 0x10000;
    fake_fq = 1; fake_flex = 0x3600000;                     /* CUSA08519 at frame 120: enough FlexibleMemory */
    void *a = gvcam_map_block(CPU, M16, "cam_cb cpu");
    ASSERT(a && flex_maps == 1 && !gvdm_is(a));
    ASSERT(gvcam_unmap_block(a, CPU) == 0 && munmaps == 1);  /* FlexibleMemory: unmapped as before */
    fake_flex = 0xb00000;                                    /* 11 MB in gameplay (console 035439) */
    void *b = gvcam_map_block(CPU, M16, "cam_cb cpu");
    ASSERT(b == arena[6] && gvdm_is(b) && strstr(lastsay, "DirectMemory WB_ONION instead") && strstr(lastsay, "free 0xb00000"));
    ASSERT(gvcam_unmap_block(b, CPU) == 0 && munmaps == 1);  /* DirectMemory: kept mapped, not unmapped */
    ASSERT(gvcam_map_block(CPU, M16, "cam_cb cpu") == b);    /* the kept block again, no allocation */
    ASSERT(!gvcam_map_block(CPU, M16, "cam_cb cpu") && strstr(lastsay, "no preallocated"));   /* busy: no second one */
    void *c = gvcam_map_block(0x10000, M16, "cam_mv follow");
    ASSERT(c == arena[7] && gvdm_is(c));
    void *d = gvcam_map_block(0x50000, M16, "cam_cb gpu");    /* no block of that size: NULL + 'not mapped' */
    ASSERT(!d && strstr(lastsay, "not mapped"));
    novec = 0;                                               /* a title WITH vectors: exactly today's refusal */
    void *e = gvcam_map_block(CPU, M16, "cam_cb cpu");
    ASSERT(!e && strstr(lastsay, "PAIRS cam_cb cpu: ... not mapped") && !strstr(lastsay, "DirectMemory"));
    novec = 1; g_camrun = 0;                                 /* R11: not CAMPROD (public build, camcap): today's refusal */
    ASSERT(!gvcam_map_block(CPU, M16, "cam_cb cpu") && !strstr(lastsay, "DirectMemory"));
    g_camcap = 1;
    ASSERT(!gvcam_map_block(CPU, M16, "cam_cb cpu") && !strstr(lastsay, "DirectMemory"));
    printf("C memory: enough FlexibleMemory -> FlexibleMemory (unmapped as before); 11 MB free on the CAMPROD path -> a "
           "preallocated DirectMemory block, kept and reused; none left -> NULL + 'not mapped'; a title with vectors, "
           "camcap or any build without CAMPROD -> today's refusal\n");
    return 0;
}
"""


def part_c():
    import test_cammv as TM
    gv = (SRC / 'gv.c').read_text(encoding='utf-8')
    i = gv.index('static void *(*g_gv_dm_only)(size_t, size_t, int) = NULL;')
    j = gv.index('#define gvp_map(sz, margin, what) gvcam_map_block((sz), (margin), (what))')
    fns = gv[i:j].replace('static int gvcam_no_vectors(void);\n', '')
    out = T.run_c('camprod_c', T.PRE + C_MAIN.replace('@FNS@', fns))
    print(out, end='')
    mb = TM.cut(gv, 'static void *gvcam_map_block(')
    assert mb.count('gvp_map(sz, margin, what)') == 1 and 'g_gv_dm_only(' not in mb, 'R11: no allocation mid-game'
    gc = (SRC / 'gvcam.h').read_text(encoding='utf-8')
    assert 'gvp_map(g_gcm_sz, GVCAM_MAP_MARGIN(), "cam_cb cpu")' in gc and 'gvp_map(g_gcg_sz, GVCAM_MAP_MARGIN(), "cam_cb gpu")' in gc
    k = gv.index('#include "gvcam.h"')
    assert j < k < gv.index('#undef gvp_map') < gv.index('#include "camcap.h"'), 'the routing covers gvcam.h + camfollow.h only'
    mc = (SRC / 'main.c').read_text(encoding='utf-8')
    dm = TM.cut(mc, 'static void *alloc_gv_dm_only(')
    assert 'dm_avail(0x200000) >= len + 0x10000000u' in dm and 'dm_sz > 0x100000000ULL' in dm
    assert 'alloc_dm_range(0x200000L, top_e,' in dm and 'alloc_flex' not in dm and 'alloc_dm(' not in dm
    assert 'GV_SET_DM_ONLY(); gv_probe_load(alloc_gv_dm);' in mc and '#define GV_SET_DM_ONLY() ((void)0)' in mc   # R11: dev only
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    pl = TM.cut(cc, 'static void camprod_load(void)')
    assert pl.index('g_camrun = 1;') < pl.index('camprod_prealloc();'), 'the blocks at plugin load (camprod_load)'
    calls = TM.cut(cc, 'static void camvec_block_alloc(void)') + TM.cut(cc, 'static void camprod_prealloc(void)')
    assert cc.count('g_gv_dm_only(') == calls.count('g_gv_dm_only(') == 3, 'DirectMemory only at load'
    print('C wiring: gvcam.h / camfollow.h keep their gvp_map calls (routed in gv.c); DirectMemory only from camprod_load '
          '(plugin load), alloc_gv_dm_only = alloc_gv_dm\'s DirectMemory rule without a FlexibleMemory fallback')


D_MAIN = r"""
#include <string.h>
#include "camcb.c"
static float g_tx = 20.f;
static int run(cam_ts_t *ts, const char *seq)   /* p pass, f fail, s still, n none; the field's motion changes 2 px a pass */
{
    int ev = CAM_TS_EV_NONE;
    for (const char *q = seq; *q; q++) {
        int v = *q == 'p' ? CAM_VOTE_PASS : *q == 'f' ? CAM_VOTE_FAIL : *q == 's' ? CAM_VOTE_STILL : CAM_VOTE_NONE;
        int e = cam_ts_vote(ts, v, g_tx, 0.f);
        if (*q == 'p') g_tx += 2.f;
        if (e != CAM_TS_EV_NONE) ev = e;
    }
    return ev;
}
int main(void)
{
    cam_ts_t ts;
    /* K passing moving pairs in a row = trusted; still / none in between do not break or count */
    memset(&ts, 0, sizeof(ts)); g_tx = 20.f;
    ASSERT(run(&ts, "ppsspnnp") == CAM_TS_EV_NONE && ts.state == CAM_TS_SEARCH && ts.run == 4u);
    ASSERT(run(&ts, "p") == CAM_TS_EV_TRUSTED && ts.state == CAM_TS_TRUSTED);
    /* a fail resets the run: the offline 'one frame early' burst 2 sequence (none pass fail fail) never trusts */
    memset(&ts, 0, sizeof(ts));
    ASSERT(run(&ts, "ppppf") == CAM_TS_EV_NONE && ts.run == 0u && ts.state == CAM_TS_SEARCH);
    ASSERT(run(&ts, "npff") == CAM_TS_EV_NONE && ts.state == CAM_TS_SEARCH);
    /* M fails before trust = the next candidate; R11: passes pay fails back (ppppf: 1 fail, then 4 passes repay it) */
    ASSERT(run(&ts, "ff") == CAM_TS_EV_SWITCH && ts.switches == 1u && ts.cand_fail == 0u && ts.run == 0u);
    /* the camraw proof as a session: burst 1 right (pppp n), burst 2 right (ppp n p) -> trusted at the 5th pass */
    memset(&ts, 0, sizeof(ts)); g_tx = 20.f;
    ASSERT(run(&ts, "ppppn") == CAM_TS_EV_NONE);
    ASSERT(run(&ts, "p") == CAM_TS_EV_TRUSTED);
    /* after trust the same vote is the watchdog: 5 of the last 6 moving votes failed = dropped; still never trips */
    ASSERT(run(&ts, "ssssssssssnnnn") == CAM_TS_EV_NONE && ts.state == CAM_TS_TRUSTED);
    ASSERT(run(&ts, "fpff") == CAM_TS_EV_NONE && ts.state == CAM_TS_TRUSTED);
    /* R11b (rule 3): a drop goes back to searching with 2x the passes; the 3rd drop is for the session */
    ASSERT(run(&ts, "ff") == CAM_TS_EV_REARM && ts.state == CAM_TS_SEARCH && ts.k_need == 2u * CAM_TS_K && ts.drops == 1u);
    ASSERT(run(&ts, "ppppp") == CAM_TS_EV_NONE && ts.state == CAM_TS_SEARCH);   /* 5 are not enough now */
    ASSERT(run(&ts, "ppppp") == CAM_TS_EV_TRUSTED);
    ASSERT(run(&ts, "fffff") == CAM_TS_EV_REARM && ts.k_need == 4u * CAM_TS_K);
    ASSERT(run(&ts, "pppppppppppppppppppp") == CAM_TS_EV_TRUSTED);
    ASSERT(run(&ts, "fffff") == CAM_TS_EV_DROPPED && ts.state == CAM_TS_DROPPED);
    ASSERT(run(&ts, "pppppp") == CAM_TS_EV_NONE && ts.state == CAM_TS_DROPPED);   /* 3 drops: for the session */
    /* R11 (review 7): a steady pan (the field's motion constant) never trusts, however many passes: a lagged matrix
       matches F there; the first change of >= max(4 px, 20 %) completes the trust */
    memset(&ts, 0, sizeof(ts));
    for (int i = 0; i < 40; i++) ASSERT(cam_ts_vote(&ts, CAM_VOTE_PASS, 30.f + 0.5f * (float)(i % 2), 0.f) == CAM_TS_EV_NONE);
    ASSERT(ts.state == CAM_TS_SEARCH && ts.run == 40u);
    ASSERT(cam_ts_vote(&ts, CAM_VOTE_PASS, 36.5f, 0.f) == CAM_TS_EV_TRUSTED);   /* 6.5 px from the first pass (30 px) */
    memset(&ts, 0, sizeof(ts));   /* a direction change counts too */
    for (int i = 0; i < 4; i++) cam_ts_vote(&ts, CAM_VOTE_PASS, 30.f, 0.f);
    ASSERT(cam_ts_vote(&ts, CAM_VOTE_PASS, 29.f, 7.f) == CAM_TS_EV_TRUSTED);
    /* a wrong candidate (every moving pair fails, the 'bind 3' hypotheses) is left after M moving pairs, still pairs
       do not count against it */
    memset(&ts, 0, sizeof(ts));
    ASSERT(run(&ts, "fsssff") == CAM_TS_EV_NONE && run(&ts, "f") == CAM_TS_EV_SWITCH);
    /* candidates by buffer + offset: the double buffer and another binding of it are one candidate */
    ASSERT(cam_same_buffer(0x08a065c180ull, 265, 0, 0x08a065ba00ull, 265, 0));     /* the two halves, 0x780 apart */
    ASSERT(cam_same_buffer(0x08a065c180ull, 265, 0, 0x08a065c180ull, 265, 0));     /* another binding, same buffer */
    ASSERT(!cam_same_buffer(0x08a065c180ull, 265, 0, 0x08a065c180ull, 281, 0));    /* another offset */
    ASSERT(!cam_same_buffer(0x08a065c180ull, 265, 0, 0x08a065c180ull, 265, 1));    /* another layout */
    ASSERT(!cam_same_buffer(0x08a065c180ull, 265, 0, 0x08a0700000ull, 265, 0));    /* another allocation */
    printf("D trust: %u passing moving pairs in a row with a change of motion (still / none neither count nor break, a "
           "fail resets), %u fails -> next candidate, then the same vote as the watchdog (%u of %u); one candidate per "
           "buffer + offset\n", CAM_TS_K, CAM_TS_M, CAM_WD_FAIL, CAM_WD_WIN);
    /* the vote itself on synthetic fields: F = a pan with perspective + noise, the right camera = F + 0.5 px, a wrong one =
       F shifted by 10 px, a still frame, and too few textured blocks */
    static float F[120 * 68 * 2], cam[120 * 68 * 2];
    static uint8_t l2[480 * 270];
    uint32_t r = 12345u;
    for (int i = 0; i < 480 * 270; i++) { r = r * 1664525u + 1013904223u; l2[i] = (uint8_t)(r >> 24); }
    for (int by = 0; by < 68; by++)
        for (int bx = 0; bx < 120; bx++) {
            float x = (bx - 60) / 60.f, y = (by - 34) / 34.f;
            F[2 * (by * 120 + bx)] = 30.f + 8.f * x * x; F[2 * (by * 120 + bx) + 1] = 3.f * x * y;
        }
    cam_pv_t o;
    for (int i = 0; i < 120 * 68 * 2; i++) cam[i] = F[i] + ((i & 1) ? 0.3f : -0.4f);
    static uint8_t l2a[480 * 270];   /* L2 of A: B shifted by 5 texels = a true pan of 20 display px (B -> A +20) */
    for (int y = 0; y < 270; y++) for (int x = 0; x < 480; x++) l2a[y * 480 + x] = l2[y * 480 + (x >= 5 ? x - 5 : 0)];
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_PASS && o.cam_med < 0.6f && o.n > 6000u && o.tx > 30.f);
    float pass_med = o.cam_med;
    /* R11b: a fail needs a field the pixels confirm: F = the true pan (20 px, A = B shifted), the camera 10 px off */
    for (int i = 0; i < 120 * 68 * 2; i++) F[i] = (i & 1) ? 0.f : 20.f;
    for (int i = 0; i < 120 * 68 * 2; i++) cam[i] = F[i] + ((i & 1) ? 0.f : 10.f);
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_FAIL && o.nconf > 6000u && o.sadc > 4.f * o.sadf);
    for (int i = 0; i < 120 * 68 * 2; i++) cam[i] = 0.f;
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_FAIL && o.cam_med > 15.f);   /* a frozen matrix while F moves */
    /* R11b (rule 1): the tier lost the turn - its field is garbage (random 0-40 px per 4 x 4 blocks), the camera is right
       (the true 20 px): never a fail, the field is not confident */
    for (int by = 0; by < 68; by++)
        for (int bx = 0; bx < 120; bx++) {
            uint32_t q = (uint32_t)((by / 4) * 31 + bx / 4) * 2654435761u;
            F[2 * (by * 120 + bx)] = (float)(q >> 27) * 1.25f; F[2 * (by * 120 + bx) + 1] = (float)((q >> 22) & 31u) * 1.25f - 20.f;
            cam[2 * (by * 120 + bx)] = 20.f; cam[2 * (by * 120 + bx) + 1] = 0.f;
        }
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) != CAM_VOTE_FAIL);
    for (int i = 0; i < 120 * 68 * 2; i++) { F[i] = (i & 1) ? 0.f : 0.3f; }   /* the tier saw no motion at all */
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) != CAM_VOTE_FAIL);
    for (int i = 0; i < 120 * 68 * 2; i++) F[i] = (i & 1) ? 0.f : 10.f;       /* half the motion */
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) != CAM_VOTE_FAIL);
    for (int i = 0; i < 120 * 68 * 2; i++) F[i] = (i & 1) ? 0.f : 20.f;
    for (int i = 0; i < 120 * 68 * 2; i++) F[i] = cam[i] = 0.05f;
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_STILL);
    memset(l2, 128, sizeof(l2));
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_NONE && o.n == 0u);          /* no texture: no blocks */
    ASSERT(o.why == CAM_PV_WHY_BLOCKS);
    for (int i = 0; i < 480 * 270; i++) { r = r * 1664525u + 1013904223u; l2[i] = (uint8_t)(r >> 24); }
    for (int i = 0; i < 120 * 68 * 2; i++) { F[i] = (i & 1) ? 0.f : 120.f; cam[i] = F[i] + 1.0f; }
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_NONE && o.why == CAM_PV_WHY_REACH);   /* |F| 120 > the reach */
    for (int by = 0; by < 68; by++)   /* a pan the single translation explains exactly: the camera cannot beat it */
        for (int bx = 0; bx < 120; bx++) { F[2 * (by * 120 + bx)] = 20.f; F[2 * (by * 120 + bx) + 1] = 0.f; }
    for (int y = 0; y < 270; y++) for (int x = 0; x < 480; x++) l2a[y * 480 + x] = l2[y * 480 + (x >= 5 ? x - 5 : 0)];
    for (int i = 0; i < 120 * 68 * 2; i++) cam[i] = F[i] + ((i & 1) ? 0.f : 1.0f);   /* a right camera at 1 px: never a fail */
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_NONE && o.why == CAM_PV_WHY_AMBIG);
    memcpy(l2a, l2, 0);   /* (l2 was re-randomised above: rebuild A for the 20 px pan) */
    for (int y = 0; y < 270; y++) for (int x = 0; x < 480; x++) l2a[y * 480 + x] = l2[y * 480 + (x >= 5 ? x - 5 : 0)];
    for (int i = 0; i < 120 * 68 * 2; i++) cam[i] = F[i] + ((i & 1) ? 0.f : 3.0f);   /* 3 px: > tol and worse than it */
    ASSERT(cam_vote_pair(cam, F, l2, l2a, &o) == CAM_VOTE_FAIL);
    printf("D vote: right camera pass (%.2f px), shifted 10 px fail, frozen matrix fail, a right camera over a garbage / "
           "zero / half field never fails, still frame still, flat frame none\n",
           (double)pass_med);
    return 0;
}
"""


def part_d():
    out = T.run_c('camprod_d', T.PRE + D_MAIN)
    print(out, end='')
    gv = (SRC / 'gv.c').read_text(encoding='utf-8')
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    ct = (SRC / 'c236tier.h').read_text(encoding='utf-8')
    assert '#define CF_FOLLOW_ARMED() (g_camrun ? camtrust_armed() : (GCAM.trusted_any || (g_camcap && !g_camcap_r2 && camcap_untrusted_ok())))' in gv
    assert '#define CF_FOLLOW_CAND(c) (g_camrun ? camtrust_is_cand((const void *)(c)) : (c)->tr.trusted' in gv
    assert 'if (!g_camcb || !GCAM.trusted_any) return 0;' in gv   # LOCK as before ...
    vp = cc[cc.index('int gv_camvec_pair(uint32_t seq, int zrev, float h[16])\n{'):cc.index('uint32_t gv_camvec_pair_gen(void)')]
    assert 'cam_ts_frame_kind(__atomic_load_n(&CT.ts.state, __ATOMIC_ACQUIRE), &CT.wit_n, cpx)' in vp
    assert 'if (CQ.vchain < 2u) { CT.unverified_pairs++; return 0; }' in vp, 'R11b: only verified consecutive pairs'
    assert 'int got = camcap_capture(fs, &old, &old_ok, 0);' in vp, 'R11: no walk inside the canvas build'
    assert 'if (g_cvpair_fs == fs) {' in vp, 'R11: a repeat build reuses the pair'
    assert 'if (!g_camcap || !zs || !n) return;   // R10' in cc, 'no ZCAM check for CAMPROD'
    assert 'gv_cv_route(cvpr, cvm, &pend, &vote);' in ct and \
        'if (vote) { cv_c236_cvv_seq = seq; cv_c236_cvv_gen = gv_camvec_pair_gen(); cv_c236_cv_vpairs++; }' in ct
    assert 'gv_camtrust_harvest(cv_c236_cvv_gen, c1, fc, l2, l2p);' in ct and 'cv_c236_cr_l2p = (uint64_t)tb[44]' in ct   # R11b: + L2 prev
    io = cc[cc.index('static void camtrust_io(void)'):cc.index('// R7: the canvas build of seq')]
    assert 'if (g != __atomic_load_n(&CT.gen, __ATOMIC_ACQUIRE)) { CT.gen_drops++; return; }' in io and 'camtrust_pick();' in io
    assert 'camfol_die("CAMPROD watchdog: the trusted camera failed the pixel vote");' in io
    assert 'GCAM.trusted_any = 1;' in io, '... the vote trusts the camera for the search like 30/30 (cam-only end, LOCK)'
    assert 'cam_ts_vote(&CT.ts, vote, v.tx, v.ty)' in io
    pk = cc[cc.index('static void camtrust_pick(void)'):cc.index('static void camtrust_io(void)')]
    assert 'CF.ok = 0' not in pk and 'memset(&CQ' not in pk, 'R11: the IO thread no longer writes the follow state'
    ap = cc[cc.index('static void camtrust_apply(void)\n{'):cc.index('static int camtrust_failed(')]
    assert 'CF.ok = 0; CF.va_ovr = 0; CF.same_n = 0;' in ap and 'memset(&CQ, 0, sizeof(CQ));' in ap
    fo = (SRC / 'camfollow.h').read_text(encoding='utf-8')
    assert 'int r = CF_FOLLOW_RANK(&GCAM.cand[c]);' in fo and 'if (r > w_rank) { w_rank = r; w = k; ci = c; }' in fo
    assert '#define CF_FOLLOW_RANK(c) 1' in fo and 'pf->budget_us = CF_WALK_BUDGET();' in fo, 'cam_mv: the first match, 2 ms'
    capdef = 'static int camcap_capture(uint32_t seq, cam_vp_t *prev_out, int *prev_ok, int allow_walk)\n{'
    cp = cc[cc.index(capdef):cc.index('// ---- CAMTRUST')]
    assert 'camtrust_apply();' in cp and 'if (!allow_walk) { CQ.nowalk++; return 0; }' in cp
    assert 'if (g_cc_walk_fail >= CAMCAP_WALK_FAILS && (++g_cc_walk_n % CAMCAP_WALK_EVERY) != 0u)' in cp, 'bounded walks'
    assert 'if (was_recheck) {' in cp and 'if (camcap_cheap(seq)) return 1;' in cp
    ch = cc[cc.index('static int camcap_cheap(uint32_t seq)'):cc.index(capdef)]
    assert 'gap > CAMCAP_GAP_MAX' in ch and 'CQ.ambig++' not in ch and 'cam_chain_step(&CQ.vchain, gap > 1u ? CAM_CAP_CHEAPGAP : CAM_CAP_CHEAP1);' in ch
    import test_cammv as TM
    fe = TM.cut(cc, 'static void camcap_frame_end(void)\n{')
    assert 'if (g_cvdrive_seq && g_cvdrive_seq == seq) return;' in fe and 'R.frames' not in fe
    print('D R10b / R11: rank / note, bounded walks, no walk in the build, repeat builds, the switch applied by the follow '
          'thread, the cheap half verified by content, witness frames, the motion change')


E_MAIN = r"""
#include <string.h>
#include "camcb.c"
/* R11b integration: the real frame kind (cam_ts_frame_kind), the real route (cam_cv_route), the real follow chain
   (cam_chain_step) and the real state machine (cam_ts_vote) over a session of tier frames:
   1. searching: every verified pair is voted; trust after 5 passes with a change of motion;
   2. trusted, slow motion: consumed, a witness at most every CAM_TS_WITNESS pairs;
   3. trusted, a fast turn (> CAM_TS_WITNESS_PX): no witness at all - the camera stays trusted (the console's 053030 drop:
      witnesses during the turn compared the camera with the tier's own lost field);
   4. a follow with gaps: no pair, no vote;
   5. the camera goes wrong (slow motion, the field confident): dropped -> back to searching within 5 witness frames. */
static cam_ts_t ts;
static uint32_t wit, chain;
static int run_frame(int capture, float cam_px, int vote_if_asked, float tx, int *kind_out, int *voted)
{
    int pair_ok = cam_chain_step(&chain, capture);
    *voted = 0; *kind_out = -1;
    if (!pair_ok) return CAM_TS_EV_NONE;                 /* rule 2: unverified / gap: no pair */
    int kind = cam_ts_frame_kind(ts.state, &wit, cam_px);
    uint32_t pend = 0; int vote = 0;
    cam_cv_route(kind, 1u, &pend, &vote);
    *kind_out = kind;
    if (!vote) return CAM_TS_EV_NONE;
    *voted = 1;
    return cam_ts_vote(&ts, vote_if_asked, tx, 0.f);
}
int main(void)
{
    int kind, voted, ev;
    float tx = 20.f;
    memset(&ts, 0, sizeof(ts));
    ASSERT(run_frame(CAM_CAP_WALK, 20.f, CAM_VOTE_PASS, tx, &kind, &voted) == CAM_TS_EV_NONE && !voted);   /* 1 capture: no pair */
    uint32_t f = 0;
    for (; f < 30 && ts.state != CAM_TS_TRUSTED; f++) { tx += 2.f; run_frame(CAM_CAP_CHEAP1, 20.f, CAM_VOTE_PASS, tx, &kind, &voted); }
    ASSERT(ts.state == CAM_TS_TRUSTED && f <= 6u);
    /* 2: slow motion, consumed; witnesses at most 1 in CAM_TS_WITNESS */
    uint32_t cons = 0, wits = 0;
    for (f = 0; f < 300; f++) {
        run_frame(CAM_CAP_CHEAP1, 20.f, CAM_VOTE_PASS, tx, &kind, &voted);
        cons += kind == 2; wits += voted;
    }
    ASSERT(wits >= 300u / CAM_TS_WITNESS - 1u && wits <= 300u / CAM_TS_WITNESS + 1u && cons >= 280u);
    /* 3: a fast turn of 150 px a frame for 10 s: no witness, the camera stays trusted although the tier field would fail it */
    uint32_t fast_wits = 0;
    for (f = 0; f < 300; f++) { run_frame(CAM_CAP_CHEAP1, 150.f, CAM_VOTE_FAIL, tx, &kind, &voted); fast_wits += voted; }
    ASSERT(fast_wits == 0u && ts.state == CAM_TS_TRUSTED);
    /* 4: a follow with gaps: no pair, so no vote (and nothing consumed) */
    uint32_t gap_pairs = 0;
    for (f = 0; f < 60; f++) {
        run_frame(f % 2 ? CAM_CAP_CHEAPGAP : CAM_CAP_MISS, 20.f, CAM_VOTE_FAIL, tx, &kind, &voted);
        gap_pairs += kind >= 0;
    }
    ASSERT(gap_pairs == 0u && ts.state == CAM_TS_TRUSTED);
    run_frame(CAM_CAP_WALK, 20.f, CAM_VOTE_PASS, tx, &kind, &voted);   /* a walk re-anchors */
    /* 5: the camera goes wrong in slow motion: back to searching within 5 witness frames (5 x 30 tier frames) */
    uint32_t to_drop = 0;
    ev = CAM_TS_EV_NONE;
    for (f = 0; f < 400 && ev != CAM_TS_EV_REARM; f++) { ev = run_frame(CAM_CAP_CHEAP1, 20.f, CAM_VOTE_FAIL, tx, &kind, &voted); to_drop++; }
    ASSERT(ev == CAM_TS_EV_REARM && ts.state == CAM_TS_SEARCH && to_drop <= CAM_WD_FAIL * CAM_TS_WITNESS);
    /* searching again: vote only (me3 / me1 without the camera), every pair */
    run_frame(CAM_CAP_CHEAP1, 20.f, CAM_VOTE_FAIL, tx, &kind, &voted);
    ASSERT(kind == 1 && voted);
    printf("E session: trusted after 5 passes; slow motion consumes and witnesses %u in 300 pairs (1 in %u, only below %.0f px); "
           "a 10 s fast turn: %u witnesses, still trusted; a follow with gaps: %u pairs; a camera gone wrong: back to "
           "searching after %u tier frames (<= %u = %.1f s at 30 fps of slow motion)\n", wits, CAM_TS_WITNESS,
           (double)CAM_TS_WITNESS_PX, fast_wits, gap_pairs, to_drop, CAM_WD_FAIL * CAM_TS_WITNESS,
           (double)(CAM_WD_FAIL * CAM_TS_WITNESS) / 30.0);
    return 0;
}
"""


def part_e():
    out = T.run_c('camprod_e', T.PRE + E_MAIN)
    print(out, end='')
    # R11 (review 2): the A3 map from the table the code's asserts use; every pair of users written in a common mode must
    # be disjoint; ORDSEL's FMP / S0 offsets are the ones gd8 / rs8 compute; CAMVEC is outside the tier's work
    import re
    ct = (SRC / 'c236tier.h').read_text(encoding='utf-8')
    zcw = int(re.search(r'#define CV_C236_ZCW_BYTES (0x[0-9A-Fa-f]+)u', ct).group(1), 16)
    a3b = int(re.search(r'#define CV_C236_A3_BYTES (0x[0-9A-Fa-f]+)u', ct).group(1), 16)
    blk = ct[ct.index('#define CV_C236_A3_MAP(X)'):]
    blk = blk[:blk.index('#define CV_C236_A3_END')]
    rows = []
    for m in re.finditer(r'X\((\w+),\s*([^,]+),\s*([^,]+),\s*(\d+)u\)', blk):
        ev = lambda e: eval(e.replace('CV_C236_ZCW_BYTES', str(zcw)).replace('u', ''))  # noqa: E731
        rows.append((m.group(1), ev(m.group(2)), ev(m.group(3)), int(m.group(4))))
    assert len(rows) == 11, rows
    for n, s0, e0, md in rows:
        assert s0 < e0 <= a3b, n
    bad = [(a[0], b[0]) for i, a in enumerate(rows) for b in rows[i + 1:]
           if (a[3] & b[3]) and a[1] < b[2] and b[1] < a[2]]
    assert not bad, bad
    sh = ROOT / 'classic' / 'shaders'
    for f in ('gd8.ll', 'rs8.ll'):
        t = (sh / f).read_text(encoding='utf-8')
        assert '%s = mul i32 %p, 262144' in t and '%b = add i32 %s, 557056' in t, f   # fmp(p) = 0x88000 + p 0x40000
    assert '1081344' in (sh / 'rs8.ll').read_text(encoding='utf-8')                  # S0 at 0x108000
    fm = {n: (s0, e0) for n, s0, e0, md in rows}
    assert fm['FMP0'] == (0x88000, 0xC8000) and fm['FMP1'] == (0xC8000, 0x108000) and fm['S0'][0] == 0x108000
    assert 240 * 135 * 8 <= 0x40000
    assert 'CV_C236_A3 + 0xD0000' not in ct and 'cv_c236_cvb = (uint8_t *)gv_camvec_block()' in ct
    assert 'C236_SET_ABS(cvb + CV_C236_CVB_CV8' in ct and 'wk + CV_C236_CVB' not in ct, 'CAMVEC code / data in its own block'
    print('E A3 map: %d users, no overlap within a mode (ORDSEL: WHY C8 E8 CTEX CB FMP0 FMP1 S0; ZCAM: ZSAMP ZPOSE ZCW), '
          'FMP / S0 = gd8 / rs8 constants, CAMVEC outside the tier work' % len(rows))
    print('   ' + ' | '.join('%s %#x..%#x m%d' % r for r in rows))


F_MAIN = r"""
#include <string.h>
#include "camcb.c"
/* R12: uneven game frame times against the follow's pairing. The game writes the camera of CPU frame k into half k % 2 of
   a double buffer (64 B, unique content per k); a CPU frame may never reach a picture (a skip), the next CPU frame may
   already be written when we capture (the game ahead), a picture may repeat without a new write. We capture at each
   presented frame's submit (one capture per picture = the follow's seq). The tier pairs consecutive pictures, so the
   right camera pair of picture i is (M of picture i-1, M of picture i).
   - a5af44c: the parity half (the one not read last) - R11b's rule - with its 'not the T-2 bytes' check.
   - R12: camcb.c cam_half_proof on both halves + cam_chain_step; an unproven frame walks the frame's own binding (the
     oracle: the half the presented frame used) when the chain can continue, else it has no pair.
   Counted: pairs handed out, wrong pairs (not the two pictures' matrices). */
#define NF 4000
static uint32_t buf[2][16];
static uint32_t rng = 12345u;
static uint32_t rnd(void) { rng = rng * 1664525u + 1013904223u; return rng >> 8; }
static void write_cpu(uint32_t k) { for (int i = 0; i < 16; i++) buf[k & 1u][i] = k * 16u + (uint32_t)i + 1u; }
static uint32_t id_of(const uint32_t *w) { return (w[0] - 1u) / 16u; }
int main(void)
{
    for (int mode = 0; mode < 5; mode++) {   /* 0 even, 1 skips 10 %, 2 ahead 25 %, 3 skips + ahead + paused camera, 4 + repeats without a write */
        memset(buf, 0, sizeof(buf));
        rng = 777u + (uint32_t)mode;
        uint32_t k = 1u; write_cpu(k);
        /* a5af44c state */
        uint32_t o_last_half = 0, o_last_id = 0, o_prev2 = 0; int o_ok = 0;
        uint32_t o_pairs = 0, o_wrong = 0;
        /* R12 state */
        uint32_t seen[2][16]; int seen_ok[2] = {0, 0};
        uint32_t n_last_half = 0, n_last_words[16], n_chain = 0, n_last_id = 0;
        uint32_t n_pairs = 0, n_wrong = 0, n_walks = 0;
        uint32_t pic_prev = 0, pic = 0;
        memset(n_last_words, 0, sizeof(n_last_words));
        for (uint32_t f = 0; f < NF; f++) {
            /* the game: the next picture's CPU frame(s) */
            int repeat = mode >= 3 && (rnd() % 100u) < 3u;
            if (repeat && mode == 3) {   /* a paused camera: the game writes the same matrix again into the next half */
                k++;
                for (int i = 0; i < 16; i++) buf[k & 1u][i] = buf[(k - 1u) & 1u][i];
            } else if (!repeat) {
                k++; write_cpu(k);
                if ((mode == 1 || mode == 3) && (rnd() % 100u) < 10u) { k++; write_cpu(k); }   /* a frame without a picture */
            }
            uint32_t pic_id = id_of(buf[k & 1u]), pic_half = k & 1u;                         /* the picture uses M_k */
            int ahead = mode >= 2 && (rnd() % 100u) < 25u;
            if (ahead) write_cpu(k + 1u);                                                    /* next CPU frame already */
            pic_prev = pic; pic = pic_id;
            /* a5af44c: parity half, refuses only the bytes of two captures ago */
            {
                uint32_t h = f == 0 ? pic_half : (o_last_half ^ 1u);
                uint32_t id = id_of(buf[h]);
                if (f == 0 || id != o_prev2) {
                    if (o_ok && f > 0) { o_pairs++; if (o_last_id != pic_prev || id != pic) o_wrong++; }
                    o_prev2 = o_last_id; o_last_id = id; o_last_half = h; o_ok = 1;
                } else o_ok = 0;
            }
            /* R12 */
            {
                uint32_t ia = n_last_half ^ 1u, ib = n_last_half;
                int a_new = !seen_ok[ia] || memcmp(buf[ia], seen[ia], 64), b_new = !seen_ok[ib] || memcmp(buf[ib], seen[ib], 64);
                int pr = cam_half_proof(f == 0 ? 2u : 1u, n_chain > 0u, a_new, b_new, !memcmp(buf[ib], n_last_words, 64),
                                        !memcmp(buf[ia], buf[ib], 64));
                memcpy(seen[0], buf[0], 64); memcpy(seen[1], buf[1], 64); seen_ok[0] = seen_ok[1] = 1;
                uint32_t id = 0; int got = 0;
                if (pr != CAM_HALF_UNPROVEN) {
                    id = id_of(buf[ia]); n_last_half = ia; got = 1;
                    cam_chain_step(&n_chain, CAM_CAP_CHEAP1);
                } else {   /* no pair in the build; gv_frame_end walks the frame's own binding (proven, re-anchors) */
                    n_walks++;
                    id = id_of(buf[pic_half]); n_last_half = pic_half; got = 2;
                    cam_chain_step(&n_chain, n_chain ? CAM_CAP_WALK1 : CAM_CAP_WALK);
                }
                if (got) {
                    if (got == 1 && n_chain >= 2u && f > 0) { n_pairs++; if (n_last_id != pic_prev || id != pic) n_wrong++; }
                    memcpy(n_last_words, buf[n_last_half], 64);
                    n_last_id = id;
                }
            }
        }
        printf("F mode %d (%s): a5af44c %u pairs, %u WRONG | R12 %u pairs, %u wrong, %u walks (%.1f %% of frames), %u frames "
               "without a pair\n", mode, mode == 0 ? "even" : mode == 1 ? "skipped CPU frames 10 %" : mode == 2 ? "game ahead 25 %" :
               mode == 3 ? "skips + ahead + paused camera" : "+ pictures without a camera write, 3 %", o_pairs, o_wrong, n_pairs,
               n_wrong, n_walks, 100.0 * n_walks / NF, NF - n_pairs);
        if (mode < 4) ASSERT(n_wrong == 0u);                  /* R12: never a wrong pair */
        else ASSERT(n_wrong * 50u <= n_pairs && n_wrong < o_wrong);   /* the residual (report): a picture whose camera was never
                                                                 written AND the next one already written: one pair each */
        if (mode == 1 || mode == 3) ASSERT(o_wrong > 0u);     /* the case: a5af44c pairs the wrong matrices after a skip */
        if (mode == 0) ASSERT(o_wrong == 0u && n_walks <= 2u);
    }
    /* the proof table itself */
    ASSERT(cam_half_proof(1u, 1, 1, 0, 1, 0) == CAM_HALF_A);
    ASSERT(cam_half_proof(1u, 1, 1, 1, 0, 0) == CAM_HALF_UNPROVEN);   /* both new: ahead or a skip */
    ASSERT(cam_half_proof(1u, 1, 0, 1, 0, 0) == CAM_HALF_UNPROVEN);   /* the half read last changed: ahead or stale */
    ASSERT(cam_half_proof(1u, 1, 0, 0, 1, 1) == CAM_HALF_STILL);
    ASSERT(cam_half_proof(2u, 1, 1, 0, 1, 0) == CAM_HALF_UNPROVEN && cam_half_proof(1u, 0, 1, 0, 1, 0) == CAM_HALF_UNPROVEN);
    printf("F proof: only 'the other half changed and the half read last still holds the anchor' (or a still pair) proves "
           "the frame's matrix; a gap, no anchor, both changed or the anchor's half changed -> walk or no pair\n");
    return 0;
}
"""


def part_f():
    out = T.run_c('camprod_f', T.PRE + F_MAIN)
    print(out, end='')
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    capdef = 'static int camcap_capture(uint32_t seq, cam_vp_t *prev_out, int *prev_ok, int allow_walk)\n{'
    ch = cc[cc.index('static int camcap_cheap(uint32_t seq)'):cc.index(capdef)]
    assert 'cam_half_proof(gap, CQ.vchain > 0u, a_new, b_new, !memcmp(wb, CF.last_words, 64u), !memcmp(w, wb, 64u))' in ch
    assert '(gap & 1u) ?' not in ch, 'R12: no parity guess'
    cp = cc[cc.index(capdef):cc.index('// ---- CAMTRUST')]
    assert 'CAM_CAP_WALK1 : CAM_CAP_WALK' in cp and 'if (!allow_walk) { CQ.nowalk++; return 0; }' in cp
    vp = cc[cc.index('int gv_camvec_pair(uint32_t seq, int zrev, float h[16])\n{'):cc.index('uint32_t gv_camvec_pair_gen(void)')]
    assert 'if (CQ.vchain < 2u) { CT.unverified_pairs++; return 0; }' in vp
    print('F wiring: camcap_cheap proves the half by content (both halves read), an unproven build has no pair and the '
          'frame-end walk re-anchors, a pair needs two consecutive proven captures')


G_MAIN = r"""
#include <string.h>
#include "camcb.c"
/* R12b. (1) cam_ud_first on synthetic PM4 streams. (2) The follow over a session, the console's case of fee26a0 included:
   the game one CPU frame ahead at an even 30 (every capture sees 'stale half': the half read last already holds the next
   frame, the other half this one), walks that time out (30 % found, the skip mode of camcap.h after 3 failures: every 8th
   frame walks), TAA jitter (every write differs, even with a still camera). Models (the real camcb.c functions):
   - fee26a0: cam_half_proof; an unproven build has no pair; gv_frame_end reads the halves again (no proof: the build just
     saw them) and walks; a failed walk breaks the chain (CAM_CAP_MISS) and nothing is 'anchored' until a walk succeeds.
   - R12b: cam_capture_decide - the same content proof, a proof without a live chain restarts it, an open frame asks the
     frame's command stream (the scan: right with probability ps, else UNSURE), one read per frame, then the walk.
   Counted over NG pictures: pairs handed out, wrong pairs, walks, scans. */
static uint32_t tick;
static uint64_t clk_tick(void *u) { (void)u; return (uint64_t)(tick += 300u); }
static const uint32_t *g_unread;
static int rd_ok(const void *p, size_t n, void *u) { (void)n; (void)u; return p != (const void *)g_unread; }
static uint32_t H3(uint32_t op, uint32_t body) { return (3u << 30) | (((body - 1u) & 0x3FFFu) << 16) | (op << 8); }
static uint32_t put_ib(uint32_t *p, const uint32_t *ib, uint32_t ndw, int chain)
{
    uint64_t a = (uint64_t)(uintptr_t)ib;
    p[0] = H3(0x3Fu, 3u); p[1] = (uint32_t)a & ~3u; p[2] = (uint32_t)(a >> 32) & 0xFFFFu; p[3] = ndw | (chain ? 1u << 20 : 0u);
    return 4u;
}
static uint32_t put_vs(uint32_t *p, uint32_t first, uint32_t n, const uint32_t *vals)
{
    p[0] = H3(0x76u, n + 1u); p[1] = first;
    for (uint32_t i = 0; i < n; i++) p[2 + i] = vals[i];
    return n + 2u;
}
#define REG (0x04Cu + 4u)
static void scan_unit(void)
{
    static uint32_t top[64], ib1[64], ib2[64];
    const uint32_t lo0 = 0xa065c180u, lo1 = 0xa065ba00u;
    uint32_t v8[8] = { 0x11110000u, 0x2u, 0x3u, 0x4u, lo1, 0x08u, 0x76u, 0x24924u };
    const void *bp[2]; uint32_t bs[2]; cam_uds_t o; uint32_t n;
    /* 1. top level: a SET_SH_REG of slots 0..7 (another V# at 0..3) then the camera V# at slot 4 = lo1 */
    n = put_vs(top, 0x04Cu, 8u, v8);
    bp[0] = top; bs[0] = n * 4u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_1);
    /* 2. in an IB after another value at the slot; the first of the two wins (lo0 then lo1) */
    uint32_t x = 0x12345600u, m = 0;
    m += put_vs(ib1 + m, REG, 1u, &x); m += put_vs(ib1 + m, REG, 1u, &lo0); m += put_vs(ib1 + m, REG, 1u, &lo1);
    n = 0; top[n++] = H3(0x10u, 2u); top[n++] = 0u; top[n++] = 0u;   /* a NOP */
    n += put_ib(top + n, ib1, m, 0);
    bs[0] = n * 4u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_0 && o.ibs == 1u && o.other == 1u);
    /* 3. a chained IB: the rest of the top buffer does not run (a lo0 write after the chain is never executed) */
    m = put_vs(ib2, REG, 1u, &lo1);
    n = put_ib(top, ib2, m, 1); n += put_vs(top + n, REG, 1u, &lo0);
    bs[0] = n * 4u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_1);
    /* 4. a LOAD_SH_REG covering the register before any write: a hidden write -> UNSURE; one that does not cover: fine */
    n = 0; top[n++] = H3(0x5Fu, 4u); top[n++] = 0x200000u; top[n++] = 0u; top[n++] = 0x04Cu; top[n++] = 8u;
    n += put_vs(top + n, REG, 1u, &lo0);
    bs[0] = n * 4u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_UNSURE && o.why == CAM_UDS_WHY_LOAD);
    top[3] = 0x10u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_0);
    /* 5. an unreadable IB before the write -> UNSURE */
    m = put_vs(ib1, REG, 1u, &x);
    n = put_ib(top, ib1, m, 0); n += put_vs(top + n, REG, 1u, &lo0);
    bs[0] = n * 4u;
    g_unread = ib1;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_UNSURE && o.why == CAM_UDS_WHY_UNREAD);
    g_unread = NULL;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_0);
    /* 6. neither base in the frame -> NONE (a type-0 write of another value counted); two buffers walked in order */
    n = 0; top[n++] = (0u << 30) | ((1u - 1u) << 16) | (0x2C00u + REG); top[n++] = x;
    bs[0] = n * 4u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_NONE && o.other == 1u);
    top[1] = lo1 | 1u;   /* type 0 with the base (low bits of word 0 are not address bits) */
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_1);
    top[1] = x; m = put_vs(ib2, REG, 1u, &lo0);
    bp[1] = ib2; bs[1] = m * 4u;
    ASSERT(cam_ud_first(bp, bs, 2u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_0);
    /* 7. a packet that runs past its buffer -> UNSURE (bad) */
    top[0] = H3(0x76u, 40u); bs[0] = 8u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, NULL, 0u, &o) == CAM_UDS_UNSURE && o.why == CAM_UDS_WHY_BAD);
    /* 8. the time budget: 600 NOPs, a clock read every 256 packets (+300 us each), 500 us -> UNSURE (time) before the write at the end */
    static uint32_t big[2000];
    n = 0; for (int i = 0; i < 600; i++) { big[n++] = H3(0x10u, 1u); big[n++] = 0u; }
    n += put_vs(big + n, REG, 1u, &lo0);
    bp[0] = big; bs[0] = n * 4u;
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, clk_tick, 500u, &o) == CAM_UDS_UNSURE && o.why == CAM_UDS_WHY_TIME);
    ASSERT(cam_ud_first(bp, bs, 1u, REG, lo0, lo1, rd_ok, NULL, clk_tick, 0u, &o) == CAM_UDS_0 && o.pkts == 601u);
    /* the half by scan: still -> STILL whatever it binds; a half holding the last frame's matrix is not this frame's */
    ASSERT(cam_half_by_scan(1, 1, 0, 0) == CAM_HALF_STILL && cam_half_by_scan(-1, 1, 0, 0) == CAM_HALF_STILL);
    ASSERT(cam_half_by_scan(0, 0, 0, 1) == CAM_HALF_A && cam_half_by_scan(1, 0, 0, 0) == CAM_HALF_B);
    ASSERT(cam_half_by_scan(1, 0, 0, 1) == CAM_HALF_UNPROVEN && cam_half_by_scan(-1, 0, 0, 0) == CAM_HALF_UNPROVEN);
    printf("G scan: the first write of either base into the binding's register (top level, IBs, chained IBs, type 0), "
           "UNSURE on a covering register load, an unreadable IB, a bad packet, the time budget\n");
}

#define NG 6000
static uint32_t buf[2][16];
static uint32_t rng;
static uint32_t rnd(void) { rng = rng * 1664525u + 1013904223u; return rng >> 8; }
static int chance(uint32_t pct) { return (rnd() % 1000u) < pct; }   /* per mille */
static void wr(uint32_t k) { for (int i = 0; i < 16; i++) buf[k & 1u][i] = k * 16u + (uint32_t)i + 1u; }
static uint32_t idof(const uint32_t *w) { return (w[0] - 1u) / 16u; }
typedef struct {
    int r12b;
    uint32_t seen[2][16]; int seen_ok[2];
    uint32_t last_half, last_words[16], prev2[16], vchain, last_seq, tried, since_walk;
    uint32_t walk_fail, walk_n, fail_run;
    int cap_ok; uint32_t cap_seq, cap_id;
    uint32_t pairs, wrong, walks, walks_ok, scans, still_pairs;
} fol_t;
static uint32_t g_pic_half, g_pic_id, g_pic_prev, g_ps, g_ia;
static fol_t *g_f;
static int sim_scan(void *u)
{
    (void)u; g_f->scans++;
    if (!chance(g_ps)) { g_f->fail_run++; return CAM_UDS_UNSURE; }
    g_f->fail_run = 0;
    return g_pic_half == g_ia ? 0 : 1;
}
static void take(fol_t *F, uint32_t seq, uint32_t h, int pair_ok_build, int build)
{
    uint32_t id = idof(buf[h]);
    int old_ok = F->cap_ok && F->cap_seq + 1u == seq;
    if (build && pair_ok_build && old_ok && F->vchain >= 2u) {
        F->pairs++;
        if (F->cap_id != g_pic_prev || id != g_pic_id) F->wrong++;
    }
    memcpy(F->prev2, F->last_words, 64); memcpy(F->last_words, buf[h], 64);
    F->last_half = h; F->last_seq = seq; F->cap_ok = 1; F->cap_seq = seq; F->cap_id = id;
}
/* the cheap read (camcap_cheap); 1 = captured */
static int cheap(fol_t *F, uint32_t seq, int build)
{
    uint32_t gap = seq - F->last_seq;
    if (gap == 0u || gap > 8u) return 0;
    int recheck;
    if (!F->r12b) { if (++F->since_walk >= 60u) return 0; recheck = 0; }
    else { if (F->tried == seq) return 0; F->tried = seq; recheck = ++F->since_walk >= 60u || F->fail_run < 30u; }
    uint32_t ib = F->last_half, ia = ib ^ 1u;
    int a_new = !F->seen_ok[ia] || memcmp(buf[ia], F->seen[ia], 64), b_new = !F->seen_ok[ib] || memcmp(buf[ib], F->seen[ib], 64);
    memcpy(F->seen[0], buf[0], 64); memcpy(F->seen[1], buf[1], 64); F->seen_ok[0] = F->seen_ok[1] = 1;
    int ab = !memcmp(buf[0], buf[1], 64);
    int pr = cam_half_proof(gap, F->vchain > 0u, a_new, b_new, !memcmp(buf[ib], F->last_words, 64), ab);
    int kind = gap > 1u ? CAM_CAP_CHEAPGAP : CAM_CAP_CHEAP1, how = CAM_HOW_CONTENT, sc;
    if (F->r12b) {
        g_f = F; g_ia = ia;
        pr = cam_capture_decide(pr, gap, F->vchain, a_new, b_new, !memcmp(buf[ia], F->last_words, 64),
                                !memcmp(buf[ib], F->last_words, 64), ab, recheck, sim_scan, NULL, &kind, &how, &sc);
        if (recheck && sc != CAM_UDS_NOTRUN) F->since_walk = 0;
    }
    if (pr == CAM_HALF_UNPROVEN) return 0;
    uint32_t h = pr == CAM_HALF_B ? ib : ia;
    int still = !memcmp(buf[h], F->last_words, 64);
    if (how != CAM_HOW_SCAN && !still && gap == 1u && !memcmp(buf[h], F->prev2, 64)) return 0;   /* the T-2 bytes */
    if (kind == CAM_CAP_CHEAP1 || kind == CAM_CAP_CHEAPGAP) cam_chain_step(&F->vchain, gap > 1u ? CAM_CAP_CHEAPGAP : CAM_CAP_CHEAP1);
    else cam_chain_step(&F->vchain, kind);
    take(F, seq, h, 1, build);
    return 1;
}
/* camcap_capture at gv_frame_end (allow_walk): cheap, else the walk (found with probability pw, the R10b skip mode) */
static void frame_end(fol_t *F, uint32_t seq, uint32_t pw)
{
    if (cheap(F, seq, 0)) { F->walk_fail = 0; return; }
    if (F->walk_fail >= 3u && (++F->walk_n % 8u) != 0u) return;
    int was_recheck = !F->r12b && F->since_walk >= 60u;
    F->walks++;
    if (!chance(pw)) {
        F->walk_fail++; F->cap_ok = 0;
        if (was_recheck) { F->since_walk = 0; if (cheap(F, seq, 0)) return; }
        cam_chain_step(&F->vchain, CAM_CAP_MISS);
        return;
    }
    F->walks_ok++; F->walk_fail = 0;
    cam_chain_step(&F->vchain, (F->vchain && F->last_seq + 1u == seq) ? CAM_CAP_WALK1 : CAM_CAP_WALK);
    memcpy(F->seen[0], buf[0], 64); memcpy(F->seen[1], buf[1], 64); F->seen_ok[0] = F->seen_ok[1] = 1;
    F->since_walk = 0;
    take(F, seq, g_pic_half, 0, 0);
}
int main(void)
{
    scan_unit();
    /* per mille: ahead, skip, paused (the same matrix again), no-write picture; walk found; scan right */
    static const struct { const char *name; uint32_t ahead, skip, paused, nowrite, pw, ps; } M[] = {
        { "even 30, not ahead", 0, 0, 0, 0, 300, 900 },
        { "even 30, game ahead every frame (the console case), the scan decides 99 %", 1000, 0, 0, 0, 300, 990 },
        { "even 30, ahead 60 %", 600, 0, 0, 0, 300, 900 },
        { "uneven: skips 10 % + ahead 25 % + paused 3 %", 250, 100, 30, 0, 300, 900 },
        { "the console case, the scan never decides", 1000, 0, 0, 0, 300, 0 },
        { "uneven, the scan never decides", 250, 100, 30, 0, 300, 0 },
        { "pictures without a camera write 3 % + ahead 25 % (round 12's residual)", 250, 0, 0, 30, 300, 900 },
        { "the console case, the scan decides 90 %", 1000, 0, 0, 0, 300, 900 },
    };
    for (int mode = 0; mode < 8; mode++) {
        memset(buf, 0, sizeof(buf));
        rng = 4242u + (uint32_t)mode;
        fol_t F[2];
        memset(F, 0, sizeof(F));
        F[1].r12b = 1;
        uint32_t k = 1u; wr(k);
        g_pic_half = 1u; g_pic_id = 1u;
        for (int j = 0; j < 2; j++) {   /* the first walk resolved the pair */
            memcpy(F[j].seen[0], buf[0], 64); memcpy(F[j].seen[1], buf[1], 64); F[j].seen_ok[0] = F[j].seen_ok[1] = 1;
            F[j].vchain = 1u; take(&F[j], 1u, 1u, 0, 0);
        }
        for (uint32_t f = 1; f < NG; f++) {
            uint32_t seq = f + 1u;
            if (chance(M[mode].nowrite)) { /* the picture repeats the camera of the last one */ }
            else if (chance(M[mode].paused)) { k++; memcpy(buf[k & 1u], buf[(k - 1u) & 1u], 64); }
            else {
                k++; wr(k);
                if (chance(M[mode].skip)) { k++; wr(k); }   /* a CPU frame without a picture */
            }
            g_pic_prev = g_pic_id; g_pic_half = k & 1u; g_pic_id = idof(buf[k & 1u]);
            if (chance(M[mode].ahead)) wr(k + 1u);
            g_ps = M[mode].ps;
            for (int j = 0; j < 2; j++) {
                if (cheap(&F[j], seq, 1)) { F[j].walk_fail = 0; continue; }   /* the canvas build (no walk) */
                frame_end(&F[j], seq, M[mode].pw);
            }
        }
        double s0 = 100.0 * F[0].pairs / (NG - 1), s1 = 100.0 * F[1].pairs / (NG - 1);
        printf("G mode %d (%s): fee26a0 pairs %.1f %%, %u wrong, walks %u (%.1f %% of frames) | R12b pairs %.1f %%, %u wrong, "
               "walks %u (%.1f %%), scans %u (%.1f %%)\n", mode, M[mode].name, s0, F[0].wrong, F[0].walks,
               100.0 * F[0].walks / NG, s1, F[1].wrong, F[1].walks, 100.0 * F[1].walks / NG, F[1].scans, 100.0 * F[1].scans / NG);
        if (mode != 6) ASSERT(F[1].wrong == 0u);
        else ASSERT(F[1].wrong * 200u <= F[1].pairs && F[1].wrong < F[0].wrong);   /* only where the scan missed */
        if (mode == 0 || mode == 1) ASSERT(s1 >= 95.0);
        if (mode == 1) ASSERT(s0 < 50.0 && F[1].walks * 4u < F[0].walks);   /* the cascade of fee26a0, gone */
        if (mode == 4 || mode == 5) ASSERT(s1 >= s0 - 2.0);   /* no scan at all: as fee26a0 (the walks' random outcomes differ) */
        if (mode == 3) ASSERT(s1 >= 80.0);
        if (mode == 7) ASSERT(s1 >= 75.0);   /* an open frame the scan misses costs its pair and the next one */
    }
    return 0;
}
"""


def part_g():
    out = T.run_c('camprod_g', T.PRE + G_MAIN)
    print(out, end='')
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    capdef = 'static int camcap_capture(uint32_t seq, cam_vp_t *prev_out, int *prev_ok, int allow_walk)\n{'
    ch = cc[cc.index('static int camcap_cheap(uint32_t seq)'):cc.index(capdef)]
    assert 'if (CQ.tried_seq == seq) return 0;' in ch, 'R12b: one read per frame'
    assert 'cam_capture_decide(pr, gap, CQ.vchain, a_new, b_new' in ch and 'camcap_scan_ab, &ia' in ch
    sc = cc[cc.index('static int camcap_scan(void)'):cc.index('static int camcap_scan_ab(void *u)')]
    assert 'CQ.scan_fail_run < CAMCAP_SCAN_GIVEUP' in ch and 'CAMCAP_SCAN_US, &o)' in sc and '__atomic_exchange_n(&g_lock' in sc, 'the scan is bounded and under the lock'
    cf = (SRC / 'camfollow.h').read_text(encoding='utf-8')
    assert 'ww->kind == 0u && ww->tbl_dw == 0xFFFFu' in cf, 'the scan only for an inline V#'
    print('G wiring: one cheap read per frame, the decision is cam_capture_decide, the stream scan is bounded and taken '
          'under g_lock, only for an inline V# binding')


H_MAIN = r"""
#include <string.h>
#include "camcb.c"
/* R12c: the search must not lose the right camera to a scene transition, nor sit for good on a candidate that never
   votes. (1) cam_ts_vote with the IO thread's clock (now_us): fails < CAM_TS_FAIL_SPACE_US after the last counted one are
   one episode. (2) cam_ts_idle + the round of camcap.h camtrust_io (modelled: the failed list becomes {the idle one}). */
static int passes(cam_ts_t *ts, uint64_t *t, int n)
{   /* passing moving pairs, 0.2 s apart, with a change of motion (tx 10, 12, 14 ...) */
    int ev = CAM_TS_EV_NONE;
    for (int i = 0; i < n && ev != CAM_TS_EV_TRUSTED; i++) {
        ts->now_us = *t; *t += 200000ull;
        ev = cam_ts_vote(ts, CAM_VOTE_PASS, 10.f + 2.f * (float)i, 1.f);
    }
    return ev;
}
int main(void)
{
    cam_ts_t ts; uint64_t t;
    /* 1. run C: the right camera, 4 fails in 0.8 s in a transition, then healthy play: trusted after the usual 5 passes */
    memset(&ts, 0, sizeof(ts)); t = 10000000ull;
    int ev = CAM_TS_EV_NONE, sw = 0;
    for (int i = 0; i < 4; i++) { ts.now_us = t; t += 200000ull; ev = cam_ts_vote(&ts, CAM_VOTE_FAIL, 0.f, 0.f); sw |= ev == CAM_TS_EV_SWITCH; }
    ASSERT(!sw && ts.cand_fail == 1u && ts.fail_burst == 3u);
    ev = passes(&ts, &t, 5);
    ASSERT(ev == CAM_TS_EV_TRUSTED && ts.state == CAM_TS_TRUSTED && ts.pass == 5u);
    /* the same without the clock (fee26a0 / da46320): the 4th fail switched the candidate */
    memset(&ts, 0, sizeof(ts)); sw = 0;
    for (int i = 0; i < 4; i++) sw |= cam_ts_vote(&ts, CAM_VOTE_FAIL, 0.f, 0.f) == CAM_TS_EV_SWITCH;
    ASSERT(sw);
    printf("H transition: 4 fails in 0.8 s count as 1 episode (before: switched); then 5 passes -> trusted\n");
    /* 2. a truly wrong camera: it fails every vote (0.2 s apart) -> still switched, after 3 x 2 s = 6 s of fails */
    memset(&ts, 0, sizeof(ts)); t = 5000000ull;
    uint64_t t0 = t, t_sw = 0;
    for (int i = 0; i < 200 && !t_sw; i++) {
        ts.now_us = t;
        if (cam_ts_vote(&ts, CAM_VOTE_FAIL, 0.f, 0.f) == CAM_TS_EV_SWITCH) t_sw = t;
        t += 200000ull;
    }
    ASSERT(t_sw && t_sw - t0 >= 3u * CAM_TS_FAIL_SPACE_US && t_sw - t0 <= 3u * CAM_TS_FAIL_SPACE_US + 200000ull);
    /* ... and one that passes now and then pays fails back but fails on 4 separate episodes still goes */
    memset(&ts, 0, sizeof(ts)); t = 5000000ull; sw = 0;
    for (int e = 0; e < 8 && !sw; e++) {
        for (int i = 0; i < 3 && !sw; i++) { ts.now_us = t; t += 200000ull; sw = cam_ts_vote(&ts, CAM_VOTE_FAIL, 0.f, 0.f) == CAM_TS_EV_SWITCH; }
        t += 3000000ull;
    }
    ASSERT(sw);
    printf("H wrong camera: switched after %.1f s of failing votes (every 0.2 s); spread episodes switch too\n",
           (double)(t_sw - t0) / 1e6);
    /* 3. the idle rule */
    ASSERT(!cam_ts_idle(30000000ull, 10000001ull, 900u, 0u));                    /* 20 s - 1 us */
    ASSERT(cam_ts_idle(30000001ull, 10000001ull, CAM_TS_IDLE_FRAMES, 0u));       /* 20 s, 450 tier frames */
    ASSERT(!cam_ts_idle(60000000ull, 10000000ull, CAM_TS_IDLE_FRAMES - 1u, 0u)); /* not in play (no tier frames) */
    ASSERT(!cam_ts_idle(60000000ull, 10000000ull, 900u, CAM_TS_IDLE_MAX));       /* the session bound */
    /* 4. the search over a session (camtrust_pick / camtrust_io modelled): #0 the right camera, #1 a wrong camera that
       captures, #2 never captured. 30 tier frames / s, votes every 0.2 s from a capturing candidate.
       An 8 s transition fails #0 on 4 separate episodes; #1 (wrong) fails; #2 gives no vote and is dropped; #0 is
       retried and trusted */
    {
        int failed[3] = { 0, 0, 0 }, cur = 0, trusted = 0, idle_drops = 0, picks_of[3] = { 0, 0, 0 }, wrong_trusted = 0;
        uint64_t now = 1000000ull, t_act = now; uint32_t frames = 0;
        memset(&ts, 0, sizeof(ts));
        picks_of[0] = 1;
        for (int step = 0; step < 30 * 400 && !trusted; step++) {   /* 400 s at 30 tier frames / s */
            now += 33333ull; frames++;
            if (cam_ts_idle(now, t_act, frames, (uint32_t)idle_drops)) {   /* camtrust_io R12c */
                idle_drops++;
                for (int c = 0; c < 3; c++) failed[c] = c == cur;
                int nx = -1; for (int c = 0; c < 3 && nx < 0; c++) if (!failed[c]) nx = c;
                cur = nx; picks_of[cur]++; t_act = now; frames = 0; ts.fail_t = 0; ts.cand_fail = 0; ts.run = 0;
                continue;
            }
            if (cur == 2 || step % 6) continue;                     /* #2 never captures; votes every 6th frame */
            int vote;
            double s = (double)now / 1e6;
            if (cur == 0) vote = (picks_of[0] == 1 && s < 9.0) ? CAM_VOTE_FAIL : CAM_VOTE_PASS;   /* 8 s of transition */
            else vote = CAM_VOTE_FAIL;                              /* #1 is wrong */
            t_act = now; frames = 0;
            ts.now_us = now;
            int e = cam_ts_vote(&ts, vote, 10.f + (float)(step % 50), 1.f);
            if (e == CAM_TS_EV_TRUSTED) { trusted = 1; wrong_trusted = cur != 0; }
            if (e == CAM_TS_EV_SWITCH) {
                failed[cur] = 1;
                int nx = -1; for (int c = 0; c < 3 && nx < 0; c++) if (!failed[c]) nx = c;
                if (nx < 0) { for (int c = 0; c < 3; c++) failed[c] = 0; nx = 0; }
                cur = nx; picks_of[cur]++; t_act = now; frames = 0; ts.fail_t = 0;
            }
        }
        ASSERT(trusted && !wrong_trusted && idle_drops >= 1 && picks_of[1] >= 1 && picks_of[2] >= 1 && picks_of[0] >= 2);
        printf("H session: #0 failed in an 8 s transition, #1 (wrong) failed, #2 (never captured) dropped after %llu s, #0 "
               "retried and trusted at %.1f s (idle drops %d)\n", CAM_TS_IDLE_US / 1000000ull, (double)now / 1e6, idle_drops);
    }
    return 0;
}
"""


def part_h():
    out = T.run_c('camprod_h', T.PRE + H_MAIN)
    print(out, end='')
    cc = (SRC / 'camcap.h').read_text(encoding='utf-8')
    io = cc[cc.index('static void camtrust_io(void)'):cc.index('int gv_camvec_pair(uint32_t seq, int zrev, float h[16])')]
    assert 'cam_ts_idle(now, CT.t_act, CT.idle_frames, CT.idle_drops)' in io and 'CT.nfailed = 1; CT.rounds++;' in io
    assert 'CT.ts.now_us = now;' in io and 'CT.t_act = now; CT.idle_frames = 0;' in io
    vp = cc[cc.index('int gv_camvec_pair(uint32_t seq, int zrev, float h[16])'):cc.index('uint32_t gv_camvec_pair_gen(void)')]
    assert 'if (g_camrun) CT.idle_frames++;' in vp
    gc = (SRC / 'gvcam.h').read_text(encoding='utf-8')
    assert 'why = "camera not run: FG off (scan-only)";' in gc and '"off: scan-only"' not in gc
    print('H wiring: the IO thread clock feeds the vote, a vote resets the idle clock, the tier frames count it, the idle '
          'drop goes round with only the idle candidate failed; the scan-only line reads "camera not run: FG off"')


def main():
    part_a()
    part_b()
    part_c()
    part_d()
    part_e()
    part_f()
    part_g()
    part_h()
    print('test_camprod: all checks passed')


if __name__ == '__main__':
    main()
