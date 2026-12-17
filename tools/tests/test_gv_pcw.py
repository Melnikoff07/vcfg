#!/usr/bin/env python3
"""pcnet on a gv_wide velocity target. F4: pcnet decodes it itself (flag file /data/bb_probe/pcw, '0' = the gw2 guard).

gw2 / d092dc3: pcnet (pcnet.py _vel) read the game vector as raw * scale, without the per-axis decode of a gv_wide
target (CV_GWIDE, used by gmv_splat_w) and without the display px -> target size mapping, so canvas_build kept a gv_wide
target in cv_mv_order (the guard). F4: every pcnet read maps the display pixel to gmv_splat_w's texel and decodes
(ptable flags.z / .w = size / display, written by canvas_build only for cv_mv_wide); the guard is off by default and
stays as the flag '0'.

A. static: the guard in the pcmode expression, vprev dropped only under the guard, the flag (default 1, '0' = guard)
   read in canvas_flags_io like f1q, ptable flags.z / .w written from the velocity T# for cv_mv_wide only.
B. the real canvas_build (test_gv_wide harness): a standard target runs pcnet as before (flags.z / .w 0); a gv_wide
   target with no flag file runs pcnet too, with the texel scales in the table and vprev kept; pcw '0' brings the
   guard back (cv_mv_order with gmv_splat_w, cv_pc_vseq 0, one log line); 'x' = pcnet again (first frame without A
   vectors); a standard target after a wide one goes on with pcnet. pc-lite: wide builds, wide + '0' native frame.
C. numbers (tools/pcnet_port/wide_check.py on the CPU): classic/canvas/build.py of this tree == the committed headers;
   on a standard target the F4 kernels == those of d092dc3 bit for bit; on a gv_wide target pcnet's every read ==
   the decoded vector at gmv_splat_w's texel, vprev == 4 x gmv_splat_w's D.
"""
import io
import os
import pathlib
import subprocess
import sys
import tarfile

import test_gv_wide as tgw

SRC = tgw.SRC
WEIGHTS = pathlib.Path(r"E:/ngfg/review23/final_generated/weights.fp16")   # REPORT_GVCAL section 14
BUILD_ARGS = ["--thin-mid", "--stationary", "--edge-history", "--depth-fg", "--mv-fg", "--pcnet"]

