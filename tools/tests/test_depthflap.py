#!/usr/bin/env python3
"""depthfix: the game depth target must not flap (wave5 console run 13.11, logs E:/ngfg/port/scan/wave5).

Runs the real gv.c pieces (decls, gvcache block, depthfix helpers z_pick / z_rev_of / z_evidence / zp_tick /
zp_rearm, gv_zfg_target / gv_zfg_invalid, mv_confirmed_holding) and the real canvas_live.h cv_zcheck on the host
(clang -> lli, harness of test_gvcache) and replays the patterns of the run:

 A. CUSA13323 / CUSA00207: a target plausible for 90 frames, then a 60-frame menu (implausible): kept (before: dropped
    after 30, 24 drops in 60 s); dropped only after 900 implausible frames in a row; a new target still after 30.
 B. CUSA13323: 1504a08000 written by one ALWAYS draw in the menu: reversed Z from gvcache kept (before: 'normal Z',
    stored to gvcache at 37.67 s, seeded 'normal' at 44.72 s) and not taken as a target (no z-tested draw); decided
    once from 527 GEQUAL draws, a later frame with 2 LEQUAL draws does not flip it.
 C. the depth the TAA pass reads (GV TAA pass depth=1504a08000) wins over a better scored 1525478000; without a TAA
    pass the geometry pass (380 LEQUAL draws) wins over a 20-draw copy pass with a higher score (CUSA00207).
 D. CUSA08519: two counted failures of the seeded depth in a long loading screen drop the depth entry only; the
    velocity entry and the file stay (before: 'gvcache dropped ... seeded targets failed the canvas check 2 times').
    A seeded depth that was plausible for 30 frames since the seed: the failure is not counted.
 F. DEPTHFIX-b: a proven target implausible for 90 frames (level change while LOCKED) allows a slow depth rescan
    (mv_confirmed_holding 0, target kept); 30 plausible frames or another generation end it; MSAA geometry not picked.
 E. CUSA08519: a seeded depth failing in each of its 12 menu seeds (one per 10 s, 120 s) is never counted; the file,
    the velocity and the depth stay, LOCK holds once gameplay starts (before: file dropped at the 5th failure).
"""
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gvcache as tg  # noqa: E402  (harness, LLVM paths, gv.c slicers)

CL = (tg.SRC / "canvas_live.h").read_text(encoding="utf-8")
OUT = tg.ROOT / "build" / "tests" / "depthflap"


def cl_fn(name: str) -> str:
    m = re.search(r"^static\s+[^\n(]+\b" + name + r"\([^)]*\)\n\{", CL, re.M)
    assert m, f"{name} not in canvas_live.h (depthfix not applied)"
    pos = CL.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (CL[end] == "{") - (CL[end] == "}")
        end += 1
    return CL[m.start():end] + "\n"


def cl_defines() -> str:
    out = [ln for ln in CL.splitlines() if re.match(r"#define CV_Z_(BAD_NEW|PROVEN|BAD_PROVEN|STALE|FRESH)\b", ln)]
    assert len(out) == 5, "CV_Z_* hysteresis / stale constants not in canvas_live.h (DEPTHFIX-b not applied)"
    return ("\n".join(out) + "\nstatic uint32_t cv_zbad, cv_zgood_gen, cv_zbad_gen = 0xffffffffu;\n"
            "static uint32_t cv_zstale, cv_zfresh, cv_zstale_gen = 0xffffffffu;\n")


