#!/usr/bin/env python3
"""EGOMO Stage A offline evaluation on real console data (CUSA05571 1080p + 160x90, CUSA00207 160x90).
Uses the exact C solver classic/source/egomo.h compiled with clang + lld, no ViewProj matrix search.
"""
import argparse, ctypes, json, math, os, pathlib, subprocess, sys, tempfile, time

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "classic" / "source"
SCAN_DEFAULT = pathlib.Path("E:/ngfg/port/scan")
for p in [str(ROOT / "tools"), "E:/ngfg/work/depthmv/venv/Lib/site-packages",
          "E:/ngfg/work/pcport/tools/depth_eval", "E:/ngfg/work/pcport/tools/pcnet_port",
          "E:/ngfg/work/pcnet", "E:/ngfg/work/camdepth"]:
    if pathlib.Path(p).exists() and p not in sys.path:
        sys.path.append(p)

import numpy as np
import cv2
import torch
import torch.nn.functional as F
import evpack_read as er
import profile_read as pr

DEV = "cuda" if torch.cuda.is_available() else "cpu"


class EgoSamp(ctypes.Structure):
    _fields_ = [("u", ctypes.c_float), ("v", ctypes.c_float),
                ("rho", ctypes.c_float), ("w", ctypes.c_float)]


class EgoPose(ctypes.Structure):
    _fields_ = [("R", ctypes.c_float * 9), ("t", ctypes.c_float * 3),
                ("fx", ctypes.c_float), ("fy", ctypes.c_float),
                ("inl", ctypes.c_float), ("ok", ctypes.c_uint32)]


def build_c_solver(work_dir: pathlib.Path):
    llvm = pathlib.Path(json.loads((ROOT / "config.json").read_text())["llvm_bin"])
    c_src = work_dir / "ego_wrap.c"
    obj = work_dir / "ego_wrap.obj"
    dll = work_dir / "ego_wrap.dll"
    c_src.write_text(r'''
#include <stdint.h>
#include <stddef.h>
int _fltused = 0;
void *memset(void *d, int c, size_t n) {
    uint8_t *p = (uint8_t *)d;
    for (size_t i = 0; i < n; ++i) p[i] = (uint8_t)c;
    return d;
}
void *memcpy(void *d, const void *s, size_t n) {
    uint8_t *p = (uint8_t *)d;
    const uint8_t *q = (const uint8_t *)s;
    for (size_t i = 0; i < n; ++i) p[i] = q[i];
    return d;
}
#include "egomo.h"

int __stdcall _DllMainCRTStartup(void *h, uint32_t r, void *p)
{
    (void)h; (void)r; (void)p;
    return 1;
}

__declspec(dllexport) int run_ego(const ego_samp_t *samp, float hfov_deg, int auto_fov,
                                  ego_pose_t *out)
{
    static ego_pt_t pts[EGO_N];
    static float scratch[EGO_N];
    if (!auto_fov) {
        float fx = 1.0f, fy = 1.0f;
        ego_fx_fy_from_hfov(hfov_deg, &fx, &fy);
        double sc = 0.0;
        return egomo_fit_pose_cpu(samp, fx, fy, pts, scratch, out, &sc);
    }
    double best_sc = 1e9;
    ego_pose_t best_p = {0};
    const float fovs[5] = { 55.0f, 70.0f, 82.0f, 92.0f, 105.0f };
    for (int k = 0; k < 5; ++k) {
        float fx = 1.0f, fy = 1.0f;
        ego_fx_fy_from_hfov(fovs[k], &fx, &fy);
        ego_pose_t cand;
        double sc = 1e9;
        egomo_fit_pose_cpu(samp, fx, fy, pts, scratch, &cand, &sc);
        if (cand.ok && sc < best_sc) {
            best_sc = sc;
            best_p = cand;
        }
    }
    *out = best_p;
    return (int)out->ok;
}
''', encoding="ascii")
    subprocess.run([
        str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O2", "-fno-builtin",
        "-I", str(SRC), "-c", str(c_src), "-o", str(obj)
    ], check=True)
    subprocess.run([
        str(llvm / "ld.lld.exe"), "-flavor", "link", "/dll", "/noentry",
        "/export:run_ego", f"/out:{dll}", str(obj)
    ], check=True)
    return ctypes.CDLL(str(dll))


def tg(a):
    return torch.from_numpy(np.ascontiguousarray(a)).to(DEV)


def luma(img):
    return 0.299 * img[0] + 0.587 * img[1] + 0.114 * img[2]


