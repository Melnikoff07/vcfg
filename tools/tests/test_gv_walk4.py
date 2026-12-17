#!/usr/bin/env python3
"""work-notify round 2: the jump resume (wave 2 on the console: CUSA00411 'frame structure changes 3' with per-call
draw counts drifting by ~10; CUSA05571 one 100-145k dw entry re-walked from its start at 1-10 dw/us, ending 'no
progress' / 'piece limit').

pm4scan.c on the host (helpers of test_gv_walk A), the logged structures as synthetic frames, a model clock that
charges every dword read (reading command buffers is the cost, ~0.1 us / dw on the console):
J1 ONE entry, ~650 draws drifting +-60 per frame, heavy tables (CUSA05571): round 1 (call-anchored, prefix from the
   entry start) ends STUCK / LIMIT; the jump resume ends DONE in <= 24 pieces, each piece within its budget and
   spending most of it on new packets; the velocity row has its CB writer and the late reader
J2 60 submit calls, each call's draw count drifting by +-10 per frame (CUSA00411): round 1 restarts (CHANGED); the
   jump resume ends DONE; coverage >= 90 % of the frame
J3 pm4_sync: from every dword offset of a real stream it lands on a true packet start (never inside a packet)
J4 a frame that ends before the cursor's call: the scan is DONE (its tail is the part already walked)
J5 static: gv.c sets the jump policy for gv_scan titles only and says 'ИЩУ ВЕКТОРЫ' when the search starts; a real
   CB writer seen in a partial game-size scan counts for gv_scan titles (CUSA05571: writer unknown -> no TRY)
"""
import importlib.util
import pathlib

HERE = pathlib.Path(__file__).resolve().parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


tgw = load("test_gv_walk")
GV = tgw.GV
PRE = tgw.PM4[:tgw.PM4.index("/* a resumable scan as gv.c runs it")]

