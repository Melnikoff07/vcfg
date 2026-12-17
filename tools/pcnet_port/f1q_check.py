"""F1q: the generated depth_near / gmv_splat / gmv_splat_w / pc_vcopy kernels on the CPU (tools/canvas_equiv lowering,
console descriptors) against halo.py's quarter_nearest (the torch reference of the F1q study) on real triplets.

Per triplet (B's game vector vB and reverse-Z depth zB): depth_near (depth_b), gmv_clear, gmv_splat (gmv_vec = D =
v / 4, scale 1), gmv_splat_w (gwide 1 0 1 0: raw = display px), pc_vcopy (vprev FP16), with gflags2.y = 1 (F1q on) and
= 0 (off). The kernels pick the nearest depth sample themselves (depth.f1q_sample, from the depth T#). Bit-exact:
  on:  gmv_vec of gmv_splat and of gmv_splat_w == quarter_nearest(vB, zB) / 4 (VMAX rule),
       vprev == FP16(clean(quarter_nearest(vB, zB)))
  off: the same against vB at (2, 2) (the build before F1q); noz: on, but zflags.x = 0 (no depth this frame) -> (2, 2)
  both: depth_b == near_cells(zB); once: normal Z (1 - zB, zflags.z 0) against quarter_nearest(vB, -(1 - zB))
Usage: f1q_check.py GEN_DIR WORK_DIR HALO_DIR [--val N] [--fast N] [--out JSON]"""
import ctypes, json, re, sys
from pathlib import Path
import numpy as np
import torch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'canvas_equiv'))
sys.path.insert(0, str(HERE.parents[1] / 'classic' / 'canvas'))
import cpuir                  # noqa: E402
from equiv import linker      # noqa: E402
from emit import TEXTURES, BUFFER_BASE   # noqa: E402

QH, QW, FH, FW = 270, 480, 1080, 1920
NAMES = ['depth_near', 'gmv_clear', 'gmv_splat', 'gmv_splat_w', 'pc_vcopy']
TID = dict(vel=5, z=6)