def warp(img, v):
    _, h, w = img.shape
    y, x = torch.meshgrid(torch.arange(h, device=DEV, dtype=torch.float32),
                          torch.arange(w, device=DEV, dtype=torch.float32), indexing="ij")
    g = torch.stack(((x + v[0] + 0.5) * (2.0 / w) - 1.0,
                     (y + v[1] + 0.5) * (2.0 / h) - 1.0), -1)[None]
    return F.grid_sample(img[None], g, mode="bilinear", padding_mode="border", align_corners=False)[0]


@torch.no_grad()
def gpu_like_bm_80x45(A, B, z_raw, zrev=True, r16=16):
    a4 = F.avg_pool2d(luma(A)[None, None], 4)[0, 0]
    b4 = F.avg_pool2d(luma(B)[None, None], 4)[0, 0]
    a8, b8 = F.avg_pool2d(a4[None, None], 2)[0, 0], F.avg_pool2d(b4[None, None], 2)[0, 0]
    a16, b16 = F.avg_pool2d(a8[None, None], 2)[0, 0], F.avg_pool2d(b8[None, None], 2)[0, 0]

    iy, ix = torch.meshgrid(torch.arange(45, device=DEV), torch.arange(80, device=DEV), indexing="ij")
    X = (ix * 24 + 12).reshape(-1).float()
    Y = (iy * 24 + 12).reshape(-1).float()

    def search_level(b, a, cx, cy, vx, vy, half, r):
        h, w = b.shape
        o = torch.arange(-half + 1, half + 1, device=DEV)
        by = (cy[:, None, None] + o[None, :, None]).clamp(0, h - 1)
        bx = (cx[:, None, None] + o[None, None, :]).clamp(0, w - 1)
        bb = b[by, bx]
        rr = torch.arange(-r, r + 1, device=DEV)
        dy, dx = torch.meshgrid(rr, rr, indexing="ij")
        dx, dy = dx.reshape(-1), dy.reshape(-1)
        K = dx.numel()
        sad = torch.empty((cx.numel(), K), dtype=torch.float32, device=DEV)
        for s0 in range(0, K, 128):
            s1 = min(K, s0 + 128)
            dxs, dys = dx[s0:s1], dy[s0:s1]
            ay = (by[:, None] + vy[:, None, None, None] + dys[None, :, None, None]).clamp(0, h - 1)
            ax = (bx[:, None] + vx[:, None, None, None] + dxs[None, :, None, None]).clamp(0, w - 1)
            inb = ((cy[:, None] + vy[:, None] + dys[None, :]) >= half) & \
                  ((cy[:, None] + vy[:, None] + dys[None, :]) < h - half) & \
                  ((cx[:, None] + vx[:, None] + dxs[None, :]) >= half) & \
                  ((cx[:, None] + vx[:, None] + dxs[None, :]) < w - half)
            c = (a[ay, ax] - bb[:, None]).abs().mean((2, 3))
            sad[:, s0:s1] = torch.where(inb, c, torch.full_like(c, 9.0))
        j = sad.argmin(1)
        return vx + dx[j], vy + dy[j], sad, dx, dy, j

    hh, ww = b16.shape
    best_g, bo = 9e9, (0, 0)
    for gy in range(-12, 13, 2):
        for gx in range(-20, 21, 2):
            y0, y1 = max(0, -gy), min(hh, hh - gy)
            x0, x1 = max(0, -gx), min(ww, ww - gx)
            c = float((b16[y0:y1, x0:x1] - a16[y0 + gy:y1 + gy, x0 + gx:x1 + gx]).abs().mean())
            if c < best_g:
                best_g, bo = c, (gx, gy)

    vx = torch.full((3600,), bo[0], dtype=torch.long, device=DEV)
    vy = torch.full((3600,), bo[1], dtype=torch.long, device=DEV)
    vx, vy, sad16, dx16, dy16, j16 = search_level(b16, a16, (X / 16).long(), (Y / 16).long(), vx, vy, 4, r16)
    srt = sad16.sort(1).values
    peak = srt[:, 4:10].mean(1) / srt[:, 0].clamp_min(1e-4)
    hit_border = (dx16[j16].abs() >= r16) | (dy16[j16].abs() >= r16)

    vx, vy, _, _, _, _ = search_level(b8, a8, (X / 8).long(), (Y / 8).long(), vx * 2, vy * 2, 4, 2)
    vx, vy, sad4, dx4, dy4, j4 = search_level(b4, a4, (X / 4).long(), (Y / 4).long(), vx * 2, vy * 2, 4, 2)

    jx, jy = dx4[j4], dy4[j4]
    def at4(ox, oy):
        jj = ((jy + oy + 2).clamp(0, 4)) * 5 + (jx + ox + 2).clamp(0, 4)
        return sad4.gather(1, jj[:, None])[:, 0]
    c0, xm, xp, ym, yp = at4(0, 0), at4(-1, 0), at4(1, 0), at4(0, -1), at4(0, 1)
    sx = torch.where(jx.abs() < 2, (xm - xp) / (2 * (xm - 2 * c0 + xp)).clamp_min(1e-5), torch.zeros_like(c0)).clamp(-0.5, 0.5)
    sy = torch.where(jy.abs() < 2, (ym - yp) / (2 * (ym - 2 * c0 + yp)).clamp_min(1e-5), torch.zeros_like(c0)).clamp(-0.5, 0.5)
    u = (vx.float() + sx) * 4.0
    v = (vy.float() + sy) * 4.0

    gx_ = (b4[:, 1:] - b4[:, :-1]).abs()
    gy_ = (b4[1:, :] - b4[:-1, :]).abs()
    tex = F.avg_pool2d(F.pad(gx_, (0, 1))[None, None] + F.pad(gy_, (0, 0, 0, 1))[None, None], 6, 6)[0, 0].reshape(-1)
    zero_diff = F.avg_pool2d((a4 - b4).abs()[None, None], 6, 6)[0, 0].reshape(-1)

    zq = F.max_pool2d(z_raw[None, None], 4)[0, 0] if zrev else -F.max_pool2d(-z_raw[None, None], 4)[0, 0]
    z_mx = F.max_pool2d(zq[None, None], 6, 6)[0, 0].reshape(-1)
    z_mn = (-F.max_pool2d(-zq[None, None], 6, 6)[0, 0]).reshape(-1)
    rho_blk = z_mx if zrev else (1.0 - z_mn).clamp_min(0.0)
    z_edge = (z_mx - z_mn) > 0.15 * rho_blk.clamp_min(1e-5)

    moving_scene = float((zero_diff > 0.02).float().mean()) > 0.25
    hud_like = (zero_diff < 0.006) if moving_scene else torch.zeros_like(z_edge)

    valid = (tex > 0.012) & (peak > 1.12) & (~hit_border) & (~z_edge) & (~hud_like) & (sad4.min(1).values < 0.18)
    return u.cpu().numpy(), v.cpu().numpy(), rho_blk.cpu().numpy(), valid.float().cpu().numpy()