MAIN = r"""
static int sx_ok(const uint32_t *t, int wide) {
    const uint32_t *pf = t + CV_PTABLE / 4u, t2 = t[(CV_GTABLE + 32u) / 4u + 2u];
    if (!wide) return pf[2] == 0u && pf[3] == 0u;
    float sx = (float)((t2 & 16383u) + 1u) * (1.f / 1920.f), sy = (float)(((t2 >> 14) & 16383u) + 1u) * (1.f / 1080.f), g[2];
    memcpy(g, pf + 2, 8);
    return g[0] == sx && g[1] == sy && pf[2] != 0u;
}
int main(void) {
    uint32_t tail[64]={PKT3(0x10,63,0)},*d=0;
    uint64_t b=0x123400000ull, mid=0x125000000ull, pool=(uint64_t)(uintptr_t)g_work, code=pool+CV_CODE_OFFSET, a=0;
    CHECK(CV_WIDE==1 && CV_PC && CV_PCW==1);
    { float i1 = 1.f / 1920.f, i2 = 1.f / 1080.f; uint32_t u1, u2; memcpy(&u1, &i1, 4); memcpy(&u2, &i2, 4);
      CHECK(u1 == 0x3a088889u && u2 == 0x3a72b9d6u); }   /* = pcnet.py / gmv.py f(1 / DW), f(1 / DH) */
    uint32_t n=canvas_build(&d,b,mid,1920,8,0,1,33333,1,1,15,tail);
    CHECK(n);
    finish(1,3.f);
    uint16_t *zz=(uint16_t *)(g_work+CV_DEPTH_A_OFFSET);
    for (unsigned j=0;j<480u*270u;j++) zz[j]=(uint16_t)(0x2000u+(j%977u));
    zz=(uint16_t *)(g_work+CV_DEPTH_B_OFFSET);
    for (unsigned j=0;j<480u*270u;j++) zz[j]=(uint16_t)(0x2000u+(j%977u));
    zfg_mode=1; mvfg_mode=1; wide_on=1; cv_initialized_pool=0;
    CHECK(cv_pcw==1u);   /* no file: pcnet with the decode (F4) */
    uint32_t seq=2, seen=0, seenw=0;
    /* phase: 0 standard, 1 wide (default: pcnet), 2 wide + pcw '0' (guard), 3 wide + pcw 'x' (pcnet), 4 standard */
    static const unsigned plen[5]={5u,5u,4u,4u,5u};
    for (unsigned ph=0;ph<5u;ph++) {
        wide_tgt = ph>=1u && ph<=3u;
        if (ph==2u || ph==3u) {
            flags_have=1; flags_n=3; flags_file[0]=1; flags_file[1]=0; flags_file[2]=1;   /* gmv_flags = default 1 0 1 */
            pcl_file_word = ph==2u ? "0\n" : "x";                                          /* pcw (and f1q) */
            simulated_us+=3000000u; canvas_flags_io();
            CHECK(cv_pcw==(ph==2u ? 0u : 1u) && cv_f1q==(ph==2u ? 0u : 1u) && cv_gmv_flags==CV_GMV_FLAGS_DEFAULT);
            flags_have=0;
        }
        for (unsigned f=0;f<plen[ph];f++,seq++) {
            good_stats();
            n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
            uint32_t *t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
            uint32_t pcm=t[CV_PTABLE/4u], zu=t[CV_ZFLAGS/4u+1u];
            CHECK(n && t[CV_GTABLE/4u]==1 && cv_mv_wide==(uint32_t)wide_tgt && sx_ok(t, wide_tgt));
            CHECK(splat_code(d,n,t,&a) && a==code+(wide_tgt ? cv_passw[0].offset : cv_pass[cv_passw[0].of].offset));
            if (wide_tgt) { float w4[4]; memcpy(w4,t+CV_GWIDE/4u,16); CHECK(w4[0]==1920.f && w4[1]==1080.f); }
            if (ph==2u) {
                CHECK(pcm==0 && cv_pc_vseq==0);   /* the guard: gather with the decode, no vprev */
            } else if (f==0u && (ph==0u || ph==3u)) {
                CHECK(pcm==0);   /* first frame: no A vectors (start / after the guard) */
            } else {
                CHECK(pcm==zu && cv_pc_vseq==seq);  /* pcnet whenever depth A is valid, vprev kept (wide too) */
                seen+=pcm; seenw+=pcm&&wide_tgt;
            }
            /* the order dispatched: cv_mv_order only under the guard */
            const uint8_t *ord=pcm ? cv_pc_order : cv_mv_order;
            uint32_t cnt=pcm ? CV_PC_COUNT : CV_MV_COUNT, nd=0, o=0;
            while (o<n-64u) {
                uint32_t header=d[o], op=(header>>8)&255u;
                if (op==0x15u) { CHECK(nd<cnt && d[o+1]==cv_pass[ord[nd]].gx && d[o+2]==cv_pass[ord[nd]].gy); nd++; }
                o+=((header>>16)&0x3fffu)+2u;
            }
            CHECK(nd==cnt && !strcmp(cv_pass[ord[cnt-2u]].name,"pc_vcopy"));
            CHECK(cv_pcw_glogged==(uint32_t)(ph==2u));
            finish(seq,0.f);
        }
        if (ph==1u || ph==3u) CHECK(seenw>=3u);   /* pcnet on the wide target */
    }
    CHECK(seen==17u && seenw==8u && mvfg_invalid_calls==0);   /* every frame with A vectors: 4 + 5 + 3 + 5, wide 5 + 3 */
    /* pc-lite (no gather): a gv_wide target builds with pcnet by default; under the guard ('0') the native frame
       (return 0) as without vectors, not a cold copy of B every frame */
    g_cv_lite=3; g_cv_flex=0; g_cv_720=0; g_pre_work_sz=CV_PCL_POOL_HY; cv_initialized_pool=0;
    for (unsigned ph=0;ph<4u;ph++) {
        wide_tgt = ph>=1u;
        if (ph>=2u) {
            flags_have=1; flags_n=3; flags_file[0]=1; flags_file[1]=0; flags_file[2]=1;
            pcl_file_word = ph==2u ? "0" : "1";
            simulated_us+=3000000u; canvas_flags_io(); flags_have=0;
            CHECK(cv_pcw==(ph==2u ? 0u : 1u));
        }
        for (unsigned f=0;f<3u;f++,seq++) {
            good_stats();
            n=canvas_build(&d,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
            if (ph==2u) { CHECK(n==0 && cv_mv_prev==0 && cv_pc_vseq==0); continue; }
            CHECK(n);
            uint32_t *t=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
            CHECK(sx_ok(t, wide_tgt));
            finish(seq,0.f);
        }
    }
    g_cv_lite=0; g_pre_work_sz=CV_POOL_BYTES; cv_initialized_pool=0;
    printf("canvas pcw pc-lite: gv_wide target builds (pcnet + decode), '0' -> native frame, back with '1'\n");
    printf("canvas pcw: standard target pcnet as before (flags.z/.w 0), gv_wide target pcnet with the texel scales in "
           "the table and vprev kept (%u wide pcnet frames), pcw '0' = gw2 guard, 'x' = pcnet again (%u pcnet frames)\n",
           seenw, seen);
    return 0;
}
"""


