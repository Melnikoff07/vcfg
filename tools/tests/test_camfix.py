#!/usr/bin/env python3
"""CAMFIX host test: why cam_cb (3299672, wave4) never reached a camera match although the offline profile found ViewProj.

G1. Real wave4 CB / table bytes of the four offline finds (profile-*.bin TABLE chunks): CUSA00207 08c6c83330 (+0xf0 row
    std-Z, hfov 70.0), CUSA05571 0201a7cca0 (+0x0 row inf-rev-Z, hfov 91.5), CUSA10249 1600444160 (+0x40 / +0x80 row
    std-Z, hfov 39.6), CUSA13323 150340e230 (+0x11c col inf-rev-Z, hfov 67.4): cam_detect_vp accepts all of them, so the
    algebraic check was not the cause.
G2. pm4scan on a frame shaped like the wave4 replays: a square shadow pass with 70 small per-object V#s of 2 draws
    (fills the 64-entry pool), a 20-draw display-size copy pass on its own depth, and a 120-draw geometry pass where
    every draw binds a fresh ring-allocated 512 B EUD table (VS ud 2, the real CUSA00207 table) and 30 % of the draws a
    fresh 784 B V# (VS ud 4, the real CUSA05571 matrix CB). Before CAMFIX: 0 geometry candidates (per-address 1-draw
    tables, pool locked by the shadow pass). After: the ud 2 ring is ranked #0 with MAINZ + RING, the ud 4 ring
    qualifies at 30 %, the geometry depth is reported as cam_main_*, and a watch_only walk anchored to that depth
    resolves the first geometry table, in which cam_detect_vp finds the ViewProj at +0xf0.
G4. Review fixes: (1) gvcam_trk_pick anchors to the geometry depth only with a gv depth; without one the watch walk
    keeps trk_on = 0 and walks through a malformed packet (before: forced trk_on = 1 -> PM4_ABORT_BADPKT). (2)
    gvcam_camz_age refreshes the anchor on each scan with a geometry depth and expires it after 3 scans without.
G3. gvcam.h: one compact 'GVCAM state' line per 10 s (+ one final line) and the watch anchored to the geometry depth.
"""
import importlib.util
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("test_cam_cb", HERE / "test_cam_cb.py")
T = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(T)
SRC = T.SRC