def pose_flow_quarter(pose: EgoPose, z_raw, zrev=True):
    zq = F.max_pool2d(z_raw[None, None], 4)[0, 0] if zrev else -F.max_pool2d(-z_raw[None, None], 4)[0, 0]
    rho = zq if zrev else (1.0 - zq).clamp_min(0.0)
    y, x = torch.meshgrid(torch.arange(270, device=DEV, dtype=torch.float32),
                          torch.arange(480, device=DEV, dtype=torch.float32), indexing="ij")
    px = x * 4.0 + 2.0
    py = y * 4.0 + 2.0
    xn = px * (2.0 / 1920.0) - 1.0
    yn = 1.0 - py * (2.0 / 1080.0)
    R = torch.tensor(list(pose.R), dtype=torch.float32, device=DEV).reshape(3, 3)
    t = torch.tensor(list(pose.t), dtype=torch.float32, device=DEV)
    rx, ry = xn / pose.fx, yn / pose.fy
    P0 = R[0, 0] * rx + R[0, 1] * ry + R[0, 2] + rho * t[0]
    P1 = R[1, 0] * rx + R[1, 1] * ry + R[1, 2] + rho * t[1]
    P2 = R[2, 0] * rx + R[2, 1] * ry + R[2, 2] + rho * t[2]
    ok = P2 > 1e-4
    invz = 1.0 / P2.clamp_min(1e-4)
    u = ((P0 * invz) * pose.fx - xn) * 960.0
    v = -((P1 * invz) * pose.fy - yn) * 540.0
    u = torch.where(ok, u, torch.zeros_like(u))
    v = torch.where(ok, v, torch.zeros_like(v))
    return torch.stack((u, v), 0).half().float()


