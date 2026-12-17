"""DARKFRAME stand: run the generated LITE, CHEAP, FULL own-flow, and GMV-gather kernel sequences on the CPU.

Reuses the synthetic fast-pan scene and captured-pan bursts from hud_stand.py, compiled from a classic/canvas/build.py
output folder (GEN_DIR) via tools/canvas_equiv/cpuir.py + rt.c with the exact console pool layout and descriptors.

Usage:
  tier_stand.py GEN_DIR WORK_DIR --tiers cheap,lite,full,gmv [--d 60,-60,100,-100,150,-150,200,-200]
                [--diag 120:60,-120:-60] [--real b1:k1,b2:k2,...] [--gflags 25] [--save DIR]
"""
import ctypes
import json
import os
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
import tiers as TR                  # noqa: E402
import hud_stand as HS              # noqa: E402

FH, FW, QH, QW = 1080, 1920, 270, 480
TID = dict(z=0, a=1, b=2, mid=3, history=4, flow=5, mask=6, hud=7,
           a4=8, b4=9, ga4=10, gb4=11, corrected=12, edge_guide=13, zero=14, vel=15)


def _orders(man, plan_text):
    steps = man['steps']
    base_count = int(re.search(r'#define CV_BASE_COUNT (\d+)u', plan_text).group(1))
    m_mv = re.search(r'cv_mv_order\[\] = \{ ([^}]+) \}', plan_text)
    mv_ord = [int(x) for x in m_mv.group(1).split(',')]
    return {
        'full': list(range(base_count)),
        'lite': TR.lite_order(steps),
        'cheap': TR.cheap_order(steps),
        'gmv': mv_ord,
    }