MAIN = r"""
#define F13323 "/data/bb_probe/gvcache-CUSA13323.txt"
#define F08519 "/data/bb_probe/gvcache-CUSA08519.txt"
static void session(const char *title, const char *ver)
{
    memset((void *)&V, 0, sizeof(V)); memset((void *)&Z, 0, sizeof(Z)); memset(&GC, 0, sizeof(GC));
    memset(&ZC, 0, sizeof(ZC)); memset(&ZP, 0, sizeof(ZP)); memset(ZR, 0, sizeof(ZR)); g_zr_next = 0;
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0;
    g_gvc_req = 0; g_gvc_vgood = g_gvc_zgood = 0; g_taa_depth = 0;
    strcpy(g_title, title); strcpy(g_appver, ver);
    g_mvfg = 1; g_zfg = 1; g_probe_idle = 0; sim_unmapped = 0;
    sim_now += 1000000u;
    log_clear();
}
static void tick(int game) { gvc_tick(sim_now); if (game) g_gvc_game_n++; sim_now += 10000u; }
static pm4_rt_t *zrt(pm4_frame_t *f, uint64_t base, uint32_t pitch, uint32_t tile, uint32_t always, uint32_t gequal,
                     uint32_t lequal, int score)
{
    pm4_rt_t *r = &f->rt[f->nrt++];
    memset(r, 0, sizeof(*r));
    r->base = base; r->d.depth = 1; r->d.fmt = 3; r->d.num = 7; r->d.pitch = pitch; r->d.alloc_h = 1152; r->d.tile = tile;
    r->w = 1920; r->h = 1080; r->zfunc[7] = always; r->zfunc[6] = gequal; r->zfunc[3] = lequal;
    r->draws = r->zdraws = always + gequal + lequal; r->score = score;
    return r;
}
int main(void)
{
    /* A. canvas hysteresis */
    uint32_t drop = 0, at = 0;
    for (int i = 0; i < 90; i++) ASSERT(cv_zcheck(1, 2u) == 0);
    for (int i = 1; i <= 60; i++) if (cv_zcheck(0, 2u)) { drop = 1; at = (uint32_t)i; }
    ASSERT(!drop);                                   /* before: dropped at frame 30 of the menu */
    ASSERT(cv_zcheck(1, 2u) == 0);                   /* gameplay again: the run is over */
    for (int i = 1; i <= 900 && !drop; i++) if ((drop = cv_zcheck(0, 2u)) != 0) at = (uint32_t)i;
    ASSERT(drop == 900u && at == 900u);                     /* proven: only a 30 s run drops it */
    drop = 0;
    for (int i = 1; i <= 30 && !drop; i++) if (cv_zcheck(0, 4u)) { drop = 1; at = (uint32_t)i; }
    ASSERT(drop && at == 30u);                       /* a new generation (new / seeded target): 30 as before */
    for (int i = 0; i < 29; i++) ASSERT(cv_zcheck(1, 6u) == 0);
    for (int i = 1; i <= 30; i++) { uint32_t r = cv_zcheck(0, 6u); ASSERT(i < 30 ? r == 0 : r == 30u); }
    printf("A canvas: proven target (>= 30 plausible) kept through a 60-frame menu, dropped after 900; new target after 30\n");

    /* B. reversed Z from a menu frame; not taken; decided once */
    tg_reset_fs();
    fs_put(F13323, "gvcache 2\ntitle CUSA13323\nver 02.19\nfails 0\n"
                   "z 1504a08000 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1080 tile 0 zrev 1\n");
    session("CUSA13323", "02.19");
    tick(0);
    ASSERT(Z.ok && Z.seeded && Z.zrev == 1 && GC.z.ok && GC.z.zrev == 1);
    gv_zfg_invalid(Z.gen); tick(0);                       /* the seed dropped in the menu */
    ASSERT(!Z.ok);
    pm4_frame_t *f = &g_scan;
    memset(f, 0, sizeof(*f));
    pm4_rt_t *m = zrt(f, 0x1504a08000ull, 2048, 0, 1, 0, 0, 90);   /* menu: draws 1, always 1 */
    ASSERT(z_pick(f) == 0 && !z_evidence(m));
    ASSERT(z_rev_of(m) == 1);                        /* before: 'normal Z' (no Z.ok, ZC another address) */
    memset(f, 0, sizeof(*f));
    pm4_rt_t *g = zrt(f, 0x1504a08000ull, 2048, 0, 3, 527, 0, 100);   /* gameplay scan 32 */
    ASSERT(z_evidence(g) && z_rev_of(g) == 1);
    memset(f, 0, sizeof(*f));
    pm4_rt_t *o = zrt(f, 0x1504a08000ull, 2048, 0, 0, 0, 2, 100);     /* an odd frame: 2 LEQUAL draws */
    ASSERT(z_rev_of(o) == 1);
    memset(f, 0, sizeof(*f));
    pm4_rt_t *n = zrt(f, 0x8d05f0000ull, 2048, 0, 0, 0, 380, 80);     /* a normal-Z title: decided from evidence */
    ASSERT(z_rev_of(n) == 0);
    printf("B zrev: menu frame keeps reversed from gvcache, not taken (no z-tested draw); decided once, no flip\n");

    /* C. target choice */
    memset(f, 0, sizeof(*f));
    zrt(f, 0x1525478000ull, 1920, 14, 0, 20, 0, 95);
    zrt(f, 0x1504a08000ull, 2048, 0, 3, 527, 0, 70);
    g_taa_depth = 0x1504a08000ull;
    ASSERT(z_pick(f) == 1);
    g_taa_depth = 0;
    memset(f, 0, sizeof(*f));
    zrt(f, 0x8eb1d0000ull, 2048, 0, 0, 20, 0, 90);                  /* copy pass, higher score */
    zrt(f, 0x8d05f0000ull, 2048, 0, 0, 0, 380, 80);                 /* geometry pass */
    ASSERT(z_pick(f) == 1);
    memset(f, 0, sizeof(*f));
    zrt(f, 0x8eb1d0000ull, 2048, 0, 0, 200, 0, 90);
    zrt(f, 0x8d05f0000ull, 2048, 0, 0, 0, 380, 80);                 /* < 4x: the score decides as before */
    ASSERT(z_pick(f) == 0);
    memset(f, 0, sizeof(*f));                                          /* D1: an MSAA geometry pass is not capturable */
    zrt(f, 0x8eb1d0000ull, 2048, 0, 0, 20, 0, 90);
    pm4_rt_t *ms = zrt(f, 0x8d05f0000ull, 2048, 0, 0, 0, 380, 80); ms->flags |= PM4RT_MSAA;
    ASSERT(z_pick(f) == 0);
    printf("C pick: TAA-read depth first; geometry pass over a 20-draw copy pass; otherwise the score as before\n");

    /* D. gvcache: depth failures do not drop the velocity entry */
    const char *both = "gvcache 2\ntitle CUSA08519\nver 01.32\nfails 0\n"
                       "mv 08c2610000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14 score 1080 src CB\n"
                       "z 08a2710000 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1152 tile 0 zrev 1\n";
    tg_reset_fs(); fs_put(F08519, both);
    session("CUSA08519", "01.32");
    tick(1);
    ASSERT(V.seeded && Z.seeded);
    for (int k = 0; k < 2; k++) {
        tick(1);                                     /* a game scan after the seed: the failure counts */
        gv_zfg_invalid(Z.gen); tick(1);
        ASSERT(!Z.ok && GC.fails == 0);
        sim_now += 61000000u; tick(1);
        if (k == 0) ASSERT(Z.ok && Z.seeded && GC.zfails == 1);
    }
    ASSERT(fs_unlinks == 0 && fs_get(F08519) && strstr(fs_get(F08519), "mv 08c2610000 ") && !strstr(fs_get(F08519), "\nz "));
    ASSERT(V.ok && V.seeded && !Z.ok && GC.v.ok && !GC.z.ok && !seen("gvcache dropped"));
    ASSERT(seen("the depth entry is dropped, the velocity entry stays"));
    tg_reset_fs(); fs_put(F08519, both);
    session("CUSA08519", "01.32");
    tick(1);
    for (int i = 0; i < 30; i++) gv_zfg_good();
    tick(1);
    gv_zfg_invalid(Z.gen); tick(1);
    ASSERT(GC.fails == 0 && GC.zfails == 0 && seen("failure not counted"));
    printf("D gvcache: two depth failures drop the depth entry only (file and velocity stay); plausible depth not counted\n");

    /* E. CUSA08519 replay: 120 s of loading (scans see <= 15 draws: no game scan), the seeded depth implausible every
       time it is seeded. Before: 3 not counted, the 4th (46.82 s) and 5th (108.09 s) counted -> file dropped, the
       velocity entry with it, LOCK at 132 s after the scanner found both again. */
    tg_reset_fs(); fs_put(F08519, both);
    session("CUSA08519", "01.32");
    int episodes = 0;
    for (int i = 0; i < 120; i++) {                  /* 120 x 1 s */
        tick(0);
        if (Z.ok && Z.seeded) { gv_zfg_invalid(Z.gen); tick(0); episodes++; }
        sim_now += 1000000u;
    }
    ASSERT(episodes >= 10 && GC.fails == 0 && GC.zfails == 0 && fs_unlinks == 0 && !seen("gvcache dropped"));
    ASSERT(GC.v.ok && GC.z.ok && V.ok && V.seeded && strstr(fs_get(F08519), "\nz 08a2710000 "));
    sim_now += 11000000u; tick(1);                   /* gameplay: the depth seeded again within 10 s */
    ASSERT(Z.ok && Z.seeded && Z.zrev == 1);
    __atomic_store_n(&V.c_gen, V.gen, __ATOMIC_RELEASE);
    V.c_good0 = g_gvc_vgood;
    for (int i = 0; i < 30; i++) { gv_mvfg_good(); gv_zfg_good(); }
    tick(1);
    ASSERT(mv_confirmed_holding() == 1);             /* LOCK right away, with the cached targets */
    zp_tick(); for (int i = 0; i < 30; i++) gv_zfg_good(); zp_tick();
    ASSERT(ZP.ok && ZP.addr == 0x8a2710000ull && ZP.zrev == 1 && seen("GVZ depth target 08a2710000 proven"));
    printf("E CUSA08519 loading replay: %d menu failures of the seeded depth not counted, file + velocity kept, "
           "LOCK holds once gameplay starts\n", episodes);
    /* F. DEPTHFIX-b (review D2): a proven target implausible while LOCKED (level change) */
    for (int i = 0; i < 40; i++) { cv_zcheck(1, 8u); ASSERT(cv_zstale_step(1, 8u) == 0); }
    int ev = 0, evat = 0;
    for (int i = 1; i <= 120; i++) { ASSERT(cv_zcheck(0, 8u) == 0); int e = cv_zstale_step(0, 8u); if (e) { ev = e; evat = i; } }
    ASSERT(ev == 1 && evat == 90);                   /* stale after 90, once (not each frame) */
    for (int i = 1; i <= 29; i++) { cv_zcheck(1, 8u); ASSERT(cv_zstale_step(1, 8u) == 0); }
    cv_zcheck(0, 8u); ASSERT(cv_zstale_step(0, 8u) == 0);   /* a bad frame restarts the fresh run, still stale */
    for (int i = 1; i <= 30; i++) { cv_zcheck(1, 8u); int e = cv_zstale_step(1, 8u); ASSERT(i < 30 ? e == 0 : e == -1); }
    for (int i = 0; i < 89; i++) { cv_zcheck(0, 10u); ASSERT(cv_zstale_step(0, 10u) == 0); }   /* new gen: never stale */
    tg_reset_fs(); fs_put(F08519, both);
    session("CUSA08519", "01.32");
    tick(1);
    __atomic_store_n(&V.c_gen, V.gen, __ATOMIC_RELEASE);
    V.c_good0 = g_gvc_vgood;
    for (int i = 0; i < 30; i++) { gv_mvfg_good(); gv_zfg_good(); }
    tick(1);
    ASSERT(mv_confirmed_holding() == 1 && !z_stale_now());
    gv_zfg_stale(Z.gen, 1);
    ASSERT(z_stale_now() && Z.ok && mv_confirmed_holding() == 0);   /* unlock: depth rescan; the target is kept */
    ASSERT(seen("GVZ proven depth implausible for 90 frames"));
    gv_zfg_stale(Z.gen, 0);
    ASSERT(!z_stale_now() && mv_confirmed_holding() == 1);           /* plausible again: LOCKED again */
    gv_zfg_stale(Z.gen, 1);
    Z.gen += 2u;                                     /* the rescan cached another depth with z-tested draws */
    ASSERT(!z_stale_now() && mv_confirmed_holding() == 1);
    printf("F stale: proven target implausible 90 frames -> rescan allowed (target kept), 30 plausible end it; "
           "another generation clears it; MSAA geometry pass not picked\n");
    printf("test_depthflap: all checks passed\n");
    return 0;
}
"""