def flow_refine_3x3(a4, b4, vq):
    best_cost = None
    best_v = vq
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            cand = torch.roll(vq, shifts=(-dy, -dx), dims=(1, 2))
            wa = warp(a4[None], cand / 4.0)[0]
            sad = F.avg_pool2d((wa - b4).abs()[None, None], 3, 1, 1)[0, 0]
            if dx == 0 and dy == 0:
                sad = sad - 0.004
            if best_cost is None:
                best_cost = sad
                best_v = cand
            else:
                m = sad < best_cost
                best_cost = torch.where(m, sad, best_cost)
                best_v = torch.where(m[None], cand, best_v)
    return best_v


_net = {}
def net_flow(A, B, work_dir):
    if "n" not in _net:
        argv = list(sys.argv)
        sys.argv = [argv[0], str(work_dir / "_z")]
        import zmbs
        sys.argv = argv
        zmbs.setup(DEV)
        _net["z"] = zmbs
        _net["n"] = zmbs.model(zmbs.CHECKPOINT, DEV)
    zmbs, n = _net["z"], _net["n"]
    with torch.no_grad():
        a4, b4 = F.avg_pool2d(A[None], 4), F.avg_pool2d(B[None], 4)
        q, _, _ = zmbs.pipeline_q(n, a4, b4)
    q = q.float()
    y, x = torch.meshgrid(torch.arange(270, device=DEV, dtype=torch.float32),
                          torch.arange(480, device=DEV, dtype=torch.float32), indexing="ij")
    def samp(img, mx, my):
        g = torch.stack(((mx + 0.5) * (2.0 / 480.0) - 1.0, (my + 0.5) * (2.0 / 270.0) - 1.0), -1)[None]
        return F.grid_sample(img, g, mode="bilinear", padding_mode="border", align_corners=False)[0]
    mx, my = x.clone(), y.clone()
    for _ in range(3):
        s = samp(q, mx, my)
        mx, my = x - s[2], y - s[3]
    s = samp(q, mx, my)
    vq = 4.0 * (s[0:2] - s[2:4])
    return F.interpolate(vq[None], size=(1080, 1920), mode="bilinear", align_corners=False)[0], vq