def part_a() -> None:
    live = (SRC / "canvas_live.h").read_text(encoding="utf-8")
    assert "pcmode = !shadow && !wguard && (fl & 16u) && vok && zuse;" in live, "guard in pcmode"
    assert "wguard = cv_mv_wide && !__atomic_load_n(&cv_pcw, __ATOMIC_ACQUIRE);" in live, "guard only for cv_mv_wide"
    assert "cv_pc_vseq = shadow || wguard ? 0u : seq;" in live, "no vprev from a guarded wide frame"
    # F4: default 1 (pcnet with the decode), '0' = the guard
    assert "static volatile uint32_t cv_pcw = 1u;" in live
    io_ = tgw.between(live, "static void canvas_flags_io(void)", "#if CV_PC\n/* the net flag")
    pcw = tgw.between(io_, 'fopen("/data/bb_probe/pcw", "r")', "__atomic_store_n(&cv_pcw")
    assert "if (*c == '0') w = 0u;" in pcw and "w = 1u" not in pcw
    assert "        uint32_t w = 1u;\n        int wfile = 0;\n        FILE *wf = fopen(\"/data/bb_probe/pcw\"" in io_
    assert io_.index('"/data/bb_probe/f1q"') < io_.index('"/data/bb_probe/pcw"'), "pcw re-read with gmv_flags / f1q (2 s)"
    assert "CANVAS: gv_wide target: pcnet off, gmv gather (decode" in live and "cv_pcw_glogged = (uint32_t)wguard;" in live
    assert "if (!shadow && (uint32_t)wguard != cv_pcw_glogged)" in live
    assert "else if ((fl & 16u) && !shadow && !wguard) cv_pcn_noa++;" in live
    assert "& 16u) || wguard) {   /* no vectors, the net off, gv_wide */" in live
    # ptable flags.z / .w: 0, the texel scales only for cv_mv_wide, from the velocity T# (as gmv_splat_w)
    pt = tgw.between(live, "pf[0] = pcmode; pf[1] = (fl >> 5) & 3u; pf[2] = pf[3] = 0;", "canvas_float_texture(")
    assert "if (cv_mv_wide) {" in pt and "const uint32_t t2 = t[(CV_GTABLE + 32u) / 4u + 2u];" in pt
    assert "(float)((t2 & 16383u) + 1u) * (1.f / 1920.f)" in pt and "(float)(((t2 >> 14) & 16383u) + 1u) * (1.f / 1080.f)" in pt
    b = tgw.between(live, "    int pcmode = 0;", "int vok =")
    assert b.index("cv_mv_wide = 0;") < b.index("gv_mvfg_target(") < b.index("cv_mv_wide = (uint32_t)(gv_mvfg_wide(wd) == 1);")
    # pcnet.py: the vector readers set up the decode; the velocity T# is read only in _vel (std / wide branch)
    pc = (tgw.ROOT / "classic" / "canvas" / "pcnet.py").read_text(encoding="utf-8")
    for p in ("pc_cell", "pc_feat", "pc_out", "pc_vcopy"):
        body = tgw.between(pc, f"def {p}(k, s):", "\n\n\n")
        assert "_setup(k, s, vel=True)" in body, p
    # _vel: def + std + wide; speed4 _vel_n (pc_cell, several pixels under one F4 branch): plain + wide + std
    assert pc.count("k.desc(s['gtable'] + 32, 8)") == 3 and pc.count("_img_load(k, t, ") == 6
    for fn in ("_vel", "_vel_n"):
        vb = tgw.between(pc, f"def {fn}(k, s, ", "\n\n\n")
        assert "_texel(k, w, px, py)" in vb and "_clean1(k, k.fa(k.fm(k.channel(" in vb, fn
        assert "_clean(k, k.channel(c, 0), scale)" in vb, fn
    rest = pc
    for fn in ("_vel", "_vel_n"):
        rest = rest.replace(tgw.between(pc, f"def {fn}(k, s, ", "\n\n\n"), "")
    assert rest.count("k.desc(s['gtable'] + 32, 8)") == 0, "the velocity T# is read only in _vel / _vel_n"
    print("pcw static: default pcnet with the decode, '0' = guard in pcmode, vprev dropped only then, flag re-read with "
          "f1q, ptable flags.z/.w only for cv_mv_wide, every pcnet vector read through _vel")