class Kernels:
    def __init__(self, gen, work):
        man = self.man = json.loads((gen / 'manifest.json').read_text())
        plan = (gen / 'canvas_plan.h').read_text()
        self.d = {k: int(v) for k, v in re.findall(r'#define (CV_\w+) (\d+)u', plan)}
        dll = cpuir.build_dll(gen / 'ir', NAMES, work, linker(work.parent))
        lib = self.lib = ctypes.CDLL(str(dll))
        k32 = ctypes.windll.kernel32
        lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                           ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')])
        lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
        self.kern = {n: ctypes.cast(getattr(lib, 'k_' + n), ctypes.c_void_p).value for n in NAMES}
        steps = {s['name']: s for s in man['steps']}
        self.grid = {n: (steps['gmv_splat' if n == 'gmv_splat_w' else n]['gx'], steps['gmv_splat' if n == 'gmv_splat_w' else n]['gy'])
                     for n in NAMES}
        self.pool = np.zeros(man['pool_bytes'] + 64, np.uint8)
        ctypes.c_void_p.in_dll(lib, 'g_pool').value = self.pool.ctypes.data
        ctypes.c_uint64.in_dll(lib, 'g_pool_bytes').value = man['pool_bytes']
        self.table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, 'g_table'))
        self.oob = ctypes.c_uint64.in_dll(lib, 'g_oob')
        self.keep = []
        t, d = self.table, self.d
        t[:] = 0
        self.buf = {}
        for i, (name, b) in enumerate(man['buffers'].items()):
            size = int(np.prod(b['shape'])) * b['itemsize']
            self.vsharp(BUFFER_BASE + 16 * i, b['offset'], size)
            self.buf[name] = (b['offset'], size)
        gt, pt = d['CV_GTABLE'], d['CV_PTABLE']
        for j, n in enumerate(('GMV_KEY', 'GMV_VEC', 'GMV_MASK', 'GMV_STATS')):
            self.vsharp(gt + 64 + 16 * j, d[f'CV_{n}_OFFSET'], d[f'CV_{n}_BYTES'])
        t[gt // 4:gt // 4 + 4] = [1, 1, np.float32(1.0).view(np.uint32), 0]
        t[(gt + 32) // 4] = TID['vel']
        t[(gt + 32) // 4 + 2] = (FW - 1) | ((FH - 1) << 14)          # T# width / height (gmv_splat_w maps by them)
        t[d['CV_GWIDE'] // 4:d['CV_GWIDE'] // 4 + 4] = np.array([1, 1, 0, 0], np.float32).view(np.uint32)
        t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, 1, 1, 0]
        t[d['CV_ZTEX'] // 4] = TID['z']
        for j, (o, b) in enumerate(man['pc_buffers'].values()):
            self.vsharp(pt + 128 + 16 * j, o, b)

    def vsharp(self, at, off, size):
        self.table[at // 4:at // 4 + 4] = [off, 0, size, 0x27FAC]

    def view(self, off, dtype, n):
        return self.pool[off:off + n * np.dtype(dtype).itemsize].view(dtype)

    def tex(self, name, arr):
        arr = np.ascontiguousarray(arr)
        self.keep.append(arr)
        h, w = arr.shape[:2]
        self.lib.rt_set_texture(TID[name], arr.ctypes.data, w, h, w, 1)

    def run(self, name):
        before = self.oob.value
        fib = int(name.startswith(('gmv_splat', 'depth_near')))   # ds_swizzle (zidx store, speed3): lanes as fibers
        assert self.lib.rt_run(self.kern[name], *self.grid[name], fib) == 0, name
        assert self.oob.value == before, (name, self.oob.value - before)

    def frame(self, vB, zB, on, zread=1):
        """vB (2, H, W) float32, zB (H, W) float32 (reverse Z); on = gflags2.y; zread = zflags.x"""
        self.keep = []
        d = self.d
        self.table[(d['CV_GTABLE'] + 128) // 4:(d['CV_GTABLE'] + 128) // 4 + 4] = [4, int(on), 0, 0]
        self.table[d['CV_ZFLAGS'] // 4] = zread
        v4 = np.zeros((FH, FW, 4), np.float32); v4[..., 0] = vB[0]; v4[..., 1] = vB[1]
        z4 = np.zeros((FH, FW, 4), np.float32); z4[..., 0] = zB
        self.tex('vel', v4)
        self.tex('z', z4)
        self.pool[:] = 0xFF                               # nothing read that this frame did not write
        self.view(self.buf['reset_flag'][0], '<f4', 3)[:] = 0
        out = {}
        self.run('depth_near')
        out['depth_b'] = self.view(self.buf['depth_b'][0], '<f2', QH * QW).reshape(QH, QW).astype(np.float32)
        vo = d['CV_GMV_VEC_OFFSET']
        for n in ('gmv_splat', 'gmv_splat_w'):
            self.view(vo, np.uint8, QH * QW * 8)[:] = 0xFF
            self.run('gmv_clear')
            self.run(n)
            out[n] = self.view(vo, '<f4', QH * QW * 2).reshape(QH, QW, 2).transpose(2, 0, 1).copy()
        self.run('pc_vcopy')
        vp = self.man['pc_buffers']['vprev'][0]
        out['vprev'] = self.view(vp, '<f2', QH * QW * 2).reshape(QH, QW, 2).transpose(2, 0, 1).copy()
        return out


def main():
    gen, work, halo_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    args = sys.argv[4:]
    nval = int(args[args.index('--val') + 1]) if '--val' in args else 4
    nfast = int(args[args.index('--fast') + 1]) if '--fast' in args else 2
    outp = Path(args[args.index('--out') + 1]) if '--out' in args else work / 'f1q_check.json'
    K = Kernels(gen, work)
    saved = sys.argv
    sys.argv = ['halo.py', 'check', str(work / 'halo_unused'), '--val']
    sys.path.insert(0, str(halo_dir))
    import halo                                          # noqa: E402  (loads its net; only its data / F1q code used)
    sys.argv = saved
    import core as C                                     # noqa: E402  (pcnet core, on sys.path through halo)
    picks = [('val', r) for r in halo.triplets()[:nval]]
    halo.VAL = False
    picks += [('fast', r) for r in halo.triplets()[:nfast]]
    rows = []
    for kind, r in picks:
        t = halo.load(r)
        vB, zB = t['vB'].float(), t['zB'].float()
        vq = halo.quarter_nearest(vB, zB)                                       # (2, QH, QW), torch / CUDA
        v22 = vB[:, 2::4, 2::4]
        vBn, zBn = vB.cpu().numpy().astype(np.float32), zB.cpu().numpy().astype(np.float32)

        def d_ref(v):          # gmv_splat: D = v * scale / 4, 0 where |v| >= VMAX (NaN fails too)
            v = v.cpu().numpy().astype(np.float32)
            ok = (np.abs(v[0]) < 1024) & (np.abs(v[1]) < 1024)
            return np.where(ok[None], v * np.float32(.25), np.float32(0)).astype(np.float32)

        def p_ref(v):          # pc_vcopy: nan_to_num(0), clamp +-1024, scale 1, FP16
            v = torch.nan_to_num(v, 0, 0, 0).clamp(-1024, 1024)
            return v.cpu().numpy().astype(np.float32).astype(np.float16)
        row = dict(src=f'{kind}:{t["id"]}', vmed=float(t['vmed']),
                   changed=float(((vq - v22).norm(dim=0) > 1).float().mean()))
        for tag, on, zread, vr in (('on', 1, 1, vq), ('off', 0, 1, v22), ('noz', 1, 0, v22)):
            sh = K.frame(vBn, zBn, on, zread)
            dr = d_ref(vr)
            for n in ('gmv_splat', 'gmv_splat_w'):
                row[f'{tag}_{n}_eq'] = bool(np.array_equal(sh[n].view(np.uint32), dr.view(np.uint32)))
                row[f'{tag}_{n}_ne'] = int((sh[n].view(np.uint32) != dr.view(np.uint32)).any(0).sum())
            pr = p_ref(vr)
            row[f'{tag}_vcopy_eq'] = bool(np.array_equal(sh['vprev'].view(np.uint16), pr.view(np.uint16)))
            row[f'{tag}_vcopy_ne'] = int((sh['vprev'].view(np.uint16) != pr.view(np.uint16)).any(0).sum())
            if zread:
                zr = C.near_cells(zB).cpu().numpy().astype(np.float16).astype(np.float32)
                row[f'{tag}_depth_eq'] = bool(np.array_equal(sh['depth_b'], zr))
        if not rows:           # normal Z once: depth 1 - zB, zflags.z = 0 -> nearest = the first minimum
            zn = (1 - zB)
            K.table[d_zf := K.d['CV_ZFLAGS'] // 4 + 2] = 0
            sh = K.frame(vBn, zn.cpu().numpy().astype(np.float32), 1)
            K.table[d_zf] = 1
            vn = halo.quarter_nearest(vB, -zn)
            row['normalz_vcopy_eq'] = bool(np.array_equal(sh['vprev'].view(np.uint16), p_ref(vn).view(np.uint16)))
            row['normalz_gmv_splat_eq'] = bool(np.array_equal(sh['gmv_splat'].view(np.uint32), d_ref(vn).view(np.uint32)))
            row['normalz_differs'] = float(((vn - vq).norm(dim=0) > 0).float().mean())
        rows.append(row)
        print(json.dumps(row), flush=True)
        del t
    outp.write_text(json.dumps(rows, indent=1))
    bad = [(r['src'], k) for r in rows for k in r if k.endswith('_eq') and not r[k]]
    print('rows', len(rows), 'all equal' if not bad else f'MISMATCH {bad}')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
