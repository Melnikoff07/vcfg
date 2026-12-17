#!/usr/bin/env python3
"""work-notify B: the scan walker on CUSA00411 / CUSA05571 (wave 1: 'no progress' / 'the frame structure changed').

pm4scan.c on the host (helpers of test_gv_walk A), synthetic frames:
X1 a frame of many submit calls (CUSA00411: ~58 calls, ~600k dw, ~1300+ events where the 10 ms piece got stuck):
   without the work-notify policy the resumable walk ends STUCK (the frame-start prefix alone takes the budget); with
   pm4_resume_policy_x (call-anchored resume) it completes (DONE), every later piece reads nothing before the cursor's
   submit call, its prefix is at most one call, and the merged table equals one walk of the whole frame (pm4_merge_add)
X2 the same frame with a ping-pong pair (history / TAA target at two addresses by frame parity) and pieces 5 frames
   apart (scan2 gap 4, CUSA05571): restarts and CHANGED as on the console; with the weak descriptor match DONE; with
   the new gap 5 (6 frames, even) DONE even without it
X3 a real structure change (another call inserted before the cursor's call): restart -> CHANGED as before (the check
   stays), the change is described (first differing submit call, events before it then / now)
X4 single-call frame (CUSA05571: one 105k dw entry): call-anchored mode works with call 0 (prefix from the frame
   start, no facts), merged table == whole-frame walk; the fine clock keeps a piece near its budget with heavy
   descriptor tables (512-packet clock: far over)
X5 the policy is off by default (pm4_resume_abort keeps it, a frame without arm has it off) and set only for gv_scan
   titles in gv.c; test_gv_walk A (mv_fg / gv_wide titles: CUSA13323, CUSA08519) is unchanged and passes as before.
"""
import importlib.util
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


tgw = load("test_gv_walk")
SRC = tgw.SRC
GV = tgw.GV

PRE = tgw.PM4[:tgw.PM4.index("/* a resumable scan as gv.c runs it")]