# Real wave4 TABLE / CB chunks (profile-*.bin, round 0) holding the offline ViewProj finds
# CUSA00207 08c6c83330 (512 B)
HEX_CUSA00207 = (
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "a4d352090000a000000000002e0fd09400e00000000000000000000000000000"
    "a4d352090000a000000000002e0fd09400e00000000000000000000000000000"
    "0004000000f0ff000000f00a000000000000000000f0ff000000500a00000000"
    "9029c8c60880100019000000ac7f0700202bc8c60880100029000000ac7f0700"
    "3063bfc608801000d0000000ac7f070050faa3c60880100036000000ac7f0700"
    "50a5ee52098010000b000000ac7f07005106d5bd00000000104cb63fc9ffc0c3"
    "9372b3bec6e82040ddb1d1bc505a05c3bbdd7cbf60c00dbe8bbe93bd03adafc1"
    "a6dc7cbfc5bf0dbee9bd93bdb945afc100000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
)
# CUSA05571 0201a7cca0 (256 B)
HEX_CUSA05571 = (
    "28009eba3c6a79bfa73334ba741f89438ab525be163885ba8fbbdc3f715867c1"
    "c84227b8e94d31336fda7bb69b244b3eabdf7e3fca1687ba61e3bf3df9652242"
    "4d957ebaf4ff7fbfe46432ba9abf8c43b6e3bfbd87c119bab0df7e3fb5bd05c1"
    "abdf7e3fca1687ba61e3bf3df96522420000000000000000000000000000803f"
    "1cb923c24fc48c4323b59640b87d2b3f4d957ebaf4ff7fbfe46432ba00000000"
    "abdf7e3fca1687ba61e3bf3d00000000b6e3bfbd87c119bab0df7e3f00000000"
    "0000704400000744000000000000803f00000000000000000000000000000000"
    "0000000000000000000000000000000017b751390000a0401a61833f3dcd133f"
)
# CUSA10249 1600444160 (512 B)
HEX_CUSA10249 = (
    "6a917d3fff1f3534becf0c3e14afcc3fb04e9dba80fd7f3fd49d0d3c370392bf"
    "5fce0cbea3f90ebcf28e7d3ff4a171400000008000000080000000800000803f"
    "bf1630c0c57fe8b4d492c3be5f248ec0f3eac3bbbf049e403a60303d6d37b4c0"
    "1ad00cbe65fb0ebc10927d3f944862405fce0cbea3f90ebcf28e7d3ff4a17140"
    "551730c0b89135b60571c3be511c8ec0ec22c1bbca049e4022df2d3d854ab4c0"
    "1ad00cbe65fb0ebc10927d3f944862405fce0cbea3f90ebcf28e7d3ff4a17140"
    "7c7688bf6639963f2cc57cc00000803f898888b6c71bc73966668639550d79b9"
    "cdcc4cbe9a9919410000a0400000504100004042000040420000404200004042"
    "000040420000404258ff7f3f6f1283ba0000000000000000e29c3b419a1b4fc1"
    "000000000000000062092142087543c20000000000000000620921426209a1c1"
    "0000000000000000620921426209a1c10000000000000000620921426209a1c1"
    "0000000000000000620921426209a1c10000000000000000620921426209a1c1"
    "00000000000000009a99193a610bb6390000803f0000803f18f0ae3de8bf113e"
    "f6edc43e01efc43e4786bd3c8ae71d3d9359d53d5f5bd53d4786bd3c8ae71d3d"
    "9359d53d5f5bd53d4786bd3c8ae71d3d9359d53d5f5bd53d4786bd3c8ae71d3d"
    "9359d53d5f5bd53d4786bd3c8ae71d3d9359d53d5f5bd53d4786bd3c8ae71d3d"
)
# CUSA13323 150340e230 (512 B)
HEX_CUSA13323 = (
    "40104103150000000000803f0000000000000000cb81b8c5000000000000803f"
    "000000000c365ac500000000000000000000803f1d0c86c60000803f00000000"
    "00000000cb81b8c5000000000000803f000000000c365ac50000000000000000"
    "0000803f1d0c86c60000803f0000000000000000cb81b8c5000000000000803f"
    "000000000c365ac500000000000000000000803f1d0c86c610000000c6000000"
    "9a800d4300000000000000005e788d42000000009a800d4300000000c4907c41"
    "00000000000000009a800d4314ae4b420000803f0000803f9a99193f00000000"
    "8f8b2b4b000000000d000000398781435e788d42c4907c4114ae4b427792e73b"
    "883d5d3f6a5b723ff8f5013fac7eb8bd68495abdd063a2bc000000003308b23f"
    "e30d37beaec7c5b4159ebc3e48c90fbf0aa7e2beb2e274b5728a693f00000000"
    "cee82740543b40b48853373e00000000000000000b0020410000000001000000"
    "01000000a60000000000003f001c730615001800130000000472022000000000"
    "15002800000000000472022013000000000d7806157001001300000004d00018"
    "0000000000000000000000000000000015700800000000000472021800000000"
    "157008000000000004720218005c441c1500c400170000000472022000000000"
    "ffffffffc0f33201157004000100000004720218000000004010410315000000"
)


def c_hex(name: str, h: str) -> str:
    b = bytes.fromhex(h)
    words = [int.from_bytes(b[i:i + 4], "little") for i in range(0, len(b), 4)]
    return f"static const uint32_t {name}[{len(words)}] = {{" + ",".join(f"0x{w:08x}u" for w in words) + "};\n"