class TierRunner:
    def __init__(self, gen, work, tier_list):
        self.gen = Path(gen)
        self.work = Path(work)
        self.man = json.loads((self.gen / 'manifest.json').read_text())
        self.plan_text = (self.gen / 'canvas_plan.h').read_text()
        self.d = {k: int(v) for k, v in re.findall(r'#define (CV_\w+) (\d+)u', self.plan_text)}
        self.steps = self.man['steps']
        self.step_by_name = {s['name']: s for s in self.steps}
        self.orders = _orders(self.man, self.plan_text)

        # Collect unique kernel names needed for requested tiers (drop retain_b; we manage A/B directly).
        needed = []
        seen = set()
        for t in tier_list:
            for idx in self.orders[t]:
                name = self.steps[idx]['name']
                if name == 'retain_b':
                    continue
                if name not in seen:
                    seen.add(name)
                    needed.append(name)
        self.names = needed

        dll = cpuir.build_dll(self.gen / 'ir', self.names, self.work, linker(self.work.parent))
        lib = self.lib = ctypes.CDLL(str(dll))
        if cpuir.WIN:
            k32 = ctypes.windll.kernel32
            lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                               ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')])
        lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4

        self.kern = {n: ctypes.cast(getattr(lib, 'k_' + n), ctypes.c_void_p).value for n in self.names}
        self.barrier = {
            n: any(c in (self.gen / 'ir' / f'{n}.ll').read_text().split('define')[1]
                   for c in ('@llvm.amdgcn.s.barrier()', '@llvm.amdgcn.ds.swizzle('))
            for n in self.names
        }

        self.pool_bytes = self.man['pool_bytes']
        self.pool = np.zeros(self.pool_bytes + 64, np.uint8)
        weights = np.fromfile(self.gen / 'weights.fp16', dtype='<u2')
        assert weights.nbytes == self.man['weight_bytes'], (weights.nbytes, self.man['weight_bytes'])
        wb = self.man['work_bytes']
        self.pool[wb:wb + weights.nbytes] = weights.view(np.uint8)

        ctypes.c_void_p.in_dll(lib, 'g_pool').value = self.pool.ctypes.data
        ctypes.c_uint64.in_dll(lib, 'g_pool_bytes').value = self.pool_bytes
        self.table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, 'g_table'))
        self.oob = ctypes.c_uint64.in_dll(lib, 'g_oob')

        # Shadow RGBA32F buffers for 1-channel R32F textures (rt.c only supports 4-channel textures).
        self.mask_rife_rgba = np.zeros((128, 256, 4), np.float32)
        self.mask_gmv_rgba = np.zeros((QH, QW, 4), np.float32)
        self.zero_rgba = np.zeros((QH, QW, 4), np.float32)
        self.mid_buf = np.zeros((FH, FW, 4), np.float32)
        self.dummy_v = np.zeros((FH, FW, 4), np.float32)
        self.dummy_z = np.full((FH, FW, 4), 0.5, np.float32)
        self.keep = []
        self._init_table()

    def vsharp(self, at, off, size):
        self.table[at // 4:at // 4 + 4] = [off, 0, size, 0x27FAC]

    def _init_table(self):
        t, d, bufs = self.table, self.d, self.man['buffers']
        t[:] = 0
        self.bidx = {}
        for i, (name, b) in enumerate(bufs.items()):
            size = int(np.prod(b['shape'])) * b['itemsize']
            self.vsharp(BUFFER_BASE + 16 * i, b['offset'], size)
            self.bidx[name] = (i, b['offset'], size)
        for name, off in TEXTURES.items():
            t[off // 4] = TID[name]
        # Bind pool-backed multi-channel textures exactly as canvas_live.h:2223-2232.
        base_ptr = self.pool.ctypes.data
        self.lib.rt_set_texture(TID['flow'], base_ptr + bufs['flowtex']['offset'], 256, 128, 256, 1)
        self.lib.rt_set_texture(TID['hud'], base_ptr + bufs['protect4']['offset'], QW, QH, 512, 2)
        self.lib.rt_set_texture(TID['a4'], base_ptr + bufs['a4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['b4'], base_ptr + bufs['b4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['ga4'], base_ptr + bufs['ga4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['gb4'], base_ptr + bufs['gb4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['corrected'], base_ptr + bufs['corrected_flow']['offset'], QW, QH, QW, 1)
        if 'edge_guide4' in bufs:
            self.lib.rt_set_texture(TID['edge_guide'], base_ptr + bufs['edge_guide4']['offset'], QW, QH, QW, 2)
        self.lib.rt_set_texture(TID['mask'], self.mask_rife_rgba.ctypes.data, 256, 128, 256, 1)
        self.lib.rt_set_texture(TID['zero'], self.zero_rgba.ctypes.data, QW, QH, QW, 1)
        self.lib.rt_set_texture(TID['mid'], self.mid_buf.ctypes.data, FW, FH, FW, 1)

        # gtable & ztable & ptable (for gmv / pc_vcopy)
        gt = d['CV_GTABLE']
        for j, n in enumerate(('GMV_KEY', 'GMV_VEC', 'GMV_MASK', 'GMV_STATS')):
            self.vsharp(gt + 64 + 16 * j, d[f'CV_{n}_OFFSET'], d[f'CV_{n}_BYTES'])
        t[(gt + 32) // 4] = TID['vel']
        t[d['CV_ZTEX'] // 4] = TID['z']
        pt = d['CV_PTABLE']
        for j, (o, b) in enumerate(self.man['pc_buffers'].values()):
            self.vsharp(pt + 128 + 16 * j, o, b)

    def reset_state(self):
        """Zero persistent buffers between independent sequences."""
        bufs = self.man['buffers']
        for n in ('reset_flag', 'previous_static4', 'still_history4', 'zero_evidence4', 'encode_0_3_float', 'depth_a', 'depth_b'):
            if n in bufs:
                o = bufs[n]['offset']
                sz = int(np.prod(bufs[n]['shape'])) * bufs[n]['itemsize']
                self.pool[o:o + sz] = 0
        # Also zero pyr_prev
        for name, off, sz, keep in TR.TR_VBUF_SPEC:
            if keep:
                self.pool[off:off + sz] = 0

    def _sync_r32f(self, src_off, dst_rgba, tid):
        h, w = dst_rgba.shape[:2]
        raw = self.pool[src_off:src_off + h * w * 4].view('<f4').reshape(h, w)
        dst_rgba[..., 0] = raw
        dst_rgba[..., 1:] = 0.0
        self.lib.rt_set_texture(tid, dst_rgba.ctypes.data, w, h, w, 1)

    def _run_step(self, name):
        s = self.step_by_name[name]
        before = self.oob.value
        st = self.lib.rt_run(self.kern[name], s['gx'], s['gy'], int(self.barrier[name]))
        if st != 0:
            raise RuntimeError(f'{name}: barrier status {st}')
        if self.oob.value != before:
            first = ctypes.c_uint64.in_dll(self.lib, 'g_oob_first').value
            raise RuntimeError(f'{name}: {self.oob.value - before} OOB accesses, first base=0x{first >> 32:x} off=0x{first & 0xffffffff:x}')

    def frame(self, tier, A8, B8, *, cold=False, prev_pyr_valid=False, flag2=0,
              vB=None, zA=None, zB=None, gflags=25, hud_packed=None):
        """Run one full frame of `tier` ('cheap'|'lite'|'full'|'gmv') on uint8 RGB A8, B8 (FH, FW, 3)."""
        if hud_packed is None:
            hud_packed = HS.S.HUD_PACKED
        self.keep = []
        rgba = lambda c: np.ascontiguousarray(  # noqa: E731
            np.concatenate([c.astype(np.uint16) * 257, np.full(c.shape[:2] + (1,), 65535, np.uint16)], 2))
        a_tex, b_tex = rgba(A8), rgba(B8)
        self.keep.extend([a_tex, b_tex])
        self.lib.rt_set_texture(TID['a'], a_tex.ctypes.data, FW, FH, FW, 0)
        self.lib.rt_set_texture(TID['b'], b_tex.ctypes.data, FW, FH, FW, 0)
        self.mid_buf[:] = 0.0
        self.lib.rt_set_texture(TID['mid'], self.mid_buf.ctypes.data, FW, FH, FW, 1)

        t, d, bufs = self.table, self.d, self.man['buffers']
        # Flags at offset 240: [host_reset, cold, stale_bits, 0]
        t[FLAGS // 4:FLAGS // 4 + 4] = [0, 1 if cold else 0, flag2, 0]

        # Depth & MV setup
        has_z = (zA is not None and zB is not None)
        ia, oa, sa = self.bidx['depth_a']
        ib, ob, sb = self.bidx['depth_b']
        if has_z:
            za4 = np.zeros((FH, FW, 4), np.float32); za4[..., 0] = zA
            zb4 = np.zeros((FH, FW, 4), np.float32); zb4[..., 0] = zB
            self.keep.extend([za4, zb4])
            # Populate depth_a via depth_near (as previous frame did)
            t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, 0, 1, 0]
            t[d['CV_GTABLE'] // 4:d['CV_GTABLE'] // 4 + 4] = [0, 0, 0, 0]
            self.lib.rt_set_texture(TID['z'], za4.ctypes.data, FW, FH, FW, 1)
            self.vsharp(BUFFER_BASE + 16 * ib, oa, sa)
            self._run_step('depth_near')
            self.vsharp(BUFFER_BASE + 16 * ib, ob, sb)
            self.lib.rt_set_texture(TID['z'], zb4.ctypes.data, FW, FH, FW, 1)
            zuse = 0 if cold else (0 if tier in ('lite', 'cheap') else 1)
            t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, zuse, 1, 0]
        else:
            t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [0, 0, 0, 0]

        gt = d['CV_GTABLE']
        if tier == 'gmv':
            assert vB is not None
            v4 = np.zeros((FH, FW, 4), np.float32); v4[..., 0] = vB[0]; v4[..., 1] = vB[1]
            self.keep.append(v4)
            self.lib.rt_set_texture(TID['vel'], v4.ctypes.data, FW, FH, FW, 1)
            zuse_g = 1 if (has_z and not cold) else 0
            t[gt // 4:gt // 4 + 4] = [1, zuse_g, np.float32(1.0).view(np.uint32), hud_packed]
            t[d['CV_GFLAGS2'] // 4:d['CV_GFLAGS2'] // 4 + 4] = [gflags, 1 if has_z else 0, 0, 0]
            t[d['CV_PTABLE'] // 4:d['CV_PTABLE'] // 4 + 4] = [0, 0, 0, 0]
        else:
            t[gt // 4:gt // 4 + 4] = [0, 0, 0, 0]
            t[d['CV_GFLAGS2'] // 4:d['CV_GFLAGS2'] // 4 + 4] = [gflags, 0, 0, 0]

        # OTABLE setup (canvas_live.h:2672-2680)
        ot = d['CV_OTABLE']
        if tier in ('lite', 'cheap'):
            own_tier = 1 if tier == 'lite' else 2
            t[ot // 4:ot // 4 + 4] = [own_tier, 1 if (prev_pyr_valid and not cold) else 0, 0, 0]
            for j, (_, off, sz, _) in enumerate(TR.TR_VBUF_SPEC):
                self.vsharp(ot + 16 * (1 + j), off, sz)
        else:
            t[ot // 4:ot // 4 + 32] = 0

        # Ensure T# mask points to masktex initially
        self.lib.rt_set_texture(TID['mask'], self.mask_rife_rgba.ctypes.data, 256, 128, 256, 1)

        # Execute pass order
        for idx in self.orders[tier]:
            name = self.steps[idx]['name']
            if name == 'retain_b':
                continue
            self._run_step(name)
            if name == 'texture_fields':
                self._sync_r32f(bufs['masktex']['offset'], self.mask_rife_rgba, TID['mask'])
            elif name == 'tr_mix_mask':
                self._sync_r32f(bufs['zero_weight']['offset'], self.zero_rgba, TID['zero'])
            elif name == 'zero_q':
                self._sync_r32f(bufs['zero_weight']['offset'], self.zero_rgba, TID['zero'])
            elif name == 'gmv_resolve':
                self._sync_r32f(d['CV_GMV_MASK_OFFSET'], self.mask_gmv_rgba, TID['mask'])
            elif name == 'gmv_post':
                self._sync_r32f(bufs['zero_weight']['offset'], self.zero_rgba, TID['zero'])

        rf = self.pool[bufs['reset_flag']['offset']:bufs['reset_flag']['offset'] + 12].view('<f4').copy()
        prot = self.pool[bufs['protect4']['offset']:bufs['protect4']['offset'] + QH * 512 * 4 * 2].view('<f2').reshape(QH, 512, 4)[:, :QW].astype(np.float32).copy()
        cf = self.pool[bufs['corrected_flow']['offset']:bufs['corrected_flow']['offset'] + QH * QW * 16].view('<f4').reshape(QH, QW, 4).copy()
        zw = self.pool[bufs['zero_weight']['offset']:bufs['zero_weight']['offset'] + QH * QW * 4].view('<f4').reshape(QH, QW).copy()
        return {
            'mid': self.mid_buf[..., :3].transpose(2, 0, 1).copy(),
            'reset_flag': rf,
            'protect4': prot,
            'corrected_flow': cf,
            'zero_weight': zw,
        }


def metrics(mid, A8, B8, Gf, free_mask=None):
    Af = A8.astype(np.float32).transpose(2, 0, 1) / 255.0
    Bf = B8.astype(np.float32).transpose(2, 0, 1) / 255.0
    lm = HS.lum(mid)
    lg = HS.lum(Gf)
    la = HS.lum(Af)
    lb = HS.lum(Bf)
    dl = (lm - lg) * 255.0
    if free_mask is None:
        col = dl.mean(0)
        row = dl.mean(1)
    else:
        col = np.array([dl[:, j][free_mask[:, j]].mean() if free_mask[:, j].any() else 0.0 for j in range(FW)])
        row = np.array([dl[i][free_mask[i]].mean() if free_mask[i].any() else 0.0 for i in range(FH)])

    def width(prof, side):
        p = prof if side == 0 else prof[::-1]
        n = 0
        while n < len(p) and abs(p[n]) > 2.0:
            n += 1
        return n

    # Check if mid is strictly darker than BOTH A(p) and B(p) by > 2/255 in the 64 px border
    border = np.zeros((FH, FW), bool)
    border[:, :64] = True; border[:, -64:] = True; border[:64, :] = True; border[-64:, :] = True
    if free_mask is not None:
        border &= free_mask
    darker_both = (lm < np.minimum(la, lb) - 2.0 / 255.0) & border
    return dict(
        edgeL=round(float(col[:64].mean()), 2),
        edgeR=round(float(col[-64:].mean()), 2),
        edgeT=round(float(row[:64].mean()), 2),
        edgeB=round(float(row[-64:].mean()), 2),
        wL=width(col, 0), wR=width(col, 1), wT=width(row, 0), wB=width(row, 1),
        minL=round(float(col[:64].min()), 2), minR=round(float(col[-64:].min()), 2),
        minT=round(float(row[:64].min()), 2), minB=round(float(row[-64:].min()), 2),
        centre=round(float(col[400:1500].mean()), 2),
        dark_both_pct=round(float(darker_both.sum() / max(1, border.sum()) * 100.0), 2),
    ), col, row


def run_synth(runner, tiers, Ds, diags, gflags, save):
    big = HS.scene(FH + 1200, FW + 1200)
    u8 = lambda I: (np.clip(I, 0, 1) * 255 + .5).astype(np.uint8)  # noqa: E731
    y, x = np.mgrid[0:FH, 0:FW]
    r = np.hypot(x - HS.HUD_C[0], y - HS.HUD_C[1])
    ty0, ty1, tx0, tx1 = HS.TEXT
    ov, al = HS.overlays()
    free = (al == 0) & ~(r <= HS.HUD_R + 70) & ~((y >= ty0 - 70) & (y < ty1 + 70))

    def crop_put(ox, oy):
        m = 600
        I = big[m + oy:m + oy + FH, m + ox:m + ox + FW]
        return I * (1 - al[..., None]) + ov * al[..., None]

    cases = [(D, 0) for D in Ds] + diags
    print('=== SYNTHETIC PANS (warmed: 1 prior pan step + target pan step) ===', flush=True)
    for tier in tiers:
        for D, Dy in cases:
            runner.reset_state()
            # 2-frame warm-up sequence: (-D, -Dy) -> (0, 0) [cold], then (0, 0) -> (D, Dy) [warm]
            A0, B0 = u8(crop_put(-D, -Dy)), u8(crop_put(0, 0))
            A1, B1 = B0, u8(crop_put(D, Dy))
            G = .5 * (crop_put(int(np.floor(D / 2)), int(np.floor(Dy / 2))) +
                      crop_put(int(np.ceil(D / 2)), int(np.ceil(Dy / 2))))
            Gq = (u8(G).astype(np.float32) / 255.0).transpose(2, 0, 1)
            vB = np.zeros((2, FH, FW), np.float32); vB[0] = D; vB[1] = Dy
            z = np.full((FH, FW), 0.5, np.float32)

            runner.frame(tier, A0, B0, cold=True, prev_pyr_valid=False, vB=vB, zA=z, zB=z, gflags=gflags)
            res = runner.frame(tier, A1, B1, cold=False, prev_pyr_valid=True, vB=vB, zA=z, zB=z, gflags=gflags)
            m, col, row = metrics(res['mid'], A1, B1, Gq, free)
            out = dict(tier=tier, D=D, Dy=Dy, reset=float(res['reset_flag'][0]),
                       prot_max=round(float(res['protect4'][..., 0].max()), 2),
                       trust_gt60=int((res['protect4'][..., 1] > 0.6).sum()),
                       zw_min=round(float(res['zero_weight'].min()), 3),
                       zw_max=round(float(res['zero_weight'].max()), 3), **m)
            print(out, flush=True)
            if save:
                from PIL import Image
                sd = Path(save); sd.mkdir(parents=True, exist_ok=True)
                m8 = (np.clip(res['mid'].transpose(1, 2, 0), 0, 1) * 255 + .5).astype(np.uint8)
                Image.fromarray(m8[::2, ::2]).save(sd / f'synth_{tier}_d{D}_dy{Dy}.png')

    print('=== SYNTHETIC STAND-THEN-TURN (2 static frames -> sudden fast pan D=150, Dy=0) ===', flush=True)
    for tier in tiers:
        runner.reset_state()
        A0 = u8(crop_put(0, 0))
        B1 = u8(crop_put(150, 0))
        G = .5 * (crop_put(75, 0) + crop_put(75, 0))
        Gq = (u8(G).astype(np.float32) / 255.0).transpose(2, 0, 1)
        v0 = np.zeros((2, FH, FW), np.float32)
        v1 = np.zeros((2, FH, FW), np.float32); v1[0] = 150
        z = np.full((FH, FW), 0.5, np.float32)
        # Small 1px jitter on static frames so cut_pause doesn't flag pause=1
        Aj = u8(crop_put(1, 0))
        runner.frame(tier, A0, Aj, cold=True, prev_pyr_valid=False, vB=v0, zA=z, zB=z, gflags=gflags)
        runner.frame(tier, Aj, A0, cold=False, prev_pyr_valid=True, vB=v0, zA=z, zB=z, gflags=gflags)
        res = runner.frame(tier, A0, B1, cold=False, prev_pyr_valid=True, vB=v1, zA=z, zB=z, gflags=gflags)
        m, _, _ = metrics(res['mid'], A0, B1, Gq, free)
        print(dict(tier=tier, mode='stand_then_150', reset=float(res['reset_flag'][0]),
                   trust_gt60=int((res['protect4'][..., 1] > 0.6).sum()), **m), flush=True)


def run_real(runner, tiers, picks, gflags, save):
    import torch
    import core as C
    import shader_check as S
    print('=== CAPTURED FAST PANS (warmed on k-4, k-2, k) ===', flush=True)
    for pk in picks:
        b, k_str = pk.split(':')
        k = int(k_str)
        g = C.to_gpu(C.load_burst(C.DUMPS / b))
        trips = []
        for kk in (k - 4, k - 2, k):
            with torch.no_grad():
                t = C.triplet(g, kk)
            A, B, vB, zA, zB, vAq = S.to_np(t)
            G = (t['G'].permute(1, 2, 0).cpu().numpy() * 255 + .5).astype(np.uint8)
            trips.append((A, B, vB, zA, zB, G))
        del g
        for tier in tiers:
            runner.reset_state()
            for j, (A, B, vB, zA, zB, G) in enumerate(trips):
                res = runner.frame(tier, A, B, cold=(j == 0), prev_pyr_valid=(j > 0),
                                   vB=vB, zA=zA, zB=zB, gflags=gflags)
            A, B, vB, zA, zB, G = trips[-1]
            Gf = G.astype(np.float32).transpose(2, 0, 1) / 255.0
            m, col, row = metrics(res['mid'], A, B, Gf, None)
            out = dict(tier=tier, src=pk, vx=round(float(np.median(vB[0])), 1),
                       vy=round(float(np.median(vB[1])), 1),
                       reset=float(res['reset_flag'][0]),
                       prot_cells=int((res['protect4'][..., 0] > 0).sum()),
                       trust_gt60=int((res['protect4'][..., 1] > 0.6).sum()), **m)
            print(out, flush=True)
            if save:
                from PIL import Image
                sd = Path(save); sd.mkdir(parents=True, exist_ok=True)
                m8 = (np.clip(res['mid'].transpose(1, 2, 0), 0, 1) * 255 + .5).astype(np.uint8)
                Image.fromarray(np.concatenate([G, m8], 0)[::2, ::2]).save(sd / f'real_{tier}_{b}_k{k}.png')


def main():
    a = sys.argv[1:]
    gen, work = a[0], a[1]
    tiers = a[a.index('--tiers') + 1].split(',') if '--tiers' in a else ['cheap', 'lite']
    Ds = [int(v) for v in a[a.index('--d') + 1].split(',')] if '--d' in a else [60, -60, 100, -100, 150, -150, 200, -200]
    diags = []
    if '--diag' in a:
        for pair in a[a.index('--diag') + 1].split(','):
            dx, dy = pair.split(':')
            diags.append((int(dx), int(dy)))
    else:
        diags = [(150, 60), (-150, -60)]
    gflags = int(a[a.index('--gflags') + 1]) if '--gflags' in a else 25
    save = a[a.index('--save') + 1] if '--save' in a else None
    picks = a[a.index('--real') + 1].split(',') if '--real' in a else []

    runner = TierRunner(gen, work, tiers)
    if '--no-synth' not in a:
        run_synth(runner, tiers, Ds, diags, gflags, save)
    if picks:
        run_real(runner, tiers, picks, gflags, save)


if __name__ == '__main__':
    main()
