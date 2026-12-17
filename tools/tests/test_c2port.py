#!/usr/bin/env python3
"""C2PORT-A + C2PORT-B host verification (< 1 min on Pi, OMP_NUM_THREADS=2, no torch).

1. Pure NumPy C2 forward pass vs all 6 golden dumps in c2ref/dumps/*.npz (scene3, scene12 of CUSA05571 + synth,
   cold step0 + warm step1), plus packed weight checks (c2_r1.fp16 == 4,827,520 B, pc_wb_c2 == 8,448 B).
2. Direct console-shader emulation (tools/canvas_equiv cpuir) against all 6 384x216 c2ref dumps:
   - R1 (encode_0_0..lk_mix + c2_r1.fp16, cold + warm encoder reuse) vs d["rife_flow"] & d["q"] (g_oob == 0).
   - Full-frame 384x216 C2+N7 (c2_tp_cost..c2_out + pc_l1..pc_l5, bilinear + bicubic) vs c2ref dumps (g_oob == 0).
   - C2 shadow order (cv_c2_sh_order: depth_near..gmv_resolve..c2_vb after c2_splat): bit-exact C2 output + gmv_stats.
3. Bitwise identity of vq2zf pc_l1..pc_l5 (CV_PC_WB s_buffer_load vs e82ce57 ISA literals) + binary identity of all
   untouched shaders and zero pool / flex / pc-lite memory growth vs e82ce57.
4. Host C runtime test of canvas_live.h + main.c: 0 flip-thread disk reads, background c2_r1.fp16 load on bb_io / bb_np,
   0 re-reads across DirectMemory hibernation in lite / NP_FIT_HIST / netpool, warm C2 shadow check (shadow == 1 ->
   cv_c2_sh_order without weight swap), bilinear default, live c2_bic toggle, lite/720p/ring.
"""
import os

os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")

import ctypes
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "classic" / "source"
CANVAS_DIR = ROOT / "classic" / "canvas"


def find_nonvec_dir() -> pathlib.Path:
    env = os.environ.get("VCFG_NONVEC_DIR")
    if env:
        p = pathlib.Path(env)
        if (p / "c2ref").is_dir():
            return p
    cand = ROOT.parent.parent / "vcfg-pipeline" / "runtime" / "research" / "np11" / "speed" / "nonvec"
    if (cand / "c2ref").is_dir():
        return cand
    cand2 = ROOT / "build" / "nonvec"
    if (cand2 / "c2ref").is_dir():
        return cand2
    raise FileNotFoundError("c2ref directory not found (set VCFG_NONVEC_DIR)")


def host_cc() -> str:
    for c in ("clang-22", "clang", "cc", "gcc"):
        p = shutil.which(c)
        if p:
            return p
    raise RuntimeError("no host C compiler found")


# --------------------------------------------------------------------------- 1. Pure NumPy C2 reference
def q8(x: np.ndarray) -> np.ndarray:
    return np.floor(np.clip(x, 0.0, 1.0) * 255.0 + 0.5).astype(np.float32) * np.float32(1.0 / 255.0)


def grid_nearest_border(img: np.ndarray, sx: np.ndarray, sy: np.ndarray) -> np.ndarray:
    """img (C, H, W), sx/sy (OH, OW) in pixel-centre coords -> (C, OH, OW), ties to even like rint."""
    _, h, w = img.shape
    ix = np.clip(np.rint(np.clip(sx, 0.0, float(w - 1))).astype(np.int32), 0, w - 1)
    iy = np.clip(np.rint(np.clip(sy, 0.0, float(h - 1))).astype(np.int32), 0, h - 1)
    return img[:, iy, ix]


def grid_bilinear_border(img: np.ndarray, sx: np.ndarray, sy: np.ndarray) -> np.ndarray:
    """img (C, H, W), sx/sy (OH, OW) in pixel-centre coords -> (C, OH, OW), border clamp."""
    _, h, w = img.shape
    cx = np.clip(sx.astype(np.float32), 0.0, float(w - 1))
    cy = np.clip(sy.astype(np.float32), 0.0, float(h - 1))
    fx_fl = np.floor(cx)
    fy_fl = np.floor(cy)
    tx = (cx - fx_fl)[None]
    ty = (cy - fy_fl)[None]
    x0 = np.clip(fx_fl.astype(np.int32), 0, w - 1)
    y0 = np.clip(fy_fl.astype(np.int32), 0, h - 1)
    x1 = np.clip(x0 + 1, 0, w - 1)
    y1 = np.clip(y0 + 1, 0, h - 1)
    v00, v01 = img[:, y0, x0], img[:, y0, x1]
    v10, v11 = img[:, y1, x0], img[:, y1, x1]
    top = v00 + (v01 - v00) * tx
    bot = v10 + (v11 - v10) * tx
    return top + (bot - top) * ty


def keys75_weights(t: np.ndarray):
    t = t.astype(np.float32)
    t2 = t * t
    w0 = ((-0.75 * t + 1.5) * t - 0.75) * t
    w1 = (1.25 * t - 2.25) * t2 + 1.0
    w2 = ((-1.25 * t + 1.5) * t + 0.75) * t
    w3 = (0.75 * t - 0.75) * t2
    return (w0, w1, w2, w3)


def grid_bicubic_border(img: np.ndarray, sx: np.ndarray, sy: np.ndarray) -> np.ndarray:
    """torch F.grid_sample(..., mode='bicubic', padding_mode='border', align_corners=False), Keys a = -0.75."""
    c, h, w = img.shape
    sx = sx.astype(np.float32)
    sy = sy.astype(np.float32)
    fx_fl = np.floor(sx)
    fy_fl = np.floor(sy)
    ix = fx_fl.astype(np.int32)
    iy = fy_fl.astype(np.int32)
    wx = keys75_weights(sx - fx_fl)
    wy = keys75_weights(sy - fy_fl)
    out = np.zeros((c, *sx.shape), dtype=np.float32)
    for dy in range(4):
        yy = np.clip(iy + (dy - 1), 0, h - 1)
        wyd = wy[dy][None]
        row = np.zeros_like(out)
        for dx in range(4):
            xx = np.clip(ix + (dx - 1), 0, w - 1)
            row += wx[dx][None] * img[:, yy, xx]
        out += wyd * row
    return out


def up_bilinear(x: np.ndarray, H: int, W: int) -> np.ndarray:
    _, h, w = x.shape
    sy = (np.arange(H, dtype=np.float32) + 0.5) * np.float32(h / H) - 0.5
    sx = (np.arange(W, dtype=np.float32) + 0.5) * np.float32(w / W) - 0.5
    yy, xx = np.meshgrid(sy, sx, indexing="ij")
    return grid_bilinear_border(x, xx, yy)


def box_avg_trunc(x: np.ndarray, k: int) -> np.ndarray:
    """F.avg_pool2d(x, k, stride=1, padding=k//2, count_include_pad=False) on (C, H, W)."""
    _, h, w = x.shape
    r = k // 2
    out = np.zeros_like(x, dtype=np.float32)
    cnt = np.zeros((1, h, w), dtype=np.float32)
    for dy in range(-r, r + 1):
        y0 = max(0, -dy)
        y1 = min(h, h - dy)
        for dx in range(-r, r + 1):
            x0 = max(0, -dx)
            x1 = min(w, w - dx)
            out[:, y0:y1, x0:x1] += x[:, y0 + dy:y1 + dy, x0 + dx:x1 + dx]
            cnt[:, y0:y1, x0:x1] += 1.0
    return out / cnt


def avg_pool3_zero(x: np.ndarray) -> np.ndarray:
    """F.avg_pool2d(x, 3, stride=1, padding=1, count_include_pad=True) -> divisor 9."""
    p = np.pad(x.astype(np.float32), ((0, 0), (1, 1), (1, 1)))
    _, h, w = x.shape
    s = np.zeros((x.shape[0], h, w), dtype=np.float32)
    for dy in range(3):
        for dx in range(3):
            s += p[:, dy:dy + h, dx:dx + w]
    return s / np.float32(9.0)


def c2_tprior_np(a4: np.ndarray, b4: np.ndarray, q: np.ndarray, qf_prev, ratio: float = 0.8):
    if qf_prev is None:
        return q.astype(np.float32), None, None, None, None
    _, qh, qw = q.shape
    yy, xx = np.meshgrid(np.arange(qh, dtype=np.float32), np.arange(qw, dtype=np.float32), indexing="ij")
    mvx = qf_prev[2] - qf_prev[0]
    mvy = qf_prev[3] - qf_prev[1]
    qt = grid_nearest_border(qf_prev, xx - mvx, yy - mvy)
    ah = a4.astype(np.float16).astype(np.float32)
    bh = b4.astype(np.float16).astype(np.float32)

    def pcost(f):
        wa = grid_bilinear_border(ah, xx + f[0], yy + f[1])
        wb = grid_bilinear_border(bh, xx + f[2], yy + f[3])
        pix = np.abs(wa - wb).mean(0, keepdims=True)
        return box_avg_trunc(pix, 5)[0]

    c0 = pcost(q)
    ct = pcost(qt)
    better = (ct < np.float32(ratio) * c0).astype(np.float32)[None]
    pick = (avg_pool3_zero(better)[0] > 0.5)
    qf = np.where(pick[None], qt, q).astype(np.float32)
    return qf, qt, c0, ct, pick.astype(np.uint8)


def c2_anchor_later_np(f: np.ndarray) -> np.ndarray:
    _, qh, qw = f.shape
    cy, cx = np.meshgrid(np.arange(qh, dtype=np.float32), np.arange(qw, dtype=np.float32), indexing="ij")
    mx, my = cx.copy(), cy.copy()
    for _ in range(3):
        s = grid_bilinear_border(f[2:4], mx, my)
        mx = cx - s[0]
        my = cy - s[1]
    s = grid_bilinear_border(f, mx, my)
    return np.float32(4.0) * (s[0:2] - s[2:4])


def c2_splat_flow_np(vq: np.ndarray):
    """Flat-depth (zq = 8191) quarter forward splat + ring 1..4 umin hole fill (core._splat)."""
    _, qh, qw = vq.shape
    qn = qh * qw
    ok = (np.abs(vq[0]) < 1024.0) & (np.abs(vq[1]) < 1024.0)
    dx = np.where(ok, vq[0] * np.float32(0.25), np.float32(0.0))
    dy = np.where(ok, vq[1] * np.float32(0.25), np.float32(0.0))
    cy, cx = np.meshgrid(np.arange(qh, dtype=np.float32), np.arange(qw, dtype=np.float32), indexing="ij")
    fx = np.floor(cx + 0.5 * dx).astype(np.int32)
    fy = np.floor(cy + 0.5 * dy).astype(np.int32)
    keys = np.zeros(qn, dtype=np.uint32)
    src_ids = np.arange(qn, dtype=np.uint32) | np.uint32(8192 << 18)
    fx_f, fy_f = fx.ravel(), fy.ravel()
    for oy in (0, 1):
        for ox in (0, 1):
            tx = fx_f + ox
            ty = fy_f + oy
            m = (tx >= 0) & (tx < qw) & (ty >= 0) & (ty < qh)
            dst = ty[m] * qw + tx[m]
            np.maximum.at(keys, dst, src_ids[m])
    k2d = keys.reshape(qh, qw)
    hole = (k2d == 0)
    if hole.any():
        best = np.full((qh, qw), 0xFFFFFFFF, dtype=np.uint32)
        for r in range(1, 5):
            for sy in (-r, 0, r):
                for sx in (-r, 0, r):
                    if sx == 0 and sy == 0:
                        continue
                    yy = np.arange(qh)[:, None] + sy
                    xx = np.arange(qw)[None, :] + sx
                    ins = (yy >= 0) & (yy < qh) & (xx >= 0) & (xx < qw)
                    yc = np.clip(yy, 0, qh - 1)
                    xc = np.clip(xx, 0, qw - 1)
                    nk = k2d[yc, xc]
                    cand = np.where(ins & (nk != 0), nk, np.uint32(0xFFFFFFFF))
                    best = np.minimum(best, cand)
        self_idx = np.arange(qn, dtype=np.uint32).reshape(qh, qw)
        fill = np.where(best != np.uint32(0xFFFFFFFF), best, self_idx)
        wkey = np.where(hole, fill, k2d)
    else:
        wkey = k2d
    src = np.minimum(wkey & np.uint32((1 << 18) - 1), np.uint32(qn - 1))
    flow = np.stack([0.5 * dx.ravel()[src], 0.5 * dy.ravel()[src]], axis=0).astype(np.float32)
    return flow, hole.astype(np.float32), src


