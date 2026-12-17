"""F4: pcnet's game-vector reads on a gv_wide target, on the CPU (tools/canvas_equiv lowering, console pool layout and
descriptors), synthetic frames, no torch.

Every pcnet kernel that reads the game vector (pc_cell, pc_feat, pc_out, pc_vcopy and the variants pc_out_720,
pc_feat_y, pc_out_y, pc_out_720_y) plus the rest of the net order runs on one frame pair:

  std:  the build before F4 (OLD_GEN, d092dc3) and the F4 build (NEW_GEN) on a standard target (ptable flags.z / .w 0),
        title scale 1 with F1q on and title scale .75 with F1q off, a vector field with NaN / +-inf / +-3000 / -0
        samples: every buffer and texture the kernels write must be equal bit for bit (gmv_vec, corrected_flow,
        cellstat, nbr, h0, h0 of pc_feat_y, the 12 logits, mid of pc_out / pc_out_720 / pc_out_y / pc_out_720_y, vprev).
  wide: the F4 build on a gv_wide target (gmv_splat_w, gwide decode, a 960x540 FLOAT '-uv' target and a 2560x1440
        UNORM-like 'a * raw + b' target, NaN texels in the FLOAT one) against the same F4 build on a standard 1920x1080
        target that holds the decoded vector of the texel gmv_splat_w maps each display pixel to (numpy: floor((p + .5)
        * (float)size * (1.f / 1920)), clamped; v = raw * a + b in FP32), title scale 1: every output bit for bit, so
        every pcnet read on the wide target is the decoded vector at gmv_splat_w's texel. Directly too: vprev of the
        wide run == FP16(4 x gmv_splat_w's D) wherever gmv_splat_w has a vector (|v| < 1024), NaN texels -> 0 both.
Usage: wide_check.py OLD_GEN NEW_GEN WORK_DIR   (GEN = classic/canvas/build.py --out folder)   exit 0 = all equal"""
import ctypes
import json
import re
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'canvas_equiv'))
sys.path.insert(0, str(HERE.parents[1] / 'classic' / 'canvas'))
import cpuir                  # noqa: E402
from equiv import linker      # noqa: E402
from emit import TEXTURES, BUFFER_BASE   # noqa: E402

QH, QW, FH, FW = 270, 480, 1080, 1920
MAIN = ['depth_near', 'gmv_clear', 'gmv_splat', 'gmv_resolve', 'pc_cell', 'pc_splat', 'pc_resolve', 'pc_nbr', 'pc_feat',
        'pc_l1', 'pc_pool', 'pc_d1', 'pc_d2', 'pc_d3', 'pc_l5a', 'pc_l5', 'pc_out']
EXTRA = ['gmv_splat_w', 'pc_out_720', 'pc_feat_y', 'pc_out_y', 'pc_out_720_y', 'pc_vcopy']
TID = dict(a=1, b=2, mid=3, corrected=4, vel=5, z=6, lg0=7, lg1=8, lg2=9, a4=10, b4=11, history=12)
BASE_OF = {'gmv_splat_w': 'gmv_splat', 'pc_out_720': 'pc_out', 'pc_feat_y': 'pc_feat', 'pc_out_y': 'pc_out',
           'pc_out_720_y': 'pc_out'}
FIBERS = ('pc_cell', 'pc_feat', 'pc_feat_y', 'gmv_splat', 'gmv_splat_w', 'depth_near')   # LDS + barriers / ds_swizzle: lanes as fibers


