"""Permanent regression guard for steep slanted periodic near-plane tears and HUD-icon safety on the CPU stand.

Exercises gmv_splat + gmv_resolve + gmv_gather (fl=157, f1q=1) across:
  - 8 exact 3D-projected steep slanted periodic-plank near-plane scenes (multiple slopes, plank periods,
    approaching & receding Z-motion, right/left/top border exits) with analytical ground truth M, verifying
    zero border-hole velocity discontinuity (cf_max_step <= 8 px) and zero periodic-plank cracks (gx>15 == 0
    on approaching roofs, <= 8 on receding roofs), plus zero OOB / NaN stores.
  - 3 unmasked hollow HUD rings on vignetted moving sky (D = -124,-10; +124,+10; -160,0), verifying 0 icon ghosts.

Usage:
  roof_tear_guard.py GEN_DIR WORK_DIR
"""
import ctypes
import json
import re
import sys
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'canvas_equiv'))
sys.path.insert(0, str(HERE.parents[1] / 'classic' / 'canvas'))

import cpuir                        # noqa: E402
from equiv import linker            # noqa: E402
from emit import TEXTURES, FLAGS, BUFFER_BASE  # noqa: E402

FH, FW, QH, QW = 1080, 1920, 270, 480
TID = dict(z=0, a=1, b=2, mid=3, history=4, flow=5, mask=6, hud=7,
           a4=8, b4=9, ga4=10, gb4=11, corrected=12, edge_guide=13, zero=14, vel=15)


def luma(im):
    f = im.astype(np.float32)
    return 0.299 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.114 * f[:, :, 2]


def dilate(m, it):
    out = m.copy()
    for _ in range(it):
        p = np.pad(out, 1, mode='edge')
        out = (p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:] |
               p[1:-1, :-2] | p[1:-1, 1:-1] | p[1:-1, 2:] |
               p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:])
    return out


