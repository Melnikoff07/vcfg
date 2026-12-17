"""Permanent 'no black holes' regression guard for all canvas output passes on the CPU stand.

Checks that the fraction of G pixels with luma(G) < 0.5 * min(lumaA(p), lumaB(p)) - 4/255 is 0
(and g_nan_stores == 0) across stand scenes exercising BOTH:
  - still (A == B, warmed with cut_pause bypassed so the output pass runs %infer with protect4 > 0), and
  - moving pan (D = 120 with static HUD overlays so conflict / edge / HUD paths all execute, while
    moving texture stays in [0.45, 0.85] so no legitimate motion shift can dip below 0.5 * min(lA, lB)).

Covers every output pass: gmv_gather (fl=157 and fl=25), gmv_gather_720, pc_out, tr_gather_fast (cheap),
and screen_gather (full).

Usage:
  blackhole_guard.py GEN_DIR WORK_DIR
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
import tiers as TR                  # noqa: E402
import hud_stand as HS              # noqa: E402

FH, FW, QH, QW = 1080, 1920, 270, 480
H720, W720 = 720, 1280
TID = dict(z=0, a=1, b=2, mid=3, history=4, flow=5, mask=6, hud=7,
           a4=8, b4=9, ga4=10, gb4=11, corrected=12, edge_guide=13, zero=14, vel=15)


def luma_chw(c):
    return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def stand_scenes():
    """Return (still_A8, pan_A8, pan_B8) stand scenes with static HUD + mid-range moving texture."""
    # 1. Full high-contrast synthetic scene (still A == B exercises protect4 > 0 + %hud)
    big_full = HS.scene(FH + 800, FW + 800)
    a_st, _, _, _ = HS.frames(big_full, 0, 0)
    u8 = lambda I: (np.clip(I, 0, 1) * 255.0 + 0.5).astype(np.uint8)  # noqa: E731
    still_A8 = u8(a_st)

    # 2. Pan scene with moving texture in [0.48, 0.88] + bright static HUD (0.98) so conflict paths fire
    #    while no valid warp of any pixel can fall below 0.5 * min(lA(p), lB(p)) - 4/255.
    rng = np.random.default_rng(7)
    sh, sw = FH + 400, FW + 400
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    tex = np.zeros((sh, sw), np.float32)
    for s in (5, 13, 29):
        n = rng.random((sh // s + 2, sw // s + 2)).astype(np.float32)
        tex += np.kron(n, np.ones((s, s), np.float32))[:sh, :sw] / 3.0
    bg = np.stack([0.50 + 0.34 * tex, 0.52 + 0.32 * tex, 0.55 + 0.30 * tex], 2)
    bg = np.clip(bg, 0.48, 0.88)
    m = 200
    A = bg[m:m + FH, m:m + FW].copy()
    B = bg[m:m + FH, m + 120:m + 120 + FW].copy()
    ov, al = HS.overlays()
    # Keep overlay bright (>=0.55) so static HUD itself doesn't create a legitimate dark-over-bright shift
    ov_hi = np.clip(ov, 0.55, 1.0)
    A = A * (1 - al[..., None]) + ov_hi * al[..., None]
    B = B * (1 - al[..., None]) + ov_hi * al[..., None]
    # Add 3 small unmasked bright icons above minimap to trigger conflict-gated HUD paths
    y, x = np.mgrid[0:FH, 0:FW]
    for cx, cy in ((126, 789), (170, 772), (213, 765)):
        ring = (np.hypot(x - cx, y - cy) <= 18) & (np.hypot(x - cx, y - cy) >= 10)
        A[ring] = [0.98, 0.92, 0.55]
        B[ring] = [0.98, 0.92, 0.55]
    return still_A8, u8(A), u8(B)


def decimate720(rgb8):
    """Exact 3:2 decimation matching emit.IR.mid720 (keep x % 3 != 2, y % 3 != 2)."""
    keep_y = (np.arange(FH) % 3) != 2
    keep_x = (np.arange(FW) % 3) != 2
    return rgb8[np.ix_(keep_y, keep_x)]


def hole_fraction(mid_chw, A8, B8):
    Af = A8.astype(np.float32).transpose(2, 0, 1) / 255.0
    Bf = B8.astype(np.float32).transpose(2, 0, 1) / 255.0
    lG, lA, lB = luma_chw(mid_chw), luma_chw(Af), luma_chw(Bf)
    bad = (~np.isfinite(lG)) | (lG < (0.5 * np.minimum(lA, lB) - 4.0 / 255.0))
    return float(bad.mean()), int(bad.sum())


def run_guard(gen, work):
    gen, work = Path(gen), Path(work)
    man = json.loads((gen / 'manifest.json').read_text())
    plan_text = (gen / 'canvas_plan.h').read_text()
    d = {k: int(v) for k, v in re.findall(r'#define (CV_\w+) (\d+)u', plan_text)}
    steps = man['steps']
    step_by_name = {s['name']: s for s in steps}

    base_count = int(re.search(r'#define CV_BASE_COUNT (\d+)u', plan_text).group(1))
    mv_ord = [int(x) for x in re.search(r'cv_mv_order\[\] = \{ ([^}]+) \}', plan_text).group(1).split(',')]
    pc_ord = [int(x) for x in re.search(r'cv_pc_order\[\] = \{ ([^}]+) \}', plan_text).group(1).split(',')]
    cheap_ord = TR.cheap_order(steps)
    full_ord = list(range(base_count))

    orders = {'gmv': mv_ord, 'pc': pc_ord, 'cheap': cheap_ord, 'full': full_ord}
    needed = []
    seen = set()
    for ord_ in orders.values():
        for idx in ord_:
            n = steps[idx]['name']
            if n != 'retain_b' and n not in seen:
                seen.add(n)
                needed.append(n)
    if 'gmv_gather_720' not in seen:
        needed.append('gmv_gather_720')

    dll = cpuir.build_dll(gen / 'ir', needed, work, linker(work.parent))
    lib = ctypes.CDLL(str(dll))
    if cpuir.WIN:
        k32 = ctypes.windll.kernel32
        lib.rt_fiber_api(*[ctypes.cast(getattr(k32, n), ctypes.c_void_p) for n in
                           ('ConvertThreadToFiber', 'ConvertFiberToThread', 'CreateFiber', 'SwitchToFiber', 'DeleteFiber')])
    lib.rt_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
    lib.rt_set_texture.argtypes = [ctypes.c_uint32, ctypes.c_void_p] + [ctypes.c_uint32] * 4
    kern = {n: ctypes.cast(getattr(lib, 'k_' + n), ctypes.c_void_p).value for n in needed}
    barrier = {
        n: any(c in (gen / 'ir' / f'{n}.ll').read_text().split('define')[1]
               for c in ('@llvm.amdgcn.s.barrier()', '@llvm.amdgcn.ds.swizzle('))
        for n in needed
    }

    pool_bytes = man['pool_bytes']
    pool = np.zeros(pool_bytes + 64, np.uint8)
    weights = np.fromfile(gen / 'weights.fp16', dtype='<u2')
    wb_off = man['work_bytes']
    pool[wb_off:wb_off + weights.nbytes] = weights.view(np.uint8)
    pc_wb = (gen / 'pc_wb_vq.bin').read_bytes()
    pc_wo = d['CV_WEIGHT_OFFSET'] + d['CV_PC_WB_VQ_OFFSET']
    pool[pc_wo:pc_wo + len(pc_wb)] = np.frombuffer(pc_wb, np.uint8)

    ctypes.c_void_p.in_dll(lib, 'g_pool').value = pool.ctypes.data
    ctypes.c_uint64.in_dll(lib, 'g_pool_bytes').value = pool_bytes
    table = np.ctypeslib.as_array((ctypes.c_uint32 * 1024).in_dll(lib, 'g_table'))
    oob = ctypes.c_uint64.in_dll(lib, 'g_oob')
    nan_stores = ctypes.c_uint64.in_dll(lib, 'g_nan_stores')

    mask_rife = np.zeros((128, 256, 4), np.float32)
    mask_gmv = np.zeros((QH, QW, 4), np.float32)
    zero_rgba = np.zeros((QH, QW, 4), np.float32)
    mid_1080 = np.zeros((FH, FW, 4), np.float32)
    mid_720 = np.zeros((H720, W720, 4), np.float32)

    bufs = man['buffers']
    bidx = {}

    def vsharp(at, off, sz):
        table[at // 4:at // 4 + 4] = [off, 0, sz, 0x27FAC]

    def init_table():
        table[:] = 0
        for i, (name, b) in enumerate(bufs.items()):
            sz = int(np.prod(b['shape'])) * b['itemsize']
            vsharp(BUFFER_BASE + 16 * i, b['offset'], sz)
            bidx[name] = (i, b['offset'], sz)
        for name, off in TEXTURES.items():
            table[off // 4] = TID[name]
        bp = pool.ctypes.data
        lib.rt_set_texture(TID['flow'], bp + bufs['flowtex']['offset'], 256, 128, 256, 1)
        lib.rt_set_texture(TID['hud'], bp + bufs['protect4']['offset'], QW, QH, 512, 2)
        lib.rt_set_texture(TID['a4'], bp + bufs['a4']['offset'], QW, QH, QW, 2)
        lib.rt_set_texture(TID['b4'], bp + bufs['b4']['offset'], QW, QH, QW, 2)
        lib.rt_set_texture(TID['ga4'], bp + bufs['ga4']['offset'], QW, QH, QW, 2)
        lib.rt_set_texture(TID['gb4'], bp + bufs['gb4']['offset'], QW, QH, QW, 2)
        lib.rt_set_texture(TID['corrected'], bp + bufs['corrected_flow']['offset'], QW, QH, QW, 1)
        if 'edge_guide4' in bufs:
            lib.rt_set_texture(TID['edge_guide'], bp + bufs['edge_guide4']['offset'], QW, QH, QW, 2)
        lib.rt_set_texture(TID['mask'], mask_rife.ctypes.data, 256, 128, 256, 1)
        lib.rt_set_texture(TID['zero'], zero_rgba.ctypes.data, QW, QH, QW, 1)
        lib.rt_set_texture(TID['mid'], mid_1080.ctypes.data, FW, FH, FW, 1)
        gt = d['CV_GTABLE']
        for j, n in enumerate(('GMV_KEY', 'GMV_VEC', 'GMV_MASK', 'GMV_STATS')):
            vsharp(gt + 64 + 16 * j, d[f'CV_{n}_OFFSET'], d[f'CV_{n}_BYTES'])
        table[(gt + 32) // 4] = TID['vel']
        table[d['CV_ZTEX'] // 4] = TID['z']
        pt = d['CV_PTABLE']
        for j, (o, b) in enumerate(man['pc_buffers'].values()):
            vsharp(pt + 128 + 16 * j, o, b)
        if 'CV_PC_WB' in d:
            vsharp(d['CV_PC_WB'], d['CV_WEIGHT_OFFSET'] + d['CV_PC_WB_VQ_OFFSET'], d['CV_PC_WB_BYTES'])
        # pc_out logits textures live in TID slots we can reuse when running pc_order (flow/mask/edge_guide unused by pc_out)
        pc_b = man['pc_buffers']
        for j, tid_k in enumerate(('flow', 'ga4', 'gb4')):
            table[(pt + 32 * (j + 1)) // 4] = TID[tid_k]
            # bound dynamically in run_frame when mode == 'pc'
            _ = pc_b[f'lg{j}']

    def reset_state():
        for n in ('reset_flag', 'previous_static4', 'still_history4', 'zero_evidence4', 'encode_0_3_float', 'depth_a', 'depth_b'):
            if n in bufs:
                o = bufs[n]['offset']
                sz = int(np.prod(bufs[n]['shape'])) * bufs[n]['itemsize']
                pool[o:o + sz] = 0
        for _, off, sz, keep in TR.TR_VBUF_SPEC:
            if keep:
                pool[off:off + sz] = 0

    def sync_r32f(src_off, dst, tid):
        h, w = dst.shape[:2]
        dst[..., 0] = pool[src_off:src_off + h * w * 4].view('<f4').reshape(h, w)
        dst[..., 1:] = 0.0
        lib.rt_set_texture(tid, dst.ctypes.data, w, h, w, 1)

    def run_step(name, gx=None, gy=None):
        s = step_by_name.get(name) or step_by_name[name.removesuffix('_720')]
        before = oob.value
        st = lib.rt_run(kern[name], gx or s['gx'], gy or s['gy'], int(barrier[name]))
        assert st == 0, f'{name}: barrier status {st}'
        assert oob.value == before, f'{name}: OOB {oob.value - before}'

    def run_frame(mode, A8, B8, vB, *, cold=False, gflags=157, out720=False, skip_pause=False):
        init_table()
        rgba = lambda c: np.ascontiguousarray(  # noqa: E731
            np.concatenate([c.astype(np.uint16) * 257, np.full(c.shape[:2] + (1,), 65535, np.uint16)], 2))
        a_tex, b_tex = rgba(A8), rgba(B8)
        lib.rt_set_texture(TID['a'], a_tex.ctypes.data, FW, FH, FW, 0)
        lib.rt_set_texture(TID['b'], b_tex.ctypes.data, FW, FH, FW, 0)
        if out720:
            mid_720[:] = 0.0
            lib.rt_set_texture(TID['mid'], mid_720.ctypes.data, W720, H720, W720, 1)
        else:
            mid_1080[:] = 0.0
            lib.rt_set_texture(TID['mid'], mid_1080.ctypes.data, FW, FH, FW, 1)
        table[FLAGS // 4:FLAGS // 4 + 4] = [0, 1 if cold else 0, 0, 0]

        z4 = np.full((FH, FW, 4), 0.5, np.float32)
        ia, oa, sa = bidx['depth_a']
        ib, ob, sb = bidx['depth_b']
        table[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, 0, 1, 0]
        table[d['CV_GTABLE'] // 4:d['CV_GTABLE'] // 4 + 4] = [0, 0, 0, 0]
        lib.rt_set_texture(TID['z'], z4.ctypes.data, FW, FH, FW, 1)
        vsharp(BUFFER_BASE + 16 * ib, oa, sa)
        run_step('depth_near')
        vsharp(BUFFER_BASE + 16 * ib, ob, sb)
        zuse = 0 if (cold or mode == 'cheap') else 1
        table[d['CV_ZFLAGS'] // 4:d['CV_ZFLAGS'] // 4 + 4] = [1, zuse, 1, 0]

        gt = d['CV_GTABLE']
        pt = d['CV_PTABLE']
        ot = d['CV_OTABLE']
        v4 = np.zeros((FH, FW, 4), np.float32)
        v4[..., 0] = vB[0]; v4[..., 1] = vB[1]
        lib.rt_set_texture(TID['vel'], v4.ctypes.data, FW, FH, FW, 1)

        if mode in ('gmv', 'pc'):
            table[gt // 4:gt // 4 + 4] = [1, 1 if not cold else 0, np.float32(1.0).view(np.uint32), HS.S.HUD_PACKED]
            table[d['CV_GFLAGS2'] // 4:d['CV_GFLAGS2'] // 4 + 4] = [gflags, 1, 0, 0]
            if mode == 'pc':
                table[pt // 4:pt // 4 + 4] = [1, 0, 0, 0]
                pc_b = man['pc_buffers']
                bp = pool.ctypes.data
                for j, tid_k in enumerate(('flow', 'ga4', 'gb4')):
                    lib.rt_set_texture(TID[tid_k], bp + pc_b[f'lg{j}'][0], QW, QH, QW, 2)
                # Populate vprev from vB on cell centres
                vp = np.stack([vB[0, 2::4, 2::4], vB[1, 2::4, 2::4]], 2).astype(np.float16).ravel()
                vo = pc_b['vprev'][0]
                pool[vo:vo + vp.nbytes] = vp.view(np.uint8)
            else:
                table[pt // 4:pt // 4 + 4] = [0, 0, 0, 0]
        else:
            table[gt // 4:gt // 4 + 4] = [0, 0, 0, 0]
            table[d['CV_GFLAGS2'] // 4:d['CV_GFLAGS2'] // 4 + 4] = [0, 0, 0, 0]
            table[pt // 4:pt // 4 + 4] = [0, 0, 0, 0]

        if mode == 'cheap':
            table[ot // 4:ot // 4 + 4] = [2, 0 if cold else 1, 0, 0]
            for j, (_, off, sz, _) in enumerate(TR.TR_VBUF_SPEC):
                vsharp(ot + 16 * (1 + j), off, sz)
        else:
            table[ot // 4:ot // 4 + 32] = 0

        o_rf = bufs['reset_flag']['offset']
        for idx in orders[mode]:
            name = steps[idx]['name']
            if name == 'retain_b':
                continue
            if skip_pause and name == 'cut_pause':
                pool[o_rf:o_rf + 12] = 0
                continue
            if out720 and name == 'gmv_gather':
                run_step('gmv_gather_720')
            else:
                run_step(name)
            if name == 'texture_fields':
                sync_r32f(bufs['masktex']['offset'], mask_rife, TID['mask'])
            elif name in ('tr_mix_mask', 'zero_q', 'gmv_post'):
                sync_r32f(bufs['zero_weight']['offset'], zero_rgba, TID['zero'])
            elif name == 'gmv_resolve':
                sync_r32f(d['CV_GMV_MASK_OFFSET'], mask_gmv, TID['mask'])
        return (mid_720 if out720 else mid_1080)[..., :3].transpose(2, 0, 1).copy()

    still_A8, pan_A8, pan_B8 = stand_scenes()
    v0 = np.zeros((2, FH, FW), np.float32)
    v120 = np.zeros((2, FH, FW), np.float32); v120[0] = 120.0

    cases = [
        ('gmv_gather (fl=157)', 'gmv', 157, False),
        ('gmv_gather (fl=25)',  'gmv', 25,  False),
        ('gmv_gather_720',      'gmv', 157, True),
        ('pc_out',              'pc',  157, False),
        ('tr_gather_fast',      'cheap', 0, False),
        ('screen_gather',       'full',  0, False),
    ]
    failed = 0
    for label, mode, gf, o720 in cases:
        # Scene 1: still A == B (warmed 1 step, cut_pause skipped so %infer runs)
        reset_state()
        nan_stores.value = 0
        run_frame(mode, still_A8, still_A8, v0, cold=True, gflags=gf, out720=o720, skip_pause=True)
        nan_stores.value = 0
        m_st = run_frame(mode, still_A8, still_A8, v0, cold=False, gflags=gf, out720=o720, skip_pause=True)
        ref_st = decimate720(still_A8) if o720 else still_A8
        f_st, n_st = hole_fraction(m_st, ref_st, ref_st)
        ns_st = nan_stores.value

        # Scene 2: moving pan D=120 with static HUD
        reset_state()
        nan_stores.value = 0
        run_frame(mode, pan_A8, pan_B8, v120, cold=True, gflags=gf, out720=o720, skip_pause=False)
        nan_stores.value = 0
        m_pn = run_frame(mode, pan_A8, pan_B8, v120, cold=False, gflags=gf, out720=o720, skip_pause=False)
        ref_a = decimate720(pan_A8) if o720 else pan_A8
        ref_b = decimate720(pan_B8) if o720 else pan_B8
        f_pn, n_pn = hole_fraction(m_pn, ref_a, ref_b)
        ns_pn = nan_stores.value

        ok = (n_st == 0 and n_pn == 0 and ns_st == 0 and ns_pn == 0)
        status = 'PASS' if ok else 'FAIL'
        print(f'[{status}] {label:20s}: still_holes={n_st:7d} ({f_st*100:5.2f}%, nan={ns_st}) | pan_holes={n_pn:7d} ({f_pn*100:5.2f}%, nan={ns_pn})', flush=True)
        if not ok:
            failed += 1
    assert failed == 0, f'{failed} output pass(es) failed blackhole guard!'
    print('blackhole_guard: ALL 6 OUTPUT PASS CHECKS PASSED (0 black holes, 0 NaN stores)!')


if __name__ == '__main__':
    run_guard(sys.argv[1], sys.argv[2])