def eval_5571_1080p(lib, scan_dir, work_dir):
    dirs = [("w3", scan_dir / "wave3" / "scenes05571"), ("c2", scan_dir / "c2console" / "scenes")]
    rows = []
    y, x = torch.meshgrid(torch.arange(1080, device=DEV), torch.arange(1920, device=DEV), indexing="ij")
    for tag, d in dirs:
        acc = None
        for i in range(16):
            A = tg(cv2.imread(str(d / f"scene{i}_0.ppm"))[..., ::-1].copy()).permute(2, 0, 1).float() / 255.0
            B = tg(cv2.imread(str(d / f"scene{i}_1.ppm"))[..., ::-1].copy()).permute(2, 0, 1).float() / 255.0
            st = ((luma(A) - luma(B)).abs() * 255.0 < 2.5).float()
            acc = st if acc is None else acc + st
        hud = F.max_pool2d(((acc / 16.0) >= 0.75).float()[None, None], 11, 1, 5)[0, 0] > 0

        for i in range(16):
            A = tg(cv2.imread(str(d / f"scene{i}_0.ppm"))[..., ::-1].copy()).permute(2, 0, 1).float() / 255.0
            B = tg(cv2.imread(str(d / f"scene{i}_1.ppm"))[..., ::-1].copy()).permute(2, 0, 1).float() / 255.0
            z = tg(np.load(str(d / f"scene{i}_depth.npy")).astype(np.float32))
            vnet, vnq = net_flow(A, B, work_dir)
            u, v, rho, w = gpu_like_bm_80x45(A, B, z, zrev=True, r16=16)
            samps = (EgoSamp * 3600)()
            for k in range(3600):
                samps[k].u, samps[k].v, samps[k].rho, samps[k].w = float(u[k]), float(v[k]), float(rho[k]), float(w[k])

            pose_kn, pose_au = EgoPose(), EgoPose()
            t0 = time.perf_counter()
            ok_kn = lib.run_ego(samps, ctypes.c_float(91.4929), 0, ctypes.byref(pose_kn))
            dt_ms = (time.perf_counter() - t0) * 1000.0
            ok_au = lib.run_ego(samps, ctypes.c_float(75.0), 1, ctypes.byref(pose_au))

            a4, b4 = F.avg_pool2d(luma(A)[None, None], 4)[0, 0], F.avg_pool2d(luma(B)[None, None], 4)[0, 0]
            vq_raw = pose_flow_quarter(pose_kn, z, zrev=True) if ok_kn else torch.zeros_like(vnq)
            vq_ref = flow_refine_3x3(a4, b4, vq_raw) if ok_kn else vq_raw
            vq_au = flow_refine_3x3(a4, b4, pose_flow_quarter(pose_au, z, zrev=True)) if ok_au else vq_raw

            def make_sel(vq_c):
                ec = F.avg_pool2d((warp(a4[None], vq_c / 4.0)[0] - b4).abs()[None, None], 3, 1, 1)[0, 0]
                en = F.avg_pool2d((warp(a4[None], vnq / 4.0)[0] - b4).abs()[None, None], 3, 1, 1)[0, 0]
                pick = (ec <= 1.05 * en + 0.004).float()
                return F.interpolate((pick * vq_c + (1.0 - pick) * vnq)[None], size=(1080, 1920), mode="bilinear", align_corners=False)[0], float(pick.mean())

            vpose = F.interpolate(vq_ref[None], size=(1080, 1920), mode="bilinear", align_corners=False)[0]
            vpose_raw = F.interpolate(vq_raw[None], size=(1080, 1920), mode="bilinear", align_corners=False)[0]
            vsel, pick_frac = make_sel(vq_ref)
            vsel_au, _ = make_sel(vq_au)

            inb = ((x + vpose[0]) >= 0) & ((x + vpose[0]) <= 1919) & ((y + vpose[1]) >= 0) & ((y + vpose[1]) <= 1079)
            Zv = 0.2000080 / z.clamp_min(1e-12)
            bg = (~hud) & inb & (Zv > 4.0)
            allm = (~hud) & inb
            vmed = float(vpose.norm(dim=0)[bg].median()) if bg.sum() > 100 else 0.0
            r = dict(tag=tag, scene=i, ok=int(ok_kn), inl=float(pose_kn.inl), cpu_ms=dt_ms, vmed=vmed, pick=pick_frac)
            for fn, vf in (("zero", torch.zeros_like(vnet)), ("net", vnet), ("pose_raw", vpose_raw),
                           ("pose", vpose), ("sel", vsel), ("sel_au", vsel_au)):
                wa = warp(A, vf)
                e2 = ((wa - B) ** 2).mean(0) * 65025.0
                ea = (wa - B).abs().mean(0) * 255.0
                for rn, m in (("bg", bg), ("all", allm)):
                    r[f"{fn}_{rn}_psnr"] = float(10.0 * math.log10(65025.0 / (float(e2[m].mean()) + 1e-9)))
                    r[f"{fn}_{rn}_mae"] = float(ea[m].mean())
            rows.append(r)
    return rows