class Kernels:
    def __init__(self, gen, work):
        self.gen = Path(gen)
        self.man = json.loads((gen / 'manifest.json').read_text())
        plan = (gen / 'canvas_plan.h').read_text()
        self.d = {k: int(v) for k, v in re.findall(r'#define (CV_\w+) (\d+)u', plan)}
        names = MAIN + EXTRA
        dll = cpuir.build_dll(gen / 'ir', names, work, linker(work.parent))
        lib = self.lib = ctypes.CDLL(str(dll))
        if cpuir.WIN:
            k32 = ctypes.windll.kernel32
            lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                               ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')])
        lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
        self.kern = {n: ctypes.cast(getattr(lib, 'k_' + n), ctypes.c_void_p).value for n in names}
        self.steps = {s['name']: s for s in self.man['steps']}
        self.pool_bytes = self.man['pool_bytes']
        self.pool = np.zeros(self.pool_bytes + 64, np.uint8)
        ctypes.c_void_p.in_dll(lib, 'g_pool').value = self.pool.ctypes.data
        ctypes.c_uint64.in_dll(lib, 'g_pool_bytes').value = self.pool_bytes
        self.table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, 'g_table'))
        self.oob = ctypes.c_uint64.in_dll(lib, 'g_oob')
        self.keep = []
        self.lax = False   # out-of-range texel loads allowed (0, as the hardware): the pre-F4 raw read of a small target

    def vsharp(self, at, off, size):
        self.table[at // 4:at // 4 + 4] = [off, 0, size, 0x27FAC]

    def layout(self, scale, f1q, wide):
        """wide: None or (width, height, ax, ay, bx, by) of the velocity target"""
        t, d, bufs = self.table, self.d, self.man['buffers']
        t[:] = 0
        self.bidx = {}
        for i, (name, b) in enumerate(bufs.items()):
            size = int(np.prod(b['shape'])) * b['itemsize']
            self.vsharp(BUFFER_BASE + 16 * i, b['offset'], size)
            self.bidx[name] = (i, b['offset'], size)
        gt, pt = d['CV_GTABLE'], d['CV_PTABLE']
        for j, n in enumerate(('GMV_KEY', 'GMV_VEC', 'GMV_MASK', 'GMV_STATS')):
            self.vsharp(gt + 64 + 16 * j, d[f'CV_{n}_OFFSET'], d[f'CV_{n}_BYTES'])
        t[gt // 4:gt // 4 + 4] = [1, 1, np.float32(scale).view(np.uint32), 0]
        t[(gt + 128) // 4:(gt + 128) // 4 + 2] = [4, f1q]
        tw, th = (wide[0], wide[1]) if wide else (FW, FH)
        t[(gt + 32) // 4] = TID['vel']
        t[(gt + 32) // 4 + 2] = (tw - 1) | ((th - 1) << 14)
        pf = [1, 0, 0, 0]
        if wide:
            t[d['CV_GWIDE'] // 4:d['CV_GWIDE'] // 4 + 4] = np.array(wide[2:6], np.float32).view(np.uint32)
            sx, sy = wide_scale(tw, th)
            pf[2:4] = [int(sx.view(np.uint32)), int(sy.view(np.uint32))]
        t[pt // 4:pt // 4 + 4] = pf
        t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, 1, 1, 0]
        t[d['CV_ZTEX'] // 4] = TID['z']
        for j, (o, b) in enumerate(self.man['pc_buffers'].values()):
            self.vsharp(pt + 128 + 16 * j, o, b)
        if 'CV_PC_WB' in d:
            self.vsharp(d['CV_PC_WB'], d['CV_WEIGHT_OFFSET'] + d['CV_PC_WB_VQ_OFFSET'], d['CV_PC_WB_BYTES'])
        for j in range(3):
            t[(pt + 32 * (j + 1)) // 4] = TID[f'lg{j}']
        for n in ('a', 'b', 'mid', 'corrected', 'a4', 'b4', 'history'):
            t[TEXTURES[n] // 4] = TID[n]
        pc = self.man['pc_buffers']
        for j in range(3):
            self.lib.rt_set_texture(TID[f'lg{j}'], self.pool.ctypes.data + pc[f'lg{j}'][0], QW, QH, QW, 2)
        cf = bufs['corrected_flow']['offset']
        self.lib.rt_set_texture(TID['corrected'], self.pool.ctypes.data + cf, QW, QH, QW, 1)
        z4 = np.zeros((QH, QW, 4), np.float32)
        self.keep.append(z4)
        for n in ('a4', 'b4'):
            self.lib.rt_set_texture(TID[n], z4.ctypes.data, QW, QH, QW, 1)

    def view(self, off, dtype, n):
        return self.pool[off:off + n * np.dtype(dtype).itemsize].view(dtype)

    def tex(self, name, arr, kind):
        arr = np.ascontiguousarray(arr)
        self.keep.append(arr)
        h, w = arr.shape[:2]
        self.lib.rt_set_texture(TID[name], arr.ctypes.data, w, h, w, kind)
        return arr

    def run(self, name):
        s = self.steps[BASE_OF.get(name, name)]
        before = self.oob.value
        assert self.lib.rt_run(self.kern[name], s['gx'], s['gy'], int(name in FIBERS)) == 0, name
        assert self.oob.value == before or self.lax, (name, self.oob.value - before)

    def frame(self, sc, vel, scale, f1q, wide=None):
        """sc: scene (A, B, Y, CoCg, zA, zB, vAq); vel (H, W, 4) float32 velocity texels of the target"""
        self.keep = []
        self.layout(scale, f1q, wide)
        self.pool[:] = 0
        if 'CV_PC_WB' in self.d:
            wb = (self.gen / 'pc_wb_vq.bin').read_bytes()
            wo = self.d['CV_WEIGHT_OFFSET'] + self.d['CV_PC_WB_VQ_OFFSET']
            self.pool[wo:wo + len(wb)] = np.frombuffer(wb, np.uint8)
        bufs, pc = self.man['buffers'], self.man['pc_buffers']
        self.tex('a', sc['A'], 0)
        self.tex('b', sc['B'], 0)
        self.tex('history', sc['CoCg'], 1)
        mid = self.tex('mid', np.zeros((FH, FW, 4), np.float32), 1)
        self.tex('vel', vel, 1)
        # depth_near for A into depth_a (depth_b's descriptor pointed at depth_a), then for B
        ia, oa, sa = self.bidx['depth_a']
        ib, ob, sb = self.bidx['depth_b']
        self.tex('z', sc['zA'], 1)
        self.vsharp(BUFFER_BASE + 16 * ib, oa, sa)
        self.run('depth_near')
        self.vsharp(BUFFER_BASE + 16 * ib, ob, sb)
        self.tex('z', sc['zB'], 1)
        self.run('depth_near')
        self.view(pc['vprev'][0], '<f2', QH * QW * 2)[:] = sc['vAq'].ravel()
        out = {}
        vo = self.d['CV_GMV_VEC_OFFSET']
        for n in MAIN[1:]:
            if n == 'gmv_splat' and wide:
                n = 'gmv_splat_w'
            self.run(n)
            if n.startswith('gmv_splat'):
                out['gmv_vec'] = self.view(vo, '<u4', QH * QW * 2).copy()
            if n == 'gmv_resolve':   # speed3: the photometric check / gvfit blocks and the mask too
                out['gmv_stats'] = self.view(self.d['CV_GMV_STATS_OFFSET'], '<u4', self.d['CV_GMV_STATS_BYTES'] // 4).copy()
                out['gmv_mask'] = self.view(self.d['CV_GMV_MASK_OFFSET'], '<u4', QH * QW).copy()
            if n == 'pc_nbr':
                out['cellstat'] = self.view(pc['cellstat'][0], '<u4', QH * QW * 4).copy()
                out['nbr'] = self.view(pc['nbr'][0], '<u2', QH * QW * 4).copy()
            if n == 'pc_feat':
                out['h0'] = np.concatenate([self.view(pc['h0a'][0], '<u2', 4 * QH * QW),
                                            self.view(pc['h0b'][0], '<u2', 8 * QH * QW)])
        out['corrected_flow'] = self.view(bufs['corrected_flow']['offset'], '<u4', QH * QW * 4).copy()
        out['logits'] = np.concatenate([self.view(pc[f'lg{j}'][0], '<u2', QH * QW * 4) for j in range(3)])
        out['mid'] = mid.view(np.uint32).copy()
        mid7 = self.tex('mid', np.zeros((720, 1280, 4), np.float32), 1)
        self.run('pc_out_720')
        out['mid720'] = mid7.view(np.uint32).copy()
        # pc-lite Y + CoCg: A as Y (channel 0) + CoCg (history, 960x540); cellstat + nbr + the logits of the main chain
        self.view(pc['cellstat'][0], '<u4', QH * QW * 4)[:] = out['cellstat']
        self.view(pc['nbr'][0], '<u2', QH * QW * 4)[:] = out['nbr']
        self.tex('a', sc['Y'], 1)
        self.run('pc_feat_y')
        out['h0_y'] = np.concatenate([self.view(pc['h0a'][0], '<u2', 4 * QH * QW),
                                      self.view(pc['h0b'][0], '<u2', 8 * QH * QW)])
        for j in range(3):
            self.view(pc[f'lg{j}'][0], '<u2', QH * QW * 4)[:] = out['logits'][j * QH * QW * 4:(j + 1) * QH * QW * 4]
        midy = self.tex('mid', np.zeros((FH, FW, 4), np.float32), 1)
        self.run('pc_out_y')
        out['mid_y'] = midy.view(np.uint32).copy()
        mid7y = self.tex('mid', np.zeros((720, 1280, 4), np.float32), 1)
        self.run('pc_out_720_y')
        out['mid720_y'] = mid7y.view(np.uint32).copy()
        self.run('pc_vcopy')
        out['vprev'] = self.view(pc['vprev'][0], '<u2', QH * QW * 2).copy()
        return out


def wide_scale(tw, th):
    """canvas_live.h: (float)w * (1.f / 1920), (float)h * (1.f / 1080); gmv_splat_w the same in FP32"""
    return np.float32(tw) * np.float32(1 / FW), np.float32(th) * np.float32(1 / FH)


def decoded_field(raw, ax, ay, bx, by):
    """the display field a standard target must hold for the same reads: per display pixel p the texel gmv_splat_w
    maps it to (floor((p + .5) * sx), clamped) and v = raw * a + b in FP32"""
    th, tw = raw.shape[:2]
    sx, sy = wide_scale(tw, th)
    px = np.floor((np.arange(FW, dtype=np.float32) + np.float32(.5)) * sx).astype(np.int64).clip(0, tw - 1)
    py = np.floor((np.arange(FH, dtype=np.float32) + np.float32(.5)) * sy).astype(np.int64).clip(0, th - 1)
    r = raw[py][:, px]
    v = np.zeros((FH, FW, 4), np.float32)
    with np.errstate(invalid='ignore', over='ignore'):
        v[..., 0] = r[..., 0] * np.float32(ax) + np.float32(bx)
        v[..., 1] = r[..., 1] * np.float32(ay) + np.float32(by)
    return v


def smooth(rng, h, w, cells, lo, hi):
    g = rng.uniform(lo, hi, (cells + 1, cells * w // h + 2)).astype(np.float32)
    ys = np.linspace(0, cells, h, dtype=np.float32)
    xs = np.linspace(0, cells * w // h + 1, w, dtype=np.float32)
    y0, x0 = ys.astype(int).clip(0, g.shape[0] - 2), xs.astype(int).clip(0, g.shape[1] - 2)
    fy, fx = (ys - y0)[:, None], (xs - x0)[None]
    return ((g[y0][:, x0] * (1 - fx) + g[y0][:, x0 + 1] * fx) * (1 - fy) +
            (g[y0 + 1][:, x0] * (1 - fx) + g[y0 + 1][:, x0 + 1] * fx) * fy).astype(np.float32)


def scene(seed):
    rng = np.random.default_rng(seed)
    rgb = lambda: np.stack([smooth(rng, FH, FW, 12, 0, 1) for _ in range(3)], 2) * .8 + \
        rng.uniform(0, .2, (FH, FW, 3)).astype(np.float32)   # noqa: E731
    A, B = rgb(), rgb()
    to16 = lambda c: np.concatenate([np.round(c * 255).astype(np.uint16) * 257,   # noqa: E731
                                     np.full(c.shape[:2] + (1,), 65535, np.uint16)], 2)
    Y = np.zeros((FH, FW, 4), np.float32)
    Y[..., 0] = np.round((A[..., 0] * .25 + A[..., 1] * .5 + A[..., 2] * .25) * 255) / 255
    CoCg = np.zeros((FH // 2, FW // 2, 4), np.float32)
    CoCg[..., 0] = np.round((A[::2, ::2, 0] - A[::2, ::2, 2]) * 127.5 + 128) / 255
    CoCg[..., 1] = np.round((A[::2, ::2, 1] * .5 - (A[::2, ::2, 0] + A[::2, ::2, 2]) * .25) * 255 + 128) / 255
    z = lambda: np.concatenate([smooth(rng, FH, FW, 8, .02, .9)[..., None],   # noqa: E731
                                np.zeros((FH, FW, 3), np.float32)], 2)
    vAq = np.stack([smooth(rng, QH, QW, 6, -14, 14), smooth(rng, QH, QW, 6, -9, 9)], 2).astype(np.float16)
    return dict(A=to16(A), B=to16(B), Y=Y, CoCg=CoCg, zA=z(), zB=z(), vAq=vAq, rng=rng)


def std_field(rng):
    v = np.zeros((FH, FW, 4), np.float32)
    v[..., 0] = smooth(rng, FH, FW, 9, -24, 24)
    v[..., 1] = smooth(rng, FH, FW, 9, -12, 12)
    n = FH * FW // 2000
    for val in (np.nan, np.inf, -np.inf, 3000., -3000., -0.):
        ys, xs = rng.integers(0, FH, n), rng.integers(0, FW, n)
        v[ys, xs, rng.integers(0, 2, n)] = val
    return v


def diff(a, b):
    return {k: int((a[k] != b[k]).sum()) for k in a if (a[k] != b[k]).any()}


def main():
    old_gen, new_gen, work = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    sc = scene(4)
    rng = sc['rng']
    KO = Kernels(old_gen, work / 'old')
    KN = Kernels(new_gen, work / 'new')
    bad, rows = [], []
    # std: old == new on a standard target
    vstd = std_field(rng)
    for scale, f1q in ((1., 1), (.75, 0)):
        o = KO.frame(sc, vstd, scale, f1q)
        n = KN.frame(sc, vstd, scale, f1q)
        dd = diff(o, n)
        rows.append(f'std scale {scale} f1q {f1q}: {len(o)} outputs, ' + ('all bit-equal' if not dd else f'DIFFER {dd}'))
        bad += [f'std {scale} {f1q} {dd}'] if dd else []
    # wide: F4 on a gv_wide target == F4 on a standard target holding the decoded field
    v0 = vstd[..., :2].copy()
    v0[~np.isfinite(v0) | (np.abs(v0) > 100)] = 0
    for tw, th, dec, f1q in ((960, 540, (-1920., -1080., 0., 0.), 1), (2560, 1440, (40., 24., -20., -12.), 0)):
        raw = np.zeros((th, tw, 4), np.float32)
        ys = (np.arange(th) * FH // th)[:, None]
        xs = (np.arange(tw) * FW // tw)[None]
        for c in range(2):    # the display field at the texel, encoded: raw = (v - b) / a
            raw[..., c] = (v0[ys, xs, c] - dec[2 + c]) / dec[c]
        if f1q:
            m = rng.integers(0, th * tw, th * tw // 3000)
            raw.reshape(-1, 4)[m, 0] = np.nan
        w = KN.frame(sc, raw, 1., f1q, (tw, th) + dec)
        ref = decoded_field(raw, *dec)
        s = KN.frame(sc, ref, 1., f1q)
        dd = diff(w, s)
        dd.pop('gmv_stats', None)   # gvfit block 1 holds the raw (undecoded) texel value: differs by design here
        # vprev of the wide run == FP16(4 x gmv_splat_w's D) where gmv_splat_w has a vector (D != 0 or the decode is 0)
        D = w['gmv_vec'].view(np.float32).reshape(QH, QW, 2)
        vp = w['vprev'].view(np.float16).reshape(QH, QW, 2).astype(np.float32)
        exp = np.clip(D * 4, -1024, 1024).astype(np.float16).astype(np.float32)
        # a NaN x texel: gmv_splat_w drops the cell (D = 0, 0), pcnet's clean is per axis (x 0, y kept) as on standard
        # targets (core.to_gpu): there only x == 0 is required
        nanx = (D == 0).all(2) & (vp[..., 0] == 0) & (vp[..., 1] != 0)
        ne = int(((vp != exp).any(2) & ~nanx).sum())
        moving = int((np.abs(D) > 0).any(2).sum())
        rows.append(f'wide {tw}x{th} decode {dec} f1q {f1q}: {len(w)} outputs vs the decoded standard field '
                    + ('all bit-equal' if not dd else f'DIFFER {dd}')
                    + f'; vprev == 4 x gmv_splat_w D: {QH * QW - ne - int(nanx.sum())}/{QH * QW} cells ({moving} moving), '
                    f'{int(nanx.sum())} NaN-x cells: x 0 in both, y kept by the per-axis clean, {ne} other differences')
        bad += ([f'wide {tw} {dd}'] if dd else []) + ([f'wide {tw} vprev {ne}'] if ne else [])
        assert moving > QH * QW // 2, moving
        if f1q:   # sensitivity: the build before F4 (raw read, no decode) on the same wide frame is far from the reference
            KO.lax = True
            dold = diff(KO.frame(sc, raw, 1., f1q, (tw, th) + dec), s)
            KO.lax = False
            rows.append(f'  before F4 on that frame: {len(dold)} of {len(s)} outputs differ ({dold.get("vprev", 0)} vprev halves)')
            bad += [] if len(dold) >= 8 else ['the check does not see the raw read']
    for r in rows:
        print(r, flush=True)
    print('wide_check:', 'all equal' if not bad else f'MISMATCH {bad}')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