G1_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static int has(const uint32_t *w, uint32_t n, uint32_t off_b, uint8_t layout, uint8_t zmode, double fx) {
    cam_vp_t h[16]; int nh = cam_detect_vp(w, n, h, 16);
    for (int i = 0; i < nh; i++)
        if (h[i].off_dw * 4u == off_b && h[i].layout == layout && h[i].zmode == zmode && h[i].fx > fx - 0.01 && h[i].fx < fx + 0.01)
            return 1;
    return 0;
}
int main(void) {
    ASSERT(has(cb00207, 128, 0xf0, CAM_LAYOUT_ROW, CAM_Z_STD, 1.428));
    ASSERT(has(cb05571, 64, 0x0, CAM_LAYOUT_ROW, CAM_Z_INF_REV, 0.974));
    ASSERT(has(cb10249, 128, 0x40, CAM_LAYOUT_ROW, CAM_Z_STD, 2.778) && has(cb10249, 128, 0x80, CAM_LAYOUT_ROW, CAM_Z_STD, 2.778));
    ASSERT(has(cb13323, 128, 0x11c, CAM_LAYOUT_COL, CAM_Z_INF_REV, 1.5));
    printf("G1 real wave4 CBs: CUSA00207 +0xf0, CUSA05571 +0x0, CUSA10249 +0x40/+0x80, CUSA13323 +0x11c accepted\n");
    printf("DRIVER OK\n");
    return 0;
}
"""

G2_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, nb) (0xC0000000u | (((uint32_t)(nb) - 1u) << 16) | ((uint32_t)(op) << 8))
#define NGEO 120
static uint32_t tables[NGEO][128], vcb[NGEO][196], cmd[65536];
static int in_buf(const void *p, size_t len, const void *b, size_t bsz) {
    uintptr_t a = (uintptr_t)p, s = (uintptr_t)b;
    return a >= s && len <= bsz && a - s <= bsz - len;
}
static int host_rd(const void *p, size_t len, void *user) {
    (void)user;
    return in_buf(p, len, tables, sizeof(tables)) || in_buf(p, len, vcb, sizeof(vcb)) || in_buf(p, len, cmd, sizeof(cmd));
}
static uint64_t fake_us = 1000;
static uint64_t host_clk(void *user) { (void)user; return fake_us++; }
static void mk_vsharp(uint32_t w[4], uint64_t va, uint32_t bytes) {
    w[0] = (uint32_t)va; w[1] = ((uint32_t)(va >> 32) & 0xFFFFu) | (16u << 16); w[2] = bytes / 16u; w[3] = 0x20077facu;
}
static uint32_t *emit_db(uint32_t *p, uint64_t zva, uint32_t w, uint32_t h, uint32_t ah, int zwrite) {
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_Z_INFO;        *p++ = 3u | (2u << 20);
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_Z_READ_BASE;   *p++ = (uint32_t)(zva >> 8);
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_Z_WRITE_BASE;  *p++ = (uint32_t)(zva >> 8);
    *p++ = PKT3(0x69, 3); *p++ = CTX_DB_DEPTH_SIZE;    *p++ = ((w / 8u - 1u) & 0x7FFu) | (((ah / 8u) - 1u) << 11); *p++ = (w * ah) / 64u - 1u;
    *p++ = PKT3(0x69, 2); *p++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *p++ = w | (h << 16);
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_DEPTH_CONTROL; *p++ = zwrite ? 0x6u : 0x2u;
    return p;
}
static uint32_t *emit_sh_ptr(uint32_t *p, uint32_t sh_off, uint32_t slot, uint64_t ptr) {
    *p++ = PKT3(0x76, 3); *p++ = sh_off + slot; *p++ = (uint32_t)ptr; *p++ = (uint32_t)(ptr >> 32);
    return p;
}
static uint32_t *emit_sh_v4(uint32_t *p, uint32_t sh_off, uint32_t slot, const uint32_t v[4]) {
    *p++ = PKT3(0x76, 5); *p++ = sh_off + slot; *p++ = v[0]; *p++ = v[1]; *p++ = v[2]; *p++ = v[3];
    return p;
}
int main(void) {
    for (int i = 0; i < NGEO; i++) {
        memcpy(tables[i], cb00207, sizeof(cb00207));
        memset(vcb[i], 0, sizeof(vcb[i]));
        memcpy(vcb[i], cb05571, sizeof(cb05571));
    }
    uint64_t z_shadow = 0x1600000000ull, z_copy = 0x1700000000ull, z_geo = 0x1710000000ull;
    uint32_t *p = cmd;
    // 1) square shadow pass: 70 per-object V#s of distinct sizes (distinct bindings), 2 draws each
    p = emit_db(p, z_shadow, 1024, 1024, 1024, 1);
    for (int i = 0; i < 70; i++) {
        uint32_t v[4];
        mk_vsharp(v, 0x1810000000ull + (uint64_t)i * 0x10000u, 64u + 16u * (uint32_t)i);
        p = emit_sh_v4(p, SH_USER_DATA_VS_0, 6, v);
        for (int k = 0; k < 2; k++) { *p++ = PKT3(0x2D, 1); *p++ = 3u; }
    }
    // 2) display-size copy / lighting pass on its own depth (allocH 1080): 20 z-test draws, no geometry bindings
    p = emit_db(p, z_copy, 1920, 1080, 1080, 0);
    for (int i = 0; i < 20; i++) { *p++ = PKT3(0x2D, 1); *p++ = 3u; }
    // 3) geometry pass (allocH 1152): a fresh 512 B EUD table at VS ud 2 every draw, a fresh 784 B V# at VS ud 4 in 30 %
    p = emit_db(p, z_geo, 1920, 1080, 1152, 1);
    for (int i = 0; i < NGEO; i++) {
        p = emit_sh_ptr(p, SH_USER_DATA_VS_0, 2, (uint64_t)(uintptr_t)tables[i]);
        if (i % 10 < 3) {
            uint32_t v[4];
            mk_vsharp(v, (uint64_t)(uintptr_t)vcb[i], 784u);
            p = emit_sh_v4(p, SH_USER_DATA_VS_0, 4, v);
        } else {   // another shader layout: no matrix V# at ud 4 (user data persists, so clear it)
            static const uint32_t z4[4] = { 0, 0, 0, 0 };
            p = emit_sh_v4(p, SH_USER_DATA_VS_0, 4, z4);
        }
        *p++ = PKT3(0x2D, 1); *p++ = 3u;
    }
    uint32_t ndw = (uint32_t)(p - cmd);

    static pm4_frame_t f, fw;
    memset(&f, 0, sizeof(f));
    f.mode = PM4_FULL; f.readable = host_rd; f.clock = host_clk; f.budget_us = 1000000; f.max_dwords = 1u << 22; f.cam_on = 1;
    pm4_frame_begin(&f); pm4_call_begin(&f); pm4_walk_entry(&f, cmd, ndw, 0);
    pm4_rank(&f, 1920, 1080);
    ASSERT(f.cam_main_ok && f.cam_main_base == z_geo && f.cam_main_zdraws == NGEO);
    int ring_srt = -1, ring_v = -1;
    for (uint32_t i = 0; i < f.ncam_cb; i++) {
        const pm4_cam_cb_t *c = &f.cam_cb[i];
        if ((c->flags & PM4_CAMF_SRT) && c->stage == 0 && c->ud_slot == 2) ring_srt = (int)i;
        if ((c->flags & PM4_CAMF_VSHARP) && c->stage == 0 && c->ud_slot == 4 && c->bytes == 784u) ring_v = (int)i;
    }
    ASSERT(ring_srt == 0);   // the geometry ring table (100 %) ranks above the 30 % V# ring
    ASSERT((f.cam_cb[ring_srt].flags & (PM4_CAMF_MAINZ | PM4_CAMF_RING)) == (PM4_CAMF_MAINZ | PM4_CAMF_RING));
    ASSERT(f.cam_cb[ring_srt].zdraws == NGEO && f.cam_cb[ring_srt].score >= 40);
    ASSERT(ring_v >= 0 && f.cam_cb[ring_v].zdraws == 36u && (f.cam_cb[ring_v].flags & PM4_CAMF_RING) &&
           !(f.cam_cb[ring_v].flags & PM4_CAMF_MAINZ) && f.cam_cb[ring_v].score >= 40);

    // watch_only anchored to the geometry depth (gvcam: plan camz_*) resolves the first geometry table
    memset(&fw, 0, sizeof(fw));
    fw.readable = host_rd; fw.clock = host_clk; fw.mode = PM4_TRACK; fw.watch_only = 1; fw.budget_us = 100000; fw.max_dwords = 1u << 22;
    fw.trk_on = 1; fw.trk_desc = f.cam_main_desc; fw.trk_ordinal = f.cam_main_ord;
    fw.ncam_watch = 1;
    fw.cam_watch[0] = (pm4_cam_watch_t){ .stage = 0, .ud_slot = 2, .kind = 1, .tbl_dw = 0xFFFFu, .exp_bytes = f.cam_cb[ring_srt].bytes };
    pm4_frame_begin(&fw); pm4_call_begin(&fw); pm4_walk_entry(&fw, cmd, ndw, 0);
    ASSERT(fw.cam_watch[0].found == 1 && fw.cam_watch[0].resolved_base == (uint64_t)(uintptr_t)tables[0]);
    cam_vp_t h[16];
    int nh = cam_detect_vp((const uint32_t *)(uintptr_t)fw.cam_watch[0].resolved_base, fw.cam_watch[0].resolved_bytes / 4u, h, 16);
    ASSERT(nh >= 1 && h[0].off_dw * 4u == 0xf0u && h[0].layout == CAM_LAYOUT_ROW && h[0].zmode == CAM_Z_STD);
    printf("G2 pm4scan wave4 shape: geo z %u zdraws, VS ud2 ring SRT #0 (MAINZ %u/%u, score %d), VS ud4 784B ring %u/%u "
           "(score %d), watch -> table VP +0xf0\n", f.cam_main_zdraws, f.cam_cb[ring_srt].zdraws, f.cam_main_zdraws,
           f.cam_cb[ring_srt].score, f.cam_cb[ring_v].zdraws, f.cam_main_zdraws, f.cam_cb[ring_v].score);
    printf("DRIVER OK\n");
    return 0;
}
"""