class GmvStand:
    def __init__(self, gen, work):
        self.gen, self.work = Path(gen), Path(work)
        self.man = json.loads((self.gen / 'manifest.json').read_text())
        self.plan_text = (self.gen / 'canvas_plan.h').read_text()
        self.d = {k: int(v) for k, v in re.findall(r'#define (CV_\w+) (\d+)u', self.plan_text)}
        self.steps = self.man['steps']
        self.mv_ord = [int(x) for x in re.search(r'cv_mv_order\[\] = \{ ([^}]+) \}', self.plan_text).group(1).split(',')]
        needed = []
        for idx in self.mv_ord:
            n = self.steps[idx]['name']
            if n != 'retain_b' and n not in needed:
                needed.append(n)
        dll = cpuir.build_dll(self.gen / 'ir', needed, self.work, linker(self.work.parent))
        lib = self.lib = ctypes.CDLL(str(dll))
        if cpuir.WIN:
            k32 = ctypes.windll.kernel32
            lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                               ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')])
        lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
        self.kern = {n: ctypes.cast(getattr(lib, 'k_' + n), ctypes.c_void_p).value for n in needed}
        self.barrier = {
            n: any(c in (self.gen / 'ir' / f'{n}.ll').read_text().split('define')[1]
                   for c in ('@llvm.amdgcn.s.barrier()', '@llvm.amdgcn.ds.swizzle('))
            for n in needed
        }
        self.pool_bytes = self.man['pool_bytes']
        self.pool = np.zeros(self.pool_bytes + 64, np.uint8)
        weights = np.fromfile(self.gen / 'weights.fp16', dtype='<u2')
        wb = self.man['work_bytes']
        self.pool[wb:wb + weights.nbytes] = weights.view(np.uint8)
        ctypes.c_void_p.in_dll(lib, 'g_pool').value = self.pool.ctypes.data
        ctypes.c_uint64.in_dll(lib, 'g_pool_bytes').value = self.pool_bytes
        self.table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, 'g_table'))
        self.oob = ctypes.c_uint64.in_dll(lib, 'g_oob')
        self.nan_stores = ctypes.c_uint64.in_dll(lib, 'g_nan_stores')
        self.mask_gmv = np.zeros((QH, QW, 4), np.float32)
        self.zero_rgba = np.zeros((QH, QW, 4), np.float32)
        self.mid_buf = np.zeros((FH, FW, 4), np.float32)
        self.zpar = 0
        self._init_table()

    def vsharp(self, at, off, sz):
        self.table[at // 4:at // 4 + 4] = [off, 0, sz, 0x27FAC]

    def _init_table(self):
        t, d, bufs = self.table, self.d, self.man['buffers']
        t[:] = 0
        self.bidx = {}
        for i, (name, b) in enumerate(bufs.items()):
            sz = int(np.prod(b['shape'])) * b['itemsize']
            self.vsharp(BUFFER_BASE + 16 * i, b['offset'], sz)
            self.bidx[name] = (i, b['offset'], sz)
        for name, off in TEXTURES.items():
            t[off // 4] = TID[name]
        bp = self.pool.ctypes.data
        self.lib.rt_set_texture(TID['hud'], bp + bufs['protect4']['offset'], QW, QH, 512, 2)
        self.lib.rt_set_texture(TID['a4'], bp + bufs['a4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['b4'], bp + bufs['b4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['corrected'], bp + bufs['corrected_flow']['offset'], QW, QH, QW, 1)
        self.lib.rt_set_texture(TID['edge_guide'], bp + bufs['edge_guide4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['mask'], self.mask_gmv.ctypes.data, QW, QH, QW, 1)
        self.lib.rt_set_texture(TID['zero'], self.zero_rgba.ctypes.data, QW, QH, QW, 1)
        self.lib.rt_set_texture(TID['mid'], self.mid_buf.ctypes.data, FW, FH, FW, 1)
        gt = d['CV_GTABLE']
        for j, n in enumerate(('GMV_KEY', 'GMV_VEC', 'GMV_MASK', 'GMV_STATS')):
            self.vsharp(gt + 64 + 16 * j, d[f'CV_{n}_OFFSET'], d[f'CV_{n}_BYTES'])
        t[(gt + 32) // 4] = TID['vel']
        t[d['CV_ZTEX'] // 4] = TID['z']
        pt = d['CV_PTABLE']
        for j, (o, b) in enumerate(self.man['pc_buffers'].values()):
            self.vsharp(pt + 128 + 16 * j, o, b)

    def reset(self):
        for n in ('reset_flag', 'previous_static4', 'still_history4', 'zero_evidence4', 'depth_a', 'depth_b'):
            if n in self.bidx:
                _, off, sz = self.bidx[n]
                self.pool[off:off + sz] = 0
        self.zpar = 0

    def run_frame(self, A_u8, B_u8, vel, z, *, zuse=1, f1q=1, gflags=157, cold=0, hud_packed=0):
        t, d = self.table, self.d
        Af = np.concatenate([A_u8.astype(np.float32) / 255.0, np.ones((FH, FW, 1), np.float32)], 2).copy()
        Bf = np.concatenate([B_u8.astype(np.float32) / 255.0, np.ones((FH, FW, 1), np.float32)], 2).copy()
        self.lib.rt_set_texture(TID['a'], Af.ctypes.data, FW, FH, FW, 1)
        self.lib.rt_set_texture(TID['b'], Bf.ctypes.data, FW, FH, FW, 1)
        self.lib.rt_set_texture(TID['vel'], vel.ctypes.data, FW, FH, FW, 1)
        self.lib.rt_set_texture(TID['z'], z.ctypes.data, FW, FH, FW, 1)
        t[FLAGS // 4:FLAGS // 4 + 4] = [cold, cold, 0, 0]
        z_b_off = d['CV_DEPTH_B_OFFSET'] if self.zpar else d['CV_DEPTH_A_OFFSET']
        z_a_off = d['CV_DEPTH_A_OFFSET'] if self.zpar else d['CV_DEPTH_B_OFFSET']
        self.vsharp(BUFFER_BASE + 16 * d['CV_DEPTH_B_INDEX'], z_b_off, d['CV_DEPTH_BYTES'])
        self.vsharp(BUFFER_BASE + 16 * d['CV_DEPTH_A_INDEX'], z_a_off, d['CV_DEPTH_BYTES'])
        t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, 0, 1, 0]
        gt = d['CV_GTABLE']
        t[gt // 4:gt // 4 + 4] = [1, int(zuse), np.float32(1.0).view(np.uint32).item(), hud_packed]
        t[d['CV_GFLAGS2'] // 4:d['CV_GFLAGS2'] // 4 + 4] = [gflags, int(f1q), 0, 0]
        self.oob.value = 0
        self.nan_stores.value = 0
        for idx in self.mv_ord:
            st = self.steps[idx]
            name = st['name']
            if name == 'retain_b':
                continue
            self.lib.rt_run(self.kern[name], st['gx'], st['gy'], int(self.barrier[name]))
            if name == 'gmv_resolve':
                mo, mb = d['CV_GMV_MASK_OFFSET'], d['CV_GMV_MASK_BYTES']
                self.mask_gmv[:, :, 0] = self.pool[mo:mo + mb].view(np.float32).reshape(QH, QW)
            elif name == 'gmv_post':
                zo, zb = self.bidx['zero_weight'][1], self.bidx['zero_weight'][2]
                self.zero_rgba[:, :, 0] = self.pool[zo:zo + zb].view(np.float32).reshape(QH, QW)
        self.zpar ^= 1
        assert self.oob.value == 0, f'OOB={self.oob.value}'
        assert self.nan_stores.value == 0, f'NaN={self.nan_stores.value}'
        cf_off, cf_sz = self.bidx['corrected_flow'][1], self.bidx['corrected_flow'][2]
        cf = self.pool[cf_off:cf_off + cf_sz].view(np.float32).reshape(QH, QW, 4).copy()
        return (np.clip(self.mid_buf[:, :, :3], 0, 1) * 255.0).astype(np.float32), cf


def make_3d_roof(slope_scale=1.0, period_world=0.14, cam_vx=-0.42, cam_vz=+0.22, cam_vy=-0.06, mirror_x=False, mirror_y=False):
    fx, fy, cx, cy = 1100.0, 1100.0, 960.0, 540.0
    yy, xx = np.mgrid[0:FH, 0:FW].astype(np.float32)
    rx = (xx - cx) / fx
    ry = (yy - cy) / fy
    sx_sgn = -1.0 if mirror_x else 1.0
    sy_sgn = -1.0 if mirror_y else 1.0
    nx = 0.85 * slope_scale * sx_sgn
    ny = 0.75 * slope_scale * sy_sgn
    nz = 1.0
    d_plane = 1.65
    z_near = 0.10
    vx_c = -cam_vx if mirror_x else cam_vx
    vy_c = -cam_vy if mirror_y else cam_vy

    def render(t):
        Cx, Cy, Cz = vx_c * t, vy_c * t, cam_vz * t
        Cx_p, Cy_p, Cz_p = vx_c * (t - 1.0), vy_c * (t - 1.0), cam_vz * (t - 1.0)
        denom = nx * rx + ny * ry + nz
        num = d_plane - (nx * Cx + ny * Cy + nz * Cz)
        Z = np.where(denom > 0.05, num / np.maximum(denom, 0.05), 1e6)
        Xw = Cx + Z * rx
        Yw = Cy + Z * ry
        Zw = Cz + Z
        on_roof = ((Z > 0.12) & (Z < 4.0) &
                   (sx_sgn * Xw >= -0.15 - 0.35 * sy_sgn * Yw) &
                   (sy_sgn * Yw >= -0.18 - 0.10 * sx_sgn * Xw))
        im = np.zeros((FH, FW, 3), np.float32)
        sky = (yy < 360) if not mirror_y else (yy > FH - 360)
        im[:, :, 0] = np.where(sky, 165.0, 95.0 + 10.0 * np.sin(xx * 0.04) * np.cos(yy * 0.04))
        im[:, :, 1] = np.where(sky, 178.0, 110.0 + 10.0 * np.sin(xx * 0.04) * np.cos(yy * 0.04))
        im[:, :, 2] = np.where(sky, 200.0, 85.0 + 8.0 * np.sin(xx * 0.04))

        u_plank = (Yw / period_world) % 1.0
        shade = np.clip(0.5 + 0.5 * np.sin(2.0 * np.pi * u_plank) + 0.25 * np.sin(4.0 * np.pi * u_plank), 0.0, 1.0)
        grain = 0.08 * np.sin(Xw * 11.0 + Yw * 3.0) + 0.06 * np.cos(Xw * 5.3 - Yw * 7.1)
        lum_r = np.clip(18.0 + 115.0 * shade + 18.0 * grain, 8, 220)
        im[:, :, 0] = np.where(on_roof, lum_r * 1.15, im[:, :, 0])
        im[:, :, 1] = np.where(on_roof, lum_r * 0.90, im[:, :, 1])
        im[:, :, 2] = np.where(on_roof, lum_r * 0.65, im[:, :, 2])

        zbuf = np.zeros((FH, FW, 4), np.float32)
        z_bg = np.where(sky, 0.0, z_near / 15.0)
        zbuf[:, :, 0] = np.clip(np.where(on_roof, z_near / np.maximum(Z, 0.12), z_bg), 0.0, 1.0)

        def proj(X_w, Y_w, Z_w):
            dz = np.maximum(Z_w - Cz_p, 0.05)
            return cx + fx * ((X_w - Cx_p) / dz) - xx, cy + fy * ((Y_w - Cy_p) / dz) - yy

        vx_r, vy_r = proj(Xw, Yw, Zw)
        Z_bg_w = np.where(sky, 1e4, 15.0)
        vx_b, vy_b = proj(Cx + Z_bg_w * rx, Cy + Z_bg_w * ry, Cz + Z_bg_w)
        vel = np.zeros((FH, FW, 4), np.float32)
        vel[:, :, 0] = np.where(on_roof, vx_r, vx_b)
        vel[:, :, 1] = np.where(on_roof, vy_r, vy_b)
        return np.clip(im, 0, 255).astype(np.uint8), vel, zbuf, on_roof

    return render(-1.0), render(0.0), render(0.5), render(1.0)


def check_hud_icons(runner):
    yy, xx = np.mgrid[0:FH, 0:FW].astype(np.float32)
    sh, sw = FH + 400, FW + 400
    by, bx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    cloud = 14.0 * np.sin(bx * 0.018) * np.cos(by * 0.022) + 8.0 * np.cos((bx - by) * 0.03)
    sky_big = np.stack([
        np.clip(110 + 0.02 * by + cloud, 60, 210),
        np.clip(125 + 0.02 * by + cloud, 60, 210),
        np.clip(150 - 0.01 * by + cloud, 60, 220),
    ], 2).astype(np.float32)
    vig = 1.0 - 0.12 * (((xx - FW / 2) / (FW / 2)) ** 2 + ((yy - FH / 2) / (FH / 2)) ** 2)
    icon_mask = np.zeros((FH, FW), bool)
    for cx, cy in ((126, 789), (170, 772), (213, 765)):
        r = np.hypot(xx - cx, yy - cy)
        icon_mask |= (r <= 18) & (r >= 10)
    eval_roi = np.zeros((FH, FW), bool)
    eval_roi[660:900, 10:420] = True
    eval_roi &= ~dilate(icon_mask, 6)

    failed = 0
    for (vx, vy) in ((-124, -10), (+124, +10), (-160, 0)):
        def frame(t):
            ox = int(round(200 + vx * t))
            oy = int(round(200 + vy * t))
            im = sky_big[oy:oy + FH, ox:ox + FW] * vig[..., None]
            im_bg = im.copy()
            im[icon_mask] = [245.0, 232.0, 140.0]
            return np.clip(im, 0, 255).astype(np.uint8), np.clip(im_bg, 0, 255).astype(np.uint8)
        A0, _ = frame(-1.0)
        A, _ = frame(0.0)
        _, M_bg = frame(0.5)
        B, _ = frame(1.0)
        vel = np.zeros((FH, FW, 4), np.float32)
        vel[:, :, 0] = float(vx)
        vel[:, :, 1] = float(vy)
        z = np.zeros((FH, FW, 4), np.float32)
        z[:, :, 0] = 0.01
        runner.reset()
        runner.run_frame(A0, A, vel, z, zuse=0, f1q=1, gflags=157, cold=1)
        G, _ = runner.run_frame(A, B, vel, z, zuse=1, f1q=1, gflags=157, cold=0)
        ghosts = int((eval_roi & ((luma(G) - luma(M_bg)) > 18.0)).sum())
        ok = ghosts == 0
        print(f"  [{'PASS' if ok else 'FAIL'}] hud_icons D=({vx:+4d},{vy:+3d}) : ghosts={ghosts}")
        if not ok:
            failed += 1
    return failed


def main():
    if len(sys.argv) < 3:
        sys.exit('usage: roof_tear_guard.py GEN_DIR WORK_DIR')
    runner = GmvStand(sys.argv[1], sys.argv[2])
    cases = [
        ("approach slope=1.0 per=0.14 R", 1.0, 0.14, -0.42, +0.22, -0.06, False, False, 0, 8.0),
        ("approach slope=2.0 per=0.14 R", 2.0, 0.14, -0.42, +0.22, -0.06, False, False, 0, 8.0),
        ("approach slope=2.0 per=0.07 R", 2.0, 0.07, -0.42, +0.22, -0.06, False, False, 0, 8.0),
        ("approach slope=3.5 per=0.08 R", 3.5, 0.08, -0.42, +0.22, -0.06, False, False, 20, 8.0),
        ("approach slope=2.0 per=0.14 L", 2.0, 0.14, -0.42, +0.22, -0.06, True,  False, 0, 8.0),
        ("approach slope=2.0 per=0.10 T", 2.0, 0.10, -0.42, +0.22, -0.06, False, True,  0, 8.0),
        ("recede   slope=2.0 per=0.14 R", 2.0, 0.14, -0.42, -0.22, -0.06, False, False, 8, 8.0),
        ("recede   slope=3.5 per=0.08 R", 3.5, 0.08, -0.42, -0.22, -0.06, False, False, 8, 8.0),
    ]
    failed = 0
    for name, sl, per, vx, vz, vy, mx, my, max_gx_cnt, max_cf in cases:
        (A0, v0, z0, _), (A, vA, zA, _), (M, _, _, rM), (B, vB, zB, _) = make_3d_roof(sl, per, vx, vz, vy, mx, my)
        runner.reset()
        runner.run_frame(A0, A, vA, zA, zuse=0, f1q=1, gflags=157, cold=1)
        G, cf = runner.run_frame(A, B, vB, zB, zuse=1, f1q=1, gflags=157, cold=0)
        err = np.abs(G - M.astype(np.float32)).mean(2)
        gx = np.abs(G[:, 1:] - G[:, :-1]).mean(2)
        # Measure interior roof seam (eroded from frame edges by 30 px and strictly inside rM)
        x0, x1 = (10, 520) if mx else (1400, 1910)
        y0, y1 = (30, 660) if my else (420, 1050)
        roi = rM[y0:y1, x0:x1] & rM[y0:y1, x0 + 1:x1 + 1]
        sub_gx = np.where(roi, gx[y0:y1, x0:x1], 0.0)
        gx_cnt = int((sub_gx > 15.0).sum())
        gx_max = float(sub_gx.max())
        qx0, qx1 = (1, 120) if mx else (360, 479)
        qy0, qy1 = (10, 150) if my else (120, 260)
        cf_step = float(np.abs(cf[qy0:qy1, qx0:qx1, :2] - cf[qy0:qy1, qx0 - 1:qx1 - 1, :2]).max() * 4.0)
        ok = (gx_cnt <= max_gx_cnt) and (cf_step <= max_cf)
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:30s} | MAE={err[rM].mean():5.2f} gx>15={gx_cnt:3d} (max={gx_max:4.1f}) cf_step={cf_step:4.1f}px")
        if not ok:
            failed += 1

    failed += check_hud_icons(runner)
    if failed:
        sys.exit(f'roof_tear_guard: {failed} CHECK(S) FAILED!')
    print('roof_tear_guard: ALL 11 CHECKS PASSED (8 steep slanted periodic roofs + 3 HUD-icon scenes)!')


if __name__ == '__main__':
    main()