BODY = r"""
/* ---- multi-call frames. Each call binds its own target (as a job-recorded DCB does) and draws ND3 draws with a
   descriptor table each; call VC writes the velocity target, call HC writes the history pair (address by parity when
   g_pp), the last calls read velocity / history through T#s. g_ins: an extra call inserted at index g_ins (0 = none) */
extern char *getenv(const char *);
#define NC 24
#define ND3 30
#define NOPS 20
static const uint64_t VEL3 = 0x1524c80000ull, H0 = 0x1530000000ull, H1 = 0x1534000000ull;
static uint32_t tb3[(NC + 2) * ND3 * 128];   /* one table per 128 dw: the walker reads 128 dw per table */
static uint32_t cstart[NC + 2], clen[NC + 2]; static int ncall = 0;
static int g_pp = 0, g_parity = 0, g_ins = 0, g_rebind = 1, g_onecall = 0;
static void build3(void)
{
    ncmd = 0; ncall = 0; uint32_t ti = 0;
    memset(tb3, 0, sizeof(tb3));
    for (int c = 0; c < NC + (g_ins ? 1 : 0); c++) {
        int cc = (g_ins && c >= g_ins) ? c - 1 : c;   /* logical call index */
        int extra = g_ins && c == g_ins;
        cstart[ncall] = ncmd;
        uint64_t tgt = 0x1600000000ull + ((uint64_t)cc << 26);
        if (extra) tgt = 0x1700000000ull;
        if (g_rebind || cc == 0) {
            if (!extra && cc == 5) { bind_db(Z, 1); bind_cb(VEL3, 5, 7, 1088); }
            else if (!extra && cc == 9) { bind_db(Z, 0); bind_cb(g_pp && (g_parity & 1) ? H1 : H0, 5, 7, 1080); }
            else { bind_db(Z, cc == 0); bind_cb(tgt, 12, 7, 1080); }
        }
        for (uint32_t d = 0; d < ND3; d++) {
            /* tables on some draws only: pm4scan's per-frame table set (seen_tbl, 256 slots) saturates near 256
               tables, and the reference walk of the whole frame must see every table */
            int has_t = cc >= NC - 3 ? !(d & 3u) || d == 1 : cc == 10 ? !(d % 3u) : !(d % 6u);
            if (!has_t) { uint32_t ud0[2] = { 0, 0 }; sh(0x00C, ud0, 2); for (int k = 0; k < NOPS; k++) nop(); draw(); continue; }
            uint32_t *t = &tb3[ti++ * 128];
            if (cc >= NC - 3) tsh(t, (d & 1) ? VEL3 : (g_pp && (g_parity & 1) ? H1 : H0), 5, 7, 1920, 1080, 14);
            else if (cc == 10) tsh(t, g_pp && (g_parity & 1) ? H1 : H0, 5, 7, 1920, 1080, 14);
            else if (cc > 0) tsh(t, 0x1600000000ull + ((uint64_t)(cc - 1) << 26), 12, 7, 1920, 1080, 14);
            uint32_t ud[2]; ptr2(ud, t); sh(0x00C, ud, 2);
            for (int k = 0; k < NOPS; k++) nop();
            draw();
        }
        clen[ncall] = ncmd - cstart[ncall]; ncall++;
    }
}
static uint32_t lowest_read = 0xFFFFFFFFu;   /* lowest cmd index read through readable() in this walk */
static int rd3(const void *p, size_t n, void *u)
{
    const uint32_t *q = (const uint32_t *)p;
    if (q >= cmd && q < cmd + (sizeof(cmd) / 4)) { uint32_t i = (uint32_t)(q - cmd); if (i < lowest_read) lowest_read = i; }
    return host_readable(p, n, u);
}
/* model clock: reading command buffers costs time per dword (wave 1: ~55-88 ns per dword on CUSA00411), so the
   'writes only' prefix is not free: half a model us per dword, plus the readable() cost of the tables */
static pm4_frame_t *curf = 0;
static uint32_t g_dwdiv = 2;   /* model us per dword = 1 / g_dwdiv */
static uint64_t clk3(void *u) { (void)u; return clk++ + (curf ? curf->dwords / g_dwdiv : 0u); }
static void frame3(pm4_frame_t *f, uint32_t budget)
{
    frame(f, budget); f->readable = rd3; f->clock = clk3; curf = f;
    f->budget_fine = budget == 0;   /* the reference walk: the spread table-set hash of gv_scan titles (no budget) */
}
static int walk3(pm4_frame_t *f)
{
    pm4_frame_begin(f);
    lowest_read = 0xFFFFFFFFu;
    if (g_onecall) { pm4_call_begin(f); return pm4_walk_entry(f, cmd, ncmd, 0); }   /* CUSA05571: one entry */
    for (int c = 0; c < ncall && !f->abort; c++) { pm4_call_begin(f); pm4_walk_entry(f, cmd + cstart[c], clen[c], 0); }
    return f->abort;
}
static int frame_no = 0;
/* a resumable scan as gv.c runs it: one frame per loop (parity flips every frame), pieces while rs.wait == 0 */
static int scan3(pm4_resume_t *rs, pm4_frame_t *f, pm4_frame_t *acc, uint32_t budget, int max_frames, uint32_t *max_us,
                 uint32_t *max_prefix_calls)
{
    int pieces = 0;
    *max_us = 0; *max_prefix_calls = 0;
    for (int fr = 0; fr < max_frames; fr++) {
        g_parity = frame_no++;
        if (rs->wait) { rs->wait--; continue; }
        build3();
        frame3(f, budget);
        pm4_resume_arm(rs, f);
        uint32_t call0 = f->rs_xcall ? f->rs_call : 0;
        walk3(f);
        pieces++;
        if (f->us > *max_us) *max_us = f->us;
        if (getenv("W3DBG")) printf("  piece %d: on %u xcall %u call %u skipped %u abort %d skip %u mism %u draws %u passes %u us %u rs.pass %u off %u ev %u cpass %u cd %u\n",
            pieces, f->rs_on, f->rs_xcall, f->rs_call, f->xskipped, f->abort, f->rs_skip, f->rs_mismatch, f->draws, f->passes, f->us, rs->pass, rs->off, rs->ev, rs->cpass, rs->cd);
        if (f->rs_on && f->rs_xcall) {
            ASSERT(f->xskipped == call0);                         /* the calls before the cursor's: not walked */
            ASSERT(lowest_read >= cstart[call0]);                 /* ... and not read at all */
            if (call0 > *max_prefix_calls) *max_prefix_calls = call0;
        }
        if (getenv("W3ROWS")) {
            printf("  piece %d cur (ev0 %u d0 %u, xcall %u):", pieces, f->rs_ev0, f->rs_d0, f->rs_xcall);
            for (uint32_t i = 0; i < f->nrt; i++) printf(" %llx/%u/%u/%x", (unsigned long long)(f->rt[i].base >> 24), f->rt[i].draws, f->rt[i].wdraws, f->rt[i].flags);
            printf("\n  acc:");
            for (uint32_t i = 0; i < acc->nrt; i++) printf(" %llx/%u/%u/%x", (unsigned long long)(acc->rt[i].base >> 24), acc->rt[i].draws, acc->rt[i].wdraws, acc->rt[i].flags);
            printf("\n");
        }
        if (pm4_resume_step(rs, f, acc)) return pieces;
    }
    return -1;
}
static void same3(const pm4_frame_t *a, const pm4_frame_t *b)
{
    if (a->nrt != b->nrt || a->draws != b->draws || a->passes != b->passes) {
        printf("table: rows %u/%u draws %u/%u dispatches %u/%u passes %u/%u\n", a->nrt, b->nrt, a->draws, b->draws,
               a->dispatches, b->dispatches, a->passes, b->passes);
        for (uint32_t i = 0; i < b->nrt; i++) printf("  merged %llx fmt %u draws %u\n", (unsigned long long)b->rt[i].base, b->rt[i].d.fmt, b->rt[i].draws);
    }
    same_table(a, b);
    for (uint32_t i = 0; i < a->nrt; i++)
        for (uint32_t j = 0; j < b->nrt; j++)
            if (b->rt[j].base == a->rt[i].base && pm4_desc_eq(&b->rt[j].d, &a->rt[i].d))
                ASSERT(a->rt[i].ordinal == b->rt[j].ordinal && a->rt[i].slot_mask == b->rt[j].slot_mask &&
                       a->rt[i].first_pass == b->rt[j].first_pass && a->rt[i].wzdraws == b->rt[j].wzdraws);
}
static const char *res_name(int r)
{
    static const char *n[] = { "ONE", "DONE", "LIMIT", "STUCK", "CHANGED", "OTHER" };
    return r >= 0 && r <= 5 ? n[r] : "?";
}
int main(void)
{
    pm4_frame_t *f = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *ref = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_frame_t *acc = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));
    pm4_resume_t rs;
    uint32_t mus, mpc;
    RD(cmd, sizeof(cmd)); RD(tb3, sizeof(tb3)); RD(tbls, sizeof(tbls));
    cost = 10;

    /* reference: one walk of the whole frame */
    build3(); frame3(ref, 0);
    ASSERT(walk3(ref) == PM4_OK && ref->draws == NC * ND3 && ref->calls == NC);
    uint32_t full = ref->us;
    if (getenv("W3DBG")) for (uint32_t i = 0; i < ref->nrt; i++)
        printf("  ref %llx fmt %u ah %u draws %u w %u flags %x samp %u\n", (unsigned long long)ref->rt[i].base, ref->rt[i].d.fmt,
               ref->rt[i].d.alloc_h, ref->rt[i].draws, ref->rt[i].wdraws, ref->rt[i].flags, ref->rt[i].samp_ps);
    /* the prefix costs ~ what a 'writes only' event costs: pick a budget the frame-start prefix outgrows */
    uint32_t budget = full / 6u;
    printf("frame: %d calls x %d draws, %u dw, whole walk %u us (model clock), piece budget %u us\n", NC, ND3, ncmd, full, budget);

    /* X1 old policy: STUCK; new: DONE, == whole-frame walk */
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 1);
    int n = scan3(&rs, f, acc, budget, 4000, &mus, &mpc);
    printf("X1 before (scan2 policy, prefix from the frame start): %s after %d pieces, coverage %u/%u draws\n",
           res_name(rs.result), n, rs.covered, ref->draws);
    ASSERT(n > 0 && (rs.result == PM4_RS_STUCK || rs.result == PM4_RS_LIMIT) && rs.covered < ref->draws);
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 1); pm4_resume_policy_x(&rs, 1, 1, 1);
    n = scan3(&rs, f, acc, budget, 4000, &mus, &mpc);
    printf("X1 now (call-anchored): %s after %d pieces, coverage %u/%u draws, max piece %u us (budget %u), prefix "
           "starts at call <= %u, merged rows %u\n", res_name(rs.result), n, rs.covered, ref->draws, mus, budget, mpc, acc->nrt);
    ASSERT(n > 0 && rs.result == PM4_RS_DONE && rs.covered == ref->draws && rs.total == ref->draws);
    ASSERT(mpc >= NC / 2);   /* late pieces started deep in the frame without reading the calls before */
    same3(ref, acc);
    ASSERT(acc->tables_read == ref->tables_read);
    const pm4_rt_t *v = row(acc, VEL3, 5);
    ASSERT(v && (v->flags & PM4RT_SAMPLED) && v->wdraws == ND3 && v->samp_last * 2u > ref->draws);

    /* X1b: a call relying on targets bound by an earlier call (no rebinding): the shadow kept from the last piece */
    g_rebind = 0;
    build3(); frame3(ref, 0); ASSERT(walk3(ref) == PM4_OK);
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 1); pm4_resume_policy_x(&rs, 1, 1, 1);
    n = scan3(&rs, f, acc, budget, 4000, &mus, &mpc);
    ASSERT(n > 0 && rs.result == PM4_RS_DONE && rs.covered == ref->draws);
    same3(ref, acc);
    g_rebind = 1;
    printf("X1b calls drawing into targets bound by an earlier call: DONE, merged == whole-frame walk (shadow kept)\n");

    /* X2a one-entry frame (CUSA05571) with a ping-pong pair: the cursor in the pair's pass (call 9 -> passes 10), the
       next piece on a frame of the other parity (scan2: 5 frames apart). Without the weak match the cursor's pass is
       not found (the frame 'changed', restart); with it the piece resumes there; a frame of the same parity (gap 5 =
       6 frames apart) resumes without it */
    g_pp = 1; g_onecall = 1;
    {
        uint32_t lo = 1, hi = 0, b = 0, cpass = 0;
        g_parity = 0; build3(); frame3(ref, 0); ASSERT(walk3(ref) == PM4_OK); hi = ref->us;
        for (int it = 0; it < 40; it++) {          /* a budget whose first piece stops inside the pair's pass */
            b = (lo + hi) / 2u;
            memset(&rs, 0, sizeof(rs)); pm4_resume_policy(&rs, 64, 4);
            g_parity = 0; build3(); frame3(f, b); pm4_resume_arm(&rs, f); walk3(f);
            ASSERT(pm4_resume_step(&rs, f, acc) == 0);
            cpass = rs.pass;
            if (cpass == 10u && rs.off > 1u && rs.off < ND3) break;
            if (cpass < 10u) lo = b; else hi = b;
        }
        ASSERT(cpass == 10u);
        pm4_resume_t keep = rs;
        int res[3];
        for (int mode = 0; mode < 3; mode++) {      /* 0 scan2, 1 weak + other parity, 2 same parity */
            rs = keep;
            if (mode == 1) pm4_resume_policy_x(&rs, 1, 1, 1);
            if (mode == 2) pm4_resume_policy_x(&rs, 1, 0, 1);
            g_parity = mode == 2 ? 6 : 5;
            build3(); frame3(f, ref->us); pm4_resume_arm(&rs, f); walk3(f);   /* no budget: see where it resumes */
            res[mode] = f->rs_skip || f->rs_mismatch ? 0 : 1;
            printf("X2a cursor in the pair's pass (+%u), next piece %s: %s%s\n", keep.off,
                   mode == 0 ? "5 frames later, scan2" : mode == 1 ? "5 frames later, weak match" : "6 frames later (gap 5)",
                   res[mode] ? "resumed at the cursor" : "cursor's pass not found (frame 'changed' -> restart)",
                   mode == 1 && f->rs_drifted ? " (through the weak match)" : "");
        }
        ASSERT(res[0] == 0 && res[1] == 1 && res[2] == 1);
    }
    g_onecall = 0;

    /* X2 ping-pong pair by parity, many calls */
    g_pp = 1;
    build3(); frame3(ref, 0); ASSERT(walk3(ref) == PM4_OK);
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 4);           /* scan2: 4 frames between pieces = 5 frames apart (odd) */
    n = scan3(&rs, f, acc, budget, 4000, &mus, &mpc);
    printf("X2 ping-pong pair, scan2 gap 4 (odd distance): %s, restarts %u, coverage %u/%u\n", res_name(rs.result),
           rs.restarts, rs.covered, ref->draws);
    ASSERT(rs.result == PM4_RS_CHANGED || rs.result == PM4_RS_STUCK);
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 4); pm4_resume_policy_x(&rs, 1, 1, 1);
    n = scan3(&rs, f, acc, budget, 4000, &mus, &mpc);
    printf("X2 + call-anchored + weak match, gap 4: %s, restarts %u, coverage %u/%u, resynced %u (a call whose first "
           "target is the pair fails the strong identity check on the other parity: that is why the gap is 5)\n",
           res_name(rs.result), rs.restarts, rs.covered, ref->draws, rs.drifts);
    ASSERT(rs.result != PM4_RS_STUCK && rs.covered > 137u);
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 5); pm4_resume_policy_x(&rs, 1, 0, 1);
    n = scan3(&rs, f, acc, budget, 4000, &mus, &mpc);
    printf("X2 + call-anchored, gap 5 (6 frames, even), no weak match: %s, restarts %u\n", res_name(rs.result), rs.restarts);
    ASSERT(rs.result == PM4_RS_DONE && rs.restarts == 0 && rs.covered == ref->draws);
    {   /* both history addresses are rows; the velocity row is right */
        const pm4_rt_t *h0 = row(acc, H0, 5), *h1 = row(acc, H1, 5);
        ASSERT(h0 || h1);
        v = row(acc, VEL3, 5);
        ASSERT(v && v->wdraws == ND3);
    }
    g_pp = 0;

    /* X3 a real structure change: a call inserted near the start in every later frame */
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 1); pm4_resume_policy_x(&rs, 1, 1, 1);
    {
        int pieces = 0, done = 0;
        for (int fr = 0; fr < 400 && !done; fr++) {
            if (rs.wait) { rs.wait--; continue; }
            g_ins = pieces ? 2 + (pieces % 3) : 0;   /* the frame changes from piece to piece */
            build3(); frame3(f, budget); pm4_resume_arm(&rs, f); walk3(f); pieces++;
            if (getenv("W3DBG")) printf("  X3 piece %d ins %d: rs_call %u cfset %llx skipped %u mism %u skip %u abort %d calls %u\n",
                                        pieces, g_ins, f->rs_call, (unsigned long long)f->rs_cfset, f->xskipped,
                                        f->rs_mismatch, f->rs_skip, f->abort, f->calls);
            done = pm4_resume_step(&rs, f, acc);
        }
        g_ins = 0;
        printf("X3 a call inserted before the cursor's call: %s, restarts %u, change at call %u (events %u then, %u now), "
               "%u changes\n", res_name(rs.result), rs.restarts, rs.chg_call, rs.chg_old, rs.chg_new, rs.chg_n);
        ASSERT(done && (rs.result == PM4_RS_CHANGED || rs.result == PM4_RS_DONE) && rs.chg_n >= 1);
        ASSERT(rs.chg_call != ~0u && rs.chg_old != rs.chg_new);
    }

    /* X4 single call (CUSA05571 shape) + fine clock */
    {
        g_pp = 0;
        build(-1, 0, -1, NP);                     /* test_gv_walk A frame: one entry, 8 passes x 20 draws */
        frame(ref, 0); ASSERT(walk(ref) == PM4_OK);
        uint32_t b1 = ref->us / 4u;
        memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 64, 1); pm4_resume_policy_x(&rs, 1, 1, 1);
        int pieces = 0, done = 0; uint32_t mx = 0;
        for (int fr = 0; fr < 400 && !done; fr++) {
            if (rs.wait) { rs.wait--; continue; }
            build(-1, 0, -1, NP); frame(f, b1); pm4_resume_arm(&rs, f); walk(f); pieces++;
            if (f->us > mx) mx = f->us;
            done = pm4_resume_step(&rs, f, acc);
        }
        ASSERT(done && rs.result == PM4_RS_DONE && rs.covered == ref->draws);
        same_table(ref, acc);
        printf("X4 one-call frame, call-anchored mode (call 0, prefix without facts): DONE in %d pieces, merged == "
               "whole-frame walk\n", pieces);
        /* fine clock: heavy tables (a readable() check costs 300 us), one piece each way */
        cost = 300;
        frame(ref, 0); walk(ref);
        uint32_t b2 = ref->us / 5u;
        memset(&rs, 0, sizeof(rs)); pm4_resume_policy(&rs, 64, 1);
        frame(f, b2); pm4_resume_arm(&rs, f); walk(f);
        uint32_t coarse = f->us;
        memset(&rs, 0, sizeof(rs)); pm4_resume_policy(&rs, 64, 1); pm4_resume_policy_x(&rs, 1, 1, 1);
        frame(f, b2); pm4_resume_arm(&rs, f); ASSERT(f->budget_fine == 1); walk(f);
        uint32_t fine = f->us;
        printf("X4 heavy tables, budget %u us: 512-packet clock %u us, fine clock %u us\n", b2, coarse, fine);
        ASSERT(coarse > fine + 2000u && fine <= b2 + 2u * 300u + 64u);
        cost = 10;
    }

    /* X5 defaults */
    memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 5); pm4_resume_policy_x(&rs, 1, 1, 1);
    pm4_resume_abort(&rs);
    ASSERT(rs.xcall == 1 && rs.weak == 1 && rs.fine == 1 && rs.max_pieces == 64 && rs.gap == 5);
    memset(&rs, 0, sizeof(rs));
    build3(); frame3(f, budget); pm4_resume_arm(&rs, f);
    ASSERT(f->rs_xcall == 0 && f->rs_weak == 0 && f->budget_fine == 0);
    printf("X5 policy kept by pm4_resume_abort, off without pm4_resume_policy_x\n");
    return 0;
}
"""


def part_static() -> None:
    assert GV.count("pm4_resume_policy_x(") == 1
    pol = GV[GV.index("if (g_gvscan) {   // scan2"):]
    pol = pol[:pol.index("\n    }") + 6]
    assert "pm4_resume_policy_x(&R.rs, 1u, 1u, 1u);" in pol, pol
    fb = GV[GV.index("static void frame_begin(void)"):GV.index("static void cs_now(")]
    assert "R.pf.rs_xcall = 0; R.pf.rs_weak = 0; R.pf.budget_fine = 0;" in fb
    assert "if (g_gvscan && R.mode == PM4_FULL) R.pf.budget_us = GVS_WALK_MS * 1000u;" in fb
    assert re.search(r"#define GVS_GAP\s+5u", GV) and re.search(r"#define GVS_WALK_MS\s+5u", GV)
    assert "g_gvwc.walk_ms = 10u;" not in GV
    print("X5 gv.c: the policy only in the gv_scan branch, reset every frame, 5 ms pieces (no 10 ms step), gap 5")


def main() -> None:
    out = tgw.run("pm4_walk3", PRE + BODY)
    print(out, end="")
    part_static()
    print("test_gv_walk3: OK")


if __name__ == "__main__":
    main()