def part_b() -> None:
    text = (tgw.ROOT / "tools" / "tests" / "test_canvas_runtime.py").read_text(encoding="utf-8")
    sys.path.insert(0, str(tgw.ROOT / "tools" / "tests"))
    import test_canvas_runtime as tcr
    pre = tgw.between(text, "pre=r'''", "'''\n    checks=")[len("pre=r'''"):]
    head = tgw.CANVAS_MAIN[:tgw.CANVAS_MAIN.index("int main(void) {")]
    old = "static size_t cv_pool_need(void) { return CV_POOL_BYTES; }"
    assert head.count(old) == 1
    head = head.replace(old, "static size_t cv_pool_need(void) { return g_cv_lite == 3 ? CV_PCL_POOL_HY : CV_POOL_BYTES; }")
    code = tcr.macro('PKT3') + pre + tcr.DESC[tcr.DESC.index('static inline void make_t_ex'):
                                               tcr.DESC.index('static inline void fill_pcopy8_table')]
    code += tcr.macro('PASS_BARRIER') + tcr.macro('SET_PASS') + head + MAIN
    print(tgw.run_c("gvpcw_canvas", code).strip())


def gen(src: pathlib.Path, out: pathlib.Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, str(src / "build.py"), "--llc", tgw.cfg["llc_gfx700"], "--weights", str(WEIGHTS),
                        *BUILD_ARGS, "--out", str(out)], cwd=src, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


def part_c() -> None:
    if not WEIGHTS.exists():
        print(f"pcw part C SKIPPED: no {WEIGHTS}")
        return
    out = tgw.ROOT / "build" / "tests" / "gv_pcw"
    new = out / "gen_new"
    gen(tgw.ROOT / "classic" / "canvas", new)
    for h in ("canvas_plan.h", "canvas_shaders.h", "canvas_weights.h"):
        assert (new / h).read_bytes() == (SRC / h).read_bytes(), f"{h}: build.py output != committed"
    repo = os.environ.get("VCFG_GIT_DIR", str(tgw.ROOT))
    tar = subprocess.run(["git", "-C", repo, "archive", "--format=tar", tgw.F4_BASE, "classic/canvas",
                          "classic/gen_shaders.py"],
                         capture_output=True, check=True).stdout
    base_src = out / f"src_{tgw.F4_BASE}"
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        tf.extractall(base_src, filter="data")
    old = out / f"gen_{tgw.F4_BASE}"
    gen(base_src / "classic" / "canvas", old)
    r = subprocess.run([sys.executable, str(tgw.ROOT / "tools" / "pcnet_port" / "wide_check.py"), str(old), str(new),
                        str(out / "wide_check")], capture_output=True, text=True)
    print(r.stdout.strip())
    assert r.returncode == 0, r.stderr[-3000:]
    print("pcw numbers: build.py == committed headers; standard target bit-equal to d092dc3; gv_wide reads == "
          "gmv_splat_w's decoded vector")


def main() -> None:
    part_a()
    part_b()
    part_c()
    print("test_gv_pcw: all checks passed")


if __name__ == "__main__":
    main()
