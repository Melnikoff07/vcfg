"""The generated pcnet kernels on the CPU (tools/canvas_equiv lowering, console pool layout and descriptors) against
the torch net (pcnet model.Net2 + vq.py inputs, FP32) on the same frame.

Kernels run: depth_near (A, then B), gmv_clear / gmv_splat / gmv_resolve (unchanged), pc_cell .. pc_out, pc_vcopy.
Inputs: A, B (8 bit), B's vector (FP32 texture, what torch uses), the game depth of A and B (FP32), vprev = A's vector
at the cell centres in FP16 (what pc_vcopy stored the frame before), scale 1, zuse 1, reverse Z.
Compared: h0 (after pc_feat), the 12 logits (after pc_l5), the middle frame (pc_out, float and UNORM8), pc_vcopy.
Sources: --pc N (val triplets of the pcnet val split, N of them) and/or --probe (the 15 probe3 crops, console.py
placement on a black 1080p canvas, vA := vB, depth A = PRE). Usage:
  shader_check.py GEN_DIR WORK_DIR RUN_DIR [--pc N] [--probe] [--nan] [--hud] [--out JSON]"""
import ctypes, json, re, sys, time
from pathlib import Path
import numpy as np
import torch
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'canvas_equiv'))
sys.path.insert(0, str(HERE.parents[1] / 'classic' / 'canvas'))
import vq                     # noqa: E402  (pcnet on sys.path)
import os as _os               # noqa: E402
vq.VARIANT = _os.environ.get('PC_VARIANT', 'vq')
import cpuir                  # noqa: E402
from equiv import linker      # noqa: E402
from emit import TEXTURES, BUFFER_BASE   # noqa: E402
import core as C              # noqa: E402
import model as M             # noqa: E402
import evaluate as E          # noqa: E402

QH, QW, FH, FW = 270, 480, 1080, 1920
NAMES = ['depth_near', 'gmv_clear', 'gmv_splat', 'gmv_resolve', 'pc_cell', 'pc_splat', 'pc_resolve', 'pc_nbr',
         'pc_feat', 'pc_l1', 'pc_pool', 'pc_d1', 'pc_d2', 'pc_d3', 'pc_l5a', 'pc_l5', 'pc_out', 'pc_vcopy']
TID = dict(a=1, b=2, mid=3, corrected=4, vel=5, z=6, lg0=7, lg1=8, lg2=9, a4=10, b4=11)