BODY = r"""
extern char *getenv(const char *);
/* frames: ncall calls, call c draws nd[c] draws; a table on every 3rd draw (128 dw apart); call VCALL writes the velocity
   target (16_16 FLOAT 960x540-like descriptor at VEL4), the last 3 calls read it late; every draw carries NOPS4 NOPs */
#define MAXC 64
static int NOPS4 = 24;
static const uint64_t VEL4 = 0x1524c80000ull;
static uint32_t tb4[4096 * 128];
static uint32_t cs4[MAXC], cl4[MAXC]; static int nc4 = 0, onecall = 0, vcall = 0;
static uint32_t nd[MAXC];
static void build4(int ncall)
{
    ncmd = 0; nc4 = ncall; uint32_t ti = 0;
    for (int c = 0; c < ncall; c++) {
        cs4[c] = ncmd;
        uint64_t tgt = 0x1600000000ull + ((uint64_t)c << 26);
        if (c == vcall) { bind_db(Z, 1); bind_cb(VEL4, 5, 7, 1088); } else { bind_db(Z, c == 0); bind_cb(tgt, 12, 7, 1080); }
        for (uint32_t d = 0; d < nd[c]; d++) {
            if (d % 3u == 0u && ti < 4096) {
                uint32_t *t = &tb4[ti++ * 128];
                memset(t, 0, 64);
                if (c >= ncall - 3) tsh(t, VEL4, 5, 7, 1920, 1080, 14);
                else if (c > 0) tsh(t, 0x1600000000ull + ((uint64_t)(c - 1) << 26), 12, 7, 1920, 1080, 14);
                uint32_t ud[2]; ptr2(ud, t); sh(0x00C, ud, 2);
            } else { uint32_t ud[2] = { 0, 0 }; sh(0x00C, ud, 2); }
            for (int k = 0; k < NOPS4; k++) nop();
            draw();
        }
        cl4[c] = ncmd - cs4[c];
    }
}
static pm4_frame_t *curf4 = 0;
static uint32_t dwdiv = 4;   /* model: 1/dwdiv us per dword read */
static uint64_t clk4(void *u) { (void)u; return clk++ + (curf4 ? curf4->dwords / dwdiv : 0u); }
static void frame4(pm4_frame_t *f, uint32_t budget)
{
    frame(f, budget); f->clock = clk4; curf4 = f; f->budget_fine = 1;
}
static int walk4(pm4_frame_t *f)
{
    pm4_frame_begin(f);
    if (onecall) { pm4_call_begin(f); return pm4_walk_entry(f, cmd, ncmd, 0); }
    for (int c = 0; c < nc4 && !f->abort; c++) { pm4_call_begin(f); pm4_walk_entry(f, cmd + cs4[c], cl4[c], 0); }
    return f->abort;
}
static uint32_t seed = 12345;
static uint32_t rnd(void) { seed = seed * 1103515245u + 12345u; return (seed >> 16) & 0x7FFFu; }
static uint32_t base_nd[MAXC]; static int drift = 0;
static void mk(int ncall) { for (int c = 0; c < ncall; c++) { int v = (int)base_nd[c] + (drift ? (int)(rnd() % (2 * drift + 1)) - drift : 0); nd[c] = v < 1 ? 1 : (uint32_t)v; } build4(ncall); }
static const char *res_name(int r)
{
    static const char *n[] = { "ONE", "DONE", "LIMIT", "STUCK", "CHANGED", "OTHER" };
    return r >= 0 && r <= 5 ? n[r] : "?";
}
typedef struct { int res, pieces, frames; uint32_t covered, total, maxus, minnew, jumps; int vel_w, vel_late; } run_t;
static run_t scan4(int ncall, uint32_t budget, int jump, int max_frames)
{
    static pm4_frame_t f, acc;
    pm4_resume_t rs; memset(&rs, 0, sizeof(rs));
    pm4_resume_policy(&rs, 64, 5); pm4_resume_policy_x(&rs, 1, 1, 1); pm4_resume_policy_j(&rs, (uint32_t)jump);
    run_t o; memset(&o, 0, sizeof(o)); o.minnew = ~0u; o.res = -1;
    for (int fr = 0; fr < max_frames; fr++) {
        o.frames++;
        if (rs.wait) { rs.wait--; continue; }
        mk(ncall);
        frame4(&f, budget); pm4_resume_arm(&rs, &f);
        walk4(&f);
        o.pieces++;
        if (f.us > o.maxus) o.maxus = f.us;
        if (rs.active && f.jumped && f.abort == PM4_ABORT_TIME) {   /* new packets: the walk after the jump */
            uint32_t newd = f.draws - f.rs_d0;
            if (newd < o.minnew) o.minnew = newd;
        }
        if (getenv("W4DBG")) printf("  piece %d: jump %u at %u call %u entry %u, skipped %u, abort %d, draws %u (+%u), us %u\n",
                                    o.pieces, f.jumped, f.jump_dw, f.rs_jcall, f.rs_jentry, f.xskipped, f.abort, f.draws,
                                    f.draws - f.rs_d0, f.us);
        if (pm4_resume_step(&rs, &f, &acc)) {
            o.res = rs.result; o.covered = rs.covered; o.total = rs.total; o.jumps = rs.jumps;
            const pm4_rt_t *v = row(&acc, VEL4, 5);
            o.vel_w = v ? (int)v->wdraws : -1; o.vel_late = v && v->samp_ps > 0;
            return o;
        }
    }
    return o;
}
int main(void)
{
    RD(cmd, sizeof(cmd)); RD(tb4, sizeof(tb4));
    cost = 30;   /* a table read ~ 30 us (CUSA05571: ~34 us per table) */
    pm4_frame_t *ref = (pm4_frame_t *)calloc(1, sizeof(pm4_frame_t));

    /* J1: one entry, ~650 draws, drift +-60 (CUSA05571 504..734 draws) */
    onecall = 1; vcall = 2;
    for (int c = 0; c < 12; c++) base_nd[c] = 54;
    drift = 0; mk(12); frame4(ref, 0); ASSERT(walk4(ref) == PM4_OK);
    uint32_t full = ref->us, budget = full / 12u;
    printf("J1 frame: one entry, %u dw, %u draws, whole walk %u us (model), piece budget %u us\n", ncmd, ref->draws, full, budget);
    drift = 5;
    run_t a = scan4(12, budget, 0, 2000);
    printf("J1 round 1 (call-anchored, prefix from the entry start): %s after %d pieces, coverage %u/%u\n",
           res_name(a.res), a.pieces, a.covered, a.total);
    ASSERT(a.res == PM4_RS_STUCK || a.res == PM4_RS_LIMIT || a.res == PM4_RS_CHANGED);
    run_t b = scan4(12, budget, 1, 2000);
    printf("J1 jump resume: %s after %d pieces (%u jumps), coverage %u/%u, max piece %u us (budget %u), least new draws "
           "in a piece %u, velocity writer %d draws, read late %d\n", res_name(b.res), b.pieces, b.jumps, b.covered,
           b.total, b.maxus, budget, b.minnew, b.vel_w, b.vel_late);
    ASSERT(b.res == PM4_RS_DONE && b.pieces <= 24 && b.maxus <= budget + 200u && b.minnew >= 10u);
    ASSERT(b.vel_w > 0 && b.vel_late);
    ASSERT(b.covered * 10u >= b.total * 9u);

    /* J2: 60 calls, +-10 per call per frame (CUSA00411) */
    onecall = 0; vcall = 20; NOPS4 = 6;
    for (int c = 0; c < 60; c++) base_nd[c] = 30;
    drift = 0; mk(60); frame4(ref, 0); ASSERT(walk4(ref) == PM4_OK);
    full = ref->us; budget = full / 14u;
    printf("J2 frame: 60 calls, %u dw, %u draws, whole walk %u us (model), piece budget %u us\n", ncmd, ref->draws, full, budget);
    drift = 10;
    a = scan4(60, budget, 0, 3000);
    printf("J2 round 1 (call-anchored, event matching): %s after %d pieces, coverage %u/%u\n", res_name(a.res), a.pieces,
           a.covered, a.total);
    run_t c2 = scan4(60, budget, 1, 3000);
    printf("J2 jump resume: %s after %d pieces (%u jumps), coverage %u/%u, max piece %u us, velocity writer %d, late %d\n",
           res_name(c2.res), c2.pieces, c2.jumps, c2.covered, c2.total, c2.maxus, c2.vel_w, c2.vel_late);
    ASSERT(c2.res == PM4_RS_DONE && c2.pieces <= 32 && c2.maxus <= budget + 200u && c2.vel_w > 0 && c2.vel_late);
    ASSERT(c2.covered * 10u >= c2.total * 9u);

    /* J3: pm4_sync lands on packet starts */
    {
        static uint8_t start[1 << 16];
        drift = 0; onecall = 1; mk(12);
        memset(start, 0, sizeof(start));
        for (uint32_t i = 0; i < ncmd; ) {
            start[i] = 1;
            uint32_t h = cmd[i];
            i += (PKT_TYPE(h) == 2u) ? 1u : PKT_COUNT(h) + 2u;
        }
        uint32_t bad = 0, none = 0, maxd = 0;
        for (uint32_t s = 0; s < ncmd; s++) {
            uint32_t at = pm4_sync(cmd, ncmd, s, 1024u, 8u);
            if (at == ~0u) { none++; continue; }
            if (!start[at]) bad++;
            if (at - s > maxd) maxd = at - s;
        }
        printf("J3 pm4_sync from %u offsets: %u inside a packet, %u not found, farthest %u dw\n", ncmd, bad, none, maxd);
        ASSERT(bad == 0 && none <= 4u && maxd < 64u);   /* none: offsets inside the last packet */
    }

    /* J4: the frame ends before the cursor's call */
    {
        static pm4_frame_t f, acc;
        pm4_resume_t rs; memset(&rs, 0, sizeof(rs));
        pm4_resume_policy(&rs, 64, 1); pm4_resume_policy_x(&rs, 1, 1, 1); pm4_resume_policy_j(&rs, 1);
        onecall = 0; drift = 0; for (int c = 0; c < 60; c++) base_nd[c] = 30;
        mk(60); frame4(ref, 0); walk4(ref);
        uint32_t b4 = ref->us * 9u / 10u;
        mk(60); frame4(&f, b4); pm4_resume_arm(&rs, &f); walk4(&f);
        ASSERT(pm4_resume_step(&rs, &f, &acc) == 0 && rs.jcall >= 40u);
        rs.wait = 0;
        mk(30); frame4(&f, b4); pm4_resume_arm(&rs, &f); walk4(&f);   /* this frame has 30 calls */
        ASSERT(pm4_resume_step(&rs, &f, &acc) == 1 && rs.result == PM4_RS_DONE && f.xskipped == 30u);
        printf("J4 cursor in call %u, the next frame has 30 calls: DONE (nothing read)\n", rs.jcall);
    }
    return 0;
}
"""


def part_static() -> None:
    pol = GV[GV.index("if (g_gvscan) {   // scan2"):]
    pol = pol[:pol.index("\n    }") + 6]
    assert "pm4_resume_policy_j(&R.rs, 1u);" in pol and "vn_event(VN_SEARCH, 0, 0);" in pol, pol
    assert GV.count("pm4_resume_policy_j(") == 1
    mc = GV[GV.index("int full = !f->abort && f->draws >= GVW_GAME_DRAWS;"):]
    mc = mc[:mc.index("c->late = 1;")]
    assert "int game = g_gvscan && f->draws >= GVW_GAME_DRAWS;" in mc and "if ((full || game) && real > c->wdraws)" in mc
    print("J5 gv.c: jump policy and 'ИЩУ ВЕКТОРЫ' at the gv_scan start; partial game-size scans count a real CB writer")


def main() -> None:
    out = tgw.run("pm4_walk4", PRE + BODY)
    print(out, end="")
    part_static()
    print("test_gv_walk4: OK")


if __name__ == "__main__":
    main()
