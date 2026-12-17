#!/usr/bin/env python3
"""Stage 1 cam_cb host test suite (CAMDESIGN_CARBON.md).

A. Real hardware CB / SRT snapshots from wave3 (CUSA00207 row-major standard-Z with intra-CB Curr/Prev pair at
   +0x1c0/+0x180 and CamRel+World pair at +0x60/+0xa0; CUSA13323 col-major infinite reversed-Z CamRel at +0x11c with
   world camera position): ViewProj detection, pair resolution, and static 3D point-cloud reprojection (< 0.5 px).
B. Synthetic static scenes across {std-Z, rev-Z, inf-rev-Z} x {row-major, col-major} with world offset C_world != 0,
   subpixel TAA jitter, and camera pan + rotation (< 0.5 px); intra-CB pair order resolution; camera cut / FOV jump /
   mismatch rejection (CAM_HOM_CUT); cam_eval_grid + cam_trust_step (30/30 trust, neutral static, 15-bad reset);
   gvcache 'cam ...' line round-trip.
C. V# constant-buffer filter (bit-29 MTYPE 0x20077fac accepted; ADD_TID_ENABLE bit-23 and > 4096 B rejected) and zero
   false positives on orthographic UI, pure 3x3 rotation, identity, zeros, constant 1000.0 (CUSA05571), NaN/Inf, random
   floats, and raw PM4 packets.
D. pm4scan camera CB discovery: cam_on=0 does 0 work; cam_on=1 ranks main-DB >=50% z-draw camera CB (via shared EUD
   table, with w[3]=0x20077fac) above 200 shadow-DB draws and 60 per-object 1-draw CBs, tags CS TAA (PM4_CAMF_CSTAA)
   and 2-dword SRT (PM4_CAMF_SRT), merges across resume pieces, and resolves ring-buffered VAs in watch_only mode.
E. Stage-1 runtime glue (gvcam.h + gvpairs.h + vnotify.c + gv.c gvcache): flag absent/off = 0 work, 0 memory, 0 PM4,
   0 logs; 'active' clamped to shadow (displayed image untouched); race-free GPU DMA_DATA (PKT3 0x50) into FlexibleMemory
   (0 DirectMemory); watch_only ring-VA tracking; both gvpairs KEEP and 80x45 standalone probes -> 30/30 confirmation ->
   VN_CAM ('VCFG: camera found') -> gvcache 'cam ...' persistence and next-session seeding -> 15-bad reset.
F. Static checks: canvas / shader / netpool files untouched vs base 6884a8c, 7-bit ASCII, and 0 libm undefined symbols.
"""
import importlib.util
import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "cam_cb"))).resolve()
BASE = "6884a8c"

# Real hardware 128-dword (512 B) TABLE chunks captured in wave3 on PS4:
# CUSA00207 rec 273 (08c8d62430): Prev ViewProj at +0x180 (yaw -30.348) + Curr ViewProj at +0x1c0 (yaw -20.484)
HEX_CUSA00207_273 = (
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000042000000420000000000000000"
    "010000000000000000000000000000000000803f000000000000000000000000"
    "1038365b09002c0083430000acf306201c38365b09002c0083430000ac4f0520"
    "2838365b09002c0083430000ac4f05202c38365b09002c0083430000ac0f0520"
    "3438365b09002c0083430000ac5f0620401ed6c8088010001a000000ac7f0700"
    "e0df1ed108801000fc000000ac7f0700a0b01ed108801000fc000000ac7f0700"
    "d020d6c80880100019000000ac7f0700e01fd6c8088010000b000000ac7f0700"
    "95bc9d3f0000000087b3383fddb912c399df213d75652240d03d8abda272b1c2"
    "c94801bfc868fc3cf3d15c3f261b64c33c4801bfb467fc3c01d15c3f5c0d64c3"
    "9339ab3f5ec8b6b051dcff3ee3d2b0c29f3dca3c27692240835787bd2ffcb2c2"
    "f41bb3be0aa6e33c54b96f3f722971c3301bb3be11a5e33c4eb86f3f991b71c3"
)
# CUSA00207 rec 394 (08c51435a0): CamRelViewProj at +0x60 and full ViewProj at +0xa0
HEX_CUSA00207_394 = (
    "0000004000000041000070410000000000bf6dbfe30ab73cd386bdbe3285cfc1"
    "00000000f0887f3fe1ca763d2646274222dfbd3ef231653d6c506dbf846f7d43"
    "0000000000000000000000000000803f0000000000000000000000000000803f"
    "dbbfa9bf000000003b91073f000000001957683da32d22401e76113e00000000"
    "9f87bdbeeccb763d6d516dbf00144dbdd086bdbedeca763d69506dbf00000000"
    "dbbfa9bf000000003b91073f319c28c31957683da32d22401e76113ece7f0cc3"
    "9f87bdbeeccb763d6d516dbfcac45e43d086bdbedeca763d69506dbfa7d05e43"
    "3285cfc126462742846f7d4308000000d386bd3ee1ca76bd6c506d3f08000000"
    "0000803f0000000030528ca908000000e31979bf9c900d3da67469be6fbef841"
    "90620c3f9c900d3d55e455bf6c876043333620bede1968bf939bc8beb7270543"
    "3f45ebbd4368733fc44b93bece59f14124550b425152183fe667123fa2ecd23e"
    "8c00803f000052b700007a450000000000008040000080bf0000000000000000"
    "9a99d93f3333333f000000000000803f898888b9d6b9f2b90000000000000000"
    "89888839d6b9f2b90000000000000000898888b9d6b9f2390000000000000000"
    "89888839d6b9f2390000000000000000e01c3b190ff34f63f48193a908000000"
    "20989ab508000000b053d2b208000000307d92a908000000806fd0b208000000"
)
# CUSA13323 rec 169 (150340e230): col-major infinite reversed-Z CamRelViewProj at +0x11c with world pos
HEX_CUSA13323_169 = (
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
    "ffffffffc0f33201157004000100000004720218c07008004010410315000000"
)


def find_toolchain():
    cfg_p = ROOT / "config.json"
    if sys.platform == "win32" and cfg_p.exists():
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        llvm = pathlib.Path(cfg["llvm_bin"])
        return ("win_lli", str(llvm / "clang.exe"), str(llvm / "lli.exe"))
    cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if cc:
        return ("native_cc", cc, None)
    raise RuntimeError("no C compiler found")