def eval_grid_160x90(lib, scan_dir, title, hfov, zrev, evpack_only=False):
    seen, rows = set(), []
    for p in sorted(scan_dir.rglob(f"*{title}*.bin")):
        if ".old." in p.name or "pairs-" in p.name or (evpack_only and "evpack" not in p.name):
            continue
        try:
            pk = er.parse(p) if "evpack" in p.name else pr.parse(p)
        except Exception:
            continue
        for q in pk["pairs"]:
            key = (q["frame0"], q["frame1"])
            if key in seen or q["gw"] != 160 or q["gh"] != 90:
                continue
            cols = [c for c in q["caps"] if c["kind"] == 0]
            deps = [c for c in q["caps"] if c["kind"] == 1]
            if not cols or not deps:
                continue
            seen.add(key)
            c0, c1, d1 = cols[0]["data"][0], cols[0]["data"][1], deps[0]["data"][1]
            to_rgb = lambda u32: tg(np.stack([u32 & 0xFF, (u32 >> 8) & 0xFF, (u32 >> 16) & 0xFF], -1).astype(np.float32) / 255.0).permute(2, 0, 1)
            A, B = to_rgb(c0), to_rgb(c1)
            z_min, z_max = tg(d1[..., 0].astype(np.float32)), tg(d1[..., 1].astype(np.float32))
            z_near = z_max if zrev else z_min

            g0 = (luma(A).cpu().numpy() * 255.0).clip(0, 255).astype(np.uint8)
            g1 = (luma(B).cpu().numpy() * 255.0).clip(0, 255).astype(np.uint8)
            dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
            dis.setFinestScale(0)
            vdis = tg(dis.calc(g1, g0, None).transpose(2, 0, 1)) * 12.0

            la, lb = luma(A), luma(B)
            iy, ix = torch.meshgrid(torch.arange(45, device=DEV), torch.arange(80, device=DEV), indexing="ij")
            cy, cx = (iy * 2).reshape(-1), (ix * 2).reshape(-1)
            o = torch.arange(-2, 3, device=DEV)
            by = (cy[:, None, None] + o[None, :, None]).clamp(0, 89)
            bx = (cx[:, None, None] + o[None, None, :]).clamp(0, 159)
            bb = lb[by, bx]
            bb_zm = bb - bb.mean((1, 2), keepdim=True)
            dy, dx = torch.meshgrid(torch.arange(-12, 13, device=DEV), torch.arange(-28, 29, device=DEV), indexing="ij")
            dx, dy = dx.reshape(-1), dy.reshape(-1)
            sad = torch.empty((3600, dx.numel()), dtype=torch.float32, device=DEV)
            for s0 in range(0, dx.numel(), 128):
                s1 = min(dx.numel(), s0 + 128)
                dxs, dys = dx[s0:s1], dy[s0:s1]
                ay = (by[:, None] + dys[None, :, None, None]).clamp(0, 89)
                ax = (bx[:, None] + dxs[None, :, None, None]).clamp(0, 159)
                inb = ((cy[:, None] + dys[None, :]) >= 2) & ((cy[:, None] + dys[None, :]) < 87) & \
                      ((cx[:, None] + dxs[None, :]) >= 2) & ((cx[:, None] + dxs[None, :]) < 157)
                pa = la[ay, ax]
                c = (pa - pa.mean((2, 3), keepdim=True) - bb_zm[:, None]).abs().mean((2, 3)) + \
                    0.25 * (pa.mean((2, 3)) - bb.mean((1, 2))[:, None]).abs()
                sad[:, s0:s1] = torch.where(inb, c, torch.full_like(c, 9.0))
            j = sad.argmin(1)
            vx, vy = dx[j], dy[j]
            srt = sad.sort(1).values
            peak = srt[:, 6:16].mean(1) / srt[:, 0].clamp_min(1e-4)
            hit_b = (vx.abs() >= 28) | (vy.abs() >= 12)

            def at_g(ox, oy):
                jj = ((vy + oy + 12).clamp(0, 24)) * 57 + ((vx + ox + 28).clamp(0, 56))
                return sad.gather(1, jj[:, None])[:, 0]
            c0s, xm, xp, ym, yp = at_g(0, 0), at_g(-1, 0), at_g(1, 0), at_g(0, -1), at_g(0, 1)
            sx = torch.where(vx.abs() < 28, (xm - xp) / (2 * (xm - 2 * c0s + xp)).clamp_min(1e-5), torch.zeros_like(c0s)).clamp(-0.5, 0.5)
            sy = torch.where(vy.abs() < 12, (ym - yp) / (2 * (ym - 2 * c0s + yp)).clamp_min(1e-5), torch.zeros_like(c0s)).clamp(-0.5, 0.5)
            u_px, v_px = (vx.float() + sx) * 12.0, (vy.float() + sy) * 12.0

            tex = bb_zm.abs().mean((1, 2))
            zdiff = (la[by, bx] - bb).abs().mean((1, 2))
            z00, z01 = z_near[iy * 2, ix * 2], z_near[iy * 2, ix * 2 + 1]
            z10, z11 = z_near[iy * 2 + 1, ix * 2], z_near[iy * 2 + 1, ix * 2 + 1]
            z_blk = torch.maximum(torch.maximum(z00, z01), torch.maximum(z10, z11)).reshape(-1) if zrev else \
                    torch.minimum(torch.minimum(z00, z01), torch.minimum(z10, z11)).reshape(-1)
            z_sp = (torch.maximum(z_max[iy * 2, ix * 2], z_max[iy * 2 + 1, ix * 2 + 1]) -
                    torch.minimum(z_min[iy * 2, ix * 2], z_min[iy * 2 + 1, ix * 2 + 1])).reshape(-1)
            rho_b = z_blk if zrev else (1.0 - z_blk).clamp_min(0.0)
            z_edge = z_sp > 0.15 * rho_b.clamp_min(1e-5)
            moving_sc = float((zdiff > 0.02).float().mean()) > 0.25
            hud_b = (zdiff < 0.006) if moving_sc else torch.zeros_like(z_edge)
            val = (tex > 0.015) & (peak > 1.12) & (~hit_b) & (~z_edge) & (~hud_b) & (c0s < 0.16)

            samps = (EgoSamp * 3600)()
            un, vn, rn, wn = u_px.cpu().numpy(), v_px.cpu().numpy(), rho_b.cpu().numpy(), val.float().cpu().numpy()
            for k in range(3600):
                samps[k].u, samps[k].v, samps[k].rho, samps[k].w = float(un[k]), float(vn[k]), float(rn[k]), float(wn[k])
            pose, pose_au = EgoPose(), EgoPose()
            ok_p = lib.run_ego(samps, ctypes.c_float(hfov), 0, ctypes.byref(pose))
            ok_au = lib.run_ego(samps, ctypes.c_float(75.0), 1, ctypes.byref(pose_au))

            yy, xx = torch.meshgrid(torch.arange(90, device=DEV, dtype=torch.float32),
                                    torch.arange(160, device=DEV, dtype=torch.float32), indexing="ij")
            px_g, py_g = xx * 12.0 + 7.5, yy * 12.0 + 7.5
            xn_g, yn_g = px_g * (2.0 / 1920.0) - 1.0, 1.0 - py_g * (2.0 / 1080.0)
            rho = z_near if zrev else (1.0 - z_near).clamp_min(0.0)

            def pflow_160(po, okf):
                if not okf:
                    return torch.zeros_like(vdis)
                Rm = torch.tensor(list(po.R), dtype=torch.float32, device=DEV).reshape(3, 3)
                tv = torch.tensor(list(po.t), dtype=torch.float32, device=DEV)
                rx, ry = xn_g / po.fx, yn_g / po.fy
                P0 = Rm[0, 0] * rx + Rm[0, 1] * ry + Rm[0, 2] + rho * tv[0]
                P1 = Rm[1, 0] * rx + Rm[1, 1] * ry + Rm[1, 2] + rho * tv[1]
                P2 = Rm[2, 0] * rx + Rm[2, 1] * ry + Rm[2, 2] + rho * tv[2]
                okm = P2 > 1e-4
                invz = 1.0 / P2.clamp_min(1e-4)
                return torch.stack((torch.where(okm, ((P0 * invz) * po.fx - xn_g) * 960.0, torch.zeros_like(xn_g)),
                                    torch.where(okm, -((P1 * invz) * po.fy - yn_g) * 540.0, torch.zeros_like(yn_g))), 0)

            def warpg(img, v_px_):
                gx_s, gy_s = (px_g + v_px_[0] - 7.5) / 12.0, (py_g + v_px_[1] - 7.5) / 12.0
                g = torch.stack(((gx_s + 0.5) * (2.0 / 160.0) - 1.0, (gy_s + 0.5) * (2.0 / 90.0) - 1.0), -1)[None]
                return F.grid_sample(img[None], g, mode="bilinear", padding_mode="border", align_corners=False)[0], \
                       (gx_s >= 0) & (gx_s <= 159) & (gy_s >= 0) & (gy_s <= 89)

            def refine_160(vp):
                best_c, best_v = None, vp
                for ddy in (-1, 0, 1):
                    for ddx in (-1, 0, 1):
                        cand = torch.roll(vp, shifts=(-ddy, -ddx), dims=(1, 2))
                        sad_ = F.avg_pool2d((warpg(la[None], cand)[0][0] - lb).abs()[None, None], 3, 1, 1)[0, 0]
                        if ddx == 0 and ddy == 0:
                            sad_ = sad_ - 0.004
                        if best_c is None:
                            best_c, best_v = sad_, cand
                        else:
                            m_ = sad_ < best_c
                            best_c, best_v = torch.where(m_, sad_, best_c), torch.where(m_[None], cand, best_v)
                return best_v

            vp_raw = pflow_160(pose, ok_p)
            vp_ref = refine_160(vp_raw) if ok_p else vp_raw
            vp_au = refine_160(pflow_160(pose_au, ok_au)) if ok_au else vp_raw
            ec = F.avg_pool2d((warpg(A, vp_ref)[0] - B).abs().mean(0)[None, None], 3, 1, 1)[0, 0]
            ed = F.avg_pool2d((warpg(A, vdis)[0] - B).abs().mean(0)[None, None], 3, 1, 1)[0, 0]
            ec_au = F.avg_pool2d((warpg(A, vp_au)[0] - B).abs().mean(0)[None, None], 3, 1, 1)[0, 0]
            vsel = (ec <= 1.05 * ed + 0.004).float() * vp_ref + (1.0 - (ec <= 1.05 * ed + 0.004).float()) * vdis
            vsel_au = (ec_au <= 1.05 * ed + 0.004).float() * vp_au + (1.0 - (ec_au <= 1.05 * ed + 0.004).float()) * vdis

            hud = F.max_pool2d(((A - B).abs().mean(0) * 255.0 < 2.0).float()[None, None], 3, 1, 1)[0, 0] > 0
            _, inb_p = warpg(A, vp_ref)
            Zv = (0.2000080 / z_near.clamp_min(1e-9)) if zrev else (0.0500677 / (1.0000167 - z_near).clamp_min(1e-6))
            bg, allm = (~hud) & inb_p & (Zv > 4.0), (~hud) & inb_p
            if int(bg.sum()) < 50:
                continue
            vmed = float(vp_ref.norm(dim=0)[bg].median()) if ok_p else float(vdis.norm(dim=0)[bg].median())
            r = dict(src=p.parent.name + "/" + p.name, frames=list(key), ok=int(ok_p), inl=float(pose.inl), vmed=vmed)
            for fn, vf in (("zero", torch.zeros_like(vdis)), ("flow", vdis), ("pose_raw", vp_raw),
                           ("pose", vp_ref), ("sel", vsel), ("sel_au", vsel_au)):
                wa_, _ = warpg(A, vf)
                e2, ea = ((wa_ - B) ** 2).mean(0) * 65025.0, (wa_ - B).abs().mean(0) * 255.0
                for rn, m_ in (("bg", bg), ("all", allm)):
                    r[f"{fn}_{rn}_psnr"] = float(10.0 * math.log10(65025.0 / (float(e2[m_].mean()) + 1e-9)))
                    r[f"{fn}_{rn}_mae"] = float(ea[m_].mean())
            rows.append(r)
    return rows


