"""Old-vs-new equivalence of the canvas network kernels on the CPU.

usage: equiv.py OLD_BUILD NEW_BUILD FRAME_A FRAME_B WORK_DIR [--random N]

OLD_BUILD/NEW_BUILD are classic/canvas/build.py output folders (ir/*.ll,
manifest.json, weights.fp16). Both graphs run from box8 to texture_fields
on one frame pair (RGBA16 1920x1080) in their own pool with the console
layout. Every buffer written by a step of the same name is compared
bit for bit after that step; then the final field, mask and encoder
features. With --random, every convolution step is also run in isolation
N times on random FP16/FP32 inputs (with zeros, -0.0, large values) that
are copied into both pools.
"""
import ctypes
import json
import shutil
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cpuir

BUFFER_BASE = 480     # emit.BUFFER_BASE / CV_BUFFER_BASE (448 predates the 'zero' T# at 448)
FLAGS = 240
TEXTURES = {'a': 0, 'b': 32}

def linker(work):
    if not cpuir.WIN:
        return None
    work.mkdir(parents=True, exist_ok=True)
    tool = work / "lld-link.exe"
    if not tool.exists():
        shutil.copy(cpuir.LLVM / 'ld.lld.exe', tool)   # the lld binary picks its COFF flavor from its name
    return tool