class Kernels:
    def __init__(self, gen, work):
        self.gen = Path(gen)
        self.man = json.loads((gen / 'manifest.json').read_text())
        plan = (gen / 'canvas_plan.h').read_text()
        self.d = {k: int(v) for k, v in re.findall(r'#define (CV_\w+) (\d+)u', plan)}
        dll = cpuir.build_dll(gen / 'ir', NAMES, work, linker(work.parent))
        lib = self.lib = ctypes.CDLL(str(dll))
        if cpuir.WIN:
            k32 = ctypes.windll.kernel32
            lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                               ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')])
        lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
        self.kern = {n: ctypes.cast(getattr(lib, 'k_' + n), ctypes.c_void_p).value for n in NAMES}
        self.steps = {s['name']: s for s in self.man['steps']}
        self.pool_bytes = self.man['pool_bytes']
        self.pool = np.zeros(self.pool_bytes + 64, np.uint8)
        ctypes.c_void_p.in_dll(lib, 'g_pool').value = self.pool.ctypes.data
        ctypes.c_uint64.in_dll(lib, 'g_pool_bytes').value = self.pool_bytes
        self.table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, 'g_table'))
        self.oob = ctypes.c_uint64.in_dll(lib, 'g_oob')
        self.keep = []
        self.layout()

    def vsharp(self, at, off, size):
        self.table[at // 4:at // 4 + 4] = [off, 0, size, 0x27FAC]

    def layout(self):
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
        t[gt // 4:gt // 4 + 4] = [1, 1, np.float32(1.0).view(np.uint32), HUD_PACKED if HUD else 0]
        t[(gt + 128) // 4] = GFLAGS                            # gmv flags word (pc_out: bit 3 hud236 gates the hud file)
        t[(gt + 32) // 4] = TID['vel']
        t[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, 1, 1, 0]
        t[d['CV_ZTEX'] // 4] = TID['z']
        for j, (o, b) in enumerate(self.man['pc_buffers'].values()):
            self.vsharp(pt + 128 + 16 * j, o, b)
        if 'CV_PC_WB' in d:
            self.vsharp(d['CV_PC_WB'], d['CV_WEIGHT_OFFSET'] + d['CV_PC_WB_VQ_OFFSET'], d['CV_PC_WB_BYTES'])
        for j in range(3):
            t[(pt + 32 * (j + 1)) // 4] = TID[f'lg{j}']
        for n in ('a', 'b', 'mid', 'corrected', 'a4', 'b4'):
            t[TEXTURES[n] // 4] = TID[n]
        pc = self.man['pc_buffers']
        for j in range(3):
            o = pc[f'lg{j}'][0]
            self.lib.rt_set_texture(TID[f'lg{j}'], self.pool.ctypes.data + o, QW, QH, QW, 2)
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

    def run(self, name):
        s = self.steps[name]
        before = self.oob.value
        fib = 1 if name in ('pc_cell', 'pc_feat', 'gmv_splat', 'depth_near') else 0   # LDS + barriers / ds_swizzle: lanes as fibers
        assert self.lib.rt_run(self.kern[name], s['gx'], s['gy'], fib) == 0, name
        assert self.oob.value == before, (name, self.oob.value - before)

    def frame(self, A, B, vB, zA, zB, vAq):
        """A, B (H, W, 3) uint8; vB (2, H, W) float32; zA, zB (H, W) float32; vAq (2, QH, QW) float16"""
        self.keep = self.keep[:1]
        rgba = lambda c: np.concatenate([c.astype(np.uint16) * 257, np.full(c.shape[:2] + (1,), 65535, np.uint16)], 2)  # noqa: E731
        self.tex('a', rgba(A), 0)
        self.tex('b', rgba(B), 0)
        mid = np.zeros((FH, FW, 4), np.float32)
        self.tex('mid', mid, 1)
        v4 = np.zeros((FH, FW, 4), np.float32); v4[..., 0] = vB[0]; v4[..., 1] = vB[1]
        self.tex('vel', v4, 1)
        za4 = np.zeros((FH, FW, 4), np.float32); za4[..., 0] = zA
        zb4 = np.zeros((FH, FW, 4), np.float32); zb4[..., 0] = zB
        bufs = self.man['buffers']
        if POISON:
            # every work-region byte NaN (FP16 / FP32 0xFF..) except the persistent buffers: a kernel that reads
            # bytes nothing wrote this frame changes the output
            keep = [(bufs[n]['offset'], int(np.prod(bufs[n]['shape'])) * bufs[n]['itemsize']) for n in
                    ('previous_static4', 'still_history4', 'zero_evidence4', 'encode_0_3_float')]
            saved = [(o, self.pool[o:o + b].copy()) for o, b in keep]
            self.pool[:self.man['work_bytes']] = 0xFF
            for o, v in saved:
                self.pool[o:o + len(v)] = v
        if 'CV_PC_WB' in self.d:
            wb = (self.gen / 'pc_wb_vq.bin').read_bytes()
            wo = self.d['CV_WEIGHT_OFFSET'] + self.d['CV_PC_WB_VQ_OFFSET']
            self.pool[wo:wo + len(wb)] = np.frombuffer(wb, np.uint8)
        self.view(bufs['reset_flag']['offset'], '<f4', 3)[:] = 0
        # depth_near for A into depth_a (depth_b's descriptor pointed at depth_a), then for B
        ia, oa, sa = self.bidx['depth_a']
        ib, ob, sb = self.bidx['depth_b']
        self.tex('z', za4, 1)
        self.vsharp(BUFFER_BASE + 16 * ib, oa, sa)
        self.run('depth_near')
        self.vsharp(BUFFER_BASE + 16 * ib, ob, sb)
        self.tex('z', zb4, 1)
        self.run('depth_near')
        pc = self.man['pc_buffers']
        self.view(pc['vprev'][0], '<f2', QN2)[:] = np.ascontiguousarray(vAq.transpose(1, 2, 0)).ravel()
        self.view(bufs['corrected_flow']['offset'], '<f4', QH * QW * 4)[:] = np.nan
        out = {}
        for n in NAMES[1:]:
            late = getattr(self, 'late', None)
            if late and n in late:
                # race_sim: the game's targets changed (in parts) by the time this pass reads them
                self.tex('vel', late[n][0], 1)
                self.tex('z', late[n][1], 1)
            self.run(n)
            if n == 'pc_feat':
                h0 = np.concatenate([self.view(pc['h0a'][0], '<f2', 4 * QH * QW).reshape(4, QH, QW),
                                     self.view(pc['h0b'][0], '<f2', 8 * QH * QW).reshape(8, QH, QW)]).astype(np.float32)
                out['h0'] = h0
            if n == 'pc_l5':
                out['L'] = np.concatenate([self.view(pc[f'lg{j}'][0], '<f2', QH * QW * 4).reshape(QH, QW, 4)
                                           for j in range(3)], 2).transpose(2, 0, 1).astype(np.float32) / LOG2E
            if n == 'pc_out':
                out['mid'] = mid[..., :3].transpose(2, 0, 1).copy()
        out['vprev'] = self.view(pc['vprev'][0], '<f2', QN2).reshape(QH, QW, 2).transpose(2, 0, 1).copy()
        out['depth_a'] = self.view(oa, '<f2', QH * QW).reshape(QH, QW).astype(np.float32)
        out['depth_b'] = self.view(ob, '<f2', QH * QW).reshape(QH, QW).astype(np.float32)
        return out


QN2 = QH * QW * 2
LOG2E = 1.4426950408889634   # pc_l5 stores the logits x log2(e)
import os
POISON = os.environ.get('PC_POISON') == '1'
NAN = '--nan' in sys.argv
HUD = '--hud' in sys.argv             # the console's hud file (216 904 112 circle): pc_out shows B inside it
HUD_PACKED = 0x000e711b
GFLAGS = int(os.environ.get('PC_GFLAGS', '12' if HUD else '4'))   # 12 = guards + hud236 on; 4 = f2596069 '0 1 0'
DUMP = os.environ.get('PC_DUMP')     # directory: save the shaders' middle frame of every source as <tag>.npy


@torch.no_grad()
def torch_ref(net, t, rint=True):
    if rint:
        with vq.rint_nearest():
            return torch_ref(net, t, False)
    cc, f, hl = vq.all_inputs(t, net.variant)
    x = (vq.qfeat2_cb if isinstance(net, vq.NetCB) else M.qfeat2)(cc[None], f[None], hl[None])
    if isinstance(net, vq.NetCBZ):          # vq2z: + the 7 depth features
        x = torch.cat((x, vq.zfeat_cb(f[None])), 1)
    h0 = F.relu(net.l0(x))[0]
    L = net.core(x)[0]
    out, w = net(cc[None], f[None], hl[None])
    mid = out[0].clamp(0, 1)
    if HUD and GFLAGS & 8:
        mid = vq.hud_b(mid, t['B'])
    return dict(h0=h0.cpu().numpy(), L=L.cpu().numpy(), mid=mid.cpu().numpy())


def compare(sh, ref, inner=None):
    r = {}
    for n in ('h0', 'L'):
        a, b = sh[n], ref[n]
        m = np.ones(a.shape[1:], bool)
        if inner is not None:
            m = inner['q']
        dd = np.abs(a - b)[:, m]
        r[f'{n}_max'] = float(dd.max()); r[f'{n}_mean'] = float(dd.mean())
        r[f'{n}_rel'] = float(dd.max() / max(np.abs(b[:, m]).max(), 1e-6))
    m = np.ones((FH, FW), bool) if inner is None else inner['f']
    d = np.abs(sh['mid'] - ref['mid'])[:, m] * 255
    q = np.abs(np.floor(sh['mid'] * 255 + .5) - np.floor(ref['mid'] * 255 + .5))[:, m]
    r.update(mid_max=float(d.max()), mid_mean=float(d.mean()), mid_p999=float(np.quantile(d.max(0), .999)),
             u8_max=int(q.max()), u8_mean=float(q.mean()), u8_gt1=float((q.max(0) > 1).mean() * 100),
             u8_ne=float((q.max(0) > 0).mean() * 100), px=int(m.sum()))
    return r


def to_np(t):
    A = (t['A'].permute(1, 2, 0).cpu().numpy() * 255 + .5).astype(np.uint8)
    B = (t['B'].permute(1, 2, 0).cpu().numpy() * 255 + .5).astype(np.uint8)
    vAq, _ = vq.quarter_a(t)
    return A, B, t['vB'].cpu().numpy().astype(np.float32), t['zA'].cpu().numpy(), t['zB'].cpu().numpy(), \
        vAq.cpu().numpy().astype(np.float16)


def main():
    gen, work, run = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    args = sys.argv[4:]
    outp = Path(args[args.index('--out') + 1]) if '--out' in args else work / 'shader_check.json'
    C.low_priority()
    K = Kernels(gen, work)
    net = vq.load_net(run)
    rows = []

    def one(tag, t, inner=None):
        t0 = time.time()
        a = list(to_np(t))
        if NAN:
            # --nan: non-finite game vectors at 4096 pixels (every 4th one a cell centre, which pc_vcopy stores); the
            # shaders must read them as torch does after core.to_gpu (nan_to_num(0, 0, 0): NaN and +-inf -> 0)
            rng = np.random.default_rng(1)
            ys, xs = rng.integers(0, FH, 4096), rng.integers(0, FW, 4096)
            ys[::4], xs[::4] = ys[::4] // 4 * 4 + 2, xs[::4] // 4 * 4 + 2
            bad = np.array([np.nan, np.inf, -np.inf, np.nan], np.float32)[np.arange(4096) % 4][::-1]
            a[2] = a[2].copy(); a[2][0, ys, xs] = bad; a[2][1, ys, xs] = np.nan
            vB = t['vB'].clone()
            fix = torch.from_numpy(np.nan_to_num(bad, nan=0.0, posinf=0.0, neginf=0.0)).to(C.DEV)
            vB[0, ys, xs] = fix; vB[1, ys, xs] = 0
            t = dict(t, vB=vB)
        sh = K.frame(*a)
        if DUMP:
            Path(DUMP).mkdir(parents=True, exist_ok=True)
            np.save(Path(DUMP) / (tag.replace(':', '_') + '.npy'), sh['mid'])
        ref = torch_ref(net, t)
        r = dict(src=tag, **compare(sh, ref, inner), sec=round(time.time() - t0, 1))
        # the same against torch with grid_sample's own nearest rule (pcnet core.fetch, as in training / eval)
        r.update({f'gs_{k_}': v_ for k_, v_ in compare(sh, torch_ref(net, t, False), inner).items()
                  if k_ in ('h0_max', 'L_max', 'mid_max', 'mid_mean', 'u8_max', 'u8_gt1', 'u8_ne')})
        vAq = to_np(t)[5]
        # pc_vcopy writes B's centre vector (raw FP16) for the next frame
        vb = t['vB'][:, 2::4, 2::4].cpu().numpy().astype(np.float16)     # vB already NaN-free / clamped (to_gpu)
        r['vcopy_eq'] = bool(np.array_equal(sh['vprev'].view(np.uint16), vb.view(np.uint16)))
        zb = C.near_cells(t['zB']).cpu().numpy(); za = C.near_cells(t['zA']).cpu().numpy()
        r['depth_eq'] = bool(np.array_equal(sh['depth_b'], zb) and np.array_equal(sh['depth_a'], za))
        del vAq
        rows.append(r)
        print(json.dumps(r), flush=True)
        return sh, ref
    if '--pc' in args:
        import filt
        n = int(args[args.index('--pc') + 1])
        keep = filt.decide(val=True)
        vb = sorted({b for (b, k) in keep})
        picked = []
        for b in vb[::max(1, len(vb) // n)][:n]:
            ks = [k for k in range(3, 8) if keep.get((b, k))]
            picked.append((b, ks[len(ks) // 2]))
        for b, k in picked:
            g = C.to_gpu(C.load_burst(C.DUMPS / b))
            one(f'pc:{b}:k{k}', C.triplet(g, k))
            del g
    if '--probe' in args:
        sys.path.insert(0, 'E:/ngfg/work/probe3/tools/probe3')
        import read as R
        for p in sorted(Path('E:/ngfg/work/probe3_run1').glob('r*_s*.bin')):
            d = R.load(p)
            W, x0, y0 = d['W'], d['x0'], d['y0']

            def put(a, ch):
                o = torch.zeros((ch, C.H, C.W), device=C.DEV)
                o[:, y0:y0 + W, x0:x0 + W] = torch.from_numpy(np.ascontiguousarray(a)).to(C.DEV).float().reshape(W, W, ch).permute(2, 0, 1)
                return o
            A = put(d['A'][..., :3], 3) / 255
            B = put(d['B'][..., :3], 3) / 255
            vB = torch.nan_to_num(put(d['VEL'], 2), 0, 0, 0).clamp(-1024, 1024)
            t = dict(A=A, B=B, vB=vB, vA=vB.clone(), zB=put(d['DEPTH'], 1)[0], zA=put(d['PRE'], 1)[0])
            # compare where the crop's content decides (console.py margin rule: splat reach + 8 px)
            vmax = float(np.abs(np.nan_to_num(d['VEL'])).max())
            mq = int(min(W // 8, np.ceil(vmax / 8) + 6)); m = 4 * mq + 8
            fm = np.zeros((FH, FW), bool); fm[y0 + m:y0 + W - m, x0 + m:x0 + W - m] = True
            qm = np.zeros((QH, QW), bool); qm[(y0 + m) // 4:(y0 + W - m) // 4, (x0 + m) // 4:(x0 + W - m) // 4] = True
            one(f'probe:{p.stem}', t, dict(f=fm, q=qm))
    outp.write_text(json.dumps(rows, indent=1))
    keys = [k for k in rows[0] if isinstance(rows[0][k], (int, float)) and not isinstance(rows[0][k], bool)]
    print('max over rows:', {k: max(r[k] for r in rows) for k in keys})


if __name__ == '__main__':
    main()