def summarize(name, rows, flow_key, turn_thr=30.0):
    print(f"\n=== {name} (n={len(rows)}) ===")
    if rows and "cpu_ms" in rows[0]:
        cms = [r["cpu_ms"] for r in rows]
        print(f"  CPU solver: mean={np.mean(cms):.3f} ms, median={np.median(cms):.3f} ms, max={np.max(cms):.3f} ms")
    for gname, rs in (("ALL", rows), (f"TURNS (|v|>={turn_thr:.0f}px)", [r for r in rows if r["vmed"] >= turn_thr])):
        if not rs:
            continue
        ps = {k: float(np.mean([r[f"{k}_bg_psnr"] for r in rs])) for k in ("zero", flow_key, "pose_raw", "pose", "sel", "sel_au")}
        print(f"  [{gname}: n={len(rs)}, ok={sum(r['ok'] for r in rs)}/{len(rs)}, |v|={np.mean([r['vmed'] for r in rs]):.1f}px] "
              f"bg PSNR: zero={ps['zero']:.2f} {flow_key}={ps[flow_key]:.2f} pose_raw={ps['pose_raw']:.2f} "
              f"pose={ps['pose']:.2f} sel={ps['sel']:.2f} sel_au={ps['sel_au']:.2f} (sel-{flow_key}={ps['sel']-ps[flow_key]:+.2f} dB)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan-dir", type=pathlib.Path, default=SCAN_DEFAULT)
    ap.add_argument("--json-out", type=pathlib.Path, default=None)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as td:
        wd = pathlib.Path(td)
        lib = build_c_solver(wd)
        try:
            r5571 = eval_5571_1080p(lib, args.scan_dir, wd)
            r207 = eval_grid_160x90(lib, args.scan_dir, "CUSA00207", 70.0060, False, evpack_only=False)
            r207_ev = eval_grid_160x90(lib, args.scan_dir, "CUSA00207", 70.0060, False, evpack_only=True)
            summarize("CUSA05571 1080p (wave3 + c2console)", r5571, "net")
            summarize("CUSA00207 160x90 (all waves)", r207, "flow")
            summarize("CUSA00207 160x90 (evpack wave8..10)", r207_ev, "flow")
            if args.json_out:
                args.json_out.write_text(json.dumps({"c05571_1080p": r5571, "c00207_grid": r207, "c00207_evpack": r207_ev}, indent=2))
        finally:
            if os.name == "nt" and getattr(lib, "_handle", None):
                k32 = ctypes.WinDLL("kernel32")
                k32.FreeLibrary.argtypes = [ctypes.c_void_p]
                k32.FreeLibrary(ctypes.c_void_p(lib._handle))
            del lib


if __name__ == "__main__":
    main()