class Graph:
    def __init__(self, build, work, upto='texture_fields', order=None):
        """order: step indices to compile instead of every step up to `upto` (a dispatch order may repeat a step)"""
        self.build = Path(build)
        self.man = json.loads((self.build / 'manifest.json').read_text())
        steps = self.man['steps']
        if order is None:
            last = next(i for i, s in enumerate(steps) if s['name'] == upto)
            self.steps = steps[:last + 1]
        else:
            self.steps = [steps[i] for i in dict.fromkeys(order)]
        names = [s['name'] for s in self.steps]
        dll = cpuir.build_dll(self.build / 'ir', names, Path(work), linker(Path(work).parent))
        self.lib = ctypes.CDLL(str(dll))
        if cpuir.WIN:
            k32 = ctypes.windll.kernel32
            api = [ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                   ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')]
            self.lib.rt_fiber_api(*api)
        self.lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        self.lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
        self.kernels = {n: ctypes.cast(getattr(self.lib, 'k_' + n), ctypes.c_void_p).value for n in names}
        # lanes as fibers: barriers, and ds_swizzle (speed3: pc_feat's reduction, the F1q index in gmv_splat(_w))
        self.barrier = {n: any(c in (self.build / 'ir' / f'{n}.ll').read_text().split('define')[1]
                               for c in ('@llvm.amdgcn.s.barrier()', '@llvm.amdgcn.ds.swizzle('))
                        for n in names}
        self.buffers = self.man['buffers']
        self.pool_bytes = self.man['work_bytes'] + self.man['weight_bytes']
        self.pool = np.full(self.pool_bytes + 64, 0xFF, dtype=np.uint8)     # NaN poison everywhere
        weights = np.fromfile(self.build / 'weights.fp16', dtype='<u2')
        assert weights.nbytes == self.man['weight_bytes']
        self.pool[self.man['work_bytes']:self.man['work_bytes'] + weights.nbytes] = weights.view(np.uint8)
        self.var('pool').value = self.pool.ctypes.data
        ctypes.c_uint64.in_dll(self.lib, 'g_pool_bytes').value = self.pool_bytes
        table = (ctypes.c_uint32 * 1024).in_dll(self.lib, 'g_table')
        self.table = np.ctypeslib.as_array(table)
        self.table[:] = 0
        for i, (name, b) in enumerate(self.buffers.items()):
            off = b['offset']
            size = int(np.prod(b['shape'])) * b['itemsize']
            if name == 'weights':
                assert off == self.man['work_bytes']
            self.table[(BUFFER_BASE + 16 * i) // 4:(BUFFER_BASE + 16 * i) // 4 + 4] = [off, 0, size, 0x27FAC]
        for t, ofs in TEXTURES.items():
            self.table[ofs // 4] = ofs // 32
        self.table[FLAGS // 4:FLAGS // 4 + 4] = [0, 1, 0, 0]    # no host reset; cold: encode_0 runs too

    def var(self, name):
        return ctypes.c_void_p.in_dll(self.lib, 'g_' + name)

    def frames(self, a, b):
        self.frame = [np.ascontiguousarray(a), np.ascontiguousarray(b)]
        for i, f in enumerate(self.frame):
            self.lib.rt_set_texture(i, f.ctypes.data, 1920, 1080, 1920, 0)

    def view(self, name):
        b = self.buffers[name]
        n = int(np.prod(b['shape'])) * b['itemsize']
        return self.pool[b['offset']:b['offset'] + n]

    def zero(self, name):
        self.view(name)[:] = 0

    def run(self, step):
        name = step['name']
        oob = ctypes.c_uint64.in_dll(self.lib, 'g_oob')
        before = oob.value
        status = self.lib.rt_run(self.kernels[name], step['gx'], step['gy'], int(self.barrier[name]))
        if status:
            raise RuntimeError(f'{name}: lanes disagree about barriers ({status})')
        if oob.value != before:
            first = ctypes.c_uint64.in_dll(self.lib, 'g_oob_first').value
            raise RuntimeError(f'{name}: {oob.value - before} out-of-range accesses, first base {first >> 32} offset {first & 0xffffffff}')

def bits(buf, itemsize):
    return buf.view('<u2' if itemsize == 2 else '<u4')

def as_float(buf, itemsize):
    return buf.view('<f2' if itemsize == 2 else '<f4').astype(np.float64)

def compare(name, old, new, itemsize):
    a, b = bits(old, itemsize), bits(new, itemsize)
    diff = np.count_nonzero(a != b)
    fa, fb = as_float(old, itemsize), as_float(new, itemsize)
    finite = np.isfinite(fa) & np.isfinite(fb)
    worst = float(np.max(np.abs(fa[finite] - fb[finite]))) if finite.any() else 0.0
    # ULP distance for same-sign finite values
    ia, ib = a.astype(np.int64), b.astype(np.int64)
    ulp = int(np.max(np.abs(ia - ib))) if diff else 0
    # values the step left unwritten keep the NaN poison in both pools; count only disagreements
    nonfinite = int(np.count_nonzero(np.isfinite(fa) != np.isfinite(fb)))
    return dict(name=name, count=a.size, differ=int(diff), max_abs=worst, max_ulp=ulp, nonfinite=nonfinite)

def chain(old, new, report):
    """Run both graphs step by step; compare every output of same-named steps."""
    by_name = {s['name']: s for s in new.steps}
    done_new = set()
    for g in (old, new):
        g.zero('reset_flag')
        g.zero('previous_static4')
        if 'still_history4' in g.buffers:
            g.zero('still_history4')
    for s in old.steps:
        old.run(s)
        t = by_name.get(s['name'])
        if t is None:
            continue
        # run every new step up to this one (merged or extra steps run in order)
        for u in new.steps:
            if u['name'] in done_new:
                continue
            new.run(u)
            done_new.add(u['name'])
            if u['name'] == s['name']:
                break
        # outputs, and the inputs too: a step that exists only in one graph
        # (a merged pass) is checked through the inputs of the next common step
        for io, names in (('out', s['outputs']), ('in', s['inputs'])):
            for out in names:
                if out not in new.buffers:
                    continue
                item = old.buffers[out]['itemsize']
                r = compare(f"{s['name']}:{io}:{out}", old.view(out), new.view(out), item)
                r['kind'] = s['kind'] if io == 'out' else 'input'
                report.append(r)
        if s['name'] == 'cut_pause':
            flag = old.view('reset_flag').view('<f4')
            print('reset_flag', flag, flush=True)
            if flag[0] != 0:
                raise RuntimeError('the frame pair is a cut or pause; the network would not run')
    for u in new.steps:
        if u['name'] not in done_new:
            new.run(u)

def isolated(old, new, rounds, report, seed=1):
    rng = np.random.default_rng(seed)
    for s in old.steps:
        if s['kind'] != 'conv':
            continue
        t = next(u for u in new.steps if u['name'] == s['name'])
        for r in range(rounds):
            for name in s['inputs'] + ['reset_flag']:
                b = old.buffers[name]
                n = int(np.prod(b['shape']))
                if name == 'reset_flag':
                    data = np.zeros(n, np.float32)
                elif b['itemsize'] == 2:
                    data = rng.normal(0, 1.5, n).astype(np.float16)
                    pick = rng.random(n)
                    data[pick < .05] = 0
                    data[(pick >= .05) & (pick < .10)] = np.float16(-0.0)
                    data[(pick >= .10) & (pick < .12)] *= 300
                else:
                    data = rng.normal(0, 2, n).astype(np.float32)
                    pick = rng.random(n)
                    data[pick < .05] = 0
                    data[(pick >= .05) & (pick < .10)] = np.float32(-0.0)
                raw = data.view(np.uint8)
                old.view(name)[:] = raw
                new.view(name)[:] = raw
            for out in s['outputs']:
                old.view(out)[:] = 0xFF
                new.view(out)[:] = 0xFF
            old.run(s)
            new.run(t)
            for out in s['outputs']:
                item = old.buffers[out]['itemsize']
                res = compare(f"{s['name']}:{out}#{r}", old.view(out), new.view(out), item)
                res['kind'] = 'conv-random'
                report.append(res)
            if r == 0:
                report.append(reference(old, s, new))

def reference(old, s, new):
    """Check the emulated kernels against a float64 NumPy convolution (validates the harness)."""
    B = old.buffers
    xb = B[s['inputs'][0]]
    x = as_float(old.view(s['inputs'][0]), xb['itemsize']).reshape(xb['shape'])
    ci = s.get('input_channels', xb['shape'][0])
    st = s.get('input_start', 0)
    x = x[st:st + ci]
    co, oh, ow = B[s['outputs'][0]]['shape']
    kk = 4 if s['deconv'] else 3
    wbase = old.man['work_bytes']
    def f16(off, n):
        return old.pool[wbase + 2 * off:wbase + 2 * (off + n)].view('<f2').astype(np.float64)
    w = f16(s['weight'], co * ci * kk * kk).reshape(co, ci, kk, kk)
    bias = f16(s['bias'], co)
    _, h, wd = x.shape
    acc = np.zeros((co, oh, ow)); mag = np.zeros((co, oh, ow))
    ys, xs = np.mgrid[0:oh, 0:ow]
    for dy in range(kk):
        for dx in range(kk):
            if s['deconv']:
                ny, nx = ys + 1 - dy, xs + 1 - dx
                ok = (ny % 2 == 0) & (nx % 2 == 0)
                iy, ix = ny // 2, nx // 2
            else:
                iy, ix = ys * s['stride'] + dy - 1, xs * s['stride'] + dx - 1
                ok = np.ones_like(iy, bool)
            ok &= (iy >= 0) & (iy < h) & (ix >= 0) & (ix < wd)
            v = np.where(ok, x[:, np.clip(iy, 0, h - 1), np.clip(ix, 0, wd - 1)], 0)   # ci, oh, ow
            acc += np.einsum('oi,iyx->oyx', w[:, :, dy, dx], v)
            mag += np.einsum('oi,iyx->oyx', np.abs(w[:, :, dy, dx]), np.abs(v))
    out = acc + bias[:, None, None]
    mag += np.abs(bias)[:, None, None]
    if s['skip']:
        beta = f16(s['beta'], co)[:, None, None]
        sk = B[s['skip']]
        skip = as_float(old.view(s['skip']), sk['itemsize']).reshape(co, oh, ow)
        out = out * beta + skip
        mag = mag * np.abs(beta) + np.abs(skip)
    if s['relu']:
        out = np.where(out < 0, out * .2, out)
    worst = 0.0
    for g in (old, new):
        for o in s['outputs']:
            item = B[o]['itemsize']
            got = as_float(g.view(o), item).reshape(co, oh, ow)
            tol = 2e-6 * mag + 1e-30 + (np.abs(out) * 2 ** -10 if item == 2 else 0)
            worst = max(worst, float(np.max(np.abs(got - out) / (tol + 1e-12))))
    return dict(name=f"{s['name']}:numpy", kind='conv-reference', count=co * oh * ow,
                differ=int(worst > 1), max_abs=worst, max_ulp=0, nonfinite=0)

def main():
    a = sys.argv[1:]
    old_dir, new_dir, fa, fb, work = a[:5]
    rounds = int(a[a.index('--random') + 1]) if '--random' in a else 0
    work = Path(work)
    old = Graph(old_dir, work / 'old')
    new = Graph(new_dir, work / 'new')
    frames = [np.fromfile(p, dtype='<u2').reshape(1080, 1920, 4) for p in (fa, fb)]
    for g in (old, new):
        g.frames(*frames)
    report = []
    chain(old, new, report)
    final = []
    for name in ('state', 'flowtex', 'masktex', 'encode_0_3_float'):
        if name in old.buffers and name in new.buffers:
            r = compare('FINAL ' + name, old.view(name), new.view(name), old.buffers[name]['itemsize'])
            r['kind'] = 'final'
            final.append(r)
            v = as_float(new.view(name), old.buffers[name]['itemsize'])
            r['range'] = [float(v.min()), float(v.max())]
    report += final
    if rounds:
        isolated(old, new, rounds, report)
    (work / 'report.json').write_text(json.dumps(report, indent=1))
    bad = [r for r in report if r['differ'] or r['nonfinite']]
    for r in report:
        if r['kind'] in ('final',) or r['differ'] or r['nonfinite']:
            print(r)
    print(f'{len(report)} comparisons, {len(bad)} with any differing bit or non-finite value')
    return 1 if bad else 0

if __name__ == '__main__':
    sys.exit(main())