INC = "#include <stdint.h>\n#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>\n"


def part_g1() -> None:
    drv = INC + '#include "camcb.c"\n'
    drv += c_hex("cb00207", HEX_CUSA00207) + c_hex("cb05571", HEX_CUSA05571)
    drv += c_hex("cb10249", HEX_CUSA10249) + c_hex("cb13323", HEX_CUSA13323)
    out = T.run_c("camfix_g1", drv + G1_MAIN)
    print([x for x in out.splitlines() if x.startswith("G1 ")][0])


def part_g2() -> None:
    drv = INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n#include "camcb.c"\n'
    drv += c_hex("cb00207", HEX_CUSA00207) + c_hex("cb05571", HEX_CUSA05571)
    out = T.run_c("camfix_g2", drv + G2_MAIN)
    print([x for x in out.splitlines() if x.startswith("G2 ")][0])


G4_MAIN = r"""
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, nb) (0xC0000000u | (((uint32_t)(nb) - 1u) << 16) | ((uint32_t)(op) << 8))
static uint32_t cmd[64];
static int host_rd(const void *p, size_t len, void *user) {
    (void)user; uintptr_t a = (uintptr_t)p, s = (uintptr_t)cmd;
    return a >= s && len <= sizeof(cmd) && a - s <= sizeof(cmd) - len;
}
static uint64_t fake_us = 1000;
static uint64_t host_clk(void *user) { (void)user; return fake_us++; }
static int walk(int trk_on, pm4_desc_t d, uint32_t ord, uint32_t ndw) {
    static pm4_frame_t fw;
    memset(&fw, 0, sizeof(fw));
    fw.readable = host_rd; fw.clock = host_clk; fw.mode = PM4_TRACK; fw.watch_only = 1; fw.budget_us = 100000;
    fw.max_dwords = 1u << 20; fw.trk_on = trk_on; fw.trk_desc = d; fw.trk_ordinal = ord;
    pm4_frame_begin(&fw); pm4_call_begin(&fw); pm4_walk_entry(&fw, cmd, ndw, 0);
    return fw.abort;
}
int main(void) {
    pm4_desc_t gvz = { 1, 3, 7, 2048, 1080, 0 }, geo = { 1, 3, 7, 2048, 1152, 0 }, none = { 0, 0, 0, 0, 0, 0 }, td;
    uint32_t tord = 9; int trk = -1;
    // (1) anchor choice
    gvcam_trk_pick(1, &gvz, 0, 1, &geo, 2, &trk, &td, &tord);
    ASSERT(trk == 1 && td.alloc_h == 1152 && tord == 2);                 // gv depth + geometry depth -> geometry
    gvcam_trk_pick(1, &gvz, 1, 0, &geo, 2, &trk, &td, &tord);
    ASSERT(trk == 1 && td.alloc_h == 1080 && tord == 1);                 // no geometry anchor -> gv depth (old)
    gvcam_trk_pick(0, &none, 0, 1, &geo, 2, &trk, &td, &tord);
    ASSERT(trk == 0 && td.alloc_h == 0 && tord == 0);                    // no gv depth -> trk_on 0 as before CAMFIX
    // a malformed packet (type 1): trk_on 0 walks through it, the forced trk_on 1 of 3dd4078 aborted the watch walk
    uint32_t n = 0;
    cmd[n++] = 0x40000000u;                                              // type-1 header (does not exist on GCN)
    cmd[n++] = PKT3(0x10, 1); cmd[n++] = 0;                              // NOP after it
    ASSERT(walk(trk, td, tord, n) == PM4_OK);
    ASSERT(walk(1, geo, 2, n) == PM4_ABORT_BADPKT);
    // (2) anchor ageing: refresh on a scan with a geometry depth, expire after 3 scans in a row without it
    uint32_t miss = 0; int ok = 0;
    ok = gvcam_camz_age(ok, 0, &miss); ASSERT(ok == 0 && miss == 0);       // never anchored: stays off
    ok = gvcam_camz_age(ok, 1, &miss); ASSERT(ok == 1 && miss == 0);
    ok = gvcam_camz_age(ok, 0, &miss); ASSERT(ok == 1 && miss == 1);
    ok = gvcam_camz_age(ok, 1, &miss); ASSERT(ok == 1 && miss == 0);       // refreshed: the miss count restarts
    ok = gvcam_camz_age(ok, 0, &miss); ok = gvcam_camz_age(ok, 0, &miss); ASSERT(ok == 1 && miss == 2);
    ok = gvcam_camz_age(ok, 0, &miss); ASSERT(ok == 0 && miss == 0);       // 3rd scan without: expired
    ok = gvcam_camz_age(ok, 0, &miss); ASSERT(ok == 0 && miss == 0);
    ok = gvcam_camz_age(ok, 1, &miss); ASSERT(ok == 1);                    // re-anchors when the depth is back
    printf("G4 review fixes: no gv depth -> trk_on 0, walks through bad packet (forced anchor aborted); anchor expires after 3 scans: OK\n");
    printf("DRIVER OK\n");
    return 0;
}
"""