def nbr_dis_np(vq: np.ndarray) -> np.ndarray:
    p = np.pad(vq, ((0, 0), (1, 1), (1, 1)), mode="edge")
    _, qh, qw = vq.shape
    mx = np.zeros((qh, qw), dtype=np.float32)
    for dy in range(3):
        for dx in range(3):
            if dy == 1 and dx == 1:
                continue
            nb = p[:, dy:dy + qh, dx:dx + qw]
            d = np.hypot(vq[0] - nb[0], vq[1] - nb[1])
            mx = np.maximum(mx, d)
    return mx


def n7_core_np(feat: np.ndarray, wt: dict) -> np.ndarray:
    x = feat.astype(np.float64)

    def conv1x1(inp, w, b):
        return np.einsum("oc,chw->ohw", w[:, :, 0, 0], inp) + b[:, None, None]

    def dw(inp, name, dil=1):
        w, b = wt[name + ".dw.weight"], wt[name + ".dw.bias"]
        p = np.pad(inp, ((0, 0), (dil, dil), (dil, dil)))
        _, hh, ww = inp.shape
        o = np.zeros_like(inp)
        for ky in range(3):
            for kx in range(3):
                o += w[:, 0, ky, kx][:, None, None] * p[:, ky * dil:ky * dil + hh, kx * dil:kx * dil + ww]
        o += b[:, None, None]
        return np.maximum(conv1x1(o, wt[name + ".pw.weight"], wt[name + ".pw.bias"]), 0.0)

    h = np.maximum(conv1x1(x, wt["l0.weight"], wt["l0.bias"]), 0.0)
    h = dw(h, "l1")
    c, hh, ww = h.shape
    h2, w2 = -(-hh // 2), -(-ww // 2)
    pad = np.zeros((c, 2 * h2, 2 * w2))
    cnt = np.zeros((1, 2 * h2, 2 * w2))
    pad[:, :hh, :ww] = h
    cnt[:, :hh, :ww] = 1.0
    e = pad.reshape(c, h2, 2, w2, 2).sum((2, 4)) / cnt.reshape(1, h2, 2, w2, 2).sum((2, 4))
    e = dw(e, "d1")
    e = e + dw(e, "d2", 2)
    e = e + dw(e, "d3", 4)
    u = up_bilinear(conv1x1(e, wt["up.weight"], wt["up.bias"]).astype(np.float32), hh, ww).astype(np.float64)
    h = dw(np.maximum(h + u, 0.0), "l5")
    return conv1x1(h, wt["head.weight"], wt["head.bias"]).astype(np.float32)


def c2_forward_np(A_u8: np.ndarray, B_u8: np.ndarray, a4: np.ndarray, b4: np.ndarray,
                  q: np.ndarray, qf_prev, wt: dict):
    """Complete pure-NumPy C2 forward from (A_u8, B_u8, a4, b4, q, qf_prev)."""
    H, W = A_u8.shape[:2]
    QH, QW = q.shape[1:]
    A = A_u8.transpose(2, 0, 1).astype(np.float32) / 255.0
    B = B_u8.transpose(2, 0, 1).astype(np.float32) / 255.0

    qf, qt, c0, ct, tp_pick = c2_tprior_np(a4, b4, q, qf_prev)
    vB_q = c2_anchor_later_np(qf)
    vA_q = vB_q.copy() if qf_prev is None else c2_anchor_later_np(qf_prev)
    vA_h = vA_q.astype(np.float16).astype(np.float32)

    fb_q, hb_q, _ = c2_splat_flow_np(vB_q)
    fa_q, ha_q, _ = c2_splat_flow_np(-vA_h)
    cf_q = np.concatenate([fb_q, fa_q], axis=0)
    cf = up_bilinear(cf_q, H, W)
    holes = q8(up_bilinear(np.stack([hb_q, hb_q, ha_q], axis=0), H, W))

    py, px = np.meshgrid(np.arange(H, dtype=np.float32), np.arange(W, dtype=np.float32), indexing="ij")
    vB_full = np.repeat(np.repeat(vB_q, 4, axis=1), 4, axis=2)
    q1x, q1y = px - 0.5 * vB_full[0], py - 0.5 * vB_full[1]
    v1 = grid_nearest_border(vB_full, q1x, q1y)
    q2x, q2y = px - 0.5 * v1[0], py - 0.5 * v1[1]
    v2 = grid_nearest_border(vB_full, q2x, q2y)
    va = up_bilinear(vA_h, H, W)

    coords = [
        ("b", q1x, q1y),
        ("b", q2x, q2y),
        ("a", q1x + v1[0], q1y + v1[1]),
        ("a", q2x + v2[0], q2y + v2[1]),
        ("a", px + 0.5 * va[0], py + 0.5 * va[1]),
        ("a", px + 4.0 * cf[0], py + 4.0 * cf[1]),
        ("b", px - 4.0 * cf[0], py - 4.0 * cf[1]),
        ("a", px - 4.0 * cf[2], py - 4.0 * cf[3]),
    ]
    slots = (0, 1, 2, 3, 4, 7, 8, 11)
    cb_u, cc_u = {}, {}
    for slot, (tn, sx, sy) in zip(slots, coords):
        src = A if tn == "a" else B
        cb_u[slot] = q8(grid_bilinear_border(src, sx, sy))
        cc_u[slot] = q8(grid_bicubic_border(src, sx, sy))
    for d in (cb_u, cc_u):
        d[5], d[6] = A, B
        d[9], d[10] = d[7], d[8]
    cands_bil = [cb_u[k] for k in range(12)]
    cands_bic = [cc_u[k] for k in range(12)]

    cb_mask = (((np.arange(H)[:, None] + np.arange(W)[None, :]) & 1) == 0).astype(np.float32)

    def pool4cb(arr):
        p = arr * cb_mask[None]
        return p.reshape(arr.shape[0], QH, 4, QW, 4).mean((2, 4)) * np.float32(2.0)

    def dif(i, j):
        d = np.abs(cands_bil[i] - cands_bil[j]).mean(0, keepdims=True)
        return np.float32(4.0) * pool4cb(d)[0]

    feat = np.zeros((45, QH, QW), dtype=np.float32)
    feat[0:3] = pool4cb(cands_bil[0]) - np.float32(0.5)
    for k_idx in range(1, 12):
        feat[2 + k_idx] = dif(k_idx, 0)
    for idx_p, (i, j) in enumerate(((1, 3), (4, 2), (5, 6), (7, 8), (9, 10), (11, 8))):
        feat[14 + idx_p] = dif(i, j)
    feat[20:23] = pool4cb(holes)
    feat[23:25] = np.clip(vB_q * np.float32(1.0 / 32.0), -4.0, 4.0)
    feat[25:27] = np.clip(vA_h * np.float32(1.0 / 32.0), -4.0, 4.0)
    feat[27] = np.clip(np.hypot(vB_q[0] - vA_h[0], vB_q[1] - vA_h[1]) * np.float32(1.0 / 16.0), 0.0, 4.0)
    feat[28] = np.clip(nbr_dis_np(vB_q) * np.float32(1.0 / 8.0), 0.0, 4.0)
    feat[29] = np.clip(nbr_dis_np(vA_h) * np.float32(1.0 / 8.0), 0.0, 4.0)
    # feat[30:45] = 0.0 identically for flat depth Z0 = 0.5

    logits_q = n7_core_np(feat, wt)
    L = up_bilinear(logits_q, H, W).astype(np.float64)
    L -= L.max(0, keepdims=True)
    w = np.exp(L)
    w = (w / w.sum(0, keepdims=True)).astype(np.float32)
    out_bil = np.clip(sum(w[k] * cands_bil[k] for k in range(12)), 0.0, 1.0).astype(np.float32)
    out_bic = np.clip(sum(w[k] * cands_bic[k] for k in range(12)), 0.0, 1.0).astype(np.float32)
    return dict(
        qf=qf, tp_carry=qt, tp_cost0=c0, tp_costt=ct, tp_pick=tp_pick,
        vB_q=vB_q, vA_q=vA_q, holes=holes, cands_bil=cands_bil, cands_bic=cands_bic,
        feat=feat, logits_q=logits_q, w=w, out_bil=out_bil, final=out_bic,
    )


def part1_numpy_vs_c2ref(nonvec_dir: pathlib.Path) -> tuple[dict, dict]:
    t0 = time.monotonic()
    c2ref = nonvec_dir / "c2ref"
    wt = {k.replace("__", "."): v.astype(np.float64) for k, v in np.load(c2ref / "c2_n7.npz").items()}
    assert sum(v.size for v in wt.values()) == 2656

    r1_fp16 = nonvec_dir / "c2_r1.fp16"
    assert r1_fp16.is_file() and r1_fp16.stat().st_size == 4827520, r1_fp16
    r1_npz = np.load(c2ref / "c2_r1.npz")
    assert sum(r1_npz[k].size for k in r1_npz.files) == 1220680

    sys.path.insert(0, str(CANVAS_DIR))
    import c2 as C2_MOD
    wb_c2 = C2_MOD.pack_c2_wb()
    assert wb_c2.nbytes == 8448
    sh_txt = (SRC / "canvas_shaders.h").read_text(encoding="utf-8")
    m = re.search(r"static const uint32_t pc_wb_c2\[\] = \{(.*?)\};", sh_txt, re.S)
    assert m is not None
    committed_wb = np.array([int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]+", m.group(1))], dtype=np.uint32)
    assert np.array_equal(wb_c2, committed_wb), "pc_wb_c2 != committed canvas_shaders.h"

    worst = {}
    np_refs = {}
    for scene in ("scene3", "scene12", "synth"):
        qf_prev = None
        for step in (0, 1):
            d = np.load(c2ref / "dumps" / f"{scene}_step{step}.npz")
            assert np.all(d["feat"][30:45] == 0.0), f"{scene}_step{step}: non-zero depth features"
            out = c2_forward_np(d["A_u8"], d["B_u8"], d["a4"], d["b4"], d["q"], qf_prev, wt)
            np_refs[(scene, step)] = out
            if step == 1:
                assert int((out["tp_pick"] != d["tp_pick"]).sum()) == 0, f"{scene}_step1 tp_pick mismatch"
                for k in ("tp_carry", "tp_cost0", "tp_costt"):
                    err = float(np.abs(out[k] - d[k]).max())
                    assert err <= 1e-5, (scene, step, k, err)
            lg_from_dump = n7_core_np(d["feat"], wt)
            assert float(np.abs(lg_from_dump - d["logits_q"]).max()) <= 1e-5
            L_dump = up_bilinear(lg_from_dump, d["A_u8"].shape[0], d["A_u8"].shape[1]).astype(np.float64)
            L_dump -= L_dump.max(0, keepdims=True)
            w_dump = np.exp(L_dump); w_dump /= w_dump.sum(0, keepdims=True)
            s_bic = {k: d["cand_bic"][3 * j:3 * j + 3] for j, k in enumerate((0, 1, 2, 3, 4, 7, 8, 11))}
            s_bic[5], s_bic[6] = d["A_u8"].transpose(2, 0, 1), d["B_u8"].transpose(2, 0, 1)
            s_bic[9], s_bic[10] = s_bic[7], s_bic[8]
            fin_dump = np.clip(sum(w_dump[k] * (s_bic[k].astype(np.float64) / 255.0) for k in range(12)), 0.0, 1.0)
            assert float(np.abs(fin_dump - d["final"]).max()) <= 1e-5
            assert int(np.abs(np.floor(fin_dump * 255.0 + 0.5) - d["final_u8"]).max()) <= 1

            for k, lim in (("qf", 1e-5), ("vB_q", 1e-4), ("vA_q", 1e-4), ("holes", 1e-5),
                           ("feat", 1e-3), ("logits_q", 3e-2), ("w", 3e-3), ("final", 3e-3)):
                ref_arr = d[k].astype(np.float32) / 255.0 if k == "holes" else d[k].astype(np.float32)
                err = float(np.abs(out[k] - ref_arr).max())
                worst[k] = max(worst.get(k, 0.0), err)
                assert err <= lim, (scene, step, k, err)
            assert float(np.abs(out["final"] - d["final"]).mean()) <= 1e-5
            qf_prev = out["qf"]
    dt = time.monotonic() - t0
    print(f"[1/4] PASS ({dt:.2f}s): pure NumPy C2 vs 6 c2ref dumps: "
          f"max|qf|={worst['qf']:.2e} max|feat|={worst['feat']:.2e} "
          f"max|logits|={worst['logits_q']:.2e} max|final|={worst['final']:.2e}; R1=4827520B, N7=8448B")
    return wt, np_refs


# --------------------------------------------------------------------------- 2. Direct 384x216 R1 + C2+N7 + shadow vs c2ref
def emit_384x216_shaders(ir_dir: pathlib.Path, r1_fp16: pathlib.Path):
    """Emit R1 (encode_0_0..lk_mix), C2+N7 (c2_* + pc_l1..pc_l5) and shadow GMV passes for 384x216 (QW=96, QH=54)."""
    for mod in ("build", "c2", "pcnet", "gmv", "depth", "emit", "graph"):
        sys.modules.pop(mod, None)
    sys.path.insert(0, str(CANVAS_DIR))
    try:
        import graph as GR
        GR.FULL_W, GR.FULL_H = 384, 216
        GR.W, GR.H = 256, 128
        import emit as EM
        EM.FULL_W, EM.FULL_H = 384, 216
        EM.QW, EM.QH = 96, 54
        EM.QN = 96 * 54
        import depth as DP
        EM.EMITTERS.update(DP.EMITTERS)
        import gmv as GMV
        GMV.DW, GMV.DH = 384, 216
        EM.EMITTERS.update(GMV.EMITTERS)
        import pcnet as PC
        PC.FW, PC.FH = 384, 216
        PC.TGX = PC.FW // PC.TW
        PC.EW, PC.EH = 48, 27
        PC.EN = 48 * 27
        PC.TENSORS = {
            "h0": ([("h0a", 0, 4), ("h0b", 4, 8)], 5184),
            "h1": ([("h1", 0, 12)], 5184),
            "e0": ([("e0", 0, 12)], 1296),
            "e1": ([("e1", 0, 16)], 1296),
            "e2": ([("e2", 0, 16)], 1296),
            "u": ([("u", 0, 12)], 1296),
        }
        EM.EMITTERS.update(PC.EMITTERS)
        import c2 as C2
        C2.FW, C2.FH = 384, 216
        EM.EMITTERS.update(C2.EMITTERS)
        import build as BD

        depth_cfg = dict(K=0.45, M=0.004, NW=(1.0, 0.0), win=1, step=4)
        buffers, steps = GR.make_graph((64, 72, 56, 40, 24), (4, 8, 8, 8, 8), True, True, depth_cfg, True, True)
        work = GR.allocate(buffers)
        weights_u16, already = BD.pack_raw(steps, r1_fp16, buffers, False)
        assert already and weights_u16.nbytes == 4827520
        buffers["weights"] = GR.Buffer("weights", (1, 1, len(weights_u16)), 2, 0, len(steps), work)
        plan_txt = (SRC / "canvas_plan.h").read_text(encoding="utf-8")
        defs = {k: int(v) for k, v in re.findall(r"#define (CV_\w+) (\d+)u", plan_txt)}
        assert work == defs["CV_WEIGHT_OFFSET"]
        buffers["depth_a"] = GR.Buffer("depth_a", (1, 270, 480), 2, 0, len(steps), defs["CV_DEPTH_A_OFFSET"])
        buffers["depth_b"] = GR.Buffer("depth_b", (1, 270, 480), 2, 0, len(steps), defs["CV_DEPTH_B_OFFSET"])
        idx = {name: i for i, name in enumerate(buffers)}

        for s in steps:
            if s["kind"] in ("depth_near", "depth_mbs"):
                s.update(zflags=defs["CV_ZFLAGS"], ztex=defs["CV_ZTEX"])
            if s["kind"].startswith("gmv_"):
                s.update(gtable=defs["CV_GTABLE"], gwide=defs["CV_GWIDE"])
            if s["kind"] == "gmv_splat":
                s.update(f1q=True, zflags=defs["CV_ZFLAGS"], ztex=defs["CV_ZTEX"])
            if s["kind"].startswith("pc_"):
                s.update(gtable=defs["CV_GTABLE"], ptable=defs["CV_PTABLE"], ztex=defs["CV_ZTEX"],
                         zflags=defs["CV_ZFLAGS"], gwide=defs["CV_GWIDE"], pcwb=defs["CV_PC_WB"])
            if s["kind"].startswith("c2_"):
                s.update(gtable=defs["CV_GTABLE"], ptable=defs["CV_PTABLE"],
                         pcwb=defs["CV_PC_WB"], ctable=defs["CV_CTABLE"])
            if s["kind"] in ("pc_vcopy", "gmv_splat", "depth_near"):
                s["zidx"] = defs["CV_PTABLE"] + 128 + 16 * 13
                s.setdefault("gtable", defs["CV_GTABLE"])

        by_name = {s["name"]: s for s in steps}
        s_names = [s["name"] for s in steps]
        r1_names = s_names[s_names.index("encode_0_0"):s_names.index("lk_mix") + 1]
        c2_names = [
            "c2_tp_cost", "c2_tp_pick", "c2_anchor", "c2_splat", "c2_resolve", "c2_feat",
            "pc_l1", "pc_pool", "pc_d1", "pc_d2", "pc_d3", "pc_l5a", "pc_l5",
            "c2_vb", "c2_cf", "c2_out",
        ]
        sh_extra = ["depth_near", "gmv_clear", "gmv_splat", "gmv_resolve"]
        all_names = r1_names + c2_names + sh_extra

        ir_dir.mkdir(parents=True, exist_ok=True)
        step_meta = {}
        for name in all_names:
            st = by_name[name]
            ir = EM.IR(buffers, idx)
            EM.EMITTERS[st["kind"]](ir, st)
            ll_txt = ir.finish()
            (ir_dir / f"{name}.ll").write_text(ll_txt, encoding="utf-8")
            has_bar = any(c in ll_txt.split("define")[1] for c in ("@llvm.amdgcn.s.barrier()", "@llvm.amdgcn.ds.swizzle("))
            gx, gy = ir.gx, ir.gy
            if st["kind"] == "lk_step":
                gx, gy = 96 // 8, (54 + 7) // 8
            step_meta[name] = (gx, gy, int(has_bar))

        buf_list = [(name, b.offset, b.size, b.shape, b.itemsize) for name, b in buffers.items()]
        wb_c2 = C2.pack_c2_wb()
    finally:
        sys.path.remove(str(CANVAS_DIR))
        for mod in ("build", "c2", "pcnet", "gmv", "depth", "emit", "graph"):
            sys.modules.pop(mod, None)
    return r1_names, c2_names, sh_extra, step_meta, defs, buf_list, idx, wb_c2


def part2_shaders_vs_c2ref(nonvec_dir: pathlib.Path, np_refs: dict, tmpdir: pathlib.Path) -> dict:
    t0 = time.monotonic()
    sys.path.insert(0, str(ROOT / "tools" / "canvas_equiv"))
    import cpuir
    from equiv import linker

    r1_fp16 = nonvec_dir / "c2_r1.fp16"
    ir_dir = tmpdir / "c2_384_ir"
    r1_names, c2_names, sh_extra, step_meta, defs, buf_list, idx, wb_c2 = emit_384x216_shaders(ir_dir, r1_fp16)
    all_names = r1_names + c2_names + sh_extra
    dll = cpuir.build_dll(ir_dir, all_names, tmpdir / "c2_384_dll", linker(tmpdir))
    lib = ctypes.CDLL(str(dll))
    if cpuir.WIN:
        k32 = ctypes.windll.kernel32
        lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                           ("ConvertThreadToFiber", "ConvertFiberToThread", "CreateFiber", "SwitchToFiber", "DeleteFiber")])
    lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
    lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
    kerns = {n: ctypes.cast(getattr(lib, "k_" + n), ctypes.c_void_p).value for n in all_names}

    pool_bytes = defs["CV_POOL_BYTES"]
    pool = np.zeros(pool_bytes + 64, dtype=np.uint8)
    ctypes.c_void_p.in_dll(lib, "g_pool").value = pool.ctypes.data
    ctypes.c_uint64.in_dll(lib, "g_pool_bytes").value = pool_bytes
    table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, "g_table"))
    oob = ctypes.c_uint64.in_dll(lib, "g_oob")

    # Stage c2_r1.fp16 + pc_wb_c2 into the weight region at exact console offsets
    r1_bytes = np.fromfile(r1_fp16, dtype=np.uint8)
    w_off = defs["CV_WEIGHT_OFFSET"]
    pool[w_off:w_off + len(r1_bytes)] = r1_bytes
    wb_off = w_off + defs["CV_PC_WB_C2_OFFSET"]
    pool[wb_off:wb_off + wb_c2.nbytes] = wb_c2.view(np.uint8)

    plan_txt = (SRC / "canvas_plan.h").read_text(encoding="utf-8")
    pc_buf_c2_full = [(int(a), int(b)) for a, b in re.findall(r"\{ (\d+)u, (\d+)u \}",
                      plan_txt.split("cv_pc_buf_c2[][2] = {")[1].split("};")[0])]
    c2_vbuf_full = [(int(a), int(b)) for a, b in re.findall(r"\{ (\d+)u, (\d+)u \}",
                    plan_txt.split("cv_c2_vbuf[][2] = {")[1].split("};")[0])]
    QN, EN = 96 * 54, 48 * 27
    # Tight 384x216 byte sizes at exact console pool offsets so rt.c bounds-checks 96x54 / 48x27 accesses
    pc_sizes_384 = [QN * 4, QN * 8, QN * 8, QN * 8, QN * 16, QN * 24,
                    EN * 24, EN * 32, EN * 32, EN * 24, QN * 8, QN * 8, QN * 8, (QN // 16) * 4]
    pc_buf_c2 = [(pc_buf_c2_full[j][0], pc_sizes_384[j]) for j in range(14)]
    c2_sizes_384 = [QN * 8, QN * 4, QN * 4, QN * 8, QN * 16, QN * 4, QN * 4]
    c2_vbuf = [(c2_vbuf_full[j][0], c2_sizes_384[j]) for j in range(7)]

    def vsharp(at, off, sz):
        table[at // 4:at // 4 + 4] = [off, 0, sz, 0x27FAC]

    TID = dict(a=1, b=2, mid=3, flow=4, mask=5, a4=6, b4=7, ga4=8, gb4=9,
               corrected=10, lg0=11, lg1=12, lg2=13, ztex=14, gvel=15)
    TEX_OFF = dict(a=0, b=32, mid=64, flow=128, mask=160, a4=256, b4=288,
                   ga4=320, gb4=352, corrected=384)
    tmask = np.zeros((128, 256, 4), dtype=np.float32)

    def setup_base_table():
        table[:] = 0
        for i, (bname, boff, bsz, bshape, item) in enumerate(buf_list):
            if bshape[1:] == (270, 480):
                bsz = bshape[0] * QN * item
            vsharp(480 + 16 * i, boff, bsz)
        for n, ofs in TEX_OFF.items():
            table[ofs // 4] = TID[n]
        gt, pt, ct = defs["CV_GTABLE"], defs["CV_PTABLE"], defs["CV_CTABLE"]
        table[gt // 4:gt // 4 + 4] = [0, 0, 0, 0]
        table[(gt + 128) // 4:(gt + 128) // 4 + 4] = [8, 0, 0, 0]
        for j in range(3):
            table[(pt + 32 * (j + 1)) // 4] = TID[f"lg{j}"]
            lib.rt_set_texture(TID[f"lg{j}"], pool.ctypes.data + pc_buf_c2[10 + j][0], 96, 54, 96, 2)
        for j, (bo, bsz) in enumerate(pc_buf_c2):
            vsharp(pt + 128 + 16 * j, bo, bsz)
        vsharp(defs["CV_PC_WB"], wb_off, defs["CV_PC_WB_BYTES"])
        for j, (bo, bsz) in enumerate(c2_vbuf):
            vsharp(ct + 16 * j, bo, bsz)

    dumps_dir = nonvec_dir / "c2ref" / "dumps"
    dumps = {(sc, st): np.load(dumps_dir / f"{sc}_step{st}.npz")
             for sc in ("scene3", "scene12", "synth") for st in (0, 1)}

    # ---- 2a. Direct R1 (encode_0_0 .. lk_mix + c2_r1.fp16) vs all 6 c2ref dumps
    rgb_off = dict((n, o) for n, o, _, _, _ in buf_list)["rgb_canvas"]
    enc_off = dict((n, o) for n, o, _, _, _ in buf_list)["enc_rgb_half"]
    flow_off = defs["CV_FLOW_OFFSET"]
    mask_off = defs["CV_MASK_OFFSET"]
    cf_off = defs["CV_CORRECTED_FLOW_OFFSET"]
    rst_off = defs["CV_RESET_OFFSET"]
    zev_off = dict((n, o) for n, o, _, _, _ in buf_list)["zero_evidence4"]

    # scene3 & scene12 have identical (a4, b4, rife_flow, q) on step0 and step1 (C2_FORWARD.md:57);
    # synth_step1 is a real sequence (f1, f2) following (f0, f1) -> exercises warm encode_0 reuse!
    for sc in ("scene3", "scene12"):
        for k in ("a4", "b4", "rife_flow", "q"):
            assert np.array_equal(dumps[(sc, 0)][k], dumps[(sc, 1)][k])

    r1_max_rf, r1_max_q, r1_mean_q = 0.0, 0.0, 0.0
    for sc in ("scene3", "scene12", "synth"):
        pool[:w_off] = 0
        steps_to_run = (0, 1) if sc == "synth" else (0,)
        for st in steps_to_run:
            d = dumps[(sc, st)]
            a4, b4 = d["a4"].astype(np.float32), d["b4"].astype(np.float32)
            ab4 = np.concatenate([a4, b4], axis=0)
            pool8 = ab4.reshape(6, 27, 2, 48, 2).mean((2, 4))
            rife_in = up_bilinear(pool8, 128, 256)
            pool[rgb_off:rgb_off + 6 * 128 * 256 * 4].view(np.float32)[:] = rife_in.ravel()
            pool[enc_off:enc_off + 6 * 128 * 256 * 2].view(np.float16)[:] = rife_in.astype(np.float16).ravel()
            pool[zev_off:zev_off + QN * 2] = 0
            # Warm step1 on synth sets enc0_flag = 1.0 -> skips encode_0_0..0_3 and reuses encode_0_3_float from step0
            enc0_flag = 1.0 if (sc == "synth" and st == 1) else 0.0
            pool[rst_off:rst_off + 12].view(np.float32)[:] = [0.0, enc0_flag, 0.0]

            ta4 = np.zeros((54, 96, 4), dtype=np.float16)
            tb4 = np.zeros((54, 96, 4), dtype=np.float16)
            ta4[:, :, :3] = a4.transpose(1, 2, 0).astype(np.float16)
            tb4[:, :, :3] = b4.transpose(1, 2, 0).astype(np.float16)
            tb4[:, :, 3] = (0.299 * b4[0] + 0.587 * b4[1] + 0.114 * b4[2]).astype(np.float16)

            setup_base_table()
            lib.rt_set_texture(TID["flow"], pool.ctypes.data + flow_off, 256, 128, 256, 1)
            lib.rt_set_texture(TID["mask"], tmask.ctypes.data, 256, 128, 256, 1)
            lib.rt_set_texture(TID["a4"], ta4.ctypes.data, 96, 54, 96, 2)
            lib.rt_set_texture(TID["b4"], tb4.ctypes.data, 96, 54, 96, 2)
            lib.rt_set_texture(TID["ga4"], pool.ctypes.data + defs["CV_GA4_OFFSET"], 96, 54, 96, 2)
            lib.rt_set_texture(TID["gb4"], pool.ctypes.data + defs["CV_GB4_OFFSET"], 96, 54, 96, 2)

            for name in r1_names:
                gx, gy, bar = step_meta[name]
                before = oob.value
                rc = lib.rt_run(kerns[name], gx, gy, bar)
                assert rc == 0 and oob.value == before, (sc, st, name, rc, oob.value - before)
                if name == "texture_fields":
                    tmask[:, :, 0] = pool[mask_off:mask_off + 256 * 128 * 4].view(np.float32).reshape(128, 256)

            rf_gpu = pool[flow_off:flow_off + 256 * 128 * 16].view(np.float32).reshape(128, 256, 4).transpose(2, 0, 1)
            q_gpu = pool[cf_off:cf_off + QN * 16].view(np.float32).reshape(54, 96, 4).transpose(2, 0, 1)
            rf_err = float(np.abs(rf_gpu - d["rife_flow"]).max())
            q_max = float(np.abs(q_gpu - d["q"]).max())
            q_mean = float(np.abs(q_gpu - d["q"]).mean())
            r1_max_rf = max(r1_max_rf, rf_err)
            r1_max_q = max(r1_max_q, q_max)
            r1_mean_q = max(r1_mean_q, q_mean)
            assert rf_err <= 1.5e-2 and q_max <= 8e-3 and q_mean <= 3e-4, (sc, st, rf_err, q_max, q_mean)

    # ---- 2b. Full-frame 384x216 C2+N7 (bicubic + bilinear) directly vs all 6 c2ref dumps
    log2e = np.float32(1.4426950408889634)
    st_err = dict(max_qf=0.0, mean_lg=0.0, max_lg=0.0, mean_bic=0.0, max_bic=0.0, u8_gt1=0, mean_bil=0.0, max_bil=0.0)
    synth_nonshadow_snap = None

    for bic_flag in (4, 0):
        for sc in ("scene3", "scene12", "synth"):
            pool[:w_off] = 0
            pool[defs["CV_DEPTH_A_OFFSET"]:] = 0
            for st in (0, 1):
                d = dumps[(sc, st)]
                ta = np.zeros((216, 384, 4), dtype=np.uint16)
                ta[:, :, :3] = d["A_u8"].astype(np.uint16) * 257; ta[:, :, 3] = 65535
                tb = np.zeros((216, 384, 4), dtype=np.uint16)
                tb[:, :, :3] = d["B_u8"].astype(np.uint16) * 257; tb[:, :, 3] = 65535
                tmid = np.zeros((216, 384, 4), dtype=np.float32)
                ta4 = np.zeros((54, 96, 4), dtype=np.float16)
                tb4 = np.zeros((54, 96, 4), dtype=np.float16)
                ta4[:, :, :3] = d["a4"].transpose(1, 2, 0).astype(np.float16); ta4[:, :, 3] = 1.0
                tb4[:, :, :3] = d["b4"].transpose(1, 2, 0).astype(np.float16); tb4[:, :, 3] = 1.0

                cf_buf = pool[cf_off:cf_off + QN * 16].view(np.float32).reshape(54, 96, 4)
                cf_buf[:] = d["q"].transpose(1, 2, 0)
                pool[rst_off:rst_off + 12] = 0

                setup_base_table()
                table[defs["CV_PTABLE"] // 4:defs["CV_PTABLE"] // 4 + 4] = [1 if st == 0 else 0, bic_flag, 0, 0]
                lib.rt_set_texture(TID["a"], ta.ctypes.data, 384, 216, 384, 0)
                lib.rt_set_texture(TID["b"], tb.ctypes.data, 384, 216, 384, 0)
                lib.rt_set_texture(TID["mid"], tmid.ctypes.data, 384, 216, 384, 1)
                lib.rt_set_texture(TID["corrected"], pool.ctypes.data + cf_off, 96, 54, 96, 1)
                lib.rt_set_texture(TID["a4"], ta4.ctypes.data, 96, 54, 96, 2)
                lib.rt_set_texture(TID["b4"], tb4.ctypes.data, 96, 54, 96, 2)

                for name in c2_names:
                    gx, gy, bar = step_meta[name]
                    before = oob.value
                    rc = lib.rt_run(kerns[name], gx, gy, bar)
                    assert rc == 0 and oob.value == before, (sc, st, bic_flag, name, rc, oob.value - before)
                    if name == "c2_tp_pick":
                        gpu_qf = cf_buf.transpose(2, 0, 1).copy()
                        st_err["max_qf"] = max(st_err["max_qf"], float(np.abs(gpu_qf - d["qf"]).max()))

                lg_gpu = np.zeros((12, 54, 96), dtype=np.float32)
                for j in range(3):
                    lo = pc_buf_c2[10 + j][0]
                    lg_gpu[4 * j:4 * j + 4] = (
                        pool[lo:lo + QN * 8].view(np.float16).reshape(54, 96, 4).transpose(2, 0, 1).astype(np.float32)
                    ) / log2e
                st_err["mean_lg"] = max(st_err["mean_lg"], float(np.abs(lg_gpu - d["logits_q"]).mean()))
                st_err["max_lg"] = max(st_err["max_lg"], float(np.abs(lg_gpu - d["logits_q"]).max()))

                gpu_f = tmid[:, :, :3].transpose(2, 0, 1).copy()
                if bic_flag:
                    st_err["mean_bic"] = max(st_err["mean_bic"], float(np.abs(gpu_f - d["final"]).mean()))
                    st_err["max_bic"] = max(st_err["max_bic"], float(np.abs(gpu_f - d["final"]).max()))
                    u8_gpu = np.floor(np.clip(gpu_f, 0.0, 1.0) * 255.0 + 0.5).astype(np.int32)
                    st_err["u8_gt1"] += int((np.abs(u8_gpu - d["final_u8"].astype(np.int32)) > 1).any(0).sum())
                else:
                    lg_ref = up_bilinear(d["logits_q"], 216, 384).astype(np.float64)
                    lg_ref -= lg_ref.max(0, keepdims=True)
                    w_ref = np.exp(lg_ref)
                    w_ref /= w_ref.sum(0, keepdims=True)
                    ab_u8 = {5: d["A_u8"].transpose(2, 0, 1), 6: d["B_u8"].transpose(2, 0, 1)}
                    sb = {k: d["cand_bil"][3 * j:3 * j + 3] for j, k in enumerate((0, 1, 2, 3, 4, 7, 8, 11))}
                    sb.update(ab_u8); sb[9], sb[10] = sb[7], sb[8]
                    ref_bil = np.clip(sum(w_ref[k] * (sb[k].astype(np.float64) / 255.0) for k in range(12)), 0.0, 1.0)
                    st_err["mean_bil"] = max(st_err["mean_bil"], float(np.abs(gpu_f - ref_bil).mean()))
                    st_err["max_bil"] = max(st_err["max_bil"], float(np.abs(gpu_f - ref_bil).max()))
                    if sc == "synth" and st == 1:
                        synth_nonshadow_snap = (
                            tmid.view(np.uint32).copy(),
                            pool[c2_vbuf[0][0]:c2_vbuf[0][0] + c2_vbuf[0][1]].copy(),
                            pool[c2_vbuf[1][0]:c2_vbuf[1][0] + c2_vbuf[1][1]].copy(),
                            pool[c2_vbuf[2][0]:c2_vbuf[2][0] + c2_vbuf[2][1]].copy(),
                        )

    assert st_err["max_qf"] <= 1e-5, st_err
    assert st_err["mean_lg"] <= 1e-3 and st_err["max_lg"] <= 2.5e-2, st_err
    assert st_err["mean_bic"] <= 1e-5 and st_err["max_bic"] <= 3e-3 and st_err["u8_gt1"] == 0, st_err
    assert st_err["mean_bil"] <= 5e-5 and st_err["max_bil"] <= 3e-3, st_err

    # ---- 2c. C2 shadow sequence (cv_c2_sh_order): bit-identical C2 output + accurate gmv_stats without weight swap
    sh_seq = [
        "c2_tp_cost", "c2_tp_pick", "c2_anchor", "c2_splat",
        "depth_near", "gmv_clear", "gmv_splat", "gmv_resolve", "c2_vb",
        "c2_resolve", "c2_feat",
        "pc_l1", "pc_pool", "pc_d1", "pc_d2", "pc_d3", "pc_l5a", "pc_l5",
        "c2_vb", "c2_cf", "c2_out",
    ]
    ztex_buf = np.full((216, 384, 4), 0.5, dtype=np.float32)
    gvel_buf = np.zeros((216, 384, 4), dtype=np.float32)
    for good_mv in (True, False):
        pool[:w_off] = 0
        pool[defs["CV_DEPTH_A_OFFSET"]:] = 0
        # synth B -> A background flow is (~+8, +2) display px/frame; wrong vector (-14, -12)
        gvel_buf[:, :, 0] = 8.0 if good_mv else -14.0
        gvel_buf[:, :, 1] = 2.0 if good_mv else -12.0
        for st in (0, 1):
            d = dumps[("synth", st)]
            ta = np.zeros((216, 384, 4), dtype=np.uint16)
            ta[:, :, :3] = d["A_u8"].astype(np.uint16) * 257; ta[:, :, 3] = 65535
            tb = np.zeros((216, 384, 4), dtype=np.uint16)
            tb[:, :, :3] = d["B_u8"].astype(np.uint16) * 257; tb[:, :, 3] = 65535
            tmid = np.zeros((216, 384, 4), dtype=np.float32)
            ta4 = np.zeros((54, 96, 4), dtype=np.float16)
            tb4 = np.zeros((54, 96, 4), dtype=np.float16)
            ta4[:, :, :3] = d["a4"].transpose(1, 2, 0).astype(np.float16); ta4[:, :, 3] = 1.0
            tb4[:, :, :3] = d["b4"].transpose(1, 2, 0).astype(np.float16)
            tb4[:, :, 3] = (0.299 * d["b4"][0] + 0.587 * d["b4"][1] + 0.114 * d["b4"][2]).astype(np.float16)
            pool[cf_off:cf_off + QN * 16].view(np.float32).reshape(54, 96, 4)[:] = d["q"].transpose(1, 2, 0)
            pool[rst_off:rst_off + 12] = 0

            setup_base_table()
            table[defs["CV_PTABLE"] // 4:defs["CV_PTABLE"] // 4 + 4] = [1 if st == 0 else 0, 0, 0, 0]
            # Shadow descriptors on step 1 (exactly as canvas_live.h sets for c2shadow == 1)
            if st == 1:
                gt = defs["CV_GTABLE"]
                scale_bits = int(np.float32(1.0).view(np.uint32))
                table[gt // 4:gt // 4 + 4] = [1, 0, scale_bits, 0]
                table[(gt + 32) // 4] = TID["gvel"]
                vsharp(gt + 64, defs["CV_GMV_KEY_OFFSET"], QN * 4)
                vsharp(gt + 80, defs["CV_GMV_VEC_OFFSET"], QN * 8)
                vsharp(gt + 96, defs["CV_GMV_MASK_OFFSET"], QN * 4)
                vsharp(gt + 112, defs["CV_GMV_STATS_OFFSET"], defs["CV_GMV_STATS_BYTES"])
                table[defs["CV_ZFLAGS"] // 4:defs["CV_ZFLAGS"] // 4 + 4] = [1, 0, 1, 0]
                table[defs["CV_ZTEX"] // 4] = TID["ztex"]
                vsharp(480 + 16 * idx["depth_b"], zev_off, QN * 2)
                vsharp(480 + 16 * idx["depth_a"], zev_off, QN * 2)
                vsharp(480 + 16 * idx["edge_guide4"], 0, 0)   # size 0 drops edge_guide4 stores in gmv_resolve
                lib.rt_set_texture(TID["ztex"], ztex_buf.ctypes.data, 384, 216, 384, 1)
                lib.rt_set_texture(TID["gvel"], gvel_buf.ctypes.data, 384, 216, 384, 1)

            lib.rt_set_texture(TID["a"], ta.ctypes.data, 384, 216, 384, 0)
            lib.rt_set_texture(TID["b"], tb.ctypes.data, 384, 216, 384, 0)
            lib.rt_set_texture(TID["mid"], tmid.ctypes.data, 384, 216, 384, 1)
            lib.rt_set_texture(TID["corrected"], pool.ctypes.data + cf_off, 96, 54, 96, 1)
            lib.rt_set_texture(TID["a4"], ta4.ctypes.data, 96, 54, 96, 2)
            lib.rt_set_texture(TID["b4"], tb4.ctypes.data, 96, 54, 96, 2)

            run_list = sh_seq if st == 1 else c2_names
            for name in run_list:
                gx, gy, bar = step_meta[name]
                before = oob.value
                rc = lib.rt_run(kerns[name], gx, gy, bar)
                expected_oob = 4 * QN if (st == 1 and name == "gmv_resolve") else 0
                assert rc == 0 and (oob.value - before) == expected_oob, (good_mv, st, name, rc, oob.value - before)

            if st == 1:
                assert synth_nonshadow_snap is not None
                assert np.array_equal(tmid.view(np.uint32), synth_nonshadow_snap[0]), "shadow altered C2 mid!"
                for j in range(3):
                    assert np.array_equal(pool[c2_vbuf[j][0]:c2_vbuf[j][0] + c2_vbuf[j][1]], synth_nonshadow_snap[1 + j])
                st_f = pool[defs["CV_GMV_STATS_OFFSET"]:defs["CV_GMV_STATS_OFFSET"] + defs["CV_GMV_STATS_BYTES"]].view(np.float32)
                ev_sum = sum(float(st_f[4 * j]) for j in (0, 8))
                e0_sum = sum(float(st_f[4 * j + 1]) for j in (0, 8))
                if good_mv:
                    assert ev_sum < 0.5 * e0_sum, (ev_sum, e0_sum)
                else:
                    assert ev_sum > 1.25 * e0_sum, (ev_sum, e0_sum)
                # Verify gvfit block 1 (256 + 4*j) captured C2's fused qf before gmv_resolve overwrote corrected_flow
                qf_00 = dumps[("synth", 1)]["qf"][:, 5, 7]
                own_vx, own_vy = float(st_f[256 + 0]), float(st_f[256 + 1])
                expected_vx = 4.0 * float(qf_00[0] - qf_00[2])
                expected_vy = 4.0 * float(qf_00[1] - qf_00[3])
                assert abs(own_vx - expected_vx) <= 1e-4 and abs(own_vy - expected_vy) <= 1e-4, (own_vx, expected_vx, own_vy, expected_vy)

    dt = time.monotonic() - t0
    print(f"[2/4] PASS ({dt:.2f}s): direct 384x216 R1 + C2+N7 + shadow vs 6 c2ref dumps (g_oob=0): "
          f"max|rf|={r1_max_rf:.2e} max|q|={r1_max_q:.2e} mean|q|={r1_mean_q:.2e} "
          f"max|qf|={st_err['max_qf']:.2e} mean|lg|={st_err['mean_lg']:.2e} max|lg|={st_err['max_lg']:.2e} "
          f"mean|bic|={st_err['mean_bic']:.2e} max|bic|={st_err['max_bic']:.2e} u8>1={st_err['u8_gt1']} "
          f"mean|bil|={st_err['mean_bil']:.2e} max|bil|={st_err['max_bil']:.2e}; shadow mid=bit-exact")
    return dict(r1_max_rf=r1_max_rf, r1_max_q=r1_max_q, r1_mean_q=r1_mean_q, **st_err)


# --------------------------------------------------------------------------- 3. vq2zf bitwise identity vs e82ce57
def part3_vq2zf_bitwise(tmpdir: pathlib.Path) -> None:
    t0 = time.monotonic()
    wb_passes = ["pc_l1", "pc_pool", "pc_d1", "pc_d2", "pc_d3", "pc_l5a", "pc_l5"]
    repo = os.environ.get("VCFG_GIT_DIR", str(ROOT))

    def git_show(rel: str) -> str:
        return subprocess.run(
            ["git", "-C", repo, "show", f"e82ce57:{rel}"],
            capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout

    def sh_arrays(txt: str) -> dict:
        return {m.group(1): m.group(2) for m in re.finditer(r"static const uint32_t cv_(\w+)\[\] = \{(.*?)\};", txt, re.S)}

    sh_old = sh_arrays(git_show("classic/source/canvas_shaders.h"))
    sh_new = sh_arrays((SRC / "canvas_shaders.h").read_text(encoding="utf-8"))
    for name, body in sh_old.items():
        if name not in wb_passes:
            assert sh_new.get(name) == body, f"untouched shader cv_{name} changed vs e82ce57"
    defs_old = dict(re.findall(r"#define (CV_\w+) (\S+)", git_show("classic/source/canvas_plan.h")))
    defs_new = dict(re.findall(r"#define (CV_\w+) (\S+)", (SRC / "canvas_plan.h").read_text(encoding="utf-8")))
    for k in ("CV_POOL_BYTES", "CV_WEIGHT_OFFSET", "CV_WEIGHT_BYTES", "CV_HISTORY_OFFSET",
              "CV_CODE_OFFSET", "CV_DEPTH_A_OFFSET", "CV_DEPTH_B_OFFSET", "CV_PCL_SCRATCH_BYTES"):
        assert defs_old[k] == defs_new[k], (k, defs_old[k], defs_new[k])
    r64 = lambda v: (int(v.rstrip("u")) + 0xFFFF) & ~0xFFFF  # noqa: E731
    assert r64(defs_old["CV_CODE_ALL_BYTES"]) == r64(defs_new["CV_CODE_ALL_BYTES"])
    assert (int(defs_old["CV_CODE_ALL_BYTES"].rstrip("u")) + int(defs_old["CV_CODE_HY_BYTES"].rstrip("u")) + 0xFFFF) & ~0xFFFF == (
           (int(defs_new["CV_CODE_ALL_BYTES"].rstrip("u")) + int(defs_new["CV_CODE_HY_BYTES"].rstrip("u")) + 0xFFFF) & ~0xFFFF)

    sys.path.insert(0, str(ROOT / "tools" / "canvas_equiv"))
    import cpuir
    from equiv import linker

    old_pc_src = git_show("classic/canvas/pcnet.py")

    old_pkg = tmpdir / "old_canvas"
    old_pkg.mkdir(parents=True, exist_ok=True)
    for f_name in ("graph.py", "emit.py", "depth.py", "gmv.py", "pcnet_weights.json"):
        shutil.copy2(CANVAS_DIR / f_name, old_pkg / f_name)
    (old_pkg / "pcnet.py").write_text(old_pc_src, encoding="utf-8")

    def build_wb_side(pkg_dir: pathlib.Path, tag: str, has_pcwb: bool):
        for mod in ("pcnet", "gmv", "depth", "emit", "graph"):
            sys.modules.pop(mod, None)
        sys.path.insert(0, str(pkg_dir))
        try:
            import graph as GR
            GR.FULL_W, GR.FULL_H = 64, 64
            GR.W, GR.H = 16, 16
            import emit as EM
            EM.FULL_W, EM.FULL_H = 64, 64
            EM.QW, EM.QH = 16, 16
            EM.QN = 256
            import pcnet as PC
            PC.FW, PC.FH = 64, 64
            PC.TGX = PC.FW // PC.TW
            PC.EW, PC.EH = 8, 8
            PC.EN = 64
            PC.TENSORS = {
                "h0": ([("h0a", 0, 4), ("h0b", 4, 8)], 256),
                "h1": ([("h1", 0, 12)], 256),
                "e0": ([("e0", 0, 12)], 64),
                "e1": ([("e1", 0, 16)], 64),
                "e2": ([("e2", 0, 16)], 64),
                "u": ([("u", 0, 12)], 64),
            }

            class Buf:
                def __init__(self, offset, size, itemsize=4):
                    self.offset, self.size, self.itemsize = offset, size, itemsize

            buffers = {"reset_flag": Buf(0, 12)}
            idx = {"reset_flag": 0}
            ir_d = tmpdir / f"ir_{tag}"
            ir_d.mkdir(parents=True, exist_ok=True)
            meta = {}
            for name in wb_passes:
                ir = EM.IR(buffers, idx)
                step = dict(name=name, kind=name, gtable=2752, ptable=2912, ztex=2720, zflags=2688, gwide=2896)
                if has_pcwb:
                    step["pcwb"] = 3264
                getattr(PC, name)(ir, step)
                (ir_d / f"{name}.ll").write_text(ir.finish(), encoding="utf-8")
                meta[name] = (ir.gx, ir.gy)
            wb_arr = PC.pack_pc_wb() if has_pcwb else None
        finally:
            sys.path.remove(str(pkg_dir))
            for mod in ("pcnet", "gmv", "depth", "emit", "graph"):
                sys.modules.pop(mod, None)
        dll = cpuir.build_dll(ir_d, wb_passes, tmpdir / f"dll_{tag}", linker(tmpdir))
        return dll, meta, wb_arr

    dll_old, meta_old, _ = build_wb_side(old_pkg, "old", False)
    dll_new, meta_new, wb_vq = build_wb_side(CANVAS_DIR, "new", True)
    assert meta_old == meta_new

    rng = np.random.default_rng(0xC207A)
    h0a_init = rng.standard_normal(256 * 4).astype(np.float16)
    h0b_init = rng.standard_normal(256 * 8).astype(np.float16)
    h0a_init[:8] = np.array([0.0, -0.0, 0.5, -0.5, 4.0, -4.0, 1e-3, -1e-3], dtype=np.float16)

    def run_side(dll_path, wb_arr):
        lib = ctypes.CDLL(str(dll_path))
        lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
        pool = np.zeros(1024 * 1024, dtype=np.uint8)
        ctypes.c_void_p.in_dll(lib, "g_pool").value = pool.ctypes.data
        ctypes.c_uint64.in_dll(lib, "g_pool_bytes").value = pool.nbytes
        table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, "g_table"))
        oob = ctypes.c_uint64.in_dll(lib, "g_oob")
        table[480 // 4:480 // 4 + 4] = [0, 0, 12, 0x27FAC]
        offs = []
        cur = 4096
        sizes = [256 * 4, 256 * 16, 256 * 8, 256 * 8, 256 * 16, 256 * 24,
                 64 * 24, 64 * 32, 64 * 32, 64 * 24, 256 * 8, 256 * 8, 256 * 8, 64]
        for j, sz in enumerate(sizes):
            offs.append((cur, sz))
            table[(2912 + 128 + 16 * j) // 4:(2912 + 128 + 16 * j) // 4 + 4] = [cur, 0, sz, 0x27FAC]
            cur += (sz + 255) & ~255
        if wb_arr is not None:
            pool[cur:cur + wb_arr.nbytes] = wb_arr.view(np.uint8)
            table[3264 // 4:3264 // 4 + 4] = [cur, 0, wb_arr.nbytes, 0x27FAC]
        for j in range(3):
            table[(2912 + 32 * (j + 1)) // 4] = 7 + j
            lib.rt_set_texture(7 + j, pool.ctypes.data + offs[10 + j][0], 16, 16, 16, 2)
        pool[offs[3][0]:offs[3][0] + offs[3][1]] = h0a_init.view(np.uint8)
        pool[offs[4][0]:offs[4][0] + offs[4][1]] = h0b_init.view(np.uint8)
        out_map = {
            "pc_l1": (5, 12, 256),
            "pc_pool": (6, 12, 64),
            "pc_d1": (7, 16, 64),
            "pc_d2": (8, 16, 64),
            "pc_d3": (9, 12, 64),
            "pc_l5a": (5, 12, 256),
        }
        snaps = {}
        for name in wb_passes:
            gx, gy = meta_new[name]
            kptr = ctypes.cast(getattr(lib, "k_" + name), ctypes.c_void_p).value
            assert lib.rt_run(kptr, gx, gy, 0) == 0 and oob.value == 0, name
            if name == "pc_l5":
                snaps[name] = np.concatenate([pool[offs[10 + j][0]:offs[10 + j][0] + offs[10 + j][1]].view(np.uint16)
                                              for j in range(3)])
            else:
                bi, ch, nn = out_map[name]
                raw_u16 = pool[offs[bi][0]:offs[bi][0] + offs[bi][1]].view(np.uint16).copy()
                if wb_arr is not None:
                    raw_u16 = raw_u16.reshape(ch // 4, nn, 4).transpose(0, 2, 1).reshape(ch, nn)
                else:
                    raw_u16 = raw_u16.reshape(ch, nn)
                snaps[name] = raw_u16
        return snaps

    s_old = run_side(dll_old, None)
    s_new = run_side(dll_new, wb_vq)
    for name in wb_passes:
        assert np.array_equal(s_old[name], s_new[name]), f"{name}: bit mismatch vs e82ce57"
    dt = time.monotonic() - t0
    print(f"[3/4] PASS ({dt:.2f}s): vq2zf bitwise identity vs e82ce57 (0 bit diffs across {len(wb_passes)} WB passes, "
          f"all other shaders & pool sizes identical)")


# --------------------------------------------------------------------------- 4. Host C runtime & budget test
C_HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char c2_flag_path[512];
static char c2_r1_path[512];
static char c2_bic_path[512];
#define CV_C2_FILE c2_flag_path
#define CV_C2_R1_FILE c2_r1_path
#define CV_C2_BIC_FILE c2_bic_path

static uint32_t r1_open_count = 0;
static int hib_on_r1_chunk = 0;
static int g_mem_hibernating = 0;
static FILE *counting_fopen(const char *path, const char *mode) {
    if (strcmp(path, c2_r1_path) == 0) r1_open_count++;
    return fopen(path, mode);
}
static size_t hook_fread(void *ptr, size_t size, size_t nmemb, FILE *stream) {
    size_t r = fread(ptr, size, nmemb, stream);
    if (hib_on_r1_chunk && size * nmemb == 16384u) {
        hib_on_r1_chunk = 0;
        __atomic_store_n(&g_mem_hibernating, 1, __ATOMIC_SEQ_CST);
    }
    return r;
}
#define fopen counting_fopen
#define fread hook_fread

#define GV_HAS_TRUST 1
#define GV_HAS_WIDE 1
#define GV_HAS_FIT 1
#define GV_MV_QUIET_MAX 120u

#include "canvas_plan.h"
#define GPU_SZ 0x20000u
#define SLOT0 0x1000u
#define SLOT_SZ 0x1000u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)

static uint32_t g_t_dfmt = 10u;
static int g_t_is_neo, g_t6_bit_override = -1, g_is_neo;
static int g_canvas_mode = 1, fail_wait = 0;
static uint32_t g_hud_packed = 0x00007f1au;
static uint32_t g_bw = 1920, g_bh = 1080, g_gpu_sz = GPU_SZ;
static size_t g_pre_size = 0xa00000u, g_pre_work_sz = CV_POOL_BYTES;
static _Alignas(256) uint8_t work[CV_POOL_BYTES], work2[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];
static uint8_t *g_gpu = gpu, *g_work = work;
static void *g_pre_work = work;
static uint64_t simulated_us = 1000000ull;

static void lg(const char *msg, ...) { (void)msg; }
static uint64_t sceKernelGetProcessTime(void) { return simulated_us += 500u; }
static uint64_t sceKernelGetDirectMemorySize(void) { return 0x10000000u; }
static void sceKernelUsleep(unsigned n) { simulated_us += n; }
static void *alloc_dm_range(long a, long b, size_t n, size_t align, int type, long *phys) {
    (void)a; (void)b; (void)align; (void)type; *phys = 1;
    return n == sizeof(ctl) ? ctl : NULL;
}
static void free_dm_block(void **p, long *a, size_t *b, const char *tag) {
    (void)tag; *p = NULL; *a = 0; *b = 0;
}

static int zfg_mode = 0, mvfg_mode = 0, mvfg_trust = 1, wide_mode = 0;
static uint32_t mvfg_gen_cur = 4u, fit_calls = 0, mv_good_calls = 0;
static int gv_zfg_on(void) { return zfg_mode; }
static int gv_zfg_target(uint32_t t[8], uint64_t *a, uint32_t *bytes, int *rev, uint32_t *gen) {
    if (!zfg_mode) return 0;
    for (unsigned i = 0; i < 8; i++) t[i] = 0x5a000000u + i;
    *a = 0x8a2710000ull; *bytes = 2048u * 1152u * 4u; *rev = 1; *gen = 2;
    return 1;
}
static void gv_zfg_invalid(uint32_t gen) {}
static void gv_zfg_good(void) {}
static int gv_mvfg_on(void) { return mvfg_mode; }
static int gv_mvfg_target(uint32_t t[8], uint64_t *a, uint32_t *bytes, uint32_t *gen, float *scale) {
    if (!mvfg_mode) return 0;
    for (unsigned i = 0; i < 8; i++) t[i] = 0x6b000000u + i;
    t[2] = (1919u) | (1079u << 14);
    *a = 0x8c2610000ull; *bytes = 1920u * 1088u * 4u; *gen = mvfg_gen_cur; *scale = 1.f;
    return 1;
}
static void gv_mvfg_invalid(void) { mvfg_mode = 0; }
static void gv_mvfg_invalid_gen(uint32_t gen) { if (gen == mvfg_gen_cur) mvfg_mode = 0; }
static void gv_mvfg_good(void) { mv_good_calls++; mvfg_trust = 1; }
static int gv_mvfg_seeded(void) { return 0; }
static int gv_mvfg_trusted(uint32_t gen) { (void)gen; return mvfg_trust; }
static int gv_mvfg_moving(const float *st) { (void)st; return 1; }
static void gv_mvfg_window(uint32_t sh, uint32_t g, uint32_t n, uint32_t b, uint32_t q) {
    (void)sh; (void)g; (void)n; (void)b; (void)q;
}
static int gv_wide_on(void) { return wide_mode; }
static int gv_mvfg_wide(float wd[4]) {
    if (!wide_mode) return 0;
    wd[0] = -64.f; wd[1] = -64.f; wd[2] = 32.f; wd[3] = 32.f;
    return 1;
}
static int gv_mvfg_wide_strict(void) { return 0; }
static int gv_mvfg_check_wide(const float *st) { (void)st; return 0; }
static uint32_t gv_mvfg_drop_limit(void) { return 6u; }
static void gv_mvfg_wide_note(uint32_t g, uint32_t n, uint32_t b) { (void)g; (void)n; (void)b; }
static void gv_mvfg_fit(const float *st, uint32_t gen) { (void)st; (void)gen; fit_calls++; }

static int g_ngame = 2, g_runtime_2buf = 0, g_mbase = 15, g_dm_no_flex = 0;
static char g_title_id[16] = "CUSA05571";
static uint32_t g_flip_ring_hist[8], g_flip_ring_cnt = 0;
static uint64_t g_buf[16];
static size_t cv_pool_need(void);
static int32_t insert_wait_flip_done(uint32_t *p, unsigned n, int32_t handle, uint32_t idx) {
    if (fail_wait || n != 7 || handle != 1 || idx != 15) return -1;
    p[0] = PKT3(0x10, 6, 0);
    for (unsigned i = 1; i < 7; i++) p[i] = 0;
    return 0;
}
"""

C_MAIN = r"""
#include "canvas_live.h"
static _Alignas(256) uint8_t flex_buf[CV_LITE_FLEX_BYTES];
static _Alignas(256) uint8_t np_weights[CV_HISTORY_OFFSET - CV_WEIGHT_OFFSET];
#define CHECK(x) do { if (!(x)) { printf("C2 runtime check failed at line %d: %s\n", __LINE__, #x); return 1; } } while (0)

static size_t cv_pool_need(void) {
    return g_cv_lite == 1 ? CV_LITE_POOL_HIST : g_cv_lite == 2 ? CV_LITE_POOL_RING :
           g_cv_lite == 3 ? CV_PCL_POOL_HY : g_cv_lite == 4 ? CV_PCL_POOL_RING : CV_POOL_BYTES;
}

static void reset_c2_test(void) {
    cv_initialized_pool = NULL;
    cv_initialized_flex = NULL;
    cv_pending_seq = 0;
    cv_label = NULL;
    cv_c2_state = 0;
    cv_c2_r1_ok = cv_c2_r1_np = cv_c2_r1_need = cv_c2_loading = 0;
    cv_c2_bic_init = 0;
    cv_c2_bic_t = 0;
    cv_c2_bic = 0;
    cv_c2_pend = cv_c2_prev = cv_c2_warm = cv_c2_used = cv_c2_cold_n = 0;
    cv_c2_logged = cv_c2_bic_logged = 2u;
    cv_need_cold = 1;
    g_mem_hibernating = 0;
}

static void seed_plausible_depth(uint32_t slot_off) {
    uint16_t *z = (uint16_t *)cv_ptr(slot_off);
    for (uint32_t j = 0; j < 64u; ++j) {
        uint32_t x = 7u + (j & 7u) * 59u, y = 5u + (j >> 3) * 33u;
        z[y * 480u + x] = (uint16_t)(0x3400u + (j % 5u) * 0x0100u);   /* finite halfs in (0, 1) */
    }
}

static void seed_gmv_stats(int good) {
    float *st = (float *)(g_work + CV_O(GMV_STATS));
    for (uint32_t j = 0; j < 64u; ++j) {
        st[4u * j + 0u] = good ? 0.02f : 0.25f;
        st[4u * j + 1u] = 0.12f;
        st[4u * j + 2u] = 8.0f;
        st[4u * j + 3u] = 0.5f;
    }
}

static void finish_gpu(uint32_t seq, float reset) {
    volatile uint64_t *t = (volatile uint64_t *)(cv_ctl + cv_pending_slot * CV_SLOT_BYTES + CV_STAMPS);
    for (unsigned i = 0; i <= CV_COUNT; i++) t[i] = 1000u + 100u * i;
    t[CV_COUNT + 1u] = t[cv_pend_wait] + 10u;
    *(float *)(g_work + CV_O(RESET)) = reset;
    *cv_label = seq;
}

static uint32_t count_dispatches(const uint32_t *d, uint32_t n, uint64_t *target_code, uint32_t k_target) {
    uint32_t off = 0, k = 0;
    while (off < n - 64u) {
        uint32_t hdr = d[off], op = (hdr >> 8) & 255u;
        if (op == 0x76u && d[off + 1] == 0x20Cu) {
            if (k == k_target && target_code)
                *target_code = ((uint64_t)d[off + 3] << 40) | ((uint64_t)d[off + 2] << 8);
            k++;
        }
        off += ((hdr >> 16) & 0x3fffu) + 2u;
    }
    return k;
}

static void write_text(const char *p, const char *s) {
    FILE *f = fopen(p, "wb");
    if (f) { fwrite(s, 1, strlen(s), f); fclose(f); }
}

int main(int argc, char **argv) {
    CHECK(argc == 4);
    snprintf(c2_flag_path, sizeof(c2_flag_path), "%s", argv[1]);
    snprintf(c2_r1_path, sizeof(c2_r1_path), "%s", argv[2]);
    snprintf(c2_bic_path, sizeof(c2_bic_path), "%s", argv[3]);

    CHECK(CV_POOL_BYTES == 24838144u && CV_LITE_FLEX_BYTES == 5177344u && CV_TABLE_BYTES <= 4096u);
    CHECK(CV_C2 == 1u && CV_C2_COUNT == 100u && CV_C2_WAIT == 98u && cv_c2_order[CV_C2_COUNT - 1u] == CV_RETAIN_PASS);
    CHECK(cv_c2_shadow_build() && cv_c2_sh_count == 105u && cv_c2_sh_wait == 103u && cv_c2_sh_order[104] == CV_RETAIN_PASS);

    uint32_t tail[64] = { PKT3(0x10, 63, 0) }, *dcb = NULL;
    uint64_t b = 0x123400000ull, mid = 0x125000000ull, code_a = 0;
    uint32_t seq = 1;

    /* 1. No flag file: c2_r1.fp16 is never opened (neither flip nor io), base 89-pass order runs */
    remove(c2_flag_path); remove(c2_bic_path);
    zfg_mode = 1; r1_open_count = 0;
    reset_c2_test();
    seed_plausible_depth(CV_DEPTH_A_OFFSET);
    uint32_t n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 0 && cv_pend_order == NULL && cv_pend_count == CV_BASE_COUNT);
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    CHECK(r1_open_count == 0 && !canvas_c2_active());

    /* 2. Flag lists another title (CUSA99999): still off, r1_open_count == 0 */
    write_text(c2_flag_path, "CUSA99999\n");
    reset_c2_test();
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 0 && cv_pend_order == NULL);
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    CHECK(r1_open_count == 0 && !canvas_c2_active());

    /* 3. Flag lists CUSA05571, R1 file truncated: flip thread opens 0 files; bb_io detects bad size & stays on base */
    write_text(c2_flag_path, "CUSA05571\n");
    write_text(c2_r1_path, "short");
    r1_open_count = 0;
    reset_c2_test();
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 0u && !canvas_c2_active() && cv_pend_order == NULL);
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    CHECK(r1_open_count == 1u && !canvas_c2_active() && cv_c2_state == -1);
    CHECK(memcmp(work + CV_WEIGHT_OFFSET, cv_weights, 64) == 0);

    /* 4. Valid 4,827,520-byte R1 file: flip thread NEVER reads disk; normal base canvas runs until bb_io finishes */
    {
        FILE *rf = fopen(c2_r1_path, "wb");
        CHECK(rf != NULL);
        uint8_t pat[4096];
        for (size_t i = 0; i < sizeof(pat); i++) pat[i] = (uint8_t)((i * 37u + 0x5Au) & 0xFFu);
        size_t rem = CV_WEIGHT_BYTES;
        while (rem > 0) {
            size_t wr = rem > sizeof(pat) ? sizeof(pat) : rem;
            CHECK(fwrite(pat, 1, wr, rf) == wr);
            rem -= wr;
        }
        fclose(rf);
    }
    r1_open_count = 0;
    reset_c2_test();
    /* Frame before bb_io runs: 0 disk reads on flip thread, base canvas runs on cv_weights */
    seed_plausible_depth(CV_DEPTH_A_OFFSET);
    seed_plausible_depth(CV_DEPTH_B_OFFSET);
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 0u && !canvas_c2_active() && cv_pend_order == NULL);
    CHECK(memcmp(work + CV_WEIGHT_OFFSET, cv_weights, 64) == 0);
    finish_gpu(seq++, 0.f);

    /* Simulate hibernation interrupting bb_io mid-stream: yields within 16 KB without disabling C2 */
    hib_on_r1_chunk = 1;
    canvas_c2_io_tick();
    CHECK(r1_open_count == 1u && !canvas_c2_active() && cv_c2_state == 1 && cv_c2_loading == 0u);
    CHECK(cv_initialized_pool == NULL && !canvas_release_blocked());
    g_mem_hibernating = 0;
    /* Flip thread re-stages cv_weights with 0 disk reads, then bb_io completes load cleanly */
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 1u && !canvas_c2_active() && cv_pend_order == NULL);
    finish_gpu(seq++, 0.f);

    /* While cv_c2_loading == 1, canvas_release_blocked() == 1 and canvas_build() returns 0 immediately */
    cv_c2_loading = 1u;
    CHECK(canvas_release_blocked() == 1);
    CHECK(canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail) == 0u);
    cv_c2_loading = 0u;

    canvas_c2_io_tick();
    CHECK(r1_open_count == 2u && canvas_c2_active() && work[CV_WEIGHT_OFFSET] == 0x5Au);
    CHECK(cv_c2_bic == 0u);   /* default MUST be bilinear */

    /* Poison qfp_by at CV_DEPTH_A_OFFSET with NaNs: C2 suppresses zread outside shadow */
    memset(work + CV_DEPTH_A_OFFSET, 0xFF, 4096);
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    uint32_t *t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    uint32_t *pf = t + CV_PTABLE / 4u;
    CHECK(n > 0 && r1_open_count == 2u && cv_pend_order == cv_c2_order && cv_pend_count == CV_C2_COUNT);
    CHECK(pf[0] == 1u && (pf[1] & 4u) == 0u && cv_zpend_read == 0u && cv_mvg_zread == 1u);
    finish_gpu(seq++, 0.f);

    /* Warm frame (pf[0] == 0, bilinear) */
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    pf = t + CV_PTABLE / 4u;
    CHECK(n > 0 && cv_pend_order == cv_c2_order && pf[0] == 0u && (pf[1] & 4u) == 0u);
    finish_gpu(seq++, 0.f);

    /* 5. shadow == 1 (unconfirmed wide target on CUSA05571): C2 stays WARM on cv_c2_sh_order with 0 weight swaps! */
    mvfg_mode = 1; mvfg_trust = 0; wide_mode = 1; fit_calls = 0;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    pf = t + CV_PTABLE / 4u;
    CHECK(n > 0 && r1_open_count == 2u);
    CHECK(cv_pend_order == cv_c2_sh_order && cv_pend_count == 105u && cv_pend_wait == 103u);
    CHECK(pf[0] == 0u && t[60] == 0u && t[61] == 0u);   /* C2 stays WARM entering shadow! */
    CHECK(cv_zpend_read == 1u && cv_zpend_slot == cv_buffer[CV_C2_SH_ZBUF_INDEX].offset && cv_mvg_shadow == 1u);
    CHECK(t[CV_BUFFER_BASE / 4u + CV_C2_SH_GUIDE_INDEX * 4u + 2u] == 0u);   /* edge_guide4 V# size == 0 */
    /* Verify wide gmv_splat_w is dispatched at the splat slot in cv_c2_sh_order */
    uint32_t k_splat = 0;
    while (k_splat < cv_c2_sh_count && cv_c2_sh_order[k_splat] != cv_passw[0].of) k_splat++;
    CHECK(k_splat < cv_c2_sh_count && count_dispatches(dcb, n, &code_a, k_splat) == 105u);
    CHECK(code_a == (uint64_t)(uintptr_t)g_work + CV_CODE_OFFSET + cv_passw[0].offset);
    seed_plausible_depth(cv_zpend_slot);
    seed_gmv_stats(0);   /* unconfirmed hypothesis fails once, shadow stays active */
    finish_gpu(seq++, 0.f);

    /* Suppose gvwalk drops unconfirmed candidate (mvfg_mode -> 0): C2 stays WARM exiting shadow! */
    mvfg_mode = 0;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(fit_calls == 1u);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    pf = t + CV_PTABLE / 4u;
    CHECK(n > 0 && cv_pend_order == cv_c2_order && pf[0] == 0u && t[60] == 0u);
    finish_gpu(seq++, 0.f);

    /* Re-enter shadow == 1, pass check -> gv_mvfg_good confirms target -> clean transition to cv_mv_order then vq2zf */
    mvfg_mode = 1; mvfg_trust = 0; wide_mode = 0; mv_good_calls = 0;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && cv_pend_order == cv_c2_sh_order);
    seed_plausible_depth(cv_zpend_slot);
    seed_gmv_stats(1);
    finish_gpu(seq++, 0.f);

    /* Harvest just confirmed target (mvfg_trust == 1): this frame takes cv_mv_order with zuse == 0 (c2prev == 1) */
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(mv_good_calls == 1u && mvfg_trust == 1);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    CHECK(n > 0 && cv_pend_order == cv_mv_order && t[60] == 1u && t[CV_ZFLAGS / 4u + 1u] == 0u);
    seed_plausible_depth(cv_zpend_slot);
    seed_gmv_stats(1);
    finish_gpu(seq++, 0.f);

    /* Next confirmed mv frame has valid A vectors + depth A -> dispatches cv_pc_order (vq2zf with pc_wb_vq) */
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    CHECK(n > 0 && cv_pend_order == cv_pc_order);
    uint64_t wb_va = (uint64_t)t[CV_PC_WB / 4u] | ((uint64_t)(t[CV_PC_WB / 4u + 1u] & 0xFFFFu) << 32);
    CHECK(wb_va == cv_pc_wb_addr(CV_PC_WB_VQ_OFFSET));
    seed_plausible_depth(cv_zpend_slot);
    seed_gmv_stats(1);
    finish_gpu(seq++, 0.f);

    /* Game vectors disappear -> back to cold C2, still 0 disk re-reads */
    mvfg_mode = 0;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    pf = t + CV_PTABLE / 4u;
    CHECK(n > 0 && r1_open_count == 2u && cv_pend_order == cv_c2_order && pf[0] == 1u);
    finish_gpu(seq++, 0.f);

    /* Toggle bicubic live via c2_bic + canvas_c2_io_tick */
    write_text(c2_bic_path, "1\n");
    simulated_us += 3000000ull;
    canvas_c2_io_tick();
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    t = (uint32_t *)(ctl + (seq % 4u) * CV_SLOT_BYTES);
    pf = t + CV_PTABLE / 4u;
    CHECK(n > 0 && pf[0] == 0u && (pf[1] & 4u) == 4u);
    finish_gpu(seq++, 0.f);
    remove(c2_bic_path);

    /* 6a. Full DM pool without netpool: hibernate_work_dm frees g_pre_work -> wake runs base canvas (0 flip I/O),
           then bb_io re-reads c2_r1.fp16 in the background (+0 B extra memory) */
    canvas_forget_pool();
    g_work = work2; g_pre_work = work2;
    uint32_t opens_before = r1_open_count;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == opens_before && !canvas_c2_active() && cv_pend_order == NULL);
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    CHECK(r1_open_count == opens_before + 1u && canvas_c2_active());
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && cv_pend_order == cv_c2_order);
    finish_gpu(seq++, 0.f);

    /* 6b. Lite 1 / NP_FIT_HIST (g_cv_flex kept across hibernate_work_dm) + 720p: 0 disk re-reads on wake! */
    g_work = work; g_pre_work = work;
    g_cv_lite = 1; g_cv_720 = 1; g_cv_flex = flex_buf;
    g_cv_np = CV_NP_HISTORY; g_cv_np_base[2] = (uint64_t)(uintptr_t)(work + CV_HISTORY_OFFSET);
    g_pre_work_sz = CV_LITE_POOL_HIST;
    reset_c2_test();
    r1_open_count = 0;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 0u && !canvas_c2_active());
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    CHECK(r1_open_count == 1u && canvas_c2_active());
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && cv_pend_order == cv_c2_order);
    CHECK(count_dispatches(dcb, n, &code_a, CV_C2_WAIT) == CV_C2_COUNT && code_a == cv_addr(CV_CODE_OFFSET) + cv_pass720[3].offset);
    finish_gpu(seq++, 0.f);

    /* Simulate hibernate_work_dm freeing and reallocating DirectMemory g_work while g_cv_flex stays intact */
    canvas_forget_pool();
    g_work = work2; g_pre_work = work2;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 1u && canvas_c2_active() && cv_pend_order == cv_c2_order);
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    CHECK(r1_open_count == 1u);   /* ZERO re-reads after hibernate_work_dm! */

    /* 6c. Netpool CV_NP_WEIGHTS staged on bb_np: active from frame 1 and survives hibernate_work_dm with 0 re-reads */
    g_cv_lite = 0; g_cv_720 = 0; g_cv_flex = NULL;
    canvas_forget_pool();
    g_work = work; g_pre_work = work; g_pre_work_sz = CV_POOL_BYTES;
    g_cv_np = CV_NP_WEIGHTS; g_cv_np_staged = CV_NP_WEIGHTS;
    g_cv_np_base[1] = (uint64_t)(uintptr_t)np_weights;
    reset_c2_test();
    r1_open_count = 0;
    canvas_stage_weights(np_weights);   /* runs once on bb_np before pool publish */
    CHECK(r1_open_count == 1u && canvas_c2_active());
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 1u && cv_pend_order == cv_c2_order);
    finish_gpu(seq++, 0.f);
    canvas_forget_pool();
    g_work = work2; g_pre_work = work2;
    n = canvas_build(&dcb, b, mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && r1_open_count == 1u && cv_pend_order == cv_c2_order);
    finish_gpu(seq++, 0.f);

    /* 7. Lite 2 ring: drops retain_b (99 dispatches; 104 in C2 shadow) */
    g_cv_np = 0; g_cv_np_staged = 0;
    g_cv_lite = 2; g_cv_flex = flex_buf; g_pre_work_sz = CV_LITE_POOL_RING;
    g_ngame = 3;
    for (unsigned r = 0; r < 8u; r++) { g_buf[r % 3u] = 0x140000000ull + r * 0x1000000ull; g_flip_ring_hist[r] = r % 3u; }
    g_flip_ring_cnt = 8u;
    reset_c2_test();
    n = canvas_build(&dcb, g_buf[1], mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    finish_gpu(seq++, 0.f);
    canvas_c2_io_tick();
    n = canvas_build(&dcb, g_buf[2], mid, 1920, 8, seq % 4u, seq, 33333, 1, 1, 15, tail);
    CHECK(n > 0 && cv_pend_count == CV_C2_COUNT - 1u && count_dispatches(dcb, n, NULL, 0) == CV_C2_COUNT - 1u);
    finish_gpu(seq++, 0.f);

    g_cv_lite = 0; g_cv_flex = NULL;
    canvas_close();
    CHECK(cv_initialized_flex == NULL && !canvas_c2_active());
    return 0;
}
"""


def part4_runtime_and_budgets(tmpdir: pathlib.Path) -> None:
    t0 = time.monotonic()
    plan_txt = (SRC / "canvas_plan.h").read_text(encoding="utf-8")
    pass_re = r'\{ "(\w+)", cv_\w+, (\d+)u, (0x[0-9a-f]+)u, (0x[0-9a-f]+)u,'
    entries = re.findall(pass_re, plan_txt)
    assert len(entries) == 127, len(entries)
    for name, nbytes, r1_s, r2_s in entries:
        r1, r2 = int(r1_s, 16), int(r2_s, 16)
        vgpr_gran = r1 & 0x3F
        sgpr_gran = (r1 >> 6) & 0xF
        scratch_en = (r2 >> 5) & 1
        assert vgpr_gran <= 15, (name, vgpr_gran)
        assert sgpr_gran <= 12, (name, sgpr_gran)
        assert scratch_en == 0, (name, r2_s)

    main_txt = (SRC / "main.c").read_text(encoding="utf-8")
    desc_txt = (SRC / "fg8_table.h").read_text(encoding="utf-8")

    def macro(mname: str) -> str:
        lines = main_txt.splitlines()
        i = next(i for i, ln in enumerate(lines) if ln.startswith("#define " + mname + "("))
        out = [lines[i]]
        while out[-1].endswith("\\"):
            i += 1
            out.append(lines[i])
        return "\n".join(out) + "\n"

    c_code = (
        macro("PKT3")
        + C_HARNESS
        + desc_txt[desc_txt.index("static inline void make_t_ex"):desc_txt.index("static inline void fill_pcopy8_table")]
        + macro("PASS_BARRIER")
        + macro("SET_PASS")
        + C_MAIN
    )
    c_src = tmpdir / "test_c2_rt.c"
    c_bin = tmpdir / "test_c2_rt"
    c_src.write_text(c_code, encoding="utf-8")
    cc = host_cc()
    subprocess.run([cc, "-O1", "-Wall", "-Wextra", "-Wno-unused-function", "-I", str(SRC), str(c_src), "-o", str(c_bin)], check=True)
    subprocess.run([str(c_bin), str(tmpdir / "c2_nonvec"), str(tmpdir / "c2_r1.fp16"), str(tmpdir / "c2_bic")], check=True)
    dt = time.monotonic() - t0
    print(f"[4/4] PASS ({dt:.2f}s): canvas_live.h host runtime (0 flip disk I/O, shadow C2 warm, hibernate 0 re-read) "
          f"+ all 127 shader budgets verified")


def main() -> None:
    t_start = time.monotonic()
    nonvec_dir = find_nonvec_dir()
    with tempfile.TemporaryDirectory() as td:
        tmpdir = pathlib.Path(td)
        _, np_refs = part1_numpy_vs_c2ref(nonvec_dir)
        part2_shaders_vs_c2ref(nonvec_dir, np_refs, tmpdir)
        part3_vq2zf_bitwise(tmpdir)
        part4_runtime_and_budgets(tmpdir)
    total = time.monotonic() - t_start
    assert total < 60.0, f"test_c2port exceeded 60s budget: {total:.2f}s"
    print(f"test_c2port: ALL PASSED in {total:.2f}s (< 60s)")


if __name__ == "__main__":
    main()