def main() -> None:
    decls = tg.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = tg.between("#define PD_DIR", "static const char *pdz_name")
    wide = tg.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    block = tg.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    s = tg.GV.find("// ---- depthfix: depth target choice")
    assert s >= 0, "depthfix helpers not in gv.c (z_pick / z_rev_of / zp_tick): the fix is not applied"
    dfix = tg.GV[s:tg.GV.index("// ---- depthfix end", s)]
    funcs = (tg.fn("mk_t_target") + tg.fn("mv_score") + tg.fn("mv_collect") + wide + tg.fn("mvfg_pick") +
             tg.fn("mvw_target") + tg.fn("gv_mvfg_target") + tg.fn("gv_zfg_target") + tg.fn("gv_mvfg_invalid") +
             tg.fn("gv_zfg_invalid") + tg.fn("gv_zfg_stale") + tg.one_line("gv_mvfg_good") + tg.one_line("gv_zfg_good") +
             tg.one_line("gv_mvfg_seeded"))
    harness = tg.HARNESS + "\nstatic void tg_reset_fs(void) { fs_reset(); }\n"
    body = (harness + decls + pstruct + funcs + block + dfix + tg.fn("mv_confirmed_holding") + cl_defines() +
            cl_fn("cv_zcheck") + cl_fn("cv_zstale_step") + MAIN)
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "depthflap.c", OUT / "depthflap.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(tg.LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(tg.SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(tg.LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print(r.stdout[-6000:] if r.returncode else "\n".join(x for x in r.stdout.splitlines() if not x.startswith("  lg:")))
    if r.stderr:
        print(r.stderr[-3000:])
    assert r.returncode == 0, f"depthflap: exit {r.returncode}"


if __name__ == "__main__":
    main()