def part_g4() -> None:
    s = (SRC / "gvcam.h").read_text(encoding="utf-8")
    helpers = "#define GVCAM_CAMZ_EXPIRE 3u\n" + T.cut_fn(s, "static void gvcam_trk_pick(") + T.cut_fn(s, "static int gvcam_camz_age(")
    drv = INC + '#include "pm4scan.h"\n#include "pm4scan.c"\n' + helpers
    out = T.run_c("camfix_g4", drv + G4_MAIN)
    print([x for x in out.splitlines() if x.startswith("G4 ")][0])


def part_g3() -> None:
    s = (SRC / "gvcam.h").read_text(encoding="utf-8")
    assert "#define GVCAM_STATE_US 10000000u" in s and '"GVCAM state%s: %s' in s, "periodic GVCAM state line missing"
    assert "gvcam_state_line(now, 1)" in s and "gvcam_state_line(now, 0)" in s
    assert "gvcam_trk_pick(zs.ok, &zs.zd, zs.zord, pl.camz_ok, &pl.camz_desc" in s, "watch not anchored via gvcam_trk_pick"
    assert "GCAM.camz_ok = gvcam_camz_age(GCAM.camz_ok, f->cam_main_ok, &GCAM.camz_miss);" in s, "anchor not aged per scan"
    s.encode("ascii")
    print("G3 gvcam: 'GVCAM state' every 10 s + final line, watch anchored to the geometry depth: OK")


def main() -> None:
    part_g1()
    part_g2()
    part_g3()
    part_g4()
    print("test_camfix: OK")


if __name__ == "__main__":
    main()