def run_c(name: str, body: str, opt: str = "-O1", extra: tuple = ()) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / f"{name}.c"
    src.write_text(body.replace("@OUT@", OUT.as_posix()), encoding="utf-8")
    mode, cc, lli = find_toolchain()
    if mode == "win_lli":
        bc = OUT / f"{name}.bc"
        subprocess.run([cc, "--target=x86_64-pc-windows-msvc", opt, "-fno-builtin", "-w", *extra,
                        "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)],
                       check=True, timeout=25)
        r = subprocess.run([lli, "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True, timeout=25)
    else:
        exe = OUT / f"{name}.bin"
        subprocess.run([cc, opt, "-fno-builtin", "-w", *extra, "-I", str(SRC), str(src), "-o", str(exe)],
                       check=True, timeout=25)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=25)
    if r.returncode != 0 or "DRIVER OK" not in r.stdout:
        raise AssertionError(f"{name} failed (rc={r.returncode}):\n{r.stdout[-3000:]}\n{r.stderr[-2000:]}")
    return r.stdout


def cut_fn(src: str, head: str) -> str:
    i = src.index(head)
    j = src.index("{", i)
    d = 0
    for k in range(j, len(src)):
        d += (src[k] == "{") - (src[k] == "}")
        if d == 0:
            return src[i:k + 1] + "\n"
    raise RuntimeError(f"cut_fn: {head}")


def build_vp_matrix(yaw_deg: float, pitch_deg: float, roll_deg: float, c_world, hfov_deg: float,
                    aspect: float, zmode: int, near: float, far: float, jit_px=(0.0, 0.0), disp=(1920, 1080)):
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    roll = math.radians(roll_deg)
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    fwd = np.array([sy * cp, sp, cy * cp], dtype=np.float64)
    r0 = np.array([cy, 0.0, -sy], dtype=np.float64)
    u0 = np.cross(fwd, r0)
    u0 /= np.linalg.norm(u0)
    right = cr * r0 + sr * u0
    up = -sr * r0 + cr * u0
    V = np.eye(4, dtype=np.float64)
    V[0, :3], V[1, :3], V[2, :3] = right, up, fwd
    cw = np.asarray(c_world, dtype=np.float64)
    V[0, 3], V[1, 3], V[2, 3] = -(right @ cw), -(up @ cw), -(fwd @ cw)

    fx = 1.0 / math.tan(math.radians(hfov_deg) * 0.5)
    fy = fx * aspect
    if zmode == 0:      # standard-Z [0, 1]
        za = far / (far - near)
        zb = -near * far / (far - near)
    elif zmode == 1:    # finite reversed-Z [1, 0]
        za = -near / (far - near)
        zb = near * far / (far - near)
    else:               # infinite reversed-Z [1, 0]
        za = 0.0
        zb = near
    jx = 2.0 * jit_px[0] / disp[0]
    jy = -2.0 * jit_px[1] / disp[1]
    P = np.array([
        [fx,  0.0, jx, 0.0],
        [0.0, fy,  jy, 0.0],
        [0.0, 0.0, za, zb],
        [0.0, 0.0, 1.0, 0.0],
    ], dtype=np.float64)
    return P @ V


def project_pts(M: np.ndarray, pts_w: np.ndarray, disp=(1920, 1080)):
    ones = np.ones((len(pts_w), 1), dtype=np.float64)
    X = np.hstack([pts_w, ones])
    C = X @ M.T
    w = C[:, 3]
    nx, ny, nz = C[:, 0] / w, C[:, 1] / w, C[:, 2] / w
    px = (nx * 0.5 + 0.5) * disp[0]
    py = (0.5 - ny * 0.5) * disp[1]
    return px, py, nz, w


def pack_mat(M: np.ndarray, layout: str) -> bytes:
    m32 = M.astype(np.float32)
    if layout == "col":
        m32 = m32.T
    return np.ascontiguousarray(m32).tobytes()


# ------------------------------------------------------------------------------
# Part A: Real wave3 hardware matrices (CUSA00207 & CUSA13323)
# ------------------------------------------------------------------------------
def part_a() -> None:
    b273 = bytes.fromhex(HEX_CUSA00207_273)
    b394 = bytes.fromhex(HEX_CUSA00207_394)
    b169 = bytes.fromhex(HEX_CUSA13323_169)

    w3_candidates = [
        pathlib.Path(os.environ.get("VCFG_WAVE3_DIR", "")),
        ROOT / "np11" / "speed" / "wave3",
        pathlib.Path("/home/melnikoff/vcfg-pipeline/runtime/research/np11/speed/wave3"),
    ]
    w3_verified = False
    for d in w3_candidates:
        if d.name and (d / "profile-CUSA00207-01.09.bin").exists() and (d / "profile-CUSA13323-02.19.bin").exists():
            spec = importlib.util.spec_from_file_location("profile_read", ROOT / "tools" / "profile_read.py")
            pr_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(pr_mod)
            p207 = pr_mod.parse(d / "profile-CUSA00207-01.09.bin")
            c273 = next(c for c in p207["chunks"] if c.get("rec") == 273)
            c394 = next(c for c in p207["chunks"] if c.get("rec") == 394)
            p133 = pr_mod.parse(d / "profile-CUSA13323-02.19.bin")
            c169 = next(c for c in p133["chunks"] if c.get("rec") == 169)
            assert c273["data"] == b273 and c394["data"] == b394 and c169["data"] == b169
            w3_verified = True
            break

    # Build 60 static 3D world points inside CUSA00207 rec 273 Curr frustum (vectorized, 0 while loops)
    w273 = np.frombuffer(b273, np.float32).astype(np.float64)
    M_prev_207 = w273[96:112].reshape(4, 4)
    M_curr_207 = w273[112:128].reshape(4, 4)
    inv_curr_207 = np.linalg.inv(M_curr_207)

    rng = np.random.default_rng(207)
    za207 = float(M_curr_207[2, :3] @ M_curr_207[3, :3])
    zb207 = float(M_curr_207[2, 3] - za207 * M_curr_207[3, 3])
    zhw207 = za207 + zb207 / rng.uniform(3.0, 120.0, 60)
    ndc207 = np.column_stack([rng.uniform(-0.6, 0.6, 60), rng.uniform(-0.6, 0.6, 60), zhw207, np.ones(60)])
    xh207 = ndc207 @ inv_curr_207.T
    xw207 = xh207[:, :3] / xh207[:, 3:4]
    px0, py0, _, wp0 = project_pts(M_prev_207, xw207)
    px1, py1, zh1, wp1 = project_pts(M_curr_207, xw207)
    assert (wp0 > 1.0).all() and (wp1 > 1.0).all()
    pts207 = list(zip(px1.tolist(), py1.tolist(), zh1.tolist(), (px0 - px1).tolist(), (py0 - py1).tolist()))

    # CUSA13323 rec 169: col-major infinite rev-Z CamRelViewProj at +0x11c (dw 71..86)
    w169 = np.frombuffer(b169, np.float32).astype(np.float64)
    M_curr_133 = w169[71:87].reshape(4, 4).T  # mathematical row-major
    ang = math.radians(-3.5)
    R_y = np.array([[math.cos(ang), 0.0, math.sin(ang), 0.0],
                    [0.0, 1.0, 0.0, 0.0],
                    [-math.sin(ang), 0.0, math.cos(ang), 0.0],
                    [0.0, 0.0, 0.0, 1.0]], dtype=np.float64)
    M_prev_133 = M_curr_133 @ R_y
    b169_prev = bytearray(b169)
    b169_prev[71 * 4:87 * 4] = pack_mat(M_prev_133, "col")

    inv_curr_133 = np.linalg.inv(M_curr_133)
    zhw133 = 10.0 / rng.uniform(25.0, 2000.0, 60)
    ndc133 = np.column_stack([rng.uniform(-0.6, 0.6, 60), rng.uniform(-0.6, 0.6, 60), zhw133, np.ones(60)])
    xh133 = ndc133 @ inv_curr_133.T
    xw133 = xh133[:, :3] / xh133[:, 3:4]
    px0, py0, _, wp0 = project_pts(M_prev_133, xw133)
    px1, py1, zh1, wp1 = project_pts(M_curr_133, xw133)
    assert (wp0 > 1.0).all() and (wp1 > 1.0).all()
    pts133 = list(zip(px1.tolist(), py1.tolist(), zh1.tolist(), (px0 - px1).tolist(), (py0 - py1).tolist()))

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "a_273.bin").write_bytes(b273)
    (OUT / "a_394.bin").write_bytes(b394)
    (OUT / "a_169_prev.bin").write_bytes(bytes(b169_prev))
    (OUT / "a_169_curr.bin").write_bytes(b169)
    (OUT / "a_pts207.bin").write_bytes(b"".join(struct.pack("<5d", *p) for p in pts207))
    (OUT / "a_pts133.bin").write_bytes(b"".join(struct.pack("<5d", *p) for p in pts133))

    drv = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "camcb.h"
#include "camcb.c"
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static double chypot(double dx, double dy) { return cam_sqrt(dx * dx + dy * dy); }
static void rdf(const char *nm, void *dst, size_t n) {
    char p[512]; snprintf(p, sizeof(p), "@OUT@/%s", nm);
    FILE *f = fopen(p, "rb"); ASSERT(f != NULL);
    ASSERT(fread(dst, 1, n, f) == n); fclose(f);
}
int main(void) {
    uint32_t w273[128], w394[128], w169_0[128], w169_1[128];
    double pts207[60 * 5], pts133[60 * 5];
    rdf("a_273.bin", w273, sizeof(w273));
    rdf("a_394.bin", w394, sizeof(w394));
    rdf("a_169_prev.bin", w169_0, sizeof(w169_0));
    rdf("a_169_curr.bin", w169_1, sizeof(w169_1));
    rdf("a_pts207.bin", pts207, sizeof(pts207));
    rdf("a_pts133.bin", pts133, sizeof(pts133));

    cam_vp_t hits[CAM_MAX_HITS];
    int n273 = cam_detect_vp(w273, 128, hits, CAM_MAX_HITS);
    ASSERT(n273 == 2);
    ASSERT(hits[0].off_dw == 96 && hits[1].off_dw == 112);
    ASSERT(hits[0].prev_dw == 112 && hits[1].prev_dw == 96);
    ASSERT(hits[1].layout == CAM_LAYOUT_ROW && hits[1].zmode == CAM_Z_STD && !hits[1].cam_rel);
    ASSERT(cam_fabs(hits[1].yaw_deg - (-20.484)) < 0.02 && cam_fabs(hits[0].yaw_deg - (-30.348)) < 0.02);
    ASSERT(cam_fabs(hits[1].aspect - 16.0 / 9.0) < 0.005);

    cam_hom_t h207;
    ASSERT(cam_homography(&hits[0], &hits[1], &h207) == CAM_HOM_OK);
    ASSERT(cam_fabs(h207.ang_deg - 9.86) < 0.15);
    double max_e207 = 0.0;
    for (int i = 0; i < 60; i++) {
        float vx = 0, vy = 0;
        ASSERT(cam_reproj_px(&h207, pts207[5*i+0], pts207[5*i+1], pts207[5*i+2], 1920, 1080, &vx, &vy));
        double e = chypot((double)vx - pts207[5*i+3], (double)vy - pts207[5*i+4]);
        if (e > max_e207) max_e207 = e;
    }
    ASSERT(max_e207 < 0.5);

    int n394 = cam_detect_vp(w394, 128, hits, CAM_MAX_HITS);
    ASSERT(n394 == 2);
    ASSERT(hits[0].off_dw == 24 && hits[0].cam_rel == 1);
    ASSERT(hits[1].off_dw == 40 && hits[1].cam_rel == 0);

    cam_vp_t vp133_0, vp133_1;
    int n169 = cam_detect_vp(w169_1, 128, hits, CAM_MAX_HITS);
    ASSERT(n169 == 1);
    ASSERT(hits[0].off_dw == 71 && hits[0].layout == CAM_LAYOUT_COL && hits[0].zmode == CAM_Z_INF_REV);
    ASSERT(hits[0].cam_rel == 1 && hits[0].has_cpos == 1 && cam_fabs(hits[0].zb - 10.0) < 1e-4);
    ASSERT(cam_extract_vp_at(w169_0, 128, 71, CAM_LAYOUT_COL, &vp133_0));
    ASSERT(cam_extract_vp_at(w169_1, 128, 71, CAM_LAYOUT_COL, &vp133_1));
    cam_hom_t h133;
    ASSERT(cam_homography(&vp133_0, &vp133_1, &h133) == CAM_HOM_OK);
    double max_e133 = 0.0;
    for (int i = 0; i < 60; i++) {
        float vx = 0, vy = 0;
        ASSERT(cam_reproj_px(&h133, pts133[5*i+0], pts133[5*i+1], pts133[5*i+2], 1920, 1080, &vx, &vy));
        double e = chypot((double)vx - pts133[5*i+3], (double)vy - pts133[5*i+4]);
        if (e > max_e133) max_e133 = e;
    }
    ASSERT(max_e133 < 0.5);
    printf("A real wave3: CUSA00207 max_err=%.5f px (rot=%.2f deg), CUSA13323 max_err=%.5f px (rot=%.2f deg)\n",
           max_e207, h207.ang_deg, max_e133, h133.ang_deg);
    printf("DRIVER OK\n");
    return 0;
}
"""
    out = run_c("part_a", drv)
    ln = [x for x in out.splitlines() if x.startswith("A ")][0]
    print(f"{ln} [wave3 file bit-exact={w3_verified}]")


# ------------------------------------------------------------------------------
# Part B: Synthetic modes (std/rev/inf x row/col x jitter + C_world != 0), cuts, eval_grid, trust, gvcache format
# ------------------------------------------------------------------------------
def part_b() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(42)
    c0 = np.array([125.0, 18.5, -340.0], dtype=np.float64)
    c1 = np.array([125.8, 18.3, -338.9], dtype=np.float64)

    # Static 3D points in camera frustum around c1 looking along yaw=25, pitch=-6 (vectorized, 0 while loops)
    M_ref0 = build_vp_matrix(21.0, -4.7, 0.5, c0, 72.0, 16.0 / 9.0, 0, 0.2, 500.0, (0.0, 0.0))
    M_ref1 = build_vp_matrix(25.2, -6.0, 0.5, c1, 72.0, 16.0 / 9.0, 0, 0.2, 500.0, (0.0, 0.0))
    inv_ref1 = np.linalg.inv(M_ref1)
    za_b, zb_b = 500.0 / 499.8, -100.0 / 499.8
    zhw_b = za_b + zb_b / rng.uniform(2.5, 250.0, 80)
    ndc_b = np.column_stack([rng.uniform(-0.65, 0.65, 80), rng.uniform(-0.65, 0.65, 80), zhw_b, np.ones(80)])
    xh_b = ndc_b @ inv_ref1.T
    pts_w = xh_b[:, :3] / xh_b[:, 3:4]
    px0_gt, py0_gt, _, _ = project_pts(M_ref0, pts_w)
    px1_gt, py1_gt, _, _ = project_pts(M_ref1, pts_w)

    blob = bytearray()
    for zmode in (0, 1, 2):
        for li, layout in enumerate(("row", "col")):
            M0_j = build_vp_matrix(21.0, -4.7, 0.5, c0, 72.0, 16.0 / 9.0, zmode, 0.2, 500.0, (0.375, -0.25))
            M1_j = build_vp_matrix(25.2, -6.0, 0.5, c1, 72.0, 16.0 / 9.0, zmode, 0.2, 500.0, (-0.25, 0.375))
            _, _, zhw1, _ = project_pts(
                build_vp_matrix(25.2, -6.0, 0.5, c1, 72.0, 16.0 / 9.0, zmode, 0.2, 500.0, (0.0, 0.0)), pts_w
            )
            blob += struct.pack("<BB", li, zmode)
            blob += pack_mat(M0_j, layout) + pack_mat(M1_j, layout)
            for k in range(80):
                blob += struct.pack("<5d", px1_gt[k], py1_gt[k], zhw1[k],
                                    px0_gt[k] - px1_gt[k], py0_gt[k] - py1_gt[k])

    # Cut / FOV-jump matrices
    M_cut = build_vp_matrix(75.0, -6.0, 0.5, c1, 72.0, 16.0 / 9.0, 0, 0.2, 500.0, (0.0, 0.0))  # 54 deg jump
    M_fov = build_vp_matrix(25.2, -6.0, 0.5, c1, 92.0, 16.0 / 9.0, 0, 0.2, 500.0, (0.0, 0.0))  # FOV jump
    blob += pack_mat(M_ref0, "row") + pack_mat(M_ref1, "row") + pack_mat(M_cut, "row") + pack_mat(M_fov, "row")
    (OUT / "b_cases.bin").write_bytes(bytes(blob))

    drv = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "camcb.h"
#include "camcb.c"
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static double cwave(double x) {
    double u = x * 0.15915494309189535;
    u -= (double)(int64_t)u;
    if (u < 0.0) u += 1.0;
    double s = u < 0.5 ? (4.0 * u - 1.0) : (3.0 - 4.0 * u);
    return s * (1.5 - 0.5 * s * s);
}
static float tex_fn(double x, double y) {
    double v = 128.0 + 38.0 * cwave(x * 0.029 + y * 0.019) + 29.0 * cwave(x * 0.013 - y * 0.041 + 1.2)
             + 22.0 * cwave(x * 0.057 + y * 0.031 + 2.4);
    return (float)(v < 0.0 ? 0.0 : v > 255.0 ? 255.0 : v);
}
int main(void) {
    FILE *f = fopen("@OUT@/b_cases.bin", "rb"); ASSERT(f != NULL);
    double worst = 0.0;
    for (int c = 0; c < 6; c++) {
        uint8_t hdr[2];
        uint32_t m0[16], m1[16];
        double pts[80 * 5];
        ASSERT(fread(hdr, 1, 2, f) == 2);
        ASSERT(fread(m0, 4, 16, f) == 16 && fread(m1, 4, 16, f) == 16);
        ASSERT(fread(pts, 8, 80 * 5, f) == 80 * 5);

        // Place m0 and m1 inside a 64-dword CB to test both pair orderings
        uint32_t cb_t0[64] = {0}, cb_t1[64] = {0};
        memcpy(cb_t0 + 8, m0, 64);                   // at T-1: Curr=m0 at +8
        memcpy(cb_t1 + 8, m1, 64);                   // at T:   Curr=m1 at +8, Prev=m0 at +24
        memcpy(cb_t1 + 24, m0, 64);
        cam_vp_t hits[CAM_MAX_HITS];
        int nh = cam_detect_vp(cb_t1, 64, hits, CAM_MAX_HITS);
        ASSERT(nh == 2);
        ASSERT(hits[0].layout == hdr[0] && hits[0].zmode == hdr[1]);
        uint32_t cdw = 0; int32_t pdw = -1;
        ASSERT(cam_resolve_pair_order(cb_t0, 64, cb_t1, 64, 8, hdr[0], &cdw, &pdw));
        ASSERT(cdw == 8 && pdw == 24);

        // Reverse order in CB: Prev at +8, Curr at +24
        memset(cb_t0, 0, sizeof(cb_t0)); memset(cb_t1, 0, sizeof(cb_t1));
        memcpy(cb_t0 + 24, m0, 64);
        memcpy(cb_t1 + 8, m0, 64);
        memcpy(cb_t1 + 24, m1, 64);
        ASSERT(cam_resolve_pair_order(cb_t0, 64, cb_t1, 64, 8, hdr[0], &cdw, &pdw));
        ASSERT(cdw == 24 && pdw == 8);

        cam_vp_t vp0, vp1;
        ASSERT(cam_extract_vp_at(m0, 16, 0, hdr[0], &vp0));
        ASSERT(cam_extract_vp_at(m1, 16, 0, hdr[0], &vp1));
        cam_hom_t hom;
        ASSERT(cam_homography(&vp0, &vp1, &hom) == CAM_HOM_OK);
        for (int i = 0; i < 80; i++) {
            float vx = 0, vy = 0;
            ASSERT(cam_reproj_px(&hom, pts[5*i+0], pts[5*i+1], pts[5*i+2], 1920, 1080, &vx, &vy));
            double dx = (double)vx - pts[5*i+3], dy = (double)vy - pts[5*i+4];
            double e = cam_sqrt(dx * dx + dy * dy);
            if (e > worst) worst = e;
        }
    }
    ASSERT(worst < 0.5);

    // Cut, FOV jump, mode mismatch, singular matrix
    uint32_t mr0[16], mr1[16], mcut[16], mfov[16], mzero[16] = {0};
    ASSERT(fread(mr0, 4, 16, f) == 16 && fread(mr1, 4, 16, f) == 16);
    ASSERT(fread(mcut, 4, 16, f) == 16 && fread(mfov, 4, 16, f) == 16);
    fclose(f);
    cam_vp_t v0, v1, vcut, vfov, vbad;
    ASSERT(cam_extract_vp_at(mr0, 16, 0, CAM_LAYOUT_ROW, &v0));
    ASSERT(cam_extract_vp_at(mr1, 16, 0, CAM_LAYOUT_ROW, &v1));
    ASSERT(cam_extract_vp_at(mcut, 16, 0, CAM_LAYOUT_ROW, &vcut));
    ASSERT(cam_extract_vp_at(mfov, 16, 0, CAM_LAYOUT_ROW, &vfov));
    cam_hom_t hc;
    ASSERT(cam_homography(&v0, &vcut, &hc) == CAM_HOM_CUT);
    ASSERT(cam_homography(&v0, &vfov, &hc) == CAM_HOM_CUT);
    vbad = v1; vbad.zmode = CAM_Z_INF_REV;
    ASSERT(cam_homography(&v0, &vbad, &hc) == CAM_HOM_CUT);
    vbad = v1; memset(vbad.m_unjit + 8, 0, 4 * sizeof(double));
    ASSERT(cam_homography(&v0, &vbad, &hc) == CAM_HOM_BAD);
    (void)mzero;

    // Sparse-grid photometric evaluation + trust state machine (0 -> 30/30, static neutral, 15-bad reset)
    cam_hom_t hgood;
    ASSERT(cam_homography(&v0, &v1, &hgood) == CAM_HOM_OK);
    enum { GW = 80, GH = 45 };
    static float y0[GW * GH], y1[GW * GH], y_bad[GW * GH], z2[GW * GH * 2];
    for (int cy = 0; cy < GH; cy++) {
        for (int cx = 0; cx < GW; cx++) {
            double px = (cx + 0.5) * (1920.0 / GW), py = (cy + 0.5) * (1080.0 / GH);
            double zhw = 0.96 + 0.0004 * cx;   // varied standard-Z depth
            float vx = 0, vy = 0;
            ASSERT(cam_reproj_px(&hgood, px, py, zhw, 1920, 1080, &vx, &vy));
            y0[cy * GW + cx] = tex_fn(px, py);
            y1[cy * GW + cx] = tex_fn(px + vx, py + vy);
            y_bad[cy * GW + cx] = tex_fn(px + 6.0, py + 2.0);
            z2[(cy * GW + cx) * 2 + 0] = (float)zhw;
            z2[(cy * GW + cx) * 2 + 1] = 0.9999f;
        }
    }
    cam_eval_t ev_ok, ev_stat, ev_bad;
    cam_eval_grid(&hgood, y0, y1, z2, 2, 0, GW, GH, 1920, 1080, NULL, NULL, &ev_ok);
    ASSERT(ev_ok.informative == 1 && ev_ok.sv_s0 < 0.35f && ev_ok.match_frac > 0.75f);

    cam_hom_t hstat;
    ASSERT(cam_homography(&v0, &v0, &hstat) == CAM_HOM_OK);
    cam_eval_grid(&hstat, y0, y0, z2, 2, 0, GW, GH, 1920, 1080, NULL, NULL, &ev_stat);
    ASSERT(ev_stat.informative == 0);

    cam_eval_grid(&hgood, y0, y_bad, z2, 2, 0, GW, GH, 1920, 1080, NULL, NULL, &ev_bad);
    ASSERT(ev_bad.informative == 1 && ev_bad.sv_s0 > 0.9f);

    cam_trust_t tr; memset(&tr, 0, sizeof(tr));
    for (int i = 0; i < 29; i++) ASSERT(cam_trust_step(&tr, &ev_ok) == 1 && !tr.trusted);
    ASSERT(cam_trust_step(&tr, &ev_stat) == 0 && tr.good == 29 && !tr.trusted);
    ASSERT(cam_trust_step(&tr, &ev_ok) == 1 && tr.trusted == 1 && tr.good == 30);
    for (int i = 0; i < 14; i++) ASSERT(cam_trust_step(&tr, &ev_bad) == -1 && tr.trusted == 1);
    ASSERT(cam_trust_step(&tr, &ev_bad) == -2 && tr.trusted == 0 && tr.good == 0);

    // gvcache 'cam ...' line round-trip
    cam_cache_ent_t ce = { 1, 0x08c8d62430ull, 512, CAM_STAGE_VS, 2, 8, CAM_KIND_VSHARP,
                           CAM_LAYOUT_ROW, CAM_Z_STD, 112, 96, 205 }, ce2;
    char line[160];
    ASSERT(cam_cache_format(&ce, line, sizeof(line)));
    ASSERT(cam_cache_parse(line, &ce2));
    ASSERT(ce2.ok && ce2.addr == ce.addr && ce2.bytes == 512 && ce2.stage == CAM_STAGE_VS && ce2.ud_slot == 2 &&
           ce2.tbl_dw == 8 && ce2.kind == CAM_KIND_VSHARP && ce2.layout == CAM_LAYOUT_ROW && ce2.zmode == CAM_Z_STD &&
           ce2.off_dw == 112 && ce2.prev_dw == 96 && ce2.score == 205);
    ASSERT(!cam_cache_parse("cam bad line", &ce2));

    printf("B synth 6 modes+jitter max_err=%.6f px, cuts=CAM_HOM_CUT, grid sv/s0=%.3f match=%.2f, trust 30/30 & 15-bad reset: OK\n",
           worst, ev_ok.sv_s0, ev_ok.match_frac);
    printf("DRIVER OK\n");
    return 0;
}
"""
    out = run_c("part_b", drv)
    print([x for x in out.splitlines() if x.startswith("B ")][0])


# ------------------------------------------------------------------------------
# Part C: V# bit-29 fix & zero false positives on 9 non-camera buffer families
# ------------------------------------------------------------------------------
def part_c() -> None:
    drv = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "camcb.h"
#include "camcb.c"
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
static uint32_t xors(uint32_t *s) { uint32_t x = *s; x ^= x << 13; x ^= x >> 17; x ^= x << 5; return *s = x; }
int main(void) {
    uint64_t base = 0; uint32_t bytes = 0, copy_b = 0;
    // Reviewer correction (R-PAIRS4): w[3] = 0x20077fac has bit 29 (MTYPE=1) set by GNM -> MUST be accepted!
    uint32_t v_ok[4] = { 0xc8d62430u, (0x08u) | (16u << 16), 32u, 0x20077facu };   // stride=16, nrec=32 -> 512 B
    ASSERT(cam_vsharp_cb(v_ok, &base, &bytes, &copy_b) == 1);
    ASSERT(base == 0x08c8d62430ull && bytes == 512u && copy_b == 512u);

    // Raw byte buffer stride=0, nrec=384, MTYPE=1 -> accepted
    uint32_t v_raw[4] = { 0x0340e230u, 0x15u, 384u, 0x20077facu };
    ASSERT(cam_vsharp_cb(v_raw, &base, &bytes, &copy_b) == 1 && bytes == 384u);

    // Rejections: ADD_TID_ENABLE (bit 23), < 64 B, > 4096 B, swizzle enable (w[1]>>30), zero base
    uint32_t v_tid[4]  = { 0xc8d62430u, (0x08u) | (16u << 16), 32u, 0x20077facu | (1u << 23) };
    uint32_t v_small[4]= { 0xc8d62430u, (0x08u) | (16u << 16), 2u,  0x20077facu };
    uint32_t v_huge[4] = { 0xc8d62430u, (0x08u) | (16u << 16), 512u, 0x20077facu };   // 8192 B
    uint32_t v_swiz[4] = { 0xc8d62430u, (1u << 30) | (16u << 16), 32u, 0x20077facu };
    uint32_t v_null[4] = { 0u, (16u << 16), 32u, 0x20077facu };
    ASSERT(!cam_vsharp_cb(v_tid, &base, &bytes, &copy_b));
    ASSERT(!cam_vsharp_cb(v_small, &base, &bytes, &copy_b));
    ASSERT(!cam_vsharp_cb(v_huge, &base, &bytes, &copy_b));
    ASSERT(!cam_vsharp_cb(v_swiz, &base, &bytes, &copy_b));
    ASSERT(!cam_vsharp_cb(v_null, &base, &bytes, &copy_b));

    cam_vp_t hits[CAM_MAX_HITS];
    // 1. Orthographic UI 1920x1080 projection (w_row = [0, 0, 0, 1])
    float ortho[16] = { 2.f/1920.f, 0, 0, -1.f,  0, -2.f/1080.f, 0, 1.f,  0, 0, 0.001f, 0.f,  0, 0, 0, 1.f };
    ASSERT(cam_detect_vp((const uint32_t *)ortho, 16, hits, CAM_MAX_HITS) == 0);
    // 2. Pure 3x3 rotation in 4x4 (w_row = [0, 0, 0, 1])
    float rot4[16] = { 0.8f, 0.f, 0.6f, 10.f,  0.f, 1.f, 0.f, 20.f,  -0.6f, 0.f, 0.8f, 30.f,  0.f, 0.f, 0.f, 1.f };
    ASSERT(cam_detect_vp((const uint32_t *)rot4, 16, hits, CAM_MAX_HITS) == 0);
    // 3. Identity
    float ident[16] = { 1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1 };
    ASSERT(cam_detect_vp((const uint32_t *)ident, 16, hits, CAM_MAX_HITS) == 0);
    // 4. All zeros
    static uint32_t zeros[256] = {0};
    ASSERT(cam_detect_vp(zeros, 256, hits, CAM_MAX_HITS) == 0);
    // 5. Constant 1000.0f (CUSA05571 wave3 pattern)
    static float c1000[256];
    for (int i = 0; i < 256; i++) c1000[i] = 1000.0f;
    ASSERT(cam_detect_vp((const uint32_t *)c1000, 256, hits, CAM_MAX_HITS) == 0);
    // 6. NaN / Inf / denormals
    static uint32_t nanbuf[128];
    for (int i = 0; i < 128; i++) nanbuf[i] = (i & 1) ? 0x7FC00001u : 0x7F800000u;
    ASSERT(cam_detect_vp(nanbuf, 128, hits, CAM_MAX_HITS) == 0);
    // 7 & 8. 4096 random float32 words (bit-cast & unit-range [-2, 2])
    static uint32_t rbits[4096];
    static float runit[4096];
    uint32_t seed = 0xC0FFEE11u;
    for (int i = 0; i < 4096; i++) {
        rbits[i] = xors(&seed);
        runit[i] = ((float)(xors(&seed) & 0xFFFFu) / 32768.0f) - 1.0f;
    }
    ASSERT(cam_detect_vp(rbits, 4096, hits, CAM_MAX_HITS) == 0);
    ASSERT(cam_detect_vp((const uint32_t *)runit, 4096, hits, CAM_MAX_HITS) == 0);
    // 9. Raw PM4 stream + V#/T# descriptors
    static uint32_t pm4[128];
    for (int i = 0; i < 128; i += 4) { pm4[i] = 0xC0037600u; pm4[i+1] = 0x240u; pm4[i+2] = v_ok[0]; pm4[i+3] = v_ok[3]; }
    ASSERT(cam_detect_vp(pm4, 128, hits, CAM_MAX_HITS) == 0);

    printf("C V# 0x20077fac (bit 29) accepted, ADD_TID/size rejected, 0 false hits across 9 non-camera families: OK\n");
    printf("DRIVER OK\n");
    return 0;
}
"""
    out = run_c("part_c", drv)
    print([x for x in out.splitlines() if x.startswith("C ")][0])


# ------------------------------------------------------------------------------
# Part D: pm4scan camera CB discovery, shadow/per-object eviction, piece merge, watch_only
# ------------------------------------------------------------------------------
def part_d() -> None:
    drv = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "pm4scan.h"
#include "pm4scan.c"
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define PKT3(op, nb) (0xC0000000u | (((uint32_t)(nb) - 1u) << 16) | ((uint32_t)(op) << 8))

static uint32_t eud_shadow[32], eud_main[32], srt_buf[128], cmd1[8192], cmd2[8192];
static int in_buf(const void *p, size_t len, const void *b, size_t bsz) {
    uintptr_t a = (uintptr_t)p, s = (uintptr_t)b;
    return a >= s && len <= bsz && a - s <= bsz - len;
}
static int host_rd(const void *p, size_t len, void *user) {
    (void)user;
    return in_buf(p, len, eud_shadow, sizeof(eud_shadow)) ||
           in_buf(p, len, eud_main, sizeof(eud_main)) ||
           in_buf(p, len, srt_buf, sizeof(srt_buf)) ||
           in_buf(p, len, cmd1, sizeof(cmd1)) ||
           in_buf(p, len, cmd2, sizeof(cmd2));
}
static uint64_t fake_us = 1000;
static uint64_t host_clk(void *user) { (void)user; return fake_us++; }

static void mk_vsharp(uint32_t w[4], uint64_t va, uint32_t bytes) {
    w[0] = (uint32_t)va;
    w[1] = ((uint32_t)(va >> 32) & 0xFFFFu) | (16u << 16);
    w[2] = bytes / 16u;
    w[3] = 0x20077facu;   // bit 29 set (GNM MTYPE)
}
static void mk_tsharp_z(uint32_t t[8], uint64_t va, uint32_t w, uint32_t h) {
    memset(t, 0, 32);
    t[0] = (uint32_t)(va >> 8);
    t[1] = ((uint32_t)(va >> 40) & 0x3Fu) | (4u << 20) | (7u << 26);   // Z32F
    t[2] = (w - 1u) | ((h - 1u) << 14);
    t[3] = (9u << 28) | (2u << 20);                                     // 2D tiled
    t[4] = (w - 1u) << 13;
}
static uint32_t *emit_db(uint32_t *p, uint64_t zva, uint32_t w, uint32_t h, int zwrite) {
    uint32_t ah = (h + 7u) & ~7u;
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_Z_INFO;        *p++ = 3u | (2u << 20);
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_Z_READ_BASE;   *p++ = (uint32_t)(zva >> 8);
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_Z_WRITE_BASE;  *p++ = (uint32_t)(zva >> 8);
    *p++ = PKT3(0x69, 3); *p++ = CTX_DB_DEPTH_SIZE;    *p++ = ((w / 8u - 1u) & 0x7FFu) | (((ah / 8u) - 1u) << 11); *p++ = (w * ah) / 64u - 1u;
    *p++ = PKT3(0x69, 2); *p++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *p++ = w | (h << 16);
    *p++ = PKT3(0x69, 2); *p++ = CTX_DB_DEPTH_CONTROL; *p++ = zwrite ? 0x6u : 0x0u;   // Z_ENABLE | Z_WRITE_ENABLE
    return p;
}
static uint32_t *emit_sh_ptr(uint32_t *p, uint32_t sh_off, uint32_t slot, uint64_t ptr) {
    *p++ = PKT3(0x76, 3); *p++ = sh_off + slot;
    *p++ = (uint32_t)ptr; *p++ = (uint32_t)(ptr >> 32);
    return p;
}
static uint32_t *emit_sh_v4(uint32_t *p, uint32_t sh_off, uint32_t slot, const uint32_t v[4]) {
    *p++ = PKT3(0x76, 5); *p++ = sh_off + slot;
    *p++ = v[0]; *p++ = v[1]; *p++ = v[2]; *p++ = v[3];
    return p;
}

int main(void) {
    memset(eud_shadow, 0, sizeof(eud_shadow));
    memset(eud_main, 0, sizeof(eud_main));
    memset(srt_buf, 0, sizeof(srt_buf));

    uint64_t va_z_shad = 0x1600000000ull, va_z_main = 0x1700000000ull;
    uint64_t va_cb_shad = 0x1800001000ull, va_cb_cam = 0x1800002000ull, va_cb_taa = 0x1800003000ull;
    mk_vsharp(eud_shadow + 4, va_cb_shad, 256);
    mk_vsharp(eud_main + 8, va_cb_cam, 512);
    mk_tsharp_z(srt_buf + 8, va_z_main, 1920, 1080);   // CS TAA samples main depth via T# inside SRT/table

    // Piece 1: 200 shadow-DB z-draws + first 40 main-DB z-draws (with 60 distinct 1-draw per-object CBs across pieces)
    uint32_t *p = cmd1;
    p = emit_db(p, va_z_shad, 2048, 2048, 1);
    p = emit_sh_ptr(p, SH_USER_DATA_VS_0, 2, (uint64_t)(uintptr_t)eud_shadow);
    for (int i = 0; i < 200; i++) { *p++ = PKT3(0x2D, 1); *p++ = 3u; }

    p = emit_db(p, va_z_main, 1920, 1080, 1);
    p = emit_sh_ptr(p, SH_USER_DATA_VS_0, 2, (uint64_t)(uintptr_t)eud_main);   // shared main EUD (seen_tbl!)
    for (int i = 0; i < 40; i++) {
        uint32_t vobj[4];
        mk_vsharp(vobj, 0x1810000000ull + (uint64_t)i * 0x1000u, 128);
        p = emit_sh_v4(p, SH_USER_DATA_VS_0, 6, vobj);                         // per-object inline V#
        *p++ = PKT3(0x2D, 1); *p++ = 3u;
    }
    uint32_t ndw1 = (uint32_t)(p - cmd1);

    // Piece 2: 40 more main-DB z-draws with main camera CB + 20 main-DB z-draws without it + late CS TAA dispatch + SRT
    p = cmd2;
    p = emit_db(p, va_z_main, 1920, 1080, 1);
    p = emit_sh_ptr(p, SH_USER_DATA_VS_0, 2, (uint64_t)(uintptr_t)eud_main);
    for (int i = 0; i < 40; i++) {
        if (i < 20) {
            uint32_t vobj[4];
            mk_vsharp(vobj, 0x1820000000ull + (uint64_t)i * 0x1000u, 128);
            p = emit_sh_v4(p, SH_USER_DATA_VS_0, 6, vobj);
        }
        *p++ = PKT3(0x2D, 1); *p++ = 3u;
    }
    p = emit_sh_ptr(p, SH_USER_DATA_VS_0, 2, (uint64_t)(uintptr_t)eud_shadow);
    for (int i = 0; i < 20; i++) { *p++ = PKT3(0x2D, 1); *p++ = 3u; }

    // Late CS TAA dispatch (sampling main depth T# in srt_buf) with inline V# CB + 2-dword SRT pointer
    uint32_t vtaa[4];
    mk_vsharp(vtaa, va_cb_taa, 384);
    *p++ = PKT3(0x76, 4); *p++ = SH_COMPUTE_NUM_THREAD_X; *p++ = 8u; *p++ = 8u; *p++ = 1u;
    p = emit_sh_v4(p, SH_COMPUTE_USER_DATA_0, 0, vtaa);
    p = emit_sh_ptr(p, SH_COMPUTE_USER_DATA_0, 4, (uint64_t)(uintptr_t)srt_buf);
    *p++ = PKT3(0x15, 4); *p++ = 240u; *p++ = 135u; *p++ = 1u; *p++ = 1u;
    uint32_t ndw2 = (uint32_t)(p - cmd2);

    // 1. cam_on = 0 -> 0 camera CB candidates
    static pm4_frame_t f0, f1, fp1, fp2, fmerged, fw;
    memset(&f0, 0, sizeof(f0));
    f0.mode = PM4_FULL; f0.readable = host_rd; f0.clock = host_clk; f0.budget_us = 100000; f0.max_dwords = 1u << 20; f0.cam_on = 0;
    pm4_frame_begin(&f0); pm4_call_begin(&f0); pm4_walk_entry(&f0, cmd1, ndw1, 0);
    pm4_call_begin(&f0); pm4_walk_entry(&f0, cmd2, ndw2, 0); pm4_rank(&f0, 1920, 1080);
    ASSERT(f0.ncam_cb == 0);

    // 2. cam_on = 1 whole-frame walk -> main camera CB (80/100 main z-draws >= 50%) is #1, CS TAA + SRT found, shadow DB excluded
    memset(&f1, 0, sizeof(f1));
    f1.mode = PM4_FULL; f1.readable = host_rd; f1.clock = host_clk; f1.budget_us = 100000; f1.max_dwords = 1u << 20; f1.cam_on = 1;
    pm4_frame_begin(&f1); pm4_call_begin(&f1); pm4_walk_entry(&f1, cmd1, ndw1, 0);
    pm4_call_begin(&f1); pm4_walk_entry(&f1, cmd2, ndw2, 0); pm4_rank(&f1, 1920, 1080);
    ASSERT(f1.ncam_cb >= 3);
    ASSERT(f1.cam_cb[0].base == va_cb_cam && f1.cam_cb[0].bytes == 512u && f1.cam_cb[0].zdraws == 80u);
    ASSERT((f1.cam_cb[0].flags & PM4_CAMF_MAINZ) != 0 && f1.cam_cb[0].stage == 0u && f1.cam_cb[0].tbl_dw == 8u);
    int saw_taa = 0, saw_srt = 0;
    for (uint32_t i = 0; i < f1.ncam_cb; i++) {
        ASSERT(!(f1.cam_cb[i].base == va_cb_shad && (f1.cam_cb[i].flags & PM4_CAMF_MAINZ)));
        if (f1.cam_cb[i].base == va_cb_taa) { ASSERT((f1.cam_cb[i].flags & PM4_CAMF_CSTAA) && f1.cam_cb[i].cs_taa == 1u); saw_taa = 1; }
        if (f1.cam_cb[i].base == (uint64_t)(uintptr_t)srt_buf) { ASSERT((f1.cam_cb[i].flags & PM4_CAMF_SRT) != 0); saw_srt = 1; }
    }
    ASSERT(saw_taa && saw_srt);

    // 3. Multi-piece additive merge preserves zdraws=80 and cs_taa=1
    memset(&fp1, 0, sizeof(fp1)); fp1.mode = PM4_FULL; fp1.readable = host_rd; fp1.clock = host_clk; fp1.budget_us = 100000; fp1.max_dwords = 1u << 20; fp1.cam_on = 1;
    pm4_frame_begin(&fp1); pm4_call_begin(&fp1); pm4_walk_entry(&fp1, cmd1, ndw1, 0);
    memset(&fp2, 0, sizeof(fp2)); fp2.mode = PM4_FULL; fp2.readable = host_rd; fp2.clock = host_clk; fp2.budget_us = 100000; fp2.max_dwords = 1u << 20; fp2.cam_on = 1;
    pm4_frame_begin(&fp2); pm4_call_begin(&fp2); pm4_walk_entry(&fp2, cmd2, ndw2, 0);
    fmerged = fp2;
    pm4_merge_add(&fmerged, &fp1);
    pm4_rank(&fmerged, 1920, 1080);
    ASSERT(fmerged.cam_cb[0].base == va_cb_cam && fmerged.cam_cb[0].zdraws == 80u && (fmerged.cam_cb[0].flags & PM4_CAMF_MAINZ));

    // 4. watch_only=1 resolves a ring-buffered VA (changed to 0x1900020000) and stops early (watch_done=1, abort=PM4_OK)
    uint64_t va_ring_new = 0x1900020000ull;
    mk_vsharp(eud_main + 8, va_ring_new, 512);
    memset(&fw, 0, sizeof(fw));
    fw.readable = host_rd; fw.clock = host_clk; fw.mode = PM4_TRACK; fw.watch_only = 1;
    fw.budget_us = 5000; fw.max_dwords = 1u << 20;
    fw.trk_on = 1; fw.trk_desc = (pm4_desc_t){ 1, 3, 7, 1920, 1080, 2 }; fw.trk_ordinal = 0;
    fw.ncam_watch = 1;
    fw.cam_watch[0] = (pm4_cam_watch_t){
        .stage = 0, .ud_slot = 2, .kind = 0, .tbl_dw = 8, .exp_bytes = 512
    };
    pm4_frame_begin(&fw); pm4_call_begin(&fw);
    pm4_walk_entry(&fw, cmd1, ndw1, 0);
    ASSERT(fw.watch_done == 1 && fw.abort == PM4_OK && fw.cam_watch[0].found == 1);
    ASSERT(fw.cam_watch[0].resolved_base == va_ring_new && fw.cam_watch[0].resolved_bytes == 512u);
    ASSERT(fw.draws < 205u);   // stopped immediately on the first matching main-DB z-draw

    // 5. CAM1b 1.1: !cam_on preserves 6884a8c PS -> VS table scan order at tables_read == 4095
    memset(eud_shadow, 0, sizeof(eud_shadow));
    memset(eud_main, 0, sizeof(eud_main));
    uint64_t va_vs_z = 0x1A10000000ull, va_ps_z = 0x1A20000000ull;
    mk_tsharp_z(eud_shadow + 8, va_vs_z, 1920, 1080);   // VS EUD table
    mk_tsharp_z(eud_main + 8, va_ps_z, 1920, 1080);     // PS EUD table
    p = cmd1;
    p = emit_db(p, va_vs_z, 1920, 1080, 1);
    *p++ = PKT3(0x2D, 1); *p++ = 3u;
    p = emit_db(p, va_ps_z, 1920, 1080, 1);
    p = emit_sh_ptr(p, SH_USER_DATA_VS_0, 2, (uint64_t)(uintptr_t)eud_shadow);
    p = emit_sh_ptr(p, SH_USER_DATA_PS_0, 2, (uint64_t)(uintptr_t)eud_main);
    *p++ = PKT3(0x2D, 1); *p++ = 3u;
    uint32_t ndw_ord = (uint32_t)(p - cmd1);
    static pm4_frame_t fo0, fo1;
    memset(&fo0, 0, sizeof(fo0));
    fo0.mode = PM4_FULL; fo0.readable = host_rd; fo0.clock = host_clk; fo0.budget_us = 100000; fo0.max_dwords = 1u << 20; fo0.cam_on = 0;
    pm4_frame_begin(&fo0); fo0.tables_read = 4095u; pm4_call_begin(&fo0); pm4_walk_entry(&fo0, cmd1, ndw_ord, 0);
    ASSERT(fo0.tables_read == 4096u && fo0.tsharp_hits == 1u && fo0.rt[1].samp_ps == 1u);
    memset(&fo1, 0, sizeof(fo1));
    fo1.mode = PM4_FULL; fo1.readable = host_rd; fo1.clock = host_clk; fo1.budget_us = 100000; fo1.max_dwords = 1u << 20; fo1.cam_on = 1;
    pm4_frame_begin(&fo1); fo1.tables_read = 4095u; pm4_call_begin(&fo1); pm4_walk_entry(&fo1, cmd1, ndw_ord, 0);
    ASSERT(fo1.tables_read == 4096u && fo1.tsharp_hits == 1u && fo1.rt[1].samp_ps == 0u);

    printf("D pm4scan: cam_on=0 -> PS->VS 6884a8c parity + 0 cam work; cam_on=1 -> main CB 80/100 zdraws #1 (score=%d), CS TAA + SRT, watch_only: OK\n",
           f1.cam_cb[0].score);
    printf("DRIVER OK\n");
    return 0;
}
"""
    out = run_c("part_d", drv)
    print([x for x in out.splitlines() if x.startswith("D ")][0])


# ------------------------------------------------------------------------------
# Part E: End-to-end Stage-1 runtime glue (gvcam.h + gvpairs.h + vnotify.c + gvcache)
# ------------------------------------------------------------------------------
def part_e() -> None:
    assert (SRC / "gvcam.h").exists(), "missing gvcam.h"
    gv_src = (SRC / "gv.c").read_text(encoding="utf-8")
    gvcam_src = (SRC / "gvcam.h").read_text(encoding="utf-8")
    assert "MEM_WB_ONION" in gv_src, "missing MEM_WB_ONION in gv.c"
    helpers = "".join(cut_fn(gv_src, h) for h in ("static void mk_v(", "static int mk_t_target(", "static uint32_t *ts_eop("))
    c0 = gv_src.index("typedef struct {\n    uint32_t ver;")
    c1 = gv_src.index("// ---------------------------------------------------------------------------------------------------------------", c0)
    cfg_slice = gv_src[c0:c1]
    m0 = gv_src.index("#define PROT_CPU_READ")
    m1 = gv_src.index("const char *gv_appver(", m0)
    mem_slice = gv_src[m0:m1]
    i0 = gv_src.index("#define GVC_CONFIRM")
    i1 = gv_src.index("// ---- gvcache end", i0)
    gvc_slice = gv_src[i0:i1]
    contended_plan_fn = (
        cut_fn(gvcam_src, "static void gvcam_plan_read(")
        .replace("gvcam_plan_read(", "gvcam_plan_read_contended(")
        .replace("&g_cam_plan_i", "test_contended_plan_ptr()")
    )

    # Generate 40-frame triangle-wave camera pan (|dyaw|=0.9 deg/frame ~24.5 px/frame, |yaw - yaw_0| <= 4.5 deg)
    mats = bytearray()
    c_w = np.array([10.0, 4.0, -50.0], dtype=np.float64)
    for f in range(40):
        m = f % 10
        step = m if m <= 5 else (10 - m)
        yaw = -2.5 + 0.9 * step
        pitch = 2.0 + 0.12 * math.sin(f * 0.314159)
        M = build_vp_matrix(yaw, pitch, 0.0, c_w, 70.0, 16.0 / 9.0, 2, 0.25, 1000.0, ((f & 1) * 0.25 - 0.125, 0.125))
        mats += pack_mat(M, "row")
    (OUT / "e_mats.bin").write_bytes(bytes(mats))

    drv = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>

#define PROF_HOST 1
#define VN_HOST 1
#include "profile.c"
void prof_host_mid(void) {}
#include "profile_pairs.c"
#include "camcb.h"
#include "camcb.c"
#include "pm4scan.h"
#include "pm4scan.c"
#include "vnotify.h"
#include "vnotify.c"
#include "gv.h"

#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define GV_DIR "/data/bb_probe"
#define GVW_GAME_DRAWS 128u
#define ZFG_REFRESH_US 300000000ull
#define MVFG_BAN_US 60000000ull
#define PKT3(op, nb, st) (0xC0000000u | (((uint32_t)(nb) - 1u) << 16) | ((uint32_t)(op) << 8) | ((uint32_t)(st) << 1))
#define GVA(ptr) ((uint64_t)(uintptr_t)(ptr))

static uint64_t tnow = 1000000, walk_clk_inc = 0;
uint64_t prof_now(void) { return tnow; }
uint64_t vn_now(void) { return tnow; }
static uint64_t sceKernelGetProcessTime(void) { return tnow; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
int vn_host_flag(char *b, int cap) { (void)b; (void)cap; return -1; }
static char last_vn[160];
static int vn_count = 0;
void vn_host_send(const char *t) { snprintf(last_vn, sizeof(last_vn), "%s", t); vn_count++; }

static FILE *fo;
int prof_open_file(const char *p, const char *o) { (void)p; (void)o; fo = fopen("@OUT@/e_prof.bin", "wb"); return fo ? 3 : -1; }
int prof_write(int fd, const void *p, size_t n) { (void)fd; return fo ? (int)fwrite(p, 1, n, fo) : (int)n; }
void prof_close(int fd) { (void)fd; if (fo) fclose(fo); fo = 0; }

static uint32_t log_lines = 0;
static char last_conf[280], last_seed[280], last_reset[280];
void lg(const char *fmt, ...) {
    char b[512]; va_list a; va_start(a, fmt); vsnprintf(b, sizeof(b), fmt, a); va_end(a);
    log_lines++;
    if (strstr(b, "GVCAM CONFIRMED")) snprintf(last_conf, sizeof(last_conf), "%s", b);
    if (strstr(b, "GVCAM seeded from gvcache")) snprintf(last_seed, sizeof(last_seed), "%s", b);
    if (strstr(b, "GVCAM RESET")) snprintf(last_reset, sizeof(last_reset), "%s", b);
}
static void klog(const char *fmt, ...) { (void)fmt; log_lines++; }
static void gvw_note(const char *fmt, ...) { (void)fmt; }

static const char *flag_cam = NULL, *flag_pairs = NULL;
static const char *rd_cur = NULL; static size_t rd_pos = 0;
static int sceKernelOpen(const char *path, int flags, int mode) {
    (void)mode;
    if (flags != 0) return -1;
    const char *t = strstr(path, "/cam_cb") ? flag_cam : strstr(path, "/pairs_full") ? NULL : strstr(path, "/pairs") ? flag_pairs : NULL;
    if (!t) return -1;
    rd_cur = t; rd_pos = 0;
    return 7;
}
static int64_t sceKernelRead(int fd, void *b, size_t n) {
    (void)fd;
    size_t rem = strlen(rd_cur + rd_pos);
    if (rem > n) rem = n;
    memcpy(b, rd_cur + rd_pos, rem);
    rd_pos += rem;
    return (int64_t)rem;
}
static int64_t sceKernelWrite(int fd, const void *p, size_t n) { (void)fd; (void)p; return (int64_t)n; }
static int sceKernelClose(int fd) { (void)fd; return 0; }
static int sceKernelUnlink(const char *p) { (void)p; return 0; }
static int sceKernelIsNeoMode(void) { return 0; }

static size_t flex_free = 400u << 20;
static uint32_t maps = 0, unmaps = 0, direct_maps = 0;
static int map_fail_at = -1;   // R1 test: fail the Nth FlexibleMemory map
static void (*map_hook)(void) = NULL;   // R1 test: sees what is published at the moment of the failing map
static void *map_raw[64], *map_al[64];
static size_t map_sz[64];
int32_t sceKernelAvailableFlexibleMemorySize(size_t *o) { *o = flex_free; return 0; }
static int32_t sceKernelMapFlexibleMemory(void **a, size_t len, int prot, int flags) {
    (void)prot; (void)flags;
    ASSERT(maps < 64u);
    if ((int)maps == map_fail_at) { if (map_hook) map_hook(); return -1; }
    void *r = calloc(1, len + 0x10000);
    if (!r) return -1;
    void *al = (void *)(((uintptr_t)r + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
    map_raw[maps] = r; map_al[maps] = al; map_sz[maps] = len; maps++;
    *a = al;
    return 0;
}
static int sceKernelMunmap(void *a, size_t len) {
    (void)len;
    for (uint32_t i = 0; i < maps; i++) if (map_al[i] == a) { free(map_raw[i]); map_al[i] = 0; unmaps++; return 0; }
    ASSERT(0 && "bad munmap");
    return -1;
}

@CFGSLICE@
static volatile uint32_t g_lock = 0;
static int g_gv_neo = 0, g_probe = 0, g_armed = 0, g_probe_diag = 0;
static int g_zfg = 0, g_mvfg = 0, g_gvwide_fg = 0, g_mvsearch = 0, g_gvscan = 0;
static int g_mvw_gaveup = 0, g_sum_found_req = 0, g_gvc_vscore = 0, g_gvc_vtok = 0;
static int g_sum_said = 0;                 // night line (logfix): gv_io_tick / gvs gates
static volatile uint32_t g_verdict_req = 0;
static volatile int g_scan_blocked = 0, g_scan_done = 0, g_scan_only = 0;
static volatile uint64_t g_scan_walk_us = 0;
static const char *g_sum_gaveup = NULL;
static volatile int g_probe_idle = 0;
static int g_camcb = 0, g_gvc_cam_dirty = 0;
static char g_gvc_cam[160];
#define GVC_REQ_V_UNREADABLE 1
#define GVC_REQ_Z_UNREADABLE 2
#define GVC_REQ_V_FAILED     4
#define GVC_REQ_Z_FAILED     8
#define GVC_REQ_V_GIVEUP    16
#define GVC_REQ_V_DROP      64
static volatile uint32_t g_gvc_req = 0, g_gvc_vgood = 0, g_gvc_zgood = 0, g_gvc_game_n = 0;
static void *(*g_gv_alloc)(size_t, size_t, int) = NULL;
static struct { uint32_t frames; pm4_frame_t pf; gv_cfg_t cfg; } R;
static struct { int depth_ok; pm4_desc_t zcap, zd; uint64_t zaddr; uint32_t zw, zh; int zrev; gv_cfg_t cfg; } S;
typedef struct { float ax, ay, bx, by; char name[12]; } dec_stub_t;
static struct { volatile uint32_t gen; volatile int ok, id; int seeded, pinned, wide, hyp, nhyp; pm4_desc_t d; uint64_t addr; uint32_t w, h, found, lost, id_miss, good0; int want_scan; float scale; dec_stub_t dec; } V;
static struct { volatile uint32_t gen; volatile int ok, id; int seeded, zrev, want_scan; pm4_desc_t d; uint64_t addr; uint32_t w, h, found, lost, id_miss; } Z;
static uint64_t g_disp[8]; static int g_ndisp = 2;
static uint32_t g_dw = 1920, g_dh = 1080;
static volatile uint32_t g_pd_flip_idx = 0, g_pd_dpitch = 1920, g_pd_dtile = 13, g_pd_dfmt = 10, g_pd_rate = 1000;
static uint8_t *g_gpu_ = (uint8_t *)(uintptr_t)0x7000000000ull; static uint32_t g_off_gvc8 = 0x9000;
uint32_t gv_rsrc_gvc8[2] = { 0x111, 0x222 };
static char g_title[16] = "CUSA00207", g_appver[8] = "01.09";
static void gv_read_title(void) {}
static int gv_same_title(const char *a, const char *b) { return strcmp(a, b) == 0; }
static float mv_profile_scale(const char **n) { *n = "1"; return 1.0f; }
static int gvw_target_ok(int a, uint32_t f, uint32_t nm, uint32_t w, uint32_t h, uint32_t p, uint32_t ah, uint32_t dw, uint32_t dh) {
    (void)a;(void)f;(void)nm;(void)w;(void)h;(void)p;(void)ah;(void)dw;(void)dh; return 1;
}

static uint32_t ring_cb[4][128] __attribute__((aligned(16)));
static uint32_t pair_onion_cb[128] __attribute__((aligned(16)));
static uint32_t big_onion_cb[3][1024] __attribute__((aligned(16)));
static uint32_t wc_garlic_cb[128] __attribute__((aligned(16)));
static uint32_t cs_onion_cb[128] __attribute__((aligned(16)));
static uint32_t gpu_only_cb[128] __attribute__((aligned(16)));
static uint32_t game_eud[32];
static uint32_t game_dcb[512];
static uint64_t bad_va = 0x1999000000ull;
static uint64_t z_sim_addr = 0x1100000000ull;
static uint8_t *test_pool_ptr = NULL; static size_t test_pool_sz = 0;
static int clobber_prev_cb_on_t1 = 1;
static int use_pair_cb_mode = 0;
static uint32_t probe1_copied = 0, probe2_copied = 0;

typedef struct {
    void *unk01;
    void *unk02;
    int64_t offset;
    int32_t unk04;
    int32_t unk05;
    unsigned isFlexibleMemory : 1;
    unsigned isDirectMemory : 1;
    unsigned isStack : 1;
    unsigned isPooledMemory : 1;
    unsigned isCommitted : 1;
    char name[32];
} OrbisKernelVirtualQueryInfo;

static int vq_fill(uintptr_t a, const void *base, size_t sz, int32_t prot, int32_t memtype, int is_direct, OrbisKernelVirtualQueryInfo *vq) {
    uintptr_t s = (uintptr_t)base;
    if (!s || !sz || a < s || a >= s + sz) return 0;
    memset(vq, 0, sizeof(*vq));
    vq->unk01 = (void *)s;
    vq->unk02 = (void *)(s + sz);
    vq->unk04 = prot;
    vq->unk05 = memtype;   // 0 = ORBIS_KERNEL_WB_ONION, 3 = ORBIS_KERNEL_WC_GARLIC
    vq->isFlexibleMemory = is_direct ? 0u : 1u;
    vq->isDirectMemory = is_direct ? 1u : 0u;
    vq->isCommitted = 1u;
    return 1;
}

static int32_t sceKernelVirtualQuery(const void *addr, int flags, OrbisKernelVirtualQueryInfo *vq, size_t infoSize) {
    (void)flags; (void)infoSize;
    uintptr_t a = (uintptr_t)addr;
    if (a >= bad_va && a < bad_va + 0x10000u) return -1;
    // DirectMemory WB_ONION (unk05 == 0) vs WC_GARLIC (unk05 == 3) vs FlexibleMemory WB_ONION
    if (vq_fill(a, ring_cb, sizeof(ring_cb), 0x33, 0, 1, vq)) return 0;
    if (vq_fill(a, pair_onion_cb, sizeof(pair_onion_cb), 0x33, 0, 1, vq)) return 0;
    if (vq_fill(a, big_onion_cb, sizeof(big_onion_cb), 0x33, 0, 1, vq)) return 0;
    if (vq_fill(a, wc_garlic_cb, sizeof(wc_garlic_cb), 0x33, 3, 1, vq)) return 0;
    if (vq_fill(a, cs_onion_cb, sizeof(cs_onion_cb), 0x33, 0, 0, vq)) return 0;
    if (vq_fill(a, gpu_only_cb, sizeof(gpu_only_cb), 0x30, 3, 1, vq)) return 0;
    if (vq_fill(a, game_eud, sizeof(game_eud), 0x33, 0, 0, vq)) return 0;
    if (vq_fill(a, game_dcb, sizeof(game_dcb), 0x33, 0, 0, vq)) return 0;
    if (test_pool_ptr && vq_fill(a, test_pool_ptr, test_pool_sz, 0x33, 3, 1, vq)) return 0;
    for (uint32_t i = 0; i < maps; i++)
        if (map_al[i] && vq_fill(a, map_al[i], map_sz[i], 0x33, 0, 0, vq)) return 0;
    for (int i = 0; i < 8; i++)
        if (g_disp[i] && vq_fill(a, (const void *)(uintptr_t)g_disp[i], 0x1000000u, 0x30, 3, 1, vq)) return 0;
    if (vq_fill(a, (const void *)(uintptr_t)z_sim_addr, 0x2000000u, 0x30, 3, 1, vq)) return 0;
    return -1;
}

static int32_t sceKernelQueryMemoryProtection(void *addr, void **start, void **end, int32_t *prot) {
    (void)addr; (void)start; (void)end; (void)prot;
    return -1;
}

static uint64_t pm4_clock(void *user) { (void)user; tnow += walk_clk_inc; return tnow; }
#define GV_VQ_HAS_MEMTYPE 1
@MEMSLICE@

// In-memory gvcache file store
static char gvc_file_buf[1024];
static int gvc_has_file = 0;
static int gvc_fs_read(const char *p, char *b, int cap) {
    (void)p; if (!gvc_has_file) return -1;
    snprintf(b, (size_t)cap, "%s", gvc_file_buf);
    return (int)strlen(b);
}
static int gvc_fs_write(const char *p, const char *t) {
    (void)p; snprintf(gvc_file_buf, sizeof(gvc_file_buf), "%s", t); gvc_has_file = 1; return 1;
}
static void gvc_fs_unlink(const char *p) { (void)p; gvc_file_buf[0] = 0; gvc_has_file = 0; }

@GVCSLICE@
@GVHELPERS@
#define GVCAM_HOOK 1
static int gvcam_active(void);
static int gvcam_busy(void);
static void gvcam_pair_plan(int hunt);
static void gvcam_pair_claim(int s);
static uint32_t *gvcam_emit_dma(uint32_t *p, int bank, int s);
static void gvcam_on_pair(uint64_t now);
#include "gvpairs.h"
#include "gvcam.h"

static uint32_t contended_idx = 0;
static volatile uint32_t *test_contended_plan_ptr(void) { contended_idx ^= 1u; return &contended_idx; }
@CONTENDED_PLAN@

// Emulated game camera ring-buffer CB + EUD + minimal PM4 command buffer per frame
static float mats_all[40][16];
static int corrupt_scene = 0;

static uint32_t build_game_frame_pm4(uint32_t fidx) {
    uint32_t *cb = ring_cb[fidx & 3u];
    memset(cb, 0, 512);
    memcpy(cb + 16, mats_all[fidx % 40u], 64);               // Curr ViewProj at +16 dw (row-major, inf rev-Z)
    uint64_t cb_va = GVA(cb);
    game_eud[8] = (uint32_t)cb_va;
    game_eud[9] = ((uint32_t)(cb_va >> 32) & 0xFFFFu) | (16u << 16);
    game_eud[10] = 32u;
    game_eud[11] = 0x20077facu;                              // bit-29 set!

    uint32_t *p = game_dcb;
    uint64_t zva = z_sim_addr;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_DB_Z_INFO;       *p++ = 3u | (2u << 20);
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_DB_Z_READ_BASE;  *p++ = (uint32_t)(zva >> 8);
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_DB_Z_WRITE_BASE; *p++ = (uint32_t)(zva >> 8);
    *p++ = PKT3(0x69, 3, 0); *p++ = CTX_DB_DEPTH_SIZE;   *p++ = ((1920u / 8u - 1u) & 0x7FFu) | (((1088u / 8u) - 1u) << 11); *p++ = (1920u * 1088u) / 64u - 1u;
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *p++ = 1920u | (1080u << 16);
    *p++ = PKT3(0x69, 2, 0); *p++ = CTX_DB_DEPTH_CONTROL; *p++ = 0x6u;
    uint64_t eud_va = GVA(game_eud);
    *p++ = PKT3(0x76, 3, 0); *p++ = SH_USER_DATA_VS_0 + 2u; *p++ = (uint32_t)eud_va; *p++ = (uint32_t)(eud_va >> 32);
    *p++ = PKT3(0x2D, 1, 0); *p++ = 3u;
    return (uint32_t)(p - game_dcb);
}

static double cwave_e(double x) {
    double u = x * 0.15915494309189535;
    u -= (double)(int64_t)u;
    if (u < 0.0) u += 1.0;
    double s = u < 0.5 ? (4.0 * u - 1.0) : (3.0 - 4.0 * u);
    return s * (1.5 - 0.5 * s * s);
}

static double tex2d(double u, double v) {
    double s = 128.0 + 36.0 * cwave_e(u * 0.031 + v * 0.021) + 27.0 * cwave_e(u * 0.014 - v * 0.039 + 1.1)
             + 20.0 * cwave_e(u * 0.059 + v * 0.027 + 2.3);
    return s < 0.0 ? 0.0 : s > 255.0 ? 255.0 : s;
}
static float zhw_at(double px, double py) { (void)py; return (float)(0.02 + 0.00001 * px); }   // inf rev-Z (zb=0.25 -> d ~ 8..12m)

static void sample_colour_px(uint32_t frame, const cam_hom_t *h_to_0, double px, double py, double *out_luma) {
    if (corrupt_scene) { *out_luma = tex2d(px + (frame & 1u ? 6.0 : 0.0), py + 2.0); return; }
    float vx = 0, vy = 0;
    ASSERT(cam_reproj_px(h_to_0, px, py, zhw_at(px, py), 1920, 1080, &vx, &vy));
    *out_luma = tex2d(px + vx, py + vy);
}

static void chk_own_write(void *p, size_t n) {
    uintptr_t a = (uintptr_t)p;
    if (g_gp_pool && a >= (uintptr_t)g_gp_pool && a + n <= (uintptr_t)g_gp_pool + (size_t)g_gp_pool_sz) return;
    for (uint32_t i = 0; i < maps; i++) {
        uintptr_t b = (uintptr_t)map_al[i];
        if (b && a >= b && a + n <= b + map_sz[i]) return;
    }
    ASSERT(0 && "GPU write outside our FlexibleMemory / netpool blocks!");
}

static uint32_t dma_packets = 0, gvc8_dispatches = 0, frags_run = 0;

static void emu_gvc8(const uint32_t *tb, uint32_t gx, uint32_t gy, uint32_t frame) {
    uint64_t v = (uint64_t)tb[8] | ((uint64_t)(tb[9] & 0xFFFFu) << 32);
    uint64_t sv = (uint64_t)tb[12] | ((uint64_t)(tb[13] & 0xFFFFu) << 32);
    uint32_t stride = (tb[9] >> 16) & 0x3FFFu, nrec = tb[10], mode = tb[16];
    float sx, sy; memcpy(&sx, &tb[18], 4); memcpy(&sy, &tb[19], 4);
    uint32_t w = (tb[2] & 0x3FFFu) + 1u, h = ((tb[2] >> 14) & 0x3FFFu) + 1u;
    volatile uint32_t *st = (volatile uint32_t *)(uintptr_t)sv;
    chk_own_write((void *)(uintptr_t)sv, 16);
    cam_hom_t h_to_0;
    if (mode == 3u && !corrupt_scene) {
        cam_vp_t vp_f, vp_0;
        ASSERT(cam_extract_vp_at((const uint32_t *)mats_all[frame % 40u], 16, 0, CAM_LAYOUT_ROW, &vp_f));
        ASSERT(cam_extract_vp_at((const uint32_t *)mats_all[0], 16, 0, CAM_LAYOUT_ROW, &vp_0));
        ASSERT(cam_homography(&vp_0, &vp_f, &h_to_0) == CAM_HOM_OK);
    }
    for (uint32_t gyi = 0; gyi < gy; gyi++)
        for (uint32_t gxi = 0; gxi < gx; gxi++)
            for (uint32_t t = 0; t < 64u; t++) {
                uint32_t cx = gxi * 8u + (t & 7u), cy = gyi * 8u + (t >> 3);
                if (cx >= 480u || cy >= 270u) continue;
                float px = ((float)(cx * 4u + 2u) + 0.5f) * sx;
                float py = ((float)(cy * 4u + 2u) + 0.5f) * sy;
                uint32_t idx = cy * 480u + cx;
                if (mode == 3u) {
                    ASSERT(stride == 0u && (idx + 1u) * 4u <= nrec);
                    double lum = 128.0;
                    if (px < w && py < h) sample_colour_px(frame, &h_to_0, px, py, &lum);
                    uint32_t q = (uint32_t)(lum + 0.5);
                    if (q > 255u) q = 255u;
                    chk_own_write((void *)(uintptr_t)(v + idx * 4u), 4);
                    *(uint32_t *)(uintptr_t)(v + idx * 4u) = q | (q << 8) | (q << 16) | (255u << 24);
                } else if (mode == 1u) {
                    ASSERT(stride == 0u && (idx + 1u) * 8u <= nrec);
                    float z = zhw_at(px, py);
                    chk_own_write((void *)(uintptr_t)(v + idx * 8u), 8);
                    float *o = (float *)(uintptr_t)(v + idx * 8u);
                    o[0] = z * 0.98f; o[1] = z;   // reversed-Z: foreground is max = o[1]
                }
            }
    st[0] = gx * gy * 64u; st[1] = st[0];
}

static void emulate_pm4(const uint32_t *p, uint32_t ndw, uint32_t frame) {
    uint64_t pgm = 0, tbl = 0;
    int drained = 0, l2_wb = 0, k_inv = 0;
    frags_run++;
    for (uint32_t i = 0; i < ndw; ) {
        uint32_t h = p[i];
        ASSERT((h >> 30) == 3u);
        uint32_t n = ((h >> 16) & 0x3FFFu) + 1u, op = (h >> 8) & 0xFFu;
        ASSERT(i + 1u + n <= ndw);
        const uint32_t *b = p + i + 1;
        if (op == 0x58) {   // PACKET3_ACQUIRE_MEM
            ASSERT(n == 6u);
            if (drained && b[0] == 0x80C40000u) l2_wb = 1;
            if (drained && b[0] == 0x88400000u) k_inv = 1;
        } else if (op == 0x50) {   // PACKET3_DMA_DATA: L2 WB + K$/L1 inv MUST precede source read (CAM1b #2)
            ASSERT(n == 6u && drained && l2_wb && k_inv);
            ASSERT(b[0] == 0x80000000u && (b[5] & 0x40000000u));   // CP_SYNC=1, RAW_WAIT=1
            uint64_t src = (uint64_t)b[1] | ((uint64_t)(b[2] & 0xFFFFu) << 32);
            uint64_t dst = (uint64_t)b[3] | ((uint64_t)(b[4] & 0xFFFFu) << 32);
            uint32_t sz = b[5] & 0x1FFFFFu;
            ASSERT(sz >= 64u && sz <= 4096u && src != bad_va);
            ASSERT(g_gcm && dst >= GVA(GVCAM_CB(0, 0, 0)) &&
                   dst + sz <= GVA(GVCAM_CB(1, 1, PM4_MAX_CAM_WATCH - 1)) + 0x1000u);
            chk_own_write((void *)(uintptr_t)dst, sz);
            memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, sz);
            dma_packets++;
        } else if (op == 0x76) {
            if (b[0] == 0x240u) tbl = (uint64_t)b[1] | ((uint64_t)b[2] << 32);
            if (b[0] == 0x20Cu) pgm = ((uint64_t)b[1] << 8) | ((uint64_t)(b[2] & 0xFFu) << 40);
        } else if (op == 0x15) {
            ASSERT(pgm == GVA(g_gpu_ + g_off_gvc8));
            emu_gvc8((const uint32_t *)(uintptr_t)tbl, b[0], b[1], frame);
            gvc8_dispatches++;
        } else if (op == 0x47) {
            uint64_t a = (uint64_t)b[1] | ((uint64_t)(b[2] & 0xFFFFu) << 32);
            chk_own_write((void *)(uintptr_t)a, 8);
            if ((b[2] >> 29) == 3u) *(volatile uint64_t *)(uintptr_t)a = tnow * 1000u;
            else { *(volatile uint64_t *)(uintptr_t)a = (uint64_t)b[3] | ((uint64_t)b[4] << 32); drained = 1; }
        } else if (op == 0x3C) {
            uint64_t a = (uint64_t)b[1] | ((uint64_t)b[2] << 32);
            ASSERT((uint32_t)*(volatile uint64_t *)(uintptr_t)a == b[3]);
        }
        i += 1u + n;
    }
}

static void step_frame(uint32_t n) {
    tnow += 33333;
    R.frames = n;
    g_mcw.n = 0;   // per-frame mcache reset matching gv_frame_begin
    gvcam_frame_begin();
    // CAM1b #3: simulate CPU overwriting frame (n-1)'s CB BEFORE frame n's first submit (T+1 prepend)!
    if (clobber_prev_cb_on_t1 && n > 0u) {
        uint32_t *prev_cb = ring_cb[(n - 1u) & 3u];
        for (int i = 0; i < 128; i++) prev_cb[i] = 0xdeadbeefu;
    }
    uint32_t ndw = build_game_frame_pm4(n);
    if (use_pair_cb_mode && n > 0u) {
        memset(pair_onion_cb, 0, sizeof(pair_onion_cb));
        memcpy(pair_onion_cb + 16, mats_all[(n - 1u) % 40u], 64);   // Prev at +16 dw
        memcpy(pair_onion_cb + 32, mats_all[n % 40u], 64);          // Curr at +32 dw
    }
    // WC_GARLIC CB updated by game on CPU/GPU for frame n; CS WB_ONION CB holds STALE (n+17)%40 matrix on CPU at frame_end(n)!
    memcpy(wc_garlic_cb, ring_cb[n & 3u], 512);
    memset(cs_onion_cb, 0, 512);
    memcpy(cs_onion_cb + 16, mats_all[(n + 17u) % 40u], 64);

    void *dcb[1] = { game_dcb };
    uint32_t dcb_sz[1] = { ndw * 4u };

    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    uint32_t npre = 0;
    if (g_probe && g_gp_pend >= 0) {
        int s = g_gp_pend;
        uint32_t k = gvp_prepend(od + npre, os + npre, oc + npre, ocs + npre, 1, 0);
        if (k) { emulate_pm4((const uint32_t *)od[npre], os[npre] / 4u, GPS[s].frame); npre += k; }
    }
    if (g_probe && g_camcb && g_gcm_pend >= 0) {
        int s = g_gcm_pend;
        uint32_t k = gvcam_prepend(od + npre, os + npre, oc + npre, ocs + npre, 1 + npre, 0);
        if (k) { emulate_pm4((const uint32_t *)od[npre], os[npre] / 4u, GCS[s].frame); npre += k; }
    }
    // Game frame n's GPU CS writes gpu_only_cb and cs_onion_cb AFTER our prepended T+1 fragment drained frame (n-1)
    memcpy(gpu_only_cb, ring_cb[n & 3u], 512);
    memcpy(cs_onion_cb, ring_cb[n & 3u], 512);
    if (g_probe && g_camcb) gvcam_defer_submit(1, dcb, dcb_sz);
    g_pd_flip_idx = n & 1u;
    walk_clk_inc = 50u;
    if (g_probe) gvp_frame_end();
    if (g_probe && g_camcb) gvcam_frame_end();
    walk_clk_inc = 0u;
    if (GCAM.slot_cpu_copied[GVCAM_BANK_PROBE][1][0] > 0u) {
        if (!probe1_copied) probe1_copied = GCAM.slot_cpu_copied[GVCAM_BANK_PROBE][1][0];
        else if (GCAM.cand[0].vp_known) probe2_copied = GCAM.slot_cpu_copied[GVCAM_BANK_PROBE][1][0];
    }

    gvc_tick(tnow);
    gvp_tick(tnow);
    if (g_camcb) gvcam_tick(tnow, GC.init);
    // CAM1b #4: mutual exclusion check -- GP.want and GCAM.want must NEVER be armed simultaneously
    ASSERT(!(GP.want > 0 && GCAM.want > 0));
    gvc_tick(tnow);
    char sent[160];
    vn_io_tick(tnow + 10000000ull, sent, sizeof(sent));
}

static int r1_seen = 0;
static void r1_seen_hook(void) { if (g_gcm || g_gcc || g_gcg) r1_seen = 1; }

int main(void) {
    FILE *mf = fopen("@OUT@/e_mats.bin", "rb"); ASSERT(mf != NULL);
    ASSERT(fread(mats_all, 4, 40 * 16, mf) == 40 * 16); fclose(mf);
    for (int i = 0; i < 8; i++) g_disp[i] = 0x0900000000ull + (uint64_t)i * 0x1000000u;

    // 1. CAM1b #1: Flag absent / "0" / "off" / "* off" / "CUSA00207 off" -> OFF; gvcache ignores 'cam ' when g_camcb == 0
    flag_cam = NULL;            ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0 && log_lines == 0);
    flag_cam = "0\n";           ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0 && log_lines == 0);
    flag_cam = "off\n";         ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0 && log_lines == 0);
    flag_cam = "* off\n";       ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0 && log_lines == 0);
    flag_cam = "CUSA00207 off"; ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0 && log_lines == 0);
    flag_cam = "CUSA00001 shadow\n"; ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0 && log_lines == 0);
    ASSERT(cam_flag_decide("1 0\n", "CUSA00207", gvcam_same_title) == CAM_MODE_OFF);
    ASSERT(cam_flag_decide("* active\n", "CUSA00207", gvcam_same_title) == CAM_MODE_SHADOW);

    // Verify gvc_load / gvc_store do NOT touch 'cam ' lines when g_camcb == 0
    snprintf(gvc_file_buf, sizeof(gvc_file_buf),
             "gvcache 2\ntitle CUSA00207\nver 01.09\nfails 0\n"
             "z 1100000000 fmt 3 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 2 zrev 1\n"
             "cam 08c8d62430 bytes 512 st vs ud 2 dw 8 kind 0 lay 0 z 2 off 16 prev -1 sc 200\n");
    gvc_has_file = 1;
    snprintf(g_gvc_cam, sizeof(g_gvc_cam), "UNTOUCHED");
    gvc_load();
    ASSERT(strcmp(g_gvc_cam, "UNTOUCHED") == 0 && GC.z.ok == 1);
    gvc_store("off-parity");
    ASSERT(strstr(gvc_file_buf, "\ncam ") == NULL && strcmp(g_gvc_cam, "UNTOUCHED") == 0);
    g_gvc_cam[0] = 0; gvc_has_file = 0; gvc_file_buf[0] = 0; memset(&GC, 0, sizeof(GC)); log_lines = 0;

    // 2. CAM1b #5: g_scan_only gate (0 bytes FlexibleMemory)
    flag_cam = "CUSA00207 active\n";
    g_scan_only = 1;
    ASSERT(gv_cam_load(NULL) == 0 && g_camcb == 0 && maps == 0);
    g_scan_only = 0;

    // Arm standalone Stage-1 shadow mode + 1 KEEP pair from gvpairs
    flag_pairs = "n=1 gap=1 hunt=50";
    ASSERT(gv_cam_load(NULL) == 1 && g_camcb == 1 && g_probe == 1 && g_zfg == 0 && g_mvfg == 0);

    // CAM1b #5 + CAM1c #1/#2: 16 MB margin refusal, netpool CPU/GPU split, and TOCTOU / GPU-label / N-flip munmap gates
    flex_free = 8u << 20;   // 8 MB < 16 MB required without netpool tail
    ASSERT(gvcam_ensure_mem() == 0 && maps == 0 && GCAM.nomem == 1);
    GCAM.off = 0; GCAM.nomem = 0;
    map_hook = r1_seen_hook;
    // R1: second map (GPU grids, no netpool) fails -> the first block is unmapped and NO pointer is ever published
    flex_free = 400u << 20; map_fail_at = 1;
    ASSERT(gvcam_ensure_mem() == 0 && maps == 1 && unmaps == 1 && GCAM.nomem == 1 && GCAM.off == 1);
    ASSERT(g_gcm == NULL && g_gcc == NULL && g_gcg == NULL && g_gcg_pool == 0 && g_lock == 0u);
    ASSERT(r1_seen == 0);   // nothing was visible to the game thread while the GPU block was being mapped
    map_hook = NULL;
    map_fail_at = -1; maps = 0; unmaps = 0; map_al[0] = 0; GCAM.off = 0; GCAM.nomem = 0;
    flex_free = 8u << 20;
    void *pool_raw = calloc(1, (6u << 20) + 0x10000u);
    uint8_t *pool_al = (uint8_t *)(((uintptr_t)pool_raw + 0xFFFFu) & ~(uintptr_t)0xFFFFu);
    test_pool_ptr = pool_al; test_pool_sz = 6u << 20;
    gv_pairs_set_pool(pool_al, 6u << 20);
    // R2: the CPU block keeps the same >= 16 MB FlexibleMemory margin with the netpool tail too
    ASSERT(gvcam_ensure_mem() == 0 && maps == 0 && GCAM.nomem == 1 && g_gcm == NULL && g_gcg == NULL);
    GCAM.off = 0; GCAM.nomem = 0;
    flex_free = 400u << 20;
    ASSERT(gvcam_ensure_mem() == 1 && maps == 1 && g_gcg_pool == 1 && g_lock == 0u);
    flex_free = 8u << 20;
    // CAM1c #2: GPU grids ONLY in netpool tail; ALL CPU structures strictly in cached WB_ONION FlexibleMemory (map_al[0])
    ASSERT(g_gcc != NULL && (void *)g_gcc == (void *)g_gcm && g_gcg_sz == 0x50000u);
    ASSERT((uint8_t *)g_gcg >= pool_al && (uint8_t *)g_gcg + g_gcg_sz <= pool_al + (6u << 20));
    uintptr_t fm0 = (uintptr_t)map_al[0], fm1 = fm0 + map_sz[0], np0 = (uintptr_t)pool_al, np1 = np0 + (6u << 20);
    ASSERT((uintptr_t)&g_gcc->pf >= fm0 && (uintptr_t)(&g_gcc->pf + 1) <= fm1);
    ASSERT((uintptr_t)&g_gcc->dq >= fm0 && (uintptr_t)(&g_gcc->dq + 1) <= fm1);
    ASSERT((uintptr_t)g_gcc->cb_cpu >= fm0 && (uintptr_t)g_gcc->cb_cpu + sizeof(g_gcc->cb_cpu) <= fm1);
    ASSERT((uintptr_t)g_gcc->yf0 >= fm0 && (uintptr_t)g_gcc->zbuf + sizeof(g_gcc->zbuf) <= fm1);
    ASSERT((uintptr_t)g_gcc + g_gcm_sz <= np0 || (uintptr_t)g_gcc >= np1);

    uint32_t dummy_frag[64];
    gvcam_slot_t dummy_sl; memset(&dummy_sl, 0, sizeof(dummy_sl));
    dummy_sl.dfmt = 10u; dummy_sl.caddr = g_disp[0]; dummy_sl.dpitch = 1920u; dummy_sl.dtile = 13u;
    uint8_t *saved_gpu = g_gpu_; g_gpu_ = NULL;
    ASSERT(gvcam_emit_probe(dummy_frag, 0, &dummy_sl) == NULL);
    g_gpu_ = saved_gpu; g_off_gvc8 = 0u;
    ASSERT(gvcam_emit_probe(dummy_frag, 0, &dummy_sl) == NULL);
    g_off_gvc8 = 0x9000u;

    // CAM1c #1: TOCTOU race gates + GPU EOP label + GVCAM_UNMAP_DELAY (4 flips) before sceKernelMunmap
    volatile uint64_t *ctl0 = (volatile uint64_t *)GVCAM_CTL(0);
    ctl0[1] = 0u;
    GCAM.emit_fs[0] = 77u; GCAM.emitted_any = 1u; GCAM.last_emit_frame = 100u; R.frames = 100u;
    GCS[0].st = 2;
    gvcam_free_mem("busy-gcs");
    ASSERT(g_gcm != NULL && g_gcg != NULL && unmaps == 0u && GCAM.gpu_ready == 0u);
    // While GCAM.done == 1, gvcam_frame_end and gvcam_emit_probe MUST refuse to arm/emit any new fragment
    GCAM.want = 2; g_gcm_pend = 0; GCS[0].st = 1;
    gvcam_frame_end();
    ASSERT(g_gcm_pend == -1 && GCS[0].st == 3 && GCAM.want == 0);
    ASSERT(gvcam_emit_probe(dummy_frag, 0, &dummy_sl) == NULL);
    GCS[0].st = 0;
    // Active gvpairs slot also blocks munmap under g_lock
    GPS[1].st = 2; R.frames = 110u; ctl0[1] = 77u;
    gvcam_free_mem("busy-gps");
    ASSERT(g_gcm != NULL && unmaps == 0u);
    GPS[1].st = 0;
    // Unretired GPU label (ctl0[1] != 77) blocks munmap even after >= 4 frames
    ctl0[1] = 76u; GCAM.gpu_ready = 0u;
    gvcam_free_mem("unretired-label");
    ASSERT(g_gcm != NULL && unmaps == 0u && GCAM.gpu_ready == 0u);
    // Retired GPU label at +3 frames sets gpu_ready = 1, but still waits for 4th flip
    ctl0[1] = 77u; R.frames = 103u;
    gvcam_free_mem("delay-3");
    ASSERT(g_gcm != NULL && unmaps == 0u && GCAM.gpu_ready == 1u);
    // At +4 flips (GVCAM_UNMAP_DELAY), munmap succeeds cleanly
    R.frames = 104u;
    gvcam_free_mem("pool-test");
    ASSERT(g_gcm == NULL && g_gcc == NULL && g_gcg == NULL && unmaps == 1u && GCAM.gpu_ready == 1u);
    GCAM.done = 0; GCAM.unmaps = 0; R.frames = 0;
    g_gp_pool = NULL; g_gp_pool_sz = 0; test_pool_ptr = NULL; test_pool_sz = 0; free(pool_raw);
    flex_free = 400u << 20;

    // CAM1b #4: Keep S completely zeroed! Verify Z.gen seqlock + cfg_publish/cfg_read depth snapshot
    memset(&S, 0, sizeof(S));
    gvcam_zsnap_t zs;
    Z.d = (pm4_desc_t){ 1, 3, 7, 1920, 1088, 2 }; Z.addr = z_sim_addr; Z.w = 1920; Z.h = 1080; Z.zrev = 1; Z.ok = 1;
    Z.gen = 3u;   // odd = writer active -> must reject
    ASSERT(gvcam_depth_snap(&zs) == 0);
    Z.gen = 4u;   // even = stable -> must accept
    ASSERT(gvcam_depth_snap(&zs) == 1 && zs.zaddr == z_sim_addr && zs.zrev == 1);
    memset(&Z, 0, sizeof(Z));
    gv_cfg_t pub_cfg;
    memset(&pub_cfg, 0, sizeof(pub_cfg));
    pub_cfg.depth_on = 1; pub_cfg.zcap = (pm4_desc_t){ 1, 3, 7, 1920, 1088, 2 }; pub_cfg.zd = pub_cfg.zcap;
    pub_cfg.zaddr = z_sim_addr; pub_cfg.zw = 1920; pub_cfg.zh = 1080; pub_cfg.zrev = 1; pub_cfg.zord = 0;
    cfg_publish(&pub_cfg);
    ASSERT(S.depth_ok == 0 && S.zaddr == 0);   // S.* stays zeroed for the entire run!

    // 3. Feed scan result with 1 valid ring-buffered camera CB + 1 unmapped bad_va CB (refused by mem_ok)
    build_game_frame_pm4(1);
    static pm4_frame_t sc;
    memset(&sc, 0, sizeof(sc));
    sc.draws = 400;
    sc.nrt = 1; sc.rt[0].base = z_sim_addr; sc.rt[0].d = pub_cfg.zcap; sc.rt[0].w = 1920; sc.rt[0].h = 1080;
    sc.rt[0].zfunc[4] = 80;
    sc.ncam_cb = 2;
    sc.cam_cb[0] = (pm4_cam_cb_t){
        .base = GVA(ring_cb[1]), .bytes = 512, .flags = PM4_CAMF_MAINZ | PM4_CAMF_VSHARP | PM4_CAMF_VS,
        .zdraws = 80, .score = 200, .stage = CAM_STAGE_VS, .ud_slot = 2, .tbl_dw = 8
    };
    sc.cam_cb[1] = (pm4_cam_cb_t){
        .base = bad_va, .bytes = 512, .flags = PM4_CAMF_MAINZ | PM4_CAMF_VSHARP | PM4_CAMF_PS,
        .zdraws = 60, .score = 120, .stage = CAM_STAGE_PS, .ud_slot = 3, .tbl_dw = 0xFFFFu
    };
    gvp_scan(&sc);
    gvcam_scan(&sc, 1);
    ASSERT(GCAM.ncand == 2 && GCAM.nwatch == 2);

    // Run frames until 30/30 confirmation (with CPU clobbering prev frame's WB_ONION CB at T+1 start!)
    uint32_t f = 1;
    for (; f <= 1300 && !GCAM.trusted_any; f++) step_frame(f);
    ASSERT(GCAM.trusted_any == 1 && GCAM.notified == 1 && direct_maps == 0);
    ASSERT(g_zfg == 0 && g_mvfg == 0);   // displayed image NEVER touched in Stage 1!
    // CAM1c #3: WB_ONION ring_cb used CPU copy ONLY (0 DMA_DATA): 512 B on Probe 1, then strictly 64 B once vp_known!
    ASSERT(dma_packets == 0u && probe1_copied == 512u && probe2_copied == 64u && GCAM.watch_walks > 0u);
    ASSERT(g_scan_walk_us > 0u && g_scan_walk_us == GCAM.watch_us_sum);   // CAM1b #6: 800 us walk charged!
    // CAM1c #1: right on 30/30 confirmation frame, GCAM.done==1 & gpu_ready==1, while munmap waits GVCAM_UNMAP_DELAY (4 flips)
    ASSERT(GCAM.done == 1 && GCAM.want == 0 && GCAM.gpu_ready == 1u && g_gcm != NULL && GCAM.unmaps == 0u);
    for (int d = 0; d < 3; d++, f++) { step_frame(f); ASSERT(g_gcm != NULL && GCAM.unmaps == 0u); }
    step_frame(f++);
    ASSERT(g_gcm == NULL && g_gcc == NULL && g_gcg == NULL && GCAM.unmaps == 1u);
    ASSERT(vn_count == 1 && gvc_has_file == 1 && strstr(gvc_file_buf, "\ncam ") != NULL);
    printf("E1 confirmed at frame %u (WB_ONION 512B->64B CPU copy, 0 DMA, +4f deferred munmap): evals=%u walk_us=%llu vn='%s'\n",
           f, GCAM.evals, (unsigned long long)g_scan_walk_us, last_vn);

    // 4. Next-session gvcache seeding (immediate 64 B copy!) + bad-check reset + deferred g_scan_done munmap
    cam_cache_ent_t ce = { 1, GVA(ring_cb[0]), 512, CAM_STAGE_VS, 2, 8, CAM_KIND_VSHARP, CAM_LAYOUT_ROW, CAM_Z_INF_REV, 16, -1, 200 };
    char cline[160];
    ASSERT(cam_cache_format(&ce, cline, sizeof(cline)));
    snprintf(gvc_file_buf, sizeof(gvc_file_buf), "gvcache 2\ntitle CUSA00207\nver 01.09\nfails 0\n%s\n", cline);
    gvc_has_file = 1;
    memset(&GC, 0, sizeof(GC));
    memset(&GCAM, 0, sizeof(GCAM));
    g_gvc_cam[0] = 0;
    gvc_tick(tnow);
    gvcam_tick(tnow, GC.init);
    ASSERT(GCAM.ncand == 1 && GCAM.cand[0].seeded == 1 && GCAM.cand[0].off_dw == 16 && strstr(last_seed, "GVCAM seeded from gvcache") != NULL);

    // Corrupt scene -> CAM_BAD_RESET resets seeded candidate and unmaps after GVCAM_UNMAP_DELAY when g_scan_done = 1
    corrupt_scene = 1;
    for (int k = 0; k < 1000 && GCAM.cand[0].seeded; k++, f++) step_frame(f);
    ASSERT(GCAM.cand[0].seeded == 0 && strstr(last_reset, "GVCAM RESET") != NULL);
    ASSERT(GCAM.slot_cpu_copied[GVCAM_BANK_PROBE][0][0] == 64u);   // seeded candidate copied only 64 B from first probe!
    ASSERT(g_gcm != NULL && g_gcg != NULL);
    g_scan_done = 1;
    gvcam_tick(tnow + 2000000ull, GC.init);
    ASSERT(GCAM.done == 1 && gvcam_active() == 0 && g_gcm != NULL);   // deferred until +4 flips
    R.frames += GVCAM_UNMAP_DELAY;
    gvcam_tick(tnow + 3000000ull, GC.init);
    ASSERT(g_gcm == NULL && g_gcc == NULL && g_gcg == NULL && gvcam_active() == 0);
    g_scan_done = 0;
    corrupt_scene = 0;

    // 5. CAM1c #3 & #4: 128 B paired WB_ONION copy, <= 8 KB cap, WC_GARLIC -> DMA+L2 WB, CS WB_ONION -> DMA+L2 WB, seqlock zeroing
    // 5a) Intra-CB Curr/Prev pair in WB_ONION: copies 512 B on Probe 1, then strictly 128 B once vp_known!
    memset(&GCAM, 0, sizeof(GCAM));
    clobber_prev_cb_on_t1 = 0;
    use_pair_cb_mode = 1;
    sc.ncam_cb = 1;
    sc.cam_cb[0] = (pm4_cam_cb_t){
        .base = GVA(pair_onion_cb), .bytes = 512, .flags = PM4_CAMF_MAINZ | PM4_CAMF_VSHARP | PM4_CAMF_PS,
        .zdraws = 80, .score = 190, .stage = CAM_STAGE_PS, .ud_slot = 1, .tbl_dw = 0xFFFFu
    };
    for (int k = 0; k < 4; k++, f++) step_frame(f);   // populate pair_onion_cb + same_va_n
    gvcam_scan(&sc, 2);
    gvcam_scan(&sc, 3);
    gvcam_scan(&sc, 4);   // same_va_n >= 3
    for (int k = 0; k < 100 && GCAM.cand[0].tr.good < 2u; k++, f++) step_frame(f);
    ASSERT(GCAM.cand[0].vp_known == 1 && GCAM.cand[0].prev_dw == 16 && GCAM.cand[0].off_dw == 32);
    ASSERT(GCAM.slot_cpu_copied[GVCAM_BANK_PROBE][1][0] == 128u && dma_packets == 0u);
    use_pair_cb_mode = 0;
    R.frames += GVCAM_UNMAP_DELAY; gvcam_free_mem("pair-128b-done");

    // 5b) <= 8 KB cumulative WB_ONION CPU copy cap: 2 x 4096 B = 8192 B on CPU, 3rd 4096 B CB routed to DMA_DATA + L2 WB
    memset(&GCAM, 0, sizeof(GCAM));
    g_mcw.n = 0;
    ASSERT(gvcam_ensure_mem() == 1);
    sc.ncam_cb = 3;
    for (int w = 0; w < 3; w++) {
        sc.cam_cb[w] = (pm4_cam_cb_t){
            .base = GVA(big_onion_cb[w]), .bytes = 4096, .flags = PM4_CAMF_MAINZ | PM4_CAMF_VSHARP | PM4_CAMF_VS,
            .zdraws = 70, .score = 180 - w * 10, .stage = CAM_STAGE_VS, .ud_slot = (uint8_t)(4 + w), .tbl_dw = 0xFFFFu
        };
    }
    gvcam_scan(&sc, 5); gvcam_scan(&sc, 6); gvcam_scan(&sc, 7);
    gvcam_resolve_slot(GVCAM_BANK_PROBE, 0);
    ASSERT(GCAM.slot_cpu_mask[GVCAM_BANK_PROBE][0] == 0x3u && GCAM.slot_cpu_total[GVCAM_BANK_PROBE][0] == 8192u);
    uint32_t dma_frag[128];
    uint32_t *dp = gvcam_emit_dma(dma_frag, GVCAM_BANK_PROBE, 0);
    ASSERT(dp > dma_frag && GCAM.slot_gpu_mask[GVCAM_BANK_PROBE][0] == 0x4u && GCAM.slot_cb_mask[GVCAM_BANK_PROBE][0] == 0x7u);
    R.frames += GVCAM_UNMAP_DELAY; gvcam_free_mem("8kb-cap-done");

    // 5c) WC_GARLIC CB (prot=0x33, unk05=3): mem_ok(PROT_CPU_READ)==1, mem_ok(MEM_WB_ONION)==0 -> 0 B CPU copy, DMA_DATA + L2 WB!
    g_mcw.n = 0;
    ASSERT(mem_ok(GVA(wc_garlic_cb), 512, PROT_CPU_READ) == 1);
    ASSERT(mem_ok(GVA(wc_garlic_cb), 512, PROT_CPU_READ | MEM_WB_ONION) == 0);
    ASSERT(mem_ok(GVA(ring_cb[0]), 512, PROT_CPU_READ | MEM_WB_ONION) == 1);
    memset(&GCAM, 0, sizeof(GCAM));
    dma_packets = 0;
    sc.ncam_cb = 1;
    sc.cam_cb[0] = (pm4_cam_cb_t){
        .base = GVA(wc_garlic_cb), .bytes = 512, .flags = PM4_CAMF_MAINZ | PM4_CAMF_VSHARP | PM4_CAMF_VS,
        .zdraws = 80, .score = 195, .stage = CAM_STAGE_VS, .ud_slot = 6, .tbl_dw = 0xFFFFu
    };
    gvcam_scan(&sc, 8); gvcam_scan(&sc, 9); gvcam_scan(&sc, 10);
    for (int k = 0; k < 70 && GCAM.cand[0].tr.good == 0u; k++, f++) step_frame(f);
    ASSERT(GCAM.cand[0].vp_known == 1 && GCAM.cand[0].tr.good >= 1u);
    ASSERT(GCAM.slot_cpu_mask[GVCAM_BANK_PROBE][1] == 0u && GCAM.slot_cpu_total[GVCAM_BANK_PROBE][1] == 0u);
    ASSERT(GCAM.slot_gpu_mask[GVCAM_BANK_PROBE][1] == 1u && dma_packets >= 2u);
    R.frames += GVCAM_UNMAP_DELAY; gvcam_free_mem("wc-garlic-done");

    // 5d) CS-written WB_ONION CB (prot=0x33, unk05=0, stale T-2 matrix at frame_end(T)) -> 0 B CPU copy, DMA_DATA + L2 WB!
    memset(&GCAM, 0, sizeof(GCAM));
    dma_packets = 0;
    sc.ncam_cb = 1;
    sc.cam_cb[0] = (pm4_cam_cb_t){
        .base = GVA(cs_onion_cb), .bytes = 512, .flags = PM4_CAMF_CSTAA | PM4_CAMF_VSHARP | PM4_CAMF_CS,
        .cs_taa = 1, .score = 185, .stage = CAM_STAGE_CS, .ud_slot = 0, .tbl_dw = 0xFFFFu
    };
    gvcam_scan(&sc, 11); gvcam_scan(&sc, 12); gvcam_scan(&sc, 13);
    for (int k = 0; k < 70 && GCAM.cand[0].tr.good == 0u; k++, f++) step_frame(f);
    ASSERT(GCAM.cand[0].vp_known == 1 && GCAM.cand[0].tr.good >= 1u);
    ASSERT(GCAM.slot_cpu_mask[GVCAM_BANK_PROBE][1] == 0u && GCAM.slot_gpu_mask[GVCAM_BANK_PROBE][1] == 1u && dma_packets >= 2u);
    R.frames += GVCAM_UNMAP_DELAY; gvcam_free_mem("cs-onion-done");

    // 5e) !PROT_CPU_READ GPU-only CB -> DMA_DATA + L2 WB; plus gvcam_plan_read 3-retry contention zeroes *o
    memset(&GCAM, 0, sizeof(GCAM));
    dma_packets = 0;
    sc.ncam_cb = 1;
    sc.cam_cb[0] = (pm4_cam_cb_t){
        .base = GVA(gpu_only_cb), .bytes = 512, .flags = PM4_CAMF_MAINZ | PM4_CAMF_VSHARP | PM4_CAMF_VS,
        .zdraws = 80, .score = 180, .stage = CAM_STAGE_VS, .ud_slot = 7, .tbl_dw = 0xFFFFu
    };
    gvcam_scan(&sc, 14); gvcam_scan(&sc, 15); gvcam_scan(&sc, 16);
    for (int k = 0; k < 70 && GCAM.cand[0].tr.good == 0u; k++, f++) step_frame(f);
    ASSERT(GCAM.cand[0].vp_known == 1 && GCAM.cand[0].tr.good >= 1u && dma_packets >= 2u);

    gvcam_plan_t dirty_pl;
    memset(&dirty_pl, 0x7F, sizeof(dirty_pl));
    g_cam_plans[0].nwatch = 2; g_cam_plans[1].nwatch = 2;
    gvcam_plan_read_contended(&dirty_pl);
    ASSERT(dirty_pl.nwatch == 0 && dirty_pl.need_watch == 0 && dirty_pl.base[0] == 0ull);
    R.frames += GVCAM_UNMAP_DELAY; gvcam_free_mem("all-done");

    printf("E2 gvcache 64B seed + reset + g_scan_done deferred munmap: OK\n");
    printf("E3 CAM1c -O0: netpool CPU/GPU split, WB_ONION <=8KB & 64/128B copy, WC_GARLIC & CS DMA+L2 WB, seqlock zero: OK\n");
    printf("DRIVER OK\n");
    return 0;
}
""".replace("@CFGSLICE@", cfg_slice).replace("@MEMSLICE@", mem_slice).replace("@GVCSLICE@", gvc_slice).replace("@GVHELPERS@", helpers).replace("@CONTENDED_PLAN@", contended_plan_fn)

    out = run_c("part_e", drv, opt="-O0")
    assert "VCFG: camera found" in out, out
    for ln in out.splitlines():
        if ln.startswith(("E1 ", "E2 ", "E3 ")):
            print(ln)


# ------------------------------------------------------------------------------
# Part F: Static invariants (untouched canvas/shaders/netpool, 7-bit ASCII, 0 libm)
# ------------------------------------------------------------------------------
def part_f() -> None:
    for fn in ("camcb.h", "camcb.c", "gvcam.h"):
        assert (SRC / fn).exists(), f"missing {fn}"

    for fn in ("gv.c", "gv.h", "main.c", "pm4scan.c", "pm4scan.h", "camcb.c", "camcb.h", "gvcam.h", "gvpairs.h"):
        b = (SRC / fn).read_bytes()
        bad = [i for i, x in enumerate(b) if x >= 128]
        assert not bad, f"{fn} has non-ASCII bytes at {bad[:5]}"

    vn_c = (SRC / "vnotify.c").read_text(encoding="utf-8")
    assert "VN_CAM" in vn_c and "VCFG: camera found" in vn_c

    # Verify zero canvas / shader / netpool changes vs base 6884a8c when git history has BASE
    # Every pinned SHA must be an ancestor of HEAD. A missing one (shallow clone, rewritten history) FAILS: a silent skip
    # let this guard pass with no check at all after the 2026-12-13 history rewrite (old SHAs became unreachable).
    for pin in (BASE, "250c443", "eb45982", "c96ffa6", "50e7a61", "b14562f", "c4e8b6b"):
        r = subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", pin, "HEAD"], capture_output=True)
        assert r.returncode == 0, (f"pinned commit {pin} is not an ancestor of HEAD (shallow clone or rewritten history?); "
                                   "fetch full history or re-pin")
    chk = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{BASE}^{{commit}}"], capture_output=True)
    if chk.returncode == 0:
        d = subprocess.run(
            ["git", "-C", str(ROOT), "diff", "--stat", BASE, "--",
             "classic/shaders", "classic/canvas", "classic/source/shaders.h",
             "classic/source/canvas_shaders.h", "classic/source/canvas_plan.h",
             "classic/source/canvas_live.h", "classic/source/net_shaders.h", "classic/source/netpool.h"],
            capture_output=True, text=True, check=True
        ).stdout.strip()
        # work-night3 merges this line into work-night2 (250c443, owns canvas_live.h from auto-canvas/logfix): a file
        # counts as touched by cam_cb only when it differs from BOTH 6884a8c and the night base
        if d and subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", "250c443^{commit}"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", "250c443", "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # work-night5 also merges carbon-c2port (eb45982, owns the canvas files): compare against it too
        if d and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "eb45982", "HEAD"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", "eb45982", "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # carbon-keepvec (c96ffa6) owns the confirmed-target check tolerance in canvas_live.h
        if d and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "c96ffa6", "HEAD"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", "c96ffa6", "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # opus-depthfix (54758c8, DEPTHFIX-b 50e7a61) owns the depth drop hysteresis (cv_zcheck, cv_zstale_step) in canvas_live.h
        if d and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "50e7a61", "HEAD"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", "50e7a61", "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # opus-slow13323 owns the LOOP line hooks in canvas_live.h (the commit that added classic/source/loop_probe.h)
        lp_own = subprocess.run(["git", "-C", str(ROOT), "log", "--diff-filter=A", "--format=%H", "-1", "--",
                                 "classic/source/loop_probe.h"], capture_output=True, text=True).stdout.strip()
        if d and lp_own and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", lp_own, "HEAD"],
                                           capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", lp_own, "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # work-night8 merge b14562f combines depthfix + slow13323 edits of canvas_live.h (both owners above)
        if d and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "b14562f", "HEAD"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", "b14562f", "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # opus-camnet owns the cam_mv paths (canvas_live.h, shaders.h, xcam8.ll): its latest commit on camfollow.h / xcam8.ll
        cn_own = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%H", "-1", "--", "classic/shaders/xcam8.ll",
                                 "classic/source/camfollow.h"], capture_output=True, text=True).stdout.strip()
        if d and cn_own and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", cn_own, "HEAD"],
                                           capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", cn_own, "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # carbon-egomo owns the egomo paths (canvas_live.h, shaders.h, egomo_*.ll): its latest commit on egomo.h / egomo_vec.ll
        eg_own = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%H", "-1", "--", "classic/shaders/egomo_vec.ll",
                                 "classic/source/egomo.h"], capture_output=True, text=True).stdout.strip()
        if d and eg_own and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", eg_own, "HEAD"],
                                           capture_output=True).returncode == 0:
            d = subprocess.run(
                ["git", "-C", str(ROOT), "diff", "--stat", eg_own, "--",
                 *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                capture_output=True, text=True, check=True
            ).stdout.strip()
        # carbon-beta1 / beta12 gvsel/governor + own-flow governor tiers (LITE / CHEAP)
        gs_own = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%H", "-1", "--",
                                 "tools/tests/test_gvsel_replay.py", "tools/tests/test_egomo.py",
                                 "tools/tests/test_gpu_governor.py", "classic/canvas/tiers.py"],
                                capture_output=True, text=True).stdout.strip()
        if d and gs_own and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", gs_own, "HEAD"],
                                           capture_output=True).returncode == 0:
            only_cl = [ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]
            if set(only_cl) <= {
                "classic/canvas/build.py", "classic/canvas/depth.py", "classic/canvas/emit.py",
                "classic/canvas/gmv.py", "classic/canvas/graph.py", "classic/canvas/tiers.py",
                "classic/source/canvas_live.h", "classic/source/canvas_plan.h", "classic/source/canvas_shaders.h",
            }:
                d = subprocess.run(
                    ["git", "-C", str(ROOT), "diff", "--stat", gs_own, "--", *only_cl],
                    capture_output=True, text=True, check=True
                ).stdout.strip()
        # gvtrust (2026-12-08): bad vector checks are reported to gv.c and the shadow drop counts them (canvas_harvest)
        gt_own = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%H", "-1", "--", "tools/tests/test_gvtrust.py"],
                                capture_output=True, text=True).stdout.strip()
        if d and gt_own and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", gt_own, "HEAD"],
                                           capture_output=True).returncode == 0:
            only_gt = [ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]
            if set(only_gt) <= {"classic/source/canvas_live.h"}:
                d = subprocess.run(["git", "-C", str(ROOT), "diff", "--stat", gt_own, "--", *only_gt],
                                   capture_output=True, text=True, check=True).stdout.strip()
        # beta20 canvas work (lowbit, np_slim, gov_depth, scan_tail H1; merge c4e8b6b) is the last owner of the canvas files
        if d and subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", "c4e8b6b", "HEAD"],
                                capture_output=True).returncode == 0:
            d = subprocess.run(["git", "-C", str(ROOT), "diff", "--stat", "c4e8b6b", "--",
                                *[ln.split("|")[0].strip() for ln in d.splitlines() if "|" in ln]],
                               capture_output=True, text=True, check=True).stdout.strip()
        assert d == "", f"unexpected diff vs {BASE}:\n{d}"

    # Verify camcb.c has 0 libm undefined symbols at -O0 when nm + clang/cc are available
    nm_bin = shutil.which("nm") or shutil.which("llvm-nm")
    cc_bin = shutil.which("clang") or shutil.which("cc")
    if nm_bin and cc_bin and sys.platform != "win32":
        OUT.mkdir(parents=True, exist_ok=True)
        obj = OUT / "camcb_nm.o"
        subprocess.run([cc_bin, "-O0", "-fno-builtin", "-I", str(SRC), "-c", str(SRC / "camcb.c"), "-o", str(obj)], check=True)
        undef = subprocess.run([nm_bin, "-u", str(obj)], capture_output=True, text=True, check=True).stdout
        for bad_sym in ("sqrt", "atan", "asin", "acos", "sin", "cos", "fabs", "hypot"):
            assert not re.search(rf"\b{bad_sym}f?\b", undef), f"libm symbol in camcb.o: {undef}"
        # CAM1b 1.2: verify GCAM + gvcam.h static .bss footprint is < 4 KB (no 550 KB yf0/yf1/zbuf .bss bloat)
        pe_bin = OUT / "part_e.bin"
        if pe_bin.exists():
            syms = subprocess.run([nm_bin, "-S", str(pe_bin)], capture_output=True, text=True, check=True).stdout
            for line in syms.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[3] in ("GCAM", "GCS", "g_cam_plans"):
                    sz = int(parts[1], 16)
                    assert sz < 4096, f"{parts[3]} .bss too large: {sz} bytes"
        gvcam_txt = (SRC / "gvcam.h").read_text(encoding="utf-8")
        assert not re.search(r"\bS\.", "\n".join(x for x in gvcam_txt.splitlines() if not x.strip().startswith("//"))), "direct S.* read in gvcam.h"
        assert "GVCAM_PERIOD_OK" not in gvcam_txt and "trusted_idx" not in gvcam_txt, "dead post-30/30 Stage-1 code left in gvcam.h"
        assert "movntdqa" not in gvcam_txt, "WC_GARLIC CPU copy left in gvcam.h"

    print("F static: 7-bit ASCII clean, VN_CAM present, 0 canvas/shader/netpool diffs vs 6884a8c, 0 libm symbols: OK")


def verify_base_fails() -> None:
    parts = [("A", part_a), ("B", part_b), ("C", part_c), ("D", part_d), ("E", part_e), ("F", part_f)]
    passed = []
    for label, fn in parts:
        try:
            fn()
            passed.append(label)
        except Exception as exc:
            print(f"  base check {label}: failed as expected ({type(exc).__name__})")
    assert not passed, f"Parts unexpectedly passed on base: {passed}"
    print("verify_base_fails: ALL 6 parts failed on base as required")


def main() -> None:
    try:
        if "--verify-base-fails" in sys.argv:
            verify_base_fails()
            return
        part_a()
        part_b()
        part_c()
        part_d()
        part_e()
        part_f()
        print("test_cam_cb: OK")
    finally:
        if OUT.exists():
            shutil.rmtree(OUT, ignore_errors=True)


if __name__ == "__main__":
    main()
